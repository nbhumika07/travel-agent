"""Destination resolution: turns what the traveller typed ("Blr", "the Pink City", "Bilaspur",
"Manali, Himachal Pradesh") into ONE verified place before any agent starts work.

Every lookup goes through the same steps, most reliable first:

1. Normalise the text (case, accents, spaces, punctuation) and split off a qualifier
   ("Aurangabad, Bihar" -> name "Aurangabad", qualifier "Bihar").
2. A reference chosen earlier by the traveller ("osm:r364155|Hamirpur|...") is used as is.
3. Regions: states, countries and areas ("Himachal", "down south") -> the places inside them.
4. Verified names: the catalogue (data/destinations.json) and the alias list
   (data/destination_aliases.json): former names, local names, nicknames, airport codes.
   A nickname shared by several places, or a catalogue name shared with another well-known
   place, is never picked silently.
5. Spelling mistakes: close matches against those verified names.
6. Geographic search (OpenStreetMap Nominatim, live) for everything else, with state and
   country for each match. Matches are grouped, ranked and checked for ambiguity.
7. Wikipedia search as a fallback when Nominatim does not answer.

The result says how sure it is:
- high: resolved, planning can start;
- medium: one likely place, but the traveller should confirm it (alternatives exist, or the
  match came from a spelling correction);
- low: several real places fit equally, or nothing fits: the traveller must choose.

The verified place carries an id, the user's original text, its region and country and
coordinates. Agents receive this object and never look the name up again.
"""
from __future__ import annotations

import difflib
import json
import re
import threading
import unicodedata
from functools import lru_cache
from pathlib import Path

from services import catalog_service as catalog
from services.http_client import get_json
from utils.errors import ToolError
from utils.geo_math import distance_km

ALIASES_FILE = Path(__file__).resolve().parents[1] / "data" / "destination_aliases.json"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

# Nominatim address types that can be the base of a trip, with a weight: a city named X
# is a likelier meaning than a village or a tehsil named X.
SETTLEMENT_WEIGHTS = {
    "city": 1.15, "town": 1.0, "municipality": 0.95, "state_district": 0.95, "county": 0.85,
    "district": 0.9, "suburb": 0.6, "village": 0.75, "hamlet": 0.5, "island": 0.9,
    "region": 0.9, "province": 0.9,
}
REGION_TYPES = {"state", "country", "province", "region"}
CHOOSE_RATIO = 0.85   # a second place this close in relevance: ask which one
CONFIRM_RATIO = 0.6   # a second place this relevant: confirm the likely one
SPELLING_SURE = 0.9
SPELLING_MAYBE = 0.78

_cache: dict[str, dict] = {}
_lock = threading.Lock()


# ---- data ------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _data() -> dict:
    return json.loads(ALIASES_FILE.read_text(encoding="utf-8"))


