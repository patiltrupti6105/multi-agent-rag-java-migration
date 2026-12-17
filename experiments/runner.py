"""Recoverable orchestration for comparable A1/A2/A3 migration runs.

This module defines infrastructure only. Calling ``run_experiment`` executes
the selected approaches; importing it or loading a configuration does not.
Each approach remains responsible for creating its own isolated workspace.
"""

from __future__ import annotations

import argparse
import csv
import errno
import hashlib
import importlib
import json
import os
import platform
import re
import socket
import statistics
import subprocess
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.migration import engine
from src.llm.errors import GeminiDailyQuotaExceeded
from src.rag.retriever import Retriever


APPROACHES = ("A1", "A2", "A3")
NORMALIZED_COLUMNS = (
    "experiment_id", "project_id", "project_path", "repository_url", "commit",
    "approach", "run_no", "gemini_model", "status", "success", "started_at",
    "ended_at", "duration_seconds", "llm_call_count", "prompt_tokens",
    "completion_tokens", "total_tokens", "maven_execution_seconds", "attempts",
    "validation_attempts", "changed_files", "validation_status", "error",
    "retrieval_backend", "retrieval_count", "retrieved_item_count",
    "included_item_count", "analyzer_calls", "planner_calls", "migrator_calls",
    "diagnoser_calls",
)
SUMMARY_COLUMNS = (
    "experiment_id", "approach", "planned_runs", "completed_runs", "success_count",
    "success_rate", "mean_execution_seconds", "median_execution_seconds",
    "execution_seconds_n", "execution_seconds_missing", "mean_prompt_tokens",
    "prompt_tokens_n", "prompt_tokens_missing", "mean_completion_tokens",
    "completion_tokens_n", "completion_tokens_missing", "mean_total_tokens",
    "total_tokens_n", "total_tokens_missing", "mean_llm_call_count", "llm_call_count_n",
    "llm_call_count_missing", "mean_maven_execution_seconds", "maven_time_n",
    "maven_time_missing", "mean_migration_attempts", "migration_attempts_n",
    "migration_attempts_missing", "failure_categories",
)
_SECRET_URL = re.compile(r"(?P<scheme>https?://)[^/@\s]+@", re.IGNORECASE)


@dataclass(frozen=True)
class ProjectSpec:
    """Local project checkout and optional pinned repository metadata."""

    project_id: str
    path: Path
    repository_url: str | None = None
    commit: str | None = None

    def __post_init__(self) -> None:
        if not self.project_id.strip():
            raise ValueError("project_id must not be empty")
        resolved = Path(self.path).expanduser().resolve(strict=True)
        if not resolved.is_dir():
            raise ValueError(f"Project path is not a directory: {resolved}")
        object.__setattr__(self, "path", resolved)
        object.__setattr__(self, "repository_url", _sanitize_repository_url(self.repository_url))


@dataclass(frozen=True)
class ExperimentConfig:
    """Immutable, serializable configuration for a comparative experiment."""

    projects: tuple[ProjectSpec, ...]
    approaches: tuple[str, ...] = APPROACHES
    repetitions: int = 1
    first_run_no: int = 1
    output_root: Path = Path("results")
    experiment_id: str | None = None
    knowledge_token_budget: int = engine.DEFAULT_KNOWLEDGE_TOKEN_BUDGET
    gemini_model: str | None = None
    max_migration_attempts: int = engine.DEFAULT_MAX_ATTEMPTS
    extra_configuration: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        approaches = tuple(self.approaches)
        projects = tuple(
            project if isinstance(project, ProjectSpec)
            else _project_from_row(project, Path.cwd())
            for project in self.projects
        )
        if not approaches or any(approach not in APPROACHES for approach in approaches):
            raise ValueError(f"approaches must be selected from {APPROACHES}")
        if len(set(approaches)) != len(approaches):
            raise ValueError("approaches must not contain duplicates")
        if self.repetitions < 1 or self.first_run_no < 1:
            raise ValueError("repetitions and first_run_no must be positive integers")
        if self.knowledge_token_budget < 1 or self.max_migration_attempts < 1:
            raise ValueError("knowledge_token_budget and max_migration_attempts must be positive")
        if not projects:
            raise ValueError("at least one local project is required")
        ids = [project.project_id for project in projects]
        if len(ids) != len(set(ids)):
            raise ValueError("project_id values must be unique")
        if self.experiment_id is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", self.experiment_id):
            raise ValueError("experiment_id must be 1-100 safe filename characters")
        object.__setattr__(self, "approaches", approaches)
        object.__setattr__(self, "projects", projects)
        object.__setattr__(self, "output_root", Path(self.output_root))
        object.__setattr__(self, "extra_configuration", _redact_configuration(dict(self.extra_configuration)))


