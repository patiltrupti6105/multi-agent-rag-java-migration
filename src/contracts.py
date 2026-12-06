"""Typed contracts for contributors and their local implementations.

Most functions remain sample fakes. Workspace creation, project scanning,
Maven execution, file editing, and context building delegate to local modules.
No provider is called.
"""

from pathlib import Path
from typing import Literal, Mapping, Sequence, TypedDict

from .schemas import EditSet, FileChange
from .scanner import scan_project as _scan_project
from .validator import inspect_maven_runtime as _inspect_maven_runtime
from .validator import run_maven as _run_maven
from .workspace import copy_project as _copy_project
from .migration import apply_edits as _apply_edits
from .migration import build_context as _build_context
from .llm.client import ask as _ask
from .rag.retriever import Retriever
from .migration.engine import DEFAULT_KNOWLEDGE_TOKEN_BUDGET

Approach = Literal["A1", "A2", "A3"]


class MavenResult(TypedDict):
    """Stable shape of a Maven execution result and captured process output."""

    ok: bool
    errors: list[str]
    tests_run: int
    tests_failed: int
    tests_errored: int
    tests_skipped: int
    failed: int
    test_counts_source: str
    test_report_warnings: list[str]
    maven_status: Literal["success", "failure", "timeout", "error"]
    log: str
    command: list[str]
    exit_code: int | None
    stdout: str
    stderr: str
    duration_seconds: float
    status: Literal["success", "failure", "timeout", "error"]


class ScoreResult(TypedDict):
    """Three validation gates and their combined outcome."""

    compiled: bool
    tests_pass: bool
    untouched: bool
    success: bool


class LoggedRow(TypedDict):
    """Fields captured for one experiment attempt."""

    project: str
    approach: str
    run_no: int
    attempt: int
    result: Mapping[str, object]
    tokens_in: int
    tokens_out: int
    seconds: float
    retrieved_ids: list[str]


def copy_project(src: str | Path) -> Path:
    """Copy a project into a unique isolated workspace."""
    return _copy_project(src)


def run_maven(
    workspace: str | Path, goal: str, timeout: int = 600
) -> MavenResult:
    """Run an allowlisted Maven goal in the supplied workspace."""
    return _run_maven(workspace, goal, timeout)


def inspect_maven_runtime(workspace: str | Path, timeout: int = 15) -> dict[str, object]:
    """Inspect the Java version used by the Maven launcher on PATH."""
    return _inspect_maven_runtime(workspace, timeout)


def score(
    workspace: str | Path, original: str | Path, recorded_tests: int
) -> ScoreResult:
    """Return a passing sample score without inspecting either workspace."""
    del workspace, original, recorded_tests
    return {
        "compiled": True,
        "tests_pass": True,
        "untouched": True,
        "success": True,
    }


def log_row(
    project: str,
    approach: Approach,
    run_no: int,
    attempt: int,
    result: Mapping[str, object],
    tokens_in: int,
    tokens_out: int,
    seconds: float,
    retrieved_ids: Sequence[str],
) -> LoggedRow:
    """Return a normalized sample experiment row without writing a CSV."""
    return {
        "project": project,
        "approach": approach,
        "run_no": run_no,
        "attempt": attempt,
        "result": dict(result),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "seconds": seconds,
        "retrieved_ids": list(retrieved_ids),
    }


def git_diff(workspace: str | Path) -> str:
    """Return a stable placeholder diff without invoking Git."""
    del workspace
    return ""


def scan_project(workspace: str | Path) -> dict[str, object]:
    """Inventory a Maven project and report Java 8 to 17 migration signals."""
    return _scan_project(workspace)


def apply_edits(workspace: str | Path, editset: EditSet) -> dict[str, object]:
    """Validate and atomically replace requested workspace files."""
    return _apply_edits(workspace, editset)


def search(query: str, k: int = 5) -> list[tuple[str, str]]:
    """Return up to k fixed sample search results without retrieval."""
    del query
    sample = [("sample-rule-001", "Sample Java migration guidance.")]
    return sample[: max(k, 0)]


def get_knowledge(
    keywords_or_errors: str | Sequence[str],
) -> list[tuple[str, str]]:
    """Return one fixed sample knowledge item without querying a store."""
    del keywords_or_errors
    return [("sample-rule-001", "Sample Java migration guidance.")]


def ask(prompt: str) -> EditSet:
    """Ask the configured Gemini client for a validated EditSet."""
    return _ask(prompt)


def ask_with_usage(prompt: str, *, schema: type[EditSet] = EditSet):
    """Ask Gemini for edits plus provider-reported token usage."""
    from .llm.client import ask_with_usage as _ask_with_usage

    return _ask_with_usage(prompt, schema=schema)


def build_context(
    workspace: str | Path,
    scan: Mapping[str, object],
    errors: Sequence[str],
) -> str:
    """Assemble bounded migration context from scanner output and workspace files."""
    return _build_context(workspace, scan, errors)


def run_migration(
    project: str,
    approach: Approach,
    run_no: int,
    *,
    retriever: Retriever | None = None,
    knowledge_token_budget: int = DEFAULT_KNOWLEDGE_TOKEN_BUDGET,
) -> dict[str, object]:
    """Run the shared migration workflow for the selected approach."""
    from .migration.engine import run_migration as _run_migration

    return _run_migration(
        project,
        approach,
        run_no,
        retriever=retriever,
        knowledge_token_budget=knowledge_token_budget,
    )
