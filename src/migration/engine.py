"""LLM-only Java 8 to Java 17 migration workflow (Approach A1)."""

from __future__ import annotations

import hashlib
import os
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Mapping

from src.schemas import EditSet


DEFAULT_MAX_ATTEMPTS = 4  # initial proposal plus three repair proposals
DEFAULT_MAVEN_TIMEOUT = 600
_IGNORED_DIRS = frozenset({".git", ".hg", ".svn", "target", "build", "dist", "out", "bin"})


def run_migration(project: str, approach: str, run_no: int) -> dict[str, object]:
    """Run A1 using the existing public component contracts.

    All component imports are intentionally resolved through ``src.contracts``
    at call time. This keeps A1 mockable and makes the shared interfaces used by
    later approaches explicit.
    """
    started = time.monotonic()
    result: dict[str, object] = {
        "project": project,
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
        "duration_seconds": 0.0,
        "error": None,
    }
    history: list[dict[str, object]] = result["attempt_history"]  # type: ignore[assignment]
    changed_files: list[str] = result["changed_files"]  # type: ignore[assignment]

    def finish(status: str, message: str | None = None) -> dict[str, object]:
        result["status"] = status
        result["error"] = message
        result["duration_seconds"] = round(time.monotonic() - started, 6)
        return result

    if approach != "A1":
        return finish("unsupported_approach", f"Only approach A1 is implemented; received {approach!r}.")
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
            f"Maven is running Java {version}; A1 requires Maven to run on Java 17.",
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

        prompt = _migration_prompt(context, attempt_number, max_attempts, previous_errors)
        result["attempts"] = attempt_number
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
        }
        history.append(record)

        try:
            proposal = contracts.ask(prompt)
            if isinstance(proposal, EditSet):
                editset = proposal
            else:
                editset = EditSet.model_validate(proposal)
        except Exception as error:
            record.update(status="llm_error", error=_safe_exception(error))
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("llm_error", _safe_exception(error))

        record["summary"] = editset.summary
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

        try:
            maven_result = contracts.run_maven(workspace, "clean test", timeout=DEFAULT_MAVEN_TIMEOUT)
        except Exception as error:
            record.update(status="maven_error", error=_safe_exception(error))
            record["duration_seconds"] = round(time.monotonic() - attempt_started, 6)
            return finish("maven_error", _safe_exception(error))
        result["validation_attempts"] = int(result["validation_attempts"]) + 1
        result["final_maven_result"] = dict(maven_result) if isinstance(maven_result, Mapping) else maven_result
        record["maven_result"] = dict(maven_result) if isinstance(maven_result, Mapping) else maven_result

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


def _migration_prompt(context: str, attempt: int, max_attempts: int, errors: list[str]) -> str:
    if attempt == 1:
        phase = "Initial migration proposal"
        repair = "No prior validation errors are available."
    else:
        phase = "Repair proposal"
        repair = "Previous Maven diagnostics:\n" + ("\n".join(f"- {line}" for line in errors) or "- No diagnostics captured.")
    return f"""You are migrating an existing Java Maven project from Java 8 to Java 17.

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
- Return only a valid EditSet matching the required schema: {{"changes":[{{"path":"relative/path","new_content":"complete content","reason":"..."}}],"summary":"..."}}.
- Do not claim the migration succeeded; Maven validation determines success.

{repair}

Project context:
<project_context>
{context}
</project_context>
"""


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