def load_project_manifest(path: str | Path) -> tuple[ProjectSpec, ...]:
    """Load a CSV or JSON manifest containing local checkout paths.

    Supported path columns are ``path``, ``project_dir`` and ``local_path``.
    Existing screening columns such as ``repo`` and ``base_commit`` are
    interpreted as repository metadata only; they do not trigger a clone.
    """
    manifest = Path(path).expanduser().resolve(strict=True)
    if manifest.suffix.casefold() == ".json":
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        rows = payload.get("projects", payload) if isinstance(payload, Mapping) else payload
        if not isinstance(rows, list):
            raise ValueError("JSON project manifest must be a list or contain a projects list")
    else:
        with manifest.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    projects = tuple(_project_from_row(row, manifest.parent) for row in rows)
    if not projects:
        raise ValueError(f"Project manifest contains no local projects: {manifest}")
    return projects


def load_experiment_config(path: str | Path) -> ExperimentConfig:
    """Read the JSON experiment config; relative paths resolve beside the file."""
    config_path = Path(path).expanduser().resolve(strict=True)
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("Experiment configuration must be a JSON object")
    base = config_path.parent
    inline = payload.get("projects")
    manifest_value = payload.get("project_manifest")
    if inline is not None and manifest_value is not None:
        raise ValueError("Specify projects or project_manifest, not both")
    if manifest_value is not None:
        projects = load_project_manifest(_resolve(base, manifest_value))
    elif isinstance(inline, list):
        projects = tuple(_project_from_row(row, base) for row in inline)
    else:
        raise ValueError("Experiment config requires projects or project_manifest")
    known = {
        "experiment_id", "project_manifest", "projects", "approaches", "repetitions",
        "first_run_no", "output_root", "knowledge_token_budget", "gemini_model",
        "max_migration_attempts",
    }
    return ExperimentConfig(
        projects=projects,
        approaches=tuple(payload.get("approaches", APPROACHES)),
        repetitions=int(payload.get("repetitions", 1)),
        first_run_no=int(payload.get("first_run_no", 1)),
        output_root=_resolve(base, payload.get("output_root", "../results")),
        experiment_id=payload.get("experiment_id"),
        knowledge_token_budget=int(payload.get("knowledge_token_budget", engine.DEFAULT_KNOWLEDGE_TOKEN_BUDGET)),
        gemini_model=payload.get("gemini_model"),
        max_migration_attempts=int(payload.get("max_migration_attempts", engine.DEFAULT_MAX_ATTEMPTS)),
        extra_configuration={key: value for key, value in payload.items() if key not in known},
    )


