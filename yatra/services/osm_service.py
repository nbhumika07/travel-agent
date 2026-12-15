"""Real places to stay and eat from OpenStreetMap (live).

Main source: Nominatim, OpenStreetMap's search service. It answers in about a second
for a keyword ("hotel", "restaurant") inside a box around a point. Its usage policy
allows at most one request per second, so requests are spaced out.
Fallback: the Overpass API (same data, often much slower).

OpenStreetMap gives names, positions and sometimes stars, cuisine, vegetarian options,
opening hours, website and phone. It has NO prices or availability: Yatra never
invents those.
"""
from __future__ import annotations

import threading
import time

from utils.errors import ToolError
from services.providers import reservation_url
from services.http_client import get_json
from utils.geo_math import distance_km

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
NOMINATIM_GAP_SECONDS = 1.1
OVERPASS_TIMEOUT_SECONDS = 40

STAY_TYPES = {"hotel": "Hotel", "guest_house": "Guest house", "hostel": "Hostel", "apartment": "Apartment",
              "motel": "Motel", "resort":"Resort", "chalet":"Chalet", "homestay":"Homestay", "villa":"Villa"}
FOOD_TYPES = {"restaurant": "Restaurant", "cafe": "Café", "fast_food": "Quick bites", "food_court": "Food court"}
OSM_KINDS = {"n": "node", "w": "way", "r": "relation"}

STAY_KEYWORDS = ("hotel", "hostel", "guest house")
FOOD_KEYWORDS = ("restaurant", "cafe")
STAY_BOX_DEGREES = 0.03   # about 3 km each way
FOOD_BOX_DEGREES = 0.012  # about 1.3 km each way

_gap_lock = threading.Lock()
_last_request = 0.0


def _place(osm_type: str, osm_id: int, lat: float, lon: float, kind: str, value: str, name: str,
           tags: dict, address: str | None) -> dict | None:
    name = (name or "").strip()
    if not name:
        return None
    stars = str(tags.get("stars", ""))
    return {
        "id": f"osm:{osm_type[0]}{osm_id}",
        "name": name,
        "lat": float(lat),
        "lon": float(lon),
        "reservationUrl": reservation_url(f"osm:{osm_type[0]}{osm_id}", tags),
        "agency": (kind, value) in {("shop", "travel_agency"), ("office", "travel_agent"), ("office", "tour_operator")},
        "stay": value if kind == "tourism" and value in STAY_TYPES else None,
        "food": value if kind == "amenity" and value in FOOD_TYPES else None,
        "stars": int(stars[0]) if stars[:1].isdigit() else None,
        "cuisine": [c.strip().replace("_", " ") for c in str(tags.get("cuisine", "")).split(";") if c.strip()][:4],
        "vegetarian": {"only": "Vegetarian only", "yes": "Vegetarian options"}.get(tags.get("diet:vegetarian", "")),
        "openingHours": tags.get("opening_hours"),
        "website": next((u for u in (tags.get("website"), tags.get("contact:website"))
                         if isinstance(u, str) and u.startswith(("https://", "http://"))), None),
        "amenities": [label for key, label in (("internet_access", "Wi-Fi"), ("wheelchair", "Wheelchair access"),
                                               ("parking", "Parking"), ("swimming_pool", "Pool"))
                      if tags.get(key) in (("wlan",) if key == "internet_access" else ("yes",))],
        "phone": tags.get("phone") or tags.get("contact:phone"),
        "address": address,
        "fullAddress": address,
        "brand": bool(tags.get("brand:wikidata")),
        "url": f"https://www.openstreetmap.org/{OSM_KINDS[osm_type[0]]}/{osm_id}",
    }


# ---- Nominatim ---------------------------------------------------------------------

def _wait_turn() -> None:
    global _last_request
    with _gap_lock:
        pause = NOMINATIM_GAP_SECONDS - (time.monotonic() - _last_request)
        if pause > 0:
            time.sleep(pause)
        _last_request = time.monotonic()


def _short_address(display_name: str, name: str) -> str | None:
    """Street and area from Nominatim's full address ("Amer Road, Ramganj")."""
    parts = [p.strip() for p in display_name.split(",")]
    if parts and parts[0] == name:
        parts = parts[1:]
    return ", ".join(parts[:2]) or None


