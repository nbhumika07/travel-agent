"""Trip cost estimates. Nothing here is a live price: hotel rates come from the organiser's
2026 catalogue where the city is in it, everything else is a transparent rule-of-thumb
estimate scaled by the destination's cost level, then converted at fixed indicative rates."""
from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal

from services import fx
from services.catalog_service import find_destination

STYLES = ("budget", "mid", "luxury")

# Relative cost level by country (India = 1.0). Rough, documented estimates.
COST_LEVEL = {"IN": 1.0, "NP": 0.9, "LK": 1.1, "BT": 1.6, "BD": 0.9, "TH": 1.4, "ID": 1.3, "MY": 1.4,
              "VN": 1.1, "MV": 2.8, "AE": 3.0, "QA": 3.0, "SG": 3.4, "JP": 3.2, "KR": 3.0, "CH": 5.0,
              "GB": 4.5, "FR": 4.2, "IT": 3.8, "ES": 3.5, "DE": 4.0, "US": 4.5, "AU": 4.2}
DEFAULT_COST_LEVEL = 3.0

# Baselines in INR at Indian price levels.
ROOM_PER_NIGHT = {"budget": 1800, "mid": 4500, "luxury": 11000}      # per room (2 guests)
FOOD_PER_PERSON_DAY = {"budget": 600, "mid": 1400, "luxury": 3500}
LOCAL_TRANSPORT_BASE_DAY = {"budget": 250, "mid": 600, "luxury": 1500}  # per vehicle
LOCAL_TRANSPORT_PER_KM = {"budget": 14, "mid": 22, "luxury": 38}       # per vehicle
INTERCITY_ROAD_PER_KM = {"budget": 1.2, "mid": 2.4, "luxury": 6.0}     # per person, one way
FLIGHT_BASE = {"budget": 2200, "mid": 2800, "luxury": 7000}            # per person, one way
FLIGHT_PER_KM = {"budget": 3.6, "mid": 4.5, "luxury": 11.0}
BUFFER_SHARE = Decimal("0.07")      # misc + emergency buffer together
MISC_SHARE = Decimal("0.04")        # of the subtotal; the rest of BUFFER_SHARE is the emergency buffer


def daily_estimates(plan):
    """Allocate rounded category totals without changing the group estimate."""
    days = plan["itinerary"]
    n = len(days)
    if not n:
        return []
    style = plan["style"]
    weights = {
        "travel": [1] + [0]*(n-1),
        "return": [0]*(n-1) + [1],
        "stay": [1]*(n-1) + [0],
        "activities": [sum(i.get("cost",0) for i in d["items"] if i["kind"]=="visit") for d in days],
        "local": [LOCAL_TRANSPORT_BASE_DAY[style]+LOCAL_TRANSPORT_PER_KM[style]*d["km"] for d in days],
    }
    amounts = [0]*n
    for category in plan["budget"]["categories"]:
        factors = weights.get(category["key"], [1]*n)
        if not sum(factors):
            factors = [1]*n
        cumulative = 0
        assigned = 0
        for idx, weight in enumerate(factors):
            cumulative += weight
            portion = round(category["amount"]*cumulative/sum(factors))
            amounts[idx] += portion-assigned
            assigned = portion
    amounts[0] += plan["budget"]["total"] - sum(amounts)
    return amounts


def cost_level(country_code: str) -> float:
    return COST_LEVEL.get((country_code or "").upper(), DEFAULT_COST_LEVEL)


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def room_rate(destination_name: str, country_code: str, style: str, currency: str) -> dict:
    """Nightly rate per room, from the catalogue when available."""
    curated = find_destination(destination_name)
    rates = (curated or {}).get("hotelRates")
    if rates:
        amount = fx.convert(rates[style], rates["currency"], currency)
        return {"amount": amount, "source": "catalogue",
                "basis": f"{style} rate from {rates['samples']} catalogue room-nights in {curated['name']}"}
    amount = fx.from_inr(ROOM_PER_NIGHT[style] * cost_level(country_code), currency)
    return {"amount": amount, "source": "estimate",
            "basis": f"typical {style} room rate scaled to the local cost level"}


# One-way fares per person in INR per km (estimates, not live fares).
TRAIN_PER_KM = {"budget": 1.2, "mid": 2.4, "luxury": 6.0}   # sleeper / AC 3-tier / AC 1st
BUS_PER_KM = {"budget": 0.9, "mid": 1.3, "luxury": 2.0}
CAR_PER_KM_PER_VEHICLE = {"budget": 12, "mid": 16, "luxury": 25}  # hired car with driver


