"""Mocked end-to-end tests for the LLM-only A1 migration workflow."""

import shutil
from pathlib import Path

import pytest

from src import contracts
from src.llm.client import AskResult, LLMClientError
from src.migration.engine import DEFAULT_MAX_ATTEMPTS
from src.schemas import EditSet, FileChange


POM_8 = """<project xmlns=\"http://maven.apache.org/POM/4.0.0\">
  <modelVersion>4.0.0</modelVersion>
  <groupId>example</groupId><artifactId>legacy</artifactId><version>1</version>
  <properties><maven.compiler.source>1.8</maven.compiler.source></properties>
</project>
"""
POM_17 = POM_8.replace("1.8", "17")
RUNTIME_17 = {
    "status": "success",
    "java_version": "17.0.21",
    "java_major": 17,
    "vendor": "Eclipse Adoptium",
    "compatible_java17": True,
    "command": ["mvn", "-version"],
    "exit_code": 0,
    "stdout": "Apache Maven\nJava version: 17.0.21, vendor: Eclipse Adoptium",
    "stderr": "",
    "error": None,
}


def _make_project(root: Path) -> Path:
    (root / "src/main/java/example").mkdir(parents=True)
    (root / "src/test/java/example").mkdir(parents=True)
    (root / "pom.xml").write_text(POM_8, encoding="utf-8")
    (root / "src/main/java/example/App.java").write_text(
        "package example; public class App { public String value() { return \"ok\"; } }\n",
        encoding="utf-8",
    )
    (root / "src/test/java/example/AppTest.java").write_text(
        "package example; class AppTest { /* keep read-only */ }\n", encoding="utf-8"
    )
    (root / "src/main/resources").mkdir(parents=True)
    (root / "src/main/resources/app.properties").write_text("mode=legacy\n", encoding="utf-8")
    return root


def _editset(pom: str = POM_17) -> EditSet:
    return EditSet(
        changes=[FileChange(path="pom.xml", new_content=pom, reason="Set Java compiler level to 17")],
        summary="Update compiler configuration",
    )


def _ask_result(output: object, *, call_count: int = 1) -> AskResult:
    return AskResult(output, None, None, call_count, None)


def _maven(*, ok: bool, status: str = "success", errors: list[str] | None = None) -> dict[str, object]:
    return {
        "ok": ok,
        "errors": errors or [],
        "tests_run": 1 if ok else 0,
        "tests_failed": 0 if ok else 1,
        "tests_errored": 0,
        "tests_skipped": 0,
        "failed": 0 if ok else 1,
        "test_counts_source": "surefire_xml",
        "test_report_warnings": [],
        "log": "",
        "command": ["mvn", "--batch-mode", "clean", "test"],
        "exit_code": 0 if ok else 1,
        "stdout": "BUILD SUCCESS" if ok else "",
        "stderr": "",
        "duration_seconds": 0.01,
        "status": status,
    }


def _mock_workspace(monkeypatch, tmp_path, source: Path) -> list[Path]:
    workspaces: list[Path] = []

    def copy_project(_source):
        destination = tmp_path / f"workspace-{len(workspaces) + 1}"
        shutil.copytree(source, destination)
        workspaces.append(destination)
        return destination

    monkeypatch.setattr(contracts, "copy_project", copy_project)
    monkeypatch.setattr(contracts, "inspect_maven_runtime", lambda _workspace: dict(RUNTIME_17))
    return workspaces


def test_first_attempt_migrates_using_shared_components_and_preserves_original(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    original_pom = (source / "pom.xml").read_bytes()
    original_test = (source / "src/test/java/example/AppTest.java").read_bytes()
    workspaces = _mock_workspace(monkeypatch, tmp_path, source)
    prompts: list[str] = []
    monkeypatch.setattr(contracts, "ask_with_usage", lambda prompt, **_: prompts.append(prompt) or _ask_result(_editset()))
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: _maven(ok=True))
    monkeypatch.setattr(contracts, "search", lambda *_args, **_kwargs: pytest.fail("A1 must not use RAG"))
    monkeypatch.setattr(contracts, "get_knowledge", lambda *_args, **_kwargs: pytest.fail("A1 must not use RAG"))

    result = contracts.run_migration(str(source), "A1", 1)

    assert result["success"] is True
    assert result["status"] == "success"
    assert result["attempts"] == result["validation_attempts"] == 1
    assert result["llm_call_count"] == 1
    assert result["prompt_tokens"] is None
    assert result["completion_tokens"] is None
    assert result["total_tokens"] is None
    assert result["maven_execution_seconds"] >= 0
    assert result["started_at"] and result["ended_at"]
    assert result["duration_seconds"] >= 0
    assert result["retrieval_history"] == []
    assert len(result["attempt_history"]) == 1
    assert result["attempt_history"][0]["summary"] == "Update compiler configuration"
    assert result["changed_files"] == ["pom.xml"]
    assert result["maven_runtime"]["java_version"] == "17.0.21"
    assert result["pom_java_configuration"][0]["source"] == "17"
    assert result["java17_validation"] is True
    assert result["attempt_history"][0]["maven_runtime"]["java_major"] == 17
    assert result["attempt_history"][0]["pom_java_configuration"][0]["source"] == "17"
    assert result["attempt_history"][0]["tests_run"] == 1
    assert result["attempt_history"][0]["tests_failed"] == 0
    assert result["attempt_history"][0]["tests_errored"] == 0
    assert result["attempt_history"][0]["tests_skipped"] == 0
    assert result["test_counts"] == {
        "tests_run": 1,
        "tests_failed": 0,
        "tests_errored": 0,
        "tests_skipped": 0,
        "source": "surefire_xml",
    }
    assert "Java 8 to Java 17" in prompts[0]
    assert "App.java" in prompts[0]
    assert workspaces[0] != source
    assert (source / "pom.xml").read_bytes() == original_pom
    assert (source / "src/test/java/example/AppTest.java").read_bytes() == original_test
    assert (workspaces[0] / "src/main/resources/app.properties").read_text(encoding="utf-8") == "mode=legacy\n"


