"""Shared names and helpers for the agents."""
from __future__ import annotations

from langchain_core.runnables import RunnableConfig

from utils.trace import Trace

PLANNER = "Travel Planner"
RESEARCH = "Destination Researcher"
BUDGET = "Budget Analyst"
ITINERARY = "Itinerary Architect"
RECOMMEND = "Recommendation Agent"
ORCHESTRATOR = "Orchestrator"
ASSISTANT = "Travel Assistant"


def trace_of(config: RunnableConfig) -> Trace:
    return config["configurable"]["trace"]
