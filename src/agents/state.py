"""Typed state carried between nodes in the A3 LangGraph workflow."""

from __future__ import annotations

from typing import TypedDict

from src.rag.retriever import KnowledgeItem, Retriever
from src.schemas import EditSet


class A3State(TypedDict, total=False):
    project: str
    run_no: int
    workspace: str
    original_project: str
    original_test_hashes: dict[str, str]
    runtime: dict[str, object]
    max_attempts: int
    knowledge_token_budget: int
    retriever: Retriever
    scan: dict[str, object]
    context: str
    analysis: dict[str, object]
    plans: list[dict[str, object]]
    current_plan: dict[str, object]
    diagnoses: list[dict[str, object]]
    current_diagnosis: dict[str, object]
    retrieved_items: list[KnowledgeItem]
    retrieval_queries: list[str]
    knowledge_text: str
    retrieved_ids: list[str]
    included_knowledge_ids: list[str]
    retrieval_history: list[dict[str, object]]
    validation_errors: list[str]
    validation_error_history: list[dict[str, object]]
    maven_result: dict[str, object]
    pending_editset: EditSet
    attempt: int
    validation_attempts: int
    attempt_history: list[dict[str, object]]
    repair_history: list[dict[str, object]]
    changed_files: list[str]
    agent_history: list[dict[str, object]]
    terminal_status: str
    terminal_error: str | None
    success: bool
    validation_status: str
    java17_validation: bool
    pom_java_configuration: list[dict[str, object]]
    test_counts: dict[str, object]
    final_maven_result: dict[str, object] | None

