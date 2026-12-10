"""Budget Analyst: chooses an accommodation level that fits the budget before scheduling,
then costs the finished itinerary line by line. When it is over budget it prices each way
to save (cheaper stays, a cheaper way to travel, fewer paid sights), sends the itinerary
back with the biggest saving (at most twice), and finally asks the traveller if it still
does not fit. Every line says how it was worked out and how confident the estimate is."""
from __future__ import annotations

from decimal import Decimal

from langchain_core.runnables import RunnableConfig

from services import fx
from services import budget_service as costs
from services import geo_service as geo
from agents.common import BUDGET, trace_of

STYLE_ORDER = ["budget", "mid", "luxury"]
MAX_REVISIONS = 2


def _origin_km(state: dict) -> float | None:
    origin, place = state.get("originPlace"), state["place"]
    if not origin:
        return None
    return geo.distance_km(origin["lat"], origin["lon"], place["lat"], place["lon"])


def _transport(state: dict) -> str | None:
    return (state.get("constraints") or {}).get("transport") or state["requirements"].get("transport")


def _estimate(state: dict, style: str, activity_fees_inr: float, km_per_day: list[float],
              transport: str | None = "__state__") -> dict:
    req, place = state["requirements"], state["place"]
    origin = state.get("originPlace")
    # Catalogue room rates only apply to the catalogue place itself, not a namesake elsewhere.
    rates_for = place["name"] if place.get("id", "catalog:").startswith("catalog:") else ""
    return costs.estimate(destination=rates_for, country_code=place["countryCode"], days=req["days"],
                          travellers=req["travellers"], style=style, currency=req["currency"],
                          activity_fees_inr=activity_fees_inr, local_km_per_day=km_per_day,
                          origin_km=_origin_km(state),
                          transport=_transport(state) if transport == "__state__" else transport,
                          origin_name=origin["name"] if origin else None)


def _savings(state: dict, style: str, fees: float, km_per_day: list[float], total) -> list[dict]:
    """Each way to bring the cost down, priced against the current estimate."""
    options = []
    if style != "budget":
        lower = STYLE_ORDER[STYLE_ORDER.index(style) - 1]
        cheaper = _estimate(state, lower, fees, km_per_day)
        options.append({"action": "style", "value": lower, "label": f"Use {lower} stays",
                        "saving": int(total - cheaper["total"])})
    travel = next((c for c in _estimate(state, style, fees, km_per_day)["categories"] if c["key"] == "travel"), None)
    km = _origin_km(state) or 0
    if travel and travel.get("mode") == "flight" and km <= 1500:
        cheaper = _estimate(state, style, fees, km_per_day, transport="train")
        options.append({"action": "transport", "value": "train", "label": "Travel by train instead of flying",
                        "saving": int(total - cheaper["total"])})
    elif travel and travel.get("mode") in ("car", "train") and km <= 1500:
        cheaper = _estimate(state, style, fees, km_per_day, transport="bus")
        options.append({"action": "transport", "value": "bus", "label": "Travel by bus",
                        "saving": int(total - cheaper["total"])})
    if fees > 0:
        cheaper = _estimate(state, style, fees * 0.3, km_per_day)
        options.append({"action": "fees", "value": 100, "label": "Keep mostly free or low-cost sights",
                        "saving": int(total - cheaper["total"])})
    options = [o for o in options if o["saving"] > 0]
    options.sort(key=lambda o: -o["saving"])
    return options


def _fmt(amount, currency: str) -> str:
    symbol = fx.SYMBOLS.get(currency, f"{currency} ")
    return f"{symbol}{int(amount):,}"