def _full_address(display_name: str, name: str) -> str | None:
    """Street, area, city, state and postcode, without the repeated municipal names."""
    parts = [p.strip() for p in display_name.split(",") if p.strip()]
    if parts and parts[0] == name:
        parts = parts[1:]
    keep: list[str] = []
    for part in parts:
        lowered = part.lower()
        if "municipal" in lowered or "tehsil" in lowered or part in keep or lowered == "india":
            continue
        keep.append(part)
    return ", ".join(keep[:5]) or None


def _nominatim(keyword: str, lat: float, lon: float, box: float) -> list[dict]:
    _wait_turn()
    rows = get_json(NOMINATIM_URL, {
        "q": keyword, "format": "jsonv2", "limit": 40, "extratags": 1, "bounded": 1,
        "viewbox": f"{lon - box},{lat + box},{lon + box},{lat - box}",
    }, attempts=1)
    if not isinstance(rows, list):
        raise ToolError("Nominatim returned an unexpected answer")
    places = []
    for row in rows:
        place = _place(row["osm_type"], row["osm_id"], row["lat"], row["lon"], row.get("category", ""),
                       row.get("type", ""), row.get("name", ""), row.get("extratags") or {},
                       _short_address(row.get("display_name", ""), row.get("name", "")))
        if place:
            place["fullAddress"] = _full_address(row.get("display_name", ""), row.get("name", ""))
            places.append(place)
    return places


def _fetch_nominatim(stay_centre: tuple[float, float], food_centres: list[tuple[float, float]]) -> list[dict]:
    places: list[dict] = []
    for keyword in STAY_KEYWORDS:
        places += _nominatim(keyword, *stay_centre, STAY_BOX_DEGREES)
    for lat, lon in food_centres:
        places += _nominatim("restaurant", lat, lon, FOOD_BOX_DEGREES)
    places += _nominatim("cafe", *stay_centre, STAY_BOX_DEGREES)
    return places


def attraction_details(lat: float, lon: float, box: float = 0.05) -> list[dict]:
    """Named tourist attractions around a point, with address, opening hours and fee tags
    where OpenStreetMap has them. Used to add addresses to Wikipedia's attractions."""
    _wait_turn()
    rows = get_json(NOMINATIM_URL, {
        "q": "attraction", "format": "jsonv2", "limit": 40, "extratags": 1, "bounded": 1,
        "viewbox": f"{lon - box},{lat + box},{lon + box},{lat - box}",
    }, attempts=1)
    if not isinstance(rows, list):
        raise ToolError("Nominatim returned an unexpected answer")
    found = []
    for row in rows:
        name = (row.get("name") or "").strip()
        if len(name) < 3:
            continue
        tags = row.get("extratags") or {}
        found.append({
            "id": f"osm:{row['osm_type'][0]}{row['osm_id']}",
            "name": name,
            "lat": float(row["lat"]),
            "lon": float(row["lon"]),
            "address": _full_address(row.get("display_name", ""), name),
            "openingHours": tags.get("opening_hours"),
            "fee": {"yes": True, "no": False}.get(tags.get("fee", "")),
            "historic": tags.get("historic"),
            "notable": bool(tags.get("wikidata") or tags.get("wikipedia") or tags.get("wikipedia:en")),
            "url": f"https://www.openstreetmap.org/{OSM_KINDS[row['osm_type'][0]]}/{row['osm_id']}",
        })
    return found


PLACE_TYPES = {
    ("shop", "confectionery"): "Sweets and chocolate shop", ("shop", "chocolate"): "Chocolate shop",
    ("shop", "bakery"): "Bakery", ("shop", "tea"): "Tea shop", ("shop", "gift"): "Gift shop",
    ("shop", "craft"): "Crafts shop", ("shop", "clothes"): "Clothes shop", ("shop", "jewelry"): "Jewellery shop",
    ("shop", "mall"): "Shopping mall", ("amenity", "marketplace"): "Market", ("tourism", "viewpoint"): "Viewpoint",
    ("leisure", "park"): "Park", ("leisure", "garden"): "Garden", ("tourism", "museum"): "Museum",
    ("tourism", "attraction"): "Attraction", ("natural", "beach"): "Beach", ("natural", "water"): "Lake",
    ("natural", "peak"): "Hill or peak", ("amenity", "place_of_worship"): "Place of worship",
    ("historic", "fort"): "Fort", ("historic", "castle"): "Palace or fort", ("tourism", "zoo"): "Zoo",
    ("amenity", "restaurant"): "Restaurant", ("amenity", "cafe"): "Café", ("amenity", "ice_cream"): "Ice cream",
    ("amenity", "fast_food"): "Quick bites", ("tourism", "hotel"): "Hotel", ("tourism", "gallery"): "Art gallery",
    ("tourism", "theme_park"): "Theme park", ("leisure", "nature_reserve"): "Nature reserve",
}


