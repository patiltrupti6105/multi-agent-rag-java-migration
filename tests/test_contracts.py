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
        "run_migration": ["project", "approach", "run_no"],
    }

    assert {name: list(signature(getattr(contracts, name)).parameters) for name in expected} == expected
    assert signature(contracts.run_maven).parameters["timeout"].default == 600
    assert signature(contracts.search).parameters["k"].default == 5


def test_person_a_fake_implementations_are_predictable() -> None:
    assert contracts.copy_project("demo") == contracts.copy_project("demo")
    assert contracts.copy_project("demo").as_posix() == "fake_workspace/demo"
    assert contracts.run_maven("workspace", "test") == {
        "ok": True,
        "errors": [],
        "tests_run": 3,
        "failed": 0,
        "log": "[INFO] Fake Maven run completed successfully.",
    }
    score = contracts.score("workspace", "original", 3)
    assert score == {"compiled": True, "tests_pass": True, "untouched": True, "success": True}
    assert contracts.git_diff("workspace") == ""

    row = contracts.log_row("demo", "A1", 1, 0, score, 10, 20, 1.5, ["rule-1"])
    assert row["project"] == "demo"
    assert row["approach"] == "A1"
    assert row["retrieved_ids"] == ["rule-1"]


def test_person_b_fake_implementations_are_predictable() -> None:
    scan = contracts.scan_project("workspace")
    assert scan == {"files": ["pom.xml", "src/main/java/App.java"], "risk_signals": []}

    editset = EditSet(
        changes=[{"path": "pom.xml", "new_content": "<project />", "reason": "Example"}],
        summary="Sample",
    )
    assert contracts.apply_edits("workspace", editset) == {
        "applied": False,
        "paths": ["pom.xml"],
        "message": "Stub only; no files were changed.",
    }
    assert contracts.search("query") == [("sample-rule-001", "Sample Java migration guidance.")]
    assert contracts.search("query", k=0) == []
    assert contracts.get_knowledge(["error"]) == [
        ("sample-rule-001", "Sample Java migration guidance.")
    ]


def test_person_c_fake_implementations_are_predictable() -> None:
    editset = contracts.ask("prompt")
    assert isinstance(editset, EditSet)
    assert editset.changes[0].path == "pom.xml"
    assert contracts.build_context("workspace", {}, []) == "Sample project context (stub)."
    assert contracts.run_migration("demo", "A3", 2) == {
        "project": "demo",
        "approach": "A3",
        "run_no": 2,
        "success": False,
        "status": "stub",
    }
