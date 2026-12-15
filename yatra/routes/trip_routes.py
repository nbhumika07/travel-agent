"""Trips: create (background planning), read, versions, compare, edit, delete."""
from __future__ import annotations

import secrets
from services import osm_service
from pydantic import field_validator
from urllib.parse import urlsplit
from typing import Literal

from flask import Blueprint, request, url_for
from pydantic import BaseModel, Field

from agents import orchestrator
from agents.common import BUDGET, ITINERARY, PLANNER, RECOMMEND, RESEARCH
from database.models import ReviseRequest, TripRequest, Style
from services.edits import Edit, preview
from routes.common import accepted, body, db, start_action, trips
from utils.errors import AppError

bp = Blueprint("trips", __name__, url_prefix="/api/trips")
AGENTS = (PLANNER, RESEARCH, BUDGET, ITINERARY, RECOMMEND)


class StopChange(BaseModel):
    title: str = Field(min_length=1, max_length=160)


def _version_arg() -> int | None:
    version = request.args.get("version", type=int)
    if "version" in request.args and version is None:
        raise AppError("VALIDATION", "version must be a whole number.", 422)
    return version



class Scenario(BaseModel):
    travellers: int = Field(ge=1, le=12)
    style: Style
    version: int = Field(ge=1)


@bp.post("/<trip_id>/estimate")
def estimate(trip_id):
    scenario = body(Scenario)
    plan = trips().require_plan(trip_id, scenario.version)
    return preview(plan, scenario.travellers, scenario.style)


@bp.post("/<trip_id>/edit")
def edit_trip(trip_id: str):
    change = body(Edit)
    trips().require_plan(trip_id)
    return accepted(start_action("edit", {"tripId": trip_id, "change": change.model_dump()}))


@bp.post("")
def create_trip():
    trip_request = body(TripRequest)
    # Only what the client actually sent: defaults must not override a free-text prompt.
    data = trip_request.model_dump(mode="json", exclude_unset=True)
    if not (data.get("prompt") or data.get("destination") or data.get("interests")):
        raise AppError("VALIDATION", "Tell us where you'd like to go, or what kind of trip you want.", 422)
    trips().remember_preferences(data)
    return accepted(start_action("plan", {"request": data}))


@bp.get("")
def list_trips():
    return {"trips": trips().summaries(), "storage": db().mode}


@bp.get("/<trip_id>")
def get_trip(trip_id: str):
    plan = trips().require_plan(trip_id, _version_arg())
    return {**orchestrator.public(plan), "latestVersion": db().list_versions(trip_id)[-1]["version"]}


@bp.delete("/<trip_id>")
def delete_trip(trip_id: str):
    if not db().delete_trip(trip_id):
        raise AppError("NOT_FOUND", "That trip does not exist.", 404)
    return {"deleted": trip_id}


@bp.get("/<trip_id>/versions")
def list_versions(trip_id: str):
    trips().require_plan(trip_id)
    return {"tripId": trip_id, "versions": [{
        "version": v["version"], "createdAt": v["created_at"], "instruction": v["instruction"],
        "total": v["total"], "currency": v["currency"]} for v in db().list_versions(trip_id)]}


@bp.get("/<trip_id>/compare")
def compare_versions(trip_id: str):
    a = request.args.get("from", type=int)
    b = request.args.get("to", type=int)
    if a is None or b is None:
        raise AppError("VALIDATION", "Give two versions to compare: ?from=1&to=2", 422)
    return trips().compare(trip_id, a, b)


@bp.post("/<trip_id>/versions")
def create_version(trip_id: str):
    """A change in plain words ('make it cheaper', 'add a beach day'). Runs the agents and
    saves the result as a new version; earlier versions are kept."""
    change = body(ReviseRequest)
    trips().require_plan(trip_id)
    return accepted(start_action("revise", {"tripId": trip_id, "instruction": change.instruction}))


