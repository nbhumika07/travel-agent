"""The travel assistant chat (answers questions, or plans and edits trips via the agents)."""
from __future__ import annotations

from flask import Blueprint

from database.models import AssistantRequest
from routes.common import accepted, body, db, start_action, trips

bp = Blueprint("assistant", __name__, url_prefix="/api/assistant")


@bp.post("")
def chat():
    message = body(AssistantRequest)
    trip_id = message.planId
    if trip_id:
        trips().require_plan(trip_id)  # 404 before starting a job
    return accepted(start_action("assistant", {"tripId": trip_id, "message": message.message,
                                               "conversationId": message.conversationId, "version": message.version}))


@bp.get("/<conversation_id>")
def history(conversation_id: str):
    return {"conversationId": conversation_id, "messages": db().get_messages(conversation_id[:64])}
