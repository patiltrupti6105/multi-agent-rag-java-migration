"""Safe subprocess-based Maven execution for a project workspace."""

from __future__ import annotations

import re
import os
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


ALLOWED_GOALS = frozenset(
    {"clean", "compile", "test-compile", "test", "package", "verify"}
)
_TEST_SUMMARY = re.compile(
    r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)(?:,\s*Skipped:\s*(\d+))?"
)
_JAVA_VERSION = re.compile(r"(?im)^Java version:\s*([0-9]+(?:\.[0-9]+)*(?:_[0-9]+)?)(?:\s*,\s*vendor:\s*([^,\r\n]+))?")
_MAX_ERROR_LINES = 40
_IGNORED_REPORT_WALK_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", ".maven-repository", ".idea", ".vscode",
        ".gradle", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
        ".nox", "node_modules", "__pycache__", ".venv", "venv", "build",
        "dist", "out", "bin", "coverage",
    }
)


def run_maven(workspace: str | Path, goal: str, timeout: int = 600) -> dict[str, Any]:
    """Execute one or more supported Maven lifecycle goals in ``workspace``.

    Maven's local artifact repository is kept under the workspace so this
    runner does not populate a machine-wide ``~/.m2`` cache. The process is
    launched with an argument vector and without a shell.
    """
    try:
        workspace_path = Path(workspace).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as error:
        return _result_error([], f"Invalid workspace path {workspace!r}: {error}")

    try:
        if not workspace_path.is_dir():
            return _result_error([], f"Workspace is not a directory: {workspace_path}")
    except OSError as error:
        return _result_error([], f"Cannot access workspace {workspace_path}: {error}")

    goals = goal.split() if isinstance(goal, str) else []
    if not goals or any(item not in ALLOWED_GOALS for item in goals):
        return _result_error(
            [],
            f"Unsupported Maven goal(s) {goal!r}; allowed goals are: {', '.join(sorted(ALLOWED_GOALS))}",
        )
    try:
        if timeout <= 0:
            return _result_error([], "Maven timeout must be greater than zero")
    except TypeError:
        return _result_error([], "Maven timeout must be a positive number")

    maven = shutil.which("mvn")
    if maven is None:
        command = ["mvn", "--batch-mode", f"-Dmaven.repo.local={workspace_path / '.maven-repository'}", *goals]
        return _result_error(command, "Maven executable 'mvn' was not found on PATH")

    command = [
        maven,
        "--batch-mode",
        f"-Dmaven.repo.local={workspace_path / '.maven-repository'}",
        *goals,
    ]
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command,
            cwd=workspace_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        duration = max(0.0, time.monotonic() - started)
        return _result_error(
            command,
            f"Could not start Maven command {command[0]!r}: {error}",
            duration_seconds=duration,
        )

    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            process.terminate()
        except OSError:
            # The process may have exited between the timeout and termination.
            pass
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass
            stdout, stderr = process.communicate()

    duration = max(0.0, time.monotonic() - started)
    stdout = _as_text(stdout)
    stderr = _as_text(stderr)
    exit_code = process.returncode
    maven_status = "timeout" if timed_out else ("success" if exit_code == 0 else "failure")
    errors = _diagnostic_errors(stdout, stderr)
    if timed_out:
        errors.insert(0, f"Maven command timed out after {timeout} seconds")
    elif exit_code != 0 and not errors:
        errors.append(f"Maven exited with code {exit_code}")

    test_counts = _reported_test_counts(
        workspace_path,
        stdout + "\n" + stderr,
        inspect_surefire=any(item in {"test", "package", "verify"} for item in goals),
    )
    tests_run = test_counts["tests_run"]
    failures = test_counts["tests_failed"]
    test_errors = test_counts["tests_errored"]
    skipped = test_counts["tests_skipped"]
    failed = failures + test_errors
    report_warnings = test_counts["test_report_warnings"]
    if exit_code == 0 and failed:
        source_name = "Surefire reports" if test_counts["test_counts_source"].startswith("surefire_xml") else "Maven output"
        report_warnings.append(f"Maven exited successfully although {source_name} recorded failed or errored tests")
    status = "failure" if maven_status == "success" and failed else maven_status
    return {
        "ok": status == "success",
        "maven_status": maven_status,
        "errors": errors,
        "tests_run": tests_run,
        "tests_failed": failures,
        "tests_errored": test_errors,
        "tests_skipped": skipped,
        "failed": failed,
        "test_counts_source": test_counts["test_counts_source"],
        "test_report_warnings": report_warnings,
        "log": _combined_log(stdout, stderr),
        "command": command,
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "duration_seconds": duration,
        "status": status,
    }