def run_experiment(config: ExperimentConfig, *, retriever: Retriever | None = None) -> dict[str, object]:
    """Run each selected project/approach/repetition with recoverable records."""
    if any(approach in {"A2", "A3"} for approach in config.approaches) and retriever is None:
        from src.rag.chroma_retriever import ChromaRetriever

        retriever = ChromaRetriever()
        retriever.validate_ready()

    experiment_id = config.experiment_id or _default_experiment_id(config)
    output_dir = config.output_root.expanduser().resolve() / experiment_id
    output_dir, metadata = _open_experiment(config, experiment_id, output_dir)
    with _experiment_lock(output_dir):
        raw_path = output_dir / "raw_results.jsonl"
        checkpoint_path = output_dir / "checkpoint.json"
        raw_records = _read_raw_records(raw_path)
        raw_by_key = {_run_key(record): record for record in raw_records}
        checkpoint = _read_checkpoint(checkpoint_path)
        recovered_count = 0
        retried_count = 0

        # Recover the append-before-checkpoint crash window without duplicating JSONL.
        for key, record in raw_by_key.items():
            entry = checkpoint.get(key)
            if not isinstance(entry, Mapping) or entry.get("state") != "completed":
                checkpoint[key] = {"state": "completed", "updated_at": _utc_now(), "record": record}
        for key, entry in list(checkpoint.items()):
            if key in raw_by_key or not isinstance(entry, Mapping) or entry.get("state") != "completed":
                continue
            completed_record = entry.get("record")
            if isinstance(completed_record, Mapping):
                restored = dict(completed_record)
                _append_raw_record(raw_path, raw_records, restored)
                raw_records.append(restored)
                raw_by_key[key] = restored
                recovered_count += 1
        _write_checkpoint(checkpoint_path, checkpoint)

        expected = list(_planned_runs(config, experiment_id))
        for project, approach, run_no, run_key in expected:
            if run_key in raw_by_key:
                continue
            existing = checkpoint.get(run_key)
            if isinstance(existing, Mapping) and existing.get("state") == "running":
                # An interrupted execution is retried as a fresh approach call;
                # each approach allocates a new disposable workspace.
                retried_count += 1
            checkpoint[run_key] = {"state": "running", "updated_at": _utc_now()}
            _write_checkpoint(checkpoint_path, checkpoint)
            try:
                record = _execute_one(
                    config,
                    project,
                    approach,
                    run_no,
                    run_key,
                    experiment_id,
                    metadata,
                    retriever,
                )
            except GeminiDailyQuotaExceeded as error:
                checkpoint[run_key] = {
                    "state": "pending",
                    "updated_at": _utc_now(),
                    "pause_reason": _safe_error(error),
                }
                _write_checkpoint(checkpoint_path, checkpoint)
                _write_tables(output_dir, experiment_id, config, raw_records)
                return {
                    "status": "paused_quota",
                    "experiment_id": experiment_id,
                    "output_dir": str(output_dir),
                    "planned_runs": len(expected),
                    "completed_runs": len(raw_by_key),
                    "paused_run": {
                        "project_id": project.project_id,
                        "approach": approach,
                        "run_no": run_no,
                    },
                    "message": "Daily Gemini quota exhausted. Re-run the same command after quota reset to resume.",
                }
            if _is_transient_provider_failure(record):
                _append_transient_attempt(output_dir / "transient_attempts.jsonl", record)
                checkpoint[run_key] = {
                    "state": "pending",
                    "updated_at": _utc_now(),
                    "pause_reason": _safe_error(RuntimeError(str((record.get("run_result") or {}).get("error") or "Transient provider/network error"))),
                }
                _write_checkpoint(checkpoint_path, checkpoint)
                _write_tables(output_dir, experiment_id, config, raw_records)
                return {
                    "status": "paused_transient_failure",
                    "experiment_id": experiment_id,
                    "output_dir": str(output_dir),
                    "planned_runs": len(expected),
                    "completed_runs": len(raw_by_key),
                    "paused_run": {
                        "project_id": project.project_id,
                        "approach": approach,
                        "run_no": run_no,
                    },
                    "message": "A temporary Gemini/network failure was saved to transient_attempts.jsonl. Fix connectivity or switch to a project with available quota, then rerun the same config.",
                }
            # A terminal failure is still a complete experiment record. Only a
            # killed/interrupted process remains in the running checkpoint state.
            _append_raw_record(raw_path, raw_records, record)
            raw_records.append(record)
            raw_by_key[run_key] = record
            checkpoint[run_key] = {"state": "completed", "updated_at": _utc_now(), "record": record}
            _write_checkpoint(checkpoint_path, checkpoint)

        _write_tables(output_dir, experiment_id, config, raw_records)
        return {
            "experiment_id": experiment_id,
            "output_dir": str(output_dir),
            "planned_runs": len(expected),
            "completed_runs": sum(1 for _, _, _, key in expected if key in raw_by_key),
            "recovered_runs": recovered_count + retried_count,
        }


