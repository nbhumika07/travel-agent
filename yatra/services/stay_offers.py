"""Compare explicitly mapped, tax-inclusive provider quotes without guessing property URLs."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, AwareDatetime, ValidationError
from utils.geo_math import distance_km


class Offer(BaseModel):
    provider: str = Field(min_length=1,max_length=80)
    propertyId: str = Field(min_length=1)
    osmId: str
    name: str
    lat: float = Field(ge=-90,le=90)
    lon: float = Field(ge=-180,le=180)
    checkin: str
    checkout: str
    guests: int
    currency: str
    total: float = Field(gt=0,allow_inf_nan=False)
    taxIncluded: bool
    available: bool
    retrieved: AwareDatetime
    expires: AwareDatetime
    terms: str = Field(min_length=1,max_length=500)
    url: str


def offers(plan):
    file = os.getenv("YATRA_OFFERS_FILE")
    if not file or not plan.get("startDate") or plan.get("days",0)<2:
        return []
    try:
        data = json.loads(Path(file).read_text(encoding="utf-8-sig"))
    except (OSError,ValueError):
        return []
    if not isinstance(data,list):
        return []
    stays={p["id"]:p for p in (plan.get("local") or {}).get("stays",[])}
    now=datetime.now(timezone.utc)
    result={}
    for raw in data:
        try:
            o=Offer.model_validate(raw)
            u=urlsplit(o.url)
            p=stays.get(o.osmId)
            if not p or not o.available or not o.taxIncluded or not o.retrieved<=now<o.expires:
                continue
            if (o.checkin,o.checkout,o.guests,o.currency)!=(plan["startDate"],plan["endDate"],plan["travellers"],plan["budget"]["currency"]):
                continue
            if o.name.strip().casefold()!=p["name"].strip().casefold() or distance_km(p["lat"],p["lon"],o.lat,o.lon)>.1:
                continue
            if u.scheme!="https" or not u.hostname or u.username is not None or not u.path.strip("/") or chr(92) in o.url or any(c.isspace() for c in o.url):
                continue
            if any(x in u.path.lower() for x in ("search","results")):
                continue
            key=(o.provider,o.propertyId,o.terms)
            if key not in result or result[key].retrieved<o.retrieved:
                result[key]=o
        except (ValidationError,ValueError,TypeError,KeyError):
            continue
    return [o.model_dump(mode="json") for o in sorted(result.values(), key=lambda o:o.total)]

