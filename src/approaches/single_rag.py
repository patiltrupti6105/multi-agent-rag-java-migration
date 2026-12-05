"""A2: single-agent Java migration with injected knowledge retrieval."""

from __future__ import annotations

from src.migration.engine import DEFAULT_KNOWLEDGE_TOKEN_BUDGET
from src.rag.retriever import Retriever


def run_single_rag_migration(
    project: str,
    run_no: int,
    retriever: Retriever,
    *,
    knowledge_token_budget: int = DEFAULT_KNOWLEDGE_TOKEN_BUDGET,
) -> dict[str, object]:
    """Run A2 using the same workspace and validation loop as A1."""
    from src.migration.engine import run_migration

    return run_migration(
        project,
        "A2",
        run_no,
        retriever=retriever,
        knowledge_token_budget=knowledge_token_budget,
    )


def run_migration(
    project: str,
    run_no: int,
    retriever: Retriever,
    *,
    knowledge_token_budget: int = DEFAULT_KNOWLEDGE_TOKEN_BUDGET,
) -> dict[str, object]:
    """Alias that gives the approach module a consistent public entry point."""
    return run_single_rag_migration(
        project, run_no, retriever, knowledge_token_budget=knowledge_token_budget
    )

