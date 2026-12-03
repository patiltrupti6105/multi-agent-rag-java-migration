"""Tests for safe application of complete-file EditSet changes."""

from pathlib import Path

import pytest

from src.contracts import apply_edits
from src.schemas import EditSet


def _editset(*changes: tuple[str, str]) -> EditSet:
    return EditSet(
        changes=[
            {"path": path, "new_content": content, "reason": "test replacement"}
            for path, content in changes
        ],
        summary="Apply test edits",
    )


def test_replaces_existing_file_with_utf8_content(tmp_path: Path) -> None:
    target = tmp_path / "src/main/java/App.java"
    target.parent.mkdir(parents=True)
    target.write_text("class App {}", encoding="utf-8")
    content = "class App { String greeting = \"こんにちは 🌍\"; }\n"

    result = apply_edits(tmp_path, _editset(("src/main/java/App.java", content)))

    assert target.read_text(encoding="utf-8") == content
    assert result["success"] is True
    assert result["applied"] is True
    assert result["changed_files"] == ["src/main/java/App.java"]
    assert result["rejected_changes"] == []
    assert result["paths"] == ["src/main/java/App.java"]


def test_creates_new_files_and_parent_directories(tmp_path: Path) -> None:
    result = apply_edits(
        tmp_path,
        _editset(("src/main/resources/config/i18n.properties", "welcome=добро пожаловать\n")),
    )

    target = tmp_path / "src/main/resources/config/i18n.properties"
    assert target.read_text(encoding="utf-8") == "welcome=добро пожаловать\n"
    assert result["changed_files"] == ["src/main/resources/config/i18n.properties"]


def test_applies_multiple_file_changes(tmp_path: Path) -> None:
    (tmp_path / "A.java").write_text("old A", encoding="utf-8")
    (tmp_path / "B.java").write_text("old B", encoding="utf-8")

    result = apply_edits(tmp_path, _editset(("A.java", "new A"), ("B.java", "new B")))

    assert (tmp_path / "A.java").read_text(encoding="utf-8") == "new A"
    assert (tmp_path / "B.java").read_text(encoding="utf-8") == "new B"
    assert result["changed_files"] == ["A.java", "B.java"]
    assert result["success"] is True


@pytest.mark.parametrize("unsafe_path", ["/tmp/outside.txt", "C:\\outside.txt", "\\\\server\\share\\file"])
def test_rejects_absolute_paths(tmp_path: Path, unsafe_path: str) -> None:
    result = apply_edits(tmp_path, _editset((unsafe_path, "unsafe")))

    assert result["success"] is False
    assert result["changed_files"] == []
    assert result["rejected_changes"][0]["path"] == unsafe_path
    assert "Absolute" in result["rejected_changes"][0]["reason"]


@pytest.mark.parametrize("unsafe_path", ["../outside.txt", "nested/../../outside.txt", r"nested\..\..\outside.txt"])
def test_rejects_parent_directory_traversal(tmp_path: Path, unsafe_path: str) -> None:
    result = apply_edits(tmp_path, _editset((unsafe_path, "unsafe")))

    assert result["success"] is False
    assert result["changed_files"] == []
    assert "traversal" in result["rejected_changes"][0]["reason"]


def test_rejects_symlink_escape_without_changing_outside_target(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    protected = outside / "protected.txt"
    protected.write_text("unchanged", encoding="utf-8")
    link = workspace / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"directory symlinks are unavailable: {error}")

    result = apply_edits(workspace, _editset(("link/protected.txt", "modified")))

    assert result["success"] is False
    assert result["changed_files"] == []
    assert "symlink outside" in result["rejected_changes"][0]["reason"]
    assert protected.read_text(encoding="utf-8") == "unchanged"


def test_rejects_duplicate_targets_deterministically(tmp_path: Path) -> None:
    target = tmp_path / "same.txt"
    target.write_text("original", encoding="utf-8")

    result = apply_edits(tmp_path, _editset(("same.txt", "first"), ("same.txt", "second")))

    assert result["success"] is False
    assert result["changed_files"] == []
    assert len(result["rejected_changes"]) == 2
    assert all("Duplicate target" in rejection["reason"] for rejection in result["rejected_changes"])
    assert target.read_text(encoding="utf-8") == "original"


def test_invalid_edit_set_does_not_partially_modify_files(tmp_path: Path) -> None:
    valid = tmp_path / "valid.txt"
    valid.write_text("before", encoding="utf-8")

    result = apply_edits(
        tmp_path,
        _editset(("valid.txt", "after"), ("../escape.txt", "must not write")),
    )

    assert result["success"] is False
    assert result["changed_files"] == []
    assert len(result["rejected_changes"]) == 1
    assert valid.read_text(encoding="utf-8") == "before"
    assert not (tmp_path.parent / "escape.txt").exists()


def test_original_files_outside_workspace_are_not_modified(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("protected", encoding="utf-8")
    original = workspace / "pom.xml"
    original.write_text("<project />", encoding="utf-8")

    result = apply_edits(workspace, _editset(("pom.xml", "<project><name>new</name></project>")))

    assert result["success"] is True
    assert outside.read_text(encoding="utf-8") == "protected"
    assert original.read_text(encoding="utf-8") == "<project><name>new</name></project>"


def test_invalid_workspace_returns_structured_failure(tmp_path: Path) -> None:
    result = apply_edits(tmp_path / "missing", _editset(("pom.xml", "<project />")))

    assert result["success"] is False
    assert result["applied"] is False
    assert result["changed_files"] == []
    assert result["rejected_changes"][0]["path"] == "pom.xml"
    assert "Invalid workspace" in result["rejected_changes"][0]["reason"]


def test_rejects_workspace_root_as_target(tmp_path: Path) -> None:
    result = apply_edits(tmp_path, _editset((".", "not a file")))

    assert result["success"] is False
    assert result["changed_files"] == []
    assert "identify a file" in result["rejected_changes"][0]["reason"]
