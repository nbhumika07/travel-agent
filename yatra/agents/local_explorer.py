"""Local Explorer: answers "what about <a place>?", "chocolate shops?", "what else is there to
do?" with real places from OpenStreetMap and Wikipedia, near the trip's destination.

Used by the trip assistant (chat) and by the Recommendation Agent (things to do nearby).
It never names a place that a data source did not return. With an LLM, the reply is
written by the model from the found places only, and rejected if it names any other place.
"""
from __future__ import annotations

import json
import re

from agents.common import ASSISTANT
from agents.tools import TOOLS, run_tool
from services import catalog_service as catalog
from services import llm_service as llm
from services import osm_service as osm
from services import wikipedia_service as wiki
from utils.errors import ToolError
from utils.geo_math import distance_km
from utils.trace import Timer, Trace

# What people ask about -> what to search OpenStreetMap for (most specific first).
CATEGORY_SEARCHES = [
    (r"chocolat", ["chocolate"], "chocolate shops"),
    (r"\b(sweets?|mithai|desserts?|confection\w*)\b", ["sweets", "confectionery"], "sweet shops"),
    (r"\b(bakery|bakeries|cakes?|pastr\w*)\b", ["bakery"], "bakeries"),
    (r"\bice ?creams?\b|\bgelato\b", ["ice cream"], "ice cream places"),
    (r"\b(coffee|caf[eé]s?)\b", ["cafe"], "cafés"),
    (r"\btea\b", ["tea"], "tea places"),
    (r"\b(souvenirs?|handicrafts?|handloom|crafts?)\b", ["handicraft", "gift"], "craft and souvenir shops"),
    (r"\b(shop|shops|shopping|markets?|bazaars?|buy)\b", ["market", "bazaar", "shopping"], "markets and shopping"),
    (r"\b(view ?points?|sunsets?|sunrises?|panoram\w*|views?)\b", ["viewpoint"], "viewpoints"),
    (r"\b(parks?|gardens?)\b", ["park", "garden"], "parks and gardens"),
    (r"\b(museums?|galler(y|ies))\b", ["museum"], "museums"),
    (r"\bbeach(es)?\b", ["beach"], "beaches"),
    (r"\b(lakes?|boating|boat rides?)\b", ["lake"], "lakes"),
    (r"\b(waterfalls?|falls)\b", ["waterfall"], "waterfalls"),
    (r"\b(temples?|churches|church|mosques?|gurudwaras?|shrines?)\b", ["temple", "church"], "places of worship"),
    (r"\b(treks?|trekking|hikes?|hiking|peaks?)\b", ["peak", "trail"], "hills and trails"),
]
THINGS_TO_DO = re.compile(
    r"\b(things? to do|what (else )?(to|can (i|we)|should (i|we)) (do|see|visit)|activit(y|ies)|what else|niche|hidden|"
    r"offbeat|off[- ]beat|lesser[- ]known|underrated|places to (visit|see|go)|where (should|can) (i|we) go|"
    r"recommend\w*|suggest\w*|must[- ](see|visit|do)|sightseeing|explore|attractions?|interesting places?)\b")
LOOKUP_PATTERNS = [
    re.compile(r"^(?:so\s+)?(?:how(?:'s|s'|'| is|s| about)|what about|tell me (?:more )?about|any (?:idea|info) about|"
               r"info on|have you heard of|do you know(?: about)?|where(?:'s|s| is)|should (?:i|we) (?:visit|try|go to)|"
               r"is there (?:an? |any )?|are there (?:any )?|any )\s*(.+?)[\s?!.]*$", re.I),
    re.compile(r"^is\s+(.+?)\s+(?:good|worth\b.*|nice|famous|popular|open\b.*|any good|crowded|recommended)[\s?!.]*$", re.I),
]
SHORT_FORMS = {"a2b": "Adyar Ananda Bhavan", "ccd": "Cafe Coffee Day", "mtr": "Mavalli Tiffin Rooms",
               "lmb": "Laxmi Mishthan Bhandar"}
INTEREST_SEARCHES = {
    "nature": ["viewpoint", "park"], "mountains": ["viewpoint", "peak"], "beaches": ["beach"],
    "culture": ["museum"], "heritage": ["museum"], "shopping": ["market"], "food": ["market"],
    "relaxation": ["park", "lake"], "adventure": ["peak"], "spiritual": ["temple"], "wildlife": ["park"],
}
GENERIC_NAMES = {"park", "garden", "viewpoint", "museum", "market", "temple", "beach", "lake", "rooftop view",
                 "public park", "pulic park"}


