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
