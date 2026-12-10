"""Rule-based understanding of free-text trip requests and change instructions.

Used by the Travel Planner Agent when no LLM is configured, and as a safety net when the
LLM's answer is unusable."""
from __future__ import annotations

import re
from datetime import date, timedelta

from services.catalog_service import destinations, find_destination
from services.geo_service import ALIASES

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
DATE_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:,?\s+(\d{4}))?\b"
    r"|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b"
    r"|\b(\d{4})-(\d{2})-(\d{2})\b", re.I)

INTEREST_WORDS = {
    "heritage": ("heritage", "history", "historic", "historical", "fort", "palace", "monument"),
    "culture": ("culture", "cultural", "museum", "art ", "arts"),
    "spiritual": ("spiritual", "temple", "pilgrim", "religious", "shrine"),
    "nature": ("nature", "garden", "park", "lake", "scenic", "greenery"),
    "mountains": ("mountain", "hill", "himalaya", "snow"),
    "beaches": ("beach", "sea", "coast"),
    "adventure": ("adventure", "trek", "hiking", "rafting", "paraglid"),
    "food": ("food", "cuisine", "eat", "street food", "foodie"),
    "shopping": ("shopping", "shop", "market", "bazaar"),
    "nightlife": ("nightlife", "party", "bars", "club"),
    "relaxation": ("relax", "chill", "unwind", "peaceful", "slow travel"),
    "wildlife": ("wildlife", "safari", "zoo", "animals", "birds"),
}
CHEAPER = ("cheaper", "cheap", "lower cost", "reduce cost", "less expensive", "save money", "cut cost",
           "cut the cost", "reduce the cost", "under budget", "within budget", "too expensive")
PRICIER = ("upgrade", "luxury", "more comfortable", "premium", "5 star", "five star", "splurge")
RELAXED = ("relaxed", "slower", "slow down", "less packed", "less rushed", "fewer places", "more relaxed",
           "lighter", "easier")
DIET_PATTERNS = (
    ("jain", r"\bjain\b"),
    ("vegan", r"\bvegan\b"),
    ("vegetarian", r"\b(?:pure[- ]veg|vegetarian|veg only|only veg|veggie|\bveg\b)(?!\s*and non)"),
    ("halal", r"\bhalal\b"),
)
TRANSPORT_PATTERNS = (
    ("flight", r"\b(?:by (?:air|plane|flight)|fly|flying|flights?)\b"),
    ("train", r"\b(?:by train|trains?|railway|rail)\b"),
    ("bus", r"\b(?:by bus|buses|bus)\b"),
    ("car", r"\b(?:by car|drive|driving|road trip|self[- ]drive|taxi|cab)\b"),
)
CHEAPER_TRAVEL = ("cheaper travel", "reduce transport", "reduce the transport", "cheaper transport",
                  "lower transport", "cut transport", "reduce travel cost", "cheaper way to get")
BUDGET_STAYS = ("hostel", "guest house", "guesthouse", "homestay", "budget stay", "budget hotel", "cheaper hotel",
                "cheaper stay")


def find_diet(lowered: str) -> str | None:
    if re.search(r"\b(?:non[- ]?veg|no diet|any food|eat anything)\b", lowered):
        return None
    for diet, pattern in DIET_PATTERNS:
        if re.search(pattern, lowered):
            return diet
    return None


def find_transport(lowered: str) -> str | None:
    for mode, pattern in TRANSPORT_PATTERNS:
        if re.search(pattern, lowered):
            return mode
    return None


PACKED = ("packed", "see more", "more places", "busier", "faster pace", "pack more", "pack in", "more stops",
          "more sightseeing", "increase sightseeing", "more activities", "more attractions")


def _to_date(groups: tuple, today: date) -> date | None:
    d1, m1, y1, m2, d2, y2, iy, im, iday = groups
    try:
        if iy:
            return date(int(iy), int(im), int(iday))
        day, month, year = (d1, m1, y1) if d1 else (d2, m2, y2)
        month_n = MONTHS[month[:3].lower()]
        if year:
            return date(int(year), month_n, int(day))
        candidate = date(today.year, month_n, int(day))
        return candidate if candidate >= today else date(today.year + 1, month_n, int(day))
    except ValueError:
        return None


def find_dates(text: str, today: date) -> list[date]:
    found = []
    for match in DATE_RE.finditer(text):
        value = _to_date(match.groups(), today)
        if value and value not in found:
            found.append(value)
    return found