def normalise(text: str) -> str:
    """Lower case, no accents, single spaces, no surrounding punctuation."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " and ").replace("’", "'")
    text = re.sub(r"[^\w\s,'-]", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,.-'")
    return re.sub(r"^(the|a)\s+(?=\w+\s+\w)", "", text) if text not in _data()["regions"] else text


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalise(text)).strip("-")


@lru_cache(maxsize=1)
def _known_names() -> dict[str, list[str]]:
    """Every verified name (normalised) -> the catalogue names or alias keys it stands for."""
    names: dict[str, list[str]] = {}
    for d in catalog.destinations():
        for name in {d["name"], d["wikiTitle"], *d.get("aka", [])}:
            names.setdefault(normalise(name), [])
            if d["name"] not in names[normalise(name)]:
                names[normalise(name)].append(d["name"])
    for alias in _data()["aliases"]:
        names.setdefault(normalise(alias), [])
        if f"alias:{alias}" not in names[normalise(alias)]:
            names[normalise(alias)].append(f"alias:{alias}")
    return names


# ---- place objects ---------------------------------------------------------------------

def label(place: dict) -> str:
    """'Jaipur — Rajasthan, India' (state left out when it repeats the name)."""
    where = ", ".join(p for p in (place.get("region"), place.get("country"))
                      if p and p.lower() != place["name"].lower())
    return f"{place['name']} — {where}" if where else place["name"]


def _catalogue_place(d: dict) -> dict:
    return {
        "id": f"catalog:{_slug(d['name'])}", "name": d["name"], "wikiTitle": d["wikiTitle"],
        "country": d["country"], "countryCode": d["countryCode"], "region": d["region"],
        "lat": d["lat"], "lon": d["lon"], "timezone": d["timezone"],
        "searchCentres": d.get("searchCentres", []), "kind": "place",
        "source": "Yatra catalogue (coordinates from Wikipedia)",
    }


def _listed_place(info: dict) -> dict:
    """A place given with its coordinates in the alias file (Coorg, Mussoorie)."""
    curated = catalog.find_destination(info["name"])
    if curated and curated["region"] == info["region"]:
        return _catalogue_place(curated)
    return {
        "id": info.get("id") or f"alias:{_slug(info['name'])}-{_slug(info['region'])}",
        "name": info["name"], "wikiTitle": info.get("wikiTitle", info["name"]), "country": info["country"],
        "countryCode": info["countryCode"], "region": info["region"], "lat": info["lat"], "lon": info["lon"],
        "timezone": info.get("timezone", ""), "searchCentres": [], "kind": "place",
        "note": info.get("note"), "source": "Yatra alias list (coordinates from OpenStreetMap)",
    }


def _target(key: str) -> dict:
    """The place an entry of _known_names() points to."""
    if key.startswith("alias:"):
        to = _data()["aliases"][key[6:]]["to"]
        if isinstance(to, dict):
            return _listed_place(to)
        return _catalogue_place(catalog.find_destination(to))
    return _catalogue_place(catalog.find_destination(key))


def _named(name: str) -> dict:
    """A catalogue name, or a place listed with coordinates in the alias file."""
    curated = catalog.find_destination(name)
    if curated:
        return _catalogue_place(curated)
    entry = _data()["aliases"].get(normalise(name))
    if entry and isinstance(entry["to"], dict):
        return _listed_place(entry["to"])
    raise KeyError(name)


def make_ref(place: dict) -> str:
    """A compact reference to a resolved place, used by the clarification buttons so the
    traveller's choice comes back exactly as chosen, without a second lookup."""
    if place["id"].startswith("catalog:"):
        return place["id"]
    parts = [place["id"], place["name"], place.get("region") or "", place.get("country") or "",
             place.get("countryCode") or "", f"{place['lat']:.5f}", f"{place['lon']:.5f}"]
    return "|".join(p.replace("|", " ") for p in parts)


def from_ref(ref: str) -> dict | None:
    if not ref:
        return None
    if ref.startswith("catalog:"):
        wanted = ref[len("catalog:"):]
        for d in catalog.destinations():
            if _slug(d["name"]) == wanted:
                return _catalogue_place(d)
        return None
    parts = ref.split("|")
    if len(parts) != 7:
        return None
    pid, name, region, country, code, lat, lon = parts
    try:
        lat_f, lon_f = float(lat), float(lon)
    except ValueError:
        return None
    if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180) or not name.strip():
        return None
    curated = catalog.find_destination(name)
    if curated and region == curated["region"]:
        return _catalogue_place(curated)
    return {"id": pid[:60], "name": name[:80], "wikiTitle": name[:80], "country": country[:60],
            "countryCode": code[:2].upper(), "region": region[:60], "lat": lat_f, "lon": lon_f, "timezone": "",
            "searchCentres": [], "kind": "place", "source": "OpenStreetMap (chosen by you)"}


# ---- results ---------------------------------------------------------------------------

def _result(text: str, status: str, confidence: str, *, place: dict | None = None,
            candidates: list[dict] | None = None, matched_by: str = "", message: str = "") -> dict:
    if place is not None:
        place = {**place, "input": text, "matchedBy": matched_by, "confidence": confidence}
        place["label"] = label(place)
    for c in candidates or []:
        c.setdefault("label", label(c))
        c.setdefault("ref", make_ref(c) if c.get("kind", "place") == "place" and c.get("lat") is not None else None)
    return {"input": text, "status": status, "confidence": confidence, "place": place,
            "candidates": candidates or [], "matchedBy": matched_by, "message": message}


