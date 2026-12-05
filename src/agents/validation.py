"""A3 deterministic validator node reusing the exact A1/A2 gates."""

from __future__ import annotations

import time

from src import contracts
from src.agents.state import A3State
from src.migration import engine


def validation_node(state: A3State) -> dict[str, object]:
    attempt = int(state.get("attempt", 0))
    history = [dict(entry) for entry in state.get("attempt_history", [])]
    if not history or int(history[-1].get("attempt", -1)) != attempt:
        return _terminal(state, history, "graph_error", "Validation node has no matching migration proposal.")
    record = history[-1]
    try:
        scan = contracts.scan_project(state["workspace"])
        if not isinstance(scan, dict):
            return _terminal(state, history, "scan_error", "Scanner returned malformed project data before Maven validation.")
    except Exception as error:
        return _terminal(state, history, "scan_error", f"{type(error).__name__}: {error}")

    configuration = engine._pom_java_configuration(scan)
    maven_started = time.monotonic()
    try:
        maven_result = contracts.run_maven(
            state["workspace"], "clean test", timeout=engine.DEFAULT_MAVEN_TIMEOUT
        )
    except Exception as error:
        history[-1]["maven_execution_seconds"] = round(time.monotonic() - maven_started, 6)
        return _terminal(state, history, "maven_error", f"{type(error).__name__}: {error}")
    maven_elapsed = round(time.monotonic() - maven_started, 6)
    if not isinstance(maven_result, dict):
        return _terminal(state, history, "maven_error", "Maven validator returned malformed result data.")

    validation_attempts = int(state.get("validation_attempts", 0)) + 1
    errors = engine._maven_errors(maven_result)
    test_counts = {
        key: maven_result.get(key, 0)
        for key in ("tests_run", "tests_failed", "tests_errored", "tests_skipped")
    }
    test_counts["source"] = maven_result.get("test_counts_source", "unknown")
    record.update(
        maven_result=dict(maven_result),
        validation_errors=list(errors),
        maven_runtime=state.get("runtime", {}),
        pom_java_configuration=configuration,
        maven_execution_seconds=maven_elapsed,
        tests_run=maven_result.get("tests_run", 0),
        tests_failed=maven_result.get("tests_failed", 0),
        tests_errored=maven_result.get("tests_errored", 0),
        tests_skipped=maven_result.get("tests_skipped", 0),
        test_counts_source=maven_result.get("test_counts_source", "unknown"),
    )
    _finish_duration(record)
    update: dict[str, object] = {
        "scan": scan,
        "pom_java_configuration": configuration,
        "maven_result": dict(maven_result),
        "final_maven_result": dict(maven_result),
        "validation_attempts": validation_attempts,
        "validation_errors": list(errors),
        "validation_status": str(maven_result.get("status", "unknown")),
        "test_counts": test_counts,
        "attempt_history": history,
    }
    error_history = list(state.get("validation_error_history", []))
    error_history.append({"attempt": attempt, "errors": list(errors), "maven_result": dict(maven_result)})
    update["validation_error_history"] = error_history

    if _test_hashes_differ(state):
        message = "Test files changed during migration; refusing to continue."
        record.update(status="test_integrity_failure", error=message)
        update.update(terminal_status="test_integrity_failure", terminal_error=message)
        return update

    if maven_result.get("ok"):
        if not engine._pom_targets_java_17(configuration):
            message = "Maven passed, but Java 17 compiler configuration was not detected."
            record.update(status="validation_failed", error=message)
            errors = [message]
            record["validation_errors"] = list(errors)
            update["validation_errors"] = errors
            error_history[-1]["errors"] = errors
            update["validation_status"] = "java_level_not_17"
        else:
            record.update(status="success", error=None)
            update.update(
                success=True,
                java17_validation=True,
                terminal_status="success",
                terminal_error=None,
            )
            return update
    else:
        status = str(maven_result.get("status", "failure"))
        record.update(status="validation_failed", error="; ".join(errors[:10]) or status)
        if status == "error":
            update.update(
                terminal_status="maven_error",
                terminal_error="; ".join(errors[:10]) or "Maven could not execute.",
            )
            return update

    if attempt >= int(state["max_attempts"]):
        update.update(
            terminal_status="max_attempts_reached",
            terminal_error="; ".join(errors[:10]) or "Maven validation failed.",
        )
        return update

    repairs = list(state.get("repair_history", []))
    repairs.append(
        {
            "failed_attempt": attempt,
            "validation_errors": list(errors),
            "diagnosis": None,
            "retrieval": None,
            "plan": None,
            "proposal_attempt": None,
        }
    )
    update["repair_history"] = repairs
    update["terminal_status"] = ""
    update["terminal_error"] = None
    return update


def _test_hashes_differ(state: A3State) -> bool:
    from pathlib import Path

    return engine._test_hashes(Path(state["workspace"])) != state.get("original_test_hashes", {})


def _finish_duration(record: dict[str, object]) -> None:
    started = record.pop("_started_at", None)
    if isinstance(started, (int, float)):
        record["duration_seconds"] = round(time.monotonic() - started, 6)


def _terminal(
    state: A3State,
    history: list[dict[str, object]],
    status: str,
    message: str,
) -> dict[str, object]:
    if history and int(history[-1].get("attempt", -1)) == int(state.get("attempt", 0)):
        history[-1].update(status=status, error=message)
        _finish_duration(history[-1])
    return {
        "attempt_history": history,
        "terminal_status": status,
        "terminal_error": message,
    }

