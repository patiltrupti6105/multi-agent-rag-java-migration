"""A3 retrieval node using the same injected interface and helpers as A2."""

from __future__ import annotations

import time
from typing import Any

from src.agents.state import A3State
from src.migration import engine
from src.rag.retriever import KnowledgeItem


def retrieval_node(state: A3State) -> dict[str, object]:
    started = time.monotonic()
    repair = int(state.get("attempt", 0)) > 0
    stage = "repair" if repair else "initial"
    scan = state.get("scan", {})
    context = state.get("context", "")
    if repair:
        try:
            scan = engine_run_scan(state["workspace"])
            context = engine_run_context(state["workspace"], scan, state.get("validation_errors", []))
        except Exception as error:
            return _retrieval_failure(state, stage, [], started, error)
        queries = engine.repair_retrieval_queries(state.get("validation_errors", []))
    else:
        queries = engine.initial_retrieval_queries(scan)

    try:
        items = engine.retrieve_knowledge(state["retriever"], queries)
        text, included_ids, token_count = engine.build_knowledge_block(
            items, token_budget=int(state["knowledge_token_budget"])
        )
    except Exception as error:
        return _retrieval_failure(state, stage, queries, started, error)

    record: dict[str, object] = {
        "stage": stage,
        "after_attempt": int(state.get("attempt", 0)) if repair else None,
        "queries": queries,
        "items": [_item_record(item) for item in items],
        "retrieved_ids": [item.id for item in items],
        "included_knowledge_ids": included_ids,
        "knowledge_text": text,
        "knowledge_token_count": token_count,
        "knowledge_token_budget": int(state["knowledge_token_budget"]),
        "knowledge_token_count_method": engine.KNOWLEDGE_TOKEN_COUNT_METHOD,
        "duration_seconds": round(time.monotonic() - started, 6),
        "retrieval_seconds": round(time.monotonic() - started, 6),
        "error": None,
    }
    records = list(state.get("retrieval_history", []))
    records.append(record)
    update: dict[str, object] = {
        "scan": dict(scan),
        "context": context,
        "retrieved_items": items,
        "retrieval_queries": queries,
        "knowledge_text": text,
        "retrieved_ids": [item.id for item in items],
        "included_knowledge_ids": included_ids,
        "retrieval_history": records,
    }
    if repair and state.get("repair_history"):
        repairs = [dict(entry) for entry in state["repair_history"]]
        repairs[-1]["retrieval"] = record
        update["repair_history"] = repairs
    return update


def _retrieval_failure(
    state: A3State,
    stage: str,
    queries: list[str],
    started: float,
    error: Exception,
) -> dict[str, object]:
    message = f"{type(error).__name__}: {error}"
    record: dict[str, object] = {
        "stage": stage,
        "after_attempt": int(state.get("attempt", 0)) if stage == "repair" else None,
        "queries": queries,
        "items": [],
        "retrieved_ids": [],
        "included_knowledge_ids": [],
        "knowledge_text": "",
        "knowledge_token_count": 0,
        "knowledge_token_budget": int(state.get("knowledge_token_budget", 0)),
        "knowledge_token_count_method": engine.KNOWLEDGE_TOKEN_COUNT_METHOD,
        "duration_seconds": round(time.monotonic() - started, 6),
        "retrieval_seconds": round(time.monotonic() - started, 6),
        "error": message,
    }
    records = list(state.get("retrieval_history", []))
    records.append(record)
    update: dict[str, object] = {
        "retrieval_history": records,
        "retrieval_queries": queries,
        "retrieved_items": [],
        "retrieved_ids": [],
        "included_knowledge_ids": [],
        "knowledge_text": "",
        "terminal_status": "retrieval_error",
        "terminal_error": message,
    }
    if stage == "repair" and state.get("repair_history"):
        repairs = [dict(entry) for entry in state["repair_history"]]
        repairs[-1]["retrieval"] = record
        update["repair_history"] = repairs
    return update


def _item_record(item: KnowledgeItem) -> dict[str, object]:
    return {"id": item.id, "source": item.source, "content": item.content, "score": item.score}


def engine_run_scan(workspace: str) -> dict[str, Any]:
    from src import contracts

    scan = contracts.scan_project(workspace)
    if not isinstance(scan, dict):
        raise TypeError("Scanner returned malformed project data during repair")
    return scan


def engine_run_context(workspace: str, scan: dict[str, Any], errors: list[str]) -> str:
    from src import contracts

    return contracts.build_context(workspace, scan, errors)

