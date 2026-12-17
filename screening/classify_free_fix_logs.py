"""Refine recorded free-fix failures from saved Maven logs without rerunning builds."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from screening.prepare_experiment_repos import read_csv, write_csv


JACOCO_MAJOR_VERSION = re.compile(
    r"org\.jacoco|jacoco.*(?:unsupported class file|instrument)|"
    r"(?:unsupported class file major version|error while instrumenting)",
    re.I | re.S,
)
TEST_SUMMARY = re.compile(
    r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)",
    re.I,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    headers, rows = read_csv(args.input)
    if not rows:
        parser.error(f"No rows in {args.input}")
    changed = 0
    for row in rows:
        if (row.get("free_fix_status") or "").strip().lower() != "fail":
            continue
        artifact_dir = Path(row.get("free_fix_artifact_dir") or "")
        log_path = artifact_dir / "freefix.log"
        if not log_path.is_file():
            row["free_fix_log_diagnosis"] = "Log unavailable; result remains inconclusive."
            continue
        log = log_path.read_text(encoding="utf-8", errors="replace")
        if JACOCO_MAJOR_VERSION.search(log) and "BUILD FAILURE" in log:
            row["free_fix_classification"] = "infrastructure_blocked"
            row["free_fix_log_diagnosis"] = (
                "Saved Maven log shows JaCoCo/class-file instrumentation or "
                "reporting incompatibility; do not count as not_too_easy."
            )
        else:
            summaries = TEST_SUMMARY.findall(log)
            if summaries:
                tests, failures, errors, skipped = map(int, summaries[-1])
                baseline_ok = (
                    (row.get("jdk17_build_status") or "").lower() == "pass"
                    and (row.get("baseline_test_integrity_status") or "").lower() == "pass"
                )
                if baseline_ok and (failures > 0 or errors > 0):
                    row["free_fix_classification"] = "not_too_easy"
                    row["free_fix_log_diagnosis"] = (
                        f"Baseline passed, but free-fix tests recorded {failures} failures, "
                        f"{errors} errors, and {skipped} skipped of {tests}; classified not_too_easy."
                    )
                else:
                    row["free_fix_classification"] = "inconclusive"
                    row["free_fix_log_diagnosis"] = (
                        "Saved log does not establish a meaningful free-fix failure; "
                        "result remains inconclusive."
                    )
            else:
                row["free_fix_classification"] = "inconclusive"
                row["free_fix_log_diagnosis"] = (
                    "No test summary found in saved free-fix log; result remains inconclusive."
                )
        changed += 1

    output_headers = list(dict.fromkeys(headers + ["free_fix_log_diagnosis"]))
    write_csv(args.output, rows, output_headers)
    print(f"Candidates written: {len(rows)}")
    print(f"Failed free-fix logs classified: {changed}")
    print(f"Output: {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
