# AI-Driven Legacy Application Modernization Using Multi-Agent RAG

A five-day student project to compare three approaches for modernizing legacy
Java Maven projects from Java 8 to Java 17. The experiment uses the same
project scanning, context, edit, validation, and logging foundations across
all approaches so the comparisons stay understandable and reproducible.

## Architecture and approaches

- **A1 — LLM-only:** one migration role proposes file changes. Validation
  errors can be fed back for a bounded repair loop.
- **A2 — Single-agent RAG:** A1 plus retrieval of relevant Java migration notes
  before the first attempt and after failed attempts.
- **A3 — Multi-agent RAG:** retrieval plus separate analysis, planning,
  migration, and failure diagnosis roles. Validation remains deterministic.

The intended shared flow is: scan a project, prepare context, optionally
retrieve guidance, propose edits, validate with Maven and tests, then record
the attempt. The existing `src/` subpackages are retained for these later
pieces. Day 1 provides only shared data models, typed contracts, and local fake
implementations; no migration is performed yet.

## Repository layout

```text
src/
  schemas.py       Shared Pydantic edit models
  contracts.py     Typed contracts and predictable local fakes
  agents/          Reserved for later orchestration work
  migration/       Reserved for the shared migration workflow
  rag/             Reserved for retrieval work
  scanner/         Reserved for project scanning
  utils/           Reserved for shared utilities
  validator/       Reserved for validation work
  llm/             Gemini client
screening/         MigrationBench candidate screening workflow
rag/cards/         Verified rule cards and the shared card template
paper/             Draft sections and reference tracker
scripts/           Optional live provider checks
data/
  projects/        Placeholder for practice Java projects
  knowledge_base/  Placeholder for migration notes
experiments/       Experiment plans and analysis
results/           Generated results (ignored by Git)
tests/             Offline pytest tests
```

## Setup on Windows

Use Python 3.11 or newer. From the repository root in PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

If PowerShell blocks activation, run `.\.venv\Scripts\python.exe` directly
for the commands below.

## Environment variables

Copy the template if you want a local environment file:

```powershell
Copy-Item .env.example .env
```

Set `GOOGLE_API_KEY` and the model selected by the team in the ignored `.env`
file or shell environment. Never commit a real key. LangChain's Gemini
integration reads `GOOGLE_API_KEY`; the checked-in sample leaves both values
empty rather than choosing a model on the team's behalf. Prompt/response logs
are written under the ignored `results/llm_logs/` directory.

## Tests

Run the offline test suite from the repository root:

```powershell
python -m pytest
```

The pytest tests use mocked Gemini responses and local screening helpers; they
need no API key, Java project, or internet connection. To make an optional live
Gemini request after configuring `.env`, run:

```powershell
python -m scripts.gemini_smoke
```

This smoke test makes a real provider request. It is not part of pytest.

## Day 1 status

- Preserved the existing package folders, data placeholders, experiment
  placeholder, and result placeholder.
- Added `src/schemas.py` with the simplified `FileChange` and `EditSet`
  contract (`changes` and `summary` only).
- Added `src/contracts.py` with typed, deterministic sample functions for all
  three contributors. These fakes do not touch project files, execute Maven,
  call Git, query a vector store, or contact an LLM.
- Added offline schema and contract tests and pytest root-import configuration.
- Added Person A's MigrationBench screening script and an empty
  `repos_candidates.csv` header. Candidate rows and screening outcomes remain
  absent until the team supplies the published dataset and runs screening.
- Added Person B's YAML card template, one source-checked JAXB card with
  unverified implementation details clearly marked, and a Markdown paper
  section structure with Related Work reference tracking. No venue was
  selected, so no venue-specific Overleaf template was copied.
- Added Person C's LangChain Gemini wrapper using the selected `LLM_MODEL`,
  environment-only `GOOGLE_API_KEY`, validated `EditSet` output, token usage,
  prompt/response JSONL logging, retries, mocked tests, and an optional live
  smoke test.
- No retrieval, ChromaDB, LangGraph agents, Java migration loop, or full CLI was
  implemented.

## Pending decisions and next steps

- Supply a reviewed subset from MigrationBench and run candidate screening
  with local JDK 17 and Maven; then record manual service-dependency review and
  practice/final splits from evidence.
- Select the Gemini model in `.env` before running the optional live smoke
  test. Verify current project-level quota and billing arrangements first.
- Select a paper venue before producing an Overleaf project or venue-formatted
  manuscript.
- On Day 2, agree on the scan result shape, scratch workspace behavior, Maven
  result shape, and scoring gates before implementing those real components.
- Then implement and test project copying, Maven execution, Java 17 scoring,
  and result logging; keep the three approaches on the shared pipeline.
- Later days can add the context builder and safe edit applier, then retrieval
  for A2, then the staged A3 workflow and finally the CLI and experiment runner.
- Pin dependency versions in a lock file after the implementation dependencies
  and Python environment are agreed by the team.

## MigrationBench screening

The candidate dataset is not copied into this repository. Download the actual
`test.csv` file from the selected dataset, review a shortlist, then run:

```powershell
python -m screening.screen --input .\data\migrationbench_candidates.csv --output .\repos_candidates.csv
```

The script requires Git, JDK 17, and Maven and records compile status, test
status, Maven duration, observed POM count, and any screening errors. See
[`screening/README.md`](screening/README.md) for source columns and the local
workflow. No candidate has been selected and no build result has been recorded
yet.
