"""Destination facts, images and nearby attractions from Wikipedia (live).

Attractions come from Wikipedia's geosearch: real places with articles near the destination.
Each is classified from its title and short description; non-visitable places (schools,
hospitals, constituencies, stations...) are dropped.
"""
from __future__ import annotations

import re
import threading

from services.http_client import get_json
from utils.geo_math import distance_km

API = "https://en.wikipedia.org/w/api.php"
PAGE_URL = "https://en.wikipedia.org/wiki/"

_cache: dict[str, dict | None] = {}
_lock = threading.Lock()

# (category, keywords) checked against "title + description", first match wins.
CATEGORIES: list[tuple[str, tuple[str, ...]]] = [
    ("entertainment", ("cinema", "theatre", "theater", "amusement", "opera house")),
    ("fort", ("fort", "fortress", "citadel", "castle")),
    ("palace", ("palace", "mahal", "haveli")),
    ("museum", ("museum", "gallery", "art centre")),
    ("religious", ("temple", "mandir", "mosque", "masjid", "church", "cathedral", "gurdwara", "monastery",
                   "gompa", "shrine", "stupa", "dargah", "basilica", "pagoda", "wat ", "synagogue", "ghat")),
    ("wildlife", ("zoo", "national park", "wildlife sanctuary", "bird sanctuary", "tiger reserve", "aquarium")),
    ("beach", ("beach",)),
    ("nature", ("lake", "waterfall", "falls", "hill", "peak", "valley", "island", "cave", "lagoon", "river")),
    ("garden", ("garden", "park")),
    ("market", ("market", "bazaar", "chowk", "chaupar", "square", "mall", "souk")),
    ("landmark", ("observatory", "world heritage", "unesco", "monument", "tomb", "mausoleum", "stepwell",
                  "step well", "baori", "gate", "tower", "minar", "memorial", "bridge", "promenade", "landmark")),
]
EXCLUDE = ("school", "college", "university", "hospital", "constituency", "district", "station", "village",
           "agency", "organization", "organisation", "foundation", "bombing", "attack", "stadium", "cricket",
           "institute", "assembly", "residence", "company", "airport", "resort", "neighbourhood", "neighborhood",
           "region", "suburb", "locality", "club", "hotel", "office", "ministry", "court", "railway",
           "metro", "bus ", "road", "highway", "election", "census", "town in", "city in", "capital of",
           "legislative", "headquarters", "film", "novel", "battle")
INDOOR = {"museum", "religious", "palace", "entertainment"}

# Typical visit length (minutes) and an estimated entry fee per person in INR at Indian price
# levels (multiplied by a destination cost level later). Estimates, not quoted prices.
VISIT_MINUTES = {"fort": 150, "palace": 120, "museum": 120, "religious": 60, "wildlife": 120, "beach": 150,
                 "nature": 90, "garden": 75, "market": 90, "landmark": 60, "entertainment": 150}
# Typical fees for Indian residents at Indian monuments (ASI and state sites charge roughly
# ₹25-200; private palaces more). Foreign visitors often pay several times as much.
ENTRY_FEE_INR = {"fort": 150, "palace": 250, "museum": 100, "religious": 0, "wildlife": 200, "beach": 0,
                 "nature": 50, "garden": 30, "market": 0, "landmark": 50, "entertainment": 250}

INTEREST_CATEGORIES = {
    "heritage": {"fort", "palace", "landmark"}, "culture": {"museum", "palace", "landmark"},
    "spiritual": {"religious"}, "nature": {"nature", "garden", "wildlife"}, "mountains": {"nature"},
    "beaches": {"beach"}, "adventure": {"fort", "nature"}, "food": {"market"}, "shopping": {"market"},
    "nightlife": {"entertainment", "market"}, "relaxation": {"garden", "beach", "nature"},
    "wildlife": {"wildlife"},
}


THUMB_WIDTHS = (250, 330, 500, 960, 1280)  # widths Wikimedia keeps ready-made thumbnails for


def thumb(url: str | None, width: int) -> str | None:
    """The same Wikimedia thumbnail at another standard width ("/960px-" -> "/330px-"), so a
    300-pixel card never downloads a 960-pixel image."""
    if not url or "/thumb/" not in url:
        return url
    size = min(THUMB_WIDTHS, key=lambda w: (w < width, abs(w - width)))
    return re.sub(r"/\d+px-", f"/{size}px-", url, count=1)


