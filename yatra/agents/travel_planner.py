"""Travel Planner Agent: understands the request, decomposes the work, and asks the
traveller when something essential is missing (human in the loop)."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from langchain_core.runnables import RunnableConfig

from services import fx
from services import llm_service as llm
from utils.errors import AppError
from services import catalog_service as catalog
from services import destination_resolver as resolver
from agents.tools import TOOLS, bind_place, run_tool
from agents.common import BUDGET, ITINERARY, PLANNER, RECOMMEND, RESEARCH, trace_of
from agents.parsing import parse_change, parse_request

FIELDS = ("destination", "origin", "startDate", "endDate", "days", "travellers", "budget", "currency",
          "interests", "pace", "style", "diet", "transport", "notes")
DEFAULT_DAYS = 3

EXTRACT_SYSTEM = (
    "You are the Travel Planner Agent of Yatra, a travel planning app. Extract the traveller's requirements "
    "from their message. Reply with a JSON object using only these keys when the message states them: "
    "destination (city), origin (home city), startDate and endDate (YYYY-MM-DD), days (1-14), travellers "
    "(1-12), budget (number), currency (ISO code), interests (subset of: " + ", ".join(catalog.INTERESTS) +
    "), pace (relaxed|balanced|packed), style (budget|mid|luxury), diet (vegetarian|vegan|jain|halal), "
    "transport (flight|train|bus|car), notes (other wishes, short). "
    "Never invent values that are not in the message. Today is {today}."
)
CHANGE_SYSTEM = (
    "You are the Travel Planner Agent of Yatra. The traveller wants to change an existing trip plan. "
    "Map the instruction to changes. Reply with JSON: {{\"changes\": {{...}}, \"understood\": true|false}}. "
    "Allowed change keys: destination, origin, startDate and endDate (YYYY-MM-DD), days (1-14), travellers (1-12), budget (number), "
    "pace (relaxed|balanced|packed), style (budget|mid|luxury), diet (vegetarian|vegan|jain|halal|any), "
    "transport (flight|train|bus|car|any), cheaper (true), addInterests and "
    "removeInterests (subsets of: " + ", ".join(catalog.INTERESTS) + "), excludePlaces (placeIds from the "
    "scheduled list), includePlaces (placeIds from the available list), regenerate (true). Use only keys the instruction asks for."
)


def _clean_llm_fields(data: dict) -> dict:
    """Keep only valid values from the LLM's extraction."""
    out: dict = {}
    for key in ("destination", "origin", "notes"):
        if isinstance(data.get(key), str) and data[key].strip():
            out[key] = data[key].strip()[:120]
    for key in ("startDate", "endDate"):
        try:
            out[key] = date.fromisoformat(str(data[key]))
        except (KeyError, ValueError, TypeError):
            pass
    for key, lo, hi in (("days", 1, 14), ("travellers", 1, 12)):
        if type(data.get(key)) in (int, float) and lo <= data[key] <= hi and int(data[key]) == data[key]:
            out[key] = int(data[key])
    if type(data.get("budget")) in (int, float) and 0 < data["budget"] <= 100_000_000:
        out["budget"] = float(data["budget"])
    if isinstance(data.get("currency"), str) and fx.supported(data["currency"].upper()):
        out["currency"] = data["currency"].upper()
    if isinstance(data.get("interests"), list):
        out["interests"] = [i for i in data["interests"] if i in catalog.INTERESTS][:6]
    if data.get("pace") in ("relaxed", "balanced", "packed"):
        out["pace"] = data["pace"]
    if data.get("style") in ("budget", "mid", "luxury"):
        out["style"] = data["style"]
    if data.get("diet") in ("vegetarian", "vegan", "jain", "halal", "any"):
        out["diet"] = data["diet"]
    if data.get("transport") in ("flight", "train", "bus", "car", "any"):
        out["transport"] = data["transport"]
    return out


def _understand_prompt(trace, prompt: str, today: date) -> dict:
    found = None
    data = llm.complete_json(trace, PLANNER, "extract trip requirements from the message",
                             EXTRACT_SYSTEM.format(today=today.isoformat()), prompt)
    if data is not None:
        found = _clean_llm_fields(data)
        trace.add(PLANNER, "decision", "Understood the request (LLM)", _describe(found))
    rules = parse_request(prompt, today)
    if found is None:
        trace.add(PLANNER, "decision", "Understood the request (rules)", _describe(rules) or "nothing specific found")
        return rules
    for key, value in rules.items():  # rules fill what the LLM left out
        found.setdefault(key, value)
    return found


