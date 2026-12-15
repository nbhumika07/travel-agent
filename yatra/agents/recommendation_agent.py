"""Travel Recommendation Agent: improves the plan with extra places that match the
traveller, similar destinations, and tips grounded in the plan's own data (weather,
budget, pace, travel). With an LLM it adds a few personalised tips; it never adds facts
that are not in the data it is given."""
from __future__ import annotations

import json

from langchain_core.runnables import RunnableConfig

from services import fx
from services import llm_service as llm
from services import osm_service as osm
from agents import local_explorer
from agents.tools import TOOLS, run_tool
from agents.common import RECOMMEND, trace_of

LOCAL_NOTE = ("Real places from OpenStreetMap. Yatra does not know their prices, ratings or availability: "
              "the accommodation estimate is a typical rate for your stay level, so check before you book.")

TIPS_SYSTEM = (
    "You are the Travel Recommendation Agent of Yatra. Using ONLY the facts provided, write 2 or 3 short, "
    "personalised travel tips for this trip (each: title max 6 words, detail max 30 words). Do not invent "
    "prices, opening hours, events or places. Reply as JSON: {\"tips\": [{\"title\": \"...\", \"detail\": \"...\"}]}"
)


def _fmt(amount: int, currency: str) -> str:
    return f"{fx.SYMBOLS.get(currency, currency + ' ')}{amount:,}"


def _varied(places: list[dict], per_category: int) -> list[dict]:
    """Keep the order, but no more than `per_category` of one kind (not four temples in a row)."""
    counts: dict[str, int] = {}
    out = []
    for p in places:
        kind = p.get("category") or "other"
        if counts.get(kind, 0) < per_category:
            counts[kind] = counts.get(kind, 0) + 1
            out.append(p)
    return out


def recommend_node(state: dict, config: RunnableConfig) -> dict:
    trace = trace_of(config)
    req, place = state["requirements"], state["place"]
    budget, days = state["budget"], state["itinerary"]
    trace.add(RECOMMEND, "agent", "Improving the plan with recommendations")
    recs: list[dict] = []

    scheduled = {i.get("placeId") for d in days for i in d["items"]}
    excluded = set(state.get("excluded") or [])
    folded = {name for d in days for i in d["items"] for name in i.get("alsoHere", [])}
    extra = [p for p in state["research"]["attractions"]
             if p["id"] not in scheduled and p["id"] not in excluded and p["name"] not in folded]
    extra.sort(key=lambda p: (not p["matchesInterests"], -p["score"]))
    extra = _varied(extra, per_category=2)
    for p in extra[:4]:
        reason = (f"a {p['category']} that matches your interests but didn't fit the schedule"
                  if p["matchesInterests"] else
                  f"a well-documented {p['category']} {p['distanceKm']} km from the centre, if you have spare time")
        recs.append({"type": "place", "title": p["name"], "detail": f"{p['description'] or p['category']} · "
                     f"{p['distanceKm']} km from the centre", "reason": reason.capitalize() + ".",
                     "image": p["image"], "url": p["url"], "placeId": p["id"], "source": p.get("source")})
    free = [p for p in extra[4:] if p["entryFeeInr"] == 0 or p.get("feeTag") is False][:2]
    for p in free:
        recs.append({"type": "place", "title": p["name"], "detail": f"{p['description'] or p['category']}",
                     "reason": "Budget-friendly alternative: usually free to visit.", "image": p["image"],
                     "url": p["url"], "placeId": p["id"], "source": p.get("source")})

    # Other things to do near the sights (viewpoints, parks, museums...), from OpenStreetMap.
    visits = [i for d in days for i in d["items"] if i["kind"] == "visit" and i.get("lat") is not None]
    if visits:
        centre = (sum(v["lat"] for v in visits) / len(visits), sum(v["lon"] for v in visits) / len(visits))
        names = {v["title"] for v in visits} | {p["name"] for p in state["research"]["attractions"]}
        for a in local_explorer.activities_for_plan(trace, RECOMMEND, place, req["interests"], names, centre):
            recs.append({"type": "activity", "title": a["name"], "placeId":a["id"], "feeTag":a.get("fee"),
                         "detail": " · ".join(x for x in (a["type"], a.get("address")) if x),
                         "reason": a["why"], "url": a.get("website") or a["url"], "source": a["source"],
                         "lat": a["lat"], "lon": a["lon"], "openingHours": a.get("openingHours")})

    weather = state["research"].get("weather") or {}
    for d in weather.get("days", []):
        if d.get("tempMax") is not None and d["tempMax"] >= 35:
            recs.append({"type": "weather", "title": "Beat the heat",
                         "detail": f"Up to {round(d['tempMax'])}°C on {d['date']}: start early and keep "
                                   f"outdoor sights for the morning."})
            break
    for d in weather.get("days", []):
        if d.get("tempMin") is not None and d["tempMin"] <= 8:
            recs.append({"type": "weather", "title": "Pack warm layers",
                         "detail": f"Lows around {round(d['tempMin'])}°C on {d['date']}."})
            break
    wet = [d["date"] for d in weather.get("days", []) if d.get("wet")]
    if wet:
        recs.append({"type": "weather", "title": "Carry rain gear",
                     "detail": f"Rain is likely on {', '.join(wet)}; those days start with indoor places."})

    if budget.get("withinBudget") is True and budget.get("difference", 0) > 0:
        recs.append({"type": "budget", "title": "Room in your budget",
                     "detail": f"About {_fmt(budget['difference'], budget['currency'])} to spare: enough for a "
                               f"guided tour or a nicer dinner."})
    elif budget.get("withinBudget") is False:
        recs.append({"type": "budget", "title": "Over budget",
                     "detail": f"The estimate is {_fmt(-budget['difference'], budget['currency'])} above your "
                               f"budget. Choose an option above or adjust the plan."})
    if budget["style"] != req["style"]:
        recs.append({"type": "budget", "title": f"{budget['style'].capitalize()} stays chosen",
                     "detail": f"Accommodation was lowered from {req['style']} to {budget['style']} to fit your budget."})
    travel = next((c for c in budget["categories"] if c["key"] == "travel"), None)
    if travel and travel.get("mode") == "flight":
        recs.append({"type": "tip", "title": "Book flights early",
                     "detail": "Fares on this route are estimated; booking a few weeks ahead usually costs less."})

    similar = run_tool(trace, RECOMMEND, TOOLS["recommend_destinations"],
                       {"interests": req["interests"] or state.get("destinationTags") or ["culture"],
                        "exclude": [place["name"]]})
    if isinstance(similar, list):
        for d in similar[:3]:
            matched = ", ".join(d["matched"]) if d["matched"] else ", ".join(d["tags"][:2])
            recs.append({"type": "destination", "title": d["name"], "detail": f"{d['country']} · good for {matched}",
                         "reason": f"Shares your interest in {matched}.", "source": "Yatra destination catalogue"})

    tips = _llm_tips(trace, state, recs)
    recs = tips + recs

    local = _local(state, days)
    if local:
        trace.add(RECOMMEND, "decision", "Chose places to stay and eat near the plan",
                  f"{len(local['stays'])} stays ({sum(1 for x in local['stays'] if x['fitsStyle'])} match "
                  f"{budget['style']} level), {sum(len(v) for v in local['food'].values())} places to eat")
    trace.add(RECOMMEND, "handoff", "Recommendations ready",
              f"{len(recs)} suggestion(s)" + (f", {len(local['stays'])} places to stay" if local else ""))
    return {"recommendations": recs, "local": local}