# ---- understanding the question ----------------------------------------------------------

def _category_for(text: str) -> dict | None:
    lowered = f" {text.lower()} "
    for pattern, terms, label in CATEGORY_SEARCHES:
        if re.search(pattern, lowered):
            return {"kind": "category", "terms": terms, "label": label}
    return None


def _clean_name(name: str) -> str:
    """'the Le Cafe in ooty' -> 'Le Cafe'; 'a2b' -> 'Adyar Ananda Bhavan'."""
    name = re.sub(r"^(the|a|an)\s+", "", name.strip(), flags=re.I)
    name = re.sub(r"\s+(?:in|at|near|around)\s+[\w\s'-]+$", "", name, flags=re.I)
    words = name.split()
    while len(words) > 1 and catalog.find_destination(words[-1]):
        words.pop()                                  # "Le cafe ooty" -> "Le cafe"
    name = " ".join(words)
    name = re.sub(r"\s+(place|shop|store|outlet)$", "", name, flags=re.I)
    return SHORT_FORMS.get(name.lower(), name)


def detect(message: str) -> dict | None:
    """What kind of local question this is, or None when it isn't one. A question about a
    named place ("how's Le Cafe?", "is there an A2B?") comes before keyword matching."""
    text = message.strip()
    lowered = f" {text.lower()} "
    match = next((m for m in (pattern.match(text) for pattern in LOOKUP_PATTERNS) if m), None)
    if match:
        name = _clean_name(match.group(1))
        not_a_place = re.search(r"\b(weather|rain|forecast|costs?|budget|day \d|plan|trip|itinerary|it|this|that|"
                                r"there|here|today|tomorrow|time|way|bus|train|flight|need)\b", name.lower())
        if name and not not_a_place and 2 < len(name) <= 60 and not catalog.find_destination(name):
            words = [w for w in name.lower().split() if w not in ("good", "nice", "best", "some", "any", "great")]
            if words and all(_category_for(w) for w in words):
                return _category_for(name)            # "is there a beach?" -> beaches; "marina beach" stays a name
            return {"kind": "lookup", "query": name}
    category = _category_for(text)
    if category:
        return category
    if re.search(r"\b(stay|hotels?|hostels?|accommodation|guest ?houses?|homestays?|eat|food|restaurants?|lunch|"
                 r"dinner|breakfast|cuisine|dishes?)\b", lowered):
        return None  # places to stay and eat have their own answers
    if THINGS_TO_DO.search(lowered):
        return {"kind": "things"}
    return None


def context_place(trace: Trace, message: str, plan: dict | None, history: list[dict]) -> dict | None:
    """The destination the question is about: named in the message, the open trip, or the
    last destination mentioned in the conversation."""
    from agents.parsing import find_place_names

    names = find_place_names(message)
    if not names and plan:
        d = plan["destination"]
        return {"name": d["name"], "lat": d["lat"], "lon": d["lon"]}
    if not names:
        for m in reversed(history[-8:]):
            names = find_place_names(m["content"])
            if names:
                break
    if not names:
        return None
    info = run_tool(trace, ASSISTANT, TOOLS["get_destination_info"], {"destination": names[0]})
    if "error" in info or info["place"]["lat"] is None:
        return None
    place = info["place"]
    return {"name": place["name"], "lat": place["lat"], "lon": place["lon"]}


# ---- gathering real places ------------------------------------------------------------------

def _search(trace: Trace, term: str, place: dict, box: float = 0.06, agent: str = ASSISTANT) -> list[dict]:
    try:
        with Timer() as t:
            found = osm.search(term, place["lat"], place["lon"], box)
    except ToolError as exc:
        trace.add(agent, "tool", f"search_places(query={term}, near={place['name']})", f"failed: {exc}",
                  status="failed", data={"tool": "search_places", "chosenBy": "rules"})
        raise
    trace.add(agent, "tool", f"search_places(query={term}, near={place['name']})", f"{len(found)} found",
              ms=t.ms, data={"tool": "search_places", "chosenBy": "rules"})
    return found