def _place_hits(text: str) -> list[tuple[int, int, str]]:
    """(start, end, catalogue name) for every catalogue destination or alias in the text."""
    lowered = text.lower()
    hits: list[tuple[int, int, str]] = []
    for d in destinations():
        for name in {d["name"], d["wikiTitle"], *d.get("aka", [])}:
            for m in re.finditer(rf"\b{re.escape(name.lower())}\b", lowered):
                hits.append((m.start(), m.end(), d["name"]))
    for alias, real in ALIASES.items():
        for m in re.finditer(rf"\b{re.escape(alias)}\b", lowered):
            hits.append((m.start(), m.end(), real))
    return sorted(hits)


def find_place_names(text: str) -> list[str]:
    """Catalogue destinations and well-known aliases mentioned in the text, in order."""
    ordered: list[str] = []
    for _start, _end, name in _place_hits(text):
        if name not in ordered:
            ordered.append(name)
    return ordered


# Words that follow "to"/"in" but are not places ("a trip to relax", "in December").
NOT_PLACES = {
    "the", "a", "an", "my", "our", "me", "us", "go", "see", "visit", "explore", "relax", "plan", "travel",
    "somewhere", "anywhere", "some", "a place", "place", "mountains", "the mountains", "beach", "beaches",
    "hills", "the hills", "the beach", "nature", "weekend", "a weekend", "budget", "spend", "stay", "eat",
    "next", "this", "december", "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "summer", "winter", "monsoon", "family", "friends", "india",
}
STOP_AFTER = r"(?:for|from|with|on|in|under|below|within|next|this|during|and|to|by|at|starting|around|" \
             r"budget|days?|nights?|weekend|trip|people|me|us|we|i|it|is|are|was|have)"


def _phrase_after(text: str, words: str) -> str | None:
    """The place name after a word like "to" or "from": a capitalised phrase if there is one,
    otherwise one or two lowercase words ("trip to kasol")."""
    stop = rf"(?=\s+{STOP_AFTER}\b|[,.!?;]|$)"
    match = re.search(rf"\b(?:{words})\s+([A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*){{0,3}}){stop}", text)
    if not match:
        match = re.search(rf"\b(?:{words})\s+([a-z][\w'’-]+(?:\s+[a-z][\w'’-]+)?){stop}", text, re.I)
    if not match:
        return None
    candidate = match.group(1).strip()
    words_in = candidate.lower().split()
    if (candidate[:3].lower() in MONTHS or candidate.lower() in NOT_PLACES or words_in[0] in NOT_PLACES
            or any(w.isdigit() for w in words_in)):
        return None
    return candidate


def _canonical(phrase: str) -> str:
    """The catalogue spelling of a place ("pune" -> "Pune"), or the phrase in title case."""
    name = ALIASES.get(phrase.lower(), phrase)
    curated = find_destination(name)
    if curated:
        return curated["name"]
    return name if any(c.isupper() for c in name) else name.title()


