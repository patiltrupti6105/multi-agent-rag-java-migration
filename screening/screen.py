"""Screen supplied MigrationBench candidates with the local JDK 17 and Maven.

This command consumes the published dataset CSV; it does not select, invent,
or silently add repositories. It records only results from commands it runs.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

DATASET_COLUMNS = (
    "repo",
    "base_commit",
    "num_java_files",
    "num_loc",
    "num_pom_xml",
    "num_src_test_java_files",
    "num_test_cases",
    "license",
)
SCREENING_COLUMNS = (
    "jdk17_compile_status",
    "jdk17_test_status",
    "jdk17_build_seconds",
    "observed_pom_count",
    "screening_recommendation",
    "screening_error",
    "external_services_review",
    "manual_split",
)
TEST_SUMMARY = re.compile(
    r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)"
    r"(?:,\s*Skipped:\s*(\d+))?",
    re.IGNORECASE,
)
COMPILATION_ERROR = re.compile(r"COMPILATION ERROR|COMPILATION FAILURE", re.IGNORECASE)


@dataclass(frozen=True)
class CommandResult:
    """Captured command output and elapsed wall time."""

    returncode: int
    output: str
    seconds: float


class CommandTimeoutError(TimeoutError):
    """A timed-out command with the elapsed duration and partial output."""

    def __init__(self, message: str, *, seconds: float, output: str) -> None:
        super().__init__(message)
        self.seconds = seconds
        self.output = output


def _windows_command(command: Sequence[str]) -> Sequence[str]:
    """Wrap batch files through cmd.exe on Windows; leave other commands alone."""
    if os.name != "nt":
        return command
    if Path(command[0]).suffix.casefold() not in {".bat", ".cmd"}:
        return command
    shell = os.environ.get("COMSPEC", "cmd.exe")
    batch_command = f"call {subprocess.list2cmdline(list(command))}"
    return [shell, "/d", "/c", batch_command]


def run_command(
    command: Sequence[str], *, cwd: Path | None = None, timeout: int
) -> CommandResult:
    """Run a command while capturing combined output and elapsed time."""
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            _windows_command(command),
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = time.perf_counter() - started
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        partial_stderr = exc.stderr or ""
        if isinstance(partial_stderr, bytes):
            partial_stderr = partial_stderr.decode("utf-8", errors="replace")
        raise CommandTimeoutError(
            f"Command exceeded {timeout} seconds: {command[0]}",
            seconds=elapsed,
            output=f"{output}{partial_stderr}",
        ) from exc
    elapsed = time.perf_counter() - started
    return CommandResult(
        completed.returncode,
        f"{completed.stdout or ''}{completed.stderr or ''}",
        elapsed,
    )


def check_java17_maven() -> None:
    """Fail early unless both Java and Maven report a Java 17 runtime."""
    java = shutil.which("java")
    maven = shutil.which("mvn")
    if not java:
        raise RuntimeError("Java was not found on PATH. Install and select JDK 17 first.")
    if not maven:
        raise RuntimeError("Maven was not found on PATH. Install Maven 3.9 or newer first.")

    java_result = run_command([java, "-version"], timeout=20)
    java_text = java_result.output
    if java_result.returncode != 0 or not re.search(r'version\s+"(?:1\.)?17(?:[.+\-" ])', java_text):
        raise RuntimeError(f"Expected JDK 17 from java -version; got:\n{java_text.strip()}")

    maven_result = run_command([maven, "-version"], timeout=20)
    maven_text = maven_result.output
    maven_version_match = re.search(r"Apache Maven\s+(\d+)\.(\d+)(?:\.(\d+))?", maven_text)
    if not maven_version_match:
        raise RuntimeError(f"Could not determine Maven version from mvn -version:\n{maven_text.strip()}")
    maven_version = tuple(int(part or 0) for part in maven_version_match.groups())
    if maven_version < (3, 9, 0):
        raise RuntimeError(f"Maven 3.9 or newer is required; found {maven_version_match.group(0)}")
    if maven_result.returncode != 0 or not re.search(
        r"Java version:\s*(?:1\.)?17(?:[.,+\-\s]|$)", maven_text, re.IGNORECASE
    ):
        raise RuntimeError(
            "Maven must run under JDK 17. Check JAVA_HOME and mvn -version output:\n"
            f"{maven_text.strip()}"
        )


def repository_url(repo: str) -> str:
    """Convert a MigrationBench owner/name value to its HTTPS Git URL."""
    value = repo.strip()
    if value.startswith(("https://", "http://", "git@")):
        return value
    if not value or "/" not in value or any(ch.isspace() for ch in value):
        raise ValueError(f"Expected a repository URL or owner/name value, got {repo!r}")
    return f"https://github.com/{value}.git"


def parse_maven_output(output: str) -> tuple[str, str]:
    """Return compile and test status as pass, fail, or unknown."""
    summaries = [
        tuple(int(value or 0) for value in match.groups())
        for match in TEST_SUMMARY.finditer(output)
    ]
    if COMPILATION_ERROR.search(output):
        compile_status = "fail"
    elif summaries or "BUILD SUCCESS" in output:
        compile_status = "pass"
    else:
        compile_status = "unknown"

    if summaries:
        tests_run = sum(result[0] for result in summaries)
        failures_or_errors = sum(result[1] + result[2] for result in summaries)
        test_status = "pass" if tests_run > 0 and failures_or_errors == 0 else "fail"
    else:
        test_status = "unknown"
    return compile_status, test_status


def _pom_count(worktree: Path) -> int:
    """Count Maven POMs while excluding Git metadata."""
    return sum(1 for path in worktree.rglob("pom.xml") if ".git" not in path.parts)


def _recommendation(
    compile_status: str,
    test_status: str,
    build_seconds: float | None,
    pom_count: int | None,
    recorded_tests: int | None,
) -> str:
    """Apply the blueprint's mechanical filters without making the final split."""
    known_failure = (
        compile_status == "fail"
        or test_status == "fail"
        or (pom_count is not None and pom_count != 1)
        or (recorded_tests is not None and recorded_tests < 10)
        or (build_seconds is not None and build_seconds >= 300)
    )
    if known_failure:
        return "does_not_meet_automatic_filters"
    if (
        compile_status != "pass"
        or test_status != "pass"
        or pom_count is None
        or recorded_tests is None
        or build_seconds is None
    ):
        return "manual_review_incomplete_screen"
    return "passes_automatic_filters_review_external_services"