@pytest.mark.parametrize(
    ("failure_status", "diagnostic"),
    [
        ("failure", "[ERROR] COMPILATION FAILURE App.java:[7,2] cannot find symbol"),
        ("failure", "[ERROR] Tests run: 1, Failures: 1, Errors: 0 - AppTest"),
    ],
    ids=["compilation-failure", "test-failure"],
)
def test_failed_validation_is_included_in_repair_prompt(monkeypatch, tmp_path, failure_status, diagnostic):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    prompts: list[str] = []
    responses = iter([_editset(), _editset()])
    monkeypatch.setattr(contracts, "ask_with_usage", lambda prompt, **_: prompts.append(prompt) or _ask_result(next(responses)))
    outcomes = iter([_maven(ok=False, status=failure_status, errors=[diagnostic]), _maven(ok=True)])
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: next(outcomes))

    result = contracts.run_migration(str(source), "A1", 2)

    assert result["success"] is True
    assert result["attempts"] == result["validation_attempts"] == 2
    assert result["attempt_history"][0]["status"] == "validation_failed"
    assert diagnostic in prompts[1]
    assert "Repair proposal (attempt 2 of 4)" in prompts[1]


def test_missing_java_17_setting_is_repaired_even_if_maven_passes(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    prompts: list[str] = []
    responses = iter([EditSet(changes=[], summary="No changes"), _editset()])
    monkeypatch.setattr(contracts, "ask_with_usage", lambda prompt, **_: prompts.append(prompt) or _ask_result(next(responses)))
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: _maven(ok=True))

    result = contracts.run_migration(str(source), "A1", 2)

    assert result["success"] is True
    assert result["attempts"] == result["validation_attempts"] == 2
    assert result["attempt_history"][0]["status"] == "validation_failed"
    assert "Java 17 compiler configuration was not detected" in prompts[1]


def test_stops_after_configured_maximum_attempts(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    ask_count = 0

    def ask(_prompt, **_kwargs):
        nonlocal ask_count
        ask_count += 1
        return _ask_result(_editset())

    monkeypatch.setattr(contracts, "ask_with_usage", ask)
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: _maven(ok=False, status="failure", errors=["compile failed"]))

    result = contracts.run_migration(str(source), "A1", 7)

    assert DEFAULT_MAX_ATTEMPTS == 4
    assert ask_count == result["attempts"] == result["validation_attempts"] == 4
    assert len(result["attempt_history"]) == 4
    assert result["status"] == "max_attempts_reached"
    assert result["success"] is False


def test_attempt_limit_can_be_configured_without_changing_contract(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    monkeypatch.setenv("A1_MAX_ATTEMPTS", "2")
    monkeypatch.setattr(contracts, "ask_with_usage", lambda _prompt, **_: _ask_result(_editset()))
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: _maven(ok=False, status="failure"))

    result = contracts.run_migration(str(source), "A1", 1)

    assert result["attempts"] == result["validation_attempts"] == 2
    assert result["status"] == "max_attempts_reached"


@pytest.mark.parametrize(
    ("response", "expected_status"),
    [("not an edit set", "llm_error"), (LLMClientError("provider unavailable", call_count=2), "llm_error")],
    ids=["invalid-structured-output", "gemini-api-failure"],
)
def test_invalid_or_failed_gemini_response_stops_safely(monkeypatch, tmp_path, response, expected_status):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)

    def ask(_prompt, **_kwargs):
        if isinstance(response, Exception):
            raise response
        return _ask_result(response)

    monkeypatch.setattr(contracts, "ask_with_usage", ask)
    maven_calls: list[bool] = []
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: maven_calls.append(True) or _maven(ok=True))

    result = contracts.run_migration(str(source), "A1", 1)

    assert result["status"] == expected_status
    assert result["attempts"] == 0
    assert result["llm_call_count"] == getattr(response, "call_count", 1)
    assert result["validation_attempts"] == 0
    assert not maven_calls