def intercity_cost(km: float, travellers: int, style: str, country_code: str, currency: str,
                   preferred: str | None = None) -> dict:
    """Estimated cost of ONE way between the origin and the destination, for everyone."""
    from services.geo_service import MODE_LABELS, choose_mode

    mode = choose_mode(km, preferred, style)
    if mode == "none":
        return {"amount": Decimal(0), "mode": mode, "label": MODE_LABELS[mode],
                "basis": "origin is close to the destination"}
    if mode == "flight":
        total = (FLIGHT_BASE[style] + km * FLIGHT_PER_KM[style]) * travellers
        rate = f"typical {style} economy fare for {round(km)} km"
    elif mode == "train":
        total = km * TRAIN_PER_KM[style] * travellers
        rate = f"₹{TRAIN_PER_KM[style]}/km per person ({style} class)"
    elif mode == "bus":
        total = km * BUS_PER_KM[style] * travellers
        rate = f"₹{BUS_PER_KM[style]}/km per person"
    else:
        vehicles = math.ceil(travellers / 4)
        total = km * CAR_PER_KM_PER_VEHICLE[style] * vehicles
        rate = f"₹{CAR_PER_KM_PER_VEHICLE[style]}/km for {vehicles} hired car(s)"
    return {"amount": _money(fx.from_inr(total, currency)),
            "mode": mode, "label": MODE_LABELS[mode],
            "basis": f"{MODE_LABELS[mode]}, {round(km)} km · {rate} (estimate, not a live fare)"}


def estimate(*, destination: str, country_code: str, days: int, travellers: int, style: str,
             currency: str, activity_fees_inr: float, local_km_per_day: list[float],
             origin_km: float | None, transport: str | None = None, origin_name: str | None = None) -> dict:
    """Full cost breakdown for a trip, in `currency`."""
    nights = max(days - 1, 0)
    rooms = math.ceil(travellers / 2)
    vehicles = math.ceil(travellers / 4)
    level = cost_level(country_code)
    rate = room_rate(destination, country_code, style, currency)

    stay = _money(rate["amount"] * rooms * nights)
    food = _money(fx.from_inr(FOOD_PER_PERSON_DAY[style] * level * travellers * days, currency))
    km_total = sum(local_km_per_day) if local_km_per_day else 8.0 * days
    local_inr = (LOCAL_TRANSPORT_BASE_DAY[style] * days + LOCAL_TRANSPORT_PER_KM[style] * km_total) * vehicles
    local = _money(fx.from_inr(local_inr * level, currency))
    activities = _money(fx.from_inr(activity_fees_inr * level * travellers, currency))
    categories = [
        {"key": "stay", "label": "Accommodation", "amount": stay, "source": rate["source"],
         "basis": f"{rooms} room(s) × {nights} night(s) · {rate['basis']}"},
        {"key": "food", "label": "Food", "amount": food, "source": "estimate",
         "basis": f"{style} meals for {travellers} × {days} day(s)"},
        {"key": "local", "label": "Local transport", "amount": local, "source": "estimate",
         "basis": f"{vehicles} vehicle(s), about {round(km_total)} km of sightseeing"},
        {"key": "activities", "label": "Entry fees", "amount": activities, "source": "estimate",
         "basis": "typical entry fees for the planned places"},
    ]
    if origin_km is not None:
        travel = intercity_cost(origin_km, travellers, style, country_code, currency, transport)
        if travel["mode"] != "none":
            where = f" from {origin_name}" if origin_name else ""
            categories[0:0] = [
                {"key": "travel", "label": f"Getting there ({travel['label']})", "amount": travel["amount"],
                 "source": "estimate", "basis": f"one way{where}: {travel['basis']}", "mode": travel["mode"]},
                {"key": "return", "label": f"Return journey ({travel['label']})", "amount": travel["amount"],
                 "source": "estimate", "basis": f"one way back: {travel['basis']}", "mode": travel["mode"]},
            ]
    subtotal = sum((c["amount"] for c in categories), Decimal(0))
    buffer = _money(subtotal * BUFFER_SHARE)
    misc = _money(subtotal * MISC_SHARE)
    categories.append({"key": "misc", "label": "Miscellaneous (4%)", "amount": misc, "source": "estimate",
                       "basis": "tips, snacks, water and small purchases"})
    categories.append({"key": "buffer", "label": "Emergency buffer (3%)", "amount": buffer - misc,
                       "source": "estimate", "basis": "kept aside for delays and surprises"})
    total = subtotal + buffer
    for category in categories:
        category["kind"] = "estimate"  # no category is a live, published price
        category["confidence"] = "medium" if category["source"] == "catalogue" else (
            "low" if category["key"] in ("travel", "return", "activities") else "medium")
    return {
        "currency": currency, "style": style, "total": total, "nights": nights, "rooms": rooms,
        "perPerson": _money(total / travellers), "perDay": _money(total / max(days, 1)), "categories": categories,
    }
