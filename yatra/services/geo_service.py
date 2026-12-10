"""Finding places, and distance/travel-time estimates (computed locally).

Lookup order, most reliable first:
1. Yatra's 60 catalogue destinations: verified coordinates stored in data/destinations.json.
2. States and countries ("Kerala", "Nepal"): marked as a region, with catalogue places inside it,
   so the planner can ask which one the traveller means.
3. Wikipedia search (live): finds the well-known place for a name ("Manali" -> the town in
   Himachal Pradesh, not the Chennai suburb) with its coordinates.
4. Open-Meteo geocoding (live), as a fallback, preferring capitals and larger towns.
"""
from __future__ import annotations

import re
import threading
import unicodedata

from utils.errors import ToolError
from services.http_client import get_json
from services import wikipedia_service as wiki
from utils.geo_math import distance_km
from services.catalog_service import destinations, destinations_in, find_destination

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"

def _alias_map() -> dict[str, str]:
    """Other names people use -> the catalogue name (from data/destination_aliases.json)."""
    from services.destination_resolver import _data

    return {alias: entry["to"] for alias, entry in _data()["aliases"].items()
            if isinstance(entry["to"], str) and len(alias) > 3}


ALIASES = _alias_map()

COUNTRY_CODES = {
    "india": "IN", "sri lanka": "LK", "nepal": "NP", "bhutan": "BT", "maldives": "MV", "bangladesh": "BD",
    "united arab emirates": "AE", "qatar": "QA", "singapore": "SG", "thailand": "TH", "malaysia": "MY",
    "indonesia": "ID", "vietnam": "VN", "japan": "JP", "south korea": "KR", "china": "CN",
    "switzerland": "CH", "france": "FR", "italy": "IT", "spain": "ES", "portugal": "PT", "germany": "DE",
    "united kingdom": "GB", "england": "GB", "scotland": "GB", "ireland": "IE", "netherlands": "NL",
    "greece": "GR", "turkey": "TR", "egypt": "EG", "united states": "US", "canada": "CA", "mexico": "MX",
    "australia": "AU", "new zealand": "NZ", "south africa": "ZA", "kenya": "KE", "mauritius": "MU",
    "oman": "OM", "saudi arabia": "SA", "philippines": "PH", "cambodia": "KH", "austria": "AT",
}
INDIAN_STATES = {
    "andhra pradesh", "arunachal pradesh", "assam", "bihar", "chhattisgarh", "goa", "gujarat", "haryana",
    "himachal pradesh", "jharkhand", "karnataka", "kerala", "madhya pradesh", "maharashtra", "manipur",
    "meghalaya", "mizoram", "nagaland", "odisha", "punjab", "rajasthan", "sikkim", "tamil nadu", "telangana",
    "tripura", "uttar pradesh", "uttarakhand", "west bengal", "delhi", "jammu and kashmir", "ladakh",
    "puducherry", "andaman and nicobar islands", "lakshadweep", "chandigarh",
}
# Wikipedia descriptions that mean "a whole state or country", not one place to base a trip.
REGION_WORDS = ("state in", "union territory", "country in", "island country", "sovereign state",
                "province of", "province in", "region of", "region in")

_cache: dict[str, dict | None] = {}
_lock = threading.Lock()


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().strip()


def _from_catalogue(d: dict) -> dict:
    return {
        "name": d["name"], "country": d["country"], "countryCode": d["countryCode"], "region": d["region"],
        "lat": d["lat"], "lon": d["lon"], "timezone": d["timezone"],
        "searchCentres": d.get("searchCentres", []), "kind": "place",
        "source": "Yatra catalogue (coordinates from Wikipedia)",
    }


def country_from_text(text: str) -> tuple[str, str]:
    """(country name, code) mentioned in a description like 'Town in Himachal Pradesh, India'."""
    lowered = text.lower()
    for name, code in COUNTRY_CODES.items():
        if re.search(rf"\b{re.escape(name)}\b", lowered):
            return name.title(), code
    for state in INDIAN_STATES:
        if state in lowered:
            return "India", "IN"
    return "", ""


def _region_from_text(text: str) -> str:
    match = re.search(r"\b(?:in|of)\s+([A-Z][\w\s-]+?),\s+[A-Z]", text)
    return match.group(1).strip() if match else ""


def _nearby_catalogue(lat: float, lon: float, limit: int = 5) -> list[dict]:
    ranked = sorted(destinations(), key=lambda d: distance_km(lat, lon, d["lat"], d["lon"]))
    return [d for d in ranked if distance_km(lat, lon, d["lat"], d["lon"]) < 450][:limit]


def _region(name: str, lat: float | None, lon: float | None, country: str, code: str) -> dict:
    inside = destinations_in(name) or (_nearby_catalogue(lat, lon) if lat is not None else [])
    return {"name": name, "country": country, "countryCode": code, "region": name, "lat": lat, "lon": lon,
            "timezone": "", "kind": "region", "suggestions": [d["name"] for d in inside][:6],
            "searchCentres": [], "source": "Wikipedia (live)"}