def test_editor_rejection_stops_without_running_maven(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    monkeypatch.setattr(contracts, "ask_with_usage", lambda _prompt, **_: _ask_result(_editset()))
    monkeypatch.setattr(
        contracts,
        "apply_edits",
        lambda *_: {"success": False, "rejected_changes": [{"path": "pom.xml", "reason": "rejected"}], "errors": []},
    )
    maven_calls: list[bool] = []
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: maven_calls.append(True) or _maven(ok=True))

    result = contracts.run_migration(str(source), "A1", 1)

    assert result["status"] == "edit_rejected"
    assert "rejected" in result["error"]
    assert not maven_calls


def test_test_files_are_read_only_even_if_llm_proposes_changes(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    test_path = "src/test/java/example/AppTest.java"
    change = FileChange(path=test_path, new_content="class Changed {}", reason="unsafe")
    monkeypatch.setattr(contracts, "ask_with_usage", lambda _prompt, **_: _ask_result(EditSet(changes=[change], summary="bad")))
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: pytest.fail("Maven must not run"))

    result = contracts.run_migration(str(source), "A1", 1)

    assert result["status"] == "edit_rejected"
    assert (source / test_path).read_text(encoding="utf-8").endswith("keep read-only */ }\n")


def test_pom_cannot_disable_maven_test_execution(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    skipping_pom = POM_17.replace(
        "<properties>", "<properties><maven.test.skip>true</maven.test.skip>"
    )
    monkeypatch.setattr(contracts, "ask_with_usage", lambda _prompt, **_: _ask_result(_editset(skipping_pom)))
    monkeypatch.setattr(contracts, "run_maven", lambda *_args, **_kwargs: pytest.fail("Maven must not run"))

    result = contracts.run_migration(str(source), "A1", 1)

    assert result["status"] == "edit_rejected"
    assert "disable Maven tests" in result["error"]


def test_repeated_runs_receive_independent_workspaces(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    workspaces = _mock_workspace(monkeypatch, tmp_path, source)
    monkeypatch.setattr(contracts, "ask_with_usage", lambda _prompt, **_: _ask_result(_editset()))
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: _maven(ok=True))

    first = contracts.run_migration(str(source), "A1", 1)
    second = contracts.run_migration(str(source), "A1", 2)

    assert first["success"] and second["success"]
    assert first["workspace"] != second["workspace"]
    assert workspaces[0] != workspaces[1]


def test_invalid_project_path_returns_clear_workspace_error(monkeypatch, tmp_path):
    missing = tmp_path / "does-not-exist"
    monkeypatch.setattr(contracts, "copy_project", lambda _source: (_ for _ in ()).throw(FileNotFoundError("missing source")))

    result = contracts.run_migration(str(missing), "A1", 1)

    assert result["status"] == "workspace_error"
    assert result["error"].startswith("FileNotFoundError:")
    assert result["attempts"] == 0


def test_incompatible_maven_runtime_is_reported_before_llm_call(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    (source / "pom.xml").write_text(POM_17, encoding="utf-8")
    _mock_workspace(monkeypatch, tmp_path, source)
    runtime = {**RUNTIME_17, "java_version": "11.0.24", "java_major": 11, "compatible_java17": False}
    monkeypatch.setattr(contracts, "inspect_maven_runtime", lambda _workspace: runtime)
    monkeypatch.setattr(contracts, "ask_with_usage", lambda *_args, **_kwargs: pytest.fail("LLM must not run on incompatible Java"))

    result = contracts.run_migration(str(source), "A1", 1)

    assert result["status"] == "runtime_incompatible"
    assert result["maven_runtime"]["java_major"] == 11
    assert result["pom_java_configuration"][0]["source"] == "17"
    assert "requires Maven to run on Java 17" in result["error"]
    assert result["attempts"] == 0


def test_real_workspace_manager_scanner_editor_and_context_are_integrated(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    scratch_root = tmp_path / "scratch"
    scratch_root.mkdir()
    from src import workspace as workspace_module

    monkeypatch.setattr(workspace_module.tempfile, "tempdir", str(scratch_root))
    monkeypatch.setattr(contracts, "inspect_maven_runtime", lambda _workspace: dict(RUNTIME_17))
    monkeypatch.setattr(contracts, "ask_with_usage", lambda _prompt, **_: _ask_result(_editset()))
    monkeypatch.setattr(contracts, "run_maven", lambda *_args, **_kwargs: _maven(ok=True))

    result = contracts.run_migration(str(source), "A1", 3)

    copied = Path(result["workspace"])
    assert result["success"] is True
    assert copied.parent == scratch_root
    assert copied != source
    assert (copied / "pom.xml").read_text(encoding="utf-8") == POM_17
    assert (source / "pom.xml").read_text(encoding="utf-8") == POM_8