def _region_result(text: str, name: str, info: dict, lat=None, lon=None) -> dict:
    inside = []
    states = {s.lower() for s in info.get("states", [])}
    countries = {c.lower() for c in info.get("countries", [])}
    for d in catalog.destinations():
        if d["region"].lower() in states or d["country"].lower() in countries or d["name"] in info.get("names", []):
            inside.append(_catalogue_place(d))
    if len(states) > 1:
        # A few from each state rather than the first eight from one.
        by_state: dict[str, list[dict]] = {}
        for place in inside:
            by_state.setdefault(place["region"], []).append(place)
        mixed = []
        while any(by_state.values()):
            for group in by_state.values():
                if group:
                    mixed.append(group.pop(0))
        inside = mixed
    if not inside and lat is not None:
        ranked = sorted(catalog.destinations(), key=lambda d: distance_km(lat, lon, d["lat"], d["lon"]))
        inside = [_catalogue_place(d) for d in ranked if distance_km(lat, lon, d["lat"], d["lon"]) < 300][:5]
    country = (info.get("countries") or ["India" if states else ""])[0]
    region = {"id": f"region:{_slug(name)}", "name": name, "country": country, "countryCode": "",
              "region": name, "lat": lat, "lon": lon, "timezone": "", "kind": "region",
              "suggestions": [p["name"] for p in inside][:8], "searchCentres": [], "source": "Yatra region list"}
    return _result(text, "region", "high", place=region, candidates=inside[:8], matched_by="region")


# ---- lookups ---------------------------------------------------------------------------

def _split_qualifier(norm: str) -> tuple[str, str]:
    if "," in norm:
        name, _, rest = norm.partition(",")
        return name.strip(), rest.strip(" ,")
    match = re.fullmatch(r"(.+?)\s+in\s+(.+)", norm)
    if match and match.group(2) in set(_data()["regions"]) | {normalise(d["region"]) for d in catalog.destinations()}:
        return match.group(1).strip(), match.group(2).strip()
    return norm, ""


def _fits(place: dict, qualifier: str) -> bool:
    if not qualifier:
        return True
    where = normalise(f"{place.get('region', '')} {place.get('country', '')}")
    region_alias = (_data()["regions"].get(qualifier) or {}).get("name")
    words = [w.strip() for w in qualifier.split(",") if w.strip()]
    return all(w in where or (region_alias and normalise(region_alias) in where) for w in words)


def _verified(name: str) -> list[dict]:
    keys = _known_names().get(name, [])
    seen, places = set(), []
    for key in keys:
        place = _target(key)
        if place["id"] not in seen:
            seen.add(place["id"])
            places.append(place)
    return places


def _spelling(name: str) -> list[tuple[float, dict]]:
    """Verified names that look like a misspelling of `name`, best first, one per place."""
    if len(name) < 4:
        return []
    scored: dict[str, tuple[float, dict]] = {}
    for known in _known_names():
        if len(known) < 4 or abs(len(known) - len(name)) > 3:
            continue
        ratio = difflib.SequenceMatcher(None, name, known).ratio()
        if ratio < 0.6:
            continue
        for place in _verified(known):
            if ratio > scored.get(place["id"], (0, None))[0]:
                scored[place["id"]] = (ratio, place)
    return sorted(scored.values(), key=lambda s: s[0], reverse=True)


def _nominatim(query: str) -> list[dict]:
    from services import osm_service  # shares the one-request-per-second pacing Nominatim asks for

    osm_service._wait_turn()
    data = get_json(NOMINATIM_URL, {"q": query, "format": "jsonv2", "addressdetails": 1, "limit": 8,
                                    "layer": "address", "accept-language": "en"})
    return data if isinstance(data, list) else []


def _from_nominatim(hit: dict) -> dict:
    address = hit.get("address") or {}
    kind = "region" if hit.get("addresstype") in REGION_TYPES else "place"
    return {
        "id": f"osm:{hit['osm_type'][0]}{hit['osm_id']}", "name": hit.get("name") or hit["display_name"].split(",")[0],
        "wikiTitle": hit.get("name") or "", "country": address.get("country", ""),
        "countryCode": (address.get("country_code") or "").upper(),
        "region": address.get("state") or address.get("state_district") or "",
        "district": address.get("state_district") or "", "lat": float(hit["lat"]), "lon": float(hit["lon"]),
        "timezone": "", "searchCentres": [], "kind": kind, "addressType": hit.get("addresstype"),
        "source": "OpenStreetMap Nominatim (live)",
        "_score": (hit.get("importance") or 0.1) * SETTLEMENT_WEIGHTS.get(hit.get("addresstype"), 0.4),
    }