def _from_wikipedia(query: str) -> dict | None:
    hit = wiki.search_place(query)
    if hit is None:
        return None
    description = hit["description"]
    country, code = country_from_text(description)
    if not code:
        country, code = country_from_text(hit["title"])
    if any(w in description.lower() for w in REGION_WORDS):
        return _region(hit["title"], hit["lat"], hit["lon"], country, code)
    return {
        "name": re.sub(r",.*$|\s*\(.*\)$", "", hit["title"]), "country": country, "countryCode": code,
        "region": _region_from_text(description), "lat": hit["lat"], "lon": hit["lon"], "timezone": "",
        "searchCentres": [], "kind": "place", "source": "Wikipedia (live)",
    }


def _from_open_meteo(query: str) -> dict | None:
    data = get_json(GEOCODE_URL, {"name": query, "count": 10, "language": "en", "format": "json"})
    results = data.get("results") or []
    exact = [r for r in results if _plain(r["name"]) == _plain(query)] or results
    if not exact:
        return None
    rank = {"PPLC": 3, "PPLA": 2, "PPLA2": 1}
    best = max(exact, key=lambda r: (rank.get(r.get("feature_code"), 0), r.get("population") or 0))
    return {
        "name": best["name"], "country": best.get("country", ""), "countryCode": best.get("country_code", ""),
        "region": best.get("admin1", ""), "lat": best["latitude"], "lon": best["longitude"],
        "timezone": best.get("timezone", ""), "searchCentres": [], "kind": "place",
        "source": "Open-Meteo geocoding (live)",
    }


def wikipedia_place(query: str) -> dict | None:
    """The best-known place Wikipedia finds for a name (fallback when the map search fails)."""
    found = _from_wikipedia(query)
    if found is None:
        found = _from_open_meteo(query)
    return found


def geocode(place: str) -> dict | None:
    """Resolve a place name for tools (the assistant's lookups, the destination pages).
    Uses the same destination resolver as trip planning. When several places fit, the most
    relevant one is returned; trip planning asks the traveller instead."""
    from services import destination_resolver as resolver

    query = (place or "").strip()
    if not query:
        return None
    key = _plain(query)
    with _lock:
        if key in _cache:
            return _cache[key]
    result = resolver.resolve(query)
    if result["status"] == "unavailable":
        raise ToolError(result["message"])
    found = result["place"] or (result["candidates"][0] if result["status"] == "choose" else None)
    with _lock:
        _cache[key] = found
    return found


def require_place(place: str) -> dict:
    found = geocode(place)
    if found is None:
        raise ToolError(f"could not find a place called {place!r}")
    return found


def road_travel_minutes(road_km: float) -> int:
    """Estimated door-to-door time for a known road distance inside a city (~22 km/h average
    city speed, 40 km/h beyond 25 km, plus 10 minutes to find transport)."""
    speed = 22 if road_km <= 25 else 40
    return int(round((10 + road_km / speed * 60) / 5)) * 5


def local_travel_minutes(km: float) -> int:
    """Estimated door-to-door time inside a city: road distance ~1.35x straight line, ~22 km/h
    average city speed (40 km/h beyond 25 km), plus 10 minutes to find transport."""
    road = km * 1.35
    speed = 22 if road <= 25 else 40
    minutes = 10 + road / speed * 60
    return int(round(minutes / 5)) * 5


TRANSPORT_MODES = ("flight", "train", "bus", "car")
MODE_LABELS = {"flight": "flight", "train": "train", "bus": "bus", "car": "car or taxi", "none": "local transport"}


def choose_mode(km: float, preferred: str | None = None, style: str = "mid") -> str:
    """How to get between two cities: the traveller's preference when it is practical,
    otherwise by distance and accommodation level."""
    if km < 30:
        return "none"
    if preferred == "flight" and km >= 150:
        return "flight"
    if preferred in ("train", "bus", "car") and km <= 1500:
        return preferred
    if km <= 350:
        return "car" if style == "luxury" else "train"
    if km <= 750 and style == "budget":
        return "train"
    return "flight"


def journey(km: float, mode: str) -> dict:
    """Estimated door-to-door hours for one way (flights include airport time)."""
    hours = {
        "none": 0.0,
        "flight": km / 650 + 2.5,
        "train": km * 1.25 / 50 + 0.5,
        "bus": km * 1.3 / 45 + 0.5,
        "car": km * 1.3 / 55,
    }[mode]
    return {"mode": mode, "label": MODE_LABELS[mode], "hours": round(hours, 1), "km": round(km)}


def intercity_travel(km: float, preferred: str | None = None, style: str = "mid") -> dict:
    """Most likely way to cover the distance, with an estimated duration."""
    if km < 1:
        return {"mode": "none", "label": MODE_LABELS["none"], "hours": 0, "km": 0}
    return journey(km, choose_mode(km, preferred, style))
