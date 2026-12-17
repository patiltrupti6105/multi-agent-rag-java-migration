"""Create a reproducible mixed cohort from an eligibility audit and manifest."""

from __future__ import annotations

import argparse
import csv
import random
from pathlib import Path


SEED = 20261214
EASY_SAMPLE_SIZE = 25


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-manifest", type=Path, required=True)
    parser.add_argument("--output-audit", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    args = parser.parse_args()

    audit_fields, audit_rows = read_csv(args.audit)
    manifest_fields, manifest_rows = read_csv(args.manifest)
    eligible = [
        row for row in audit_rows
        if row.get("eligibility_status") == "pass"
        and row.get("final_decision") == "selected"
    ]
    easy = [row for row in eligible if row.get("free_fix_classification") == "too_easy"]
    other = [row for row in eligible if row.get("free_fix_classification") != "too_easy"]
    if len(easy) < EASY_SAMPLE_SIZE:
        raise SystemExit(
            f"Need at least {EASY_SAMPLE_SIZE} eligible easy projects; found {len(easy)}"
        )

    sampled_easy = random.Random(SEED).sample(easy, EASY_SAMPLE_SIZE)
    selected_ids = {row["repo"].casefold() for row in sampled_easy + other}
    selected_audit = [row for row in eligible if row["repo"].casefold() in selected_ids]
    manifest_by_id = {
        row.get("project_id", "").casefold(): row for row in manifest_rows
    }
    missing = [
        row["repo"] for row in selected_audit
        if row["repo"].casefold() not in manifest_by_id
    ]
    if missing:
        raise SystemExit("Selected projects missing from source manifest: " + ", ".join(missing))

    for row in audit_rows:
        if row.get("eligibility_status") == "pass" and row.get("final_decision") == "selected":
            if row["repo"].casefold() in selected_ids:
                row["final_decision"] = "selected"
                row["dataset_role"] = "final"
                row["final_decision_reason"] = (
                    "Selected for the mixed cohort: all eligible non-easy/inconclusive "
                    "free-fix candidates plus a seeded sample of 25 eligible easy candidates."
                )
            elif row.get("free_fix_classification") == "too_easy":
                row["final_decision"] = "not_selected"
                row["dataset_role"] = "eligible_not_sampled"
                row["final_decision_reason"] = (
                    f"Eligible easy candidate not sampled; selected 25 of {len(easy)} "
                    f"with fixed random seed {SEED}."
                )

    selected_ids_ordered = sorted(selected_ids)
    final_rows = [manifest_by_id[repo] for repo in selected_ids_ordered]
    write_csv(args.output_manifest, manifest_fields, final_rows)
    write_csv(args.output_audit, audit_fields, audit_rows)

    other_counts: dict[str, int] = {}
    for row in other:
        category = row.get("free_fix_classification", "") or "unclassified"
        other_counts[category] = other_counts.get(category, 0) + 1
    category_text = ", ".join(
        f"{category}: {count}" for category, count in sorted(other_counts.items())
    ) or "none"
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(
        "# Mixed Cohort Selection\n\n"
        f"- Eligible easy candidates available: {len(easy)}\n"
        f"- Easy candidates sampled: {EASY_SAMPLE_SIZE}\n"
        f"- All other eligible candidates included: {len(other)} ({category_text})\n"
        f"- Final cohort size: {len(final_rows)}\n"
        f"- Sampling method: Python `random.Random({SEED}).sample` over the eligible easy rows in audit order.\n"
        "- Pending or failed candidates are excluded until they pass all dataset eligibility gates.\n"
        "- Non-easy/inconclusive classifications are not described as confirmed Java 17 migration failures.\n"
        f"- Manifest: `{args.output_manifest.as_posix()}`\n"
        f"- Audit: `{args.output_audit.as_posix()}`\n",
        encoding="utf-8",
    )
    print(f"Eligible easy candidates: {len(easy)}")
    print(f"Eligible other candidates included: {len(other)} ({category_text})")
    print(f"Final cohort size: {len(final_rows)}")
    print(f"Manifest: {args.output_manifest}")
    print(f"Audit: {args.output_audit}")
    print(f"Summary: {args.summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
