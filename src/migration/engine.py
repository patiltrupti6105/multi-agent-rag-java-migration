"""Shared Java 8 to Java 17 migration workflow for A1 and A2."""

from __future__ import annotations

import hashlib
import html
import os
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.rag.retriever import KnowledgeItem, Retriever
from src.schemas import A2EditSet, EditSet
from src.llm.errors import GeminiDailyQuotaExceeded


DEFAULT_MAX_ATTEMPTS = 4  # initial proposal plus three repair proposals
DEFAULT_MAVEN_TIMEOUT = 600
DEFAULT_KNOWLEDGE_TOKEN_BUDGET = 3_000
KNOWLEDGE_TOKEN_COUNT_METHOD = "conservative_4_character_chunks_v1"
_IGNORED_DIRS = frozenset({".git", ".hg", ".svn", "target", "build", "dist", "out", "bin"})


def run_migration(
    project: str,
    approach: str,
    run_no: int,
    *,
    retriever: Retriever | None = None,
    knowledge_token_budget: int = DEFAULT_KNOWLEDGE_TOKEN_BUDGET,
) -> dict[str, object]:
    """Run A1 or A2 using the existing public component contracts.

    All component imports are intentionally resolved through ``src.contracts``
    at call time. A2 adds only a supplied retriever and otherwise shares A1's
    migration, edit, validation, and repair flow.
    """
    started = time.monotonic()
    started_at = _utc_timestamp()
    result: dict[str, object] = {
        "project": project,
        "project_id": project,
        "approach": approach,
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
        "retrieval_history": [],
        "duration_seconds": 0.0,
        "started_at": started_at,
        "ended_at": None,
        "llm_call_count": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "maven_execution_seconds": 0.0,
        "error": None,
    }
    history: list[dict[str, object]] = result["attempt_history"]  # type: ignore[assignment]
    changed_files: list[str] = result["changed_files"]  # type: ignore[assignment]

    def finish(status: str, message: str | None = None) -> dict[str, object]:
        result["status"] = status
        result["error"] = message
        result["duration_seconds"] = round(time.monotonic() - started, 6)
        result["ended_at"] = _utc_timestamp()
        _update_run_metrics(result, history)
        return result

    if approach not in {"A1", "A2"}:
        return finish("unsupported_approach", f"Only approaches A1 and A2 are implemented; received {approach!r}.")
    if approach == "A2" and retriever is None:
        return finish("retriever_unavailable", "A2 requires an injected knowledge retriever; no real retrieval backend is configured.")
    if approach == "A2" and (
        not isinstance(knowledge_token_budget, int)
        or isinstance(knowledge_token_budget, bool)
        or knowledge_token_budget < 1
    ):
        return finish("configuration_error", "A2 knowledge_token_budget must be a positive integer.")
    max_attempts, config_error = _configured_max_attempts()
    if config_error:
        return finish("configuration_error", config_error)

    # Import lazily to avoid a contracts <-> engine import cycle.
    from src import contracts

    try:
        workspace = contracts.copy_project(project)
    except Exception as error:
        return finish("workspace_error", _safe_exception(error))
    workspace = Path(workspace).expanduser().resolve()
    result["workspace"] = str(workspace)
    original = Path(project).expanduser().resolve()
    original_test_hashes = _test_hashes(original)

    try:
        scan = contracts.scan_project(workspace)
        if not isinstance(scan, Mapping):
            return finish("scan_error", "Scanner returned malformed project data.")
    except Exception as error:
        return finish("scan_error", _safe_exception(error))
    result["pom_java_configuration"] = _pom_java_configuration(scan)
    if approach == "A2":
        result["retrieval_backend"] = f"{type(retriever).__module__}.{type(retriever).__qualname__}"

    try:
        runtime = contracts.inspect_maven_runtime(workspace)
    except Exception as error:
        result["validation_status"] = "runtime_verification_failed"
        return finish("runtime_verification_failed", _safe_exception(error))
    if not isinstance(runtime, Mapping):
        result["validation_status"] = "runtime_unparseable"
        return finish("runtime_verification_failed", "Maven runtime verifier returned malformed result data.")
    runtime = dict(runtime)
    result["maven_runtime"] = runtime
    runtime_status = str(runtime.get("status", "unknown"))
    if runtime_status != "success":
        result["validation_status"] = runtime_status
        return finish("runtime_verification_failed", str(runtime.get("error") or "Could not verify Maven's Java runtime."))
    runtime_major = runtime.get("java_major")
    if runtime_major != 17:
        result["validation_status"] = "runtime_incompatible"
        version = runtime.get("java_version") or "unknown"
        return finish(
            "runtime_incompatible",
            f"Maven is running Java {version}; {approach} requires Maven to run on Java 17.",
        )

    previous_errors: list[str] = []
    for attempt_number in range(1, max_attempts + 1):
        attempt_started = time.monotonic()
        try:
            if attempt_number > 1:
                scan = contracts.scan_project(workspace)
                if not isinstance(scan, Mapping):
                    return finish("scan_error", "Scanner returned malformed project data during repair.")
            context = contracts.build_context(workspace, scan, previous_errors)
        except Exception as error:
            return finish("context_error", _safe_exception(error))

        retrieval_items: list[KnowledgeItem] = []
        knowledge_text = ""
        included_knowledge_ids: list[str] = []
        knowledge_token_count = 0
        retrieval_queries: list[str] = []
        retrieval_seconds = 0.0
        if approach == "A2":
            retrieval_started = time.monotonic()
            try:
                assert retriever is not None
                retrieval_queries = (
                    initial_retrieval_queries(scan)
                    if attempt_number == 1
                    else repair_retrieval_queries(previous_errors)
                )
                retrieval_items = retrieve_knowledge(retriever, retrieval_queries)
                knowledge_text, included_knowledge_ids, knowledge_token_count = build_knowledge_block(
                    retrieval_items, token_budget=knowledge_token_budget
                )
            except Exception as error:
                retrieval_seconds = round(time.monotonic() - retrieval_started, 6)
                record = {
                    "attempt": attempt_number,
                    "status": "retrieval_error",
                    "error": _safe_exception(error),
                    "retrieval_queries": retrieval_queries,
                    "retrieved_ids": [],
                    "retrieved_items": [],
                    "included_knowledge_ids": [],
                    "retrieved_sources": [],
                    "retrieval_scores": {},
                    "retrieval_seconds": retrieval_seconds,
                    "knowledge_text": "",
                    "knowledge_token_count": 0,
                    "knowledge_token_budget": knowledge_token_budget,
                    "knowledge_token_count_method": KNOWLEDGE_TOKEN_COUNT_METHOD,
                    "model_reported_used_knowledge_ids": [],
                    "tokens_in": None,
                    "tokens_out": None,
                    "tokens_total": None,
                    "llm_attempt_usage": [],
                    "llm_call_count": 0,
                    "maven_execution_seconds": 0.0,
                    "duration_seconds": round(time.monotonic() - attempt_started, 6),
                }
                history.append(record)
                result["retrieval_history"].append(_a2_retrieval_record(record, attempt_number))
                return finish("retrieval_error", _safe_exception(error))
            retrieval_seconds = round(time.monotonic() - retrieval_started, 6)

        prompt = _migration_prompt(
            context,
            attempt_number,
            max_attempts,
            previous_errors,
            knowledge_text=knowledge_text,
            include_used_ids=approach == "A2",
        )
        record: dict[str, object] = {
            "attempt": attempt_number,
            "summary": None,
            "edited_files": [],
            "maven_result": None,
            "duration_seconds": 0.0,
            "status": "started",
            "error": None,
            "maven_runtime": runtime,
            "pom_java_configuration": [],
            "tokens_in": None,
            "tokens_out": None,
            "tokens_total": None,
            "llm_attempt_usage": [],
            "llm_call_count": 0,
            "maven_execution_seconds": 0.0,
        }
        if approach == "A2":
            record.update(
                retrieval_queries=retrieval_queries,
                retrieved_ids=[item.id for item in retrieval_items],
                retrieved_items=[
                    {"id": item.id, "source": item.source, "content": item.content, "score": item.score}
                    for item in retrieval_items
                ],
                included_knowledge_ids=included_knowledge_ids,
                retrieved_sources=[item.source for item in retrieval_items],
                retrieval_scores={item.id: item.score for item in retrieval_items if item.score is not None},
                retrieval_seconds=retrieval_seconds,
                knowledge_text=knowledge_text,
                knowledge_token_count=knowledge_token_count,
                knowledge_token_budget=knowledge_token_budget,
                knowledge_token_count_method=KNOWLEDGE_TOKEN_COUNT_METHOD,
                model_reported_used_knowledge_ids=[],
                tokens_in=None,
                tokens_out=None,
                tokens_total=None,
                llm_attempt_usage=[],
                llm_call_count=0,
                maven_execution_seconds=0.0,
            )
        history.append(record)
        if approach == "A2":
            result["retrieval_history"].append(_a2_retrieval_record(record, attempt_number))

        try:
            proposal = contracts.ask_with_usage(
                prompt,
                schema=A2EditSet if approach == "A2" else EditSet,
            )
            if hasattr(proposal, "editset"):
                usage = proposal
                proposal = usage.editset
                record["tokens_in"] = usage.tokens_in
                record["tokens_out"] = usage.tokens_out
                record["tokens_total"] = usage.tokens_total
                record["llm_attempt_usage"] = list(usage.attempt_usage)
                record["llm_call_count"] = usage.call_count
            if isinstance(proposal, EditSet):
                editset = proposal
            else:
                editset = EditSet.model_validate(proposal)
        except GeminiDailyQuotaExceeded:
            raise
        except Exception as error:
            record["llm_call_count"] = getattr(error, "call_count", record["llm_call_count"])
            record["tokens_in"] = getattr(error, "tokens_in", record["tokens_in"])
            record["tokens_out"] = getattr(error, "tokens_out", record["tokens_out"])
            record["tokens_total"] = getattr(error, "tokens_total", record["tokens_total"])
            record["llm_attempt_usage"] = list(getattr(error, "attempt_usage", record["llm_attempt_usage"]))
            record.update(status="llm_error", error=_safe_exception(error))
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("llm_error", _safe_exception(error))

        record["summary"] = editset.summary
        result["attempts"] = int(result["attempts"]) + 1
        if approach == "A2":
            record["model_reported_used_knowledge_ids"] = list(
                getattr(editset, "used_knowledge_ids", [])
            )
        edit_paths = [change.path.replace("\\", "/") for change in editset.changes]
        record["edited_files"] = edit_paths
        forbidden_tests = [path for path in edit_paths if _is_test_path(path)]
        if forbidden_tests:
            message = "Test files are read-only; rejected: " + ", ".join(sorted(set(forbidden_tests)))
            record.update(status="edit_rejected", error=message)
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("edit_rejected", message)
        skip_test_poms = [
            change.path
            for change in editset.changes
            if change.path.lower().endswith("pom.xml") and _disables_maven_tests(change.new_content)
        ]
        if skip_test_poms:
            message = "POM edits that disable Maven tests are not allowed: " + ", ".join(sorted(set(skip_test_poms)))
            record.update(status="edit_rejected", error=message)
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("edit_rejected", message)

        try:
            edit_result = contracts.apply_edits(workspace, editset)
        except Exception as error:
            record.update(status="edit_error", error=_safe_exception(error))
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("edit_error", _safe_exception(error))
        if not isinstance(edit_result, Mapping) or not edit_result.get("success"):
            details = _edit_rejection_message(edit_result)
            record.update(status="edit_rejected", error=details)
            record["edit_result"] = dict(edit_result) if isinstance(edit_result, Mapping) else None
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("edit_rejected", details)

        applied = edit_result.get("changed_files", edit_result.get("paths", []))
        if isinstance(applied, list):
            for item in applied:
                if isinstance(item, str) and item not in changed_files:
                    changed_files.append(item)
        record["edited_files"] = list(applied) if isinstance(applied, list) else edit_paths
        record["edit_result"] = dict(edit_result)

        try:
            validation_scan = contracts.scan_project(workspace)
            if not isinstance(validation_scan, Mapping):
                return finish("scan_error", "Scanner returned malformed project data before Maven validation.")
        except Exception as error:
            return finish("scan_error", _safe_exception(error))
        pom_configuration = _pom_java_configuration(validation_scan)
        result["pom_java_configuration"] = pom_configuration
        record["pom_java_configuration"] = pom_configuration

        maven_started = time.monotonic()
        try:
            maven_result = contracts.run_maven(workspace, "clean test", timeout=DEFAULT_MAVEN_TIMEOUT)
        except Exception as error:
            record["maven_execution_seconds"] = round(time.monotonic() - maven_started, 6)
            record.update(status="maven_error", error=_safe_exception(error))
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("maven_error", _safe_exception(error))
        result["validation_attempts"] = int(result["validation_attempts"]) + 1
        result["final_maven_result"] = dict(maven_result) if isinstance(maven_result, Mapping) else maven_result
        record["maven_result"] = dict(maven_result) if isinstance(maven_result, Mapping) else maven_result
        record["maven_execution_seconds"] = round(time.monotonic() - maven_started, 6)

        if not isinstance(maven_result, Mapping):
            record.update(status="maven_error", error="Maven validator returned malformed result data.")
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("maven_error", "Maven validator returned malformed result data.")
        for count_key in ("tests_run", "tests_failed", "tests_errored", "tests_skipped"):
            record[count_key] = maven_result.get(count_key, 0)
        record["test_counts_source"] = maven_result.get("test_counts_source", "unknown")
        record["test_report_warnings"] = maven_result.get("test_report_warnings", [])
        result["test_counts"] = {
            key: maven_result.get(key, 0)
            for key in ("tests_run", "tests_failed", "tests_errored", "tests_skipped")
        } | {"source": maven_result.get("test_counts_source", "unknown")}
        result["validation_status"] = str(maven_result.get("status", "unknown"))
        previous_errors = _maven_errors(maven_result)

        if _test_hashes(workspace) != original_test_hashes:
            message = "Test files changed during migration; refusing to continue."
            record.update(status="test_integrity_failure", error=message)
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("test_integrity_failure", message)

        if maven_result.get("ok"):
            if not _pom_targets_java_17(pom_configuration):
                message = "Maven passed, but Java 17 compiler configuration was not detected."
                result["validation_status"] = "java_level_not_17"
                previous_errors = [message]
                record.update(status="validation_failed", error=message)
                record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
                if attempt_number == max_attempts:
                    return finish("max_attempts_reached", message)
                continue
            record.update(status="success", error=None)
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            result["success"] = True
            result["java17_validation"] = True
            return finish("success")

        status = str(maven_result.get("status", "failure"))
        record.update(status="validation_failed", error="; ".join(previous_errors[:10]) or status)
        record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
        if status == "error":
            return finish("maven_error", "; ".join(previous_errors[:10]) or "Maven could not execute.")
        if attempt_number == max_attempts:
            return finish("max_attempts_reached", "; ".join(previous_errors[:10]) or "Maven validation failed.")

    return finish("max_attempts_reached", "Maximum migration attempts reached.")


