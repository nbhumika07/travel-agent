"""Helpers shared by the blueprints."""
from __future__ import annotations

from typing import TypeVar

from flask import current_app, request, url_for
from pydantic import BaseModel

from database.db import Database
from services.job_service import Job, JobRunner
from services.trip_service import TripService
from utils.errors import AppError

Model = TypeVar("Model", bound=BaseModel)


def db() -> Database:
    return current_app.extensions["yatra"]["db"]


def trips() -> TripService:
    return current_app.extensions["yatra"]["trips"]


def jobs() -> JobRunner:
    return current_app.extensions["yatra"]["jobs"]


def body(model: type[Model]) -> Model:
    """The JSON body validated against a Pydantic model (422 with a clear message if not)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise AppError("VALIDATION", "Send a JSON object in the request body.", 422)
    return model.model_validate(data)


def start_action(action: str, payload: dict) -> Job:
    """Start an agent run in the background. `payload` is stored with the job so the
    same action can be retried later (see /api/jobs/<id>/retry)."""
    service = trips()  # resolved now: the job runs outside the request
    trip_id = payload.get("tripId")
    work = job_work(service, action, payload)
    return jobs().start(action, work, trip_id=trip_id, payload={"action": action, **payload})


def job_work(service, action, payload):
    from services.edits import apply_edit
    trip_id = payload.get("tripId")
    work = {
        "edit": lambda trace: apply_edit(service, trace, trip_id, payload["change"]),
        "plan": lambda trace: service.plan(trace, payload["request"]),
        "revise": lambda trace: service.revise(trace, trip_id, payload["instruction"]),
        "accept": lambda trace: service.accept_as_is(trace, trip_id),
        "local": lambda trace: service.refresh_local(trace, trip_id),
        "assistant": lambda trace: service.chat(trace, payload["message"], payload.get("conversationId"), trip_id, payload.get("version")),
    }[action]
    return work


def accepted(job: Job):
    """202 response for a started background job."""
    return {
        "jobId": job.id,
        "status": job.status,
        "eventsUrl": url_for("api.job_events", job_id=job.id),
        "statusUrl": url_for("api.job_status", job_id=job.id),
        "cancelUrl": url_for("api.cancel_job", job_id=job.id),
    }, 202
