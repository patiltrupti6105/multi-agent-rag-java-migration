"""Typed, deterministic contracts for the three project contributors.

Every function in this module is a local fake. None reads or writes project
files, invokes Maven, or contacts an external service.
"""

from pathlib import Path
from typing import Literal, Mapping, Sequence, TypedDict

from .schemas import EditSet, FileChange

Approach = Literal["A1", "A2", "A3"]


class MavenResult(TypedDict):
    """Stable shape of a Maven execution result."""

    ok: bool
    errors: list[str]
    tests_run: int
    failed: int
    log: str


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
    """Return the predictable fake workspace path for a source project."""
    return Path("fake_workspace") / Path(src).name


def run_maven(
    workspace: str | Path, goal: str, timeout: int = 600
) -> MavenResult:
    """Return a successful sample Maven result without running Maven."""
    del workspace, goal, timeout
    return {
        "ok": True,
        "errors": [],
        "tests_run": 3,
        "failed": 0,
        "log": "[INFO] Fake Maven run completed successfully.",
    }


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
    """Return a small sample scan summary without traversing the workspace."""
    del workspace
    return {"files": ["pom.xml", "src/main/java/App.java"], "risk_signals": []}


def apply_edits(workspace: str | Path, editset: EditSet) -> dict[str, object]:
    """Describe a sample edit application without changing files."""
    del workspace
    return {
        "applied": False,
        "paths": [change.path for change in editset.changes],
        "message": "Stub only; no files were changed.",
    }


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
    """Return a fixed sample edit response without calling an LLM."""
    del prompt
    return EditSet(
        changes=[
            FileChange(
                path="pom.xml",
                new_content="<!-- sample replacement -->",
                reason="Demonstrates the shared edit contract.",
            )
        ],
        summary="Sample edit set from the local stub.",
    )


def build_context(
    workspace: str | Path,
    scan: Mapping[str, object],
    errors: Sequence[str],
) -> str:
    """Return a fixed sample prompt context without reading project files."""
    del workspace, scan, errors
    return "Sample project context (stub)."


def run_migration(project: str, approach: Approach, run_no: int) -> dict[str, object]:
    """Return a predictable placeholder run result without migrating code."""
    return {
        "project": project,
        "approach": approach,
        "run_no": run_no,
        "success": False,
        "status": "stub",
    }