def _group(hits: list[dict]) -> list[dict]:
    """One candidate per (name, state, country): a city and its district are the same answer."""
    groups: dict[tuple, dict] = {}
    for hit in hits:
        if hit.get("addresstype") not in SETTLEMENT_WEIGHTS and hit.get("addresstype") not in REGION_TYPES:
            continue
        place = _from_nominatim(hit)
        key = (normalise(place["name"]), normalise(place["region"]), place["countryCode"])
        best = groups.get(key)
        # Prefer the settlement's own point (a city node) over its district's centre.
        better = best is None or (place["addressType"] in ("city", "town", "village") and
                                  best["addressType"] not in ("city", "town", "village"))
        if better:
            if best:
                place["_score"] = max(place["_score"], best["_score"])
            groups[key] = place
        elif place["_score"] > best["_score"]:
            best["_score"] = place["_score"]
    return sorted(groups.values(), key=lambda p: p["_score"], reverse=True)


def _clean(place: dict) -> dict:
    return {k: v for k, v in place.items() if not k.startswith("_")}


def _geo_search(text: str, query: str, name: str, qualifier: str) -> dict | None:
    """Live search. Returns a result, or None when the service gave nothing usable."""
    hits = _nominatim(query)
    candidates = [p for p in _group(hits) if _fits(p, qualifier)]
    if not candidates:
        return None
    top = candidates[0]
    if top["kind"] == "region":
        states = [top["name"]] if top["addressType"] != "country" else []
        countries = [top["country"]] if top["addressType"] == "country" else []
        return _region_result(text, top["name"], {"states": states, "countries": countries},
                              top["lat"], top["lon"])
    others = [c for c in candidates[1:] if c["kind"] == "place" and c["_score"] >= 0.5 * top["_score"]]
    second = others[0]["_score"] if others else 0
    ratio = second / top["_score"] if top["_score"] else 0
    exact = normalise(top["name"]) == name
    shown = [_clean(c) for c in [top, *others][:5]]
    if ratio >= CHOOSE_RATIO:
        return _result(text, "choose", "low", candidates=shown, matched_by="map search",
                       message=f"There's more than one {top['name'].title() if exact else name.title()}.")
    if ratio >= CONFIRM_RATIO or not exact:
        return _result(text, "confirm", "medium", place=_clean(top), candidates=shown, matched_by="map search")
    return _result(text, "resolved", "high", place=_clean(top), matched_by="map search")


def _wiki_search(text: str, name: str) -> dict | None:
    from services import geo_service  # Wikipedia lookups and region detection live there

    found = geo_service.wikipedia_place(name)  # ToolError: the caller reports it
    if found is None:
        return None
    if found["kind"] == "region":
        return _region_result(text, found["name"], {"states": [found["name"]]}, found["lat"], found["lon"])
    found = {**found, "id": f"wiki:{_slug(found['name'])}", "wikiTitle": found["name"]}
    exact = normalise(found["name"]) == name
    return _result(text, "resolved" if exact else "confirm", "high" if exact else "medium",
                   place=found, candidates=[found] if not exact else [], matched_by="Wikipedia search")


def resolve(text: str, *, ref: str | None = None, network: bool = True) -> dict:
    """Resolve what the traveller typed. See the module docstring for the steps."""
    chosen = from_ref(ref) if ref else None
    if chosen:
        return _result(text or chosen["name"], "resolved", "high", place=chosen, matched_by="your choice")
    norm = normalise(text)
    if not norm:
        return _result(text, "unknown", "low", message="No destination was given.")
    cache_key = f"{norm}|{network}"
    with _lock:
        if cache_key in _cache:
            return {**_cache[cache_key], "input": text}
    result = _resolve(text, norm, network)
    if result["status"] != "unavailable":
        with _lock:
            if len(_cache) >= 512:
                _cache.pop(next(iter(_cache)))
            _cache[cache_key] = result
    return result


