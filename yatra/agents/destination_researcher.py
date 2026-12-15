"""Destination Research Agent: gathers facts, attractions and weather using tools.

With an LLM it decides which tools to call (function calling); guardrails then make sure
every required piece was gathered and call the missing tools itself. Without an LLM it
calls the tools directly. When too few attractions turn up it retries with a wider search.
"""
from __future__ import annotations

import re

from langchain_core.runnables import RunnableConfig

from services import llm_service as llm
from services import osm_service as osm
from services import wikipedia_service as wiki
from utils.clock import now_iso
from utils.errors import ToolError
from utils.geo_math import distance_km
from utils.trace import Timer
from agents.tools import TOOLS, bind_place, run_tool
from agents.common import RESEARCH, trace_of

SLOTS_PER_DAY = {"relaxed": 2, "balanced": 3, "packed": 4}

SYSTEM = (
    "You are the Destination Research Agent of Yatra. Gather what the Itinerary Agent needs for a trip: "
    "attractions matching the traveller's interests and, if dates are given, the weather forecast. "
    "Call the tools; do not answer from memory. When done, reply with one sentence describing what you found."
)


def _needed_places(req: dict) -> int:
    return req["days"] * SLOTS_PER_DAY[req["pace"]] + 2


def research_node(state: dict, config: RunnableConfig) -> dict:
    trace = trace_of(config)
    req, place = state["requirements"], state["place"]
    base = state.get("basePlan")
    if base and not state.get("redoResearch") and base.get("_research") and \
            base["destination"].get("id", base["destination"]["name"]) == place.get("id", place["name"]):
        trace.add(RESEARCH, "decision", "Reused research from the previous version",
                  f"{len(base['_research']['attractions'])} attractions; destination and interests unchanged")
        research = dict(base["_research"])
        research["attractions"] = [a for a in research["attractions"] if not a.get("optionalActivity")
                                   or a["id"] in (req.get("_pinned") or [])]
        if req.get("startDate") and (str(req["startDate"]) != base.get("startDate") or not research.get("weather")):
            research["weather"] = _weather(trace, req, place, chosen_by="rules")
        if state.get("refreshPlaces") or not research.get("localSource"):
            # The traveller asked to look again, or the first search failed: try OpenStreetMap again.
            research.update(_local_places(trace, place, research["attractions"][:_needed_places(req)]))
        return {"research": research}

    trace.add(RESEARCH, "agent", f"Researching {place['name']}",
              f"interests: {', '.join(req['interests']) or 'general sightseeing'}")
    gathered: dict = {}
    dates = (f"from {req['startDate']} to {req['endDate']}" if req.get("startDate") else "with no fixed dates")
    _text, calls = llm.run_tools(
        trace, RESEARCH, "research the destination", SYSTEM,
        f"Destination: {place['name']}, {place['country']}. Trip {dates}, {req['days']} day(s). "
        f"Interests: {', '.join(req['interests']) or 'general sightseeing'}.",
        [bind_place(TOOLS["search_attractions"], place), bind_place(TOOLS["get_weather_forecast"], place)],
    )
    for call in calls:
        if "error" in call["result"]:
            continue
        if call["tool"] == "search_attractions":
            gathered["attractions"] = call["result"]["attractions"]
        elif call["tool"] == "get_weather_forecast":
            gathered["weather"] = call["result"]

    # Guardrails: the itinerary needs attractions, and weather whenever there are dates.
    if "attractions" not in gathered:
        if llm.enabled():
            trace.add(RESEARCH, "decision", "Attractions not gathered yet: calling the tool directly", "",
                      status="fallback")
        result = run_tool(trace, RESEARCH, bind_place(TOOLS["search_attractions"], place),
                          {"destination": place["name"], "interests": req["interests"]})
        gathered["attractions"] = [] if "error" in result else result["attractions"]
    needed = _needed_places(req)
    if len(gathered["attractions"]) < needed:
        trace.add(RESEARCH, "decision", "Too few attractions for the trip length: retrying a wider search",
                  f"found {len(gathered['attractions'])}, want about {needed}")
        result = run_tool(trace, RESEARCH, bind_place(TOOLS["search_attractions"], place),
                          {"destination": place["name"], "interests": req["interests"], "wide": True})
        if "error" not in result and len(result["attractions"]) > len(gathered["attractions"]):
            gathered["attractions"] = result["attractions"]
    if "weather" not in gathered:
        gathered["weather"] = _weather(trace, req, place, chosen_by="rules")

    found = _add_intros(trace, gathered["attractions"][: max(needed * 2, 20)])
    found = _add_osm_details(trace, place, found)
    local = _local_places(trace, place, found[:needed])
    matching = sum(1 for a in found if a["matchesInterests"])
    trace.add(RESEARCH, "handoff", "Research handed to the Budget and Itinerary agents",
              f"{len(found)} attractions ({matching} match your interests), "
              f"{len(local['stays'])} places to stay, {len(local['food'])} places to eat; weather: "
              f"{'forecast' if gathered['weather'].get('available') else 'not available'}")
    return {"research": {"attractions": found, "weather": gathered["weather"], **local}}


