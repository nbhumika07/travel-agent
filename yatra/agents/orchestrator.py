"""The Orchestrator: a LangGraph workflow that coordinates the five agents.

    planner ─┬─ (needs input) ──────────────────────────────────────────► ask ─► END
             └─► research ─► budget_plan ─► itinerary ─► budget_check ─┬─ (over budget, revise) ─► itinerary
                                                                       └─► recommend ─► synthesize ─► END

All agents share one state dict; every step is written to the trace and streamed.
"""
from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from services import fx
from services import llm_service as llm
from config import settings
from database.models import Plan
from utils.clock import now_iso
from services import weather_service as weather
from utils.trace import Trace
from agents.budget_analyst import budget_check_node, budget_plan_node
from agents.common import BUDGET, ITINERARY, ORCHESTRATOR, PLANNER, RECOMMEND, RESEARCH, trace_of
from agents.itinerary_architect import itinerary_node
from agents.travel_planner import planner_node
from agents.recommendation_agent import recommend_node
from agents.destination_researcher import research_node

SUMMARY_SYSTEM = (
    "You are the Orchestrator of Yatra's travel agents. Write a warm, concise 2-3 sentence summary of the "
    "finished plan for the traveller, using only the facts given (no new places or prices). Reply as JSON: "
    "{\"summary\": \"...\"}"
)


class PlanState(TypedDict, total=False):
    request: dict
    today: date
    basePlan: dict | None
    instruction: str | None
    requirements: dict
    place: dict
    destinationInfo: dict | None
    destinationTags: list
    originPlace: dict | None
    excluded: list
    redoResearch: bool
    tasks: list
    research: dict
    styleEffective: str
    itinerary: list
    budget: dict
    overBudget: bool
    reviseRequested: bool
    revisions: int
    constraints: dict
    recommendations: list
    local: dict | None
    journey: dict | None
    stays: list
    refreshPlaces: bool
    needsInput: dict | None
    summary: str


def ask_node(state: dict, config) -> dict:
    trace_of(config).add(ORCHESTRATOR, "decision", "Paused for the traveller's answer",
                         state["needsInput"]["question"])
    return {}


def synthesize_node(state: dict, config) -> dict:
    trace = trace_of(config)
    req, place, budget = state["requirements"], state["place"], state["budget"]
    visits = [i["title"] for d in state["itinerary"] for i in d["items"] if i["kind"] == "visit"]
    summary = None
    data = llm.complete_json(trace, ORCHESTRATOR, "summarise the plan", SUMMARY_SYSTEM, json.dumps({
        "destination": place["name"], "days": req["days"], "travellers": req["travellers"],
        "highlights": visits[:6], "pace": req["pace"], "estimatedTotal": budget["total"],
        "currency": budget["currency"], "withinBudget": budget.get("withinBudget")}, ensure_ascii=False))
    if data and isinstance(data.get("summary"), str) and 20 < len(data["summary"]) < 700:
        summary = data["summary"].strip()
    if summary is None:
        symbol = fx.SYMBOLS.get(budget["currency"], budget["currency"] + " ")
        highlights = ", ".join(visits[:3])
        days = f"{req['days']} day{'s' if req['days'] > 1 else ''}"
        people = f"{req['travellers']} traveller{'s' if req['travellers'] > 1 else ''}"
        summary = (f"{days} in {place['name']} for {people} at a {req['pace']} pace"
                   + (f", including {highlights}" if highlights else "")
                   + f". Estimated total: {symbol}{budget['total']:,}"
                   + (" (within your budget)." if budget.get("withinBudget") else
                      " (over your budget)." if budget.get("withinBudget") is False else "."))
    needs_input = None
    if state.get("overBudget"):
        limit, total = budget["limit"], budget["total"]
        symbol = fx.SYMBOLS.get(budget["currency"], budget["currency"] + " ")
        options = [{"label": f"Raise budget to {symbol}{_round_up(total):,}",
                    "instruction": f"set the budget to {_round_up(total)}"}]
        if req["days"] > 1:
            shorter = req["days"] - 1
            options.append({"label": f"Shorten to {shorter} day{'s' if shorter > 1 else ''}",
                            "instruction": f"make it {shorter} days"})
        options.append({"label": "Keep this plan", "instruction": "__accept__"})
        needs_input = {"question": f"This plan is about {symbol}{total - limit:,} over your budget of "
                                   f"{symbol}{limit:,}, even after cheaper choices. What would you like to do?",
                       "options": options}
        trace.add(ORCHESTRATOR, "decision", "Asked the traveller how to handle the budget gap",
                  ", ".join(o["label"] for o in options))
    trace.add(ORCHESTRATOR, "agent", "Combined the agents' work into the final plan",
              f"{len(visits)} places, {len(state['recommendations'])} recommendations")
    return {"summary": summary, "needsInput": needs_input}