def _describe(fields: dict) -> str:
    parts = []
    for key in FIELDS:
        if fields.get(key) not in (None, "", []):
            value = fields[key]
            parts.append(f"{key}: {', '.join(value) if isinstance(value, list) else value}")
    return " · ".join(parts)


def _interpret_change(trace, instruction: str, plan: dict, today: date) -> dict:
    scheduled = [{"placeId": i["placeId"], "name": i["title"]}
                 for d in plan["itinerary"] for i in d["items"] if i.get("placeId")]
    context = json.dumps({"destination": plan["destination"]["name"], "days": plan["days"],
                          "travellers": plan["travellers"], "pace": plan["pace"], "style": plan["style"],
                          "interests": plan["interests"], "budget": plan["budget"].get("limit"),
                          "scheduled": scheduled,
                          "available": [{"placeId": a["id"], "name": a["name"]}
                                        for a in (plan.get("_research") or {}).get("attractions", [])
                                        if a["id"] not in {s["placeId"] for s in scheduled}][:20]},
                         ensure_ascii=False)
    data = llm.complete_json(trace, PLANNER, "interpret the change request", CHANGE_SYSTEM,
                             f"Current plan: {context}\nInstruction: {instruction}")
    changes: dict = {}
    if data and isinstance(data.get("changes"), dict):
        raw = data["changes"]
        changes = _clean_llm_fields(raw)
        known_ids = {s["placeId"] for s in scheduled}
        for key in ("addInterests", "removeInterests"):
            if isinstance(raw.get(key), list):
                changes[key] = [i for i in raw[key] if i in catalog.INTERESTS]
        if isinstance(raw.get("excludePlaces"), list):
            changes["excludePlaces"] = [p for p in raw["excludePlaces"] if isinstance(p,str) and p in known_ids]
        researched = {a["id"] for a in (plan.get("_research") or {}).get("attractions", [])}
        if isinstance(raw.get("includePlaces"), list):
            changes["includePlaces"] = [p for p in raw["includePlaces"] if isinstance(p,str) and p in researched]
        for key in ("cheaper", "regenerate"):
            if raw.get(key) is True:
                changes[key] = True
        changes = {k: v for k, v in changes.items() if v not in (None, [], "")}
    rules = parse_change(instruction, plan, today)
    if not changes:
        changes = rules
        source = "rules"
    else:
        for key, value in rules.items():
            changes.setdefault(key, value)
        source = "LLM"
    trace.add(PLANNER, "decision", f"Change request understood ({source})" if changes else
              "Change request not understood", _describe_change(changes) or instruction,
              status="done" if changes else "skipped")
    return changes


def _describe_change(changes: dict) -> str:
    return " · ".join(f"{k}: {', '.join(map(str, v)) if isinstance(v, list) else v}" for k, v in changes.items())


def _apply_change(req: dict, changes: dict, plan: dict) -> tuple[dict, list[str], bool]:
    """Returns (new requirements, excluded place ids, whether research must be redone).
    Places the traveller asked to add are kept in req["_pinned"] for the Itinerary Agent."""
    new = dict(req)
    excluded = list(plan.get("_excluded", []))
    redo_research = False
    for key in ("origin", "budget", "pace", "style", "travellers", "diet", "transport"):
        if key in changes:
            new[key] = changes[key]
    if "origin" in changes:
        new.pop("originRef", None)
    if changes.get("startDate"):
        length = changes.get("days") or new.get("days") or DEFAULT_DAYS
        new["startDate"] = changes["startDate"]
        new["endDate"] = changes.get("endDate") or changes["startDate"] + timedelta(days=length - 1)
    if "days" in changes:
        new["days"] = changes["days"]
        if new.get("startDate"):
            new["endDate"] = new["startDate"] + timedelta(days=changes["days"] - 1)
    if changes.get("destination"):
        new["destination"] = changes["destination"]
        new.pop("destinationRef", None)  # a new place: resolve it again
        excluded = []
        redo_research = True
    interests = list(new.get("interests") or [])
    for item in changes.get("addInterests", []):
        if item not in interests:
            interests.append(item)
            redo_research = True
    interests = [i for i in interests if i not in changes.get("removeInterests", [])]
    new["interests"] = interests
    excluded += [p for p in changes.get("excludePlaces", []) if p not in excluded]
    pinned = [p for p in plan.get("_pinned", []) if p not in excluded]
    pinned += [p for p in changes.get("includePlaces", []) if p not in pinned]
    excluded = [p for p in excluded if p not in pinned]
    new["_pinned"] = [] if changes.get("destination") else pinned
    return new, excluded, redo_research


