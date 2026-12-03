"""Deterministic inventory and Java 8 to 17 risk scanning for Maven projects."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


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
    }
)

_PROPERTY = re.compile(r"\$\{([^}]+)}")
_RISK_PATTERNS: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    (
        "removed_java_ee_module",
        "high",
        "Java EE or CORBA package was removed from the JDK after Java 8",
        re.compile(r"\b(?:javax\.(?:xml\.bind|xml\.ws|activation|annotation|jws)|org\.omg\.CORBA)\b"),
    ),
    (
        "jaxb_usage",
        "high",
        "JAXB APIs are no longer bundled with the JDK from Java 11",
        re.compile(r"\b(?:javax\.xml\.bind|jakarta\.xml\.bind)\b"),
    ),
    (
        "internal_jdk_api",
        "high",
        "Code references internal JDK APIs that are not a supported migration interface",
        re.compile(r"\b(?:sun\.[A-Za-z_$]|com\.sun\.[A-Za-z_$]|jdk\.internal\.[A-Za-z_$]|sun\.misc\.Unsafe\b)"),
    ),
    (
        "reflective_access",
        "medium",
        "Deep reflection may be blocked by Java 17 module encapsulation",
        re.compile(r"\.(?:setAccessible|trySetAccessible)\s*\("),
    ),
    (
        "removed_nashorn",
        "medium",
        "Nashorn JavaScript engine was removed from the JDK in Java 15",
        re.compile(r"\b(?:jdk\.nashorn|NashornScriptEngine|nashorn)\b", re.IGNORECASE),
    ),
    (
        "deprecated_api",
        "medium",
        "API is deprecated or deprecated for removal in newer JDKs",
        re.compile(r"\b(?:SecurityManager|Thread\.(?:stop|suspend|resume)|finalize)\b|\.newInstance\s*\("),
    ),
)

_EE_COORDINATE_HINTS = (
    "javax.xml.bind",
    "jaxb-api",
    "jaxb-runtime",
    "javax.xml.ws",
    "jaxws-api",
    "javax.activation",
    "javax.annotation",
    "javax.jws",
    "javaee-api",
    "javaee-web-api",
    "javax:javaee",
    "org.omg",
)


def scan_project(workspace: str | Path) -> dict[str, Any]:
    """Return a stable inventory, Maven metadata, migration signals, and errors.

    Maven's conventional ``src/main/java`` and ``src/test/java`` roots determine
    the source classifications. Java files elsewhere are retained under
    ``other_sources`` so nonstandard layouts are visible without guessing how
    Maven compiles them.
    """
    requested_path = Path(workspace)
    try:
        root = requested_path.resolve()
    except (OSError, RuntimeError, ValueError):
        try:
            root = requested_path.absolute()
        except (OSError, ValueError):
            root = requested_path

    result: dict[str, Any] = {
        "project_root": str(root),
        "files": [],
        "main_sources": [],
        "test_sources": [],
        "other_java_files": [],
        "pom_files": [],
        "risk_signals": [],
        "errors": [],
    }
    errors: list[str] = result["errors"]

    try:
        is_directory = root.exists() and root.is_dir()
    except (OSError, ValueError):
        is_directory = False
    if not is_directory:
        errors.append(f"invalid_project_directory: {root}")
        return result

    java_files: list[Path] = []
    pom_files: list[Path] = []

    def walk_error(error: OSError) -> None:
        errors.append(f"directory_read_error: {error.filename or root}: {error.strerror or error}")

    for directory, subdirectories, filenames in os.walk(root, topdown=True, onerror=walk_error, followlinks=False):
        current = Path(directory)
        subdirectories[:] = sorted(
            name
            for name in subdirectories
            if name not in IGNORED_DIRECTORIES
            and not (current.relative_to(root).as_posix() == ".mvn" and name == "wrapper")
        )
        for filename in sorted(filenames):
            path = current / filename
            if filename == "pom.xml":
                pom_files.append(path)
            elif path.suffix.lower() == ".java":
                java_files.append(path)

    java_files.sort(key=lambda path: path.relative_to(root).as_posix())
    pom_files.sort(key=lambda path: path.relative_to(root).as_posix())
    if not pom_files:
        errors.append("missing_pom: no pom.xml files found")

    result["files"] = sorted(
        [path.relative_to(root).as_posix() for path in java_files + pom_files]
    )
    for path in java_files:
        relative = path.relative_to(root).as_posix()
        parts = Path(relative).parts
        if len(parts) >= 4 and parts[:3] == ("src", "main", "java"):
            result["main_sources"].append(relative)
        elif len(parts) >= 4 and parts[:3] == ("src", "test", "java"):
            result["test_sources"].append(relative)
        else:
            result["other_java_files"].append(relative)

    signals: dict[tuple[str, str], dict[str, Any]] = {}
    for path in java_files:
        relative = path.relative_to(root).as_posix()
        source = _read_text(path, relative, errors)
        if source is None:
            continue
        for line_number, line in enumerate(source.splitlines(), start=1):
            for category, severity, description, pattern in _RISK_PATTERNS:
                match = pattern.search(line)
                if match is None:
                    continue
                signal = signals.setdefault(
                    (category, match.group(0)),
                    {
                        "category": category,
                        "severity": severity,
                        "message": description,
                        "symbol": match.group(0),
                        "files": [],
                        "evidence": [],
                    },
                )
                if relative not in signal["files"]:
                    signal["files"].append(relative)
                evidence = {"file": relative, "line": line_number, "text": line.strip()[:300]}
                if evidence not in signal["evidence"]:
                    signal["evidence"].append(evidence)

    for pom_path in pom_files:
        relative = pom_path.relative_to(root).as_posix()
        text = _read_text(pom_path, relative, errors)
        if text is None:
            result["pom_files"].append({"path": relative, "parse_error": "unreadable"})
            continue
        try:
            document = ET.fromstring(text)
        except ET.ParseError as error:
            message = f"malformed_pom: {relative}: {error}"
            errors.append(message)
            result["pom_files"].append({"path": relative, "parse_error": str(error)})
            continue
        pom = _parse_pom(document, relative)
        result["pom_files"].append(pom)
        for dependency in pom["dependencies"]:
            coordinate = ":".join(
                value or "" for value in (dependency.get("group_id"), dependency.get("artifact_id"))
            ).lower()
            if any(hint in coordinate for hint in _EE_COORDINATE_HINTS):
                symbol = coordinate
                signal = signals.setdefault(
                    ("java_ee_dependency", symbol),
                    {
                        "category": "java_ee_dependency",
                        "severity": "high",
                        "message": "Dependency may provide a Java EE API removed from the JDK after Java 8",
                        "symbol": symbol,
                        "files": [],
                        "evidence": [],
                    },
                )
                if relative not in signal["files"]:
                    signal["files"].append(relative)
                signal["evidence"].append(
                    {"file": relative, "line": None, "text": f"{symbol}:{dependency.get('version') or 'version unspecified'}"}
                )

    result["risk_signals"] = sorted(
        signals.values(), key=lambda signal: (signal["category"], signal["symbol"])
    )
    return result


def _read_text(path: Path, relative: str, errors: list[str]) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        errors.append(f"file_read_error: {relative}: {error}")
        return None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _local_name(child.tag) == name]


def _child(element: ET.Element | None, name: str) -> ET.Element | None:
    if element is None:
        return None
    return next((child for child in element if _local_name(child.tag) == name), None)


def _value(element: ET.Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    return element.text.strip() or None


def _resolve(value: str | None, properties: dict[str, str]) -> str | None:
    if value is None:
        return None
    for _ in range(10):
        updated = _PROPERTY.sub(lambda match: properties.get(match.group(1), match.group(0)), value)
        if updated == value:
            break
        value = updated
    return value


def _parse_pom(project: ET.Element, relative: str) -> dict[str, Any]:
    properties_element = _child(project, "properties")
    properties = {
        _local_name(child.tag): (child.text or "").strip()
        for child in (properties_element if properties_element is not None else [])
        if (child.text or "").strip()
    }
    parent = _child(project, "parent")
    group_id = _resolve(_value(_child(project, "groupId")) or _value(_child(parent, "groupId")), properties)
    artifact_id = _resolve(_value(_child(project, "artifactId")), properties)
    version = _resolve(_value(_child(project, "version")) or _value(_child(parent, "version")), properties)
    packaging = _resolve(_value(_child(project, "packaging")) or "jar", properties)

    compiler = {"source": None, "target": None, "release": None}
    for key in compiler:
        compiler[key] = _resolve(properties.get(f"maven.compiler.{key}"), properties)
    compiler["source"] = compiler["source"] or _resolve(properties.get("java.source"), properties)
    compiler["target"] = compiler["target"] or _resolve(properties.get("java.target"), properties)
    compiler["release"] = compiler["release"] or _resolve(properties.get("java.release"), properties)

    build = _child(project, "build")
    plugins = _child(build, "plugins")
    plugin_records: list[dict[str, str | None]] = []
    for plugin in _children(plugins, "plugin") if plugins is not None else []:
        artifact = _resolve(_value(_child(plugin, "artifactId")), properties)
        group = _resolve(_value(_child(plugin, "groupId")) or "org.apache.maven.plugins", properties)
        version_value = _resolve(_value(_child(plugin, "version")), properties)
        if artifact == "maven-compiler-plugin":
            configuration = _child(plugin, "configuration")
            for key in compiler:
                value = _resolve(_value(_child(configuration, key)), properties)
                if value:
                    compiler[key] = value
        plugin_records.append({"group_id": group, "artifact_id": artifact, "version": version_value})

    dependencies: list[dict[str, str | bool | None]] = []
    dependency_containers: list[tuple[ET.Element | None, str]] = [(_child(project, "dependencies"), "project")]
    management = _child(_child(project, "dependencyManagement"), "dependencies")
    if management is not None:
        dependency_containers.append((management, "dependency_management"))
    for container, declared_in in dependency_containers:
        if container is None:
            continue
        for dependency in _children(container, "dependency"):
            values = {
                key: _resolve(_value(_child(dependency, xml_key)), properties)
                for key, xml_key in (
                    ("group_id", "groupId"),
                    ("artifact_id", "artifactId"),
                    ("version", "version"),
                    ("scope", "scope"),
                    ("type", "type"),
                )
            }
            optional = (_value(_child(dependency, "optional")) or "false").lower() == "true"
            dependencies.append({**values, "optional": optional, "declared_in": declared_in})

    return {
        "path": relative,
        "group_id": group_id,
        "artifact_id": artifact_id,
        "version": version,
        "packaging": packaging,
        "dependencies": dependencies,
        "plugins": plugin_records,
        "java_versions": compiler,
    }


__all__ = ["IGNORED_DIRECTORIES", "scan_project"]
