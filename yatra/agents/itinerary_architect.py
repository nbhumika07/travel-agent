"""Itinerary Architect: turns the research into a realistic day-by-day schedule.

* Places are grouped by geography: each day starts from its best remaining place and adds
  the nearest good ones, so there is little backtracking.
* Travel between stops uses road distances from OSRM when it answers (one request per
  day), otherwise straight-line distances, and every leg says which one it is.
* Breakfast, lunch and dinner are real restaurants and cafés from OpenStreetMap, the
  closest unused one to where the traveller will be, matching their diet when the map
  says so. When none is listed nearby the item says so instead of inventing one.
* Rainy days start indoors, arrival and departure days are shorter, listed opening hours
  are checked, and budget revisions can cap entry fees.
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from langchain_core.runnables import RunnableConfig


from services import fx
from services import llm_service as llm
from services import budget_service as costs
from services import geo_service as geo
from services import osm_service as osm
from services import routing_service as routing
from services.wikipedia_service import INTEREST_CATEGORIES
from utils.errors import ToolError
from agents.common import ITINERARY, trace_of

SLOTS = {"relaxed": 2, "balanced": 3, "packed": 4}
OVERNIGHT_DEPART = 20 * 60 + 30     # long train and bus journeys leave in the evening
OVERNIGHT_MIN_HOURS = 8
CAPACITY_MIN = {"relaxed": 300, "balanced": 390, "packed": 480}  # visiting + local travel per day
DAY_START = {"relaxed": 10 * 60, "balanced": 9 * 60 + 30, "packed": 9 * 60}
LABELS = {"fort": "Forts", "palace": "Palaces", "landmark": "Landmarks", "museum": "Museums",
          "religious": "Temples", "garden": "Gardens", "nature": "Nature", "market": "Markets",
          "beach": "Beaches", "wildlife": "Wildlife", "entertainment": "Entertainment"}

TITLE_SYSTEM = (
    "You are the Itinerary Agent of Yatra. For each day you get the places already scheduled. Write a short, "
    "evocative day title (max 6 words) and one practical note (max 25 words) per day. Mention only the places "
    "given; never add places, prices or opening hours. Reply as JSON: {\"days\": [{\"day\": 1, \"title\": \"...\", "
    "\"note\": \"...\"}]}"
)


def _clock(minutes: int) -> str:
    minutes = max(0, min(minutes, 23 * 60 + 59))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _pick_day_places(pool: list[dict], *, slots: int, capacity: int, prefer_indoor: bool,
                     centre: tuple[float, float], mode: str = "DRIVE") -> list[dict]:
    def allowance(km):
        if mode=="DRIVE":
            return geo.local_travel_minutes(km)
        return max(5, round(km*{"WALK":16,"BICYCLE":6,"TRANSIT":5}[mode]))

    if not pool or slots <= 0:
        return []
    seed = next((p for p in pool if p["indoor"]), pool[0]) if prefer_indoor else pool[0]
    chosen = [seed]
    used = seed["visitMinutes"] + allowance(
        geo.distance_km(centre[0], centre[1], seed["lat"], seed["lon"]))
    remaining = [p for p in pool if p is not seed]
    while len(chosen) < slots and remaining:
        last = chosen[-1]
        shortlist = sorted(remaining[:12],  # good places only, nearest of those first
                           key=lambda p: geo.distance_km(last["lat"], last["lon"], p["lat"], p["lon"])
                           - p["score"] * 0.4)
        fitting = None
        for candidate in shortlist:
            extra = candidate["visitMinutes"] + allowance(
                geo.distance_km(last["lat"], last["lon"], candidate["lat"], candidate["lon"]))
            if used + extra <= capacity:
                fitting = candidate
                break
        if fitting is None:
            break
        chosen.append(fitting)
        used += extra
        remaining.remove(fitting)
    return chosen


PART_OF = re.compile(r"\b(?:within|inside|part of|in the (?:grounds|premises|complex) of|located in)\b", re.I)


def _merge_parts(pool: list[dict], city: str) -> tuple[list[dict], list[tuple[str, str]]]:
    """A sight whose description says it is inside another sight in the pool (a temple
    within a palace complex) is not a separate stop: it becomes a note on that visit, so the
    day isn't filled with the same place twice."""
    def core(title: str) -> str:
        return re.sub(rf",\s*{re.escape(city)}$|\s*\(.*\)$", "", title, flags=re.I).strip().lower()

    parts: dict[str, list[str]] = {}
    kept_ids, merged = [], []
    for p in pool:
        text = f"{p.get('description', '')} {p.get('summary', '')}"
        whole = None
        # Temples keep their own stop (darshan times, separate queues); museums, gardens and
        # courtyards inside a palace or fort are seen on the same visit.
        if PART_OF.search(text) and p.get("category") in ("museum", "garden", "landmark", "palace", "market"):
            for q in pool:
                name = core(q["name"])
                if q is p or len(name) < 5 or name not in text.lower():
                    continue
                if geo.distance_km(p["lat"], p["lon"], q["lat"], q["lon"]) <= 0.6:
                    whole = q
                    break
        if whole is None:
            kept_ids.append(p["id"])
            continue
        merged.append((p["name"], whole["name"]))
        parts.setdefault(whole["id"], []).append(p["name"])
    kept = [{**p, "alsoHere": parts[p["id"]]} if p["id"] in parts else p for p in pool if p["id"] in kept_ids]
    return kept, merged