# ---- Wikipedia intros: real descriptions, and places that are now hotels --------------

def _add_intros(trace, attractions: list[dict]) -> list[dict]:
    """Replace the one-line label with the article's first sentence, and drop palaces and
    forts that are now hotels (Wikipedia files them as buildings, the intro says "hotel")."""
    titles = [a["name"] for a in attractions if (a.get("source") or "").startswith("Wikipedia")]
    if not titles:
        return attractions
    try:
        with Timer() as t:
            texts = wiki.intros(titles)
    except ToolError as exc:
        trace.add(RESEARCH, "tool", "get_attraction_intros (Wikipedia)", f"failed: {exc}; keeping short labels",
                  status="failed", data={"tool": "get_attraction_intros", "chosenBy": "rules"})
        return attractions
    kept, hotels = [], []
    for a in attractions:
        intro = texts.get(a["name"], "")
        if wiki.is_now_a_hotel(intro):
            hotels.append(a["name"])
            continue
        if intro:
            a = {**a, "summary": a["description"], "description": wiki.first_sentence(intro)}
        kept.append(a)
    trace.add(RESEARCH, "tool", "get_attraction_intros (Wikipedia)",
              f"descriptions for {sum(1 for t in texts.values() if t)} of {len(titles)} attractions"
              + (f"; left out {len(hotels)} that are now hotels ({', '.join(hotels)})" if hotels else ""),
              ms=t.ms, data={"tool": "get_attraction_intros", "chosenBy": "rules"})
    return kept


# ---- OpenStreetMap: addresses for attractions, real places to stay and eat ----------------

def _name_key(name: str) -> str:
    text = re.sub(r"\(.*?\)", "", name.lower()).split(",")[0]
    return re.sub(r"[^a-z0-9 ]", "", text).strip()


def _add_osm_details(trace, place: dict, attractions: list[dict]) -> list[dict]:
    """Address, opening hours and fee tags from OpenStreetMap for the attractions Wikipedia
    found (matched by name and position). Notable OSM attractions Wikipedia missed are added."""
    try:
        with Timer() as t:
            details = osm.attraction_details(place["lat"], place["lon"])
    except ToolError as exc:
        trace.add(RESEARCH, "tool", "find_attraction_details (OpenStreetMap)", f"failed: {exc}", status="failed",
                  data={"tool": "find_attraction_details", "chosenBy": "rules"})
        return attractions
    matched = 0
    used: set[str] = set()
    enriched = []
    for a in attractions:
        key = _name_key(a["name"])
        best = None
        for d in details:
            if d["id"] in used or a.get("lat") is None:
                continue
            dkey = _name_key(d["name"])
            close = distance_km(a["lat"], a["lon"], d["lat"], d["lon"]) <= 0.6
            if close and (dkey == key or (len(dkey) > 4 and (dkey in key or key in dkey))):
                best = d
                break
        if best:
            used.add(best["id"])
            matched += 1
            a = {**a, "address": best["address"], "openingHours": best["openingHours"], "feeTag": best["fee"],
                 "osmUrl": best["url"]}
        enriched.append(a)
    added = 0
    known = {_name_key(a["name"]) for a in enriched}
    for d in details:
        if d["id"] in used or not d["notable"] or _name_key(d["name"]) in known:
            continue
        added += 1
        enriched.append({
            "id": d["id"], "name": d["name"], "category": "landmark",
            "description": f"{(d['historic'] or 'attraction').replace('_', ' ').capitalize()} listed on OpenStreetMap",
            "image": None, "url": d["url"], "lat": d["lat"], "lon": d["lon"],
            "distanceKm": round(distance_km(place["lat"], place["lon"], d["lat"], d["lon"]), 1),
            "indoor": False, "visitMinutes": 90, "entryFeeInr": 0 if d["fee"] is False else 200,
            "matchesInterests": False, "score": 1.0, "source": "OpenStreetMap (live)",
            "address": d["address"], "openingHours": d["openingHours"], "feeTag": d["fee"], "osmUrl": d["url"],
        })
    trace.add(RESEARCH, "tool", "find_attraction_details (OpenStreetMap)",
              f"addresses for {matched} of {len(attractions)} attractions; {added} more notable place(s) found",
              ms=t.ms, data={"tool": "find_attraction_details", "chosenBy": "rules"})
    return enriched