def search(query: str, lat: float, lon: float, box: float = 0.06, limit: int = 15) -> list[dict]:
    """Real, named places near a point that match a keyword ("chocolate", "viewpoint") or a
    name ("Moddy's"), from OpenStreetMap. Only what the map lists: no prices or ratings."""
    _wait_turn()
    rows = get_json(NOMINATIM_URL, {
        "q": query, "format": "jsonv2", "limit": limit, "extratags": 1, "bounded": 1,
        "viewbox": f"{lon - box},{lat + box},{lon + box},{lat - box}",
    }, attempts=1)
    if not isinstance(rows, list):
        raise ToolError("Nominatim returned an unexpected answer")
    found, seen = [], set()
    for row in rows:
        name = (row.get("name") or "").strip()
        if len(name) < 3 or name.lower() in seen:
            continue
        seen.add(name.lower())
        tags = row.get("extratags") or {}
        category, kind = row.get("category", ""), row.get("type", "")
        found.append({
            "id": f"osm:{row['osm_type'][0]}{row['osm_id']}",
            "name": name,
            "type": PLACE_TYPES.get((category, kind)) or kind.replace("_", " ").capitalize(),
            "lat": float(row["lat"]),
            "lon": float(row["lon"]),
            "address": _full_address(row.get("display_name", ""), name),
            "openingHours": tags.get("opening_hours"),
            "website": next((u for u in (tags.get("website"), tags.get("contact:website"), tags.get("url"))
                             if isinstance(u, str) and u.startswith(("https://","http://"))), None),
            "phone": tags.get("phone") or tags.get("contact:phone"),
            "cuisine": [c.strip().replace("_", " ") for c in str(tags.get("cuisine", "")).split(";") if c.strip()][:3],
            "fee": {"yes": True, "no": False}.get(tags.get("fee", "")),
            "url": f"https://www.openstreetmap.org/{OSM_KINDS[row['osm_type'][0]]}/{row['osm_id']}",
            "source": "OpenStreetMap (live)",
        })
    return found


# ---- Overpass (fallback) ---------------------------------------------------------------

def _fetch_overpass(stay_centre: tuple[float, float], food_centres: list[tuple[float, float]]) -> list[dict]:
    lat, lon = stay_centre
    parts = [f'nwr(around:3000,{lat:.5f},{lon:.5f})["tourism"~"^(hotel|guest_house|hostel|apartment|motel|resort|chalet|homestay|villa)$"]["name"];']
    for f_lat, f_lon in food_centres:
        parts.append(f'nwr(around:1200,{f_lat:.5f},{f_lon:.5f})["amenity"~"^(restaurant|cafe|fast_food)$"]["name"];')
    query = "[out:json][timeout:35];(" + "".join(parts) + ");out center tags 400;"
    data = get_json(OVERPASS_URL, {"data": query}, attempts=1, timeout=OVERPASS_TIMEOUT_SECONDS)
    if not isinstance(data, dict) or "elements" not in data:
        raise ToolError("Overpass returned an unexpected answer")
    places = []
    for e in data["elements"]:
        tags = e.get("tags") or {}
        e_lat = e.get("lat", (e.get("center") or {}).get("lat"))
        e_lon = e.get("lon", (e.get("center") or {}).get("lon"))
        if e_lat is None:
            continue
        kind, value = ("tourism", tags["tourism"]) if "tourism" in tags else ("amenity", tags.get("amenity", ""))
        street = " ".join(x for x in (tags.get("addr:housenumber"), tags.get("addr:street")) if x) or None
        name = tags.get("name:en") if len(tags.get("name:en", "")) <= len(tags.get("name", "")) + 8 else None
        place = _place(e["type"], e["id"], e_lat, e_lon, kind, value, name or tags.get("name", ""), tags, street)
        if place:
            places.append(place)
    return places


