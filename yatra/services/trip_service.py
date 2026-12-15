"""Trip use cases shared by the API routes: plan, revise, accept, compare, chat.

Each function that runs agents takes a Trace and returns the job result. Saving is done
here, so every successful run produces exactly one new stored version.
"""
from __future__ import annotations

import uuid

from agents import assistant, orchestrator, conversation
from database.db import Database
from utils.clock import now_iso
from utils.errors import AppError, ToolError
from utils.trace import Trace

PREFERENCE_KEYS = ("origin", "currency", "interests", "pace", "style", "travellers")


class TripService:
    def __init__(self, db: Database):
        self.db = db

    # ---- reading -------------------------------------------------------------------------

    def require_plan(self, trip_id: str, version: int | None = None) -> dict:
        plan = self.db.get_plan(trip_id, version)
        if plan is None:
            if version is not None and self.db.get_plan(trip_id) is not None:
                raise AppError("NOT_FOUND", f"This trip has no version {version}.", 404)
            raise AppError("NOT_FOUND", "That trip does not exist (it may have been deleted).", 404)
        return plan

    def summaries(self) -> list[dict]:
        return [{
            "id": t["id"], "title": t["title"], "destination": t["destination"], "country": t["country"],
            "image": t["image"], "startDate": t["start_date"], "endDate": t["end_date"], "days": t["days"],
            "travellers": t["travellers"], "status": t["status"], "version": t["current_version"],
            "total": t["total"], "currency": t["currency"], "updatedAt": t["updated_at"],
        } for t in self.db.list_trips()]

    # ---- agent runs ---------------------------------------------------------------------

    def _outcome(self, result: dict, request: dict | None = None) -> dict:
        if "plan" in result:
            self.db.save_version(result["plan"])
            plan = result["plan"]
            return {"tripId": plan["id"], "version": plan["version"], "status": plan["status"],
                    "needsInput": plan.get("needsInput")}
        return {"needsInput": result["needsInput"], "requirements": result.get("requirements"),
                "request": request}

    def remember_preferences(self, request: dict) -> None:
        prefs = self.db.get_preferences()
        for key in PREFERENCE_KEYS:
            if request.get(key) not in (None, "", []):
                prefs[key] = request[key]
        self.db.set_preferences(prefs)

    def plan(self, trace: Trace, request: dict) -> dict:
        return self._outcome(orchestrator.run(trace, request=request), request)

    def revise(self, trace: Trace, trip_id: str, instruction: str) -> dict:
        base = self.require_plan(trip_id)
        return self._outcome(orchestrator.run(trace, base=base, instruction=instruction))

    def accept_as_is(self, trace: Trace, trip_id: str) -> dict:
        """The traveller keeps an over-budget plan: same version, marked ready."""
        plan = self.require_plan(trip_id)
        trace.add("Orchestrator", "decision", "Traveller kept the plan as it is")
        plan.update(status="ready", needsInput=None, updatedAt=now_iso())
        self.db.update_version(plan)
        return {"tripId": plan["id"], "version": plan["version"], "status": plan["status"], "needsInput": None}

    def refresh_local(self, trace: Trace, trip_id: str) -> dict:
        """Look for places to stay and eat again (when the first search failed). Runs the
        workflow so the restaurants go into the meals; saves a new version only if
        OpenStreetMap answered this time."""
        base = self.require_plan(trip_id)
        result = orchestrator.run(trace, base=base, instruction="Find places to stay and eat")
        plan = result.get("plan")
        if plan is None or not plan.get("local"):
            raise AppError("SOURCE_UNAVAILABLE",
                           "OpenStreetMap still isn't answering, so nothing was changed. Try again in a minute.", 503)
        self.db.save_version(plan)
        return {"tripId": plan["id"], "version": plan["version"], "status": plan["status"],
                "needsInput": plan.get("needsInput"), "local": plan["local"]}

    def chat(self, trace: Trace, message: str, conversation_id: str | None, trip_id: str | None, version=None) -> dict:
        conversation_id = conversation_id or uuid.uuid4().hex[:12]
        plan = self.require_plan(trip_id, version) if trip_id else None
        history = self.db.get_messages(conversation_id, limit=12)
        self.db.add_message(conversation_id, "user", message, {"tripId": trip_id})
        if plan:
            history = [m for m in history if m["extra"].get("tripId") == trip_id]
            handled = conversation.respond(self, trace, plan, message, history)
            if handled:
                extra = handled.pop("memory", {})
                self.db.add_message(conversation_id, "assistant", handled["reply"],
                                    {"tripId":trip_id, "intent":handled["intent"], **extra})
                return {"conversationId":conversation_id, **handled}
        else:
            message, response = conversation.discovery(message, history)
            if response:
                self.db.add_message(conversation_id,"assistant",response["reply"],response.pop("memory"))
                return {"conversationId":conversation_id,**response}
        intent = assistant.classify(trace, message, plan, history)
        result: dict = {"conversationId": conversation_id, "intent": intent}
        if intent == "new_plan":
            outcome = self.plan(trace, {"prompt": message})
            result.update(outcome)
            if outcome.get("tripId"):
                new = self.db.get_plan(outcome["tripId"])
                reply = new["summary"]
            else:
                reply = outcome["needsInput"]["question"]
        elif intent == "modify_plan":
            if version is not None or not conversation.pace_only(message):
                return conversation.propose(self, conversation_id, plan, message)
            outcome = self.revise(trace, trip_id, message)
            result.update(outcome)
            if outcome.get("tripId"):
                new = self.db.get_plan(outcome["tripId"])
                reply = (f"Done. Version {new['version']} of your trip is ready, with an estimated total of "
                         f"{new['budget']['currency']} {new['budget']['total']:,}.")
                if new.get("needsInput"):
                    reply += " " + new["needsInput"]["question"]
            else:
                reply = outcome["needsInput"]["question"]
        else:
            reply = assistant.answer(trace, message, plan, history)
        result["reply"] = reply
        self.db.add_message(conversation_id, "assistant", reply,
                            {"tripId": result.get("tripId") or trip_id, "intent": intent})
        return result

    # ---- comparing versions ---------------------------------------------------------------

    def compare(self, trip_id: str, a: int, b: int) -> dict:
        old, new = self.require_plan(trip_id, a), self.require_plan(trip_id, b)

        def visits(plan: dict) -> dict[str, int]:
            return {i["title"]: d["day"] for d in plan["itinerary"] for i in d["items"] if i["kind"] == "visit"}

        old_visits, new_visits = visits(old), visits(new)
        old_lines = {c["key"]: c for c in old["budget"]["categories"]}
        new_lines = {c["key"]: c for c in new["budget"]["categories"]}
        budget = []
        for key in list(dict.fromkeys([*old_lines, *new_lines])):
            before = old_lines.get(key, {}).get("amount", 0)
            after = new_lines.get(key, {}).get("amount", 0)
            label = (new_lines.get(key) or old_lines.get(key))["label"]
            budget.append({"key": key, "label": label, "before": before, "after": after, "change": after - before})
        fields = []
        for key, label in (("days", "Days"), ("travellers", "Travellers"), ("style", "Stay level"),
                           ("pace", "Pace"), ("startDate", "Start date")):
            if old.get(key) != new.get(key):
                fields.append({"field": label, "before": old.get(key), "after": new.get(key)})
        return {
            "tripId": trip_id,
            "from": {"version": a, "total": old["budget"]["total"], "instruction": old["history"][-1]["instruction"]},
            "to": {"version": b, "total": new["budget"]["total"], "instruction": new["history"][-1]["instruction"]},
            "currency": new["budget"]["currency"],
            "totalChange": new["budget"]["total"] - old["budget"]["total"],
            "added": [{"title": t, "day": d} for t, d in new_visits.items() if t not in old_visits],
            "removed": [{"title": t, "day": d} for t, d in old_visits.items() if t not in new_visits],
            "moved": [{"title": t, "from": old_visits[t], "to": d} for t, d in new_visits.items()
                      if t in old_visits and old_visits[t] != d],
            "fields": fields,
            "budget": budget,
        }
