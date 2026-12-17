# Automatic external-service review

Generated: 2026-12-13 17:56 UTC
Candidate file: `data\experiment_candidates_evidence_round1_corrected.csv`
Input worklist: `data\external_service_review_worklist_round2.csv`
Reviewed worklist: `data\external_service_review_auto_round2.csv`

## Repository decisions

- Passed under strict static-scan policy: 47
- Automatically excluded because indicators/evidence need review: 69
- Repositories with no worklist rows: 0

A pass means the configured scan found no indicators. An automatic exclusion means the scan found a service indicator or could not complete; it is a conservative eligibility decision, not proof that the service is required. This policy replaces manual review by accepting a smaller, more conservative cohort.

## Category totals

- `cloud_or_messaging`: 11
- `containers`: 2
- `credentials_or_environment`: 37
- `database`: 2
- `http_api`: 33
- `none_detected`: 47
- `scan_unavailable`: 13
