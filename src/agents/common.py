"""Shared call recording for structured A3 Gemini agents."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from src.llm.client import ask_with_usage
from src.llm.errors import GeminiDailyQuotaExceeded
from src.migration.engine import _safe_exception
from src.agents.state import A3State


AGENT_NAMES = ("Analyzer", "Planner", "Migrator", "Diagnoser")
TOKEN_FIELDS = ("tokens_in", "tokens_out", "tokens_total")


def call_agent(
    state: A3State,
    *,
    name: str,
    prompt: str,
    schema: type[BaseModel],
    input_summary: Mapping[str, object],
    attempt: int | None = None,
    include_knowledge: bool = True,
) -> tuple[BaseModel | None, dict[str, object]]:
    """Invoke one structured model call and append complete usage/output data."""
    started = time.monotonic()
    call_count = 0
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_total: int | None = None
    attempts: list[dict[str, int | None]] = []
    output: BaseModel | None = None
    error_text: str | None = None
    try:
        response = ask_with_usage(prompt, schema=schema)
        output = response.output
        call_count = response.call_count
        tokens_in = response.tokens_in
        tokens_out = response.tokens_out
        tokens_total = response.tokens_total
        attempts = list(response.attempt_usage)
    except GeminiDailyQuotaExceeded:
        raise
    except Exception as error:
        call_count = int(getattr(error, "call_count", 0) or 0)
        tokens_in = getattr(error, "tokens_in", None)
        tokens_out = getattr(error, "tokens_out", None)
        tokens_total = getattr(error, "tokens_total", None)
        attempts = list(getattr(error, "attempt_usage", ()))
        error_text = _safe_exception(error)

    event: dict[str, object] = {
        "agent": name,
        "attempt": attempt if attempt is not None else int(state.get("attempt", 0)),
        "input_summary": dict(input_summary),
        "output": output.model_dump(mode="json") if output is not None else None,
        "llm_call_count": call_count,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_total,
        "llm_attempt_usage": attempts,
        "execution_seconds": round(time.monotonic() - started, 6),
        "retrieved_knowledge_ids": list(state.get("retrieved_ids", [])) if include_knowledge else [],
        "included_knowledge_ids": list(state.get("included_knowledge_ids", [])) if include_knowledge else [],
        "error": error_text,
    }
    history = list(state.get("agent_history", []))
    history.append(event)
    update: dict[str, object] = {"agent_history": history}
    if error_text is not None:
        update["terminal_status"] = "agent_error"
        update["terminal_error"] = f"{name}: {error_text}"
    return output, update


def agent_token_metrics(events: list[dict[str, object]]) -> tuple[dict[str, dict[str, object]], dict[str, object]]:
    """Aggregate provider attempts per role and across the full A3 run."""
    by_agent: dict[str, dict[str, object]] = {}
    for name in AGENT_NAMES:
        calls = [event for event in events if event.get("agent") == name and int(event.get("llm_call_count", 0) or 0) > 0]
        stats: dict[str, object] = {
            "llm_call_count": sum(int(event.get("llm_call_count", 0) or 0) for event in calls),
            "unknown_usage_calls": sum(
                1 for event in calls if any(event.get(field) is None for field in TOKEN_FIELDS)
            ),
        }
        for field in TOKEN_FIELDS:
            values = [event.get(field) for event in calls]
            stats[field] = None if not values or any(value is None for value in values) else sum(int(value) for value in values)
            if not calls:
                stats[field] = 0
        by_agent[name] = stats

    called = [event for event in events if int(event.get("llm_call_count", 0) or 0) > 0]
    total: dict[str, object] = {
        "llm_call_count": sum(int(event.get("llm_call_count", 0) or 0) for event in called),
        "unknown_usage_calls": sum(
            1 for event in called if any(event.get(field) is None for field in TOKEN_FIELDS)
        ),
    }
    for field in TOKEN_FIELDS:
        values = [event.get(field) for event in called]
        total[field] = None if not values or any(value is None for value in values) else sum(int(value) for value in values)
        if not called:
            total[field] = 0
    return by_agent, total