def parse_request(text: str, today: date) -> dict:
    """Pull trip fields out of a sentence like 'a 3-day trip to Jaipur from Ahmedabad for 2
    people under 30000, love forts and food'. Returns only the fields it found."""
    out: dict = {}
    lowered = f" {text.lower()} "
    hits = _place_hits(text)

    # "Bangalore to Mysore": two known places joined by "to" (or a dash) mean origin -> destination.
    for (s1, e1, a), (s2, _e2, b) in zip(hits, hits[1:]):
        if a != b and re.fullmatch(r"\s*(?:to|-|–|→)\s*", text[e1:s2].lower()):
            out["origin"], out["destination"] = a, b
            break

    if "destination" not in out:
        origin_phrase = _phrase_after(text, "from")
        dest_phrase = _phrase_after(text, "to|in|visit|visiting|explore|around|at")
        if origin_phrase:
            out["origin"] = _canonical(origin_phrase)
        if dest_phrase and dest_phrase.lower() != (origin_phrase or "").lower():
            out["destination"] = _canonical(dest_phrase)
        known = {h[2] for h in hits}
        # A known place beats a guessed phrase ("visit goa beaches" -> Goa).
        if out.get("destination") and out["destination"] not in known:
            for name in find_place_names(text):
                if name.lower() != out.get("origin", "").lower() and name.lower() in out["destination"].lower():
                    out["destination"] = name
        for name in find_place_names(text):
            if "destination" not in out and name.lower() != out.get("origin", "").lower():
                out["destination"] = name
            elif "origin" not in out and name.lower() != out.get("destination", "").lower():
                if re.search(rf"\bfrom\s+{re.escape(name.lower())}", lowered) or any(
                        re.search(rf"\bfrom\s+{re.escape(a.lower())}\b", lowered)
                        for a in [*ALIASES] if ALIASES[a] == name):
                    out["origin"] = name
        if out.get("origin") and out.get("destination") and out["origin"] == out["destination"]:
            out.pop("origin")

    dates = find_dates(text, today)
    if dates:
        out["startDate"] = dates[0]
        if len(dates) > 1 and dates[1] >= dates[0]:
            out["endDate"] = dates[1]
    m = re.search(r"(\d+)\s*-?\s*(day|days|night|nights)\b", lowered)
    if m:
        n = int(m.group(1)) + (1 if m.group(2).startswith("night") else 0)
        out["days"] = max(1, min(n, 14))
    elif "weekend" in lowered:
        out["days"] = 2
    elif re.search(r"\ba week\b|\bone week\b", lowered):
        out["days"] = 7
    if "startDate" in out and "endDate" not in out and "days" in out:
        out["endDate"] = out["startDate"] + timedelta(days=out["days"] - 1)

    m = re.search(r"(\d+)\s*(?:people|persons|adults|travell?ers|pax|friends|of us|guests)\b", lowered)
    m2 = re.search(r"family of (\d+)", lowered)
    if m or m2:
        out["travellers"] = max(1, min(int((m or m2).group(1)), 12))
    elif re.search(r"\b(couple|my wife|my husband|my partner|two of us)\b", lowered):
        out["travellers"] = 2
    elif re.search(r"\b(solo|alone|by myself|just me)\b", lowered):
        out["travellers"] = 1

    m = re.search(r"(?:₹|rs\.?|inr|\$|usd|€|eur|£|gbp|budget(?:\s+of)?|under|below|within|max(?:imum)?|upto|up to)"
                  r"\s*(?:₹|rs\.?|inr|\$)?\s*([\d,]+(?:\.\d+)?)\s*(k|lakh|lakhs|l)?\b", lowered)
    if m:
        amount = float(m.group(1).replace(",", ""))
        scale = {"k": 1_000, "lakh": 100_000, "lakhs": 100_000, "l": 100_000}.get(m.group(2) or "", 1)
        if amount * scale >= 100:
            out["budget"] = amount * scale
        symbol = m.group(0)
        if "$" in symbol or "usd" in symbol:
            out["currency"] = "USD"
        elif "€" in symbol or "eur" in symbol:
            out["currency"] = "EUR"
        elif "£" in symbol or "gbp" in symbol:
            out["currency"] = "GBP"

    interests = [key for key, words in INTEREST_WORDS.items() if any(w in lowered for w in words)]
    if interests:
        out["interests"] = interests[:6]
    if any(w in lowered for w in RELAXED):
        out["pace"] = "relaxed"
    elif any(w in lowered for w in PACKED):
        out["pace"] = "packed"
    if re.search(r"\b(luxury|luxurious|premium|5[- ]star|five[- ]star)\b", lowered):
        out["style"] = "luxury"
    elif re.search(r"\b(cheap|backpack\w*|low[- ]cost|affordable|budget[- ]friendly|on a budget|budget (?:trip|travel|stay|hotel)s?)\b",
                   lowered):
        out["style"] = "budget"
    diet = find_diet(lowered)
    if diet:
        out["diet"] = diet
    transport = find_transport(lowered)
    if transport:
        out["transport"] = transport
    return out


