"""Resolve grounded references and keep proposed changes separate from commits."""
import re
from services.edits import apply_edit

ORDINALS = ["first","second","third","fourth","fifth","sixth"]
NUMBERS = ["one","two","three","four","five","six","seven","eight","nine","ten"]


def pace_only(text):
    return bool(re.fullmatch(r"(?:please )?make it (?:more )?(relaxed|packed|balanced)[.! ]*",text.lower()))


def answer(text, **memory):
    return {"intent":"question","reply":text,"memory":memory}


def propose(service, cid, plan, instruction):
    reply = (f"Apply “{instruction}” to version {plan['version']}? This will replan the trip and may "
             "change other days. Reply Confirm or Cancel.")
    service.db.add_message(cid, "assistant", reply, {"tripId":plan["id"],"version":plan["version"],
                                                   "pending":{"instruction":instruction}})
    return {"conversationId":cid, "intent":"question","confirmation":True,"reply":reply}


def respond(service, trace, p, text, history):
    q = " ".join(text.lower().split()).rstrip("?.!")
    for n,word in enumerate(NUMBERS,1):
        q = re.sub(r"\bday "+word+r"\b", f"day {n}", q)
    last = history[-1]["extra"] if history and history[-1]["role"]=="assistant" else {}
    pending = last.get("pending")
    if q in ("confirm","yes","yes please","cancel","no","never mind"):
        if not pending:
            return answer("There’s no pending change. What would you like to adjust?")
        if q in ("cancel","no","never mind"):
            return answer("Cancelled. Your itinerary is unchanged.")
        if last["version"] != p["version"] or service.require_plan(p["id"])["version"] != p["version"]:
            return answer("The trip has changed. Open its latest version and ask again.")
        result = (service.revise(trace,p["id"],pending["instruction"]) if "instruction" in pending
                  else apply_edit(service,trace,p["id"],pending))
        if not result.get("tripId"):
            return answer(result["needsInput"]["question"])
        saved = service.require_plan(p["id"],result["version"])
        return {**result,"intent":"modify_plan","reply":f"Saved version {saved['version']}. "
                f"Estimated total {saved['budget']['currency']} {saved['budget']['total']:,}."}
    def proposal(label, **change):
        return {**answer(label+" Reply Confirm or Cancel.",version=p["version"],
                         pending=dict(version=p["version"],**change)), "confirmation":True}
    local = p.get("local") or {}
    hotels = local.get("stays",[])
    if re.search(r"\b(hotel|stay|hotels|stays)\b",text.lower()) and re.search(r"\b(offers?|quotes?|rates?)\b",text.lower()):
        from services.stay_offers import offers
        quotes=offers(p)
        if not quotes:
            return answer("No current matching quotes. Open Book your trip to check property sites.")
        return answer("Group totals including taxes, lowest first. Check room and cancellation terms.\n" +
                      "\n".join(f"{o['name']} via {o['provider']}: {o['currency']} {o['total']} ({o['terms']}) {o['url']}" for o in quotes[:5]))
    food = list({f["id"]:f for rows in local.get("food",{}).values() for f in rows}.values())
    sights = [(d["day"],i) for d in p["itinerary"] for i in d["items"] if i["kind"]=="visit"]
    refs = last.get("refs",[])
    if re.search(r"\b(how far|distance|how long|directions|route)\b",q):
        points = [dict(i,name=i["title"]) for _,i in sights] + hotels + food
        named = [a for a in points if a["name"].lower() in q and a.get("lat") is not None]
        named.sort(key=lambda a:q.index(a["name"].lower()))
        if hotels and "hotel" in q and not any(a in hotels for a in named):
            if "that hotel" in q and len(refs)!=1:
                return answer("Which hotel do you mean? Ask me to compare hotels first.")
            hotel = next((h for h in hotels if len(refs)==1 and h["id"]==refs[0]),hotels[0]) if "that hotel" in q else hotels[0]
            named.insert(0,hotel)
        if len(named)==2:
            return route_answer(trace,*named)
    if re.search(r"\b(?:near|around|close to) (?:my|the|our|suggested) (?:hotel|stay|hostel)\b",q):
        if not hotels:
            return answer("There’s no suggested stay yet. Which place should I search around?")
        return nearby(hotels[0],food if re.search(r"\b(food|eat|restaurant|cafe)",q) else
                      p.get("_research",{}).get("attractions",[]))
    if q in ("what is my route","show my route"):
        return answer("Which day should I show? Try ‘route for day 2’.")
    if re.fullmatch(r"(?:show )?(?:my )?route (?:for |on )?day \d+",q):
        n = int(q.split()[-1])
        if 1<=n<=len(p["itinerary"]):
            d = p["itinerary"][n-1]
            lines = [f"Day {n} · {d['km']} km " + ("by road" if d.get("route") else "straight line")]
            lines.extend(f"- {i['time']} {i['title']} · about {i['travelMin']} min to get there"
                         for i in d["items"] if i["kind"]=="visit")
            return answer("\n".join(lines))
    ordinal = next((i for i,w in enumerate(ORDINALS) if re.search(r"\b"+w+r"\b", q)),None)
    if re.search(r"\b(compare|show|list|suggest|recommend)\b",q) and re.search(r"\b(hotels?|stays?|restaurants?|cafes?)\b",q):
        rows = hotels if re.search(r"\b(hotels?|stays?)\b",q) else food
        if "cafe" in q:
            rows = [r for r in rows if r.get("food")=="cafe" or "caf" in r.get("typeLabel","").lower()]
        if not rows:
            return answer("No matching places are saved for this trip. Try searching nearby.")
        return describe(rows[:4])
    if refs and q in ("more","more options","show more","any others","other options"):
        pool = hotels if refs[0] in [s["id"] for s in hotels] else food
        seen = {k for m in history for k in m["extra"].get("refs",[])}
        rows = [r for r in pool if r["id"] not in seen]
        return describe(rows[:4]) if rows else answer("That covers the saved options in this category.")
    if ordinal is not None or re.search(r"\bthat (hotel|restaurant|place)\b",q):
        if not refs and "hotel" in q:
            refs = [h["id"] for h in hotels]
        if refs:
            if ordinal is None and len(refs)>1:
                return answer("Which one do you mean? Give me its number.",refs=refs)
            index = ordinal or 0
            if index >= len(refs):
                return answer(f"I listed {len(refs)} options. Which one?",refs=refs)
            row = next((x for x in hotels+food+p.get("_research",{}).get("attractions",[]) if x["id"]==refs[index]),None)
            if row:
                if row in hotels and re.search(r"\b(use|choose|switch|pick|stay at)\b",q):
                    return proposal(f"Use {row['name']} as the base for all days? No booking will be made.",
                                    action="stay",key=row["id"])
                return describe([row])
    day = re.search(r"\bday\s*(\d+)\b",q)
    number = int(day[1]) if day else None
    if day and not 1 <= number <= len(p["itinerary"]):
        return answer(f"This trip has {len(p['itinerary'])} days. Try asking about day 1.")
    if day and re.search(r"\b(cost|budget|spending|how much)\b",q) and not re.search(r"\b(add|change|remove|reduce|increase|hotel|meal|food|ticket)\b",q):
        from services.budget_service import daily_estimates
        total = daily_estimates(p)[number-1]
        cur = p["budget"]["currency"]
        return answer(f"Day {number} is estimated at {cur} {total:,} for the group, about "
                      f"{cur} {round(total/p['travellers']):,} each. This includes planned visits, transport, "
                      "any overnight stay and a share of food and contingency costs.")
    if day and q != text.lower().strip().rstrip("?.!"):
        from agents.assistant import _saved_answer
        reply = _saved_answer(q,p)
        if reply:
            return answer(reply)
    if day and re.fullmatch(r"(?:please )?make day \d+ (?:more )?relaxed",q):
        options = [i for n,i in sights if n==number]
        if len(options)<2:
            return answer("There’s at most one planned visit that day. Would a later start help?")
        item = options[-1]
        return proposal(f"Remove {item['title']} from day {number} to allow more free time?",
                        action="remove",key=item["placeId"])
    if day and re.search(r"\b(?:replace|change|switch)\b",q) and re.search(r"\b(?:breakfast|lunch|dinner)\b",q):
        meal = re.search(r"\b(breakfast|lunch|dinner)\b",q)[1]
        stop = next((i for i in p["itinerary"][number-1]["items"] if i["kind"]=="meal" and
                     i["title"].lower().startswith(meal)),None)
        if not stop:
            return answer(f"Day {number} has no {meal} stop. Which meal should I change?")
        choices = [f for f in local.get("food",{}).get(str(number),[]) if f["id"]!=(stop.get("venue") or {}).get("id")]
        if "vegetarian" in q:
            choices = [f for f in choices if f.get("vegetarian")]
        if choices:
            return proposal(f"Switch day {number} {meal} to {choices[0]['name']}?",
                            action="meal",key=choices[0]["id"],value=meal,day=number)
        return answer("I couldn’t verify a suitable alternative for that meal. Nothing changed.")
    match = re.match(r"^(?:(?:can|could|would) you )?(?:please )?(move|remove|replace|add) (.+)",q)
    if match:
        op,what = match.groups()
        catalog = p.get("_research",{}).get("attractions",[])
        available = [a for a in catalog if a["id"] not in {i["placeId"] for _,i in sights}]
        if op=="add" and day:
            choices = [a for a in available if a["name"].lower() in what]
            if len(choices)==1:
                return proposal(f"Add {choices[0]['name']} to day {number}?",action=op,
                                key=choices[0]["id"],day=number,position=100)
        if op in ("remove","replace","move"):
            matches = [(n,i) for n,i in sights if (op=="move" or not number or n==number)
                       and (i["title"].lower() in what or (i.get("category") and
                            re.search(r"\b"+re.escape(i["category"])+r"\b",what)))]
            exact = [(n,i) for n,i in matches if i["title"].lower() in what]
            matches = exact or matches
            if len(matches)>1:
                return answer("Which stop do you mean? "+", ".join(i["title"] for n,i in matches))
            if matches:
                n,item = matches[0]
                key = item["placeId"]
                if op=="move":
                    return proposal(f"Move {item['title']} to the first visit on day {number or n}?",
                                    action=op,key=key,day=number or n)
                if op=="remove":
                    return proposal(f"Remove {item['title']} from day {n}?",action=op,key=key)
                if " with " in what:
                    available = [a for a in available if a["name"].lower() in what.split(" with ")[-1]]
                if not available:
                    return answer("I couldn’t find a matching alternative in the researched sights.")
                alt = max(available,key=lambda a:(a.get("matchesInterests",False),a.get("score",0)))
                return proposal(f"Replace {item['title']} on day {n} with {alt['name']} "
                                f"({alt['category']}, about {alt['visitMinutes']} min)?",
                                action=op,key=key,value=alt["id"])
    return None


