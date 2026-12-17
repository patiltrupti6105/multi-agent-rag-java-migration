"""Classify recorded screening outcomes without opening repositories or rerunning Maven."""

from __future__ import annotations

import argparse
import csv
import re
from collections import Counter
from pathlib import Path


SUMMARY_PATTERNS = [
    re.compile(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)(?:,\s*Skipped:\s*(\d+))?", re.I),
]


def categorize(row: dict[str, str]) -> tuple[str, str, str]:
    recommendation = (row.get("screening_recommendation") or "").strip()
    if recommendation.startswith("passes"):
        return "screen_pass", "Initial JDK 17 screening passed", "Continue with evidence completion and external-service review."
    if recommendation == "does_not_meet_automatic_filters":
        return "automatic_filter_failure", "A screening gate failed", "Keep excluded unless the recorded failure is demonstrably an environment/tooling issue."

    error = row.get("screening_error") or ""
    lower = error.lower()
    if "used junit version" in lower and "not supported" in lower:
        return "test_tool_incompatibility", "Surefire rejects the project's JUnit version", "Do not edit the pinned project. Confirm the standard Maven setup; otherwise exclude or record a protocol-approved tool exception."
    if "jacoco" in lower and ("class file" in lower or "instrument" in lower):
        return "coverage_tool_incompatibility", "JaCoCo/class-file compatibility error", "Treat as infrastructure/tooling evidence, not a migration failure; resolve the shared tool setup or leave pending."
    if "unsupported class file major version" in lower or "class file has wrong version" in lower:
        return "class_file_version_mismatch", "Compiler or plugin is reading a class file from a different Java version", "Confirm the actual JDK used by Maven and plugin compatibility; do not alter the candidate source to hide the mismatch."
    if re.search(r"could not resolve (?:dependencies|plugin)|could not transfer artifact|unknownhostexception|name or service not known|connection timed out|temporary failure in name resolution|failed to read artifact descriptor", lower):
        return "dependency_or_network", "Maven could not resolve an artifact or reach a repository", "Check Maven repository/network access, then rerun the same pinned commit. Do not count this as a successful or source-level failure."
    if re.search(r"timed out|timeout", lower):
        return "timeout", "Maven screening timed out", "Check whether the build exceeded the project's time limit; rerun only if the timeout was environmental."
    summaries = SUMMARY_PATTERNS[-1].findall(error)
    if summaries:
        tests, failures, errors, skipped = summaries[-1]
        tests, failures, errors, skipped = map(int, (tests, failures, errors, skipped or 0))
        if failures or errors:
            return "test_failure", f"Surefire reports {tests} tests, {failures} failures, {errors} errors, {skipped} skipped", "Inspect the test failure summary. If it reproduces on the pinned commit and standard environment, exclude as a failed Java 17 baseline."
        return "test_summary_unparsed", f"Surefire reports {tests} tests but the screen status is incomplete", "Rerun evidence completion; use its fresh Surefire reports as the authoritative baseline."
    if re.search(r"compilation failure|compilation error|cannot find symbol|package .* does not exist", lower):
        return "compile_failure", "Maven reports a Java compilation error", "If reproducible with JDK 17 and the pinned commit, this project fails the baseline. Do not patch it just to pass screening."
    if "build failure" in lower or "failed to execute goal" in lower:
        goal = re.search(r"Failed to execute goal\s+([^\s:]+(?::[^\s:]+){0,3})", error, re.I)
        signature = f"Maven goal failed: {goal.group(1)}" if goal else "A Maven plugin/goal failed; root cause needs classification"
        return "maven_goal_failure", signature, "Group by Maven goal and review its first causal [ERROR] line. Resolve one shared environment issue rather than opening every project."
    if not error.strip():
        return "missing_error_detail", "No error text was recorded", "Rerun the screen for this commit and retain the Maven output."
    return "unclassified", "Screen status is incomplete and the log did not match a known cause", "Use the first Maven [ERROR] cause in the stored error; if unclear, rerun only this project and keep it pending."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("data/screening_test_results.csv"))
    parser.add_argument("--output", type=Path, default=Path("data/screening_error_triage.csv"))
    parser.add_argument("--summary", type=Path, default=Path("data/screening_error_triage_summary.md"))
    args = parser.parse_args()
    with args.input.open("r", encoding="utf-8-sig", newline="") as stream:
        source = list(csv.DictReader(stream))
    if not source:
        parser.error(f"No rows in {args.input}")

    detail_rows = []
    counts: Counter[str] = Counter()
    for row in source:
        category, signature, action = categorize(row)
        counts[category] += 1
        detail_rows.append({
            "repo": row.get("repo", ""),
            "base_commit": row.get("base_commit", ""),
            "screening_recommendation": row.get("screening_recommendation", ""),
            "jdk17_compile_status": row.get("jdk17_compile_status", ""),
            "jdk17_test_status": row.get("jdk17_test_status", ""),
            "error_category": category,
            "error_signature": signature,
            "next_step": action,
        })

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(detail_rows[0]))
        writer.writeheader()
        writer.writerows(detail_rows)

    manual = [r for r in detail_rows if r["screening_recommendation"] == "manual_review_incomplete_screen"]
    signature_counts = Counter((r["error_category"], r["error_signature"]) for r in manual)
    lines = [
        "# Screening Error Triage",
        "",
        f"- Rows read: {len(source)}",
        f"- Incomplete rows needing triage: {len(manual)}",
        "- This report classifies recorded logs only; it does not rerun Maven or change repositories.",
        "",
        "| Category | Count |",
        "| --- | ---: |",
    ]
    for category, count in sorted(Counter(r["error_category"] for r in manual).items()):
        lines.append(f"| {category} | {count} |")
    lines.extend(["", "## Common error signatures", ""])
    for (category, signature), count in signature_counts.most_common(15):
        lines.append(f"- `{category}` ({count}): {signature}")
    lines.extend([
        "",
        f"Details: `{args.output}`. Rows are grouped by likely cause and contain a safe signature/action, not the full raw Maven log.",
        "Rerun only dependency/network, timeout, or genuinely unclassified cases after checking the common environment. Reproducible compile/test failures stay failed; they do not need repeated manual inspection.",
    ])
    args.summary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Triage details: {args.output.resolve()}")
    print(f"Triage summary: {args.summary.resolve()}")
    print(f"Incomplete rows: {len(manual)}")
    for category, count in sorted(Counter(r["error_category"] for r in manual).items()):
        print(f"  {category}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