def _normalise(req: dict, today: date) -> dict:
    """Fill defaults and make dates and days consistent."""
    req = {k: v for k, v in req.items() if v not in (None, "")}
    for key in ("startDate", "endDate"):
        if isinstance(req.get(key), str):
            req[key] = date.fromisoformat(req[key])
    if req.get("startDate") and req.get("endDate"):
        req["days"] = (req["endDate"] - req["startDate"]).days + 1
    elif req.get("startDate"):
        req["days"] = req.get("days") or DEFAULT_DAYS
        req["endDate"] = req["startDate"] + timedelta(days=req["days"] - 1)
    req["days"] = max(1, min(int(req.get("days") or DEFAULT_DAYS), 14))
    req.setdefault("travellers", 2)
    req.setdefault("currency", "INR")
    req.setdefault("interests", [])
    req.setdefault("pace", "balanced")
    req.setdefault("style", "mid")
    return req


def planner_node(state: dict, config: RunnableConfig) -> dict:
    trace = trace_of(config)
    today: date = state["today"]
    base = state.get("basePlan")
    trace.add(PLANNER, "agent", "Analysing the request" if not base else "Analysing the change request")

    excluded: list[str] = []
    redo_research = True
    refresh_places = False
    prompt = None
    if base:
        changes = _interpret_change(trace, state["instruction"], base, today)
        if not changes:
            return {"needsInput": {
                "question": "I couldn't tell what to change. What would you like?",
                "options": [{"label": "Make it cheaper", "instruction": "make it cheaper"},
                            {"label": "More relaxed pace", "instruction": "make it more relaxed"},
                            {"label": "Add a day", "instruction": "add a day"},
                            {"label": "More museums", "instruction": "add more museums"}]}}
        previous = _normalise(base["_requirements"], today)
        req, excluded, redo_research = _apply_change(previous, changes, base)
        if changes.get("regenerate"):
            excluded = list(dict.fromkeys(excluded + [i["placeId"] for d in base["itinerary"]
                                                       for i in d["items"] if i.get("placeId")][:3]))
        if changes.get("cheaper"):
            req["_cheaper"] = True
        refresh_places = bool(changes.get("refreshPlaces"))
    else:
        req = dict(state["request"])
        prompt = req.pop("prompt", None)
        typed = req.get("destination")
        if typed and req.get("destinationRef") is None and prompt:
            mentioned = _other_destination(prompt, typed)
            if mentioned:
                trace.add(PLANNER, "decision", "The form and the description name different places",
                          f"{typed} vs {mentioned}")
                return {"requirements": {**req, "prompt": prompt}, "needsInput": {
                    "question": f"The destination box says {typed}, but your description mentions {mentioned}. "
                                f"Which one should I plan?",
                    "options": [{"label": typed, "patch": {"destination": typed, "prompt": None}},
                                {"label": mentioned, "patch": {"destination": mentioned, "prompt": None}}]}}
        if prompt:
            parsed = _understand_prompt(trace, prompt, today)
            explicit = {k: v for k, v in req.items() if v not in (None, "", [])}
            req = {**parsed, **explicit}
            if not explicit.get("interests") and parsed.get("interests"):
                req["interests"] = parsed["interests"]
    req = _normalise(req, today)
    if req.get("startDate") and req["startDate"] < today:
        return {"requirements": req, "needsInput": {
            "question": f"Your start date {req['startDate']:%d %b %Y} is in the past. When do you want to travel?",
            "options": [{"label": f"Start {d:%a %d %b}", "patch": {"startDate": d.isoformat(), "endDate": None}}
                        for d in (today + timedelta(days=7), today + timedelta(days=14))]}}

    shape = resolver.read_request(prompt or "") if not base and not req.get("destinationRef") else {"kind": None}
    if not req.get("destination") or shape["kind"]:
        asked = _shape_question(trace, req, shape, prompt or "")
        if asked:
            return {"requirements": req, "needsInput": asked}

    if not req.get("destination"):
        picks = catalog.recommend_destinations(req.get("interests") or [], limit=4)
        trace.add(PLANNER, "handoff", "Destination missing: asked the Recommendation tool for ideas",
                  ", ".join(p["name"] for p in picks))
        return {"requirements": req, "needsInput": {
            "question": "Where would you like to go? Here are some ideas that match your interests.",
            "options": [{"label": p["name"], "patch": {"destination": p["name"], "destinationRef": None}}
                        for p in picks]}}

    resolved = _resolve(trace, "destination", req["destination"], req.get("destinationRef"))
    if resolved.get("needsInput"):
        return {"requirements": req, "needsInput": resolved["needsInput"]}
    place = resolved["place"]
    req["destinationInput"] = req["destination"]
    req["destination"] = place["name"]
    req["destinationRef"] = resolver.make_ref(place)

    origin_place = None
    if req.get("origin"):
        found = _resolve(trace, "origin", req["origin"], req.get("originRef"))
        if found.get("needsInput"):
            return {"requirements": req, "needsInput": found["needsInput"]}
        if found.get("place"):
            origin_place = found["place"]
            req["originRef"] = resolver.make_ref(origin_place)
            if origin_place["id"] == place["id"]:
                trace.add(PLANNER, "decision", "Origin and destination are the same place",
                          f"{req['origin']} and {req['destinationInput']} both mean {place['label']}")
                return {"requirements": req, "needsInput": {
                    "question": f"“{req['origin']}” and “{req['destinationInput']}” are both {place['name']}. "
                                f"Where are you travelling from?",
                    "options": [{"label": f"Plan {place['name']} without travel from home",
                                 "patch": {"origin": None, "originRef": None}}]}}
        else:
            trace.add(PLANNER, "decision", "Origin not found; travel costs will be left out", req["origin"],
                      status="skipped")
            req.pop("origin")

    info = run_tool(trace, PLANNER, bind_place(TOOLS["get_destination_info"], place),
                    {"destination": place["name"]})
    if "error" in info:
        info = {"place": place, "info": None, "tags": []}
    curated = catalog.find_destination(place["name"]) if place["id"].startswith("catalog:") else None
    info["tags"] = curated["tags"] if curated else []

    tasks = [
        {"agent": RESEARCH, "task": f"Gather facts, attractions and weather for {place['label']}"},
        {"agent": BUDGET, "task": "Choose an accommodation level that fits the budget" if req.get("budget")
         else "Prepare cost estimates"},
        {"agent": ITINERARY, "task": f"Schedule {req['days']} day(s) at a {req['pace']} pace"},
        {"agent": BUDGET, "task": "Cost the itinerary and check it against the budget"},
        {"agent": RECOMMEND, "task": "Add places to stay and eat, tips, extra sights and similar destinations"},
    ]
    trace.add(PLANNER, "decision", "Split the work into tasks", " → ".join(t["agent"] for t in tasks),
              data={"tasks": tasks})
    return {
        "requirements": req,
        "place": place,
        "destinationInfo": info.get("info"),
        "destinationTags": info.get("tags") or [],
        "originPlace": origin_place,
        "excluded": excluded,
        "redoResearch": redo_research,
        "refreshPlaces": refresh_places,
        "tasks": tasks,
        "needsInput": None,
    }