def fetch(stay_centre: tuple[float, float], food_centres: list[tuple[float, float]]) -> list[dict]:
    """Stays around `stay_centre` and places to eat around each food centre, de-duplicated."""
    try:
        places = _fetch_nominatim(stay_centre, food_centres)
    except ToolError as first:
        try:
            places = _fetch_overpass(stay_centre, food_centres)
        except ToolError as second:
            raise ToolError(f"OpenStreetMap did not respond ({first}; {second})")
    seen_ids, seen_names, unique = set(), set(), []
    for place in places:
        key = place["name"].lower()
        if place["id"] in seen_ids or key in seen_names:
            continue
        seen_ids.add(place["id"])
        seen_names.add(key)
        unique.append(place)
    return unique


GENERIC_STAY_NAMES = ("hotel", "hostel", "guest house", "girls hostel", "boys hostel", "pg", "paying guest")
MEAT_WORDS = ("chicken", "mutton", "fish", "meat", "kebab", "kabab", "non veg", "non-veg", "nonveg", "egg",
              "seafood", "beef", "pork", "sajji", "tandoori chicken")


def looks_like_meat(place: dict) -> bool:
    """Name or cuisine tags clearly about meat (used to keep such places out of vegetarian picks)."""
    text = f"{place['name']} {' '.join(place.get('cuisine') or [])}".lower()
    return any(word in text for word in MEAT_WORDS)


def is_generic_stay(place: dict) -> bool:
    return place["name"].lower().split(",")[0].strip() in GENERIC_STAY_NAMES


# ---- choosing --------------------------------------------------------------------------

# Which kinds of stay suit each accommodation level, best first.
STYLE_FIT = {
    "budget": lambda p: 0 if p["stay"] in ("hostel", "guest_house") or (p["stars"] or 9) <= 2 else 1,
    "mid": lambda p: 0 if p["stay"] == "hotel" and p["stars"] in (None, 3) and not p["brand"] else (
        1 if p["stay"] not in ("hostel",) else 2),
    "luxury": lambda p: 0 if (p["stars"] or 0) >= 4 or (p["stay"] == "hotel" and p["brand"]) else (
        1 if p["stay"] == "hotel" else 2),
}


def _detail(p: dict) -> int:
    """Places with more details on the map are usually better known and easier to check."""
    return -sum(bool(p[k]) for k in ("stars", "website", "phone", "address", "openingHours", "cuisine", "vegetarian"))


def pick_stays(places: list[dict], centre: tuple[float, float], style: str, limit: int = 6) -> list[dict]:
    """Real stays near the sights, the ones matching the accommodation level first."""
    stays = []
    for p in places:
        if not p["stay"] or is_generic_stay(p):
            continue
        stays.append({
            **p,
            "distanceKm": round(distance_km(centre[0], centre[1], p["lat"], p["lon"]), 1),
            "typeLabel": f"{p['stars']}-star hotel" if p["stars"] and p["stay"] == "hotel" else STAY_TYPES[p["stay"]],
            "fitsStyle": STYLE_FIT[style](p) == 0,
        })
    stays.sort(key=lambda p: (STYLE_FIT[style](p), p["distanceKm"], _detail(p)))
    return stays[:limit]


def pick_food(places: list[dict], centre: tuple[float, float], used: set[str], limit: int = 4) -> list[dict]:
    """Real places to eat near one day's sights, not repeated from earlier days."""
    food = []
    for p in places:
        if not p["food"] or p["id"] in used or p["name"].lower() in ("restaurant", "cafe"):
            continue
        km = distance_km(centre[0], centre[1], p["lat"], p["lon"])
        if km > 1.5:
            continue
        food.append({**p, "distanceKm": round(km, 1), "typeLabel": FOOD_TYPES[p["food"]]})
    food.sort(key=lambda p: (p["food"] == "fast_food", _detail(p), p["distanceKm"]))
    chosen = food[:limit]
    used.update(p["id"] for p in chosen)
    return chosen


def travel_agencies(lat: float, lon: float) -> list[dict]:
    """Keep only explicitly classified businesses in the destination area."""
    return [p for p in _nominatim("travel agency", lat, lon, 0.12) if p.get("agency")]
