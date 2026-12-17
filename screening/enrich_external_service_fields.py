"""Add existing external-service scan evidence to candidate CSVs in place."""

from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path

from screening.prepare_experiment_repos import read_csv, redact, write_csv


NEW_FIELDS = [
    "external_service_scan_id",
    "external_service_scan_status",
    "external_service_finding_count",
    "external_service_names",
    "external_service_evidence",
    "external_service_review_status",
    "external_service_review_notes",
    "external_service_recommended_action",
]


def compact(value: str, limit: int = 240) -> str:
    value = " ".join((value or "").split())
    value = redact(value)
    return value if len(value) <= limit else value[: limit - 3] + "..."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worklist", type=Path, required=True)
    parser.add_argument("--files", type=Path, nargs="+", required=True)
    args = parser.parse_args()

    _, findings = read_csv(args.worklist)
    if not findings:
        parser.error(f"No findings in {args.worklist}")

    by_repo: dict[str, list[dict[str, str]]] = defaultdict(list)
    for finding in findings:
        repo = (finding.get("repo") or "").strip().lower()
        if repo:
            by_repo[repo].append(finding)

    updated_files = 0
    updated_rows = 0
    for path in args.files:
        headers, rows = read_csv(path)
        if not rows:
            parser.error(f"No candidate rows in {path}")
        output = []
        for source in rows:
            row = dict(source)
            repo = (row.get("repo") or "").strip().lower()
            repo_findings = by_repo.get(repo, [])
            if repo_findings:
                categories = sorted({
                    (item.get("service_category") or "unspecified").strip().lower()
                    for item in repo_findings
                })
                row["external_service_indicators"] = ";".join(categories)
                row["external_service_scan_status"] = (
                    "unavailable" if "scan_unavailable" in categories else "complete"
                )
                row["external_service_scan_id"] = ";".join(sorted({
                    (item.get("scan_id") or "").strip()
                    for item in repo_findings
                    if (item.get("scan_id") or "").strip()
                }))
                row["external_service_finding_count"] = str(len(repo_findings))
                row["external_service_names"] = "; ".join(sorted({
                    compact(item.get("service_name", ""), 120)
                    for item in repo_findings
                    if item.get("service_name")
                }))
                evidence_parts = []
                for item in repo_findings:
                    source_file = item.get("source_file") or item.get("evidence_file") or ""
                    location = source_file
                    if item.get("line_number"):
                        location += ":" + item["line_number"]
                    detail = compact(item.get("signal", ""), 180)
                    excerpt = compact(item.get("evidence_excerpt", ""), 220)
                    part = f"{item.get('service_category', 'unspecified')} @ {location}: {detail}"
                    if excerpt:
                        part += f" | excerpt: {excerpt}"
                    evidence_parts.append(part)
                row["external_service_evidence"] = " || ".join(evidence_parts)
                statuses = {
                    (item.get("review_status") or item.get("external_review_status") or "pending").strip().lower()
                    for item in repo_findings
                }
                if "blocker" in statuses:
                    review_status = "blocker"
                elif "auto_excluded" in statuses:
                    review_status = "auto_excluded"
                elif statuses == {"pass"}:
                    review_status = "pass"
                else:
                    review_status = "pending"
                row["external_service_review_status"] = review_status
                row["external_services_review"] = review_status
                row["external_service_review_notes"] = "; ".join(sorted({
                    compact(item.get("review_notes", ""), 180)
                    for item in repo_findings
                    if item.get("review_notes")
                }))
                row["external_service_recommended_action"] = "; ".join(sorted({
                    compact(item.get("recommended_action", ""), 180)
                    for item in repo_findings
                    if item.get("recommended_action")
                }))
            else:
                row["external_service_scan_status"] = "no_worklist_row"
                row["external_service_finding_count"] = "0"
                row["external_service_review_status"] = "pending"
                row["external_services_review"] = "pending"
                row["external_service_review_notes"] = "No matching scan row; external-service status remains unverified."
                row["external_service_evidence"] = ""
                row["external_service_names"] = ""
                row["external_service_recommended_action"] = "Run or restore the scan for this pinned repository."
                row["external_service_scan_id"] = ""
                row["external_service_indicators"] = "scan_unavailable"
            output.append(row)
        fields = list(dict.fromkeys(headers + [
            "external_service_indicators",
            "external_services_review",
            *NEW_FIELDS,
        ]))
        write_csv(path, output, fields)
        updated_files += 1
        updated_rows += len(output)
        print(f"Updated {len(output)} rows in place: {path.resolve()}")

    print(f"Files updated: {updated_files}; candidate rows updated: {updated_rows}")
    print(f"Scan evidence source: {args.worklist.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
