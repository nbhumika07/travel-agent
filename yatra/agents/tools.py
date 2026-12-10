"""The tools agents can call, each with a JSON schema for LLM function calling.

`run_tool` executes a tool, times it, and records it in the trace with who chose it
(the LLM, or the agent's own rules). Failures are returned as {"error": ...}, never raised,
so a broken data source degrades one part of the plan instead of the whole request.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Callable

from utils.errors import ToolError
from utils.trace import Timer, Trace
from services import catalog_service as catalog
from services import budget_service as costs
from services import geo_service as geo
from services import osm_service as osm
from services import weather_service as weather
from services import wikipedia_service as wiki


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable[..., Any]
    summarize: Callable[[Any], str]
    compact: Callable[[Any], Any] | None = None

    def for_llm(self, result: Any) -> Any:
        if isinstance(result, dict) and "error" in result:
            return result
        return self.compact(result) if self.compact else result


def run_tool(trace: Trace, agent: str, tool: Tool, args: dict, *, chosen_by: str = "rules") -> Any:
    shown = ", ".join(f"{k}={v}" for k, v in args.items() if v not in (None, "", []))
    try:
        with Timer() as t:
            result = tool.func(**args)
    except (ToolError, TypeError, ValueError, KeyError) as exc:
        trace.add(agent, "tool", f"{tool.name}({shown})", f"failed: {exc}", status="failed",
                  data={"tool": tool.name, "chosenBy": chosen_by})
        return {"error": str(exc)}
    trace.add(agent, "tool", f"{tool.name}({shown})", tool.summarize(result), ms=t.ms,
              data={"tool": tool.name, "chosenBy": chosen_by})
    return result


def _place(destination: str, resolved: dict | None = None) -> dict:
    """The place a tool works on. Agents pass the trip's already verified place (`resolved`),
    so a tool never reinterprets the name; only free lookups (the assistant) resolve text."""
    return resolved if resolved is not None else geo.require_place(destination)


def bind_place(tool: "Tool", place: dict) -> "Tool":
    """The same tool, fixed to the trip's verified destination: whatever destination name the
    LLM or an agent passes, the tool works on `place` (same id and coordinates for every agent)."""
    def bound(**kwargs):
        return tool.func(**kwargs, _resolved=place)

    return replace(tool, func=bound)


# ---- implementations -------------------------------------------------------------------

def get_destination_info(destination: str, _resolved: dict | None = None) -> dict:
    place = _place(destination, _resolved)
    curated = catalog.find_destination(place["name"]) if place.get("id", "").startswith("catalog:") or \
        "id" not in place else None
    title = place.get("wikiTitle") or (curated["wikiTitle"] if curated else place["name"])
    try:
        info = wiki.destination_info(title)
    except ToolError:
        info = None  # the place is known; only the description is missing
    result = {"place": place, "info": info, "tags": curated["tags"] if curated else []}
    if place["kind"] == "region":
        result["suggestions"] = place["suggestions"]
    return result


def search_attractions(destination: str, interests: list[str] | None = None, wide: bool = False,
                       _resolved: dict | None = None) -> dict:
    place = _place(destination, _resolved)
    if place["kind"] == "region" or place["lat"] is None:
        raise ToolError(f"{place['name']} is a whole region; pick a city or town in it")
    found = wiki.attractions(place["lat"], place["lon"], exclude_title=place["name"], interests=interests,
                             limit=100 if wide else 50, extra_centres=place.get("searchCentres"))
    return {"destination": place["name"], "attractions": found}


def find_stays_and_food(destination: str, style: str = "mid", _resolved: dict | None = None) -> dict:
    place = _place(destination, _resolved)
    if place["kind"] == "region" or place["lat"] is None:
        raise ToolError(f"{place['name']} is a whole region; pick a city or town in it")
    centre = (place["lat"], place["lon"])
    places = osm.fetch(centre, [centre])
    return {"destination": place["name"], "stays": osm.pick_stays(places, centre, style),
            "food": osm.pick_food(places, centre, set(), limit=8),
            "note": "Real places from OpenStreetMap; prices and availability are not known."}


def search_places(query: str, near: str) -> dict:
    place = _place(near)
    if place["kind"] == "region" or place["lat"] is None:
        raise ToolError(f"{place['name']} is a whole region; give a town in it")
    found = osm.search(query, place["lat"], place["lon"], box=0.12, limit=10)
    for item in found:
        item["kmFromCentre"] = round(geo.distance_km(place["lat"], place["lon"], item["lat"], item["lon"]), 1)
    return {"near": place["name"], "query": query, "places": found,
            "note": "From OpenStreetMap: names, types, addresses and listed hours only. No ratings, reviews or prices."}


def get_weather_forecast(destination: str, start_date: str, end_date: str,
                         _resolved: dict | None = None) -> dict:
    place = _place(destination, _resolved)
    return weather.forecast(place["lat"], place["lon"], date.fromisoformat(start_date),
                            date.fromisoformat(end_date), weather.today())


def get_distance(origin: str, destination: str) -> dict:
    a, b = _place(origin), _place(destination)
    km = geo.distance_km(a["lat"], a["lon"], b["lat"], b["lon"])
    return {"from": a["name"], "to": b["name"], "km": round(km), **geo.intercity_travel(km),
            "note": "straight-line distance; travel time is an estimate"}


def estimate_trip_cost(destination: str, days: int, travellers: int, style: str = "mid",
                       currency: str = "INR", origin: str | None = None, _resolved: dict | None = None) -> dict:
    if style not in costs.STYLES:
        raise ValueError(f"style must be one of {costs.STYLES}")
    if not fx_supported(currency):
        raise ValueError(f"unsupported currency {currency}")
    place = _place(destination, _resolved)
    origin_km = None
    if origin:
        o = _place(origin)
        origin_km = geo.distance_km(o["lat"], o["lon"], place["lat"], place["lon"])
    # A rough day: two paid sights and ~10 km of local travel.
    rates_for = place["name"] if place.get("id", "catalog:").startswith("catalog:") else ""
    result = costs.estimate(destination=rates_for, country_code=place["countryCode"], days=int(days),
                            travellers=int(travellers), style=style, currency=currency,
                            activity_fees_inr=500 * int(days), local_km_per_day=[10.0] * int(days),
                            origin_km=origin_km)
    return result


def fx_supported(code: str) -> bool:
    from services import fx
    return fx.supported(code)


# ---- registry ------------------------------------------------------------------------

def _str(desc: str) -> dict:
    return {"type": "string", "description": desc}


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("get_destination_info",
         "Look up a destination: coordinates, country, a short encyclopedic description and an image.",
         {"type": "object", "properties": {"destination": _str("City or place name")},
          "required": ["destination"]},
         get_destination_info,
         lambda r: (f"{r['place']['name']} is a region: " + ", ".join(r.get("suggestions") or []))
         if r["place"]["kind"] == "region"
         else f"{r['place']['name']}, {r['place']['country']}" + (" · description found" if r.get("info") else ""),
         lambda r: {"name": r["place"]["name"], "country": r["place"]["country"],
                    "description": (r.get("info") or {}).get("description"),
                    "summary": (r.get("info") or {}).get("extract"), "tags": r.get("tags")}),
    Tool("search_attractions",
         "Find real, visitable attractions near a destination (from Wikipedia), ranked for the given interests.",
         {"type": "object", "properties": {
             "destination": _str("City or place name"),
             "interests": {"type": "array", "items": {"type": "string", "enum": list(catalog.INTERESTS)}},
             "wide": {"type": "boolean", "description": "Search more results when few were found"}},
          "required": ["destination"]},
         search_attractions,
         lambda r: f"{len(r['attractions'])} attractions found",
         lambda r: [{"name": a["name"], "category": a["category"], "description": a["description"],
                     "distanceKm": a["distanceKm"]} for a in r["attractions"][:15]]),
    Tool("get_weather_forecast",
         "Daily weather forecast for a destination (only available up to 16 days ahead).",
         {"type": "object", "properties": {
             "destination": _str("City or place name"),
             "start_date": _str("YYYY-MM-DD"), "end_date": _str("YYYY-MM-DD")},
          "required": ["destination", "start_date", "end_date"]},
         get_weather_forecast,
         lambda r: f"{len(r['days'])} day(s) of forecast" if r["available"] else f"not available: {r['reason']}",
         None),
    Tool("get_distance",
         "Straight-line distance between two places and the likely way to travel between them.",
         {"type": "object", "properties": {"origin": _str("From"), "destination": _str("To")},
          "required": ["origin", "destination"]},
         get_distance,
         lambda r: f"{r['km']} km, likely by {r['mode']}",
         None),
    Tool("estimate_trip_cost",
         "Estimate the total cost of a trip (accommodation, food, local transport, entry fees, travel).",
         {"type": "object", "properties": {
             "destination": _str("City"), "days": {"type": "integer", "minimum": 1, "maximum": 21},
             "travellers": {"type": "integer", "minimum": 1, "maximum": 12},
             "style": {"type": "string", "enum": list(costs.STYLES)},
             "currency": _str("ISO currency code, e.g. INR"), "origin": _str("Home city (optional)")},
          "required": ["destination", "days", "travellers"]},
         estimate_trip_cost,
         lambda r: f"about {r['currency']} {r['total']} in total",
         lambda r: {"currency": r["currency"], "total": str(r["total"]), "perPerson": str(r["perPerson"]),
                    "categories": {c["label"]: str(c["amount"]) for c in r["categories"]},
                    "note": "estimates, not live prices"}),
    Tool("find_stays_and_food",
         "Real hotels, guest houses and hostels, and restaurants and cafés, near a destination (OpenStreetMap). "
         "No prices or availability. Slow: can take up to 45 seconds.",
         {"type": "object", "properties": {
             "destination": _str("City or place name"),
             "style": {"type": "string", "enum": list(costs.STYLES), "description": "Accommodation level"}},
          "required": ["destination"]},
         find_stays_and_food,
         lambda r: f"{len(r['stays'])} stays and {len(r['food'])} places to eat",
         lambda r: {"stays": [{"name": s["name"], "type": s["typeLabel"], "km": s["distanceKm"]} for s in r["stays"]],
                    "food": [{"name": f["name"], "type": f["typeLabel"], "cuisine": f["cuisine"],
                              "vegetarian": f["vegetarian"]} for f in r["food"]],
                    "note": r["note"]}),
    Tool("search_places",
         "Find real, named places near a town from OpenStreetMap. Search by NAME ('Le Cafe', 'Adyar Ananda Bhavan', "
         "'Moddy's') to check whether a place exists and get its details, or by KIND ('chocolate', 'viewpoint', "
         "'museum', 'market', 'bakery', 'lake', 'temple') to find options. Returns name, type, address, coordinates, "
         "listed opening hours, website, cuisine and distance from the town centre. No ratings, reviews or prices. "
         "If a name isn't found, try once more with a shorter or the full form of the name.",
         {"type": "object", "properties": {
             "query": _str("A place name or a kind of place"),
             "near": _str("The town or city to search around")},
          "required": ["query", "near"]},
         search_places,
         lambda r: f"{len(r['places'])} place(s) for '{r['query']}' near {r['near']}",
         lambda r: {"near": r["near"], "query": r["query"], "note": r["note"], "places": [
             {k: p.get(k) for k in ("name", "type", "address", "openingHours", "website", "cuisine",
                                    "kmFromCentre", "url")} for p in r["places"]]}),
    Tool("recommend_destinations",
         "Suggest destinations from Yatra's catalogue that match the traveller's interests.",
         {"type": "object", "properties": {
             "interests": {"type": "array", "items": {"type": "string", "enum": list(catalog.INTERESTS)}},
             "exclude": {"type": "array", "items": {"type": "string"}}},
          "required": ["interests"]},
         lambda interests, exclude=None: catalog.recommend_destinations(interests, exclude),
         lambda r: f"{len(r)} destination(s): " + ", ".join(d["name"] for d in r[:4]),
         None),
]}
