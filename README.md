# AI-Driven Legacy Application Modernization Using Multi-Agent RAG

This project compares three approaches for migrating legacy Java Maven
projects from Java 8 to Java 17. All approaches use the same isolated workspace,
project scanning, context preparation, safe file editing, Maven validation, and
experiment logging foundations.

## Approaches

- **A1 — LLM-only:** Gemini proposes edits; failed validation can trigger a
  bounded repair loop.
- **A2 — Single-agent RAG:** A1's workflow with verified migration guidance
  retrieved before migration and again after validation failures.
- **A3 — Multi-agent RAG:** a LangGraph workflow with Analyzer, Retrieval,
  Planner, Migrator, Validator, and Diagnoser stages. Validation remains
  deterministic and uses the same Maven and test-integrity checks.

The shared experiment runner calls each approach through one controller and
writes recoverable raw records, normalized CSV results, and per-approach
summaries. A2 and A3 use the built-in Chroma retriever by default; callers may
still inject a custom implementation of `src.rag.retriever.Retriever`.

## Setup

Use Python 3.11 or newer. In PowerShell from the repository root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env  # only when .env does not already exist
```

Set `GOOGLE_API_KEY` and select the team's Gemini model in the ignored `.env`
file for migration-agent text generation. Knowledge-base embeddings are
computed locally with the configured Hugging Face model; the first build needs
Hugging Face Hub access to download model weights, which are then cached.
Gemini logs are written under the ignored `results/llm_logs/` directory; the
key is not written to experiment metadata.

## Build and query the knowledge base

After the verified rule cards and official source manifest are ready, build the
local Chroma index and try a query:

```powershell
python -m scripts.build_knowledge_base
python -m scripts.search_knowledge_base "JAXB classes missing on Java 17"
```

Building fetches the official pages in `rag/documents/sources.yaml` and embeds
their text locally with `BAAI/bge-small-en-v1.5`. The generated database is
stored under `data/knowledge_base/chroma/` and is excluded from Git. A2/A3 fail
fast with setup guidance if that database, Chroma, the Sentence Transformers
package, or the model files are unavailable.

## Run a comparative experiment

Create a JSON configuration based on
[`experiments/experiment.example.json`](experiments/experiment.example.json)
and a project manifest with local checkouts:

```csv
project_id,path,repository_url,commit
legacy-app,../checkouts/legacy-app,https://github.com/example/legacy-app,0123456789abcdef
```

Then run all three approaches with the built-in Chroma retriever:

```powershell
python -m experiments.runner --config .\experiments\experiment.json
```

For a compatible custom backend, pass
`--retriever your_package.retrievers:create_retriever`. Project paths resolve
relative to the manifest. The runner does not clone or modify source checkouts;
each approach creates its own isolated workspace. Use a new `experiment_id`
for a fresh set of repetitions. Reusing the same ID and configuration resumes
completed or interrupted work without replacing raw records.

Each run writes `experiment.json`, `raw_results.jsonl`,
`normalized_results.csv`, `summary_by_approach.csv`, and `checkpoint.json` under
`results/<experiment_id>/`. The summary is descriptive and does not perform
statistical significance tests.

## Repository map

- `src/llm/`: structured Gemini client with retry and token-usage logging.
- `src/migration/`: shared A1/A2 migration loop, context, and safe edit logic.
- `src/approaches/` and `src/agents/`: A2/A3 entry points and LangGraph stages.
- `src/rag/`: Chroma build/search implementation and retriever adapter.
- `src/scanner/`, `src/validator/`, `src/workspace.py`: scan, Maven/test
  validation, and isolated project copies.
- `experiments/`: common A1/A2/A3 runner and configuration.
- `screening/`, `data/`: MigrationBench candidate screening and dataset audits.
- `rag/cards/`, `rag/documents/`: reviewed guidance cards and official source
  manifest.
- `paper/`: Markdown paper sections and reference audit.

## Current implementation notes

The A1/A2/A3 application code and shared experiment controller are implemented.
The runner now connects A2/A3 to the local Chroma backend automatically while
preserving custom retriever injection. Actual comparative results still require
a built knowledge base, network access to Gemini and source pages, and finalized
local project checkouts. See `experiments/README.md` and
`data/knowledge_base/README.md` for the operational details.

The offline tests use mocked Gemini responses and local helpers. Run them with:

```powershell
python -m pytest
```

The optional live provider smoke test is:

```powershell
python -m scripts.gemini_smoke
```