def _local(state: dict, days: list[dict]) -> dict | None:
    """Real stays (with the reason each was picked) and places to eat for each day: the
    ones in the schedule first, then other listed places near that day's sights."""
    research = state["research"]
    if not research.get("stays") and not research.get("food"):
        return None
    stays = []
    for s in state.get("stays") or []:
        reasons = [f"{s['distanceKm']} km from the middle of your sights"]
        if s["fitsStyle"]:
            reasons.insert(0, f"matches your {state['budget']['style']} stay level")
        if s.get("stars"):
            reasons.append(f"{s['stars']}-star property classification on OpenStreetMap")
        stays.append({**s, "reason": "; ".join(reasons).capitalize() + "."})
    used = {i["venue"]["id"] for d in days for i in d["items"] if i.get("venue") and i["venue"].get("id")}
    food: dict[str, list[dict]] = {}
    for d in days:
        scheduled = [{**i["venue"], "lat": i["lat"], "lon": i["lon"], "food": "restaurant",
                      "reason": f"In your plan for {i['title'].split(' at ')[0].lower()}."}
                     for i in d["items"] if i["kind"] == "meal" and i.get("venue")]
        points = [(i["lat"], i["lon"]) for i in d["items"] if i["kind"] == "visit" and i.get("lat") is not None]
        more = []
        if points:
            centre = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
            more = [{**f, "reason": f"Also near day {d['day']}'s sights ({f['distanceKm']} km)."}
                    for f in osm.pick_food(research.get("food") or [], centre, used, limit=2)]
        food[str(d["day"])] = scheduled + more
    return {"version": None, "fetchedAt": research.get("localFetchedAt"), "stays": stays, "food": food,
            "source": research.get("localSource") or "OpenStreetMap (live)", "note": LOCAL_NOTE}


def _llm_tips(trace, state: dict, recs: list[dict]) -> list[dict]:
    if not llm.enabled():
        return []
    req, place = state["requirements"], state["place"]
    facts = {
        "destination": place["name"], "country": place["country"], "days": req["days"],
        "travellers": req["travellers"], "interests": req["interests"], "pace": req["pace"],
        "about": (state.get("destinationInfo") or {}).get("extract", "")[:600],
        "scheduled": [{"day": d["day"], "places": [i["title"] for i in d["items"] if i["kind"] == "visit"]}
                      for d in state["itinerary"]],
        "weather": [{k: w.get(k) for k in ("date", "summary", "tempMax", "tempMin")}
                    for w in (state["research"].get("weather") or {}).get("days", [])],
        "budget": {"total": state["budget"]["total"], "currency": state["budget"]["currency"],
                   "limit": state["budget"].get("limit")},
    }
    data = llm.complete_json(trace, RECOMMEND, "write personalised tips", TIPS_SYSTEM,
                             json.dumps(facts, ensure_ascii=False, default=str))
    tips = []
    for tip in (data or {}).get("tips", [])[:3]:
        if isinstance(tip, dict) and isinstance(tip.get("title"), str) and isinstance(tip.get("detail"), str):
            tips.append({"type": "tip", "title": tip["title"][:60], "detail": tip["detail"][:240]})
    return tips