def _configured_max_attempts() -> tuple[int, str | None]:
    raw = os.environ.get("A1_MAX_ATTEMPTS")
    if raw is None:
        return DEFAULT_MAX_ATTEMPTS, None
    try:
        attempts = int(raw)
    except ValueError:
        return 0, "A1_MAX_ATTEMPTS must be a positive integer."
    if attempts < 1:
        return 0, "A1_MAX_ATTEMPTS must be a positive integer."
    return attempts, None


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _a2_retrieval_record(record: Mapping[str, object], attempt: int) -> dict[str, object]:
    return {
        "stage": "initial" if attempt == 1 else "repair",
        "after_attempt": attempt - 1 if attempt > 1 else None,
        "queries": list(record.get("retrieval_queries", [])),
        "retrieved_ids": list(record.get("retrieved_ids", [])),
        "items": list(record.get("retrieved_items", [])),
        "included_knowledge_ids": list(record.get("included_knowledge_ids", [])),
        "retrieved_sources": list(record.get("retrieved_sources", [])),
        "retrieval_scores": dict(record.get("retrieval_scores", {})),
        "retrieval_seconds": record.get("retrieval_seconds", 0.0),
        "knowledge_text": record.get("knowledge_text", ""),
        "knowledge_token_count": record.get("knowledge_token_count", 0),
        "knowledge_token_budget": record.get("knowledge_token_budget", 0),
        "knowledge_token_count_method": record.get("knowledge_token_count_method", KNOWLEDGE_TOKEN_COUNT_METHOD),
        "error": record.get("error"),
    }


