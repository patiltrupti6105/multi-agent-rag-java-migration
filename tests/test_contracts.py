"""Import, signature, and fake behavior tests for contributor contracts."""

from inspect import signature

from src import contracts
from src.schemas import EditSet


def test_required_contract_functions_are_importable() -> None:
    names = {
        "copy_project",
        "run_maven",
        "score",
        "log_row",
        "git_diff",
        "scan_project",
        "apply_edits",
        "search",
        "get_knowledge",
        "ask",
        "build_context",
        "run_migration",
    }

    assert names <= set(vars(contracts))


def test_contract_signatures_have_expected_parameters() -> None:
    expected = {
        "copy_project": ["src"],
        "run_maven": ["workspace", "goal", "timeout"],
        "score": ["workspace", "original", "recorded_tests"],
        "log_row": [
            "project", "approach", "run_no", "attempt", "result", "tokens_in",
            "tokens_out", "seconds", "retrieved_ids",
        ],
        "git_diff": ["workspace"],
        "scan_project": ["workspace"],
        "apply_edits": ["workspace", "editset"],
        "search": ["query", "k"],
        "get_knowledge": ["keywords_or_errors"],
        "ask": ["prompt"],
        "build_context": ["workspace", "scan", "errors"],
        "run_migration": ["project", "approach", "run_no", "retriever", "knowledge_token_budget"],
    }

    assert {name: list(signature(getattr(contracts, name)).parameters) for name in expected} == expected
    assert signature(contracts.run_maven).parameters["timeout"].default == 600
    assert signature(contracts.search).parameters["k"].default == 5


def test_non_maven_contract_fakes_are_predictable() -> None:
    score = contracts.score("workspace", "original", 3)
    assert score == {"compiled": True, "tests_pass": True, "untouched": True, "success": True}
    assert contracts.git_diff("workspace") == ""

    row = contracts.log_row("demo", "A1", 1, 0, score, 10, 20, 1.5, ["rule-1"])
    assert row["project"] == "demo"
    assert row["approach"] == "A1"
    assert row["retrieved_ids"] == ["rule-1"]


def test_scanner_contract_delegates_to_project_scanner(tmp_path) -> None:
    (tmp_path / "src/main/java").mkdir(parents=True)
    (tmp_path / "src/main/java/App.java").write_text("class App {}", encoding="utf-8")

    scan = contracts.scan_project(tmp_path)

    assert scan["files"] == ["src/main/java/App.java"]
    assert scan["main_sources"] == ["src/main/java/App.java"]
    assert any(error.startswith("missing_pom:") for error in scan["errors"])

    assert contracts.search("query") == [("sample-rule-001", "Sample Java migration guidance.")]
    assert contracts.search("query", k=0) == []
    assert contracts.get_knowledge(["error"]) == [
        ("sample-rule-001", "Sample Java migration guidance.")
    ]


def test_llm_and_context_contracts_are_integrated(monkeypatch, tmp_path) -> None:
    expected = EditSet(changes=[], summary="Gemini proposal")
    monkeypatch.setattr(contracts, "_ask", lambda prompt: expected)
    editset = contracts.ask("prompt")
    assert editset is expected
    context = contracts.build_context(tmp_path / "missing", {}, [])
    assert context.startswith("# Project Context")
    assert "Workspace unavailable" in context
    result = contracts.run_migration("demo", "A3", 2)
    assert result["project"] == "demo"
    assert result["approach"] == "A3"
    assert result["run_no"] == 2
    assert result["success"] is False
    assert result["status"] == "unsupported_approach"