def _execute_one(
    config: ExperimentConfig,
    project: ProjectSpec,
    approach: str,
    run_no: int,
    run_key: str,
    experiment_id: str,
    metadata: Mapping[str, object],
    retriever: Retriever | None,
) -> dict[str, object]:
    started_at = _utc_now()
    started_clock = time.monotonic()
    try:
        with _run_settings(config):
            if approach == "A1":
                from src import contracts

                result = contracts.run_migration(str(project.path), "A1", run_no)
            elif approach == "A2":
                from src.approaches.single_rag import run_single_rag_migration

                result = run_single_rag_migration(
                    str(project.path), run_no, retriever,  # type: ignore[arg-type]
                    knowledge_token_budget=config.knowledge_token_budget,
                )
            else:
                from src.approaches.multi_rag import run_multi_rag_migration

                result = run_multi_rag_migration(
                    str(project.path), run_no, retriever,
                    knowledge_token_budget=config.knowledge_token_budget,
                )
        if not isinstance(result, Mapping):
            raise TypeError(f"{approach} returned a non-mapping run result")
        run_result = dict(result)
    except GeminiDailyQuotaExceeded:
        raise
    except Exception as error:
        ended_at = _utc_now()
        run_result = {
            "project": str(project.path), "project_id": project.project_id,
            "approach": approach, "run_no": run_no,
            "success": False, "status": "runner_exception",
            "started_at": started_at, "ended_at": ended_at,
            "duration_seconds": round(time.monotonic() - started_clock, 6), "llm_call_count": None,
            "prompt_tokens": None, "completion_tokens": None, "total_tokens": None,
            "maven_execution_seconds": None, "attempts": None,
            "validation_attempts": None, "changed_files": [],
            "validation_status": "not_run", "error": _safe_error(error),
        }

    # A partial/malformed result is terminal failure, never a successful row.
    if not run_result.get("ended_at") or run_result.get("status") == "running":
        run_result.update(
            success=False,
            status="incomplete_result",
            error=run_result.get("error") or "Approach returned without a terminal end timestamp.",
        )
        run_result.setdefault("ended_at", _utc_now())
    maven_result = run_result.get("final_maven_result")
    passed_migration_gates = (
        isinstance(maven_result, Mapping)
        and maven_result.get("ok") is True
        and run_result.get("java17_validation") is True
    )
    valid_success = (
        run_result.get("success") is True
        and run_result.get("status") == "success"
        and bool(run_result.get("ended_at"))
        and passed_migration_gates
    )
    if run_result.get("status") == "success" and not valid_success:
        run_result["status"] = "inconsistent_result"
        run_result["error"] = run_result.get("error") or "Success result did not include terminal Java 17 Maven validation evidence."
    run_result["success"] = valid_success

    repository_url = project.repository_url
    commit = project.commit
    if not repository_url or not commit:
        inferred_url, inferred_commit = _git_metadata(project.path)
        repository_url = repository_url or inferred_url
        commit = commit or inferred_commit
    configuration = _configuration_record(config)
    return {
        "experiment_id": experiment_id,
        "run_key": run_key,
        "project_id": project.project_id,
        "project_path": str(project.path),
        "repository_url": repository_url,
        "commit": commit,
        "approach": approach,
        "run_no": run_no,
        "gemini_model": config.gemini_model or metadata.get("gemini_model"),
        "configuration": configuration,
        "environment": dict(metadata.get("environment", {})),
        "retrieval_backend": run_result.get("retrieval_backend") or _retriever_backend(approach, retriever),
        "run_result": run_result,
        "status": run_result.get("status"),
        "success": run_result["success"],
        "recorded_at": _utc_now(),
    }


def _open_experiment(
    config: ExperimentConfig,
    experiment_id: str,
    output_dir: Path,
) -> tuple[Path, dict[str, object]]:
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    config_record = _configuration_record(config)
    fingerprint = _fingerprint(config_record)
    manifest_path = output_dir / "experiment.json"
    if output_dir.exists():
        if not manifest_path.is_file():
            raise FileExistsError(f"Refusing to reuse existing output directory without experiment metadata: {output_dir}")
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        if previous.get("experiment_id") != experiment_id or previous.get("configuration_fingerprint") != fingerprint:
            raise FileExistsError(f"Experiment ID already exists with different configuration: {output_dir}")
        metadata = previous
    else:
        output_dir.mkdir()
        metadata = {
            "experiment_id": experiment_id,
            "created_at": _utc_now(),
            "configuration": config_record,
            "configuration_fingerprint": fingerprint,
            "gemini_model": config.gemini_model or _configured_model(),
            "environment": _environment_record(),
        }
        _atomic_json(manifest_path, metadata)
    return output_dir, metadata