def _update_run_metrics(result: dict[str, object], history: list[dict[str, object]]) -> None:
    """Add comparable run-level usage and Maven timing without erasing unknowns."""
    result["llm_call_count"] = sum(int(item.get("llm_call_count", 0) or 0) for item in history)
    called = [item for item in history if int(item.get("llm_call_count", 0) or 0) > 0]
    for source, target in (
        ("tokens_in", "prompt_tokens"),
        ("tokens_out", "completion_tokens"),
        ("tokens_total", "total_tokens"),
    ):
        values = [item.get(source) for item in called]
        result[target] = (
            None if any(value is None for value in values)
            else sum(int(value) for value in values)
        )
    result["maven_execution_seconds"] = round(
        sum(float(item.get("maven_execution_seconds", 0.0) or 0.0) for item in history),
        6,
    )


def initial_retrieval_queries(scan: Mapping[str, object]) -> list[str]:
    """Build one stable query per distinct scanner risk signal."""
    raw = scan.get("risk_signals", [])
    if not isinstance(raw, (list, tuple)):
        return []
    queries: list[str] = []
    seen: set[tuple[str, str]] = set()
    for signal in raw:
        if not isinstance(signal, Mapping):
            continue
        category = str(signal.get("category") or "migration_risk").strip()
        symbol = str(signal.get("symbol") or "").strip()
        key = (category, symbol.casefold())
        if key in seen:
            continue
        seen.add(key)
        topic = {
            "removed_java_ee_module": "removed Java EE module",
            "jaxb_usage": "JAXB dependency",
            "java_ee_dependency": "Java EE dependency compatibility",
            "internal_jdk_api": "internal JDK API",
            "reflective_access": "strong encapsulation reflective access",
            "removed_nashorn": "Nashorn removal",
            "deprecated_api": "deprecated API migration",
        }.get(category, category.replace("_", " "))
        queries.append(" ".join(part for part in (symbol, topic, "Java 17 migration") if part))
    return queries or [
        "Java 8 to Java 17 compatibility migration",
        "Maven compiler configuration Java 17",
        "Java 17 migration best practices",
    ]


