"""Validation tests for the shared edit schemas."""

import pytest
from pydantic import ValidationError

from src.schemas import A2EditSet, EditSet, FileChange


def test_file_change_accepts_required_fields() -> None:
    change = FileChange(path="pom.xml", new_content="<project />", reason="Update build")

    assert change.path == "pom.xml"
    assert change.new_content == "<project />"
    assert change.reason == "Update build"


def test_file_change_preserves_complete_replacement_content() -> None:
    content = "\n  class Example { String value = \"é\"; }  \n"

    change = FileChange(path="src/Example.java", new_content=content, reason="Keep exact text")

    assert change.new_content == content


@pytest.mark.parametrize(
    "payload",
    [
        {"new_content": "content", "reason": "because"},
        {"path": "pom.xml", "reason": "because"},
        {"path": "pom.xml", "new_content": "content"},
    ],
)
def test_file_change_requires_each_field(payload: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        FileChange(**payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"path": 42, "new_content": "content", "reason": "because"},
        {"path": "pom.xml", "new_content": 42, "reason": "because"},
        {"path": "pom.xml", "new_content": "content", "reason": []},
    ],
)
def test_file_change_rejects_wrong_field_types(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        FileChange(**payload)


def test_edit_set_accepts_simplified_contract() -> None:
    editset = EditSet(
        changes=[
            {"path": "src/main/App.java", "new_content": "class App {}", "reason": "Example"}
        ],
        summary="Update the example class.",
    )

    assert len(editset.changes) == 1
    assert editset.changes[0].path == "src/main/App.java"
    assert editset.summary == "Update the example class."
    assert set(EditSet.model_fields) == {"changes", "summary"}


def test_a2_edit_set_extends_the_a1_schema_only_with_used_ids() -> None:
    payload = {"changes": [], "summary": "No changes"}

    a1 = EditSet.model_validate(payload)
    a2 = A2EditSet.model_validate(payload)

    assert set(EditSet.model_fields) == {"changes", "summary"}
    assert set(A2EditSet.model_fields) == {"changes", "summary", "used_knowledge_ids"}
    assert a2.used_knowledge_ids == []
    assert a1.model_dump() == {"changes": [], "summary": "No changes"}


@pytest.mark.parametrize(
    "payload",
    [
        {"summary": "No changes"},
        {"changes": []},
        {"changes": "not a list", "summary": "Invalid"},
        {"changes": [], "summary": "   "},
        {"changes": [], "summary": "Valid", "extra_field": "not allowed"},
    ],
)
def test_edit_set_validates_required_fields_types_and_contract(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EditSet(**payload)
