"""Safe, validated application of complete-file edits to a workspace."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from ..schemas import EditSet, FileChange


def apply_edits(workspace: str | Path, editset: EditSet) -> dict[str, Any]:
    """Apply an edit set only after every requested path passes validation.

    Each file is staged beside its destination and atomically replaced, so a
    failed write cannot leave a partially written target file. Invalid edit
    sets are rejected in full before any directories or files are changed.
    """
    requested_paths = [change.path for change in editset.changes]
    try:
        root = Path(workspace).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"Workspace is not a directory: {root}")
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        message = f"Invalid workspace: {error}"
        rejected = [_rejection(change.path, message) for change in editset.changes]
        return _result(requested_paths, [], rejected, [message], success=False)

    prepared: list[tuple[FileChange, Path, str]] = []
    rejected: list[dict[str, str]] = []
    target_indices: dict[str, list[int]] = {}

    for index, change in enumerate(editset.changes):
        target, relative, error = _resolve_target(root, change.path)
        if error is not None or target is None:
            rejected.append(_rejection(change.path, error or "Invalid target path"))
            continue
        key = os.path.normcase(str(target))
        target_indices.setdefault(key, []).append(index)
        prepared.append((change, target, relative))

    duplicate_indices = {
        index
        for indices in target_indices.values()
        if len(indices) > 1
        for index in indices
    }
    if duplicate_indices:
        duplicate_paths = {index: editset.changes[index].path for index in duplicate_indices}
        for index in sorted(duplicate_indices):
            rejected.append(
                _rejection(
                    duplicate_paths[index],
                    "Duplicate target path in edit set; every occurrence was rejected",
                )
            )

    if rejected:
        return _result(
            requested_paths,
            [],
            _sort_rejections(editset, rejected),
            ["Edit set validation failed; no files were changed"],
            success=False,
        )

    staged: list[tuple[Path, Path, str]] = []
    try:
        for change, target, relative in prepared:
            target.parent.mkdir(parents=True, exist_ok=True)
            _verify_contained(root, target)
            staged_path = _stage_content(target, change.new_content)
            staged.append((target, staged_path, relative))
    except (OSError, RuntimeError, ValueError) as error:
        _remove_staged(staged)
        return _result(
            requested_paths,
            [],
            [_rejection(change.path, f"Could not stage edit: {error}") for change, _, _ in prepared],
            [f"Could not stage edit set; no files were changed: {error}"],
            success=False,
        )

    changed: list[str] = []
    commit_error: str | None = None
    committed_count = 0
    try:
        for target, staged_path, relative in staged:
            _verify_contained(root, target)
            os.replace(staged_path, target)
            changed.append(relative)
            committed_count += 1
    except (OSError, RuntimeError, ValueError) as error:
        commit_error = f"Could not atomically replace {target}: {error}"
    finally:
        _remove_staged(staged[committed_count:])

    if commit_error is not None:
        remaining = [
            _rejection(change.path, commit_error)
            for change, _, _ in prepared[committed_count:]
        ]
        return _result(
            requested_paths,
            changed,
            remaining,
            [commit_error],
            success=False,
        )

    return _result(
        requested_paths,
        changed,
        [],
        [],
        success=True,
        message=editset.summary or "Edits applied",
    )


def _resolve_target(root: Path, raw_path: str) -> tuple[Path | None, str, str | None]:
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        return None, raw_path if isinstance(raw_path, str) else str(raw_path), "Target path must be a non-empty string"

    windows_path = PureWindowsPath(raw_path)
    posix_path = PurePosixPath(raw_path)
    if posix_path.is_absolute() or windows_path.is_absolute() or windows_path.drive:
        return None, raw_path, "Absolute target paths are not allowed"
    if ":" in raw_path:
        return None, raw_path, "Target paths containing a drive or stream separator are not allowed"

    components = raw_path.replace("\\", "/").split("/")
    if any(component == ".." for component in components):
        return None, raw_path, "Parent-directory traversal is not allowed"
    components = [component for component in components if component not in ("", ".")]
    if not components:
        return None, raw_path, "Target path must identify a file"

    target = root.joinpath(*components)
    try:
        cursor = root
        for component in components:
            cursor = cursor / component
            if cursor.is_symlink():
                resolved_link = cursor.resolve(strict=False)
                if not _is_contained(root, resolved_link):
                    return None, raw_path, "Target path traverses a symlink outside the workspace"
            if cursor.exists() and cursor != target and not cursor.is_dir():
                return None, raw_path, f"Parent path component is not a directory: {cursor}"
        _verify_contained(root, target)
        if target.exists() and not target.is_file():
            return None, raw_path, "Target exists and is not a regular file"
        if target.is_symlink() and not target.exists():
            return None, raw_path, "Broken symlink targets are not allowed"
        resolved_target = target.resolve(strict=False)
        relative = resolved_target.relative_to(root).as_posix()
    except (OSError, RuntimeError, ValueError) as error:
        return None, raw_path, f"Could not safely resolve target path: {error}"
    return target, relative, None


def _verify_contained(root: Path, target: Path) -> None:
    resolved = target.resolve(strict=False)
    if not _is_contained(root, resolved):
        raise ValueError(f"Target escapes workspace: {target}")


def _is_contained(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def _stage_content(target: Path, content: str) -> Path:
    descriptor, filename = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary_path = Path(filename)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        if target.exists():
            os.chmod(temporary_path, stat.S_IMODE(target.stat().st_mode))
    except (OSError, UnicodeError):
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return temporary_path


def _remove_staged(staged: list[tuple[Path, Path, str]]) -> None:
    for _, staged_path, _ in staged:
        try:
            staged_path.unlink(missing_ok=True)
        except OSError:
            pass


def _rejection(path: str, reason: str) -> dict[str, str]:
    return {"path": path, "reason": reason}


def _sort_rejections(
    editset: EditSet, rejected: list[dict[str, str]]
) -> list[dict[str, str]]:
    order = {change.path: index for index, change in enumerate(editset.changes)}
    return sorted(rejected, key=lambda item: order.get(item["path"], len(order)))


def _result(
    paths: list[str],
    changed_files: list[str],
    rejected_changes: list[dict[str, str]],
    errors: list[str],
    *,
    success: bool,
    message: str | None = None,
) -> dict[str, Any]:
    message = message or ("Edits applied" if success else "; ".join(errors))
    return {
        "applied": success,
        "success": success,
        "paths": paths,
        "changed_files": changed_files,
        "rejected_changes": rejected_changes,
        "errors": errors,
        "message": message,
    }


__all__ = ["apply_edits"]