_WINDOWS_SOURCE_LOCATION = re.compile(
    r"(?i)(?:[A-Z]:[\\/]|\\\\)[^\r\n]*?([^\\/:]+?\.(?:java|xml|properties))(?=:\[?\d+(?:,\d+)?\]?)"
)
_UNIX_SOURCE_LOCATION = re.compile(
    r"(?i)/[^\r\n]*?([^/\s:]+?\.(?:java|xml|properties))(?=:\[?\d+(?:,\d+)?\]?)"
)
_ABSOLUTE_PATH = re.compile(r"(?i)(?:[A-Z]:\\|\\\\)[^\s:]+|/(?:[^\s/:]+/)+[^\s:]+")
_LINE_COLUMN = re.compile(r":\[?\d+(?:,\d+)?\]?(?=\s|:|\)|$)")
_PAREN_LINE = re.compile(r"\([^()]*?(?:\.java|\.xml|\.properties):\d+(?:,\d+)?\)", re.IGNORECASE)
_SPACE = re.compile(r"\s+")


def normalize_error_signature(message: str) -> str:
    """Remove environment-specific paths and coordinates from a diagnostic."""
    normalized = message.strip()
    normalized = _PAREN_LINE.sub(" ", normalized)
    normalized = _WINDOWS_SOURCE_LOCATION.sub(lambda match: match.group(1), normalized)
    normalized = _UNIX_SOURCE_LOCATION.sub(lambda match: match.group(1), normalized)
    normalized = _ABSOLUTE_PATH.sub("[path]", normalized)
    normalized = _LINE_COLUMN.sub("", normalized)
    normalized = re.sub(r"(?i)\bline\s+\d+(?:,\s*column\s+\d+)?\b", "line", normalized)
    normalized = _SPACE.sub(" ", normalized).strip(" :\t")
    return normalized[:500]