def _resolve(text: str, norm: str, network: bool) -> dict:
    data = _data()
    name, qualifier = _split_qualifier(norm)

    # Regions and areas ("Himachal", "down south", "Kerala").
    if not qualifier and name in data["regions"]:
        info = data["regions"][name]
        return _region_result(text, info["name"], info)

    # A nickname that several places share: never guess.
    if not qualifier and name in data["ambiguous"]:
        options = [_named(n) for n in data["ambiguous"][name]]
        return _result(text, "choose", "low", candidates=options, matched_by="nickname",
                       message=f"“{text.strip()}” is a nickname for more than one place.")

    # Verified names: catalogue, former and local names, nicknames, airport codes.
    verified = [p for p in _verified(name) if _fits(p, qualifier)]
    if len(verified) == 1:
        place = verified[0]
        kind = _match_kind(name, place)
        homonyms = [] if qualifier else data["homonyms"].get(name, [])
        if homonyms:
            others = [_listed_place(h) for h in homonyms]
            return _result(text, "confirm", "medium", place=place, candidates=[place, *others], matched_by=kind,
                           message=f"There's also {', '.join(label(o) for o in others)}.")
        return _result(text, "resolved", "high", place=place, matched_by=kind)
    if len(verified) > 1:
        return _result(text, "choose", "low", candidates=verified, matched_by="name")

    # Spelling mistakes against the verified names.
    close = [(r, p) for r, p in _spelling(name) if _fits(p, qualifier)]
    if close and close[0][0] >= SPELLING_SURE and (len(close) == 1 or close[0][0] - close[1][0] >= 0.06):
        return _result(text, "resolved", "high", place=close[0][1], matched_by="spelling")

    # Live geographic search for every other place.
    geo = None
    unavailable = False
    if network:
        try:
            typed = re.sub(r"\s+", " ", text).strip(" ,.?!")
            geo = _geo_search(text, typed, name, qualifier)
        except ToolError:
            unavailable = True
        if geo is None:
            try:
                geo = _wiki_search(text, norm if qualifier else name)
                unavailable = False if geo is not None else unavailable
            except ToolError:
                unavailable = True
    maybe = [p for r, p in close if r >= SPELLING_MAYBE][:3]
    if maybe:
        exact_geo = geo and geo.get("place") and normalise(geo["place"]["name"]) == name
        if exact_geo and geo["status"] == "resolved":
            # A real place with exactly this name exists too (Ajra vs Agra): ask.
            return _result(text, "choose", "low", candidates=[geo["place"], *maybe], matched_by="spelling",
                           message="That name matches more than one place.")
        if not geo or not exact_geo:
            return _result(text, "confirm", "medium", place=maybe[0], candidates=maybe, matched_by="spelling")
    if geo is not None:
        return geo
    if unavailable:
        return _result(text, "unavailable", "low",
                       message="The place search didn't respond, so we couldn't check that destination.")
    if qualifier and _verified(name):
        elsewhere = _verified(name)
        return _result(text, "choose", "low", candidates=elsewhere, matched_by="name",
                       message=f"We couldn't find {name.title()} in {qualifier.title()}.")
    suggestions = [p for r, p in close[:4] if r >= 0.7]
    return _result(text, "unknown", "low", candidates=suggestions, matched_by="",
                   message="We couldn't confidently identify that destination.")


def _match_kind(name: str, place: dict) -> str:
    entry = _data()["aliases"].get(name)
    if entry:
        return entry["kind"]
    return "name" if normalise(place["name"]) == name else "other name"


# ---- reading destinations out of a sentence ---------------------------------------------

NEAR = re.compile(r"\b(?:(?:somewhere|places?|spots?|destinations?|beaches|mountains|towns|cities)\s+(?:near|around|close to|outside)|"
                  r"getaways?\s+(?:near|around|close to|from)|(?:trip|weekend|drive)\s+(?:near|close to))\s+"
                  r"([a-z][\w' -]+?)(?=\s+(?:for|in|under|with|this|next|on)\b|[,.!?]|$)", re.I)
MULTI = re.compile(r"\b(?:covering|cover|visit(?:ing)?|including|both|see|trip to|to)\s+"
                   r"([A-Za-z][\w' -]+?(?:\s*,\s*[A-Za-z][\w' -]+?)*\s+(?:and|&|then|plus)\s+[A-Za-z][\w' -]+?)"
                   r"(?=\s+(?:for|in|under|with|this|next|on|from|starting)\b|[,.!?]|$)", re.I)