def inspect_maven_runtime(
    workspace: str | Path, timeout: int = 15
) -> dict[str, Any]:
    """Inspect the Java runtime reported by the PATH-resolved Maven launcher.

    The Maven executable is resolved in the same way as ``run_maven`` and is
    invoked without a shell. A successful result means Maven itself reported a
    parseable Java version; ``compatible_java17`` is true only for JDK 17.
    """
    try:
        workspace_path = Path(workspace).expanduser().resolve(strict=True)
        if not workspace_path.is_dir():
            return _runtime_error("invalid_workspace", "Workspace is not a directory")
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        return _runtime_error("invalid_workspace", f"Invalid workspace path: {error}")
    if timeout <= 0:
        return _runtime_error("invalid_timeout", "Maven runtime timeout must be greater than zero")

    maven = shutil.which("mvn")
    if maven is None:
        return _runtime_error("maven_unavailable", "Maven executable 'mvn' was not found on PATH")

    command = [maven, "-version"]
    try:
        process = subprocess.Popen(
            command,
            cwd=workspace_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return _runtime_error("runtime_verification_failed", f"Could not start Maven runtime check: {error}", command)

    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            process.terminate()
        except OSError:
            pass
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass
            stdout, stderr = process.communicate()
        return _runtime_error(
            "runtime_verification_timeout",
            f"Maven runtime check exceeded {timeout} seconds",
            command,
            stdout=_as_text(stdout),
            stderr=_as_text(stderr),
            exit_code=process.returncode,
        )

    stdout = _as_text(stdout)
    stderr = _as_text(stderr)
    output = f"{stdout}\n{stderr}"
    match = _JAVA_VERSION.search(output)
    if match is None:
        lowered = output.lower()
        if any(message in lowered for message in ("java not found", "no java", "java_home", "unable to locate a java")):
            status = "java_unavailable"
            message = "Maven could not report its Java runtime; Java may be missing or JAVA_HOME may be invalid"
        else:
            status = "runtime_unparseable"
            message = "Maven -version output did not contain a parseable Java version"
        return _runtime_error(status, message, command, stdout=stdout, stderr=stderr, exit_code=process.returncode)

    version = match.group(1)
    parts = version.split(".")
    try:
        major = int(parts[1]) if parts[0] == "1" and len(parts) > 1 else int(parts[0])
    except (TypeError, ValueError):
        return _runtime_error(
            "runtime_unparseable",
            "Maven reported an invalid Java version",
            command,
            stdout=stdout,
            stderr=stderr,
            exit_code=process.returncode,
        )
    vendor = match.group(2).strip() if match.group(2) else None
    return {
        "status": "success" if process.returncode == 0 else "runtime_verification_failed",
        "java_version": version,
        "java_major": major,
        "vendor": vendor,
        "compatible_java17": process.returncode == 0 and major == 17,
        "command": command,
        "exit_code": process.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "error": None if process.returncode == 0 else f"Maven -version exited with code {process.returncode}",
    }


def _runtime_error(
    status: str,
    message: str,
    command: list[str] | None = None,
    *,
    stdout: str = "",
    stderr: str = "",
    exit_code: int | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "java_version": None,
        "java_major": None,
        "vendor": None,
        "compatible_java17": False,
        "command": command or [],
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "error": message,
    }


def _result_error(
    command: list[str], message: str, *, duration_seconds: float = 0.0
) -> dict[str, Any]:
    return {
        "ok": False,
        "maven_status": "error",
        "errors": [message],
        "tests_run": 0,
        "tests_failed": 0,
        "tests_errored": 0,
        "tests_skipped": 0,
        "failed": 0,
        "test_counts_source": "none",
        "test_report_warnings": [],
        "log": message,
        "command": command,
        "exit_code": None,
        "stdout": "",
        "stderr": message,
        "duration_seconds": duration_seconds,
        "status": "error",
    }


def _diagnostic_errors(stdout: str, stderr: str) -> list[str]:
    lines = (stdout + "\n" + stderr).splitlines()
    errors = [line for line in lines if "[ERROR]" in line]
    if errors:
        return errors[:_MAX_ERROR_LINES]
    return [line for line in stderr.splitlines() if line.strip()][-_MAX_ERROR_LINES:]


def _reported_test_counts(
    workspace: Path, output: str, *, inspect_surefire: bool = True
) -> dict[str, Any]:
    """Prefer Surefire XML counts; fall back to the final Maven summary line."""
    if inspect_surefire:
        report_paths, warnings = _surefire_report_paths(workspace)
    else:
        report_paths, warnings = [], ["Surefire reports were not inspected because this Maven goal does not run tests"]
    totals = {"tests_run": 0, "tests_failed": 0, "tests_errored": 0, "tests_skipped": 0}
    valid_reports = 0
    partial_reports = False
    for report_path in report_paths:
        try:
            report = ET.parse(report_path).getroot()
        except (ET.ParseError, OSError) as error:
            warnings.append(f"{_relative_report_path(workspace, report_path)}: malformed/unreadable Surefire XML ({type(error).__name__})")
            partial_reports = True
            continue
        counts, report_warnings = _surefire_report_counts(report)
        if counts is None:
            warnings.extend(f"{_relative_report_path(workspace, report_path)}: {warning}" for warning in report_warnings)
            partial_reports = True
            continue
        valid_reports += 1
        partial_reports |= bool(report_warnings)
        warnings.extend(f"{_relative_report_path(workspace, report_path)}: {warning}" for warning in report_warnings)
        for key, value in counts.items():
            totals[key] += value

    if valid_reports:
        return {
            **totals,
            "test_counts_source": "surefire_xml_partial" if partial_reports else "surefire_xml",
            "test_report_warnings": warnings,
        }

    if report_paths:
        warnings.append("No usable Surefire XML report was available; Maven output fallback used")
    else:
        warnings.append("Surefire XML reports unavailable; Maven output fallback used")
    matches = list(_TEST_SUMMARY.finditer(output))
    if matches:
        latest = matches[-1]
        tests, failures, errors, skipped = latest.groups()
        warnings.append(
            "Console fallback uses the last Maven summary line and may not represent aggregate multi-module counts"
        )
        if len(matches) > 1:
            warnings.append(
                f"Found {len(matches)} Maven test-summary lines; used the final line instead of summing repeated summaries"
            )
        return {
            "tests_run": int(tests),
            "tests_failed": int(failures),
            "tests_errored": int(errors),
            "tests_skipped": int(skipped or 0),
            "test_counts_source": "maven_output_fallback",
            "test_report_warnings": warnings,
        }
    return {
        **totals,
        "test_counts_source": "none",
        "test_report_warnings": warnings,
    }


def _surefire_report_paths(workspace: Path) -> tuple[list[Path], list[str]]:
    reports: list[Path] = []
    warnings: list[str] = []

    def walk_error(error: OSError) -> None:
        warnings.append(f"Could not inspect report directory {error.filename or workspace}: {error.strerror or error}")

    for directory, subdirectories, _ in os.walk(workspace, topdown=True, onerror=walk_error, followlinks=False):
        current = Path(directory)
        kept: list[str] = []
        for name in sorted(subdirectories):
            if name in _IGNORED_REPORT_WALK_DIRS:
                continue
            if name == "target":
                target = current / name
                report_dir = target / "surefire-reports"
                try:
                    if not target.is_symlink() and report_dir.is_dir():
                        resolved_report_dir = report_dir.resolve(strict=True)
                        resolved_report_dir.relative_to(workspace)
                        for report_path in sorted(report_dir.glob("TEST-*.xml")):
                            if report_path.is_file() and not report_path.is_symlink():
                                reports.append(report_path)
                            else:
                                warnings.append(f"{_relative_report_path(workspace, report_path)}: non-regular Surefire report excluded")
                except (OSError, RuntimeError, ValueError) as error:
                    warnings.append(f"Could not safely read {report_dir}: {type(error).__name__}")
                continue
            if (current / name).is_symlink():
                continue
            kept.append(name)
        subdirectories[:] = kept
    return reports, warnings


def _surefire_report_counts(root: ET.Element) -> tuple[dict[str, int] | None, list[str]]:
    warnings: list[str] = []
    root_name = root.tag.rsplit("}", 1)[-1]
    if root_name not in {"testsuite", "testsuites"}:
        return None, [f"unexpected XML root element {root_name!r}"]

    testcase_count = sum(1 for element in root.iter() if element.tag.rsplit("}", 1)[-1] == "testcase")
    event_counts = {
        "tests_failed": sum(1 for element in root.iter() if element.tag.rsplit("}", 1)[-1] == "failure"),
        "tests_errored": sum(1 for element in root.iter() if element.tag.rsplit("}", 1)[-1] == "error"),
        "tests_skipped": sum(1 for element in root.iter() if element.tag.rsplit("}", 1)[-1] == "skipped"),
    }
    attributes = {
        "tests_run": "tests",
        "tests_failed": "failures",
        "tests_errored": "errors",
        "tests_skipped": "skipped",
    }
    counts: dict[str, int] = {}
    for key, attribute in attributes.items():
        raw_value = root.attrib.get(attribute)
        if raw_value is not None:
            try:
                count = int(raw_value)
                if count < 0:
                    raise ValueError("negative count")
                counts[key] = count
                continue
            except ValueError:
                warnings.append(f"invalid {attribute} count; derived from testcase elements")
        else:
            warnings.append(f"missing {attribute} count; derived from testcase elements")
        counts[key] = testcase_count if key == "tests_run" else event_counts[key]

    if not root.attrib and testcase_count == 0:
        return None, ["incomplete Surefire XML report has no counts or testcase elements"]
    return counts, warnings


def _relative_report_path(workspace: Path, report_path: Path) -> str:
    try:
        return report_path.relative_to(workspace).as_posix()
    except ValueError:
        return "[unsafe report path]"


def _combined_log(stdout: str, stderr: str) -> str:
    if stdout and stderr:
        return f"{stdout.rstrip()}\n[stderr]\n{stderr}"
    return stdout or stderr


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


__all__ = ["ALLOWED_GOALS", "inspect_maven_runtime", "run_maven"]