def _configuration_record(config: ExperimentConfig) -> dict[str, object]:
    return {
        "approaches": list(config.approaches),
        "repetitions": config.repetitions,
        "first_run_no": config.first_run_no,
        "knowledge_token_budget": config.knowledge_token_budget,
        "max_migration_attempts": config.max_migration_attempts,
        "gemini_client_max_attempts": 5,
        "gemini_retry_delay_seconds": 1.0,
        "maven_goal": "clean test",
        "maven_timeout_seconds": engine.DEFAULT_MAVEN_TIMEOUT,
        "gemini_model": config.gemini_model or _configured_model(),
        "projects": [
            {
                "project_id": item.project_id,
                "path": str(item.path),
                "repository_url": item.repository_url,
                "commit": item.commit,
            }
            for item in config.projects
        ],
        "extra": _redact_configuration(dict(config.extra_configuration)),
    }


def _environment_record() -> dict[str, object]:
    packages: dict[str, str | None] = {}
    for package in ("pydantic", "langchain-google-genai", "langgraph", "python-dotenv", "PyYAML"):
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = None
    return {
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "packages": packages,
        "runner_revision": _git_revision(Path(__file__).resolve().parents[1]),
    }


def _configured_model() -> str | None:
    # Loading the local .env here does not expose or persist API credentials.
    try:
        from dotenv import load_dotenv

        root = Path(__file__).resolve().parents[1]
        load_dotenv(root / ".env", override=False)
    except Exception:
        pass
    value = os.environ.get("LLM_MODEL", "").strip()
    return value or None


@contextmanager
def _run_settings(config: ExperimentConfig):
    """Apply recorded model/attempt settings only for this sequential run."""
    keys = {"A1_MAX_ATTEMPTS": str(config.max_migration_attempts)}
    if config.gemini_model:
        keys["LLM_MODEL"] = config.gemini_model
    previous = {key: os.environ.get(key) for key in keys}
    os.environ.update(keys)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _git_metadata(project_path: Path) -> tuple[str | None, str | None]:
    remote = _git_command(project_path, "remote", "get-url", "origin")
    commit = _git_command(project_path, "rev-parse", "HEAD")
    return _sanitize_repository_url(remote), commit


def _git_revision(repository: Path) -> str | None:
    return _git_command(repository, "rev-parse", "HEAD")


def _git_command(cwd: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=3, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = completed.stdout.strip()
    return value if completed.returncode == 0 and value else None


def _planned_runs(config: ExperimentConfig, experiment_id: str):
    for project in config.projects:
        for repetition in range(config.repetitions):
            run_no = config.first_run_no + repetition
            for approach in config.approaches:
                key = _make_run_key(experiment_id, project.project_id, approach, run_no)
                yield project, approach, run_no, key


def _make_run_key(experiment_id: str, project_id: str, approach: str, run_no: int) -> str:
    return json.dumps([experiment_id, project_id, approach, run_no], ensure_ascii=False, separators=(",", ":"))


def _run_key(record: Mapping[str, object]) -> str:
    explicit = record.get("run_key")
    if isinstance(explicit, str):
        return explicit
    return _make_run_key(
        str(record["experiment_id"]), str(record["project_id"]),
        str(record["approach"]), int(record["run_no"]),
    )


def _read_raw_records(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    raw = path.read_bytes()
    last_newline = raw.rfind(b"\n")
    if raw and last_newline != len(raw) - 1:
        # Discard only a torn final append; preserve all complete prior records.
        with path.open("r+b") as handle:
            handle.truncate(last_newline + 1)
            handle.flush()
            os.fsync(handle.fileno())
        raw = raw[: last_newline + 1]
    records: list[dict[str, object]] = []
    seen: set[str] = set()
    for line_no, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"Raw result line {line_no} is not a JSON object")
        key = _run_key(value)
        if key in seen:
            raise ValueError(f"Duplicate run record in raw JSONL: {key}")
        seen.add(key)
        records.append(value)
    return records


def _read_checkpoint(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Experiment checkpoint must contain a JSON object")
    return value


def _append_raw_record(path: Path, prior: Sequence[Mapping[str, object]], record: Mapping[str, object]) -> None:
    key = _run_key(record)
    if any(_run_key(existing) == key for existing in prior):
        return
    encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str) + "\n"
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())


def _write_checkpoint(path: Path, checkpoint: Mapping[str, object]) -> None:
    _atomic_json(path, dict(checkpoint))