def _centres(attractions: list[dict], radius_km: float = 1.5, limit: int = 5) -> list[tuple[float, float]]:
    """Group nearby attractions; one search centre per group (largest groups first)."""
    groups: list[list[dict]] = []
    for a in attractions:
        if a.get("lat") is None:
            continue
        for group in groups:
            if distance_km(group[0]["lat"], group[0]["lon"], a["lat"], a["lon"]) <= radius_km:
                group.append(a)
                break
        else:
            groups.append([a])
    groups.sort(key=len, reverse=True)
    return [(round(sum(a["lat"] for a in g) / len(g), 5), round(sum(a["lon"] for a in g) / len(g), 5))
            for g in groups[:limit]]


def _local_places(trace, place: dict, attractions: list[dict]) -> dict:
    """Real hotels, guest houses, hostels, restaurants and cafés near the likely sights."""
    centres = _centres(attractions) or [(place["lat"], place["lon"])]
    points = [(a["lat"], a["lon"]) for a in attractions if a.get("lat") is not None] or centres
    stay_centre = (round(sum(p[0] for p in points) / len(points), 5), round(sum(p[1] for p in points) / len(points), 5))
    empty = {"stays": [], "food": [], "stayCentre": list(stay_centre), "localFetchedAt": None,
             "localSource": None}
    try:
        with Timer() as t:
            places = osm.fetch(stay_centre, centres)
    except ToolError as exc:
        trace.add(RESEARCH, "tool", "find_stays_and_food (OpenStreetMap)", f"failed: {exc}", status="failed",
                  data={"tool": "find_stays_and_food", "chosenBy": "rules"})
        return {**empty, "localError": str(exc)}
    stays = [p for p in places if p["stay"]]
    food = [p for p in places if p["food"]]
    trace.add(RESEARCH, "tool", "find_stays_and_food (OpenStreetMap)",
              f"{len(stays)} places to stay and {len(food)} places to eat around {len(centres)} sightseeing area(s)",
              ms=t.ms, data={"tool": "find_stays_and_food", "chosenBy": "rules"})
    return {"stays": stays, "food": food, "stayCentre": list(stay_centre), "localFetchedAt": now_iso(),
            "localSource": "OpenStreetMap (live)"}


def _weather(trace, req: dict, place: dict, chosen_by: str) -> dict:
    if not req.get("startDate"):
        trace.add(RESEARCH, "decision", "Skipped the weather forecast: the trip has no dates", "", status="skipped")
        return {"available": False, "days": [], "reason": "Add travel dates to see the forecast.", "source": None}
    result = run_tool(trace, RESEARCH, bind_place(TOOLS["get_weather_forecast"], place),
                      {"destination": place["name"], "start_date": str(req["startDate"]),
                       "end_date": str(req["endDate"])}, chosen_by=chosen_by)
    if "error" in result:
        return {"available": False, "days": [], "reason": "We couldn't get the forecast right now; try again later.",
                "source": None}
    return result
