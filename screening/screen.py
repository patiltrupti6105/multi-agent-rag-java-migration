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
import queue
import threading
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


def _windows_command(command: Sequence[str]) -> str | Sequence[str]:
    """
    Prepare Windows batch files for execution through cmd.exe.

    Executable commands remain argument lists.
    .cmd and .bat commands become properly quoted command strings.
    """
    if os.name != "nt":
        return command

    if Path(command[0]).suffix.casefold() not in {".bat", ".cmd"}:
        return command

    return subprocess.list2cmdline(list(command))
def run_command(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout: int,
    stage: str = "Command",
    show_output: bool = True,
    heartbeat_interval: int = 15,
) -> CommandResult:
    """Run a command with live output, timeout and heartbeat."""

    started = time.perf_counter()

    print(f"\n    Starting: {stage}", flush=True)

    prepared_command = _windows_command(command)

    process = subprocess.Popen(
        prepared_command,
        shell=isinstance(prepared_command, str),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env={
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
        },
    )

    output_lines = []
    messages = queue.Queue()

    def read_output():
        try:
            for line in process.stdout:
                messages.put(line)
        finally:
            messages.put(None)

    reader = threading.Thread(
        target=read_output,
        daemon=True,
    )
    reader.start()

    finished_reading = False
    last_heartbeat = started

    try:
        while not finished_reading or process.poll() is None:

            elapsed = time.perf_counter() - started

            if elapsed >= timeout:
                process.kill()
                process.wait()
                reader.join(timeout=2)

                raise CommandTimeoutError(
                    f"{stage} exceeded {timeout} seconds",
                    seconds=elapsed,
                    output="".join(output_lines),
                )

            try:
                line = messages.get(timeout=1)

                if line is None:
                    finished_reading = True

                else:
                    output_lines.append(line)

                    if show_output:
                        print(
                            f"      {line.rstrip()}",
                            flush=True,
                        )

            except queue.Empty:
                pass

            now = time.perf_counter()

            if now - last_heartbeat >= heartbeat_interval:
                elapsed = now - started

                print(
                    f"      Still running... "
                    f"{elapsed:.0f} seconds elapsed",
                    flush=True,
                )

                last_heartbeat = now

        reader.join(timeout=2)

    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    elapsed = time.perf_counter() - started
    output = "".join(output_lines)

    print(
        f"    Finished: {stage} "
        f"(exit code: {process.returncode}, "
        f"time: {elapsed:.2f}s)",
        flush=True,
    )

    return CommandResult(
        process.returncode,
        output,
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



def screen_candidate(
    row: dict[str, str],
    *,
    timeout: int = 300,
) -> dict[str, str]:
    """Clone one candidate, verify its commit and run Maven tests."""

    repo = row.get("repo", "").strip()
    commit = row.get("base_commit", "").strip()

    if not repo or not commit:
        raise ValueError(
            "Each dataset row must contain non-empty "
            "repo and base_commit fields"
        )

    print("\n" + "=" * 65, flush=True)
    print(f"PROJECT: {repo}", flush=True)
    print(f"COMMIT:  {commit}", flush=True)
    print("=" * 65, flush=True)

    maven = shutil.which("mvn")

    if not maven:
        raise RuntimeError("Maven was not found on PATH")

    result = dict(row)
    result.update({
        column: "" for column in SCREENING_COLUMNS
    })

    result["jdk17_compile_status"] = "unknown"
    result["jdk17_test_status"] = "unknown"

    try:
        with tempfile.TemporaryDirectory(
            prefix="migrationbench-"
        ) as temp_dir:

            worktree = Path(temp_dir) / "candidate"

            # STEP 1: Clone
            print("\n  [1/4] Cloning repository...", flush=True)

            cloned = run_command(
                [
                    "git",
                    "clone",
                    "--quiet",
                    repository_url(repo),
                    str(worktree),
                ],
                timeout=timeout,
                stage="Git clone",
            )

            if cloned.returncode != 0:
                raise RuntimeError(
                    f"Git clone failed:\n"
                    f"{cloned.output[-2000:]}"
                )

            # STEP 2: Checkout
            print(
                "\n  [2/4] Checking out pinned commit...",
                flush=True,
            )

            checked_out = run_command(
                [
                    "git",
                    "-C",
                    str(worktree),
                    "checkout",
                    "--quiet",
                    "--detach",
                    commit,
                ],
                timeout=timeout,
                stage="Git checkout",
            )

            if checked_out.returncode != 0:
                raise RuntimeError(
                    f"Git checkout failed:\n"
                    f"{checked_out.output[-2000:]}"
                )

            # Verify the actual commit
            actual_commit = run_command(
                [
                    "git",
                    "-C",
                    str(worktree),
                    "rev-parse",
                    "HEAD",
                ],
                timeout=20,
                stage="Commit verification",
                show_output=False,
            )

            if (
                actual_commit.returncode != 0
                or actual_commit.output.strip() != commit
            ):
                raise RuntimeError(
                    "Checked-out commit does not match "
                    f"requested commit: {actual_commit.output.strip()}"
                )

            print("      Pinned commit verified.", flush=True)

            # STEP 3: Count POM files
            print(
                "\n  [3/4] Counting Maven POM files...",
                flush=True,
            )

            pom_count = _pom_count(worktree)

            result["observed_pom_count"] = str(pom_count)

            print(
                f"      Found {pom_count} pom.xml file(s)",
                flush=True,
            )

            # STEP 4: Maven test
            print(
                "\n  [4/4] Running Maven tests using JDK 17...",
                flush=True,
            )

            try:
                build = run_command(
                    [
                        maven,
                        "-B",
                        "-ntp",
                        "test",
                    ],
                    cwd=worktree,
                    timeout=timeout,
                    stage="Maven test",
                )

            except CommandTimeoutError as exc:
                result["jdk17_build_seconds"] = (
                    f"{exc.seconds:.3f}"
                )

                result["screening_error"] = (
                    f"{exc}\n{exc.output[-2000:]}"
                )

                result["jdk17_compile_status"] = "unknown"
                result["jdk17_test_status"] = "unknown"

                print(
                    "\n  [WARNING] Maven timed out.",
                    flush=True,
                )

            else:
                compile_status, test_status = (
                    parse_maven_output(build.output)
                )

                result["jdk17_compile_status"] = (
                    compile_status
                )

                result["jdk17_test_status"] = (
                    test_status
                )

                result["jdk17_build_seconds"] = (
                    f"{build.seconds:.3f}"
                )

                if build.returncode != 0:
                    result["screening_error"] = (
                        build.output[-2000:].strip()
                    )

                print("\n  PROJECT RESULTS", flush=True)
                print(
                    f"      Compilation: {compile_status.upper()}",
                    flush=True,
                )
                print(
                    f"      Tests:       {test_status.upper()}",
                    flush=True,
                )
                print(
                    f"      Build time:  {build.seconds:.2f}s",
                    flush=True,
                )

    except (
        OSError,
        RuntimeError,
        TimeoutError,
        ValueError,
    ) as exc:

        result["screening_error"] = str(exc)

        print(
            f"\n  [ERROR] {exc}",
            flush=True,
        )

    pom_count_value = _int_or_none(
        result.get("observed_pom_count", "")
    )

    test_count_value = _int_or_none(
        result.get("num_test_cases", "")
    )

    duration_value = _float_or_none(
        result.get("jdk17_build_seconds", "")
    )

    recommendation = _recommendation(
        result["jdk17_compile_status"],
        result["jdk17_test_status"],
        duration_value,
        pom_count_value,
        test_count_value,
    )

    result["screening_recommendation"] = recommendation

    print(
        f"\n  FINAL RECOMMENDATION: {recommendation}",
        flush=True,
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



def screen_csv(
    input_csv: Path,
    output_csv: Path,
    *,
    limit: int | None = None,
) -> int:
    """Screen supplied dataset rows with visible progress."""

    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")

    print("\n" + "=" * 65)
    print(" MIGRATIONBENCH JAVA 17 SCREENING")
    print("=" * 65, flush=True)

    print("\n[1/3] Reading supplied dataset...", flush=True)

    with input_csv.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as source:

        reader = csv.DictReader(source)
        headers = reader.fieldnames or []

        missing = [
            column
            for column in DATASET_COLUMNS
            if column not in headers
        ]

        if missing:
            raise ValueError(
                "Input CSV is missing MigrationBench "
                f"columns: {', '.join(missing)}"
            )

        candidates = list(reader)

    if not candidates:
        raise ValueError(
            "Input CSV has a header but no candidate rows"
        )

    if limit is not None:
        candidates = candidates[:limit]

    total = len(candidates)

    print(
        f"      Loaded {total} supplied candidates.",
        flush=True,
    )

    print("\n[2/3] Checking Java and Maven environment...", flush=True)

    check_java17_maven()

    print(
        "      JDK 17 and Maven environment verified.",
        flush=True,
    )

    print("\n[3/3] Starting repository screening...", flush=True)

    screened = []

    started = time.perf_counter()

    for index, row in enumerate(candidates, start=1):

        project_started = time.perf_counter()

        print(
            f"\n\nPROGRESS: PROJECT {index}/{total} "
            f"({(index / total) * 100:.1f}%)",
            flush=True,
        )

        try:
            result = screen_candidate(row)

        except Exception as exc:
            # Preserve the row even if an unexpected error occurs.
            result = dict(row)

            result.update({
                column: "" for column in SCREENING_COLUMNS
            })

            result["jdk17_compile_status"] = "unknown"
            result["jdk17_test_status"] = "unknown"
            result["screening_error"] = (
                f"Unexpected screening error: {exc}"
            )

            result["screening_recommendation"] = (
                "manual_review_incomplete_screen"
            )

            print(
                f"\n[ERROR] Project failed unexpectedly: {exc}",
                flush=True,
            )

        screened.append(result)

        project_seconds = (
            time.perf_counter() - project_started
        )

        print(
            f"\nCOMPLETED PROJECT {index}/{total} "
            f"in {project_seconds:.2f} seconds",
            flush=True,
        )

        # Save a checkpoint after every project.
        # This protects completed results if a later project fails.
        output_csv.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        fieldnames = list(dict.fromkeys(
            [*headers, *SCREENING_COLUMNS]
        ))

        with output_csv.open(
            "w",
            encoding="utf-8",
            newline="",
        ) as target:

            writer = csv.DictWriter(
                target,
                fieldnames=fieldnames,
                extrasaction="ignore",
            )

            writer.writeheader()
            writer.writerows(screened)

        print(
            f"      Checkpoint saved: {output_csv}",
            flush=True,
        )

    elapsed = time.perf_counter() - started

    # Final summary
    passed = sum(
        row.get("screening_recommendation", "").startswith("passes")
        for row in screened
    )

    rejected = sum(
        row.get("screening_recommendation", "")
        == "does_not_meet_automatic_filters"
        for row in screened
    )

    manual = total - passed - rejected

    print("\n" + "=" * 65)
    print(" SCREENING COMPLETED")
    print("=" * 65)

    print(f"Total candidates:       {total}")
    print(f"Passed automatic:       {passed}")
    print(f"Rejected automatically:{rejected}")
    print(f"Manual review:          {manual}")
    print(f"Total elapsed:          {elapsed:.2f}s")
    print(f"Results saved to:       {output_csv}")

    print("=" * 65, flush=True)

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