def budget_plan_node(state: dict, config: RunnableConfig) -> dict:
    trace = trace_of(config)
    req = state["requirements"]
    style = req["style"]
    limit = req.get("budget")
    places = state["research"]["attractions"]
    per_day = {"relaxed": 2, "balanced": 3, "packed": 4}[req["pace"]]
    typical_fees = sum(p["entryFeeInr"] for p in places[: per_day * req["days"]])
    if limit is None:
        trace.add(BUDGET, "agent", "No budget given: estimating costs only", f"accommodation level: {style}")
        return {"styleEffective": style}
    trace.add(BUDGET, "agent", f"Checking which stay level and travel mode fit {_fmt(limit, req['currency'])}")
    km = _origin_km(state) or 0
    preferred = req.get("transport")
    # Keep the traveller's stay level if a cheaper way to travel makes it fit; lower it only if not.
    modes = [preferred] if preferred else [None, "train"] if 150 <= km <= 1500 else [None]
    chosen = None
    for candidate in STYLE_ORDER[: STYLE_ORDER.index(style) + 1][::-1]:
        for mode in modes:
            guess = _estimate(state, candidate, typical_fees, [10.0] * req["days"], transport=mode)
            fits = guess["total"] <= Decimal(str(limit))
            travel = next((c for c in guess["categories"] if c["key"] == "travel"), None)
            trace.add(BUDGET, "tool", f"estimate_trip_cost(style={candidate}"
                      + (f", travel={travel['mode']})" if travel else ")"),
                      f"about {_fmt(guess['total'], req['currency'])} · {'fits' if fits else 'over budget'}",
                      data={"tool": "estimate_trip_cost", "chosenBy": "rules"})
            if fits:
                chosen = (candidate, mode)
                break
        if chosen:
            break
    constraints = dict(state.get("constraints") or {})
    if chosen is None:
        chosen = ("budget", "train" if "train" in modes else None)
        trace.add(BUDGET, "decision", "Even budget stays look tight; planning with budget stays",
                  "the final check will confirm", status="fallback")
    else:
        notes = []
        if chosen[0] != style:
            notes.append(f"lowered accommodation from {style} to {chosen[0]}")
        if chosen[1] and not preferred:
            notes.append(f"chose {chosen[1]} travel to keep {chosen[0]} stays")
        trace.add(BUDGET, "decision", ("Budget plan: " + " and ".join(notes)) if notes else
                  f"{style.capitalize()} accommodation fits the budget")
    if chosen[1] and not preferred:
        constraints["transport"] = chosen[1]
    return {"styleEffective": chosen[0], "constraints": constraints}


def budget_check_node(state: dict, config: RunnableConfig) -> dict:
    trace = trace_of(config)
    req = state["requirements"]
    style = state["styleEffective"]
    days = state["itinerary"]
    fees = sum(i.get("feeInr", 0) for d in days for i in d["items"])
    estimate = _estimate(state, style, fees, [d["km"] for d in days])
    limit = req.get("budget")
    budget = {
        "currency": estimate["currency"], "style": style, "total": int(estimate["total"]),
        "perPerson": int(estimate["perPerson"]), "perDay": int(estimate["perDay"]),
        "categories": [{**c, "amount": int(c["amount"])} for c in estimate["categories"]],
        "notes": [fx.RATES_NOTE] if req["currency"] != "INR" or state["place"]["countryCode"] != "IN" else [],
    }
    budget["notes"].append("All amounts are estimates, not live prices or bookings.")
    revisions = state.get("revisions", 0)
    if limit is None:
        trace.add(BUDGET, "agent", "Costed the itinerary", f"about {_fmt(budget['total'], req['currency'])}")
        return {"budget": budget, "overBudget": False, "reviseRequested": False}

    budget["limit"] = int(limit)
    budget["difference"] = int(Decimal(str(limit)) - estimate["total"])
    budget["withinBudget"] = budget["difference"] >= 0
    budget["utilisation"] = round(float(estimate["total"]) / float(limit) * 100)
    if budget["withinBudget"]:
        trace.add(BUDGET, "agent", "Itinerary fits the budget",
                  f"{_fmt(budget['total'], req['currency'])} of {_fmt(limit, req['currency'])}, "
                  f"{_fmt(budget['difference'], req['currency'])} to spare")
        return {"budget": budget, "overBudget": False, "reviseRequested": False}

    over = -budget["difference"]
    savings = _savings(state, style, fees, [d["km"] for d in days], estimate["total"])
    budget["savings"] = savings
    biggest = sorted(budget["categories"], key=lambda c: -c["amount"])[:2]
    trace.add(BUDGET, "decision", f"Over budget by {_fmt(over, req['currency'])}: found the biggest costs",
              ", ".join(f"{c['label']} {_fmt(c['amount'], req['currency'])}" for c in biggest) +
              (" · savings: " + "; ".join(f"{o['label']} saves {_fmt(o['saving'], req['currency'])}" for o in savings)
               if savings else " · no saving left to try"))
    if revisions >= MAX_REVISIONS or not savings:
        trace.add(BUDGET, "decision", "Still over budget: asking the traveller",
                  f"over by {_fmt(over, req['currency'])} after {revisions} revision(s)", status="fallback")
        return {"budget": budget, "overBudget": True, "reviseRequested": False}

    revision = revisions + 1
    constraint = dict(state.get("constraints") or {})
    choice = savings[0]
    if choice["action"] == "style":
        style = choice["value"]
    elif choice["action"] == "transport":
        constraint["transport"] = choice["value"]
    else:
        constraint["maxFeeInr"] = 100
    trace.add(BUDGET, "decision", f"Revision {revision}: {choice['label'].lower()}",
              f"asked the Itinerary Architect to rebuild the plan (saves about "
              f"{_fmt(choice['saving'], req['currency'])})")
    return {"budget": budget, "overBudget": True, "revisions": revision, "styleEffective": style,
            "constraints": constraint, "reviseRequested": True}
