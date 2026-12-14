# Mixed Cohort Selection

- Eligible easy candidates available: 48
- Easy candidates sampled: 25
- All other eligible candidates included: 11 (inconclusive: 10, infrastructure_blocked: 1)
- Final cohort size: 36
- Sampling method: Python `random.Random(20261214).sample` over the eligible easy rows in audit order.
- Of the 10 inconclusive candidates, 9 had Java 8 evidence verified from checked-in CI/POM configuration at their pinned commits; their free-fix remains pending.
- The 10 inconclusive cases are not confirmed difficult migrations. The current evidence contains no confirmed source-level free-fix failure; the one infrastructure-blocked case is a JaCoCo/class-file incompatibility.
- Pending or failed candidates are excluded until they pass all dataset eligibility gates.
- Non-easy/inconclusive classifications are not described as confirmed Java 17 migration failures.
- Manifest: `data/final_experiment_repos.csv`
- Audit: `data/final_validation_audit_person2_mixed.csv`

