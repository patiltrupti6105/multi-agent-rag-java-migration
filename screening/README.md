# MigrationBench candidate screening

`repos_candidates.csv` is a header-only results template. No repository names,
commits, or screening results have been added. Supply the published
MigrationBench CSV as input; the source dataset is
[`AmazonScience/migration-bench-java-selected`](https://huggingface.co/datasets/AmazonScience/migration-bench-java-selected).
Its `test.csv` rows provide `repo`, `base_commit`, the dataset metrics, and
`license`, which the screen uses without fabricating candidate metadata.

## Prepare an input file

Download `test.csv` from the Hugging Face dataset page into a local folder.
For example, in PowerShell:

```powershell
Invoke-WebRequest `
  -Uri "https://huggingface.co/datasets/AmazonScience/migration-bench-java-selected/resolve/main/test.csv" `
  -OutFile ".\data\migrationbench_test.csv"
```

The screening script needs Git, JDK 17 and Maven 3.9 or newer on `PATH`; Maven
must also report that it is running under Java 17. It clones each supplied repository at
its pinned `base_commit` into a temporary directory and runs `mvn -B test` with
a five-minute timeout. Start with a reviewed shortlist of about 15 actual
dataset rows rather than automatically running all 300 rows.

```powershell
python -m screening.screen --input .\data\migrationbench_test.csv --output .\repos_candidates.csv
```

Use `--limit N` to screen only the first N rows of the file you supplied. The
script records separate compile and test statuses, Maven build duration,
observed POM count, errors when available, and a mechanical recommendation.
The output also has blank `external_services_review` and `manual_split` columns
for the team to complete from evidence. The recommendation does not assign
practice/final splits or replace review of database and external-service
requirements; those decisions remain manual.

The initial workspace has no dataset checkout or benchmark results. Java 17
and Git are present in the current execution environment; Maven is not
installed, so screening cannot be run here. Run screening after obtaining the
dataset and installing Maven locally. Reruns overwrite the selected output CSV.