def parse_change(text: str, plan: dict, today: date | None = None) -> dict:
    """Map a change instruction ('make it cheaper', 'add a day', 'skip Hawa Mahal',
    'more museums') to structured changes. Returns {} when nothing was understood."""
    lowered = f" {text.lower()} "
    changes: dict = {}
    style_order = ["budget", "mid", "luxury"]
    style = plan["style"]

    cheaper_travel = any(w in lowered for w in CHEAPER_TRAVEL)
    if cheaper_travel:
        current = (plan.get("journey") or {}).get("mode")
        changes["transport"] = {"flight": "train", "car": "train", "train": "bus"}.get(current, "train")
    elif find_transport(lowered) and re.search(r"\b(by|take|prefer|switch|instead|go)\b", lowered):
        changes["transport"] = find_transport(lowered)
    if any(w in lowered for w in BUDGET_STAYS):
        changes["style"] = "budget"
    m = re.search(r"\b(budget|mid|mid-range|luxury)\s+(?:stays?|hotels?|accommodation)\b", lowered)
    if m:
        changes["style"] = {"mid-range": "mid"}.get(m.group(1), m.group(1))
    diet = find_diet(lowered)
    if diet:
        changes["diet"] = diet
    if any(w in lowered for w in CHEAPER) and not cheaper_travel:
        changes["cheaper"] = True
        if style != "budget":
            changes.setdefault("style", style_order[style_order.index(style) - 1])
    elif any(w in lowered for w in PRICIER) and style != "luxury":
        changes["style"] = style_order[style_order.index(style) + 1]

    m = re.search(r"budget\s*(?:to|of|=|at)?\s*(?:₹|rs\.?|inr|\$)?\s*([\d,]+)\s*(k|lakh|l)?\b", lowered)
    if m:
        scale = {"k": 1_000, "lakh": 100_000, "l": 100_000}.get(m.group(2) or "", 1)
        changes["budget"] = float(m.group(1).replace(",", "")) * scale

    if any(w in lowered for w in RELAXED):
        changes["pace"] = "relaxed"
    elif any(w in lowered for w in PACKED):
        changes["pace"] = "packed"

    days = plan["days"]
    m = re.search(r"\b(\d+)\s*(day|days)\b", lowered)
    if re.search(r"\b(add|one more|extra|extend)\b.*\bday\b", lowered):
        changes["days"] = min(days + 1, 14)
    elif re.search(r"\b(remove|drop|one less|shorter|shorten|cut)\b.*\bday\b", lowered):
        changes["days"] = max(days - 1, 1)
    elif m:
        changes["days"] = max(1, min(int(m.group(1)), 14))

    m = re.search(r"(\d+)\s*(?:people|persons|adults|travell?ers|of us)\b", lowered)
    if m:
        changes["travellers"] = max(1, min(int(m.group(1)), 12))

    for key, words in INTEREST_WORDS.items():
        for w in words:
            w = w.strip()
            if re.search(rf"\b(more|add|include|want|love|prefer)\b[^.]*\b{re.escape(w)}", lowered):
                changes.setdefault("addInterests", []).append(key)
                break
            if re.search(rf"\b(no|less|fewer|skip|avoid|without|remove|not into)\b[^.]*\b{re.escape(w)}", lowered):
                changes.setdefault("removeInterests", []).append(key)
                break

    scheduled = [i for d in plan["itinerary"] for i in d["items"] if i.get("placeId")]
    for item in scheduled:
        name = item["title"].lower()
        short = name.split(",")[0]
        if re.search(r"\b(remove|skip|drop|replace|swap|not|avoid|without|instead of)\b", lowered) and (
                name in lowered or short in lowered):
            changes.setdefault("excludePlaces", []).append(item["placeId"])

    scheduled_ids = {i["placeId"] for i in scheduled}
    if re.search(r"\b(add|include|visit|see|want to go to|with)\b", lowered):
        for place in (plan.get("_research") or {}).get("attractions", []):
            name = place["name"].lower()
            if place["id"] not in scheduled_ids and (name in lowered or name.split(",")[0] in lowered):
                changes.setdefault("includePlaces", []).append(place["id"])

    m = re.search(r"\b(?:go to|instead go to|change (?:the )?destination to|switch to|visit)\s+([A-Za-z][\w\s'-]+?)(?:\s+instead)?[.!?]?$",
                  text.strip(), re.I)
    places = find_place_names(text)
    if m and m.group(1).strip().lower() != plan["destination"]["name"].lower():
        changes["destination"] = ALIASES.get(m.group(1).strip().lower(), m.group(1).strip().title())
    elif places and re.search(r"\binstead\b|\bchange destination\b|\bswitch\b", lowered):
        other = [p for p in places if p.lower() != plan["destination"]["name"].lower()]
        if other:
            changes["destination"] = other[0]

    dates = find_dates(text, today or date.today())
    if dates:
        changes["startDate"] = dates[0]
        if len(dates) > 1 and dates[1] >= dates[0]:
            changes["endDate"] = dates[1]
            changes["days"] = (dates[1] - dates[0]).days + 1

    if re.search(r"\b(find|look for|search for|refresh|get)\b.*\b(places? to (?:stay|eat)|hotels?|restaurants?|stays?)\b",
                 lowered):
        changes["refreshPlaces"] = True
    if re.search(r"\b(regenerate|start over|try again|different plan|new plan|reshuffle)\b", lowered):
        changes["regenerate"] = True
    return changes
