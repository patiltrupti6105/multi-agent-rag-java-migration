"""Offline integration tests for the A3 LangGraph migration workflow."""

from __future__ import annotations

import shutil

import pytest

from src import contracts
from src.agents.schemas import A3Analysis, A3Diagnosis, A3EditSet, A3MigrationPlan
from src.approaches import multi_rag
from src.llm.client import AskResult
from src.rag.retriever import KnowledgeItem
from tests.test_a1_migration import POM_17, RUNTIME_17, _editset, _make_project, _maven


class FakeRetriever:
    def __init__(self):
        self.queries: list[str] = []

    def retrieve(self, query: str, *, k: int = 5):
        self.queries.append(query)
        return [KnowledgeItem("rule-17", "reviewed Java guide", "Use the Maven compiler release 17.", 0.8)][:k]


def _outputs(pom: str = POM_17):
    return {
        A3Analysis: A3Analysis(
            summary="Compiler configuration is the migration focus.",
            risks=["Java 8 compiler configuration"],
            relevant_files=["pom.xml"],
            dependency_issues=[],
            configuration_issues=["Set Java target to 17"],
        ),
        A3MigrationPlan: A3MigrationPlan(
            summary="Update Maven compiler settings.",
            steps=[{
                "title": "Set compiler level",
                "rationale": "Java 17 is required.",
                "files": ["pom.xml"],
                "change_description": "Set compiler source to 17.",
                "depends_on": [],
            }],
            validation_focus=["Run Maven tests on Java 17"],
        ),
        A3EditSet: A3EditSet(
            changes=_editset(pom).changes,
            summary="Set the compiler level to 17.",
            used_knowledge_ids=["rule-17"],
        ),
        A3Diagnosis: A3Diagnosis(
            summary="The compile error is caused by a missing symbol.",
            error_signatures=["cannot find symbol"],
            likely_causes=["The previous source edit is incomplete."],
            affected_files=["src/main/java/example/App.java"],
            repair_recommendations=["Resolve the reported symbol."],
        ),
    }


def _setup(monkeypatch, tmp_path, *, maven_results=None, outputs=None, retriever=None):
    source = _make_project(tmp_path / "source")
    workspaces = []

    def copy_project(_source):
        workspace = tmp_path / f"workspace-{len(workspaces) + 1}"
        shutil.copytree(source, workspace)
        workspaces.append(workspace)
        return workspace

    monkeypatch.setattr(contracts, "copy_project", copy_project)
    monkeypatch.setattr(contracts, "inspect_maven_runtime", lambda _workspace: dict(RUNTIME_17))
    outcomes = iter(maven_results or [_maven(ok=True)])
    monkeypatch.setattr(contracts, "run_maven", lambda *_args, **_kwargs: next(outcomes))
    response_by_schema = outputs or _outputs()
    prompts: list[tuple[type, str]] = []

    def ask(prompt: str, *, schema):
        prompts.append((schema, prompt))
        output = response_by_schema[schema]
        return AskResult(output, 20, 8, 1, 28, ({"attempt": 1, "tokens_in": 20, "tokens_out": 8, "tokens_total": 28},))

    monkeypatch.setattr("src.agents.common.ask_with_usage", ask)
    return source, retriever or FakeRetriever(), prompts, workspaces


def test_a3_success_has_shared_result_shape_and_complete_agent_metrics(monkeypatch, tmp_path):
    source, retriever, prompts, _ = _setup(monkeypatch, tmp_path)

    result = multi_rag.run_multi_rag_migration(str(source), 2, retriever)

    assert result["success"] is True
    assert result["approach"] == "A3"
    assert result["attempts"] == result["validation_attempts"] == 1
    assert result["llm_call_count"] == 3
    assert result["prompt_tokens"] == 60
    assert result["completion_tokens"] == 24
    assert result["total_tokens"] == 84
    assert result["maven_execution_seconds"] >= 0
    assert result["started_at"] and result["ended_at"]
    assert all(key in result for key in (
        "project", "run_no", "success", "status", "attempts", "validation_attempts",
        "workspace", "changed_files", "final_maven_result", "maven_runtime",
        "pom_java_configuration", "java17_validation", "test_counts", "validation_status",
        "attempt_history", "duration_seconds", "error",
    ))
    assert result["java17_validation"] is True
    assert result["analysis"]["summary"] == "Compiler configuration is the migration focus."
    assert result["plans"][0]["steps"][0]["files"] == ["pom.xml"]
    assert result["retrieval_history"][0]["retrieved_ids"] == ["rule-17"]
    assert result["retrieval_history"][0]["included_knowledge_ids"] == ["rule-17"]
    assert result["attempt_history"][0]["model_reported_used_knowledge_ids"] == ["rule-17"]
    assert [schema for schema, _ in prompts] == [A3Analysis, A3MigrationPlan, A3EditSet]
    assert "rule-17" in prompts[1][1] and "rule-17" in prompts[2][1]
    assert [event["agent"] for event in result["agent_history"]] == ["Analyzer", "Planner", "Migrator"]
    assert result["agent_token_usage"]["Analyzer"]["tokens_total"] == 28
    assert result["agent_token_usage"]["Diagnoser"]["llm_call_count"] == 0
    assert result["aggregate_token_usage"]["tokens_total"] == 84
    assert result["aggregate_token_usage"]["llm_call_count"] == 3