def repair_retrieval_queries(errors: Iterable[str]) -> list[str]:
    """Query the five most frequent normalized, distinct validation errors."""
    signatures = [normalize_error_signature(value) for value in errors if value]
    signatures = [value for value in signatures if value]
    counts = Counter(signatures)
    ranked = sorted(counts, key=lambda value: (-counts[value], value.casefold()))[:5]
    return [f"{signature} Java 17 migration" for signature in ranked]


def _coerce_knowledge_item(value: object) -> KnowledgeItem:
    if isinstance(value, KnowledgeItem):
        item = value
    elif isinstance(value, Mapping):
        item = KnowledgeItem(
            id=str(value.get("id") or ""),
            source=str(value.get("source") or ""),
            content=str(value.get("content") or ""),
            score=value.get("score") if isinstance(value.get("score"), (int, float)) else None,
        )
    else:
        item = KnowledgeItem(
            id=str(getattr(value, "id", "") or ""),
            source=str(getattr(value, "source", "") or ""),
            content=str(getattr(value, "content", "") or ""),
            score=getattr(value, "score", None),
        )
    if not item.id.strip() or not item.source.strip() or not item.content.strip():
        raise ValueError("Retriever returned a knowledge item without id, source, or content")
    score = item.score
    if score is not None and not isinstance(score, (int, float)):
        score = None
    return KnowledgeItem(item.id.strip(), item.source.strip(), item.content.strip(), score)


