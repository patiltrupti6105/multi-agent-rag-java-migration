# Comparative experiment runner

The runner coordinates existing entry points; importing it does not execute a
migration. Use it only when you intend to start runs. It does not clone
repositories. Supply local project checkouts, which each approach copies into
its own unique temporary workspace.

## Configuration

Copy [`experiment.example.json`](experiment.example.json) to a new file and
replace its experiment ID, model, and `projects.csv` manifest path. The project
manifest must include a local checkout path and may include repository
metadata:

```csv
project_id,path,repository_url,commit
legacy-app,../checkouts/legacy-app,https://github.com/example/legacy-app,0123456789abcdef
```

Paths in a manifest resolve relative to the manifest file. JSON project
manifests are also supported. Existing screening rows with only `repo` and
`base_commit` are not enough to execute; the runner requires an existing local
checkout and will not clone or change the repository.

The `approaches` list accepts `A1`, `A2`, `A3`, or any subset. `run_no` values
start at `first_run_no` and are shared across approaches for each repetition,
so the same project/repetition is comparable. `max_migration_attempts`, model,
and knowledge token budget are applied and recorded for each run. Set
`GOOGLE_API_KEY` through the ignored `.env` or shell environment. The key is
never included in experiment metadata.

When `experiment_id` is omitted from the Python API, the runner derives a
stable ID from the configuration so the same configuration resumes after an
interruption. Supply a new explicit ID to begin a separate experiment with the
same settings.

Selecting A2 or A3 uses the built-in `ChromaRetriever` by default. Build the
local knowledge base first; the runner checks that Chroma, the index, and the
local Hugging Face model are available before creating experiment output. The
model downloads from the Hugging Face Hub on first use and is then cached. The CLI
also accepts an optional Python factory or object reference for a custom
backend:

```powershell
python -m experiments.runner --config .\experiments\experiment.json --retriever your_package.retrievers:create_retriever
```

The built-in adapter maps Chroma result IDs, source provenance, text, and
cosine similarity scores to `src.rag.retriever.KnowledgeItem`. Custom
retrievers must implement the same interface.

The API can also be used with local paths directly:

```python
from experiments.runner import ExperimentConfig, run_experiment

config = ExperimentConfig(
    projects=(r"D:\checkouts\legacy-app",),
    approaches=("A1",),
    repetitions=3,
    experiment_id="study-2026-01",
)
run_experiment(config)
```

## Output and recovery

Each experiment uses a new `results/<experiment_id>/` directory containing:

- `experiment.json`: immutable configuration fingerprint and environment.
- `raw_results.jsonl`: one complete terminal run record per project,
  approach, and run number, including the full approach result.
- `normalized_results.csv`: one row per run with common metrics and compact
  retrieval and per-agent counts. Unknown metrics are empty cells.
- `summary_by_approach.csv`: success rate, means/median, missing counts, and
  failure categories. Averages are blank unless all planned runs for that
  approach have a value for that metric.
- `checkpoint.json`: atomic run state for resuming interrupted experiments.

Reusing an experiment ID with the same configuration skips completed JSONL
records and retries checkpoint entries left in `running` state. A different
configuration under an existing experiment ID is rejected. Results are never
silently replaced: raw records are append-only, while the CSV views are
regenerated atomically from those records. A torn final JSONL append is
discarded while complete records are preserved. The runner uses an exclusive
process lock and retries interrupted runs with fresh approach-managed
workspaces. Workspaces are retained for inspection and are not automatically
deleted.

Summary values are descriptive only; the runner does not perform statistical
significance tests. Do not start comparative runs until the retriever, project
manifest, selected model, and local Java 17/Maven environment are ready.
