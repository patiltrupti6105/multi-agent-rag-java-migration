"""Independent executable entry point for Approach A3 Multi-Agent RAG."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.agents.common import agent_token_metrics
from src.llm.errors import GeminiDailyQuotaExceeded
from src.migration import engine
from src.rag.retriever import Retriever


def _empty_result(project: str, run_no: int) -> dict[str, object]:
    per_agent_usage, aggregate_usage = agent_token_metrics([])
    return {
        "project": project,
        "project_id": project,
        "approach": "A3",
        "run_no": run_no,
        "success": False,
        "status": "not_started",
        "attempts": 0,
        "validation_attempts": 0,
        "workspace": None,
        "changed_files": [],
        "final_maven_result": None,
        "maven_runtime": None,
        "pom_java_configuration": [],
        "java17_validation": False,
        "test_counts": {
            "tests_run": 0,
            "tests_failed": 0,
            "tests_errored": 0,
            "tests_skipped": 0,
            "source": "none",
        },
        "validation_status": "not_run",
        "attempt_history": [],
        "duration_seconds": 0.0,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "ended_at": None,
        "llm_call_count": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "maven_execution_seconds": 0.0,
        "error": None,
        "analysis": None,
        "plans": [],
        "diagnoses": [],
        "retrieval_history": [],
        "validation_errors": [],
        "validation_error_history": [],
        "repair_history": [],
        "agent_history": [],
        "agent_token_usage": per_agent_usage,
        "aggregate_token_usage": aggregate_usage,
        "retrieval_backend": None,
    }


def run_multi_rag_migration(
    project: str,
    run_no: int,
    retriever: Retriever | None,
    *,
    knowledge_token_budget: int = engine.DEFAULT_KNOWLEDGE_TOKEN_BUDGET,
) -> dict[str, object]:
    """Run A3 independently; agent calls do not increment proposal attempts."""
    started = time.monotonic()
    result = _empty_result(project, run_no)

    def finish(status: str, error: str | None = None) -> dict[str, object]:
        result["status"] = status
        result["error"] = error
        result["duration_seconds"] = round(time.monotonic() - started, 6)
        result["ended_at"] = datetime.now(timezone.utc).isoformat()
        _finalize_metrics(result)
        return result

    if retriever is None:
        return finish("retriever_unavailable", "A3 requires an injected real knowledge retriever.")
    if (
        not isinstance(knowledge_token_budget, int)
        or isinstance(knowledge_token_budget, bool)
        or knowledge_token_budget < 1
    ):
        return finish("configuration_error", "A3 knowledge_token_budget must be a positive integer.")
    max_attempts, config_error = engine._configured_max_attempts()
    if config_error:
        return finish("configuration_error", config_error)

    try:
        from src.agents.graph import build_a3_graph

        graph = build_a3_graph()
    except ImportError as error:
        return finish("dependency_error", f"LangGraph is required for A3: {error}")
    except Exception as error:
        return finish("dependency_error", f"Could not initialize the A3 graph: {type(error).__name__}: {error}")

    from src import contracts

    try:
        workspace = Path(contracts.copy_project(project)).expanduser().resolve()
    except Exception as error:
        return finish("workspace_error", engine._safe_exception(error))
    result["workspace"] = str(workspace)
    try:
        original = Path(project).expanduser().resolve(strict=True)
        original_test_hashes = engine._test_hashes(original)
        scan = contracts.scan_project(workspace)
        if not isinstance(scan, dict):
            return finish("scan_error", "Scanner returned malformed project data.")
        context = contracts.build_context(workspace, scan, [])
        runtime = contracts.inspect_maven_runtime(workspace)
    except Exception as error:
        return finish("preflight_error", engine._safe_exception(error))
    if not isinstance(runtime, dict):
        return finish("runtime_verification_failed", "Maven runtime verifier returned malformed result data.")
    result["maven_runtime"] = dict(runtime)
    result["pom_java_configuration"] = engine._pom_java_configuration(scan)
    if runtime.get("status") != "success":
        return finish(
            "runtime_verification_failed",
            str(runtime.get("error") or "Could not verify Maven's Java runtime."),
        )
    if runtime.get("java_major") != 17:
        version = runtime.get("java_version") or "unknown"
        return finish("runtime_incompatible", f"Maven is running Java {version}; A3 requires Maven to run on Java 17.")

    result["retrieval_backend"] = f"{type(retriever).__module__}.{type(retriever).__qualname__}"
    state: dict[str, Any] = {
        "project": project,
        "run_no": run_no,
        "workspace": str(workspace),
        "original_project": str(original),
        "original_test_hashes": original_test_hashes,
        "runtime": dict(runtime),
        "max_attempts": max_attempts,
        "knowledge_token_budget": knowledge_token_budget,
        "retriever": retriever,
        "scan": scan,
        "context": context,
        "plans": [],
        "diagnoses": [],
        "retrieval_history": [],
        "validation_errors": [],
        "validation_error_history": [],
        "attempt": 0,
        "validation_attempts": 0,
        "attempt_history": [],
        "repair_history": [],
        "changed_files": [],
        "agent_history": [],
        "terminal_status": "",
        "terminal_error": None,
        "success": False,
        "validation_status": "not_run",
        "java17_validation": False,
        "pom_java_configuration": result["pom_java_configuration"],
        "test_counts": dict(result["test_counts"]),
        "final_maven_result": None,
    }
    try:
        final_state = graph.invoke(
            state,
            config={"recursion_limit": max(32, max_attempts * 6 + 10)},
        )
        result = _assemble_result(result, final_state)
        result["status"] = str(final_state.get("terminal_status") or "graph_error")
        result["error"] = final_state.get("terminal_error")
    except GeminiDailyQuotaExceeded:
        raise
    except Exception as error:
        result = _assemble_result(result, state)
        result["status"] = "graph_error"
        result["error"] = engine._safe_exception(error)
    result["duration_seconds"] = round(time.monotonic() - started, 6)
    result["ended_at"] = datetime.now(timezone.utc).isoformat()
    _finalize_metrics(result)
    return result


def _assemble_result(base: dict[str, object], state: dict[str, Any]) -> dict[str, object]:
    base.update(
        success=bool(state.get("success", False)),
        attempts=int(state.get("attempt", 0)),
        validation_attempts=int(state.get("validation_attempts", 0)),
        changed_files=list(state.get("changed_files", [])),
        final_maven_result=state.get("final_maven_result"),
        pom_java_configuration=list(state.get("pom_java_configuration", [])),
        java17_validation=bool(state.get("java17_validation", False)),
        test_counts=dict(state.get("test_counts", base["test_counts"])),
        validation_status=str(state.get("validation_status", "not_run")),
        attempt_history=list(state.get("attempt_history", [])),
        analysis=state.get("analysis"),
        plans=list(state.get("plans", [])),
        diagnoses=list(state.get("diagnoses", [])),
        retrieval_history=list(state.get("retrieval_history", [])),
        validation_errors=list(state.get("validation_errors", [])),
        validation_error_history=list(state.get("validation_error_history", [])),
        repair_history=list(state.get("repair_history", [])),
        agent_history=list(state.get("agent_history", [])),
    )
    per_agent, aggregate = agent_token_metrics(list(state.get("agent_history", [])))
    base["agent_token_usage"] = per_agent
    base["aggregate_token_usage"] = aggregate
    base["llm_call_count"] = aggregate["llm_call_count"]
    base["prompt_tokens"] = aggregate["tokens_in"]
    base["completion_tokens"] = aggregate["tokens_out"]
    base["total_tokens"] = aggregate["tokens_total"]
    base["maven_execution_seconds"] = round(
        sum(float(item.get("maven_execution_seconds", 0.0) or 0.0) for item in base["attempt_history"]),
        6,
    )
    return base


def _finalize_metrics(result: dict[str, object]) -> None:
    """Keep early and graph-completed result metrics in the same shape."""
    per_agent, aggregate = agent_token_metrics(list(result.get("agent_history", [])))
    result["agent_token_usage"] = per_agent
    result["aggregate_token_usage"] = aggregate
    result["llm_call_count"] = aggregate["llm_call_count"]
    result["prompt_tokens"] = aggregate["tokens_in"]
    result["completion_tokens"] = aggregate["tokens_out"]
    result["total_tokens"] = aggregate["tokens_total"]
    result["maven_execution_seconds"] = round(
        sum(float(item.get("maven_execution_seconds", 0.0) or 0.0) for item in result["attempt_history"]),
        6,
    )


def run_migration(
    project: str,
    run_no: int,
    retriever: Retriever | None,
    *,
    knowledge_token_budget: int = engine.DEFAULT_KNOWLEDGE_TOKEN_BUDGET,
) -> dict[str, object]:
    """Convenient A3 module entry point; this does not route through A1/A2."""
    return run_multi_rag_migration(
        project,
        run_no,
        retriever,
        knowledge_token_budget=knowledge_token_budget,
    )

