"""Creation of isolated, disposable project workspaces."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path


IGNORED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
        ".gradle",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "__pycache__",
        "node_modules",
        "target",
        "build",
        "dist",
        "out",
        "bin",
        "coverage",
        ".venv",
        "venv",
        "ENV",
    }
)
_IGNORED_FILES = frozenset({".DS_Store", "Thumbs.db"})
_IGNORED_SUFFIXES = frozenset({".class", ".pyc", ".pyo"})


class WorkspaceCreationError(RuntimeError):
    """Raised when a source project cannot be copied to an isolated workspace."""


def copy_project(src: str | Path) -> Path:
    """Copy a project into a new unique temporary workspace.

    The destination is an absolute path named ``<project>-workspace-<random>``
    under the system temporary directory. Existing destinations are never
    reused. The source tree is read-only throughout this operation.
    """
    try:
        source = Path(src).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as error:
        raise WorkspaceCreationError(f"Invalid project source {src!r}: {error}") from error

    try:
        if not source.is_dir():
            raise WorkspaceCreationError(f"Project source is not a directory: {source}")
    except OSError as error:
        raise WorkspaceCreationError(f"Cannot access project source {source}: {error}") from error

    project_name = _safe_name(source.name)
    try:
        workspace = Path(tempfile.mkdtemp(prefix=f"{project_name}-workspace-"))
    except (OSError, ValueError) as error:
        raise WorkspaceCreationError(f"Could not allocate a workspace for {source}: {error}") from error

    try:
        if any(workspace.iterdir()):
            raise WorkspaceCreationError(f"Refusing to copy into existing non-empty destination: {workspace}")
        if _is_relative_to(workspace, source):
            _remove_partial_workspace(workspace)
            raise WorkspaceCreationError(
                f"Cannot create workspace inside the source project directory: {workspace}"
            )
    except WorkspaceCreationError:
        # In particular, do not remove a destination that was already present.
        raise
    except OSError as error:
        cleanup_error = _remove_partial_workspace(workspace)
        detail = f"Could not inspect new workspace destination {workspace}: {error}"
        if cleanup_error is not None:
            detail += f"; partial workspace cleanup failed: {cleanup_error}"
        raise WorkspaceCreationError(detail) from error

    try:
        shutil.copytree(
            source,
            workspace,
            dirs_exist_ok=True,
            ignore=_ignore_build_artifacts,
            symlinks=False,
        )
    except (OSError, shutil.Error) as error:
        cleanup_error = _remove_partial_workspace(workspace)
        detail = f"Could not copy project from {source} to {workspace}: {error}"
        if cleanup_error is not None:
            detail += f"; partial workspace cleanup failed: {cleanup_error}"
        raise WorkspaceCreationError(detail) from error

    return workspace


def _safe_name(name: str) -> str:
    safe = "".join(character if character.isalnum() or character in "-_." else "_" for character in name)
    return safe.strip("._") or "project"


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _ignore_build_artifacts(directory: str, names: list[str]) -> set[str]:
    del directory
    ignored = set(IGNORED_DIRECTORIES)
    ignored.update(_IGNORED_FILES)
    ignored.update(name for name in names if Path(name).suffix.lower() in _IGNORED_SUFFIXES)
    return ignored.intersection(names)


def _remove_partial_workspace(workspace: Path) -> OSError | None:
    try:
        shutil.rmtree(workspace)
    except FileNotFoundError:
        return None
    except OSError as error:
        return error
    return None


__all__ = ["IGNORED_DIRECTORIES", "WorkspaceCreationError", "copy_project"]
