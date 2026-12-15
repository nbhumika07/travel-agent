"""Health, preferences and background-job progress (JSON and Server-Sent Events)."""
from __future__ import annotations

import json

from flask import Blueprint, Response, request, stream_with_context

from agents.tools import TOOLS
from config import settings
from database.models import PreferencesBody
from routes.common import accepted, body, db, jobs, start_action
from services import llm_service as llm
from utils.errors import AppError

bp = Blueprint("api", __name__, url_prefix="/api")
SSE_WAIT_SECONDS = 15


@bp.get("/health")
def health():
    database = db()
    return {
        "status": "ok",
        "llm": {
            "enabled": llm.enabled(),
            "model": settings.llm_model if llm.enabled() else None,
            "note": None if llm.enabled() else "No GROQ_API_KEY: agents use their rule-based fallback.",
        },
        "storage": {"mode": database.mode, "schemaVersion": database.schema_version(), "note": database.note},
        "dataSources": [
            "Wikipedia: places, attractions, images (live)",
            "Open-Meteo: weather forecast, fallback geocoding (live)",
            "OpenStreetMap (Nominatim, Overpass): places to stay and eat (live)",
            "Yatra catalogue hotel rates (organiser data, 2026)",
            "Indicative exchange rates",
        ],
        "tools": list(TOOLS),
    }


@bp.get("/preferences")
def get_preferences():
    return db().get_preferences()


@bp.put("/preferences")
def put_preferences():
    prefs = body(PreferencesBody)
    db().set_preferences(prefs.model_dump(exclude_none=True))
    return db().get_preferences()


def _job_or_404(job_id: str):
    job = jobs().get(job_id)
    if job is None:
        raise AppError("NOT_FOUND", "That planning job has finished long ago or never existed.", 404)
    return job


@bp.get("/jobs/<job_id>")
def job_status(job_id: str):
    """Polling fallback: status plus the events after ?after=N."""
    job = _job_or_404(job_id)
    after = request.args.get("after", default=0, type=int)
    return {**job.summary(), "events": job.events_after(max(after, 0))}


@bp.post("/jobs/<job_id>/cancel")
def cancel_job(job_id: str):
    """Ask a running job to stop. The agents stop at their next step; nothing is saved."""
    job = jobs().cancel(job_id)
    if job is None:
        raise AppError("NOT_FOUND", "That job doesn't exist.", 404)
    return job.summary()


@bp.post("/jobs/<job_id>/retry")
def retry_job(job_id: str):
    """Start the same work again (for a job that failed, was cancelled or was interrupted)."""
    job = jobs().get(job_id)
    payload = jobs().payload(job_id)
    if job is None or payload is None:
        raise AppError("NOT_FOUND", "That job doesn't exist.", 404)
    if job.status not in ("failed", "cancelled"):
        raise AppError("CONFLICT", "Only a failed or cancelled job can be retried.", 409)
    action = payload.pop("action", payload.get("kind"))
    payload.pop("kind", None)
    return accepted(start_action(action, payload))


@bp.get("/jobs/<job_id>/events")
def job_events(job_id: str):
    """Server-Sent Events. Each event carries its id, so a reconnecting EventSource
    (Last-Event-ID header) resumes exactly where it stopped."""
    job = _job_or_404(job_id)
    start = request.headers.get("Last-Event-ID", type=int) or request.args.get("after", default=0, type=int)

    def stream():
        nonlocal job
        import time
        sent = max(start, 0)
        yield "retry: 2000\n\n"
        while True:
            if jobs().external:
                job = _job_or_404(job_id)
                events = job.events_after(sent)
                if not events:
                    time.sleep(0.6)
            else:
                events = job.events_after(sent, wait=SSE_WAIT_SECONDS)
            if not events:
                if job.status in ("completed","failed","cancelled","waiting_input"):
                    return
                yield ": keep-alive\n\n"
                continue
            for event in events:
                sent = event["id"]
                payload = json.dumps(event, ensure_ascii=False, default=str)
                yield f"id: {event['id']}\nevent: {event['type']}\ndata: {payload}\n\n"
                if event["type"] in ("result", "error"):
                    return
            if job.status in ("completed", "failed", "cancelled", "waiting_input") and \
                    sent >= len(job.events):
                return

    return Response(stream_with_context(stream()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
