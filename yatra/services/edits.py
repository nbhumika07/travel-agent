"""Versioned, targeted trip changes using only the trip's researched places."""
from datetime import date
from typing import Literal
import uuid

from pydantic import BaseModel, Field
from agents import itinerary_architect as architect, budget_analyst, recommendation_agent
from database.models import Day, Budget
from services import budget_service, geo_service, osm_service
from utils.clock import now_iso
from utils.errors import AppError


class Edit(BaseModel):
    action: Literal["duplicate", "rename", "restore", "move", "replace", "duration", "remove",
                    "add", "note", "start", "stay", "meal", "optional"]
    version: int = Field(ge=1)
    day: int = Field(default=1, ge=1, le=365)
    position: int = Field(default=1, ge=1, le=100)
    key: str = Field(default="", max_length=250)
    value: str = Field(default="", max_length=500)
    minutes: int = Field(default=60, ge=10, le=1200)


def require(ok, message="Choose a valid place or day from this trip."):
    if not ok:
        raise AppError("VALIDATION", message, 422)


def apply_edit(service, trace, trip_id, data):
    e = Edit.model_validate(data)
    current = service.require_plan(trip_id)
    if e.action not in ("restore", "duplicate") and current["version"] != e.version:
        raise AppError("CONFLICT", "Trip changed. Open its latest version and try again.", 409)
    p = service.require_plan(trip_id, e.version)
    now = now_iso()
    instruction = e.action.capitalize() + " " + (e.value or e.key)
    if e.action == "duplicate":
        p.update(id=uuid.uuid4().hex[:12], createdAt=now, version=1, history=[])
        p["title"] = p["_customTitle"] = "Copy of " + p["title"]
    else:
        p.update(version=current["version"]+1, history=current["history"])
    if e.action == "restore":
        instruction = f"Restored version {e.version}"
    elif e.action == "rename":
        require(0 < len(e.value.strip()) <= 100, "Enter a title of 1 to 100 characters.")
        p["title"] = p["_customTitle"] = e.value.strip()
    elif e.action == "note":
        require(e.day <= len(p["itinerary"]))
        p["itinerary"][e.day-1]["note"] = e.value.strip()
        instruction = f"Updated day {e.day} note"
    elif e.action != "duplicate":
        instruction = arrange(p, e, trace)
    if p.get("local"):
        p["local"]["version"] = p["version"]
    p["updatedAt"] = now
    p["history"] = (p["history"] + [{"version":p["version"], "at":now, "instruction":instruction,
                                     "total":p["budget"]["total"]}])[-20:]
    trace.add("Itinerary Architect", "decision", instruction)
    service.db.save_version(p)
    return {"tripId":p["id"], "version":p["version"], "status":p["status"], "needsInput":p.get("needsInput")}


def preview(p, travellers, style):
    """Re-price exactly these sights, holding dates, travel mode and distances fixed."""
    places = {a["id"]:a for a in p.get("_research",{}).get("attractions",[])}
    visits = [i for d in p["itinerary"] for i in d["items"] if i["kind"]=="visit"]
    require(all(i["placeId"] in places for i in visits), "This older plan lacks saved cost data.")
    fees = sum(places[i["placeId"]]["entryFeeInr"] for i in visits
               if places[i["placeId"]].get("feeTag") is not False)
    state = dict(requirements={**p["request"],"days":p["days"],"currency":p["budget"]["currency"],
                               "travellers":travellers},
                 place=p["destination"],originPlace=p.get("origin"),
                 constraints={"transport":(p.get("journey") or {}).get("mode")})
    result = budget_analyst._estimate(state,style,fees,[d["km"] for d in p["itinerary"]])
    return {k:int(result[k]) for k in ("total","perPerson","perDay","rooms")}