def clean_extract(text: str) -> str:
    """Drop pronunciation/transliteration parentheses that Wikipedia intros start with."""
    text = re.sub(r"\s*\([^()]*(?:IPA|pronounced|ISO 15919|[ɐ-ʯ̀-ͯऀ-෿])[^()]*\)", "", text)
    text = re.sub(r"\s*\(\s*[;,]?\s*\)", "", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _page_card(page: dict) -> dict:
    thumb = (page.get("thumbnail") or {}).get("source")
    coords = (page.get("coordinates") or [{}])[0]
    return {
        "title": page["title"],
        "description": page.get("description") or "",
        "extract": clean_extract(page.get("extract") or ""),
        "image": thumb,
        "url": PAGE_URL + page["title"].replace(" ", "_"),
        "lat": coords.get("lat"),
        "lon": coords.get("lon"),
    }


def destination_cards(titles: list[str]) -> dict[str, dict | None]:
    """Description, intro, image and coordinates for many titles (cached, 20 per request)."""
    result: dict[str, dict | None] = {}
    missing = []
    with _lock:
        for title in titles:
            if title in _cache:
                result[title] = _cache[title]
            else:
                missing.append(title)
    for start in range(0, len(missing), 20):
        batch = missing[start:start + 20]
        data = get_json(API, {
            "action": "query", "format": "json", "formatversion": 2, "redirects": 1,
            "titles": "|".join(batch), "prop": "pageimages|description|extracts|coordinates",
            "exintro": 1, "explaintext": 1, "exsentences": 3, "exlimit": "max", "colimit": "max",
            "pilimit": "max", "piprop": "thumbnail", "pithumbsize": 960,
        })
        query = data.get("query") or {}
        # Map requested titles through normalisation and redirects to the page that answered.
        alias = {t: t for t in batch}
        for step in (query.get("normalized") or []) + (query.get("redirects") or []):
            for requested, current in list(alias.items()):
                if current == step.get("from"):
                    alias[requested] = step.get("to")
        pages = {p["title"]: p for p in query.get("pages") or [] if not p.get("missing")}
        with _lock:
            for requested, final in alias.items():
                page = pages.get(final)
                card = _page_card(page) if page else None
                _cache[requested] = card
                result[requested] = card
    return result


_intro_cache: dict[str, str] = {}
NOW_A_HOTEL = re.compile(
    r"\b(?:converted|now|operates|functions|run|turned)\b[^.]{0,70}\bhotel\b"
    r"|\b(?:heritage|luxury|palace|five-star|5-star)\W{0,2}(?:palace\W{0,2})?hotel\b", re.I)


def intros(titles: list[str]) -> dict[str, str]:
    """The first sentences of each article (cached), 20 titles per request."""
    result = {t: _intro_cache[t] for t in titles if t in _intro_cache}
    missing = [t for t in titles if t not in result]
    for start in range(0, len(missing), 20):
        batch = missing[start:start + 20]
        data = get_json(API, {
            "action": "query", "format": "json", "formatversion": 2, "redirects": 1,
            "prop": "description|extracts", "exintro": 1, "explaintext": 1, "exsentences": 3,
            "exlimit": "max", "titles": "|".join(batch),
        })
        query = data.get("query") or {}
        alias = {t: t for t in batch}
        for step in (query.get("normalized") or []) + (query.get("redirects") or []):
            for requested, current in list(alias.items()):
                if current == step.get("from"):
                    alias[requested] = step.get("to")
        pages = {p["title"]: p for p in query.get("pages") or [] if not p.get("missing")}
        for requested in batch:
            page = pages.get(alias[requested])
            text = clean_extract((page or {}).get("extract") or "")
            _intro_cache[requested] = text
            result[requested] = text
    return result


def first_sentence(text: str, limit: int = 240) -> str:
    sentence = re.split(r"(?<=[a-z0-9)\]])\.\s", text.replace("\n", " "), maxsplit=1)[0].strip()
    sentence = sentence if sentence.endswith(".") else sentence + "."
    return sentence if len(sentence) <= limit else sentence[: limit - 1].rsplit(" ", 1)[0] + "…"


def is_now_a_hotel(intro: str) -> bool:
    return bool(NOW_A_HOTEL.search(intro or ""))


def destination_info(title: str) -> dict | None:
    return destination_cards([title]).get(title)


NOT_A_PLACE = ("topics referred to", "disambiguation", "film", "actor", "actress", "singer", "cricketer",
               "politician", "novel", "song", "album", "company", "television", "franchise", "game show", "born ")


def search_place(query: str) -> dict | None:
    """The best-known place Wikipedia finds for `query`: the first search result that has
    coordinates and is not a person, film, disambiguation page and so on."""
    data = get_json(API, {
        "action": "query", "format": "json", "formatversion": 2, "generator": "search",
        "gsrsearch": query, "gsrlimit": 5, "gsrnamespace": 0, "prop": "coordinates|description",
        "colimit": "max",
    })
    pages = sorted((data.get("query") or {}).get("pages") or [], key=lambda p: p.get("index", 0))
    # The exact article sometimes has no coordinates (Kasol): keep its name and description,
    # and take the position from the nearest-ranked article that has one (Parvati Valley).
    named = next((p for p in pages[:1] if p["title"].lower() == query.strip().lower()
                  and not any(w in (p.get("description") or "").lower() for w in NOT_A_PLACE)), None)
    for page in pages:
        description = page.get("description") or ""
        if not page.get("coordinates") or any(w in description.lower() for w in NOT_A_PLACE):
            continue
        coords = page["coordinates"][0]
        if named and named is not page:
            return {"title": named["title"], "description": named.get("description") or description,
                    "lat": coords["lat"], "lon": coords["lon"], "approximate": True}
        return {"title": page["title"], "description": description, "lat": coords["lat"], "lon": coords["lon"]}
    return None


def classify(title: str, description: str) -> str | None:
    text = f" {title} {description} ".lower()
    title_l = title.lower()
    if "hotel" in title_l or "resort" in title_l:
        return None
    for word in EXCLUDE:
        # Excluded words only count in the description, or in the title when the title has no
        # strong attraction keyword ("Rambagh Palace" stays even though it is now a hotel).
        if word in description.lower() or (word in title_l and not re.search(
                r"palace|fort|mahal|temple|museum|garden|park|lake|beach|market|bazaar", title_l)):
            return None
    for category, words in CATEGORIES:
        if any(w in text for w in words):
            return category
    return None


GENERIC_WORDS = {"palace", "temple", "museum", "garden", "gardens", "park", "fort", "mandir", "the", "and",
                 "lake", "market", "city", "old", "new", "great", "national"}


def _name_words(name: str, city: str) -> set[str]:
    words = set(re.findall(r"[a-z]{4,}", name.lower()))
    return words - GENERIC_WORDS - set(re.findall(r"[a-z]{4,}", city.lower()))


def _geosearch(lat: float, lon: float, limit: int) -> list[dict]:
    data = get_json(API, {
        "action": "query", "format": "json", "formatversion": 2, "generator": "geosearch",
        "ggscoord": f"{lat}|{lon}", "ggsradius": 10000, "ggslimit": limit,
        "prop": "coordinates|pageimages|description", "colimit": "max", "pilimit": "max",
        "piprop": "thumbnail", "pithumbsize": 480,
    })
    return sorted((data.get("query") or {}).get("pages") or [], key=lambda p: p.get("index", 0))


def attractions(lat: float, lon: float, *, exclude_title: str = "", interests: list[str] | None = None,
                limit: int = 50, extra_centres: list[dict] | None = None) -> list[dict]:
    """Visitable places with Wikipedia articles within 10 km of (lat, lon) and of any extra
    centres (e.g. Amer near Jaipur), ranked for the traveller."""
    pages = _geosearch(lat, lon, limit)
    for centre in extra_centres or []:
        pages += _geosearch(centre["lat"], centre["lon"], max(limit // 2, 20))
    wanted = set()
    for interest in interests or []:
        wanted |= INTEREST_CATEGORIES.get(interest, set())
    places: list[dict] = []
    seen_ids: set[int] = set()
    for page in pages:
        if page["pageid"] in seen_ids:
            continue
        seen_ids.add(page["pageid"])
        card = _page_card(page)
        if card["lat"] is None or card["title"].lower() == exclude_title.lower():
            continue
        category = classify(card["title"], card["description"])
        if category is None:
            continue
        # The same place often has two articles a few metres apart ("Jantar Mantar" and
        # "Jantar Mantar, Jaipur"); neighbouring sights (City Palace beside it) share no name word.
        if any(distance_km(p["lat"], p["lon"], card["lat"], card["lon"]) < 0.2
               and _name_words(p["name"], exclude_title) & _name_words(card["title"], exclude_title)
               for p in places):
            continue
        text = f"{card['title']} {card['description']}".lower()
        score = 1.0 + (3.0 if category in wanted else 0.0) + (1.0 if card["image"] else 0.0)
        score += 2.0 if ("unesco" in text or "world heritage" in text) else 0.0
        score -= page.get("index", 0) * 0.02  # Wikipedia orders by proximity; small tie-break
        places.append({
            "id": f"wiki:{page['pageid']}",
            "name": card["title"],
            "category": category,
            "description": card["description"],
            "image": card["image"],
            "url": card["url"],
            "lat": card["lat"],
            "lon": card["lon"],
            "distanceKm": round(distance_km(lat, lon, card["lat"], card["lon"]), 1),
            "indoor": category in INDOOR,
            "visitMinutes": VISIT_MINUTES[category],
            "entryFeeInr": ENTRY_FEE_INR[category],
            "matchesInterests": category in wanted,
            "score": round(score, 2),
            "source": "Wikipedia (live)",
        })
    places.sort(key=lambda p: p["score"], reverse=True)
    return places
