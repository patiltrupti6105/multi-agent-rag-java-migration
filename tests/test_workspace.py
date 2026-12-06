"""Tests for isolated project workspace creation."""

from pathlib import Path
import tempfile

import pytest

from src import workspace as workspace_module
from src.contracts import copy_project
from src.workspace import WorkspaceCreationError


def _sample_project(root: Path) -> Path:
    files = {
        "pom.xml": "<project><artifactId>demo</artifactId></project>\n",
        ".mvn/maven.config": "-Dstyle.color=never\n",
        "mvnw": "#!/bin/sh\necho maven\n",
        "src/main/java/example/App.java": "package example; class App {}\n",
        "src/main/resources/application.properties": "mode=original\n",
        "src/test/java/example/AppTest.java": "package example; class AppTest {}\n",
        "src/test/resources/test.properties": "fixture=kept\n",
        "target/classes/example/App.class": "generated class bytes",
        "build/generated/Generated.java": "class Generated {}\n",
        ".git/config": "[core]\n",
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def _use_temp_root(tmp_path: Path, monkeypatch) -> Path:
    temp_root = tmp_path / "workspace-temp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    return temp_root


def test_copy_project_preserves_project_files_and_original(tmp_path: Path, monkeypatch) -> None:
    temp_root = _use_temp_root(tmp_path, monkeypatch)
    source = _sample_project(tmp_path / "demo project")
    before = {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    }

    destination = copy_project(source)

    assert isinstance(destination, Path)
    assert destination.is_absolute()
    assert destination.parent == temp_root
    assert destination.name.startswith("demo_project-workspace-")
    for relative in (
        "pom.xml",
        ".mvn/maven.config",
        "mvnw",
        "src/main/java/example/App.java",
        "src/main/resources/application.properties",
        "src/test/java/example/AppTest.java",
        "src/test/resources/test.properties",
    ):
        assert (destination / relative).read_bytes() == (source / relative).read_bytes()

    after = {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_copy_project_excludes_build_and_generated_artifacts(tmp_path: Path, monkeypatch) -> None:
    _use_temp_root(tmp_path, monkeypatch)
    source = _sample_project(tmp_path / "demo")

    destination = copy_project(source)

    for relative in ("target", "build", ".git"):
        assert not (destination / relative).exists()


@pytest.mark.parametrize("source_kind", ["missing", "file"])
def test_invalid_sources_raise_clear_workspace_error(
    tmp_path: Path, monkeypatch, source_kind: str
) -> None:
    _use_temp_root(tmp_path, monkeypatch)
    if source_kind == "missing":
        source = tmp_path / "missing-project"
    else:
        source = tmp_path / "not-a-project"
        source.write_text("file", encoding="utf-8")

    with pytest.raises(WorkspaceCreationError, match="Invalid project source|not a directory"):
        copy_project(source)


def test_existing_destination_is_never_overwritten_or_removed(tmp_path: Path, monkeypatch) -> None:
    _use_temp_root(tmp_path, monkeypatch)
    source = _sample_project(tmp_path / "demo")
    existing = tmp_path / "existing-workspace"
    existing.mkdir()
    marker = existing / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(workspace_module.tempfile, "mkdtemp", lambda **_: str(existing))

    with pytest.raises(WorkspaceCreationError, match="existing non-empty destination"):
        copy_project(source)

    assert marker.read_text(encoding="utf-8") == "keep"
    assert (source / "pom.xml").exists()


def test_copy_failure_reports_error_and_removes_partial_workspace(
    tmp_path: Path, monkeypatch
) -> None:
    temp_root = _use_temp_root(tmp_path, monkeypatch)
    source = _sample_project(tmp_path / "demo")
    destination = temp_root / "demo-workspace-partial"

    def allocate_workspace(*, prefix: str) -> str:
        del prefix
        destination.mkdir()
        return str(destination)

    def fail_copy(source_arg, destination_arg, **kwargs):
        del source_arg, kwargs
        (Path(destination_arg) / "partial.txt").write_text("partial", encoding="utf-8")
        raise PermissionError("read denied")

    monkeypatch.setattr(workspace_module.tempfile, "mkdtemp", allocate_workspace)
    monkeypatch.setattr(workspace_module.shutil, "copytree", fail_copy)

    with pytest.raises(WorkspaceCreationError, match="Could not copy project.*read denied"):
        copy_project(source)

    assert not destination.exists()
    assert (source / "pom.xml").exists()


def test_repeated_calls_create_independent_workspaces(tmp_path: Path, monkeypatch) -> None:
    _use_temp_root(tmp_path, monkeypatch)
    source = _sample_project(tmp_path / "demo")

    first = copy_project(source)
    second = copy_project(source)
    (first / "src/main/resources/application.properties").write_text("mode=changed\n", encoding="utf-8")

    assert first != second
    assert first.exists() and second.exists()
    assert (second / "src/main/resources/application.properties").read_text(encoding="utf-8") == "mode=original\n"
    assert (source / "src/main/resources/application.properties").read_text(encoding="utf-8") == "mode=original\n"


def test_workspace_allocation_failure_is_reported(tmp_path: Path, monkeypatch) -> None:
    source = _sample_project(tmp_path / "demo")

    def fail_allocation(**kwargs):
        del kwargs
        raise FileExistsError("destination collision")

    monkeypatch.setattr(workspace_module.tempfile, "mkdtemp", fail_allocation)

    with pytest.raises(WorkspaceCreationError, match="Could not allocate a workspace.*destination collision"):
        copy_project(source)