def test_a3_repairs_after_failure_without_reanalyzing_or_counting_agents_as_attempts(monkeypatch, tmp_path):
    source, retriever, prompts, workspaces = _setup(
        monkeypatch,
        tmp_path,
        maven_results=[
            _maven(ok=False, status="failure", errors=["[ERROR] cannot find symbol"]),
            _maven(ok=True),
        ],
    )

    result = multi_rag.run_multi_rag_migration(str(source), 1, retriever)

    assert result["success"] is True
    assert result["attempts"] == result["validation_attempts"] == 2
    assert [event["agent"] for event in result["agent_history"]].count("Analyzer") == 1
    assert [event["agent"] for event in result["agent_history"]].count("Diagnoser") == 1
    assert len([query for query in retriever.queries if "cannot find symbol" in query]) == 1
    assert len(result["retrieval_history"]) == 2
    assert result["diagnoses"][0]["error_signatures"] == ["cannot find symbol"]
    assert result["repair_history"][0]["proposal_attempt"] == 2
    assert result["validation_error_history"][0]["errors"] == ["[ERROR] cannot find symbol"]
    assert result["agent_token_usage"]["Diagnoser"]["tokens_total"] == 28
    assert result["aggregate_token_usage"]["llm_call_count"] == len(result["agent_history"])
    assert len(workspaces) == 1


def test_a3_four_proposal_budget_exhausts_without_an_extra_migrator(monkeypatch, tmp_path):
    monkeypatch.setenv("A1_MAX_ATTEMPTS", "2")
    source, retriever, _, _ = _setup(
        monkeypatch,
        tmp_path,
        maven_results=[
            _maven(ok=False, status="failure", errors=["compile failed"]),
            _maven(ok=False, status="failure", errors=["compile failed again"]),
        ],
    )

    result = multi_rag.run_multi_rag_migration(str(source), 1, retriever)

    assert result["status"] == "max_attempts_reached"
    assert result["attempts"] == 2
    assert result["validation_attempts"] == 2
    assert [event["agent"] for event in result["agent_history"]].count("Migrator") == 2
    assert [event["agent"] for event in result["agent_history"]].count("Diagnoser") == 1
    assert len(result["validation_error_history"]) == 2
    assert len(result["repair_history"]) == 1


def test_a3_default_is_four_migration_proposals(monkeypatch, tmp_path):
    monkeypatch.delenv("A1_MAX_ATTEMPTS", raising=False)
    source, retriever, _, _ = _setup(
        monkeypatch,
        tmp_path,
        maven_results=[
            _maven(ok=False, status="failure", errors=[f"compile failed {attempt}"])
            for attempt in range(4)
        ],
    )

    result = multi_rag.run_multi_rag_migration(str(source), 1, retriever)

    assert result["status"] == "max_attempts_reached"
    assert result["attempts"] == result["validation_attempts"] == 4
    assert [event["agent"] for event in result["agent_history"]].count("Analyzer") == 1
    assert [event["agent"] for event in result["agent_history"]].count("Migrator") == 4
    assert [event["agent"] for event in result["agent_history"]].count("Diagnoser") == 3
    assert len(result["repair_history"]) == 3


