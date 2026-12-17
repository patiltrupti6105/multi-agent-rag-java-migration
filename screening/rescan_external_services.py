"""Re-run the static external-service scan on existing verified checkouts only."""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from screening.prepare_experiment_repos import (
    read_csv,
    scan_external_services,
    write_csv,
)


FINDING_FIELDS = [
    "repo", "base_commit", "scan_id", "service_category", "service_name",
    "evidence_file", "source_file", "line_number", "signal",
    "evidence_excerpt", "evidence_reference", "usage_description",
    "test_dependency_status", "credentials_required", "local_mock_possible",
    "experiment_impact", "recommended_action", "review_status",
    "external_review_status", "review_notes",
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Fresh evidence CSV containing persistent_repo_path")
    parser.add_argument("--output", type=Path, required=True, help="New evidence CSV with corrected scan indicators")
    parser.add_argument("--findings", type=Path, required=True)
    parser.add_argument("--review-worklist", type=Path, required=True)
    args = parser.parse_args()

    headers, rows = read_csv(args.input)
    if not rows:
        parser.error(f"No rows in {args.input}")
    scan_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    all_findings = []
    for row in rows:
        repo = row.get("repo", "")
        commit = row.get("base_commit", "").lower()
        path_text = row.get("persistent_repo_path", "")
        project = Path(path_text) if path_text else None
        if not project or not project.is_dir():
            problem = "Verified local checkout path is missing; no scan was run."
            findings = [{
                "repo": repo, "base_commit": commit, "scan_id": scan_id,
                "service_category": "scan_unavailable", "service_name": "Static scan could not run",
                "evidence_file": "", "source_file": "", "line_number": "",
                "signal": problem, "evidence_excerpt": "",
                "evidence_reference": path_text,
                "usage_description": "No service-independence conclusion can be made without the pinned checkout.",
                "test_dependency_status": "pending", "credentials_required": "pending",
                "local_mock_possible": "pending", "experiment_impact": "pending",
                "recommended_action": "Restore a clean checkout at the recorded commit, then rerun the scanner.",
                "review_status": "pending", "external_review_status": "pending",
                "review_notes": problem,
            }]
            row["external_service_indicators"] = "scan_unavailable"
            row["external_services_review"] = "pending"
            all_findings.extend(findings)
            continue
        import subprocess
        head = subprocess.run(["git", "-C", str(project), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
        status = subprocess.run(["git", "-C", str(project), "status", "--porcelain", "--untracked-files=normal"], capture_output=True, text=True, timeout=30)
        if head.returncode or head.stdout.strip().lower() != commit:
            problem = "Local checkout HEAD does not match the pinned commit; no scan was run."
            row["external_service_indicators"] = "scan_unavailable"
            row["external_services_review"] = "pending"
            all_findings.append({
                "repo": repo, "base_commit": commit, "scan_id": scan_id,
                "service_category": "scan_unavailable", "service_name": "Static scan could not run",
                "evidence_file": "", "source_file": "", "line_number": "",
                "signal": problem, "evidence_excerpt": "",
                "evidence_reference": f"expected={commit}; actual={head.stdout.strip()}",
                "usage_description": "No service-independence conclusion can be made without the pinned checkout.",
                "test_dependency_status": "pending", "credentials_required": "pending",
                "local_mock_possible": "pending", "experiment_impact": "pending",
                "recommended_action": "Restore a clean checkout at the recorded commit, then rerun the scanner.",
                "review_status": "pending", "external_review_status": "pending",
                "review_notes": problem,
            })
            continue
        if status.returncode or status.stdout.strip():
            problem = "Local checkout is dirty; no scan was run."
            row["external_service_indicators"] = "scan_unavailable"
            row["external_services_review"] = "pending"
            all_findings.append({
                "repo": repo, "base_commit": commit, "scan_id": scan_id,
                "service_category": "scan_unavailable", "service_name": "Static scan could not run",
                "evidence_file": "", "source_file": "", "line_number": "",
                "signal": problem, "evidence_excerpt": "",
                "evidence_reference": status.stdout.strip()[:240],
                "usage_description": "No service-independence conclusion can be made from a dirty checkout.",
                "test_dependency_status": "pending", "credentials_required": "pending",
                "local_mock_possible": "pending", "experiment_impact": "pending",
                "recommended_action": "Inspect the checkout state and rerun the scanner on a clean pinned copy.",
                "review_status": "pending", "external_review_status": "pending",
                "review_notes": problem,
            })
            continue
        findings = scan_external_services(project, repo, commit, scan_id)
        row["external_service_indicators"] = ";".join(sorted({f["service_category"] for f in findings if f["service_category"] != "none_detected"})) or "none_detected"
        row["external_services_review"] = "pending"
        row["external_service_evidence_file"] = str(args.findings.resolve())
        if (
            row.get("free_fix_status") == "pass"
            and row.get("validation_status") != "provisional_candidate"
        ):
            row["free_fix_classification"] = "inconclusive"
        all_findings.extend(findings)

    write_csv(args.output, rows, list(dict.fromkeys(headers + ["external_service_evidence_file"])))
    write_csv(args.findings, all_findings, FINDING_FIELDS)
    write_csv(args.review_worklist, all_findings, FINDING_FIELDS)
    print(f"Updated evidence: {args.output.resolve()}")
    print(f"Findings: {args.findings.resolve()}")
    print(f"Review worklist: {args.review_worklist.resolve()}")
    print("Findings by category:")
    for category, count in Counter(row["service_category"] for row in all_findings).most_common():
        print(f"  {category}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