def _sentence(parts: list[str]) -> str:
    text = "; ".join(parts)
    return text[:1].upper() + text[1:] + "."


# ---- meals: real places to eat --------------------------------------------------------

MEAL_RADIUS_KM = {"breakfast": 1.5, "lunch": 1.5, "dinner": 2.0}
LOCAL_CUISINES = ("indian", "regional", "rajasthani", "north indian", "south indian", "gujarati", "punjabi",
                  "kerala", "bengali", "goan", "thali", "street food", "chaat", "local")
DIET_WORDS = {"vegetarian": ("vegetarian", "vegan", "jain"), "vegan": ("vegan",), "jain": ("jain", "vegetarian"),
              "halal": ("halal",)}


def _diet_match(place: dict, diet: str | None) -> bool | None:
    """True/False when OpenStreetMap says, None when it doesn't."""
    if not diet or diet == "any":
        return True
    text = " ".join([*(place.get("cuisine") or []), place.get("vegetarian") or ""]).lower()
    if any(word in text for word in DIET_WORDS.get(diet, ())):
        return True
    return None


def _pick_meal(food: list[dict], near: tuple[float, float], used: set[str], meal: str, diet: str | None,
               likes_food: bool) -> dict | None:
    candidates = []
    for p in food:
        if p["id"] in used or p["name"].lower() in ("restaurant", "cafe", "café"):
            continue
        if meal == "breakfast" and p["food"] not in ("cafe", "restaurant"):
            continue
        if diet in ("vegetarian", "vegan", "jain") and osm.looks_like_meat(p):
            continue
        km = geo.distance_km(near[0], near[1], p["lat"], p["lon"])
        if km > MEAL_RADIUS_KM[meal]:
            continue
        candidates.append((p, km))
    if not candidates:
        return None

    def rank(entry):
        p, km = entry
        local = any(c in " ".join(p["cuisine"]).lower() for c in LOCAL_CUISINES)
        return (
            _diet_match(p, diet) is not True,                 # diet confirmed by the map first
            p["food"] == "fast_food",
            0 if meal == "breakfast" and p["food"] == "cafe" else 1,
            not (likes_food and local),                       # food lovers: local cuisine first
            round(km * 2) / 2,                                 # nearest (half-km steps)...
            osm._detail(p),                                    # ...then the best documented
        )

    place, km = min(candidates, key=rank)
    used.add(place["id"])
    return {**place, "distanceKm": round(km, 1), "typeLabel": osm.FOOD_TYPES[place["food"]],
            "dietMatch": _diet_match(place, diet)}


