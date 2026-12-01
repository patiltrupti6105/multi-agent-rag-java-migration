# Multi-Agent RAG Java Migration

A multi-agent Retrieval-Augmented Generation (RAG) system for automated Java codebase migration.

## Project Structure

```text
multi-agent-rag-java-migration/
├── src/
│   ├── scanner/       # Repository & AST/dependency scanning
│   ├── migration/     # Migration planning & code transformation
│   ├── rag/           # Knowledge base indexing & retrieval
│   ├── agents/        # Multi-agent orchestration & specialized agents
│   ├── validator/     # Build, test, and migration validation
│   └── utils/         # Shared utilities & configuration helpers
├── data/
│   ├── projects/      # Target Java repositories for migration
│   └── knowledge_base/# Migration guides, API mappings, and docs
├── experiments/       # Evaluation scripts and experimental runs
├── tests/             # Unit and integration tests
├── results/           # Experiment outputs, logs, and metrics
├── README.md
├── requirements.txt
├── .env.example
└── .gitignore
```

## Getting Started

1. Copy `.env.example` to `.env` and fill in your environment variables.
2. Create a virtual environment and install dependencies from `requirements.txt`:
   ```bash
   python -m venv .venv
   pip install -r requirements.txt
   ```