def route_answer(trace,a,b):
    from services import routing_service, geo_service
    from utils.errors import ToolError
    points = [(i["lat"],i["lon"]) for i in (a,b)]
    try:
        route = routing_service.route(points)
        detail = f"{route['km']} km by road, about {round(route['legs'][0]['osrmMinutes'])} min driving (OSRM estimate without traffic)"
    except (ToolError, ValueError, KeyError, TypeError, IndexError):
        km = geo_service.distance_km(*points[0],*points[1])
        detail = f"{km:.1f} km in a straight line. Road estimates are unavailable"
    trace.add("Travel Assistant","tool","Checked the route between saved locations",detail)
    return answer(f"**{a['name']}** to **{b['name']}** is {detail}.\n"
                  f"[Directions](https://www.google.com/maps/dir/?api=1&origin={a['lat']},{a['lon']}"
                  f"&destination={b['lat']},{b['lon']})")


def nearby(base, options):
    from utils.geo_math import distance_km
    pairs = [(distance_km(base["lat"],base["lon"],a["lat"],a["lon"]),a)
             for a in options if a.get("lat") is not None and a.get("lon") is not None]
    if not pairs:
        return answer("I have no saved places in this category yet.")
    rows = sorted(pairs,key=lambda pair:pair[0])[:4]
    return answer(f"Closest saved places to **{base['name']}** by straight-line distance\n"+
                  "\n".join(f"- **{a['name']}** · {km:.1f} km" for km,a in rows),
                  refs=[a["id"] for km,a in rows])