def nearby(place: dict, limit: int = 5, max_km: float = 350) -> list[dict]:
    """Catalogue destinations within reach of a place, nearest first."""
    ranked = sorted((d for d in catalog.destinations() if d["name"] != place["name"]),
                    key=lambda d: distance_km(place["lat"], place["lon"], d["lat"], d["lon"]))
    found = []
    for d in ranked:
        km = distance_km(place["lat"], place["lon"], d["lat"], d["lon"])
        if km > max_km:
            break
        found.append({**_catalogue_place(d), "distanceKm": round(km)})
    return found[:limit]


def read_request(prompt: str) -> dict:
    """What kind of destination a sentence asks for:
    {"kind": "nearby", "anchor": "Mumbai"} | {"kind": "multi", "names": [...]} | {"kind": None}."""
    text = prompt or ""
    near = NEAR.search(text)
    if near and not re.search(r"\bfrom\b", text[:near.start()], re.I):
        return {"kind": "nearby", "anchor": near.group(1).strip()}
    multi = MULTI.search(text)
    if multi:
        names = [n.strip() for n in re.split(r"\s*(?:,|\band\b|&|\bthen\b|\bplus\b)\s*", multi.group(1)) if n.strip()]
        known = [n for n in names if _verified(normalise(n)) or normalise(n) in _data()["regions"]]
        if len(known) >= 2:
            return {"kind": "multi", "names": known}
    return {"kind": None}


def verified_mentions(text: str) -> list[str]:
    """Verified destination names (catalogue names and aliases) that appear in a sentence, in order.
    Short codes count only in capitals ("BLR"), so ordinary words are never read as places."""
    found: list[tuple[int, str]] = []
    lowered = normalise(text)
    for known in _known_names():
        codes = all(k.startswith("alias:") for k in _known_names()[known])
        if len(known) <= 3 and codes:
            for m in re.finditer(rf"\b{re.escape(known.upper())}\b", text):
                found.append((m.start(), known))
            continue
        for m in re.finditer(rf"\b{re.escape(known)}\b", lowered):
            found.append((m.start(), known))
    found.sort()
    # Drop names inside a longer match ("delhi" inside "new delhi").
    out: list[str] = []
    for start, known in found:
        if not any(known != o and known in o for o in out):
            out.append(known)
    return out


def region_in(text: str) -> str | None:
    """A region named in a sentence ("somewhere peaceful in Himachal", "trip down south")."""
    lowered = f" {normalise(text)} "
    for key in sorted(_data()["regions"], key=len, reverse=True):
        if key in ("india",):
            continue
        if re.search(rf"(?<![\w-]){re.escape(key)}(?![\w-])", lowered):
            return key
    return None


def suggest(query: str, limit: int = 8) -> list[dict]:
    """Instant suggestions for a search box (no network): prefix, alias and spelling matches
    from the verified names, each with its state and country."""
    q = normalise(query)
    if not q:
        return []
    out: dict[str, dict] = {}

    def add(place: dict, why: str) -> None:
        if place["id"] not in out and len(out) < limit:
            out[place["id"]] = {"name": place["name"], "label": label(place), "region": place.get("region"),
                                "country": place.get("country"), "ref": make_ref(place), "matched": why}

    for known, keys in sorted(_known_names().items(), key=lambda kv: (not kv[0].startswith(q), kv[0])):
        if known == q or (len(q) >= 2 and known.startswith(q)) or (len(q) >= 3 and f" {q}" in f" {known}"):
            for key in keys:
                place = _target(key)
                why = "" if normalise(place["name"]) == known else f"also called {known.title() if len(known) > 3 else known.upper()}"
                add(place, why)
    for name, info in _data()["regions"].items():
        if name.startswith(q) and len(q) >= 3:
            out.setdefault(f"region:{name}", {"name": info["name"], "label": f"{info['name']} — region",
                                              "region": info["name"], "country": "", "ref": None,
                                              "matched": "region"})
    if len(out) < 3:
        for ratio, place in _spelling(q):
            if ratio >= 0.72:
                add(place, "did you mean")
    return list(out.values())[:limit]
