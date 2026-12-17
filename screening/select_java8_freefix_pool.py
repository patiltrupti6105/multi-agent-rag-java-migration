"""Build a pre-external-review pool with verified Java 8 and ranked free-fix evidence."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from screening.prepare_experiment_repos import read_csv, write_csv


def classify_priority(row: dict[str, str]) -> tuple[int, str, str]:
    status = (row.get("free_fix_status") or "").strip().lower()
    classification = (row.get("free_fix_classification") or "").strip().lower()
    if classification == "not_too_easy":
        return 0, "confirmed_not_too_easy", "Free-fix failure is classified as meaningful, not infrastructure."
    if classification == "infrastructure_blocked":
        return 1, "infrastructure_blocked", "Free-fix did not complete reliably; do not call this not_too_easy."
    if status in {"pending", "not_run", ""} or classification == "inconclusive":
        return 2, "freefix_inconclusive", "Free-fix evidence does not establish easy or not_too_easy."
    return 3, "too_easy", "Free-fix passed after the small configuration change."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--pool-output", type=Path, required=True)
    parser.add_argument("--priority-output", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument(
        "--include-unverified-freefix-setup-errors",
        action="store_true",
        help=(
            "also include Java 8 pending/blank rows whose free-fix could not "
            "start because no safe compiler setting was found"
        ),
    )
    args = parser.parse_args()

    headers, rows = read_csv(args.input)
    if not rows:
        parser.error(f"No candidate rows in {args.input}")

    pool: list[dict[str, str]] = []
    dropped: Counter[str] = Counter()
    for source in rows:
        row = dict(source)
        java_evidence = (row.get("java8_evidence") or "").strip()
        java_status = (row.get("java8_status") or "").strip().lower()
        verified = java_status == "pass" and bool(java_evidence)
        setup_error = (row.get("free_fix_error") or "").strip().lower()
        include_unverified_setup_error = (
            args.include_unverified_freefix_setup_errors
            and java_status in {"pending", ""}
            and "no explicit java 8 compiler setting could be changed safely" in setup_error
            and "jacoco" not in setup_error
        )
        if not verified and not include_unverified_setup_error:
            dropped["java8_not_proven"] += 1
            continue

        if verified:
            rank, bucket, reason = classify_priority(row)
            row["java8_selection_evidence_status"] = "verified"
            row["pre_external_selection_stage"] = "java8_verified_freefix_prioritized"
        else:
            rank = 3
            bucket = "java8_unverified_freefix_setup_blocked"
            reason = (
                "Java 8 is not established, and the free-fix setup could not "
                "safely edit compiler settings; this is unresolved, not a failed test."
            )
            row["java8_selection_evidence_status"] = "unverified_pending"
            row["pre_external_selection_stage"] = "java8_unverified_freefix_setup_issue"
        row["free_fix_priority_rank"] = str(rank)
        row["free_fix_priority"] = bucket
        row["free_fix_priority_reason"] = reason
        row["external_service_review_status"] = "not_assessed"
        pool.append(row)

    pool.sort(key=lambda r: (int(r["free_fix_priority_rank"]), r.get("repo", "").lower()))
    priority = [row for row in pool if row["free_fix_priority"] != "too_easy"]
    out_fields = list(dict.fromkeys(headers + [
        "java8_selection_evidence_status", "pre_external_selection_stage",
        "free_fix_priority_rank", "free_fix_priority", "free_fix_priority_reason",
        "external_service_review_status",
    ]))
    write_csv(args.pool_output, pool, out_fields)
    write_csv(args.priority_output, priority, out_fields)

    buckets = Counter(row["free_fix_priority"] for row in pool)
    confirmed = buckets["confirmed_not_too_easy"]
    verified_count = sum(row["java8_selection_evidence_status"] == "verified" for row in pool)
    unverified_count = len(pool) - verified_count
    summary = [
        "# Java 8 and free-fix pre-external selection",
        "",
        f"Source: `{args.input}`",
        f"Rows included in exploratory pool: {len(pool)}",
        f"Rows with verified Java 8 evidence: {verified_count}",
        f"Additional Java 8 unverified setup-error rows: {unverified_count}",
        f"Priority shortlist excluding too-easy results: {len(priority)}",
        f"Confirmed not_too_easy: {confirmed}",
        f"Infrastructure-blocked free-fix: {buckets['infrastructure_blocked']}",
        f"Free-fix inconclusive/pending: {buckets['freefix_inconclusive']}",
        f"Too-easy (kept in pool, omitted from priority shortlist): {buckets['too_easy']}",
        "",
        "Verified Java 8 and unverified setup-error rows are labeled separately. Project size, structure, baseline, local Git, and external-service checks are intentionally left for later stages.",
        "A JaCoCo/class-file failure is infrastructure_blocked, not not_too_easy.",
        "",
        "## Automatic exclusions",
        "",
    ]
    summary.extend(f"- `{reason}`: {count}" for reason, count in sorted(dropped.items()))
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text("\n".join(summary) + "\n", encoding="utf-8")
    print(f"Rows included in exploratory pool: {len(pool)}")
    print(f"Verified Java 8: {verified_count}; Java 8 unverified: {unverified_count}")
    print(f"Priority shortlist (not too easy or unresolved): {len(priority)}")
    print(f"Confirmed not_too_easy: {confirmed}")
    print(f"Pool CSV: {args.pool_output.resolve()}")
    print(f"Priority CSV: {args.priority_output.resolve()}")
    print(f"Summary: {args.summary.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
