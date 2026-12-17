# Candidate repository screening

`screen.py` consumes a candidate CSV and writes a resumable screening dataset
without editing the supplied repository. It uses only the Python standard
library. Input rows should include `repo` (or `repo_url`), and may include
`local_repo_path`, `branch`, and `base_commit`:

```csv
repo,repo_url,local_repo_path,branch,base_commit
example/project,https://github.com/example/project,,main,0123456789abcdef
```

From the repository root, run:

```powershell
python -m screening.screen --input .\data\raw\migrationbench\test.csv --output-dir .\screening_output --limit 20
```

`--limit 20` screens only the first 20 unique candidates in the CSV. Omit
`--limit` to process every candidate. You can raise the limit on a later run;
previous results for candidates outside that run's prefix are retained, and
completed URL/commit pairs are skipped automatically.

The script checks a fixed commit in a disposable clone, collects Java source,
test, license, and build metadata, verifies the JDK 17 runtime used by Maven,
and can try a separate compiler-configuration-only Java 17 free-fix. The
free-fix changes explicit Maven compiler values of 8/1.8 to 17, records and
checks a patch, and uses its own wrapper and working directory. Java source and
dependency declarations are compared before and after the free-fix. `--skip-freefix`
omits that experiment and marks the overall screening `PARTIAL`. Gradle
projects are inventoried but build execution and free-fix are unsupported, so
they are also marked `PARTIAL` rather than fully evaluated.

Outputs in the chosen directory:

- `screening_results.csv`: one current row per input repository, preserving
  useful source CSV fields and adding metadata, stage outcomes, and review labels.
- `screening_audit.csv`: stage events and reason codes, retained across resumes.
- `screening_summary.md`: distributions, candidate explanations, and environment.
- `screening_artifacts/<id>/baseline/` and `freefix/`: command logs and patch.

Completed rows are skipped only when the URL and exact resolved commit match.
Incomplete or partial rows are retried on the next run; `--retry-failed` is an
explicit reminder of that behavior, while `--force` reruns completed rows too.
Threshold defaults are provisional: 5 production Java files, 200 production
LOC, 2 test files, and 5 statically found test annotations. Override them with
`--min-java-files`, `--min-java-loc`, `--min-test-files`, and
`--min-test-cases`. Use `--timeout` for the per-build timeout.

Recommendations are `RECOMMENDED`, `CONDITIONALLY_RECOMMENDED`, `PILOT_ONLY`,
`NOT_RECOMMENDED`, or `MANUAL_REVIEW`. They are screening prompts, not an
automatic final dataset decision. Review licenses, Java-version evidence,
test behavior, external services, and reproducibility before copying a
repository into `experiment.csv`.

The report records `java -version`, `javac -version`, `JAVA_HOME`, and Maven/
Gradle tool versions. Maven's runtime is checked before builds. Because Maven
Toolchains, compiler forking, Gradle toolchains, or inherited parent settings
may select a separate compiler, the script records compiler selection as
uncertain when it cannot verify it independently.

Limitations: Java version inspection is static and may miss inherited Maven
properties, property indirection, and complex Gradle configuration. Gradle
builds remain unsupported. Static test counts approximate annotation markers,
not dynamically discovered test cases. Failure classification is conservative.

## Complete candidate evidence before finalization

For a compact, secret-safe triage of the first screen's stored errors, run:

```powershell
python -m screening.triage_screening --input .\data\screening_test_results.csv
```

It writes one grouped summary and a per-candidate category/action CSV without
opening repositories or rerunning Maven. Review the summary first. Rerun only
the specific unresolved candidates, using repeated `--repo owner/name`
arguments; do not rerun all manual rows by default.

After `screen.py`, run the evidence completion stage before the finalizer:

```powershell
python -m screening.prepare_experiment_repos --input .\repos_candidates.csv
```

For one unclear row, include manual-review rows but limit the expensive
baseline/free-fix reruns to the repository being investigated:

```powershell
python -m screening.prepare_experiment_repos --input .\data\screening_test_results.csv --include-manual --repo owner/name
```

This stage verifies or creates a commit-specific clean local checkout without
deleting an existing checkout; records explicit Java 8 evidence; runs a fresh
Java 17 `clean test` baseline in a disposable copy; runs the compiler-only
free-fix in a second disposable copy; and records Surefire totals and
sanitized logs/patches under `screening/screening_artifacts/`. A free-fix pass
is a `too_easy` signal, not a final-selection gate. A missing/ambiguous Java
level or build blocked by dependency/network infrastructure stays pending.

Static external-service matches are written to
`data/external_service_scan_findings.csv`. They are leads for a person to
review, not proof that a service is required or unnecessary. The script also
creates `data/external_service_review_worklist.csv`, carrying forward prior
review rows and leaving new findings (including a no-indicator result) as
`pending`. Inspect each project's test/build path and complete the review
status and notes before passing that worklist to finalization:

```powershell
python -m screening.finalize_dataset --external-review .\data\external_service_review_worklist.csv
```

The finalizer uses the prepared candidate CSV for baseline, Java 8, and
free-fix evidence; verifies the local Git pin/cleanliness read-only; and keeps
projects named in `experiments/pilot_projects.csv` in the practice split. It
does not run candidate builds or free-fix experiments itself. Do not use a
practice/pilot project in the final evaluation manifest. A prior audit is not
imported unless `--previous-audit` is explicitly supplied. Pass
`--no-existing-external-review` for a new worklist that does not import older
review rows.

## Final dataset eligibility

Run `python -m screening.finalize_dataset` only after the candidate, prefilter,
screening, audit, and external-service review CSVs are available. This
finalization step consumes recorded evidence and performs read-only local Git
checks; it does not clone, checkout, clean, edit, or delete candidate
repositories, and it does not run Maven, free-fix experiments, or A1/A2/A3
pilots.

The script writes `data/final_validation_audit.csv`,
`data/final_experiment_repos.csv`, and `data/finalization_summary.md`. Every
distinct repository that passes all required gates is included, even if the
resulting cohort has fewer than six projects. The manifest records whether
the six-project minimum is met, and the summary lists pending and excluded
repositories with their evidence-based reasons.

Required gates are:

- Valid repository URL and a full pinned base commit; candidate, prefilter,
  screening, and audit commit records must agree.
- An existing, clean working tree whose `HEAD` exactly matches the pin.
- Evidence in the audit that the original project targets Java 8. Missing or
  pending evidence does not pass.
- A recorded Java 17 Maven build and test pass, successful main/test
  compilation, at least 10 non-skipped executed tests, zero test failures
  and errors, and a build under 300 seconds. A compile-only result is not
  sufficient.
- A single-POM/single-module project, at least 5 production Java files, 200
  production LOC, 2 test source files, and at least 10 recorded test cases.
- A completed external-service review with no `review_required` or pending
  finding. External services that are adequately local, mocked, or otherwise
  approved may pass; a dependency is not rejected merely because it exists.

Free-fix results are screening signals, not eligibility gates. A passing
free-fix does not automatically exclude a repository, and a failure does not
automatically qualify it. A failure caused by Java 17/JaCoCo instrumentation
incompatibility is recorded as infrastructure-blocked and inconclusive, not
as a meaningful migration failure. Pending and `not_run` results remain
unresolved in the audit. Pilot results do not participate in final selection
and are omitted from the final repository manifest. Practice projects must
be identified separately.

## Java 8 and free-fix pre-external pool

`screening.select_java8_freefix_pool` creates two machine-generated CSVs from
the prepared evidence. It requires only explicit passing Java 8 evidence at
this stage. Size, structure, baseline, Git, and external-service gates are
left for later. The full output ranks `not_too_easy`, infrastructure-blocked,
and inconclusive results ahead of `too_easy`; the priority output omits
`too_easy` rows. Infrastructure failures are never labeled `not_too_easy`.