def _atomic_json(path: Path, value: Mapping[str, object]) -> None:
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temp_path.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True, default=str)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _experiment_lock(output_dir: Path):
    """Exclusive process lock with stale same-host lock recovery."""
    class Lock:
        def __enter__(self):
            self.path = output_dir / ".runner.lock"
            payload = {"pid": os.getpid(), "host": socket.gethostname(), "created_at": _utc_now()}
            for _ in range(2):
                try:
                    descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                        json.dump(payload, handle)
                        handle.flush()
                        os.fsync(handle.fileno())
                    return self
                except FileExistsError:
                    if not _remove_stale_lock(self.path):
                        raise RuntimeError(f"Experiment is already running: {output_dir}")
            raise RuntimeError(f"Could not acquire experiment lock: {output_dir}")

        def __exit__(self, *_exc):
            self.path.unlink(missing_ok=True)

    return Lock()


def _remove_stale_lock(path: Path) -> bool:
    try:
        lock = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        # A partial lock write is reclaimed only after a grace period, avoiding
        # racing the owner while its small lock payload is being written.
        try:
            if datetime.now(timezone.utc).timestamp() - path.stat().st_mtime > 30:
                path.unlink(missing_ok=True)
                return True
        except OSError:
            pass
        return False
    if not isinstance(lock, Mapping):
        try:
            if datetime.now(timezone.utc).timestamp() - path.stat().st_mtime > 30:
                path.unlink(missing_ok=True)
                return True
        except OSError:
            pass
        return False
    if lock.get("host") != socket.gethostname():
        return False
    try:
        pid = int(lock["pid"])
    except (ValueError, KeyError, TypeError):
        path.unlink(missing_ok=True)
        return True
    if os.name == "nt":
        # Windows does not support the POSIX os.kill(pid, 0) existence probe;
        # it raises WinError 11 even for a valid PID. Query the process handle
        # instead and reclaim only when Windows confirms that the PID is gone.
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        open_process.restype = ctypes.c_void_p
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (ctypes.c_void_p,)
        close_handle.restype = ctypes.c_int
        handle = open_process(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            close_handle(handle)
            return False
        # ERROR_INVALID_PARAMETER means the PID does not exist. For access
        # denied or any other error, keep the lock to avoid racing a live run.
        if ctypes.get_last_error() != 87:
            return False
        path.unlink(missing_ok=True)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        path.unlink(missing_ok=True)
        return True
    except PermissionError:
        return False
    except OSError as error:
        if error.errno == errno.ESRCH:
            path.unlink(missing_ok=True)
            return True
        return False
    return False


def _write_tables(output_dir: Path, experiment_id: str, config: ExperimentConfig, records: Sequence[Mapping[str, object]]) -> None:
    normalized = [_normalize_record(record) for record in records]
    expected = len(config.projects) * config.repetitions
    _atomic_csv(output_dir / "normalized_results.csv", NORMALIZED_COLUMNS, normalized)
    summary_rows = _summaries(experiment_id, config.approaches, expected, normalized)
    _atomic_csv(output_dir / "summary_by_approach.csv", SUMMARY_COLUMNS, summary_rows)


def _normalize_record(record: Mapping[str, object]) -> dict[str, object]:
    result = record.get("run_result", {})
    if not isinstance(result, Mapping):
        result = {}
    retrieval = result.get("retrieval_history", [])
    retrieval_records = retrieval if isinstance(retrieval, list) else []
    retrieved_count = sum(len(item.get("retrieved_ids", [])) for item in retrieval_records if isinstance(item, Mapping))
    included_count = sum(len(item.get("included_knowledge_ids", [])) for item in retrieval_records if isinstance(item, Mapping))
    agents = result.get("agent_token_usage", {})
    if not isinstance(agents, Mapping):
        agents = {}
    row = {
        "experiment_id": record.get("experiment_id"),
        "project_id": record.get("project_id"),
        "project_path": record.get("project_path"),
        "repository_url": record.get("repository_url"),
        "commit": record.get("commit"),
        "approach": record.get("approach"),
        "run_no": record.get("run_no"),
        "gemini_model": record.get("gemini_model"),
        "status": result.get("status", record.get("status")),
        "success": result.get("success", record.get("success")),
        "started_at": result.get("started_at"),
        "ended_at": result.get("ended_at"),
        "duration_seconds": result.get("duration_seconds"),
        "llm_call_count": result.get("llm_call_count"),
        "prompt_tokens": result.get("prompt_tokens"),
        "completion_tokens": result.get("completion_tokens"),
        "total_tokens": result.get("total_tokens"),
        "maven_execution_seconds": result.get("maven_execution_seconds"),
        "attempts": result.get("attempts"),
        "validation_attempts": result.get("validation_attempts"),
        "changed_files": json.dumps(result.get("changed_files", []), ensure_ascii=False),
        "validation_status": result.get("validation_status"),
        "error": result.get("error"),
        "retrieval_backend": record.get("retrieval_backend"),
        "retrieval_count": len(retrieval_records),
        "retrieved_item_count": retrieved_count,
        "included_item_count": included_count,
    }
    for agent, key in (("Analyzer", "analyzer_calls"), ("Planner", "planner_calls"), ("Migrator", "migrator_calls"), ("Diagnoser", "diagnoser_calls")):
        row[key] = agents.get(agent, {}).get("llm_call_count", 0) if isinstance(agents.get(agent, {}), Mapping) else 0
    return row


def _summaries(experiment_id: str, approaches: Sequence[str], planned_runs: int, rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    output: list[dict[str, object]] = []
    for approach in approaches:
        selected = [row for row in rows if row.get("approach") == approach]
        success_count = sum(row.get("success") is True for row in selected)
        failures: dict[str, int] = {}
        for row in selected:
            if row.get("success") is not True:
                category = str(row.get("status") or "unknown")
                failures[category] = failures.get(category, 0) + 1
        values: dict[str, object] = {
            "experiment_id": experiment_id,
            "approach": approach,
            "planned_runs": planned_runs,
            "completed_runs": len(selected),
            "success_count": success_count,
            "success_rate": success_count / planned_runs if planned_runs else None,
            "failure_categories": json.dumps(failures, sort_keys=True),
        }
        for column, source, mean_column, count_prefix in (
            ("execution_seconds", "duration_seconds", "mean_execution_seconds", "execution_seconds"),
            ("prompt_tokens", "prompt_tokens", "mean_prompt_tokens", "prompt_tokens"),
            ("completion_tokens", "completion_tokens", "mean_completion_tokens", "completion_tokens"),
            ("total_tokens", "total_tokens", "mean_total_tokens", "total_tokens"),
            ("llm_call_count", "llm_call_count", "mean_llm_call_count", "llm_call_count"),
            ("maven_execution_seconds", "maven_execution_seconds", "mean_maven_execution_seconds", "maven_time"),
            ("migration_attempts", "attempts", "mean_migration_attempts", "migration_attempts"),
        ):
            observations = [row.get(source) for row in selected]
            known = [float(value) for value in observations if isinstance(value, (int, float)) and not isinstance(value, bool)]
            missing = planned_runs - len(known)
            # Publish an average only when every planned run has the metric.
            average = statistics.mean(known) if len(selected) == planned_runs and not missing else None
            values[mean_column] = average
            values[f"{count_prefix}_n"] = len(known)
            values[f"{count_prefix}_missing"] = missing
            if column == "execution_seconds":
                values["median_execution_seconds"] = statistics.median(known) if len(selected) == planned_runs and not missing else None
        output.append(values)
    return output


def _atomic_csv(path: Path, columns: Sequence[str], rows: Sequence[Mapping[str, object]]) -> None:
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temp_path.open("x", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({key: _csv_value(row.get(key)) for key in columns})
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _csv_value(value: object) -> object:
    return "" if value is None else value


def _project_from_row(row: object, base: Path) -> ProjectSpec:
    if isinstance(row, (str, Path)):
        path = _resolve(base, row)
        return ProjectSpec(path.name, path)
    if not isinstance(row, Mapping):
        raise ValueError("Each project manifest entry must be an object or path")
    path_value = row.get("path") or row.get("project_dir") or row.get("local_path")
    if not path_value:
        raise ValueError("Project manifest entry requires path, project_dir or local_path")
    path = _resolve(base, path_value)
    project_id = str(row.get("project_id") or row.get("id") or path.name)
    repository_url = row.get("repository_url") or row.get("repo_url") or row.get("repo")
    commit = row.get("commit") or row.get("base_commit")
    return ProjectSpec(project_id, path, str(repository_url) if repository_url else None, str(commit) if commit else None)


def _resolve(base: Path, value: object) -> Path:
    path = Path(str(value)).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def _sanitize_repository_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlsplit(value.strip())
    if parsed.scheme and parsed.netloc:
        host = parsed.netloc.rsplit("@", 1)[-1]
        query = urlencode([
            (key, "[REDACTED]" if re.search(r"(?i)(key|token|secret|password|credential)", key) else item)
            for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        ])
        return urlunsplit((parsed.scheme, host, parsed.path, query, parsed.fragment))
    return _SECRET_URL.sub(r"\g<scheme>[REDACTED]@", value.strip())


def _retriever_backend(approach: str, retriever: Retriever | None) -> str | None:
    if approach not in {"A2", "A3"} or retriever is None:
        return None
    return f"{type(retriever).__module__}.{type(retriever).__qualname__}"


def _redact_configuration(value: object, key: str = "") -> object:
    if re.search(r"(?i)(api.?key|access.?key|client.?secret|password|passwd|token|secret)", key):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {str(item_key): _redact_configuration(item_value, str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_configuration(item, key) for item in value]
    if isinstance(value, str):
        return _sanitize_repository_url(value)
    return value


def _fingerprint(value: Mapping[str, object]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _default_experiment_id(config: ExperimentConfig) -> str:
    """Give implicit configs a stable resume key; use an explicit ID for a new replicate set."""
    return f"exp-{_fingerprint(_configuration_record(config))[:24]}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_error(error: Exception) -> str:
    detail = str(error)
    detail = re.sub(r"(?i)(\b(?:api[_-]?key|access[_-]?key|client[_-]?secret|password|passwd|token|secret)\b\s*[:=]\s*)[^\s,;]+", r"\1[REDACTED]", detail)
    detail = _SECRET_URL.sub(r"\g<scheme>[REDACTED]@", detail)
    return f"{type(error).__name__}: {detail or 'operation failed'}"


def _is_transient_provider_failure(record: Mapping[str, object]) -> bool:
    """Identify provider/network failures that should pause for a later retry."""
    result = record.get("run_result")
    if not isinstance(result, Mapping):
        return False
    status = str(result.get("status") or "").casefold()
    if status not in {"llm_error", "agent_error", "runner_exception"}:
        return False
    error = str(result.get("error") or "").casefold()
    markers = (
        "503 unavailable",
        "service unavailable",
        "high demand",
        "getaddrinfo failed",
        "name or service not known",
        "temporary failure in name resolution",
        "connection reset",
        "connection aborted",
        "connection timed out",
        "timed out",
        "temporarily unavailable",
        "resource_exhausted",
        "too many requests",
        "rate limit",
        "429",
    )
    return any(marker in error for marker in markers)


def _append_transient_attempt(path: Path, record: Mapping[str, object]) -> None:
    result = record.get("run_result")
    result = result if isinstance(result, Mapping) else {}
    attempt = {
        "recorded_at": _utc_now(),
        "experiment_id": record.get("experiment_id"),
        "run_key": record.get("run_key"),
        "project_id": record.get("project_id"),
        "approach": record.get("approach"),
        "run_no": record.get("run_no"),
        "status": result.get("status"),
        "duration_seconds": result.get("duration_seconds"),
        "error": result.get("error"),
    }
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(attempt, ensure_ascii=False, sort_keys=True, default=str) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _load_retriever(specification: str):
    module_name, separator, attribute = specification.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError("Retriever must be specified as python.module:factory_or_object")
    value = getattr(importlib.import_module(module_name), attribute)
    return value() if isinstance(value, type) or callable(value) else value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a recoverable A1/A2/A3 comparative experiment")
    parser.add_argument("--config", required=True, help="Path to experiment JSON configuration")
    parser.add_argument(
        "--retriever",
        help="Optional custom retriever factory or object as python.module:attribute; "
        "A2/A3 use the built-in Chroma retriever by default",
    )
    args = parser.parse_args(argv)
    config = load_experiment_config(args.config)
    retriever = _load_retriever(args.retriever) if args.retriever else None
    summary = run_experiment(config, retriever=retriever)
    print(json.dumps(summary, indent=2))
    if summary.get("status") == "paused_quota":
        return 2
    if summary.get("status") == "paused_transient_failure":
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