def test_a3_preserves_test_hash_and_rejects_test_file_edits(monkeypatch, tmp_path):
    source, _, _, _ = _setup(monkeypatch, tmp_path)
    bad_outputs = _outputs()
    bad_outputs[A3EditSet] = A3EditSet(
        changes=[{
            "path": "src/test/java/example/AppTest.java",
            "new_content": "class AppTest {}",
            "reason": "unsafe",
        }],
        summary="Attempt to edit tests",
    )

    result = _run_with_outputs(monkeypatch, tmp_path / "bad", source, bad_outputs)

    assert result["status"] == "edit_rejected"
    assert result["attempts"] == 1
    assert result["validation_attempts"] == 0
    assert (source / "src/test/java/example/AppTest.java").read_text(encoding="utf-8").endswith("keep read-only */ }\n")


def _run_with_outputs(monkeypatch, tmp_path, source, outputs):
    tmp_path.mkdir(parents=True, exist_ok=True)
    workspaces = []

    def copy_project(_source):
        workspace = tmp_path / "workspace"
        shutil.copytree(source, workspace)
        workspaces.append(workspace)
        return workspace

    monkeypatch.setattr(contracts, "copy_project", copy_project)
    monkeypatch.setattr(contracts, "inspect_maven_runtime", lambda _workspace: dict(RUNTIME_17))
    monkeypatch.setattr(contracts, "run_maven", lambda *_args, **_kwargs: pytest.fail("Maven must not run"))
    monkeypatch.setattr(
        "src.agents.common.ask_with_usage",
        lambda prompt, *, schema: AskResult(outputs[schema], 4, 2),
    )
    return multi_rag.run_multi_rag_migration(str(source), 1, FakeRetriever())


def test_a3_missing_retriever_and_graph_dependency_return_valid_results(monkeypatch, tmp_path):
    missing_retriever = multi_rag.run_multi_rag_migration("not-copied", 1, None)
    assert missing_retriever["status"] == "retriever_unavailable"
    assert missing_retriever["attempt_history"] == []
    assert set(missing_retriever["agent_token_usage"]) == {"Analyzer", "Planner", "Migrator", "Diagnoser"}
    assert missing_retriever["aggregate_token_usage"]["tokens_total"] == 0

    source = _make_project(tmp_path / "source")
    monkeypatch.setattr("src.agents.graph.build_a3_graph", lambda: (_ for _ in ()).throw(ImportError("missing graph")))
    result = multi_rag.run_multi_rag_migration(str(source), 2, FakeRetriever())
    assert result["status"] == "dependency_error"
    assert result["success"] is False
    assert result["attempts"] == 0
    assert result["agent_token_usage"]["Analyzer"]["tokens_total"] == 0
    assert result["aggregate_token_usage"]["llm_call_count"] == 0


def test_a3_agent_exception_is_recorded_and_returns_shared_result(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    workspace = tmp_path / "workspace"
    shutil.copytree(source, workspace)
    monkeypatch.setattr(contracts, "copy_project", lambda _source: workspace)
    monkeypatch.setattr(contracts, "inspect_maven_runtime", lambda _workspace: dict(RUNTIME_17))
    monkeypatch.setattr(
        "src.agents.common.ask_with_usage",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("analyzer unavailable")),
    )

    result = multi_rag.run_multi_rag_migration(str(source), 1, FakeRetriever())

    assert result["status"] == "agent_error"
    assert result["attempts"] == 0
    assert result["agent_history"][0]["agent"] == "Analyzer"
    assert "analyzer unavailable" in result["agent_history"][0]["error"]
    assert result["aggregate_token_usage"]["llm_call_count"] == 0


def test_a3_retriever_exception_terminates_with_retrieval_record(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    workspace = tmp_path / "workspace"
    shutil.copytree(source, workspace)
    monkeypatch.setattr(contracts, "copy_project", lambda _source: workspace)
    monkeypatch.setattr(contracts, "inspect_maven_runtime", lambda _workspace: dict(RUNTIME_17))
    monkeypatch.setattr(
        "src.agents.common.ask_with_usage",
        lambda _prompt, *, schema: AskResult(_outputs()[schema], 4, 2),
    )

    class FailingRetriever:
        def retrieve(self, *_args, **_kwargs):
            raise RuntimeError("retrieval unavailable")

    result = multi_rag.run_multi_rag_migration(str(source), 1, FailingRetriever())

    assert result["status"] == "retrieval_error"
    assert result["attempts"] == 0
    assert len(result["retrieval_history"]) == 1
    assert "retrieval unavailable" in result["retrieval_history"][0]["error"]
