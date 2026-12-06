"""Cross-approach regression checks for migration and validation contracts."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from src import contracts
from src.agents.schemas import A3Analysis, A3Diagnosis, A3EditSet, A3MigrationPlan
from src.approaches import multi_rag, single_rag
from src.llm.client import AskResult
from src.migration.engine import DEFAULT_MAX_ATTEMPTS
from src.schemas import EditSet, FileChange
from tests.test_a1_migration import POM_17, RUNTIME_17


APPROACHES = ("A1", "A2", "A3")
POM_JAVA_17 = POM_17.replace(
    "</properties>", "<maven.compiler.target>17</maven.compiler.target></properties>"
)
POM_JAVA_8 = POM_JAVA_17.replace(
    "<maven.compiler.source>17", "<maven.compiler.source>1.8"
).replace(
    "<maven.compiler.target>17", "<maven.compiler.target>1.8"
)
TEST_PATH = "src/test/java/example/AppTest.java"


class EmptyRetriever:
    def retrieve(self, query: str, *, k: int = 5):
        del query, k
        return []


def _project(root: Path) -> Path:
    (root / "src/main/java/example").mkdir(parents=True)
    (root / "src/test/java/example").mkdir(parents=True)
    (root / "pom.xml").write_text(POM_JAVA_8, encoding="utf-8")
    (root / "src/main/java/example/App.java").write_text(
        "package example; class App {}\n", encoding="utf-8"
    )
    (root / TEST_PATH).write_text(
        "package example; class AppTest { /* protected */ }\n", encoding="utf-8"
    )
    return root


def _maven_result(*, ok: bool) -> dict[str, object]:
    return {
        "ok": ok,
        "errors": [] if ok else ["[ERROR] test or compilation failure"],
        "tests_run": 1,
        "tests_failed": 0 if ok else 1,
        "tests_errored": 0,
        "tests_skipped": 0,
        "failed": 0 if ok else 1,
        "test_counts_source": "surefire_xml",
        "test_report_warnings": [],
        "log": "",
        "command": ["mvn", "--batch-mode", "clean", "test"],
        "exit_code": 0 if ok else 1,
        "stdout": "BUILD SUCCESS" if ok else "BUILD FAILURE",
        "stderr": "",
        "duration_seconds": 0.01,
        "status": "success" if ok else "failure",
    }


def _editset(*, pom: str = POM_17, edit_test: bool = False) -> EditSet:
    path = TEST_PATH if edit_test else "pom.xml"
    content = "modified test" if edit_test else pom
    return EditSet(
        changes=[FileChange(path=path, new_content=content, reason="contract test proposal")],
        summary="Contract test proposal",
    )


def _agent_outputs(*, pom: str = POM_17, edit_test: bool = False):
    return {
        A3Analysis: A3Analysis(summary="Analysis", relevant_files=["pom.xml"]),
        A3MigrationPlan: A3MigrationPlan(
            summary="Plan",
            steps=[{
                "title": "Update compiler level",
                "rationale": "The project must target Java 17.",
                "files": ["pom.xml"],
                "change_description": "Set compiler source and target to 17.",
                "depends_on": [],
            }],
        ),
        A3EditSet: A3EditSet(
            changes=_editset(pom=pom, edit_test=edit_test).changes,
            summary="Migration proposal",
        ),
        A3Diagnosis: A3Diagnosis(summary="Validation failed", likely_causes=["Mocked failure"]),
    }


def _install_mocks(
    monkeypatch,
    tmp_path: Path,
    *,
    maven_ok: bool,
    pom: str,
    edit_test: bool = False,
    mutate_test_on_maven: bool = False,
):
    source = _project(tmp_path / "source")
    temp_root = tmp_path / "isolated-workspaces"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    monkeypatch.delenv("A1_MAX_ATTEMPTS", raising=False)
    monkeypatch.setattr(contracts, "inspect_maven_runtime", lambda _workspace: dict(RUNTIME_17))
    maven_calls: list[tuple[str, str, int]] = []

    def run_maven(workspace, goal, timeout=600):
        maven_calls.append((str(workspace), goal, timeout))
        if mutate_test_on_maven:
            (Path(workspace) / TEST_PATH).write_text("changed during Maven", encoding="utf-8")
        return _maven_result(ok=maven_ok)

    monkeypatch.setattr(contracts, "run_maven", run_maven)
    proposal = _editset(pom=pom, edit_test=edit_test)
    responses = _agent_outputs(pom=pom, edit_test=edit_test)
    llm_calls: list[type] = []

    def ask_agent(_prompt: str, *, schema):
        llm_calls.append(schema)
        output = responses[schema]
        return AskResult(output, 5, 2, 1, 7, ({"attempt": 1, "tokens_in": 5, "tokens_out": 2, "tokens_total": 7},))

    monkeypatch.setattr("src.agents.common.ask_with_usage", ask_agent)
    monkeypatch.setattr(
        contracts,
        "ask_with_usage",
        lambda _prompt, *, schema=EditSet: AskResult(
            proposal if schema is EditSet else schema.model_validate(proposal.model_dump()),
            5,
            2,
            1,
            7,
            ({"attempt": 1, "tokens_in": 5, "tokens_out": 2, "tokens_total": 7},),
        ),
    )
    return source, maven_calls, llm_calls


def _run(approach: str, source: Path, run_no: int, retriever: EmptyRetriever | None = None):
    if approach == "A1":
        return contracts.run_migration(str(source), "A1", run_no)
    if approach == "A2":
        return single_rag.run_migration(str(source), run_no, retriever or EmptyRetriever())
    return multi_rag.run_migration(str(source), run_no, retriever or EmptyRetriever())


@pytest.mark.parametrize("approach", APPROACHES)
def test_approaches_return_common_typed_fields_and_preserve_specific_metadata(
    monkeypatch, tmp_path, approach
):
    source, _, _ = _install_mocks(monkeypatch, tmp_path, maven_ok=True, pom=POM_JAVA_17)

    result = _run(approach, source, 7)

    assert result["success"] is True, result
    assert result["status"] == "success"
    assert result["approach"] == approach
    assert result["run_no"] == 7
    expected_types = {
        "project": str,
        "project_id": str,
        "approach": str,
        "run_no": int,
        "success": bool,
        "status": str,
        "attempts": int,
        "validation_attempts": int,
        "workspace": str,
        "changed_files": list,
        "final_maven_result": dict,
        "maven_runtime": dict,
        "pom_java_configuration": list,
        "java17_validation": bool,
        "test_counts": dict,
        "validation_status": str,
        "attempt_history": list,
        "retrieval_history": list,
        "duration_seconds": (int, float),
        "started_at": str,
        "ended_at": str,
        "llm_call_count": int,
        "prompt_tokens": (int, type(None)),
        "completion_tokens": (int, type(None)),
        "total_tokens": (int, type(None)),
        "maven_execution_seconds": (int, float),
        "error": type(None),
    }
    for field, expected in expected_types.items():
        assert field in result, f"{approach} missing common field {field}"
        assert isinstance(result[field], expected), f"{approach}.{field} has unexpected type"
    assert result["java17_validation"] is True
    assert result["attempts"] == result["validation_attempts"] == 1
    if approach == "A1":
        assert result["retrieval_history"] == []
    elif approach == "A2":
        assert result["retrieval_history"]
        assert "retrieval_backend" in result
    else:
        assert result["analysis"] and result["plans"] and result["agent_history"]
        assert result["agent_token_usage"] and result["aggregate_token_usage"]


@pytest.mark.parametrize("approach", APPROACHES)
def test_approaches_apply_the_same_maven_failure_contract(monkeypatch, tmp_path, approach):
    source, maven_calls, _ = _install_mocks(monkeypatch, tmp_path, maven_ok=False, pom=POM_JAVA_17)
    monkeypatch.setenv("A1_MAX_ATTEMPTS", "1")

    result = _run(approach, source, 1)

    assert result["success"] is False
    assert result["status"] == "max_attempts_reached"
    assert result["validation_status"] == "failure"
    assert result["attempts"] == result["validation_attempts"] == 1
    assert len(maven_calls) == 1
    assert maven_calls[0][1:] == ("clean test", 600)


@pytest.mark.parametrize("approach", APPROACHES)
def test_maven_success_without_java17_configuration_is_not_migration_success(
    monkeypatch, tmp_path, approach
):
    source, _, _ = _install_mocks(monkeypatch, tmp_path, maven_ok=True, pom=POM_JAVA_8)
    monkeypatch.setenv("A1_MAX_ATTEMPTS", "1")

    result = _run(approach, source, 1)

    assert result["success"] is False
    assert result["status"] == "max_attempts_reached"
    assert result["validation_status"] == "java_level_not_17"
    assert result["java17_validation"] is False


@pytest.mark.parametrize("approach", APPROACHES)
def test_all_approaches_reject_test_edits_before_maven_and_preserve_test_bytes(
    monkeypatch, tmp_path, approach
):
    source, maven_calls, _ = _install_mocks(
        monkeypatch, tmp_path, maven_ok=True, pom=POM_JAVA_17, edit_test=True
    )
    original_test = (source / TEST_PATH).read_bytes()

    result = _run(approach, source, 1)

    assert result["success"] is False
    assert result["status"] == "edit_rejected"
    assert result["attempts"] == 1
    assert result["validation_attempts"] == 0
    assert maven_calls == []
    assert (source / TEST_PATH).read_bytes() == original_test


@pytest.mark.parametrize("approach", APPROACHES)
def test_all_approaches_detect_test_hash_changes_during_maven(
    monkeypatch, tmp_path, approach
):
    source, _, _ = _install_mocks(
        monkeypatch,
        tmp_path,
        maven_ok=True,
        pom=POM_JAVA_17,
        mutate_test_on_maven=True,
    )

    result = _run(approach, source, 1)

    assert result["success"] is False
    assert result["status"] == "test_integrity_failure"
    assert result["validation_attempts"] == 1


def test_each_approach_receives_a_fresh_workspace_for_the_same_project(monkeypatch, tmp_path):
    source, _, _ = _install_mocks(monkeypatch, tmp_path, maven_ok=True, pom=POM_JAVA_17)
    original_pom = (source / "pom.xml").read_bytes()
    results = [_run(approach, source, 3) for approach in APPROACHES]
    workspaces = [Path(result["workspace"]) for result in results]

    assert len({str(path) for path in workspaces}) == len(APPROACHES)
    assert all(path != source for path in workspaces)
    assert all((path / "pom.xml").read_text(encoding="utf-8") == POM_JAVA_17 for path in workspaces)
    assert (source / "pom.xml").read_bytes() == original_pom
    (workspaces[0] / "isolation-marker.txt").write_text("only A1", encoding="utf-8")
    assert not (workspaces[1] / "isolation-marker.txt").exists()
    assert not (workspaces[2] / "isolation-marker.txt").exists()


def test_all_approaches_use_four_proposals_without_counting_agent_calls(monkeypatch, tmp_path):
    source, maven_calls, llm_calls = _install_mocks(
        monkeypatch, tmp_path, maven_ok=False, pom=POM_JAVA_17
    )

    results = [_run(approach, source, 4) for approach in APPROACHES]

    assert DEFAULT_MAX_ATTEMPTS == 4
    assert [result["attempts"] for result in results] == [4, 4, 4]
    assert [result["validation_attempts"] for result in results] == [4, 4, 4]
    assert [len(result["attempt_history"]) for result in results] == [4, 4, 4]
    assert len(maven_calls) == 12
    a3_agents = [event["agent"] for event in results[2]["agent_history"]]
    assert a3_agents.count("Analyzer") == 1
    assert a3_agents.count("Migrator") == 4
    assert a3_agents.count("Diagnoser") == 3
    assert a3_agents.count("Planner") == 4
    assert len(llm_calls) == 12
