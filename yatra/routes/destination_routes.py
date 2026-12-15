"""Destinations: catalogue, search, live details, weather and favourites."""
from __future__ import annotations

import logging
from datetime import timedelta

from flask import Blueprint, jsonify, request

from agents.tools import TOOLS
from routes.common import db
from services import catalog_service as catalog
from services import destination_resolver as resolver
from services import weather_service as weather
from services import wikipedia_service as wiki
from utils.errors import AppError, ToolError

bp = Blueprint("destinations", __name__, url_prefix="/api")
logger = logging.getLogger("yatra.destinations")


def destination_list(interests: list[str], query: str) -> list[dict]:
    favorites = set(db().list_favorites())
    items = catalog.destinations()
    if interests:
        ranked = {d["name"]: d for d in catalog.recommend_destinations(interests, limit=60)}
        items = [d for d in items if d["name"] in ranked]
        items.sort(key=lambda d: -len(ranked[d["name"]]["matched"]))
    distances = {}
    shape = resolver.read_request(query)
    if shape["kind"] == "nearby":
        anchor = resolver.resolve(shape["anchor"], network=False)
        if anchor["status"] != "resolved":
            return []
        distances = {d["name"]:d["distanceKm"] for d in resolver.nearby(anchor["place"],limit=60)}
        items = sorted([d for d in items if d["name"] in distances],key=lambda d:distances[d["name"]])
        if "beaches" in query.lower():
            items = [d for d in items if "beaches" in d["tags"]]
    elif query:
        # Same matching as trip planning: names, other names, nicknames, codes and typos,
        # plus state or country ("Kerala" lists its destinations).
        lowered = resolver.normalise(query)
        suggested = [s["name"] for s in resolver.suggest(query, limit=20) if s["ref"]]
        by_region = [d["name"] for d in items
                     if lowered in resolver.normalise(f"{d['country']} {d.get('region', '')}")]
        wanted = list(dict.fromkeys(suggested + by_region))
        order = {name: i for i, name in enumerate(wanted)}
        items = sorted((d for d in items if d["name"] in order), key=lambda d: order[d["name"]])
    cached = db().cached_images([d.get("wikiTitle", d["name"]) for d in items])
    out = []
    for d in items:
        card = cached.get(d.get("wikiTitle", d["name"]))
        out.append({"name": d["name"], "country": d["country"], "region": d.get("region", ""), "tags": d["tags"],
                    "nearbyKm": distances.get(d["name"]), "favorite": d["name"] in favorites, "hasCatalogueRates": "hotelRates" in d,
                    "image": wiki.thumb(card["image"], 330) if card and card.get("image") else None,
                    "imageKnown": d.get("wikiTitle", d["name"]) in cached})
    return out


@bp.get("/destinations")
def list_destinations():
    interests = [i for i in request.args.get("interests", "").split(",") if i in catalog.INTERESTS]
    query = request.args.get("q", "").strip()[:80]
    return {"interests": list(catalog.INTERESTS), "destinations": destination_list(interests, query)}


@bp.get("/destinations/search")
def search_destinations():
    query = request.args.get("q", "").strip()[:80]
    if not query:
        raise AppError("VALIDATION", "Type a place to search for (?q=...).", 422)
    return {"query": query, "destinations": destination_list([], query)[:10]}


@bp.get("/destinations/suggest")
def suggest_destinations():
    """Search-box suggestions with state and country ("Jaipur — Rajasthan, India"). Instant
    matches from the verified names; with live=1, places beyond the catalogue from the map
    search, including every place that shares the name."""
    query = request.args.get("q", "").strip()[:80]
    if len(query) < 2:
        return {"query": query, "suggestions": []}
    found = resolver.suggest(query)
    if request.args.get("live") == "1" and not any(resolver.normalise(s["name"]) == resolver.normalise(query)
                                                   for s in found):
        try:
            result = resolver.resolve(query)
        except ToolError:
            result = {"status": "unavailable", "place": None, "candidates": []}
        extra = ([result["place"]] if result.get("place") and result["status"] != "region" else []) \
            + [c for c in result.get("candidates", []) if c.get("ref")]
        seen = {s["ref"] for s in found}
        for place in extra:
            ref = resolver.make_ref(place)
            if ref not in seen:
                seen.add(ref)
                found.append({"name": place["name"], "label": resolver.label(place), "region": place.get("region"),
                              "country": place.get("country"), "ref": ref, "matched": "map search"})
    return {"query": query, "suggestions": found[:10]}


def cards_for(names: list[str]) -> dict[str, dict | None]:
    """Photo and intro for each destination: from the image cache in SQLite when it is fresh,
    otherwise from Wikipedia (then cached for two weeks)."""
    titles = {n: (catalog.find_destination(n) or {}).get("wikiTitle", n) for n in names}
    unique = list(dict.fromkeys(titles.values()))
    cached = db().cached_images(unique)
    missing = [t for t in unique if t not in cached]
    if missing:
        fetched = wiki.destination_cards(missing)
        db().cache_images(fetched)
        cached.update(fetched)
    result = {}
    for name, title in titles.items():
        card = cached.get(title)
        if card and card.get("image"):
            card = {**card, "imageSmall": wiki.thumb(card["image"], 330), "imageLarge": wiki.thumb(card["image"], 1280)}
        result[name] = card
    return result