def _with_distance(items: list[dict], place: dict, anchor: tuple[float, float] | None, anchor_name: str) -> list[dict]:
    lat, lon = anchor or (place["lat"], place["lon"])
    for item in items:
        item["distanceKm"] = round(distance_km(lat, lon, item["lat"], item["lon"]), 1)
        item["from"] = anchor_name
    return items


def _anchor(plan: dict | None, place: dict) -> tuple[tuple[float, float] | None, str]:
    if plan and plan["destination"]["name"] == place["name"]:
        visits = [i for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit" and i.get("lat")]
        if visits:
            return ((sum(v["lat"] for v in visits) / len(visits), sum(v["lon"] for v in visits) / len(visits)),
                    "the middle of your planned sights")
    return None, f"the centre of {place['name']}"


def lookup(trace: Trace, query: str, place: dict, plan: dict | None) -> dict:
    """A place by name near the destination (OpenStreetMap), plus its Wikipedia intro if it has one."""
    variants = [query]
    if re.search(r"[a-z]s$", query, re.I) and "'" not in query:
        variants.append(query[:-1] + "'s")          # "moddys" -> "moddy's"
    found: list[dict] = []
    for variant in variants:
        found = [p for p in _search(trace, variant, place, box=0.12)
                 if p["name"].lower() not in GENERIC_NAMES]
        if found:
            break
    anchor, anchor_name = _anchor(plan, place)
    found = _with_distance(found[:3], place, anchor, anchor_name)
    article = None
    try:
        hit = wiki.search_place(f"{query} {place['name']}")
        if hit and distance_km(place["lat"], place["lon"], hit["lat"], hit["lon"]) <= 25:
            intro = wiki.intros([hit["title"]]).get(hit["title"], "")
            if intro:
                article = {"title": hit["title"], "summary": wiki.first_sentence(intro, 320),
                           "url": wiki.PAGE_URL + hit["title"].replace(" ", "_")}
    except ToolError:
        pass
    in_plan = None
    for day in (plan or {}).get("itinerary", []):
        for item in day["items"]:
            if item["kind"] == "visit" and query.lower() in item["title"].lower():
                in_plan = {"name": item["title"], "day": day["day"], "time": item["time"], "why": item.get("why")}
                if not article and item.get("description"):
                    article = {"title": item["title"], "summary": item["description"], "url": item.get("url")}
    return {"kind": "lookup", "query": query, "destination": place["name"], "places": found, "article": article,
            "inPlan": in_plan}


def category(trace: Trace, terms: list[str], label: str, place: dict, plan: dict | None) -> dict:
    found: list[dict] = []
    seen: set[str] = set()
    for term in terms:
        for p in _search(trace, term, place):
            if p["name"].lower() in seen or p["name"].lower() in GENERIC_NAMES:
                continue
            seen.add(p["name"].lower())
            found.append(p)
        if len(found) >= 6:
            break
    anchor, anchor_name = _anchor(plan, place)
    found = sorted(_with_distance(found, place, anchor, anchor_name), key=lambda p: p["distanceKm"])[:8]
    return {"kind": "category", "label": label, "destination": place["name"], "places": found}


def things_to_do(trace: Trace, place: dict, plan: dict | None, interests: list[str], limit: int = 10) -> dict:
    """Sights not in the plan yet (from the trip's research or Wikipedia) and other kinds of
    places to visit that match the traveller's interests (OpenStreetMap)."""
    groups: list[dict] = []
    in_plan = {i["title"] for d in (plan or {}).get("itinerary", []) for i in d["items"]}
    research = (plan or {}).get("_research") if plan and plan["destination"]["name"] == place["name"] else None
    sights = research["attractions"] if research else None
    if sights is None:
        result = run_tool(trace, ASSISTANT, TOOLS["search_attractions"],
                          {"destination": place["name"], "interests": interests})
        sights = [] if "error" in result else result["attractions"]
    extra = [s for s in sights if s["name"] not in in_plan][:5]
    if extra:
        groups.append({"label": "Sights not in your plan yet" if plan else f"Top sights in {place['name']}",
                       "places": [{"name": s["name"], "type": (s.get("category") or "sight").capitalize(),
                                   "why": wiki.first_sentence(s.get("description") or "", 160)
                                   if s.get("description") else "",
                                   "distanceKm": s.get("distanceKm"), "from": f"the centre of {place['name']}",
                                   "url": s.get("url"), "source": s.get("source") or "Wikipedia (live)"}
                                  for s in extra]})
    terms: list[str] = []
    for interest in interests or ["nature", "culture"]:
        for term in INTEREST_SEARCHES.get(interest, []):
            if term not in terms:
                terms.append(term)
    for term in (terms or ["viewpoint", "park"])[:3]:
        try:
            found = [p for p in _search(trace, term, place) if p["name"].lower() not in GENERIC_NAMES
                     and p["name"] not in in_plan and p["name"] not in {s["name"] for s in extra}]
        except ToolError:
            continue
        anchor, anchor_name = _anchor(plan, place)
        found = sorted(_with_distance(found, place, anchor, anchor_name), key=lambda p: p["distanceKm"])[:4]
        if found:
            label = next((lbl for _p, ts, lbl in CATEGORY_SEARCHES if term in ts), term + "s")
            groups.append({"label": label[:1].upper() + label[1:], "places": found})
    return {"kind": "things", "destination": place["name"], "groups": groups}


def activities_for_plan(trace: Trace, agent: str, place: dict, interests: list[str], in_plan: set[str],
                        centre: tuple[float, float], limit: int = 6) -> list[dict]:
    """Other kinds of places near the plan's sights that match the interests (viewpoints,
    parks, museums, beaches...), for the Recommendation Agent. At most two searches."""
    terms: list[str] = []
    for interest in interests or ["nature", "culture"]:
        for term in INTEREST_SEARCHES.get(interest, []):
            if term not in terms:
                terms.append(term)
    found: list[dict] = []
    seen = {n.lower() for n in in_plan}
    for term in (terms or ["viewpoint", "park"])[:2]:
        why = next((i for i in interests if term in INTEREST_SEARCHES.get(i, [])), None)
        try:
            results = _search(trace, term, place, agent=agent)
        except ToolError:
            continue
        for p in results:
            key = p["name"].lower()
            if key in seen or key in GENERIC_NAMES or any(key in s or s in key for s in seen):
                continue
            seen.add(key)
            km = round(distance_km(centre[0], centre[1], p["lat"], p["lon"]), 1)
            if km > 8:
                continue
            p["distanceKm"] = km
            p["why"] = (f"A {p['type'].lower()} {km} km from your sights"
                        + (f", for your interest in {why}." if why else "."))
            found.append(p)
    found.sort(key=lambda p: p["distanceKm"])
    return found[:limit]


# ---- writing the answer ----------------------------------------------------------------------

def _line(p: dict) -> str:
    parts = [p.get("type") or ""]
    if p.get("cuisine"):
        parts.append(", ".join(p["cuisine"]))
    if p.get("distanceKm") is not None:
        parts.append(f"{p['distanceKm']} km from {p.get('from', 'the centre')}")
    if p.get("openingHours"):
        parts.append(f"listed hours {p['openingHours']}")
    detail = " · ".join(x for x in parts if x)
    why = f" {p['why']}" if p.get("why") else ""
    return f"- **{p['name']}**: {detail}.{why}".replace("..", ".")


def rule_text(facts: dict) -> str:
    dest = facts["destination"]
    if facts["kind"] == "lookup":
        places, article = facts["places"], facts["article"]
        if not places and not article and not facts.get("inPlan"):
            return (f"I couldn't find a place called “{facts['query']}” near {dest} on OpenStreetMap or Wikipedia. "
                    f"Check the spelling, or ask me something like “chocolate shops in {dest}”.")
        lines = []
        if facts.get("inPlan"):
            ip = facts["inPlan"]
            lines.append(f"**{ip['name']}** is already in your plan: day {ip['day']} at {ip['time']}."
                         + (f" {ip['why']}" if ip.get("why") else ""))
        if places:
            p = places[0]
            lines.append(f"**{p['name']}** is listed on OpenStreetMap as a {p['type'].lower()} in {dest}.")
            if p.get("address"):
                lines.append(f"- Address: {p['address']}")
            lines.append(f"- About {p['distanceKm']} km from {p['from']}")
            if p.get("openingHours"):
                lines.append(f"- Listed hours: {p['openingHours']}")
            if p.get("website"):
                lines.append(f"- Website: {p['website']}")
            lines.append(f"- [See it on OpenStreetMap]({p['url']})")
            for other in places[1:]:
                lines.append(f"- Also found: **{other['name']}** ({other['type'].lower()}, {other['distanceKm']} km)")
        if article:
            lines.append(f"{article['summary']}" + (f" ([Wikipedia]({article['url']}))" if article.get("url") else ""))
        lines.append("I can't see reviews, ratings or prices: the sources don't list them.")
        return "\n".join(lines)
    if facts["kind"] == "category":
        if not facts["places"]:
            return (f"OpenStreetMap lists no {facts['label']} near {dest}. Its coverage of small shops varies, "
                    f"so it's worth asking locally.")
        lines = [f"{len(facts['places'])} {facts['label']} near {dest}, listed on OpenStreetMap:"]
        lines += [_line(p) for p in facts["places"]]
        lines.append("Names and locations are from the map; prices, ratings and reviews aren't listed.")
        return "\n".join(lines)
    if not facts["groups"]:
        return f"I couldn't find more places around {dest} right now. Try again in a minute."
    lines = [f"More to see and do around {dest}:"]
    for group in facts["groups"]:
        lines.append(f"**{group['label']}**")
        lines += [_line(p) for p in group["places"]]
    lines.append("Ask me about any of these, or say “add <name> to my plan” to put a sight into your trip.")
    return "\n".join(lines)


def _names(facts: dict) -> set[str]:
    places = facts.get("places") or [p for g in facts.get("groups", []) for p in g["places"]]
    names = {p["name"] for p in places}
    if facts.get("article"):
        names.add(facts["article"]["title"])
    return names | {facts["destination"]}


WRITE_SYSTEM = (
    "You are Yatra's travel assistant. Answer the traveller's question using ONLY the places in the JSON facts. "
    "Keep every place name exactly as given and put it in **bold**. Never add places, prices, ratings, reviews or "
    "opening hours that are not in the facts. Format for a narrow chat panel in Markdown: one short opening "
    "sentence, then bullets (- **Name**: one line with type, distance and anything useful from the facts). "
    "End with one short line saying that names and locations come from OpenStreetMap or Wikipedia. "
    "No headings, no tables, no emojis. Under 170 words."
)


def compose(trace: Trace, question: str, facts: dict) -> str:
    """The LLM writes the reply from the facts; any bold name not in the facts means it
    invented something, so the rule-based text is used instead."""
    fallback = rule_text(facts)
    if not llm.enabled() or (facts["kind"] != "things" and not (facts.get("places") or facts.get("article"))):
        return fallback
    data = llm.complete_text(trace, ASSISTANT, "write the answer from the found places", WRITE_SYSTEM,
                             f"Question: {question}\nFacts: {json.dumps(facts, ensure_ascii=False, default=str)}")
    if not data:
        return fallback
    allowed = {n.lower() for n in _names(facts)}
    bold = {b.strip().lower() for b in re.findall(r"\*\*(.+?)\*\*", data)}
    unknown = [b for b in bold if not any(b in a or a in b for a in allowed)]
    if unknown:
        trace.add(ASSISTANT, "decision", "Rejected the LLM answer: it named places the sources didn't return",
                  ", ".join(unknown[:3]), status="fallback")
        return fallback
    return data


def answer(trace: Trace, message: str, plan: dict | None, history: list[dict]) -> str | None:
    """A grounded answer to a local question, or None when the message isn't one."""
    request = detect(message)
    if request is None:
        return None
    place = context_place(trace, message, plan, history)
    if place is None:
        if request["kind"] == "lookup":
            return None  # maybe a town Yatra doesn't know yet: the destination lookup answers that
        return "Which town or city do you mean? Tell me the place and I'll look it up."
    interests = (plan or {}).get("interests") or []
    try:
        if request["kind"] == "lookup":
            facts = lookup(trace, request["query"], place, plan)
        elif request["kind"] == "category":
            facts = category(trace, request["terms"], request["label"], place, plan)
        else:
            facts = things_to_do(trace, place, plan, interests)
    except ToolError:
        return "OpenStreetMap isn't answering right now, so I can't look that up. Please try again in a minute."
    trace.add(ASSISTANT, "decision", "Answered from places found in OpenStreetMap and Wikipedia",
              f"{request['kind']} near {place['name']}")
    return compose(trace, message, facts)
