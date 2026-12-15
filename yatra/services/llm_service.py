"""Optional LLM (Groq). Agents ask it for language work and tool selection; every call
has a timeout, one retry and a rule-based fallback, so the app works without a key.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from config import settings
from utils.trace import Timer, Trace

logger = logging.getLogger("yatra.llm")

_client = None


def enabled() -> bool:
    return settings.llm_enabled


def _get_client():
    global _client
    if _client is None:
        from groq import Groq

        _client = Groq(api_key=settings.groq_api_key, timeout=settings.llm_timeout_seconds, max_retries=1)
    return _client


def _fail(trace: Trace, agent: str, what: str, exc: Exception) -> None:
    logger.warning("LLM %s failed for %s: %s", what, agent, type(exc).__name__)
    trace.add(agent, "llm", f"LLM {what} failed, using rule-based fallback",
              type(exc).__name__, status="fallback")


def complete_json(trace: Trace, agent: str, purpose: str, system: str, user: str) -> dict | None:
    """One JSON-mode completion. Returns None (and logs a fallback step) on any failure."""
    if not enabled():
        return None
    try:
        with Timer() as t:
            response = _get_client().chat.completions.create(
                model=settings.llm_model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                temperature=0.3,
            )
        data = json.loads(response.choices[0].message.content or "{}")
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
    except Exception as exc:  # network, auth, quota, malformed output
        _fail(trace, agent, purpose, exc)
        return None
    trace.add(agent, "llm", f"LLM: {purpose}", f"{settings.llm_model}", ms=t.ms)
    return data


def complete_text(trace: Trace, agent: str, purpose: str, system: str, user: str) -> str | None:
    """One plain-text completion. Returns None (and logs a fallback step) on any failure."""
    if not enabled():
        return None
    try:
        with Timer() as t:
            response = _get_client().chat.completions.create(
                model=settings.llm_model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=0.3,
            )
        text = (response.choices[0].message.content or "").strip()
        if not text:
            raise ValueError("empty answer")
    except Exception as exc:  # network, auth, quota
        _fail(trace, agent, purpose, exc)
        return None
    trace.add(agent, "llm", f"LLM: {purpose}", f"{settings.llm_model}", ms=t.ms)
    return text


def run_tools(trace: Trace, agent: str, purpose: str, system: str, user: str,
              tools: list, max_rounds: int = 4) -> tuple[str | None, list[dict]]:
    """Let the LLM decide which tools to call (function calling), execute them and loop.

    Returns (final_text, calls) where calls is [{"tool", "args", "result"}]. On failure returns
    (None, calls-so-far) so the agent can fall back to calling tools itself.
    """
    from agents.tools import run_tool  # local import: registry imports agents' helpers

    calls: list[dict] = []
    if not enabled():
        return None, calls
    specs = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                 "parameters": t.parameters}} for t in tools]
    by_name = {t.name: t for t in tools}
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    try:
        for _round in range(max_rounds):
            with Timer() as t:
                response = _get_client().chat.completions.create(
                    model=settings.llm_model, messages=messages, tools=specs, tool_choice="auto",
                    temperature=0.2,
                )
            message = response.choices[0].message
            tool_calls = message.tool_calls or []
            if not tool_calls:
                trace.add(agent, "llm", f"LLM: {purpose} (finished)", f"{settings.llm_model}", ms=t.ms)
                return (message.content or "").strip() or None, calls
            names = ", ".join(c.function.name for c in tool_calls)
            trace.add(agent, "llm", f"LLM chose tool(s): {names}", f"{settings.llm_model}", ms=t.ms)
            messages.append({
                "role": "assistant", "content": message.content or "",
                "tool_calls": [{"id": c.id, "type": "function",
                                "function": {"name": c.function.name, "arguments": c.function.arguments}}
                               for c in tool_calls],
            })
            if len(tool_calls) > 6:
                raise ValueError("Too many tool requests")
            for call in tool_calls:
                tool = by_name.get(call.function.name)
                try:
                    args = json.loads(call.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                if not isinstance(args, dict) or any(k.startswith("_") for k in args):
                    args = {}
                if tool is None:
                    result: Any = {"error": f"unknown tool {call.function.name}"}
                else:
                    result = run_tool(trace, agent, tool, args, chosen_by="llm")
                    calls.append({"tool": tool.name, "args": args, "result": result})
                compact = tool.for_llm(result) if tool else result
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": json.dumps(compact, ensure_ascii=False, default=str)[:6000]})
        trace.add(agent, "decision", "Tool loop stopped after the maximum number of rounds",
                  f"{max_rounds} rounds", status="skipped")
        return None, calls
    except Exception as exc:
        _fail(trace, agent, purpose, exc)
        return None, calls