@bp.get("/destinations/cards")
def destination_cards():
    names = request.args.get("names", "")
    if not names or len(names) > 2000:
        raise AppError("VALIDATION", "Give up to 60 destination names (?names=A,B).", 422)
    requested = [n.strip() for n in names.split(",") if n.strip()][:60]
    try:
        cards = cards_for(requested)
    except ToolError as exc:
        logger.warning("destination cards failed: %s", exc)
        raise AppError("SOURCE_UNAVAILABLE", "We couldn't load destination photos right now.", 503)
    response = jsonify(cards=cards, source="Wikipedia (cached up to 14 days)")
    response.cache_control.public = True
    response.cache_control.max_age = 3600  # the browser may reuse the answer for an hour
    return response


@bp.get("/destinations/<name>")
def destination_detail(name: str):
    """Facts, attractions, the week's weather and similar places."""
    try:
        info = TOOLS["get_destination_info"].func(destination=name[:120])
    except ToolError as exc:
        if "could not find" in str(exc):
            raise AppError("NOT_FOUND", f"We couldn't confidently identify “{name}”. Try the search with "
                                        f"the state or country added.", 404)
        logger.warning("destination detail %s failed: %s", name, exc)
        raise AppError("SOURCE_UNAVAILABLE", "We couldn't load this destination right now. Please try again "
                                             "in a minute.", 503)
    place = info["place"]
    if place["kind"] == "region" or place["lat"] is None:
        suggestions = [catalog.find_destination(n) for n in info.get("suggestions", [])]
        return {"place": place, "info": info.get("info"), "tags": [], "attractions": [],
                "weather": {"available": False, "days": [], "reason": "Pick a city to see its weather."},
                "similar": [{"name": d["name"], "country": d["country"], "tags": d["tags"], "matched": []}
                            for d in suggestions if d],
                "favorite": False, "errors": [], "region": True}
    errors: list[str] = []
    try:
        places = wiki.attractions(place["lat"], place["lon"], exclude_title=place["name"],
                                  extra_centres=place.get("searchCentres"))[:12]
    except ToolError as exc:
        places = []
        logger.warning("attractions for %s failed: %s", place["name"], exc)
        errors.append("We couldn't load attractions right now. The rest of this page is up to date.")
    try:
        forecast = _week_forecast(place["lat"], place["lon"])
    except ToolError as exc:
        logger.warning("weather for %s failed: %s", place["name"], exc)
        forecast = {"available": False, "days": [], "reason": "We couldn't get the forecast right now."}
        errors.append("We couldn't get the weather forecast right now.")
    tags = info.get("tags") or ["culture"]
    similar = catalog.recommend_destinations(tags, exclude=[place["name"]], limit=4)
    return {"place": place, "info": info.get("info"), "tags": info.get("tags", []), "attractions": places,
            "weather": forecast, "similar": similar, "favorite": place["name"] in db().list_favorites(),
            "errors": errors, "region": False}


def _week_forecast(lat: float, lon: float) -> dict:
    today = weather.today()
    return weather.forecast(lat, lon, today, today + timedelta(days=6), today)


@bp.get("/weather")
def weather_for_place():
    name = request.args.get("place", "").strip()[:120]
    if not name:
        raise AppError("VALIDATION", "Give a place (?place=Jaipur).", 422)
    try:
        info = TOOLS["get_destination_info"].func(destination=name)
    except ToolError as exc:
        raise AppError("NOT_FOUND" if "could not find" in str(exc) else "SOURCE_UNAVAILABLE", str(exc),
                       404 if "could not find" in str(exc) else 503)
    place = info["place"]
    if place["lat"] is None:
        raise AppError("VALIDATION", f"{place['name']} is a region; pick a city to see its weather.", 422)
    try:
        forecast = _week_forecast(place["lat"], place["lon"])
    except ToolError as exc:
        logger.warning("weather for %s failed: %s", name, exc)
        raise AppError("SOURCE_UNAVAILABLE", "We couldn't get the weather forecast right now.", 503)
    return {"place": {"name": place["name"], "country": place.get("country")}, "weather": forecast}


@bp.get("/favorites")
def list_favorites():
    return {"favorites": db().list_favorites()}


@bp.put("/favorites/<name>")
def add_favorite(name: str):
    destination = catalog.find_destination(name)
    if destination is None:
        raise AppError("NOT_FOUND", f"{name} is not in the destination list.", 404)
    db().set_favorite(destination["name"], True)
    return {"favorites": db().list_favorites()}


@bp.delete("/favorites/<name>")
def remove_favorite(name: str):
    db().set_favorite(name, False)
    return {"favorites": db().list_favorites()}
