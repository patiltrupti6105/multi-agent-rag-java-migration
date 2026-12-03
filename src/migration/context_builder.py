"""Deterministic, size-limited project context assembly."""

from __future__ import annotations

import io
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath


MAX_CONTEXT_CHARS = 48_000
MAX_FILE_CHARS = 6_000
MAX_FILES = 28
MAX_ERROR_CHARS = 7_000
MAX_LISTED_PATHS = 120
MAX_METADATA_CHARS = 5_000
MAX_DEPENDENCY_CHARS = 8_000
MAX_INVENTORY_CHARS = 6_000
MAX_RISK_CHARS = 9_000
MAX_CONTEXT_SCAN_LINES = 200_000
CONTEXT_WINDOW_RADIUS = 8
_IGNORED_PARTS = frozenset(
    {
        ".git",
        ".idea",
        ".vscode",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "target",
        "build",
        "dist",
        "out",
        "bin",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".gradle",
        "coverage",
    }
)
_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)(\b[\w.-]*(?:username|password|passwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)[\w.-]*\b\s*[\"']?\s*[:=]\s*[\"']?)([^\s\"',;<>]+)"
)
_SENSITIVE_XML = re.compile(
    r"(?is)(<(?:username|password|passwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)\b[^>]*>).*?(</(?:username|password|passwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)\s*>)"
)
_URL_CREDENTIALS = re.compile(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@")
_WINDOWS_ABSOLUTE = re.compile(r"(?<![\w])[A-Za-z]:[\\/][^\s\"'<>|,;)]*")
_POSIX_HOME_PATH = re.compile(r"(?<![\w])/(?:home|Users|tmp|var/tmp)/[^\s\"'<>|,;)]*")
_ERROR_LOCATION = re.compile(
    r"(?P<file>[\w.$-]+\.java)(?::\[(?P<bracket_line>\d+)(?:,\d+)?\]|:(?P<line>\d+))"
)


def build_context(workspace: str | Path, scan: Mapping[str, object], errors: Sequence[str]) -> str:
    """Build an LLM-ready text context from scanner data and workspace files.

    The scanner result is treated as the inventory; this function does not
    recursively rescan the project. It reads only reported POM and Java paths,
    plus the root POM as a fallback when scanner output is incomplete.
    """
    try:
        root = Path(workspace).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError("workspace path is not a directory")
    except (OSError, RuntimeError, TypeError, ValueError):
        return "# Project Context\n\nWorkspace unavailable; no project files were read.\n"

    scan_data: Mapping[str, object] = scan if isinstance(scan, Mapping) else {}
    pom_records = _pom_records(scan_data)
    pom_paths = _pom_paths(pom_records)
    flat_poms = _scanner_paths(scan_data, "files", suffix="pom.xml")
    if not pom_paths:
        pom_paths = flat_poms
    if not pom_paths and (root / "pom.xml").is_file():
        pom_paths = ["pom.xml"]

    main_paths = _scanner_paths(scan_data, "main_sources", suffix=".java")
    test_paths = _scanner_paths(scan_data, "test_sources", suffix=".java")
    other_paths = _scanner_paths(scan_data, "other_java_files", suffix=".java")
    flat_java = _scanner_paths(scan_data, "files", suffix=".java")
    categorized = bool(main_paths or test_paths or other_paths)
    if not categorized:
        for path in flat_java:
            if _is_main_source(path):
                main_paths.append(path)
            elif _looks_like_test(path):
                test_paths.append(path)
            else:
                other_paths.append(path)
    else:
        classified = set(main_paths) | set(test_paths) | set(other_paths)
        other_paths.extend(path for path in flat_java if path not in classified)
    all_java = _dedupe(main_paths + test_paths + other_paths + flat_java)

    validation_errors = _normalise_errors(errors, root)
    error_paths, error_lines = _error_file_hints(validation_errors, all_java)
    risk_paths, risk_lines = _risk_file_hints(scan_data, all_java)
    focus_lines: dict[str, set[int]] = {}
    for hints in (error_lines, risk_lines):
        for path, numbers in hints.items():
            focus_lines.setdefault(path, set()).update(numbers)
    test_failure = any(
        re.search(r"(?i)(test failure|tests? run:.*failures?:\s*[1-9]|<<<\s*failure|<<<\s*error)", line)
        for line in validation_errors
    )

    sections = [
        (
            "Project metadata",
            _truncate_text(_metadata_section(pom_records, pom_paths), MAX_METADATA_CHARS, "metadata truncated"),
        ),
        (
            "Java version configuration",
            _truncate_text(_java_versions_section(pom_records), 2_500, "Java configuration truncated"),
        ),
        (
            "Maven dependencies and plugins",
            _truncate_text(_dependencies_section(pom_records), MAX_DEPENDENCY_CHARS, "dependency list truncated"),
        ),
        (
            "Source inventory",
            _truncate_text(
                _inventory_section(main_paths, test_paths, other_paths),
                MAX_INVENTORY_CHARS,
                "source path list truncated",
            ),
        ),
        (
            "Scanner diagnostics",
            _diagnostics_section(
                _normalise_errors(scan_data.get("errors", []), root),
                "No scanner diagnostics were reported.",
            ),
        ),
        (
            "Detected migration risks",
            _truncate_text(_risks_section(scan_data, root), MAX_RISK_CHARS, "risk list truncated"),
        ),
        ("Maven validation errors", _errors_section(validation_errors)),
    ]

    code_paths = _prioritized_code_paths(
        error_paths,
        risk_paths,
        test_paths if test_failure else [],
        pom_paths,
        main_paths,
        test_paths if set(test_paths) & (set(error_paths) | set(risk_paths)) else [],
        other_paths,
    )
    if len(code_paths) > MAX_FILES:
        excluded_count = len(code_paths) - MAX_FILES
        code_paths = code_paths[:MAX_FILES]
    else:
        excluded_count = 0
    content, content_notes = _file_contents(
        root,
        code_paths,
        focus_lines,
    )
    if excluded_count:
        content_notes.append(f"{excluded_count} lower-priority file(s) excluded by the {MAX_FILES}-file limit")
    if content_notes:
        content += "\nContent notes:\n" + "\n".join(f"- {note}" for note in content_notes)
    sections.append(("Relevant project file contents", content))

    return _fit_context(sections)


def _pom_records(scan: Mapping[str, object]) -> list[Mapping[str, object]]:
    raw = scan.get("pom_files", [])
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [record for record in raw if isinstance(record, Mapping)]


def _pom_paths(records: Sequence[Mapping[str, object]]) -> list[str]:
    paths: list[str] = []
    for record in records:
        path = record.get("path")
        safe = _safe_scanner_path(path, suffix="pom.xml")
        if safe:
            paths.append(safe)
    return _dedupe(paths)


def _scanner_paths(scan: Mapping[str, object], key: str, *, suffix: str) -> list[str]:
    raw = scan.get(key, [])
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return _dedupe(
        safe
        for item in raw
        if (safe := _safe_scanner_path(item, suffix=suffix)) is not None
    )


def _safe_scanner_path(value: object, *, suffix: str) -> str | None:
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    if PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute() or PureWindowsPath(value).drive:
        return None
    normalized = value.replace("\\", "/")
    parts = normalized.split("/")
    if any(part in ("..", "") for part in parts):
        return None
    if any(part.lower() in _IGNORED_PARTS for part in parts):
        return None
    if suffix == "pom.xml":
        if PurePosixPath(normalized).name != "pom.xml":
            return None
    elif PurePosixPath(normalized).suffix.lower() != suffix:
        return None
    return PurePosixPath(normalized).as_posix()


def _dedupe(paths: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for path in paths:
        if path not in seen:
            seen.add(path)
            result.append(path)
    return result


def _normalise_errors(errors: object, root: Path) -> list[str]:
    values: list[str] = []
    if isinstance(errors, str):
        values = errors.splitlines() or [errors]
    elif isinstance(errors, Mapping):
        nested = errors.get("errors", [])
        if isinstance(nested, Sequence) and not isinstance(nested, (str, bytes)):
            values.extend(_error_value(item) for item in nested)
        elif isinstance(nested, str):
            values.extend(nested.splitlines() or [nested])
        for key in ("stdout", "stderr", "log"):
            output = errors.get(key)
            if isinstance(output, str):
                matching = [
                    line
                    for line in output.splitlines()
                    if "[ERROR]" in line
                    or re.search(r"(?i)(compilation failure|tests? run:.*failures?:\s*[1-9]|<<<\s*(?:failure|error))", line)
                ]
                values.extend(matching)
        status = errors.get("status")
        if status and status != "success":
            exit_code = errors.get("exit_code")
            duration = errors.get("duration_seconds")
            details = [f"status={status}"]
            if exit_code is not None:
                details.append(f"exit_code={exit_code}")
            if duration is not None:
                details.append(f"duration_seconds={duration}")
            values.append("Maven result: " + ", ".join(details))
    elif isinstance(errors, Sequence) and not isinstance(errors, (bytes, bytearray)):
        values = [_error_value(item) for item in errors]
    else:
        values = []

    result: list[str] = []
    for value in values:
        clean = _sanitize_text(value, root).strip()
        if clean and clean not in result:
            result.append(clean)
    return result


def _error_value(value: object) -> str:
    if isinstance(value, Mapping):
        path = value.get("file") or value.get("path")
        line = value.get("line")
        message = value.get("message") or value.get("error") or value.get("signature")
        prefix = str(path) if path else ""
        if line is not None:
            prefix += f":{line}"
        return f"{prefix}: {message}" if message is not None else prefix
    return str(value)


def _error_file_hints(
    errors: Sequence[str], java_paths: Sequence[str]
) -> tuple[list[str], dict[str, set[int]]]:
    paths: list[str] = []
    lines: dict[str, set[int]] = {}
    for error in errors:
        normalized_error = error.replace("\\", "/").lower()
        for path in java_paths:
            normalized_path = path.lower()
            basename = PurePosixPath(path).name.lower()
            if normalized_path in normalized_error or re.search(rf"(?<![\w.]){re.escape(basename)}(?=[:\s])", normalized_error):
                paths.append(path)
                for match in _ERROR_LOCATION.finditer(error):
                    if match.group("file").lower() == basename:
                        number = match.group("bracket_line") or match.group("line")
                        if number:
                            lines.setdefault(path, set()).add(int(number))
        # Structured Maven diagnostics commonly use a path followed by :line.
        for match in _ERROR_LOCATION.finditer(error):
            basename = match.group("file").lower()
            for path in java_paths:
                if PurePosixPath(path).name.lower() == basename:
                    paths.append(path)
                    number = match.group("bracket_line") or match.group("line")
                    if number:
                        lines.setdefault(path, set()).add(int(number))
    return _dedupe(paths), lines


def _risk_file_hints(
    scan: Mapping[str, object], java_paths: Sequence[str]
) -> tuple[list[str], dict[str, set[int]]]:
    raw = scan.get("risk_signals", [])
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return [], {}
    known = set(java_paths)
    paths: list[str] = []
    lines: dict[str, set[int]] = {}
    for signal in raw:
        if not isinstance(signal, Mapping):
            continue
        signal_files = signal.get("files", [])
        if isinstance(signal_files, Sequence) and not isinstance(signal_files, (str, bytes)):
            for item in signal_files:
                safe = _safe_scanner_path(item, suffix=".java")
                if safe in known:
                    paths.append(safe)
        evidence = signal.get("evidence", [])
        if not isinstance(evidence, Sequence) or isinstance(evidence, (str, bytes)):
            continue
        for item in evidence:
            if not isinstance(item, Mapping):
                continue
            safe = _safe_scanner_path(item.get("file"), suffix=".java")
            if safe not in known:
                continue
            paths.append(safe)
            line = item.get("line")
            if isinstance(line, int) and line > 0:
                lines.setdefault(safe, set()).add(line)
    return _dedupe(paths), lines


def _looks_like_test(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return "test" in parts or PurePosixPath(path).name.endswith("Test.java")


def _is_main_source(path: str) -> bool:
    return PurePosixPath(path).parts[:3] == ("src", "main", "java")


def _prioritized_code_paths(
    error_paths: Sequence[str],
    risk_paths: Sequence[str],
    failed_test_paths: Sequence[str],
    poms: Sequence[str],
    main_paths: Sequence[str],
    test_paths: Sequence[str],
    other_paths: Sequence[str],
) -> list[str]:
    root_pom = [path for path in poms if path == "pom.xml"]
    other_poms = [path for path in poms if path != "pom.xml"]
    return _dedupe(
        root_pom
        + list(error_paths)
        + list(risk_paths)
        + list(failed_test_paths)
        + other_poms
        + list(main_paths)
        + list(test_paths)
        + list(other_paths)
    )


def _metadata_section(
    records: Sequence[Mapping[str, object]], pom_paths: Sequence[str]
) -> str:
    if not records:
        return "No Maven metadata was available in scanner output. POM paths: " + (
            ", ".join(pom_paths) if pom_paths else "none reported"
        )
    lines: list[str] = []
    for record in records[:30]:
        path = _display(_safe_scanner_path(record.get("path"), suffix="pom.xml"), "unknown POM")
        lines.append(
            f"- {path}: groupId={_display(record.get('group_id'))}; "
            f"artifactId={_display(record.get('artifact_id'))}; "
            f"version={_display(record.get('version'))}; "
            f"packaging={_display(record.get('packaging'))}"
        )
    if len(records) > 30:
        lines.append(f"- {len(records) - 30} additional POM metadata records omitted")
    return "\n".join(lines)


def _java_versions_section(records: Sequence[Mapping[str, object]]) -> str:
    lines: list[str] = []
    for record in records[:30]:
        versions = record.get("java_versions")
        if not isinstance(versions, Mapping):
            continue
        lines.append(
            f"- {_display(_safe_scanner_path(record.get('path'), suffix='pom.xml'), 'unknown POM')}: "
            f"source={_display(versions.get('source'))}; "
            f"target={_display(versions.get('target'))}; "
            f"release={_display(versions.get('release'))}"
        )
    return "\n".join(lines) if lines else "Java source, target, and release values were not reported."


def _dependencies_section(records: Sequence[Mapping[str, object]]) -> str:
    lines: list[str] = []
    for record in records[:30]:
        pom_path = _display(_safe_scanner_path(record.get("path"), suffix="pom.xml"), "unknown POM")
        dependencies = record.get("dependencies", [])
        if isinstance(dependencies, Sequence) and not isinstance(dependencies, (str, bytes)):
            for dependency in dependencies[:80]:
                if not isinstance(dependency, Mapping):
                    continue
                coordinate = ":".join(
                    _display(dependency.get(key), "?")
                    for key in ("group_id", "artifact_id", "version")
                )
                scope = dependency.get("scope")
                declared_in = dependency.get("declared_in")
                details = ", ".join(str(value) for value in (scope, declared_in) if value)
                lines.append(f"- {pom_path}: {coordinate}" + (f" ({details})" if details else ""))
        plugins = record.get("plugins", [])
        if isinstance(plugins, Sequence) and not isinstance(plugins, (str, bytes)):
            for plugin in plugins[:50]:
                if not isinstance(plugin, Mapping):
                    continue
                coordinate = ":".join(
                    _display(plugin.get(key), "?")
                    for key in ("group_id", "artifact_id", "version")
                )
                lines.append(f"- {pom_path} plugin: {coordinate}")
    return "\n".join(lines) if lines else "No dependency or plugin metadata was reported."


def _inventory_section(
    main_paths: Sequence[str], test_paths: Sequence[str], other_paths: Sequence[str]
) -> str:
    return "\n".join(
        (
            "Main Java sources:",
            *_format_path_list(main_paths),
            "Test Java sources:",
            *_format_path_list(test_paths),
            "Other Java files:",
            *_format_path_list(other_paths),
        )
    )


def _format_path_list(paths: Sequence[str]) -> list[str]:
    if not paths:
        return ["- none reported"]
    listed = [f"- {path}" for path in paths[:MAX_LISTED_PATHS]]
    if len(paths) > MAX_LISTED_PATHS:
        listed.append(f"- {len(paths) - MAX_LISTED_PATHS} path(s) omitted")
    return listed


def _risks_section(scan: Mapping[str, object], root: Path) -> str:
    raw = scan.get("risk_signals", [])
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or not raw:
        return "No migration risks were reported by the scanner."
    signals = [signal for signal in raw if isinstance(signal, Mapping)]
    signals.sort(key=lambda item: (str(item.get("category", "")), str(item.get("symbol", ""))))
    lines: list[str] = []
    for signal in signals[:80]:
        lines.append(
            f"- [{_display(signal.get('severity'), 'unspecified')}] "
            f"{_display(signal.get('category'), 'risk')}: "
            f"{_display(signal.get('message'), 'No description reported')}; "
            f"symbol={_display(signal.get('symbol'))}"
        )
        files = signal.get("files", [])
        if isinstance(files, Sequence) and not isinstance(files, (str, bytes)):
            safe_files = [safe for item in files if (safe := _safe_scanner_path(item, suffix=".java"))]
            if safe_files:
                lines.append("  files: " + ", ".join(safe_files[:20]))
        evidence = signal.get("evidence", [])
        if isinstance(evidence, Sequence) and not isinstance(evidence, (str, bytes)):
            for item in evidence[:5]:
                if not isinstance(item, Mapping):
                    continue
                path = _safe_scanner_path(item.get("file"), suffix=".java")
                line = item.get("line")
                if path:
                    location = f"{path}:{line}" if isinstance(line, int) else path
                    excerpt = _sanitize_text(_display(item.get("text"), ""), root)
                    lines.append(f"  evidence: {location}" + (f" — {excerpt}" if excerpt else ""))
    if len(signals) > 80:
        lines.append(f"- {len(signals) - 80} additional risk signals omitted")
    return "\n".join(lines) if lines else "No usable migration-risk records were available."


def _errors_section(errors: Sequence[str]) -> str:
    return _diagnostics_section(errors, "No Maven or validation errors were provided.")


def _diagnostics_section(errors: Sequence[str], empty_message: str) -> str:
    if not errors:
        return empty_message
    limited = errors[:100]
    text = "\n".join(f"- {line}" for line in limited)
    if len(errors) > len(limited):
        text += f"\n- {len(errors) - len(limited)} additional error lines omitted"
    return _truncate_text(text, MAX_ERROR_CHARS, "validation output truncated")


def _file_contents(
    root: Path,
    paths: Sequence[str],
    focus_lines: Mapping[str, set[int]],
) -> tuple[str, list[str]]:
    rendered: list[str] = []
    notes: list[str] = []
    for relative in paths:
        try:
            target = (root / Path(*PurePosixPath(relative).parts)).resolve(strict=True)
            target.relative_to(root)
        except (OSError, RuntimeError, ValueError):
            notes.append(f"{relative}: missing or unsafe path; content excluded")
            continue
        if not target.is_file():
            notes.append(f"{relative}: not a regular file; content excluded")
            continue
        try:
            source, was_truncated, is_binary = _read_excerpt(
                target, focus_lines.get(relative, set())
            )
        except OSError as error:
            notes.append(f"{relative}: unreadable ({type(error).__name__}); content excluded")
            continue
        if is_binary:
            notes.append(f"{relative}: binary content excluded")
            continue
        source = _sanitize_text(source, root)
        if was_truncated:
            source += f"\n[File content truncated at {MAX_FILE_CHARS} characters]"
        rendered.append(f"### {relative}\n```\n{source}\n```")
    return "\n\n".join(rendered), notes


def _read_excerpt(path: Path, focus_lines: set[int]) -> tuple[str, bool, bool]:
    ranges = _line_windows(focus_lines)
    rendered: list[str] = []
    first_lines: list[str] = []
    rendered_chars = 0
    previous_line = 0
    included_focus = False
    truncated = False
    binary_content = False

    with path.open("rb") as binary:
        if b"\x00" in binary.read(4096):
            return "", False, True
        binary.seek(0)
        with io.TextIOWrapper(binary, encoding="utf-8", errors="replace") as stream:
            for line_number, line in enumerate(stream, start=1):
                if ranges and included_focus and line_number > ranges[-1][1]:
                    break
                if line_number > MAX_CONTEXT_SCAN_LINES:
                    truncated = True
                    break
                clean = line.rstrip("\r\n")
                formatted = f"{line_number:>5}: {clean}\n"
                if len(first_lines) < 12:
                    first_lines.append(formatted)
                if "\x00" in clean:
                    binary_content = True
                    break
                selected = not ranges or any(start <= line_number <= end for start, end in ranges)
                if not selected:
                    continue
                if ranges and previous_line and line_number > previous_line + 1:
                    gap = "     ... [intervening source lines omitted] ...\n"
                    rendered.append(gap)
                    rendered_chars += len(gap)
                remaining = MAX_FILE_CHARS - rendered_chars
                if len(formatted) > remaining:
                    rendered.append(formatted[: max(0, remaining)])
                    truncated = True
                    break
                rendered.append(formatted)
                rendered_chars += len(formatted)
                previous_line = line_number
                included_focus = True

    if binary_content:
        return "", False, True
    if ranges and not included_focus:
        rendered = first_lines
        rendered.append("     ... [requested source line was not present; showing file start] ...\n")
    return "".join(rendered), truncated, False


def _line_windows(focus_lines: set[int]) -> list[tuple[int, int]]:
    ranges = sorted(
        (max(1, line - CONTEXT_WINDOW_RADIUS), line + CONTEXT_WINDOW_RADIUS)
        for line in focus_lines
        if isinstance(line, int) and line > 0
    )
    merged: list[tuple[int, int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _sanitize_text(value: str, root: Path) -> str:
    safe = value
    for prefix in (str(root), root.as_posix(), str(root).replace("/", "\\")):
        if prefix:
            safe = re.sub(re.escape(prefix), ".", safe, flags=re.IGNORECASE)
    safe = _SENSITIVE_XML.sub(r"\1[REDACTED]\2", safe)
    safe = _SENSITIVE_ASSIGNMENT.sub(r"\1[REDACTED]", safe)
    safe = _URL_CREDENTIALS.sub(r"\1[REDACTED]@", safe)
    safe = _WINDOWS_ABSOLUTE.sub("[LOCAL_PATH]", safe)
    safe = _POSIX_HOME_PATH.sub("[LOCAL_PATH]", safe)
    return safe


def _display(value: object, default: str = "not reported") -> str:
    if value is None or value == "":
        return default
    if isinstance(value, (str, int, float, bool)):
        return _sanitize_text(str(value), Path("."))
    return default


def _truncate_text(text: str, limit: int, marker: str) -> str:
    if len(text) <= limit:
        return text
    suffix = f"\n[{marker}]"
    return text[: max(0, limit - len(suffix))] + suffix


def _fit_context(sections: Sequence[tuple[str, str]]) -> str:
    chunks = ["# Project Context"]
    omitted = 0
    for title, body in sections:
        heading = f"\n\n## {title}\n"
        remaining = MAX_CONTEXT_CHARS - sum(map(len, chunks))
        if remaining <= len(heading):
            omitted += 1
            continue
        section = heading + body
        if len(section) <= remaining:
            chunks.append(section)
            continue
        marker = f"\n[Section truncated to fit the {MAX_CONTEXT_CHARS}-character context limit]"
        available = max(0, remaining - len(heading) - len(marker))
        chunks.append(heading + body[:available] + marker)
        omitted += 1
        break
    result = "".join(chunks)
    if omitted and len(result) < MAX_CONTEXT_CHARS:
        suffix = f"\n\n[Additional context sections omitted: {omitted}]"
        result = result[: MAX_CONTEXT_CHARS - len(suffix)] + suffix
    return result[:MAX_CONTEXT_CHARS]


__all__ = [
    "MAX_CONTEXT_CHARS",
    "MAX_FILE_CHARS",
    "MAX_FILES",
    "build_context",
]