# ---- destination resolution (before any other agent runs) -------------------------------

def _option(place: dict, extra: dict | None = None, label: str | None = None, field: str = "destination") -> dict:
    return {"label": label or place["label"],
            "patch": {field: place["name"], f"{field}Ref": resolver.make_ref(place), **(extra or {})}}


def _resolve(trace, field: str, text: str, ref: str | None) -> dict:
    """Resolve the destination or origin. Returns {"place": ...} or {"needsInput": ...}; never
    picks one of several real places without asking."""
    result = resolver.resolve(text, ref=ref)
    status, place, options = result["status"], result["place"], result["candidates"]
    shown = ", ".join(c["label"] for c in options[:4])
    if status == "unavailable":
        raise AppError("SOURCE_UNAVAILABLE", "We couldn't check that destination right now because the place "
                       "search isn't responding. Please try again in a minute.", 503)
    if status == "resolved":
        how = {"name": "", "your choice": " (your choice)"}.get(result["matchedBy"], f" ({result['matchedBy']})")
        trace.add(PLANNER, "decision", f"{field.title()} verified: {place['label']}",
                  f"“{text}”{how}; {place['lat']:.3f}, {place['lon']:.3f}; id {place['id']}",
                  data={"resolution": {k: result[k] for k in ("status", "confidence", "matchedBy")},
                        "placeId": place["id"]})
        return {"place": place}
    if field == "origin" and status in ("unknown",):
        return {"place": None}
    if status == "region":
        region = place
        trace.add(PLANNER, "decision", f"{region['name']} is a region: asked the traveller to pick a place", shown)
        question = (f"{region['name']} covers several places. Which one should the trip be based in?"
                    if options else f"{region['name']} is a whole region. Which city or town should the trip be based in?")
        return {"needsInput": {"question": question,
                               "options": [_option(c, field=field) for c in options[:6]]}}
    if status == "confirm":
        trace.add(PLANNER, "decision", f"Not sure enough about “{text}”: asked the traveller to confirm",
                  f"most likely {place['label']}; also {shown}", status="waiting")
        rest = [c for c in options if c["id"] != place["id"]]
        lead = (f"Did you mean {place['label']}?" if result["matchedBy"] == "spelling"
                else f"Which {place['name']} did you mean? The most likely is {place['label']}.")
        return {"needsInput": {"question": lead,
                               "options": [_option(place, label=f"Yes, {place['label']}", field=field)]
                                          + [_option(c, field=field) for c in rest[:4]]}}
    if status == "choose":
        trace.add(PLANNER, "decision", f"“{text}” matches more than one place: asked which one", shown,
                  status="waiting")
        intro = result["message"] or f"“{text}” matches more than one place."
        return {"needsInput": {"question": f"{intro} Which location did you mean?",
                               "options": [_option(c, field=field) for c in options[:5]]}}
    trace.add(PLANNER, "decision", f"Couldn't identify “{text}”", shown or "no close matches", status="failed")
    if options:
        return {"needsInput": {
            "question": f"We couldn't confidently identify “{text}”. Did you mean one of these locations?",
            "options": [_option(c, field=field) for c in options[:4]]}}
    picks = catalog.recommend_destinations([], limit=4)
    return {"needsInput": {
        "question": f"We couldn't confidently identify “{text}”. Check the spelling, or add the state or "
                    f"country (for example “Manali, Himachal Pradesh”). Or pick a popular destination:",
        "options": [{"label": p["name"], "patch": {field: p["name"], f"{field}Ref": None}} for p in picks]}}


