"""Apply a deterministic, no-manual-review policy to external-service findings.

Policy: approve a repository only when the scan completed and reported no
configured service indicators. Any positive indicator or unavailable scan is
marked auto_excluded, meaning the repository is not eligible under this strict
automated policy; this does not claim the service is truly required.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from screening.prepare_experiment_repos import read_csv, write_csv


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--worklist", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument(
        "--policy",
        choices=("strict_static", "baseline_pass"),
        default="strict_static",
        help=(
            "strict_static approves only no-indicator scans; baseline_pass "
            "also allows indicators when a fresh, complete JDK 17 baseline passed"
        ),
    )
    args = parser.parse_args()

    candidate_headers, candidates = read_csv(args.candidates)
    worklist_headers, findings = read_csv(args.worklist)
    if not candidates:
        parser.error(f"No candidate rows in {args.candidates}")
    if not findings:
        parser.error(f"No worklist rows in {args.worklist}")

    candidate_by_repo = {
        row.get("repo", "").strip().lower(): row
        for row in candidates
        if row.get("repo", "").strip()
    }
    by_repo: dict[str, list[dict[str, str]]] = defaultdict(list)
    for finding in findings:
        repo = finding.get("repo", "").strip().lower()
        if repo:
            by_repo[repo].append(finding)

    scan_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for key, candidate in candidate_by_repo.items():
        if key in by_repo:
            continue
        by_repo[key].append({
            "repo": candidate.get("repo", ""),
            "base_commit": candidate.get("base_commit", ""),
            "scan_id": scan_id,
            "service_category": "scan_unavailable",
            "service_name": "No external-service worklist row",
            "signal": "The candidate has no corresponding scan/review row.",
            "recommended_action": "Eligibility was not established automatically.",
        })

    decisions: dict[str, tuple[str, str]] = {}
    counts: Counter[str] = Counter()
    for repo, rows in by_repo.items():
        categories = sorted({
            (row.get("service_category") or "").strip().lower()
            for row in rows
        })
        candidate = candidate_by_repo.get(repo, {})
        scan_complete = "scan_unavailable" not in categories
        baseline_ok = baseline_passed(candidate)
        if scan_complete and (
            categories == ["none_detected"]
            or (args.policy == "baseline_pass" and baseline_ok)
        ):
            status = "pass"
            if categories == ["none_detected"]:
                note = (
                    "Auto-approved: scan completed and found no configured "
                    "external-service indicators. This is a screening result, "
                    "not proof that no runtime dependency exists."
                )
            else:
                note = (
                    "Auto-approved under baseline_pass policy: static service "
                    f"indicators were recorded ({', '.join(categories)}), but "
                    "the fresh JDK 17 build and test suite passed with the "
                    "required test count and no failures/errors. Indicators "
                    "remain recorded; this does not prove runtime independence."
                )
        else:
            status = "auto_excluded"
            detected = ", ".join(category for category in categories if category)
            note = (
                f"Auto-excluded under {args.policy} policy because "
                f"the scan reported: {detected or 'incomplete evidence'}; "
                + ("the scan was unavailable." if not scan_complete else "the baseline did not pass.")
                + " Eligibility was not established automatically; this does "
                "not assert that a service is necessarily required."
            )
        decisions[repo] = (status, note)
        counts[status] += 1

    output_rows = []
    for finding in findings:
        key = (finding.get("repo") or "").strip().lower()
        status, note = decisions.get(
            key,
            ("auto_excluded", "Repository identity was missing; eligibility was not established."),
        )
        row = dict(finding)
        row["review_status"] = status
        row["external_review_status"] = status
        row["review_notes"] = note
        row["external_review_notes"] = note
        row["auto_review_policy"] = args.policy
        output_rows.append(row)

    fields = list(dict.fromkeys(
        worklist_headers
        + ["external_review_notes", "auto_review_policy"]
    ))
    write_csv(args.output, output_rows, fields)

    run_id = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    summary = [
        "# Automatic external-service review",
        "",
        f"Generated: {run_id}",
        f"Candidate file: `{args.candidates}`",
        f"Input worklist: `{args.worklist}`",
        f"Reviewed worklist: `{args.output}`",
        "",
        "## Repository decisions",
        "",
        f"- Passed under strict static-scan policy: {counts['pass']}",
        f"- Automatically excluded because indicators/evidence need review: {counts['auto_excluded']}",
        f"- Repositories with no worklist rows: {len(set(candidate_by_repo) - set(by_repo))}",
        "",
        policy_description(args.policy),
        "",
        "## Category totals",
        "",
    ]
    category_counts = Counter(
        (row.get("service_category") or "unspecified").strip().lower()
        for row in findings
    )
    summary.extend(f"- `{category}`: {count}" for category, count in sorted(category_counts.items()))
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text("\n".join(summary) + "\n", encoding="utf-8")

    print(f"Repositories reviewed automatically: {len(decisions)}")
    print(f"Passed: {counts['pass']}")
    print(f"Auto-excluded: {counts['auto_excluded']}")
    print(f"Reviewed worklist: {args.output.resolve()}")
    print(f"Summary: {args.summary.resolve()}")
    return 0


def baseline_passed(row: dict[str, str]) -> bool:
    statuses = [
        (row.get(field) or "").strip().lower()
        for field in (
            "jdk17_build_status",
            "main_compile_status",
            "test_compile_status",
            "baseline_test_integrity_status",
        )
    ]
    if statuses != ["pass", "pass", "pass", "pass"]:
        return False
    try:
        tests = int(row.get("actual_tests_run", ""))
        failures = int(row.get("actual_test_failures", ""))
        errors = int(row.get("actual_test_errors", ""))
        skipped = int(row.get("actual_tests_skipped", ""))
        recorded = int(row.get("num_test_cases", "") or 0)
        seconds = float(row.get("jdk17_build_seconds", ""))
    except (TypeError, ValueError):
        return False
    required = max(10, recorded)
    return (
        tests >= required
        and tests - skipped >= required
        and failures == 0
        and errors == 0
        and seconds < 300
    )


def policy_description(policy: str) -> str:
    if policy == "baseline_pass":
        return (
            "A scan with service indicators may pass when the fresh baseline "
            "build, compilation, test-integrity checks, and required test run "
            "all pass. Static indicators remain recorded in the worklist. A "
            "pass confirms the tested path worked in this environment; it does "
            "not prove the project is independent of external services."
        )
    return (
        "A pass means the completed scan found no configured indicators. "
        "Any indicator or unavailable scan is conservatively excluded."
    )


if __name__ == "__main__":
    raise SystemExit(main())