def arrange(p, e, trace):
    days = p["itinerary"]
    require(e.day <= len(days))
    research = p.get("_research") or {}
    places = {a["id"]:a for a in research.get("attractions", [])}
    local = p.get("local") or {}
    stays = local.get("stays", [])
    visits = {d["day"]:[i for i in d["items"] if i["kind"] == "visit"] for d in days}
    scheduled = {i["placeId"]:n for n,items in visits.items() for i in items}
    if e.action == "optional":
        require(e.key in places)
        saved = p.setdefault("optionalPlaces", [])
        if e.key in saved:
            saved.remove(e.key)
        else:
            saved.append(e.key)
        return "Updated shortlist · " + places[e.key]["name"]
    require(all(k in places for k in scheduled), "Missing research for these stops. Create a new plan to edit them.")
    affected = {e.day}
    title = f"{e.action.capitalize()} · day {e.day}"
    target = visits[e.day]
    if e.action in ("move","remove","replace","duration"):
        require(e.key in scheduled)
        origin = scheduled[e.key]
        affected = {origin}
        source = visits[origin]
        i = next(i for i in source if i["placeId"] == e.key)
        title = f"{e.action.capitalize()} {i['title']} · day {origin}"
        if e.action == "duration":
            require(e.minutes <= 360, "Allow 10 to 360 minutes per visit.")
            i["durationMin"] = e.minutes
        elif e.action == "replace":
            require(e.value in places and e.value not in scheduled)
            i.update(placeId=e.value, durationMin=places[e.value]["visitMinutes"])
            title += " with " + places[e.value]["name"]
        else:
            source.remove(i)
            if e.action == "move":
                affected.add(e.day)
                target.insert(e.position-1, i)
                title += f" to day {e.day}"
    elif e.action == "add":
        require(e.key in places and e.key not in scheduled)
        target.insert(e.position-1, {"placeId":e.key,"durationMin":places[e.key]["visitMinutes"]})
        title += " · " + places[e.key]["name"]
    elif e.action == "start":
        require(360 <= e.minutes <= 840, "Choose a start from 06:00 to 14:00.")
        require(not (e.day == 1 and p.get("journey")), "The arrival determines your first day start.")
        p.setdefault("_starts", {})[str(e.day)] = e.minutes
    elif e.action == "stay":
        require(any(s["id"] == e.key for s in stays))
        stays.sort(key=lambda s:s["id"] != e.key)
        affected = set(visits)
        title = "Stay at " + stays[0]["name"] + " (suggestion only)"
    elif e.action == "meal":
        require(e.value in ("breakfast","lunch","dinner"))
        require(any(f["id"] == e.key for f in research.get("food", [])))
        p.setdefault("_meals", {})[f"{e.day}-{e.value}"] = e.key
    req = p["_requirements"]
    city = p["destination"]
    base = stays[0] if stays else None
    start = base or city
    trip = p.get("journey")
    food = research.get("food") or []
    used = {i["venue"]["id"] for d in days if d["day"] not in affected for i in d["items"] if i.get("venue")}
    for n in sorted(affected):
        old = days[n-1]
        stops = [{**places[i["placeId"]], "visitMinutes":i["durationMin"]} for i in visits[n]]
        params = dict(req)
        if str(n) in p.get("_starts", {}):
            params["_dayStart"] = p["_starts"][str(n)]
        day = architect._build_day(trace, n, date.fromisoformat(old["date"]) if old.get("date") else None,
            stops, req=params, place=city, origin=p.get("origin"), arrival=trip if n==1 else None,
            departure=trip if n==len(days) and n>1 else None, weather=old.get("weather"),
            level=budget_service.cost_level(city["countryCode"]), food=food, used_food=used,
            base=base, stay_point=(start["lat"],start["lon"]))
        day["note"] = old["note"]
        departure = next((i for i in old["items"] if i["kind"]=="departure"),None)
        if departure:
            new_departure = next((i for i in day["items"] if i["kind"]=="departure"),None)
            if (e.action == "stay" and new_departure and new_departure["time"] > departure["time"]
                    and str(n) not in p.get("_starts",{})):
                # Keep the original departure by advancing the start of the return day.
                def minutes(value):
                    h,m = map(int,value.split(":"))
                    return h*60+m
                delay = minutes(new_departure["time"])-minutes(departure["time"])
                require(delay <= 60, "The stay is too far away for this departure. Try a closer option.")
                for item in day["items"]:
                    if item["kind"] == "departure":
                        item.update(departure)
                        continue
                    start_min = minutes(item["time"])-delay
                    end_min = minutes(item["endTime"])-delay
                    item.update(time=architect._clock(start_min),endTime=architect._clock(end_min))
                    if item["kind"]=="visit":
                        item["timingNote"] = architect._timing_note(item.get("openingHours"),start_min,end_min)
                p.setdefault("_starts",{})[str(n)] = architect.DAY_START[req["pace"]]-delay
            require(new_departure and new_departure["time"] <= departure["time"],
                    "This edit delays your departure. Move a visit to another day.")
        previous = start
        replaced = False
        for idx,item in enumerate(day["items"]):
            if item["kind"] == "visit":
                previous = item
                require(item["endTime"] <= "21:30" and item["time"] < item["endTime"],
                        "This day is too full. Move a visit to another day or shorten it.")
            if item["kind"] != "meal":
                continue
            meal = item["title"].split()[0].lower()
            choice = p.get("_meals",{}).get(f"{n}-{meal}")
            if choice:
                f = next(f for f in food if f["id"]==choice)
                km = geo_service.distance_km(previous["lat"], previous["lon"], f["lat"], f["lon"])
                require(km <= 5, "Choose a restaurant within 5 km of the preceding stop.")
                venue = {**f, "distanceKm":round(km,1), "typeLabel":osm_service.FOOD_TYPES[f["food"]], "dietMatch":False}
                h,m = map(int,item["time"].split(":"))
                changed = architect._meal_item(meal,h*60+m,item["durationMin"],venue,"your stop",None,city["name"])
                changed["why"] = f"Your selection, {km:.1f} km straight line from the preceding stop."
                day["items"][idx] = changed
                replaced |= meal == e.value
        if e.action=="meal":
            require(replaced, "There is no such meal on this day.")
        days[n-1] = Day.model_validate(day).model_dump()
    costing = [{**d,"items":[dict(i,feeInr=0 if places[i["placeId"]].get("feeTag") is False
                                      else places[i["placeId"]]["entryFeeInr"])
                             for i in d["items"] if i["kind"]=="visit"]} for d in days]
    state = dict(requirements=req, place=city, originPlace=p.get("origin"), itinerary=costing,
                 styleEffective=p["style"], research=research, stays=stays, revisions=budget_analyst.MAX_REVISIONS,
                 constraints={"transport":(trip or {}).get("mode")})
    result = budget_analyst.budget_check_node(state, {"configurable":{"trace":trace}})
    p["budget"] = Budget.model_validate(result["budget"]).model_dump()
    p["local"] = recommendation_agent._local({**state,"budget":p["budget"]},days)
    p.update(status="ready", needsInput=None)
    p["summary"] = f"{len(days)} days in {city['name']} with {sum(map(len,visits.values()))} scheduled visits."
    if result["overBudget"]:
        p["summary"] += " This edit exceeds your budget. Review savings in the budget section."
    ids = {i["placeId"] for d in days for i in d["items"] if i["kind"]=="visit"}
    p["recommendations"] = [r for r in p["recommendations"] if r["type"] not in ("budget","tip") and r.get("placeId") not in ids]
    if e.action in ("remove","replace"):
        p["_excluded"] = list(set(p.get("_excluded",[])) | {e.key})
    if e.action in ("add","replace"):
        key = e.value if e.action=="replace" else e.key
        p["_excluded"] = [k for k in p.get("_excluded",[]) if k!=key]
    p["optionalPlaces"] = [k for k in p.get("optionalPlaces",[]) if k not in ids]
    return title
