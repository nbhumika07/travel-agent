"""HTML pages (Jinja2). Data-heavy parts are filled in by the page's JavaScript."""
from __future__ import annotations

import json

from flask import Blueprint, Response, abort, render_template, request
from markupsafe import Markup

from agents import orchestrator
from agents.common import BUDGET, ITINERARY, PLANNER, RECOMMEND, RESEARCH
from routes.common import db, jobs, trips
from services import catalog_service as catalog
from services import pdf_service, budget_service

bp = Blueprint("main", __name__)

AGENT_CARDS = [
    {"name": PLANNER, "icon": "compass",
     "role": "Reads your request, works out dates, budget and interests, and asks when something is unclear."},
    {"name": RESEARCH, "icon": "landmark",
     "role": "Looks up the destination, its sights and the weather for your dates from live sources."},
    {"name": BUDGET, "icon": "wallet",
     "role": "Chooses a stay level that fits, costs every part of the trip and checks it against your budget."},
    {"name": ITINERARY, "icon": "route",
     "role": "Groups nearby sights into days, with travel times, meals and a sensible pace."},
    {"name": RECOMMEND, "icon": "sparkles",
     "role": "Finds real places to stay and eat nearby, plus tips and similar destinations."},
]
POPULAR = ["Udaipur", "Goa", "Munnar", "Varanasi", "Leh", "Hampi", "Kyoto", "Bali"]
EXAMPLES = [
    "4 days in Jaipur in March for two, budget 40,000 rupees, love forts and food",
    "A relaxed beach weekend in Goa for a family of four",
    "5 days in Manali for adventure, mid-range stays",
    "Bangalore to Mysore for 2 days, heritage and gardens",
]


def as_json(value) -> Markup:
    """JSON for a <script type="application/json"> block (safe against </script>)."""
    text = json.dumps(value, ensure_ascii=False, default=str)
    return Markup(text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


@bp.app_template_filter("money")
def money(amount, currency: str = "INR") -> str:
    symbols = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}
    value = f"{int(round(amount or 0)):,}"
    return f"{symbols[currency]}{value}" if currency in symbols else f"{currency} {value}"


def _as_date(value):
    from datetime import date, datetime

    if isinstance(value, (date, datetime)):
        return value
    text = str(value or "")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")) if "T" in text else date.fromisoformat(text)
    except ValueError:
        return None


@bp.app_template_filter("weekday")
def weekday(value) -> str:
    parsed = _as_date(value)
    return parsed.strftime("%a %d %b") if parsed else str(value or "")


@bp.app_template_filter("longdate")
def longdate(value) -> str:
    parsed = _as_date(value)
    return f"{parsed.day} {parsed.strftime('%b %Y')}" if parsed else str(value or "")


@bp.app_context_processor
def shared():
    return {"agent_cards": AGENT_CARDS, "nav_path": request.path}


HERO_PLACES = ["Udaipur", "Munnar", "Hampi", "Leh"]


@bp.app_template_filter("thumb")
def thumb_filter(url, width: int = 330):
    from services import wikipedia_service as wiki

    return wiki.thumb(url, width)


@bp.get("/")
def index():
    from datetime import date

    popular = [catalog.find_destination(n) for n in POPULAR]
    hero_name = HERO_PLACES[date.today().day % len(HERO_PLACES)]
    hero = catalog.find_destination(hero_name)
    # Photos already in the cache go straight into the HTML: no extra request before they load.
    cached = db().cached_images([d.get("wikiTitle", d["name"]) for d in [*popular, hero] if d])
    images = {d["name"]: (cached.get(d.get("wikiTitle", d["name"])) or {}) for d in [*popular, hero] if d}
    return render_template("index.html", examples=EXAMPLES, popular=popular, images=images,
                           hero_name=hero_name, hero=images.get(hero_name) or {})


@bp.get("/plan")
def planner():
    return render_template("planner.html", prefill=request.args.get("prompt", "")[:1000],
                           destination=request.args.get("destination", "")[:120],
                           interests=catalog.INTERESTS, preferences=db().get_preferences())


@bp.get("/plan/progress/<job_id>")
def planning_progress(job_id: str):
    job = jobs().get(job_id)
    if job is None:
        abort(404)
    return render_template("planning_progress.html", job_id=job_id, kind=job.kind,
                           trip_id=request.args.get("trip", "")[:64])


@bp.get("/trips")
def my_trips():
    return render_template("my_trips.html", trips=trips().summaries(), storage=db().mode)


def _trip_page(plan: dict, versions: list[dict], *, shared_token: str | None = None):
    from services.stay_offers import offers
    public = orchestrator.public(plan)
    public["stayOffers"] = [] if shared_token else offers(plan)
    research = plan.get("_research") or {}
    scheduled = {i["title"] for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit"}
    public["dailyEstimates"] = budget_service.daily_estimates(plan)
    candidates = [a for a in research.get("attractions", []) if a.get("name") not in scheduled]
    priority = {r.get("placeId") for r in public["recommendations"]} | set(public.get("optionalPlaces", []))
    unscheduled = [a for i,a in enumerate(candidates) if i < 10 or a["id"] in priority]
    return render_template("trip_results.html", plan=public, versions=versions,
                           latest=versions[-1]["version"], unscheduled=unscheduled,
                           plan_json=as_json({**public, "alternatives": unscheduled}), shared_token=shared_token,
                           share_token=None if shared_token else db().get_share_token(plan["id"]))


@bp.get("/trips/<trip_id>")
def trip_results(trip_id: str):
    version = request.args.get("version", type=int)
    plan = trips().require_plan(trip_id, version)
    return _trip_page(plan, db().list_versions(trip_id))


def _pdf(plan: dict) -> Response:
    filename = f"yatra-{plan['destination']['name'].lower().replace(' ', '-')}-v{plan['version']}.pdf"
    return Response(pdf_service.build(orchestrator.public(plan)), mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@bp.get("/trips/<trip_id>/export.pdf")
def export_pdf(trip_id: str):
    return _pdf(trips().require_plan(trip_id, request.args.get("version", type=int)))


@bp.get("/shared/<token>")
def shared_trip(token: str):
    """Read-only view of a shared trip (latest version). No editing, chat or history."""
    trip_id = db().trip_for_share_token(token[:64])
    if trip_id is None:
        abort(404)
    plan = trips().require_plan(trip_id)
    return _trip_page(plan, [v for v in db().list_versions(trip_id) if v["version"] == plan["version"]],
                      shared_token=token)


@bp.get("/shared/<token>/export.pdf")
def shared_pdf(token: str):
    trip_id = db().trip_for_share_token(token[:64])
    if trip_id is None:
        abort(404)
    return _pdf(trips().require_plan(trip_id))


@bp.get("/destinations")
def destinations():
    return render_template("destinations.html", interests=catalog.INTERESTS,
                           selected=request.args.get("interest", ""),
                           favorites=db().list_favorites())


@bp.get("/destinations/<name>")
def destination_detail(name: str):
    entry = catalog.find_destination(name)
    return render_template("destination_detail.html", name=entry["name"] if entry else name[:120], entry=entry)