```powershell
python -m screening.classify_free_fix_logs `
  --input .\data\experiment_candidates_evidence_round1_corrected.csv `
  --output .\data\experiment_candidates_evidence_round2.csv

python -m screening.select_java8_freefix_pool `
  --input .\data\experiment_candidates_evidence_round2.csv `
  --pool-output .\data\experiment_candidates_java8_pre_external_round2.csv `
  --priority-output .\data\experiment_candidates_freefix_priority_round2.csv `
  --summary .\data\java8_freefix_pre_external_summary_round2.md
```

Add Java 8-pending candidates only when free-fix setup recorded a separate
non-JaCoCo reason (no safe compiler setting found). They remain explicitly
unverified and are not classified as test failures:

```powershell
python -m screening.select_java8_freefix_pool `
  --input .\data\experiment_candidates_evidence_round2.csv `
  --pool-output .\data\experiment_candidates_java8_and_freefix_issues_round2.csv `
  --priority-output .\data\experiment_candidates_freefix_priority_expanded_round2.csv `
  --summary .\data\java8_freefix_expanded_summary_round2.md `
  --include-unverified-freefix-setup-errors
```
```

## Fully automated external-service decision policy

If the study allows repositories with external services and only needs the
static indicators recorded, use
`screening.apply_external_services_allowed_policy`. It updates the existing
candidate CSVs and matching worklist rows in place: a completed scan passes this
gate, while an unavailable scan is auto-excluded. It does not claim a detected
service is mocked, local, optional, or unnecessary. Other gates such as Java 8,
baseline, size, and structure still apply separately.

```powershell
python -m screening.apply_external_services_allowed_policy `
  --worklist .\data\external_service_review_worklist_round2.csv `
  --files .\data\experiment_candidates_java8_and_freefix_issues_round2.csv `
          .\data\experiment_candidates_freefix_priority_expanded_round2.csv
```

When a no-manual-review run is required, use
`screening.auto_review_external_services --policy baseline_pass`. It approves
positive static indicators when the fresh baseline build, compilation,
integrity checks, and test-count requirements pass. This permits projects whose
build/tests work in the recorded environment while retaining the indicator
categories in the final manifest. It does not prove runtime independence from
the service. A missing scan or failed/incomplete baseline is automatically
excluded because eligibility was not established. Use `--policy strict_static`
for the narrower policy that approves only `none_detected`.

Use `screening.classify_free_fix_logs` to refine saved failures without
rerunning Maven. It identifies known JaCoCo/class-file instrumentation failures
as `infrastructure_blocked`; those are not labeled `not_too_easy`.

Example commands for a fresh evidence run:

```powershell
python -m screening.rescan_external_services `
  --input .\data\experiment_candidates_evidence_round1.csv `
  --output .\data\experiment_candidates_evidence_round1_corrected.csv `
  --findings .\data\external_service_scan_findings_round2.csv `
  --review-worklist .\data\external_service_review_worklist_round2.csv

python -m screening.classify_free_fix_logs `
  --input .\data\experiment_candidates_evidence_round1_corrected.csv `
  --output .\data\experiment_candidates_evidence_round2.csv

python -m screening.auto_review_external_services `
  --candidates .\data\experiment_candidates_evidence_round2.csv `
  --worklist .\data\external_service_review_worklist_round2.csv `
  --output .\data\external_service_review_auto_round3.csv `
  --summary .\data\external_service_auto_review_summary_round3.md `
  --policy baseline_pass

python -m screening.finalize_dataset `
  --input .\data\experiment_candidates_evidence_round2.csv `
  --prefilter .\data\screening_test_results.csv `
  --screening .\data\screening_test_results.csv `
  --external-review .\data\external_service_review_auto_round3.csv `
  --repos-dir .\experiments\candidate_repos_round1 `
  --audit-output .\data\final_validation_audit_round3.csv `
  --final-output .\data\final_experiment_repos_round3.csv `
  --summary-output .\data\finalization_summary_round3.md
```
