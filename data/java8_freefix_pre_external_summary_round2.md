# Java 8 and free-fix pre-external selection

Source: `data\experiment_candidates_evidence_round2.csv`
Rows with verified Java 8 evidence: 60
Priority shortlist excluding too-easy results: 4
Confirmed not_too_easy: 0
Infrastructure-blocked free-fix: 2
Free-fix inconclusive/pending: 2
Too-easy (kept in pool, omitted from priority shortlist): 56

Only Java 8 evidence is a selection gate here. Project size, structure, baseline, local Git, and external-service checks are intentionally left for later stages.
A JaCoCo/class-file failure is infrastructure_blocked, not not_too_easy.

## Automatic exclusions

- `java8_not_proven`: 56