def _shape_question(trace, req: dict, shape: dict, prompt: str) -> dict | None:
    """Requests that aren't one city: places near somewhere, several places, a region."""
    if shape["kind"] == "nearby":
        anchor = resolver.resolve(shape["anchor"])
        if anchor["status"] != "resolved":
            return None
        centre = anchor["place"]
        around = resolver.nearby(centre, limit=60 if "beaches" in prompt.lower() else 5)
        if "beaches" in prompt.lower():
            beaches = {d["name"] for d in catalog.destinations() if "beaches" in d["tags"]}
            around = [a for a in around if a["name"] in beaches][:5]
        trace.add(PLANNER, "decision", f"Asked for places near {centre['name']}",
                  ", ".join(f"{p['name']} ({p['distanceKm']} km)" for p in around))
        options = [_option(p, label=f"{p['name']} — {p['distanceKm']} km away",
                           extra={"origin": req.get("origin") or centre["name"]}) for p in around]
        options.append(_option(centre, label=f"{centre['name']} itself"))
        return {"question": f"Here are destinations within a few hours of {centre['name']}. Which one?",
                "options": options}
    if shape["kind"] == "multi":
        places = [resolver.resolve(n) for n in shape["names"]]
        found = [r["place"] for r in places if r["status"] == "resolved"]
        if len(found) < 2:
            return None
        names = " and ".join(p["name"] for p in found)
        trace.add(PLANNER, "decision", f"Asked for several places: {names}",
                  "one base per trip; asked which to plan first", status="waiting")
        return {"question": f"You mentioned {names}. Yatra plans one base town per trip for now, so I'll plan "
                            f"them one at a time. Which should I plan first?",
                "options": [_option(p) for p in found]}
    if not req.get("destination"):
        region = resolver.region_in(prompt)
        if region:
            req["destination"] = region
    return None


def _other_destination(prompt: str, typed: str) -> str | None:
    """A verified destination named in the description that differs from the destination box."""
    typed_place = resolver.resolve(typed, network=False)["place"]
    typed_id = typed_place["id"] if typed_place else None
    for name in resolver.verified_mentions(prompt):
        found = resolver.resolve(name, network=False)
        if found["status"] == "resolved" and found["place"]["id"] != typed_id and found["place"]["kind"] == "place":
            if re.search(rf"\bfrom\s+{re.escape(name)}\b", prompt, re.I):
                continue
            return found["place"]["name"] if typed_id else None
    return None