def discovery(message,history):
    from agents.parsing import find_place_names,parse_request
    from services.weather_service import today
    names = find_place_names(message)
    if len(names)==1 and re.fullmatch(r"(?:i (?:want|would like) to (?:visit|explore|go to)|i'm interested in) .+",message.strip(),re.I):
        return message,answer(f"What would you enjoy in {names[0]}? History, food and cafés, nature, shopping, or a mix?",
                              destination=names[0])
    previous = next((m["extra"]["destination"] for m in reversed(history) if m["extra"].get("destination")),None)
    if previous and not names:
        if re.match(r"^(?:plan|build|create|make) (?:it|a trip|an itinerary|\d+ days?)\b",message,re.I):
            preferences = [m["content"] for m in history[-6:] if m["role"]=="user" and
                           parse_request(m["content"],today()).get("interests")]
            return f"Plan a trip to {previous}. {message}. "+". ".join(preferences[-1:]),None
        if history[-1]["extra"].get("destination"):
            return f"Things to do in {previous}. {message}",None
    return message,None


def describe(rows):
    lines = []
    for n,r in enumerate(rows,1):
        link = r.get("website") or r.get("url")
        source = ("Website" if r.get("website") else "Source")
        facts = [r.get("description"),r.get("typeLabel"),", ".join(r.get("cuisine") or []),r.get("fullAddress") or r.get("address"),
                 r.get("reason"),f"[{source}]({link})" if link else None]
        lines.append(f"{n}. **{r['name']}** — "+" · ".join(x for x in facts if x))
    lines.append("From OpenStreetMap. Check prices and availability directly.")
    return answer("\n".join(lines),refs=[r["id"] for r in rows])
