"""Tests for deterministic, bounded migration context construction."""

from pathlib import Path

import pytest

from src import contracts
from src.migration import context_builder as context_module
from src.scanner import scan_project


def _maven_project(root: Path) -> Path:
    (root / "src/main/java/example").mkdir(parents=True)
    (root / "src/test/java/example").mkdir(parents=True)
    (root / "src/main/resources").mkdir(parents=True)
    (root / "target/generated-sources/example").mkdir(parents=True)
    (root / ".git/objects").mkdir(parents=True)
    (root / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
          <modelVersion>4.0.0</modelVersion>
          <groupId>org.example</groupId><artifactId>legacy-app</artifactId>
          <version>1.2.3</version><packaging>jar</packaging>
          <properties>
            <maven.compiler.source>1.8</maven.compiler.source>
            <maven.compiler.target>1.8</maven.compiler.target>
            <maven.compiler.release>17</maven.compiler.release>
          </properties>
          <dependencies><dependency>
            <groupId>javax.xml.bind</groupId><artifactId>jaxb-api</artifactId><version>2.3.1</version>
          </dependency></dependencies>
          <build><plugins><plugin>
            <artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version>
          </plugin></plugins></build>
        </project>""",
        encoding="utf-8",
    )
    (root / "src/main/java/example/App.java").write_text(
        "package example;\nimport javax.xml.bind.JAXBContext;\nclass App { String greeting = \"héllo\"; }\n",
        encoding="utf-8",
    )
    (root / "src/test/java/example/AppTest.java").write_text(
        "package example;\nclass AppTest { void testApp() {} }\n", encoding="utf-8"
    )
    (root / "src/main/resources/application.properties").write_text("mode=prod\n", encoding="utf-8")
    (root / "target/generated-sources/example/Generated.java").write_text(
        "class Generated {}", encoding="utf-8"
    )
    (root / ".git/objects/config.txt").write_text("git data", encoding="utf-8")
    (root / "notes.txt").write_text("unrelated notes", encoding="utf-8")
    return root


def test_builds_project_metadata_sources_and_migration_risks(tmp_path: Path) -> None:
    workspace = _maven_project(tmp_path / "project")
    scan = scan_project(workspace)

    context = contracts.build_context(workspace, scan, [])

    assert "groupId=org.example" in context
    assert "artifactId=legacy-app" in context
    assert "version=1.2.3" in context
    assert "packaging=jar" in context
    assert "source=1.8" in context and "target=1.8" in context and "release=17" in context
    assert "javax.xml.bind:jaxb-api:2.3.1" in context
    assert "maven-compiler-plugin" in context
    assert "src/main/java/example/App.java" in context
    assert "src/test/java/example/AppTest.java" in context
    assert "removed_java_ee_module" in context
    assert "jaxb_usage" in context
    assert "import javax.xml.bind.JAXBContext;" in context
    assert "src/main/resources/application.properties" not in context


def test_includes_maven_errors_and_error_source_with_line_context(tmp_path: Path) -> None:
    workspace = _maven_project(tmp_path / "project")
    failure = workspace / "src/main/java/example/Failure.java"
    failure.write_text("\n".join(f"// line {line}" for line in range(1, 41)), encoding="utf-8")
    scan = scan_project(workspace)
    output = {
        "status": "failure",
        "exit_code": 1,
        "errors": [
            f"[ERROR] {failure}:[25,3] cannot find symbol: missingMethod()"
        ],
        "stdout": "[ERROR] Compilation failure in Failure.java:[25,3]\n",
    }

    context = contracts.build_context(workspace, scan, output)

    assert "cannot find symbol: missingMethod()" in context
    assert "Maven result: status=failure, exit_code=1" in context
    assert "### src/main/java/example/Failure.java" in context
    assert "25: // line 25" in context
    assert str(workspace) not in context


def test_error_and_risk_files_are_prioritized_over_unrelated_sources(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = _maven_project(tmp_path / "project")
    error_file = workspace / "src/main/java/example/Error.java"
    risk_file = workspace / "src/main/java/example/Risk.java"
    generic_file = workspace / "src/main/java/example/Generic.java"
    error_file.write_text("class ErrorFile {}", encoding="utf-8")
    risk_file.write_text("import sun.misc.Unsafe; class Risk {}", encoding="utf-8")
    generic_file.write_text("class Generic {}", encoding="utf-8")
    scan = scan_project(workspace)
    monkeypatch.setattr(context_module, "MAX_FILES", 3)
    errors = [f"[ERROR] {error_file}:[1,1] compile failed"]

    context = context_module.build_context(workspace, scan, errors)

    assert "### pom.xml" in context
    assert "### src/main/java/example/Error.java" in context
    assert "### src/main/java/example/Risk.java" in context
    assert "### src/main/java/example/Generic.java" not in context
    assert context.index("### src/main/java/example/Error.java") < context.index(
        "### src/main/java/example/Risk.java"
    )
    assert "lower-priority file(s) excluded" in context


def test_individual_file_content_is_truncated_with_an_explicit_marker(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "pom.xml").write_text("<project />", encoding="utf-8")
    source = workspace / "App.java"
    source.write_text("class App {\n" + "x" * 400 + "\n}", encoding="utf-8")
    monkeypatch.setattr(context_module, "MAX_FILE_CHARS", 100)

    context = context_module.build_context(
        workspace,
        {"files": ["App.java"], "pom_files": [{"path": "pom.xml"}]},
        [],
    )

    assert "[File content truncated at 100 characters]" in context
    assert len(context) < context_module.MAX_CONTEXT_CHARS


def test_total_context_limit_is_enforced_and_marked(tmp_path: Path, monkeypatch) -> None:
    workspace = _maven_project(tmp_path / "project")
    scan = scan_project(workspace)
    monkeypatch.setattr(context_module, "MAX_CONTEXT_CHARS", 1_600)

    context = context_module.build_context(workspace, scan, ["[ERROR] " + "detail " * 400])

    assert len(context) <= 1_600
    assert "Section truncated to fit the 1600-character context limit" in context


def test_missing_and_unreadable_scanner_files_are_reported(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "pom.xml").write_text("<project />", encoding="utf-8")
    missing = "src/main/java/Missing.java"
    unreadable = workspace / "src/main/java/Unreadable.java"
    unreadable.parent.mkdir(parents=True)
    unreadable.write_text("class Unreadable {}", encoding="utf-8")
    original_open = Path.open

    def open_file(path: Path, *args, **kwargs):
        if path == unreadable:
            raise PermissionError("read denied")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    scan = {
        "pom_files": [{"path": "pom.xml"}],
        "main_sources": [missing, "src/main/java/Unreadable.java"],
    }

    context = context_module.build_context(workspace, scan, [])

    assert "Missing.java: missing or unsafe path" in context
    assert "Unreadable.java: unreadable (PermissionError)" in context


def test_invalid_workspace_returns_a_clear_context(tmp_path: Path) -> None:
    context = context_module.build_context(tmp_path / "missing", {}, [])

    assert "Workspace unavailable" in context
    assert str(tmp_path) not in context


def test_malformed_or_incomplete_scanner_data_is_handled_without_rescanning(
    tmp_path: Path
) -> None:
    workspace = _maven_project(tmp_path / "project")

    context = context_module.build_context(
        workspace,
        {
            "pom_files": "malformed",
            "main_sources": "malformed",
            "files": ["../outside.java", str(workspace / "src/main/java/example/App.java")],
            "risk_signals": "malformed",
        },
        "[ERROR] Maven failure",
    )

    assert "pom.xml" in context
    assert "Maven failure" in context
    assert "App.java" not in context
    assert "[LOCAL_PATH]" not in context


def test_excludes_generated_git_binary_and_unrelated_files(tmp_path: Path) -> None:
    workspace = _maven_project(tmp_path / "project")
    scan = scan_project(workspace)
    # Even malformed scanner paths cannot override the generated-directory policy.
    scan["main_sources"].extend(
        [
            "target/generated-sources/example/Generated.java",
            ".git/objects/config.txt",
            "notes.txt",
        ]
    )

    context = context_module.build_context(workspace, scan, [])

    assert "Generated.java" not in context
    assert "git data" not in context
    assert "unrelated notes" not in context


def test_context_redacts_credentials_in_source_and_errors(tmp_path: Path) -> None:
    workspace = tmp_path / "project"
    (workspace / "src/main/java").mkdir(parents=True)
    (workspace / "pom.xml").write_text(
        "<project><password>pom-secret</password></project>", encoding="utf-8"
    )
    (workspace / "src/main/java/App.java").write_text(
        'class App { String apiKey = "source-secret"; }', encoding="utf-8"
    )

    context = context_module.build_context(
        workspace,
        {"pom_files": [{"path": "pom.xml"}], "main_sources": ["src/main/java/App.java"]},
        ['[ERROR] password="error-secret"'],
    )

    assert "pom-secret" not in context
    assert "source-secret" not in context
    assert "error-secret" not in context
    assert context.count("[REDACTED]") >= 3


def test_identical_inputs_produce_identical_context(tmp_path: Path) -> None:
    workspace = _maven_project(tmp_path / "project")
    scan = scan_project(workspace)
    errors = ["[ERROR] example.AppTest: assertion failed"]

    first = context_module.build_context(workspace, scan, errors)
    second = context_module.build_context(workspace, scan, errors)

    assert first == second