def screen_candidate(row: dict[str, str], *, timeout: int = 300) -> dict[str, str]:
    """Clone one dataset row at its pinned commit and run ``mvn -B test``."""
    repo = row.get("repo", "").strip()
    commit = row.get("base_commit", "").strip()
    if not repo or not commit:
        raise ValueError("Each dataset row must contain non-empty repo and base_commit fields")

    maven = shutil.which("mvn")
    if not maven:
        raise RuntimeError("Maven was not found on PATH")

    result = dict(row)
    result.update({column: "" for column in SCREENING_COLUMNS})
    result["jdk17_compile_status"] = "unknown"
    result["jdk17_test_status"] = "unknown"
    try:
        with tempfile.TemporaryDirectory(prefix="migrationbench-") as temp_dir:
            worktree = Path(temp_dir) / "candidate"
            cloned = run_command(
                ["git", "clone", "--quiet", repository_url(repo), str(worktree)],
                timeout=timeout,
            )
            if cloned.returncode != 0:
                raise RuntimeError(f"git clone failed: {cloned.output[-2000:].strip()}")

            checked_out = run_command(
                ["git", "-C", str(worktree), "checkout", "--quiet", "--detach", commit],
                timeout=timeout,
            )
            if checked_out.returncode != 0:
                raise RuntimeError(f"git checkout failed: {checked_out.output[-2000:].strip()}")

            result["observed_pom_count"] = str(_pom_count(worktree))
            try:
                build = run_command([maven, "-B", "test"], cwd=worktree, timeout=timeout)
            except CommandTimeoutError as exc:
                result["jdk17_build_seconds"] = f"{exc.seconds:.3f}"
                result["screening_error"] = (
                    f"{exc}\n{exc.output[-2000:]}".strip()
                )
            else:
                compile_status, test_status = parse_maven_output(build.output)
                result["jdk17_compile_status"] = compile_status
                result["jdk17_test_status"] = test_status
                result["jdk17_build_seconds"] = f"{build.seconds:.3f}"
                if build.returncode != 0:
                    result["screening_error"] = build.output[-2000:].strip()
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        result["screening_error"] = str(exc)

    pom_count_value = _int_or_none(result.get("observed_pom_count", ""))
    test_count_value = _int_or_none(result.get("num_test_cases", ""))
    duration_value = _float_or_none(result.get("jdk17_build_seconds", ""))
    result["screening_recommendation"] = _recommendation(
        result["jdk17_compile_status"],
        result["jdk17_test_status"],
        duration_value,
        pom_count_value,
        test_count_value,
    )
    return result


def _int_or_none(value: str | None) -> int | None:
    try:
        return int(value) if value is not None and value.strip() else None
    except ValueError:
        return None


def _float_or_none(value: str | None) -> float | None:
    try:
        return float(value) if value is not None and value.strip() else None
    except ValueError:
        return None


def screen_csv(input_csv: Path, output_csv: Path, *, limit: int | None = None) -> int:
    """Screen rows from an official dataset CSV and write an audit CSV."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")
    with input_csv.open("r", encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        headers = reader.fieldnames or []
        missing = [column for column in DATASET_COLUMNS if column not in headers]
        if missing:
            raise ValueError(f"Input CSV is missing MigrationBench columns: {', '.join(missing)}")
        candidates = list(reader)

    if not candidates:
        raise ValueError("Input CSV has a header but no candidate rows")
    if limit is not None:
        candidates = candidates[:limit]

    check_java17_maven()
    screened = [screen_candidate(row) for row in candidates]
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(dict.fromkeys([*headers, *SCREENING_COLUMNS]))
    with output_csv.open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(screened)
    return len(screened)


def build_parser() -> argparse.ArgumentParser:
    """Build the candidate-screening command-line parser."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="MigrationBench CSV file")
    parser.add_argument(
        "--output", type=Path, default=Path("repos_candidates.csv"), help="Results CSV path"
    )
    parser.add_argument("--limit", type=int, help="Screen only the first N supplied rows")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run screening and return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        count = screen_csv(args.input, args.output, limit=args.limit)
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        print(f"Screening stopped: {exc}", file=sys.stderr)
        return 2
    print(f"Screened {count} supplied candidates; results written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