def _round_up(amount: int) -> int:
    step = 1000 if amount >= 10000 else 100
    return -(-amount // step) * step


def _after_planner(state: dict) -> str:
    return "ask" if state.get("needsInput") else "research"


def _after_budget_check(state: dict) -> str:
    return "itinerary" if state.get("reviseRequested") else "recommend"


def _place_name(state: dict) -> str:
    return (state.get("place") or {}).get("name") or "your destination"


def _tracked(agent: str, node, working: Callable[[dict], str], done: Callable[[dict, dict], tuple[str, str]]):
    """Wrap a node so the progress view sees the agent's real start, finish, question or failure."""
    def run(state: dict, config) -> dict:
        trace = trace_of(config)
        revising = node is itinerary_node and state.get("revisions", 0) > 0
        trace.status(agent, "revising" if revising else "working", working(state))
        try:
            update = node(state, config)
        except Exception as exc:
            trace.status(agent, "failed", str(exc)[:200] or type(exc).__name__)
            raise
        trace.status(agent, *done(state, update or {}))
        return update
    return run


def _planner_done(_state: dict, update: dict) -> tuple[str, str]:
    if update.get("needsInput"):
        return "needs_input", update["needsInput"]["question"]
    req = update["requirements"]
    return "completed", f"{req['days']} day(s) in {update['place']['name']} for {req['travellers']}; tasks assigned"


def _budget_check_done(_state: dict, update: dict) -> tuple[str, str]:
    budget = update["budget"]
    if update.get("reviseRequested"):
        return "completed", f"Over budget by {-budget['difference']:,} {budget['currency']}: sent back for revision"
    if update.get("overBudget"):
        return "needs_input", "Still over budget after revisions: your decision is needed"
    if budget.get("limit") is None:
        return "completed", f"Estimated total {budget['total']:,} {budget['currency']}"
    return "completed", f"Within budget: {budget['total']:,} of {budget['limit']:,} {budget['currency']}"


def build_graph():
    graph = StateGraph(PlanState)
    graph.add_node("planner", _tracked(
        PLANNER, planner_node,
        lambda s: "Understanding your change request" if s.get("basePlan") else "Understanding your travel preferences",
        _planner_done))
    graph.add_node("ask", ask_node)
    graph.add_node("research", _tracked(
        RESEARCH, research_node,
        lambda s: f"Researching {_place_name(s)} attractions and weather",
        lambda s, u: ("completed", f"{len(u['research']['attractions'])} attractions found; weather "
                                   f"{'retrieved' if u['research']['weather'].get('available') else 'not available'}")))
    graph.add_node("budget_plan", _tracked(
        BUDGET, budget_plan_node,
        lambda s: "Choosing an accommodation level for your budget",
        lambda s, u: ("completed", f"Planning with {u['styleEffective']} stays")))
    graph.add_node("itinerary", _tracked(
        ITINERARY, itinerary_node,
        lambda s: ("Revising the itinerary to cut costs" if s.get("revisions") else
                   f"Grouping nearby sights into {s['requirements']['days']} day(s)"),
        lambda s, u: ("completed", f"{sum(1 for d in u['itinerary'] for i in d['items'] if i['kind'] == 'visit')} "
                                   f"places scheduled")))
    graph.add_node("budget_check", _tracked(
        BUDGET, budget_check_node, lambda s: "Checking the itinerary against your budget", _budget_check_done))
    graph.add_node("recommend", _tracked(
        RECOMMEND, recommend_node,
        lambda s: "Finding places to stay and eat, tips and similar destinations",
        lambda s, u: ("completed", f"{len(u['recommendations'])} suggestions"
                                   + (f", {len(u['local']['stays'])} places to stay" if u.get("local") else
                                      "; places to stay unavailable right now"))))
    graph.add_node("synthesize", synthesize_node)
    graph.add_edge(START, "planner")
    graph.add_conditional_edges("planner", _after_planner, {"ask": "ask", "research": "research"})
    graph.add_edge("ask", END)
    graph.add_edge("research", "budget_plan")
    graph.add_edge("budget_plan", "itinerary")
    graph.add_edge("itinerary", "budget_check")
    graph.add_conditional_edges("budget_check", _after_budget_check,
                                {"itinerary": "itinerary", "recommend": "recommend"})
    graph.add_edge("recommend", "synthesize")
    graph.add_edge("synthesize", END)
    return graph.compile()


GRAPH = build_graph()


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _assemble(state: dict, trace: Trace, base: dict | None, instruction: str | None) -> dict:
    req, place = state["requirements"], state["place"]
    info = state.get("destinationInfo") or {}
    now = now_iso()
    plan_id = base["id"] if base else uuid.uuid4().hex[:12]
    version = base["version"] + 1 if base else 1
    history = list(base.get("history", [])) if base else []
    history.append({"version": version, "instruction": instruction or "Created", "at": now,
                    "total": state["budget"]["total"]})
    itinerary = [{**d, "items": [{k: v for k, v in i.items() if k != "feeInr"} for i in d["items"]]}
                 for d in state["itinerary"]]
    plan = {
        "id": plan_id, "version": version, "createdAt": base["createdAt"] if base else now, "updatedAt": now,
        "status": "needs_input" if state.get("needsInput") else "ready",
        "title": f"{req['days']} day{'s' if req['days'] > 1 else ''} in {place['name']}",
        "summary": state["summary"],
        "request": _jsonable({k: v for k, v in req.items() if not k.startswith("_")}),
        "destination": {**place, "description": info.get("description", ""), "extract": info.get("extract", ""),
                        "image": info.get("image"), "url": info.get("url"), "tags": state.get("destinationTags", [])},
        "origin": state.get("originPlace"),
        "startDate": str(req["startDate"]) if req.get("startDate") else None,
        "endDate": str(req["endDate"]) if req.get("endDate") else None,
        "days": req["days"], "travellers": req["travellers"], "pace": req["pace"],
        "style": state["budget"]["style"], "interests": req["interests"],
        "weather": state["research"].get("weather") or {"available": False, "days": []},
        "itinerary": itinerary, "budget": state["budget"], "recommendations": state["recommendations"],
        "needsInput": state.get("needsInput"),
        "warnings": _warnings(trace, itinerary),
        "history": history[-20:],
        "agentTrace": trace.steps,
        "mode": {"llm": llm.enabled(), "model": settings.llm_model if llm.enabled() else None,
                 "liveData": True},
        "local": {**state["local"], "version": version} if state.get("local") else None,
        "diet": req.get("diet"),
        "transport": req.get("transport"),
        "journey": state.get("journey"),
    }
    validated = Plan.model_validate(_jsonable(plan)).model_dump()
    if base and base.get("_customTitle"):
        validated["title"] = validated["_customTitle"] = base["_customTitle"]
    validated["optionalPlaces"] = (base or {}).get("optionalPlaces", [])
    validated["_requirements"] = _jsonable(req)
    validated["_excluded"] = state.get("excluded") or []
    validated["_pinned"] = req.get("_pinned") or []
    validated["_research"] = _jsonable(state["research"])
    from services.activities import enrich
    enrich(validated)
    return validated


SOURCE_WARNINGS = {
    "search_attractions": "We couldn't load attraction descriptions and photos right now, so sights come "
                          "from map data only. You can still use this plan.",
    "find_attraction_details": "We couldn't load addresses and opening hours for the sights right now.",
    "find_stays_and_food": "We couldn't retrieve nearby hotels and restaurants right now. You can still use "
                           "the itinerary; try \"Find places to stay and eat\" in a minute.",
    "get_weather_forecast": "We couldn't get the weather forecast right now, so the plan doesn't account for rain.",
}


def _warnings(trace: Trace, itinerary: list[dict]) -> list[str]:
    """Plain statements about what is missing from this plan and why."""
    warnings = []
    for step in trace.steps:
        tool = (step.get("data") or {}).get("tool")
        if step["status"] == "failed" and tool in SOURCE_WARNINGS and SOURCE_WARNINGS[tool] not in warnings:
            warnings.append(SOURCE_WARNINGS[tool])
    if not any(i["kind"] == "visit" for d in itinerary for i in d["items"]):
        warnings.append("No visitable places were found for this destination, so the days are left free.")
    return warnings


def run(trace: Trace, *, request: dict | None = None, base: dict | None = None,
        instruction: str | None = None) -> dict:
    """Run the workflow. Returns {"plan": plan} or {"needsInput": ..., "requirements": ...}."""
    trace.add(ORCHESTRATOR, "agent", "Started the planning workflow" if not base else "Started a revision",
              ("LLM: " + settings.llm_model) if llm.enabled() else "Rule-based mode (no LLM key configured)")
    state: dict = {"request": request or {}, "today": weather.today(), "basePlan": base, "instruction": instruction,
                   "revisions": 0}
    final = GRAPH.invoke(state, config={"configurable": {"trace": trace}, "recursion_limit": 30})
    if final.get("needsInput") and not final.get("itinerary"):
        return {"needsInput": final["needsInput"], "requirements": _jsonable(final.get("requirements") or {})}
    return {"plan": _assemble(final, trace, base, instruction)}


def public(plan: dict) -> dict:
    """The plan as the API returns it (internal working data removed)."""
    return {k: v for k, v in plan.items() if not k.startswith("_")}