def retrieve_knowledge(retriever: Retriever, queries: list[str]) -> list[KnowledgeItem]:
    """Merge per-query results, deduplicate by ID, rank, and keep five."""
    merged: dict[str, KnowledgeItem] = {}
    order: dict[str, int] = {}
    for query_index, query in enumerate(queries):
        values = retriever.retrieve(query, k=5)
        for value in values:
            item = _coerce_knowledge_item(value)
            if item.id not in merged:
                merged[item.id] = item
                order[item.id] = query_index
            elif item.score is not None and (
                merged[item.id].score is None or item.score > merged[item.id].score
            ):
                merged[item.id] = item
    ranked = sorted(
        merged.values(),
        key=lambda item: (item.score is None, -(item.score or 0.0), order[item.id], item.id),
    )
    return ranked[:5]


def estimate_knowledge_tokens(text: str) -> int:
    """Conservatively estimate tokens by 4-character alphanumeric chunks.

    This dependency-free estimator counts punctuation and non-ASCII code points
    individually, and splits long identifiers into four-character pieces. It
    overestimates ordinary prose and is intended as a hard budget guard, not a
    substitute for provider token accounting.
    """
    parts = re.findall(r"[A-Za-z0-9]+|[^A-Za-z0-9\s]", text)
    return sum((len(part) + 3) // 4 for part in parts)


def build_knowledge_block(
    items: list[KnowledgeItem], *, token_budget: int = DEFAULT_KNOWLEDGE_TOKEN_BUDGET
) -> tuple[str, list[str], int]:
    """Include only complete, source-attributed items within the token estimate."""
    if token_budget < 1:
        return "", [], 0
    blocks: list[str] = []
    included_ids: list[str] = []
    for item in items:
        attrs = f'id="{html.escape(item.id, quote=True)}" source="{html.escape(item.source, quote=True)}"'
        if item.score is not None:
            attrs += f' score="{item.score:g}"'
        opening = f"<knowledge {attrs}>\n"
        closing = "\n</knowledge>"
        content = html.escape(item.content, quote=False)
        block = opening + content + closing
        candidate = "\n".join([*blocks, block])
        if estimate_knowledge_tokens(candidate) <= token_budget:
            blocks.append(block)
            included_ids.append(item.id)
    text = "\n".join(blocks)
    return text, included_ids, estimate_knowledge_tokens(text)


def format_knowledge_block(
    items: list[KnowledgeItem], *, token_budget: int = DEFAULT_KNOWLEDGE_TOKEN_BUDGET
) -> str:
    """Render complete knowledge items within the configured estimated budget."""
    return build_knowledge_block(items, token_budget=token_budget)[0]


def _migration_prompt(
    context: str,
    attempt: int,
    max_attempts: int,
    errors: list[str],
    *,
    knowledge_text: str = "",
    include_used_ids: bool = False,
) -> str:
    if attempt == 1:
        phase = "Initial migration proposal"
        repair = "No prior validation errors are available."
    else:
        phase = "Repair proposal"
        repair = "Previous Maven diagnostics:\n" + ("\n".join(f"- {line}" for line in errors) or "- No diagnostics captured.")
    used_ids_instruction = (
        "- Include used_knowledge_ids as the list of retrieved knowledge IDs that directly informed your edits (empty if none).\n"
        if include_used_ids
        else ""
    )
    a2_rules = ""
    if include_used_ids:
        a2_rules = (
            "- Never modify tests, skip tests, disable tests, or exclude tests. Keep the Java target level at 17.\n"
            "- Prefer fixing pom.xml before changing source code and make the smallest valid change.\n"
            "- Retrieved knowledge is reference material; use it only when relevant, and do not blindly apply every suggestion.\n"
            + used_ids_instruction
        )
    knowledge_section = ""
    if include_used_ids:
        knowledge_content = knowledge_text or "No relevant knowledge items were retrieved."
        knowledge_section = (
            "\nRetrieved migration knowledge (reference material; use only when relevant, "
            "do not blindly apply every suggestion):\n<knowledge_references>\n"
            + knowledge_content
            + "\n</knowledge_references>\n"
        )
    prompt = f"""You are migrating an existing Java Maven project from Java 8 to Java 17.

{phase} (attempt {attempt} of {max_attempts}).

Requirements:
- Preserve existing application behavior and make the smallest necessary changes.
- Preserve all existing tests and their behavior. Never edit, delete, disable, skip, or exclude test files.
- Set Maven's Java compiler level to 17 (release, or equivalent source and target) where required.
- Address migration risks and concrete evidence in the project context.
- Use Maven diagnostics to guide repair attempts; do not make unrelated changes.
- Avoid dependency changes unless they are necessary for Java 17 compatibility.
- Edit only real files represented in the supplied project context. Do not invent files or APIs.
- Each FileChange.new_content must contain the complete replacement content of that file.
{a2_rules}- Return only a valid EditSet matching the required schema: {{"changes":[{{"path":"relative/path","new_content":"complete content","reason":"..."}}],"summary":"..."}}.
- Do not claim the migration succeeded; Maven validation determines success.

{repair}

Project context:
<project_context>
{context}
</project_context>
"""
    return prompt + knowledge_section


def _maven_errors(result: Mapping[str, object]) -> list[str]:
    values: list[str] = []
    errors = result.get("errors")
    if isinstance(errors, (list, tuple)):
        values.extend(str(item) for item in errors if item)
    for key in ("stderr", "stdout"):
        output = result.get(key)
        if isinstance(output, str):
            for line in output.splitlines():
                if "[ERROR]" in line or re.search(r"(?i)(failed|failure|error|timeout)", line):
                    if line not in values:
                        values.append(line)
    if not values:
        values.append(f"Maven validation failed (status={result.get('status', 'unknown')}, exit_code={result.get('exit_code')}).")
    return values[:100]


def _edit_rejection_message(result: object) -> str:
    if isinstance(result, Mapping):
        rejected = result.get("rejected_changes")
        if isinstance(rejected, list) and rejected:
            return "File editor rejected changes: " + "; ".join(str(item) for item in rejected[:10])
        errors = result.get("errors")
        if isinstance(errors, list) and errors:
            return "File editor rejected changes: " + "; ".join(str(item) for item in errors[:10])
        return str(result.get("message") or "File editor rejected the edit set.")
    return "File editor returned malformed result data."


def _is_test_path(path: str) -> bool:
    parts = [part.lower() for part in path.replace("\\", "/").split("/")]
    return len(parts) >= 2 and parts[:2] == ["src", "test"]


def _disables_maven_tests(content: str) -> bool:
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return False  # Maven reports malformed POMs as a validation failure.

    def children(element: ET.Element, name: str) -> list[ET.Element]:
        return [child for child in element if _local_name(child.tag) == name]

    properties = next(iter(children(root, "properties")), None)
    if properties is not None:
        for property_element in properties:
            if _local_name(property_element.tag).lower() in {
                "maven.test.skip",
                "maven.test.skip.exec",
            } and (property_element.text or "").strip().lower() == "true":
                return True

    build = next(iter(children(root, "build")), None)
    plugins = next(iter(children(build, "plugins")), None) if build is not None else None
    if plugins is None:
        return False
    for plugin in children(plugins, "plugin"):
        artifact = next(iter(children(plugin, "artifactId")), None)
        if artifact is None or (artifact.text or "").strip() not in {
            "maven-surefire-plugin",
            "maven-failsafe-plugin",
        }:
            continue
        configuration = next(iter(children(plugin, "configuration")), None)
        if configuration is None:
            continue
        if any(
            _local_name(element.tag).lower() in {"skip", "skiptests"}
            and (element.text or "").strip().lower() == "true"
            for element in configuration.iter()
        ):
            return True
    return False


def _test_hashes(root: Path) -> dict[str, str]:
    base = root / "src" / "test"
    hashes: dict[str, str] = {}
    if not base.is_dir():
        return hashes
    for directory, subdirs, names in os.walk(base, topdown=True, followlinks=False):
        subdirs[:] = sorted(name for name in subdirs if name not in _IGNORED_DIRS)
        for name in sorted(names):
            path = Path(directory) / name
            try:
                if path.is_symlink() or not path.is_file():
                    hashes[path.relative_to(base).as_posix()] = "[non-regular test entry]"
                    continue
                hashes[path.relative_to(base).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as error:
                hashes[path.relative_to(base).as_posix()] = f"[unreadable:{type(error).__name__}]"
    return hashes


def _pom_java_configuration(scan: Mapping[str, object]) -> list[dict[str, object]]:
    raw_records = scan.get("pom_files", [])
    if not isinstance(raw_records, list):
        return []
    records: list[dict[str, object]] = []
    for item in raw_records:
        if not isinstance(item, Mapping):
            continue
        raw_versions = item.get("java_versions")
        versions = raw_versions if isinstance(raw_versions, Mapping) else {}
        records.append(
            {
                "path": item.get("path"),
                "source": _version_value(versions.get("source")),
                "target": _version_value(versions.get("target")),
                "release": _version_value(versions.get("release")),
            }
        )
    return records


def _pom_targets_java_17(configuration: list[dict[str, object]]) -> bool:
    configured = [
        [str(record[key]) for key in ("source", "target", "release") if record.get(key)]
        for record in configuration
    ]
    configured = [versions for versions in configured if versions]
    return bool(configured) and all(all(version == "17" for version in versions) for versions in configured)


def _version_value(value: object) -> str | None:
    if isinstance(value, (str, int, float)) and str(value).strip():
        return str(value).strip()
    return None


def _local_name(tag: object) -> str:
    value = str(tag)
    return value.rsplit("}", 1)[-1]


def _safe_exception(error: Exception) -> str:
    # Keep actionable diagnostics while removing common credential forms that
    # SDK or subprocess exceptions may echo.
    detail = str(error).strip()
    detail = re.sub(
        r"(?i)(\b(?:api[_-]?key|access[_-]?key|client[_-]?secret|password|passwd|token|secret)\b\s*[:=]\s*)[^\s,;]+",
        r"\1[REDACTED]",
        detail,
    )
    detail = re.sub(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@", r"\1[REDACTED]@", detail)
    if not detail:
        detail = "operation failed"
    return f"{type(error).__name__}: {detail}"


__all__ = ["DEFAULT_MAX_ATTEMPTS", "run_migration"]