@bp.post("/<trip_id>/stops/remove")
def remove_stop(trip_id: str):
    stop = body(StopChange)
    plan = trips().require_plan(trip_id)
    titles = {i["title"] for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit"}
    if stop.title not in titles:
        raise AppError("NOT_FOUND", f"{stop.title} is not in this plan.", 404)
    return accepted(start_action("revise", {"tripId": trip_id, "instruction": f"Remove {stop.title}"}))


@bp.post("/<trip_id>/stops/add")
def add_stop(trip_id: str):
    stop = body(StopChange)
    trips().require_plan(trip_id)
    return accepted(start_action("revise", {"tripId": trip_id, "instruction": f"Add {stop.title}"}))


@bp.post("/<trip_id>/accept")
def accept_trip(trip_id: str):
    trips().require_plan(trip_id)
    return accepted(start_action("accept", {"tripId": trip_id}))


@bp.post("/<trip_id>/local")
def refresh_local(trip_id: str):
    trips().require_plan(trip_id)
    return accepted(start_action("local", {"tripId": trip_id}))


@bp.get("/<trip_id>/recommendations")
def recommendations(trip_id: str):
    plan = trips().require_plan(trip_id, _version_arg())
    research = plan.get("_research") or {}
    scheduled = {i["title"] for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit"}
    spare = [{"title": a["name"], "category": a.get("category"), "image": a.get("image"),
              "description": a.get("description", ""), "lat": a.get("lat"), "lon": a.get("lon")}
             for a in research.get("attractions", []) if a.get("name") not in scheduled][:12]
    return {"tripId": trip_id, "version": plan["version"], "recommendations": plan["recommendations"],
            "unscheduled": spare, "local": plan.get("local")}


@bp.get("/<trip_id>/agents")
def agent_status(trip_id: str):
    """What each agent did for the stored version (from its recorded activity log)."""
    plan = trips().require_plan(trip_id, _version_arg())
    steps = plan.get("agentTrace", [])
    agents = []
    for name in AGENTS:
        own = [s for s in steps if s["agent"] == name]
        failed = [s for s in own if s["status"] == "failed"]
        agents.append({"agent": name, "steps": len(own),
                       "state": "completed" if own and not failed else ("failed" if failed else "skipped"),
                       "last": own[-1]["title"] if own else None})
    return {"tripId": trip_id, "version": plan["version"], "agents": agents}


@bp.get("/<trip_id>/share")
def share_status(trip_id: str):
    trips().require_plan(trip_id)
    token = db().get_share_token(trip_id)
    return {"shared": bool(token), "url": url_for("main.shared_trip", token=token, _external=True) if token else None}


@bp.post("/<trip_id>/share")
def share_trip(trip_id: str):
    """Make a read-only link. The token is random and unguessable; turning sharing off
    and on again makes a new link, so old links stop working."""
    trips().require_plan(trip_id)
    token = db().get_share_token(trip_id) or secrets.token_urlsafe(16)
    db().set_share_token(trip_id, token)
    return {"shared": True, "url": url_for("main.shared_trip", token=token, _external=True)}


@bp.delete("/<trip_id>/share")
def unshare_trip(trip_id: str):
    trips().require_plan(trip_id)
    db().set_share_token(trip_id, None)
    return {"shared": False, "url": None}




class Booking(BaseModel):
    key: str = Field(min_length=1, max_length=400)
    category: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=240)
    status: Literal["Not booked", "Considering", "Booked", "Not required"]
    reference: str = Field(default="", max_length=100)
    notes: str = Field(default="", max_length=800)
    link: str = Field(default="", max_length=2000)
    amount: int | None = Field(default=None, ge=0, le=100000000)
    remove: bool = False

    @field_validator("link")
    @classmethod
    def web_link(cls, value):
        if value:
            u = urlsplit(value)
            if u.scheme != "https" or not u.hostname or u.username is not None or chr(92) in value or any(c.isspace() for c in value):
                raise ValueError("Use a public HTTPS link without credentials")
        return value


@bp.route("/<trip_id>/bookings", methods=["GET", "POST"])
def bookings(trip_id):
    trips().require_plan(trip_id)
    entry = body(Booking) if request.method == "POST" else None
    with db().connect() as conn:
        if entry and entry.remove:
            conn.execute("DELETE FROM trip_bookings WHERE trip_id=? AND item_key=?", (trip_id, entry.key))
        elif entry:
            conn.execute("""INSERT INTO trip_bookings(trip_id,item_key,status,details) VALUES (?,?,?,?)
                ON CONFLICT(trip_id,item_key) DO UPDATE SET status=excluded.status,
                details=excluded.details, updated_at=CURRENT_TIMESTAMP""",
                (trip_id, entry.key, entry.status, entry.model_dump_json()))
        rows = conn.execute("SELECT details FROM trip_bookings WHERE trip_id=? ORDER BY updated_at DESC", (trip_id,))
        return {"items": [Booking.model_validate_json(r[0]).model_dump() for r in rows]}


@bp.post("/<trip_id>/agencies")
def agencies(trip_id):
    dest = trips().require_plan(trip_id)["destination"]
    try:
        places = osm_service.travel_agencies(dest["lat"], dest["lon"])
    except osm_service.ToolError:
        raise AppError("UNAVAILABLE", "Agency directory unavailable. Try the map search.", 503)
    return {"items": places}
