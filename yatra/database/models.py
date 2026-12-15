"""Request validation and the structured plan the orchestrator must produce."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from services import fx
from services.catalog_service import INTERESTS

Pace = Literal["relaxed", "balanced", "packed"]
Style = Literal["budget", "mid", "luxury"]


Diet = Literal["vegetarian", "vegan", "jain", "halal", "any"]
Transport = Literal["flight", "train", "bus", "car", "any"]


class TripRequest(BaseModel):
    """What the traveller asked for. Either structured fields, a free-text `prompt`, or both."""
    destination: Optional[str] = Field(default=None, max_length=120)
    origin: Optional[str] = Field(default=None, max_length=120)
    # Set by a clarification button: the exact place the traveller chose (see destination_resolver.make_ref).
    destinationRef: Optional[str] = Field(default=None, max_length=300)
    originRef: Optional[str] = Field(default=None, max_length=300)
    startDate: Optional[date] = None
    endDate: Optional[date] = None
    days: Optional[int] = Field(default=None, ge=1, le=14)
    travellers: int = Field(default=2, ge=1, le=12)
    budget: Optional[float] = Field(default=None, gt=0, le=100_000_000)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    interests: list[str] = Field(default_factory=list, max_length=8)
    pace: Pace = "balanced"
    style: Style = "mid"
    notes: Optional[str] = Field(default=None, max_length=500)
    prompt: Optional[str] = Field(default=None, max_length=1000)
    diet: Optional[Diet] = None
    localMode: Literal["DRIVE","WALK","BICYCLE","TRANSIT"] = "DRIVE"
    transport: Optional[Transport] = None

    @field_validator("destination", "origin", "notes", "prompt", mode="before")
    @classmethod
    def _blank(cls, value):
        return value.strip() or None if isinstance(value, str) else value

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        value = value.upper()
        if not fx.supported(value):
            raise ValueError(f"unsupported currency {value}")
        return value

    @field_validator("interests")
    @classmethod
    def _interests(cls, value: list[str]) -> list[str]:
        cleaned = []
        for item in value:
            item = item.strip().lower()
            if item not in INTERESTS:
                raise ValueError(f"unknown interest {item!r}; choose from {', '.join(INTERESTS)}")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned

    @model_validator(mode="after")
    def _dates(self):
        if self.startDate and self.endDate:
            if self.endDate < self.startDate:
                raise ValueError("the end date must be on or after the start date")
            if (self.endDate - self.startDate).days + 1 > 14:
                raise ValueError("trips can be at most 14 days long")
        if self.endDate and not self.startDate:
            raise ValueError("add a start date as well as the end date")
        if not self.destination and not self.prompt:
            raise ValueError("tell us where you want to go (a destination or a description of the trip)")
        return self


class ReviseRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=500)


class AssistantRequest(BaseModel):
    version: Optional[int] = Field(default=None, ge=1)
    message: str = Field(min_length=1, max_length=1000)
    conversationId: Optional[str] = Field(default=None, max_length=64)
    planId: Optional[str] = Field(default=None, max_length=64)


class PreferencesBody(BaseModel):
    origin: Optional[str] = Field(default=None, max_length=120)
    currency: Optional[str] = Field(default=None, max_length=3)
    interests: list[str] = Field(default_factory=list, max_length=8)
    pace: Optional[Pace] = None
    style: Optional[Style] = None
    travellers: Optional[int] = Field(default=None, ge=1, le=12)


# ---- output: the plan --------------------------------------------------------------

class Item(BaseModel):
    time: str
    endTime: str
    kind: Literal["arrival", "visit", "meal", "free", "departure"]
    title: str
    description: str = ""
    category: Optional[str] = None
    placeId: Optional[str] = None
    image: Optional[str] = None
    url: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    durationMin: int
    travelMin: int = 0
    travelKm: float = 0
    cost: int = 0
    indoor: bool = False
    # Where each piece of information came from (see the README "Data sources" section).
    why: Optional[str] = None             # why this stop was chosen (from the agents' rules or LLM)
    source: Optional[str] = None          # e.g. "Wikipedia (live)", "OpenStreetMap (live)"
    sourceUrl: Optional[str] = None
    address: Optional[str] = None         # retrieved from OpenStreetMap when it has one
    openingHours: Optional[str] = None    # retrieved from OpenStreetMap when it has one
    timingNote: Optional[str] = None      # conflict between the schedule and listed hours
    costBasis: Optional[str] = None       # how the entry cost was worked out
    travelBasis: Optional[str] = None     # "road distance (OSRM)" or "straight line (approximate)"
    venue: Optional[dict] = None          # the real restaurant / café / stay for meals and check-in
    alsoHere: list[str] = Field(default_factory=list)  # sights inside this one, seen on the same visit


class Day(BaseModel):
    day: int
    date: Optional[str] = None
    title: str
    note: str = ""
    weather: Optional[dict] = None
    km: float = 0
    items: list[Item]
    route: Optional[dict] = None          # road geometry and its source, when a routing service answered


class BudgetCategory(BaseModel):
    key: str
    label: str
    amount: int
    source: Literal["catalogue", "estimate"]
    basis: str
    kind: Literal["estimate", "published"] = "estimate"
    confidence: Literal["low", "medium", "high"] = "low"
    mode: Optional[str] = None


class Budget(BaseModel):
    currency: str
    style: Style
    total: int
    perPerson: int
    limit: Optional[int] = None
    withinBudget: Optional[bool] = None
    difference: Optional[int] = None
    categories: list[BudgetCategory]
    notes: list[str] = []
    perDay: Optional[int] = None
    utilisation: Optional[int] = None     # % of the traveller's budget used
    savings: list[dict] = []              # what could be cut when over budget


class Recommendation(BaseModel):
    feeTag: Optional[bool] = None
    type: Literal["tip", "place", "activity", "destination", "budget", "weather"]
    title: str
    detail: str
    reason: Optional[str] = None
    source: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    openingHours: Optional[str] = None
    image: Optional[str] = None
    url: Optional[str] = None
    placeId: Optional[str] = None


class Plan(BaseModel):
    id: str
    version: int
    createdAt: str
    updatedAt: str
    status: Literal["ready", "needs_input"]
    title: str
    summary: str
    request: dict
    destination: dict
    origin: Optional[dict] = None
    startDate: Optional[str] = None
    endDate: Optional[str] = None
    days: int
    travellers: int
    pace: Pace
    style: Style
    interests: list[str]
    weather: dict
    itinerary: list[Day]
    budget: Budget
    recommendations: list[Recommendation]
    needsInput: Optional[dict] = None
    warnings: list[str] = []
    history: list[dict] = []
    agentTrace: list[dict] = []
    mode: dict
    local: Optional[dict] = None  # real places to stay and eat (OpenStreetMap), by the Recommendation Agent
    diet: Optional[str] = None
    transport: Optional[str] = None
    journey: Optional[dict] = None  # how to get there and back (mode, hours, km), estimated