def _meal_item(meal: str, start: int, minutes: int, venue: dict | None, near_name: str, diet: str | None,
               city: str) -> dict:
    label = meal.capitalize()
    if venue is None:
        return {"time": _clock(start), "endTime": _clock(start + minutes), "kind": "meal", "title": label,
                "description": f"OpenStreetMap lists no restaurant within {MEAL_RADIUS_KM[meal]} km of {near_name}. "
                               f"Eat near your next stop, or ask your hotel.",
                "durationMin": minutes, "source": None}
    facts = [venue["typeLabel"]]
    if venue["cuisine"]:
        facts.append(", ".join(venue["cuisine"][:2]))
    if venue.get("vegetarian"):
        facts.append(venue["vegetarian"].lower())
    reasons = [f"closest listed {venue['typeLabel'].lower()} to {near_name} ({venue['distanceKm']} km)"]
    if diet and diet != "any":
        reasons.append(f"listed as serving {diet} food" if venue["dietMatch"] else
                       f"OpenStreetMap doesn't say whether it serves {diet} food, so check before you go")
    if any(c in " ".join(venue["cuisine"]).lower() for c in LOCAL_CUISINES):
        reasons.append("local cuisine")
    return {
        "time": _clock(start), "endTime": _clock(start + minutes), "kind": "meal",
        "title": f"{label} at {venue['name']}",
        "description": " · ".join(facts) + (f" · {venue['fullAddress']}" if venue.get("fullAddress") else ""),
        "lat": venue["lat"], "lon": venue["lon"], "durationMin": minutes,
        "travelKm": venue["distanceKm"], "travelBasis": "straight line from the previous stop (approximate)",
        "why": _sentence(reasons),
        "source": "OpenStreetMap (live)", "sourceUrl": venue["url"], "address": venue.get("fullAddress"),
        "openingHours": venue.get("openingHours"),
        "venue": {k: venue.get(k) for k in ("id", "name", "typeLabel", "cuisine", "vegetarian", "website", "phone",
                                             "url", "distanceKm", "openingHours", "fullAddress")},
    }


# ---- visits ---------------------------------------------------------------------------------

HOURS_RE = re.compile(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})")


def _timing_note(hours: str | None, start: int, end: int) -> str | None:
    """A warning when the visit falls outside the hours OpenStreetMap lists (simple daily ranges only)."""
    if not hours:
        return None
    match = HOURS_RE.search(hours)
    if not match or hours.count("-") > 2:
        return None
    opens = int(match.group(1)) * 60 + int(match.group(2))
    closes = int(match.group(3)) * 60 + int(match.group(4))
    if start < opens:
        return f"Listed as opening at {_clock(opens)}: you may have to wait a little."
    if end > closes:
        return f"Listed as closing at {_clock(closes)}: go earlier or keep the visit short."
    return None


def _why(place: dict, interests: list[str], rainy: bool) -> str:
    reasons = []
    matched = [i for i in interests if place["category"] in INTEREST_CATEGORIES.get(i, set())]
    if matched:
        reasons.append(f"matches your interest in {matched[0]}")
    text = f"{place['name']} {place.get('description', '')} {place.get('summary', '')}".lower()
    if "unesco" in text or "world heritage" in text:
        reasons.append("UNESCO World Heritage Site")
    if rainy and place["indoor"]:
        reasons.append("indoors, which suits the rainy forecast")
    if not reasons:
        reasons.append(f"one of the best-documented sights near the centre ({place['distanceKm']} km)")
    return _sentence(reasons)


def _visit_item(p: dict, t: int, travel_min: int, leg_km: float, leg_basis: str, req: dict, level: float,
                rainy: bool) -> dict:
    end = t + p["visitMinutes"]
    fee_inr = 0 if p.get("feeTag") is False else p["entryFeeInr"]
    if p.get("feeTag") is False:
        cost_basis = "free entry (OpenStreetMap lists no fee)"
    elif fee_inr == 0:
        cost_basis = "usually free for this kind of place (estimate)"
    else:
        cost_basis = (f"typical fee for Indian residents at a {p['category']}, for {req['travellers']} "
                      f"(estimate, not a published price; foreign visitors often pay more)")
    return {
        "time": _clock(t), "endTime": _clock(end), "kind": "visit", "title": p["name"],
        "description": p["description"], "category": p["category"], "placeId": p["id"],
        "image": p["image"], "url": p["url"], "lat": p["lat"], "lon": p["lon"],
        "durationMin": p["visitMinutes"], "travelMin": travel_min, "travelKm": round(leg_km, 1),
        "travelBasis": leg_basis,
        "cost": int(fx.from_inr(fee_inr * level * req["travellers"], req["currency"])), "feeInr": fee_inr,
        "costBasis": cost_basis, "indoor": p["indoor"],
        "why": _why(p, req["interests"], rainy),
        "source": p.get("source") or "Wikipedia (live)", "sourceUrl": p.get("url"),
        "address": p.get("address"), "openingHours": p.get("openingHours"),
        "timingNote": _timing_note(p.get("openingHours"), t, end),
        "alsoHere": p.get("alsoHere", []),
    }


