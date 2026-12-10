"""The agent activity log: every agent step, decision, tool call and LLM call.

Steps are streamed to the browser as they happen (via `emit`) and stored with the plan.
"""
from __future__ import annotations

import time
from typing import Any, Callable

Emit = Callable[[dict], None]


class Trace:
    def __init__(self, emit: Emit | None = None, check_cancel: Callable[[], None] | None = None):
        self.steps: list[dict] = []
        self.statuses: list[dict] = []
        self._emit = emit
        self._check_cancel = check_cancel  # raises when the job was cancelled

    def add(self, agent: str, kind: str, title: str, detail: str = "", *,
            status: str = "done", ms: int | None = None, data: dict | None = None) -> dict:
        """kind: agent | tool | llm | decision | handoff. status: done | failed | skipped | fallback."""
        step = {"agent": agent, "kind": kind, "title": title, "detail": detail, "status": status,
                "ms": ms, "at": time.time()}
        if data:
            step["data"] = data
        self.steps.append(step)
        if self._emit:
            self._emit({"type": "step", "step": step})
        return step

    def status(self, agent: str, state: str, message: str = "") -> None:
        """An agent's state for the progress view: working | completed | revising |
        needs_input | failed | skipped. Sent only as it really happens in the workflow."""
        if self._check_cancel and state in ("working", "revising"):
            self._check_cancel()
        event = {"agent": agent, "state": state, "message": message, "at": time.time()}
        self.statuses.append(event)
        if self._emit:
            self._emit({"type": "agent", **event})

    def emit(self, event: dict) -> None:
        if self._emit:
            self._emit(event)


class Timer:
    def __enter__(self) -> "Timer":
        self.start = time.perf_counter()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.ms = int((time.perf_counter() - self.start) * 1000)
