"""Record static service findings and apply the study's allow-services policy in place.

Under this policy, external-service indicators are descriptive evidence, not
exclusion criteria. A completed scan passes the external-service gate. An
unavailable scan is auto-excluded because no service evidence was collected.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from screening.prepare_experiment_repos import read_csv, write_csv


POLICY = "external_services_allowed_record_only_v1"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worklist", type=Path, required=True)
    parser.add_argument("--files", type=Path, nargs="+", required=True)
    args = parser.parse_args()

    _, worklist = read_csv(args.worklist)
    if not worklist:
        parser.error(f"No rows in {args.worklist}")

    candidate_status: dict[str, str] = {}
    candidate_notes: dict[str, str] = {}
    updated_candidate_files = 0
    updated_candidate_rows = 0

    for path in args.files:
        headers, rows = read_csv(path)
        output = []
        for source in rows:
            row = dict(source)
            repo = (row.get("repo") or "").strip()
            key = repo.lower()
            scan = (row.get("external_service_scan_status") or "").strip().lower()
            if scan == "complete":
                status = "pass"
                notes = (
                    "Auto-approved under the allow-services policy: static findings are "
                    "recorded as study metadata and do not exclude the repository. This "
                    "does not claim the services are mocked, local, or unnecessary."
                )
            else:
                status = "auto_excluded"
                notes = (
                    "Auto-excluded under the allow-services policy because the external-service "
                    "scan is unavailable or missing; no service evidence was collected."
                )
            row["external_service_review_status"] = status
            row["external_services_review"] = status
            row["external_service_review_notes"] = notes
            row["external_service_review_policy"] = POLICY
            candidate_status[key] = status
            candidate_notes[key] = notes
            output.append(row)
        fields = list(dict.fromkeys(headers + [
            "external_service_review_status",
            "external_service_review_notes",
            "external_service_review_policy",
            "external_services_review",
        ]))
        write_csv(path, output, fields)
        updated_candidate_files += 1
        updated_candidate_rows += len(output)
        print(f"Updated review decisions in place: {path.resolve()} ({len(output)} rows)")

    worklist_headers, _ = read_csv(args.worklist)
    updated_findings = 0
    for row in worklist:
        repo = (row.get("repo") or "").strip()
        key = repo.lower()
        if key not in candidate_status:
            continue
        status = candidate_status[key]
        note = candidate_notes[key]
        row["review_status"] = status
        row["external_review_status"] = status
        row["review_notes"] = note
        row["external_review_notes"] = note
        row["recommended_action"] = (
            "Recorded as study metadata; external services are allowed by the selected policy."
            if status == "pass"
            else "No manual review requested; repository is not cleared because scan evidence is unavailable."
        )
        row["auto_review_policy"] = POLICY
        updated_findings += 1

    fields = list(dict.fromkeys(worklist_headers + [
        "external_review_notes", "auto_review_policy",
    ]))
    write_csv(args.worklist, worklist, fields)
    print(f"Updated matching worklist findings in place: {updated_findings}")
    print(f"Policy: {POLICY}")
    print("No new CSV files were created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