# ---- one day --------------------------------------------------------------------------------

def _legs(trace, start: tuple[float, float], places: list[dict], day: int) -> tuple[list[tuple[float, str]], dict | None]:
    """(km, basis) for each leg start -> place 1 -> place 2 ..., by road when OSRM answers."""
    points = [start] + [(p["lat"], p["lon"]) for p in places]
    straight = [(geo.distance_km(a[0], a[1], b[0], b[1]), "straight line (approximate)")
                for a, b in zip(points, points[1:])]
    if len(points) < 2:
        return straight, None
    try:
        road = routing.route(points)
    except ToolError as exc:
        trace.add(ITINERARY, "tool", f"route_day(day={day})", f"road routing unavailable ({exc}); "
                  "using straight-line distances", status="fallback", data={"tool": "route_day", "chosenBy": "rules"})
        return straight, None
    trace.add(ITINERARY, "tool", f"route_day(day={day})", f"{road['km']} km by road through {len(places)} stop(s)",
              data={"tool": "route_day", "chosenBy": "rules"})
    return [(leg["km"], "road distance (OSRM)") for leg in road["legs"]], {
        "geometry": road["geometry"], "km": road["km"], "source": road["source"]}


def _build_day(trace, number: int, day_date: date | None, places: list[dict], *, req: dict, place: dict,
               origin: dict | None, arrival: dict | None, departure: dict | None, weather: dict | None,
               level: float, food: list[dict], used_food: set[str], base: dict | None,
               stay_point: tuple[float, float]) -> dict:
    t = req.get("_dayStart", DAY_START[req["pace"]])
    items: list[dict] = []
    diet, likes_food = req.get("diet"), "food" in req["interests"]
    rainy = bool(weather and weather.get("wet"))
    city = place["name"]
    stay_name = base["name"] if base else "your stay"

    if arrival:
        travel = arrival["minutes"]
        if arrival["overnight"]:
            arrive = (OVERNIGHT_DEPART + travel) % (24 * 60)
            items.append({"time": _clock(arrive - 30), "endTime": _clock(arrive), "kind": "arrival",
                          "title": f"Arrive in {city} by overnight {arrival['label']} from {origin['name']}",
                          "description": f"Leave {origin['name']} around {_clock(OVERNIGHT_DEPART)} the evening before; "
                                         f"about {arrival['hours']} h for {arrival['km']} km (estimate, not a timetable)",
                          "durationMin": travel, "travelKm": arrival["km"],
                          "travelBasis": "straight line between the cities; time estimated for this mode"})
            t = arrive + 45
        else:
            items.append({"time": _clock(t - 60), "endTime": _clock(t - 60 + travel), "kind": "arrival",
                          "title": f"Travel from {origin['name']} to {city} by {arrival['label']}",
                          "description": f"About {arrival['hours']} h for {arrival['km']} km (estimate, not a timetable)",
                          "durationMin": travel, "travelKm": arrival["km"],
                          "travelBasis": "straight line between the cities; time estimated for this mode"})
            t = t - 60 + travel + 45
        check_in = {"time": _clock(t - 45), "endTime": _clock(t), "kind": "free", "durationMin": 45,
                    "title": f"Check in at {base['name']}" if base else "Check in and freshen up",
                    "description": (f"Suggested stay · {base['typeLabel']}"
                                    + (f" · {base['fullAddress']}" if base.get("fullAddress") else "")
                                    + ". Not booked: Yatra doesn't know prices or availability.") if base else
                                   "No stay could be suggested from OpenStreetMap for this area.",
                    "source": "OpenStreetMap (live)" if base else None, "sourceUrl": base["url"] if base else None}
        if base:
            check_in.update(lat=base["lat"], lon=base["lon"], address=base.get("fullAddress"),
                            venue={k: base.get(k) for k in ("id", "name", "typeLabel", "website", "url", "fullAddress")})
        items.append(check_in)
    else:
        venue = _pick_meal(food, stay_point, used_food, "breakfast", diet, likes_food)
        items.append(_meal_item("breakfast", t - 60, 45, venue, stay_name, diet, city))

    from services.map_service import matrix_minutes
    mode = req.get("localMode", "DRIVE")
    points = [stay_point] + [(p["lat"], p["lon"]) for p in places]
    durations = matrix_minutes(points, mode)
    if mode == "DRIVE":
        legs, route = _legs(trace, stay_point, places, number)
    else:
        legs = [(geo.distance_km(*a, *b), "straight line (approximate)") for a,b in zip(points,points[1:])]
        route = None
    lunch_done = t >= 14 * 60
    prev_name, prev_point = stay_name, stay_point
    km_total = 0.0
    for index, (p, (leg_km, basis)) in enumerate(zip(places, legs)):
        if not lunch_done and t >= 12 * 60 + 30:
            venue = _pick_meal(food, prev_point, used_food, "lunch", diet, likes_food)
            items.append(_meal_item("lunch", t, 60, venue, prev_name, diet, city))
            t += 60
            lunch_done = True
        travel = (geo.road_travel_minutes(leg_km) if basis.startswith("road")
                  else geo.local_travel_minutes(leg_km))
        if index in durations:
            travel = durations[index]
            basis += " / schedule based on Google Routes " + mode.lower()
        elif mode != "DRIVE":
            # Planning allowance only, never presented as a provider travel time.
            travel = max(5, round(leg_km * {"WALK":16,"BICYCLE":6,"TRANSIT":5}[mode]))
            basis += " / rough " + mode.lower() + " schedule allowance"
        t += travel
        items.append(_visit_item(p, t, travel, leg_km, basis, req, level, rainy))
        km_total += leg_km
        t += p["visitMinutes"]
        prev_name, prev_point = p["name"], (p["lat"], p["lon"])

    if not places and not departure and t <= 17 * 60:
        items.append({"time": _clock(t), "endTime": _clock(t + 180), "kind": "free",
                      "title": f"Free time in {city}",
                      "description": "No more researched places matched this day. Explore at your own pace.",
                      "durationMin": 180})
        t += 180
    if not lunch_done and t > 12 * 60:
        start = max(t, 13 * 60)
        venue = _pick_meal(food, prev_point, used_food, "lunch", diet, likes_food)
        items.append(_meal_item("lunch", start, 60, venue, prev_name, diet, city))
        t = start + 60
    late = t > 21 * 60 + 30   # arrived too late for a sit-down dinner
    if departure and departure["overnight"]:
        dinner = max(t + 15, 18 * 60 + 30)
        venue = _pick_meal(food, prev_point, used_food, "dinner", diet, likes_food)
        items.append(_meal_item("dinner", dinner, 75, venue, prev_name, diet, city))
        leave = max(dinner + 75 + 30, OVERNIGHT_DEPART)
        arrive = (leave + departure["minutes"]) % (24 * 60)
        items.append({"time": _clock(leave), "endTime": _clock(min(leave + 60, 23 * 60 + 59)), "kind": "departure",
                      "title": f"Overnight {departure['label']} back to {origin['name']}",
                      "description": f"About {departure['hours']} h for {departure['km']} km; arrive around "
                                     f"{_clock(arrive)} the next morning (estimate, not a timetable)",
                      "durationMin": departure["minutes"], "travelKm": departure["km"],
                      "travelBasis": "straight line between the cities; time estimated for this mode"})
    elif departure:
        t = max(t + 30, 14 * 60)
        items.append({"time": _clock(t), "endTime": _clock(t + departure["minutes"]), "kind": "departure",
                      "title": f"Travel back to {origin['name']} by {departure['label']}",
                      "description": f"About {departure['hours']} h for {departure['km']} km "
                                     f"(estimate, not a timetable)",
                      "durationMin": departure["minutes"], "travelKm": departure["km"],
                      "travelBasis": "straight line between the cities; time estimated for this mode"})
    elif not late:
        dinner = max(-(-(t + 30) // 15) * 15, 19 * 60 + 30)  # next quarter hour, not before 19:30
        venue = _pick_meal(food, prev_point, used_food, "dinner", diet, likes_food)
        items.append(_meal_item("dinner", dinner, 90, venue, prev_name, diet, city))

    cats = []
    for p in places:
        label = LABELS[p["category"]]
        if label not in cats:
            cats.append(label)
    if arrival:
        title = "Arrival" + (f" & {cats[0].lower()}" if cats else "")
    elif departure and not places:
        title = "Departure day"
    else:
        title = " & ".join([cats[0]] + [c.lower() for c in cats[1:2]]) if cats else f"Exploring {city}"
    note = ""
    if rainy:
        note = f"{weather['summary']} expected ({weather.get('rainChance') or 0}% chance of rain): indoor places first."
    return {"day": number, "date": day_date.isoformat() if day_date else None, "title": title, "note": note,
            "weather": weather, "km": round(km_total, 1), "items": items, "route": route}


def itinerary_node(state: dict, config: RunnableConfig) -> dict:
    trace = trace_of(config)
    req, place = state["requirements"], state["place"]
    research = state["research"]
    origin = state.get("originPlace")
    constraints = state.get("constraints") or {}
    revising = state.get("revisions", 0) > 0
    excluded = set(state.get("excluded") or [])
    style = state.get("styleEffective") or req["style"]
    trace.add(ITINERARY, "agent", "Revising the schedule" if revising else "Building the day-by-day schedule",
              f"{req['days']} day(s), {req['pace']} pace" +
              (f", entry fees up to ₹{constraints['maxFeeInr']}" if "maxFeeInr" in constraints else ""))
    pinned = set(req.get("_pinned") or [])
    pool = [p for p in research["attractions"] if p["id"] not in excluded and p.get("lat") is not None]
    if pinned:
        # Places the traveller asked for go first, whatever their score.
        pool = [{**p, "score": p["score"] + 100} if p["id"] in pinned else p for p in pool]
        pool.sort(key=lambda p: p["score"], reverse=True)
        trace.add(ITINERARY, "decision", "Prioritised the places the traveller added", f"{len(pinned)} place(s)")
    if "maxFeeInr" in constraints:
        before = len(pool)
        pool = [p for p in pool if p["entryFeeInr"] <= constraints["maxFeeInr"] or p["id"] in pinned]
        trace.add(ITINERARY, "decision", "Filtered out pricier places for the budget",
                  f"{before - len(pool)} removed, {len(pool)} left")
    if excluded:
        trace.add(ITINERARY, "decision", "Left out places the traveller removed", f"{len(excluded)} place(s)")
    pool, merged = _merge_parts(pool, place["name"])
    if merged:
        trace.add(ITINERARY, "decision", "Folded places that are inside another sight into that visit",
                  "; ".join(f"{part} (inside {whole})" for part, whole in merged))

    # Where the traveller stays: a real place to stay that fits the accommodation level.
    stay_centre = tuple(research.get("stayCentre") or (place["lat"], place["lon"]))
    stays = osm.pick_stays(research.get("stays") or [], stay_centre, style)
    base = stays[0] if stays else None
    stay_point = (base["lat"], base["lon"]) if base else stay_centre
    trace.add(ITINERARY, "decision", f"Based the days at {base['name']}" if base else
              "No real stay found: days start from the centre of the sights",
              f"{base['typeLabel']}, {base['distanceKm']} km from the middle of the sights" if base else
              "OpenStreetMap returned no places to stay", status="done" if base else "fallback")

    weather_by_date = {d["date"]: d for d in (research.get("weather") or {}).get("days", [])}
    level = costs.cost_level(place["countryCode"])
    trip = None
    if origin:
        km = geo.distance_km(origin["lat"], origin["lon"], place["lat"], place["lon"])
        info = geo.intercity_travel(km, constraints.get("transport") or req.get("transport"), style)
        if info["mode"] != "none":
            trip = {**info, "minutes": int(round(info["hours"] * 60 / 15)) * 15,
                    "overnight": info["mode"] in ("train", "bus") and info["hours"] >= OVERNIGHT_MIN_HOURS}
    start: date | None = req.get("startDate")
    food = research.get("food") or []
    used_food: set[str] = set()
    days = []
    for n in range(1, req["days"] + 1):
        day_date = start + timedelta(days=n - 1) if start else None
        weather = weather_by_date.get(day_date.isoformat()) if day_date else None
        arrival = trip if (n == 1 and trip) else None
        departure = trip if (n == req["days"] and trip and req["days"] > 1) else None
        slots, capacity = SLOTS[req["pace"]], CAPACITY_MIN[req["pace"]]
        if arrival:
            ready = ((OVERNIGHT_DEPART + arrival["minutes"]) % (24 * 60) + 45 if arrival["overnight"]
                     else DAY_START[req["pace"]] + arrival["minutes"] - 15)
            capacity = min(capacity, max(0, 19 * 60 - ready))
            slots = min(slots, capacity // 120)
        if departure:
            if departure["overnight"]:
                capacity, slots = min(capacity, 480), min(slots, 3)   # a full day before the evening train
            else:
                capacity, slots = min(capacity, 240), min(slots, 2)
        chosen = _pick_day_places(pool, slots=slots, capacity=capacity,
                                  prefer_indoor=bool(weather and weather.get("wet")), centre=stay_point, mode=req.get("localMode","DRIVE"))
        pool = [p for p in pool if p not in chosen]
        days.append(_build_day(trace, n, day_date, chosen, req=req, place=place, origin=origin, arrival=arrival,
                               departure=departure, weather=weather, level=level, food=food,
                               used_food=used_food, base=base, stay_point=stay_point))
    visits = sum(1 for d in days for i in d["items"] if i["kind"] == "visit")
    meals = [i for d in days for i in d["items"] if i["kind"] == "meal"]
    named = sum(1 for m in meals if m.get("venue"))
    wet = [d["day"] for d in days if d["weather"] and d["weather"].get("wet")]
    trace.add(ITINERARY, "decision", f"Scheduled {visits} place(s) across {len(days)} day(s)",
              f"{named} of {len(meals)} meals at named places; grouped by distance; " +
              (f"rain-aware on day(s) {', '.join(map(str, wet))}" if wet else "no rain adjustments needed"))
    _add_titles(trace, days, place)
    return {"itinerary": days, "journey": trip, "stays": stays}


def _add_titles(trace, days: list[dict], place: dict) -> None:
    """Ask the LLM for day titles and notes (only for the places scheduled); keep the
    rule-based ones if it is unavailable or answers badly."""
    if not llm.enabled():
        return
    outline = [{"day": d["day"], "places": [{"name": i["title"], "type": i.get("category")}
                                             for i in d["items"] if i["kind"] == "visit"],
                "arrival": any(i["kind"] == "arrival" for i in d["items"]),
                "departure": any(i["kind"] == "departure" for i in d["items"]),
                "weather": (d.get("weather") or {}).get("summary")} for d in days]
    data = llm.complete_json(trace, ITINERARY, "write day titles and notes", TITLE_SYSTEM,
                             f"Destination: {place['name']}\nDays: {json.dumps(outline, ensure_ascii=False)}")
    if not data or not isinstance(data.get("days"), list):
        return
    by_day = {d.get("day"): d for d in data["days"] if isinstance(d, dict)}
    for day in days:
        suggestion = by_day.get(day["day"]) or {}
        title, note = suggestion.get("title"), suggestion.get("note")
        if isinstance(title, str) and 0 < len(title) <= 60:
            day["title"] = title.strip()
        if isinstance(note, str) and 0 < len(note) <= 200 and not day["note"]:
            day["note"] = note.strip()
