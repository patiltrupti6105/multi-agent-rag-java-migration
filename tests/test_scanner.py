"""Tests for deterministic Maven project inventory and migration scanning."""

from pathlib import Path

from src.scanner import scan_project


def test_scans_sources_poms_metadata_and_java_levels(tmp_path: Path) -> None:
    (tmp_path / "src/main/java/example").mkdir(parents=True)
    (tmp_path / "src/test/java/example").mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "src/main/java/example/App.java").write_text("package example;\n", encoding="utf-8")
    (tmp_path / "src/test/java/example/AppTest.java").write_text("class AppTest {}\n", encoding="utf-8")
    (tmp_path / "scripts/Generator.java").write_text("class Generator {}\n", encoding="utf-8")
    (tmp_path / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
          <modelVersion>4.0.0</modelVersion>
          <parent><groupId>org.example</groupId><artifactId>parent</artifactId><version>2</version></parent>
          <artifactId>demo</artifactId>
          <properties>
            <java.version>17</java.version>
            <maven.compiler.release>${java.version}</maven.compiler.release>
            <jaxb.version>2.3.1</jaxb.version>
          </properties>
          <dependencies><dependency>
            <groupId>javax.xml.bind</groupId><artifactId>jaxb-api</artifactId><version>${jaxb.version}</version>
          </dependency></dependencies>
          <build><plugins><plugin>
            <artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version>
            <configuration><source>1.8</source><target>1.8</target></configuration>
          </plugin></plugins></build>
        </project>""",
        encoding="utf-8",
    )

    result = scan_project(tmp_path)

    assert result["files"] == [
        "pom.xml",
            "scripts/Generator.java",
            "src/main/java/example/App.java",
            "src/test/java/example/AppTest.java",
    ]
    assert result["main_sources"] == ["src/main/java/example/App.java"]
    assert result["test_sources"] == ["src/test/java/example/AppTest.java"]
    assert result["other_java_files"] == ["scripts/Generator.java"]
    pom = result["pom_files"][0]
    assert pom["group_id"] == "org.example"  # inherited from the POM parent
    assert pom["artifact_id"] == "demo"
    assert pom["version"] == "2"
    assert pom["packaging"] == "jar"
    assert pom["java_versions"] == {"source": "1.8", "target": "1.8", "release": "17"}
    assert pom["dependencies"][0]["version"] == "2.3.1"
    assert pom["plugins"] == [
        {"group_id": "org.apache.maven.plugins", "artifact_id": "maven-compiler-plugin", "version": "3.11.0"}
    ]
    assert any(signal["category"] == "java_ee_dependency" for signal in result["risk_signals"])
    assert result["errors"] == []


def test_detects_java_8_to_17_source_risks_with_evidence(tmp_path: Path) -> None:
    java = tmp_path / "src/main/java/Legacy.java"
    java.parent.mkdir(parents=True)
    java.write_text(
        """import javax.xml.bind.JAXBContext;
import sun.misc.Unsafe;
class Legacy {
  void open(Object value) throws Exception { value.getClass().getDeclaredField("x").setAccessible(true); }
  Object old() throws Exception { return Legacy.class.newInstance(); }
  String js = "jdk.nashorn.api.scripting.NashornScriptEngine";
}
""",
        encoding="utf-8",
    )

    result = scan_project(tmp_path)

    by_category = {signal["category"]: signal for signal in result["risk_signals"]}
    assert {"removed_java_ee_module", "jaxb_usage", "internal_jdk_api", "reflective_access", "deprecated_api", "removed_nashorn"} <= set(by_category)
    assert by_category["reflective_access"]["files"] == ["src/main/java/Legacy.java"]
    assert by_category["reflective_access"]["evidence"][0]["line"] == 4


def test_reports_missing_and_malformed_poms(tmp_path: Path) -> None:
    missing = scan_project(tmp_path)
    assert missing["pom_files"] == []
    assert any(error.startswith("missing_pom:") for error in missing["errors"])

    (tmp_path / "pom.xml").write_text("<project><broken>", encoding="utf-8")
    malformed = scan_project(tmp_path)
    assert malformed["pom_files"] == [{"path": "pom.xml", "parse_error": "no element found: line 1, column 17"}]
    assert any(error.startswith("malformed_pom: pom.xml:") for error in malformed["errors"])


def test_scans_nested_module_poms_and_ignores_generated_directories(tmp_path: Path) -> None:
    (tmp_path / "src/main/java").mkdir(parents=True)
    (tmp_path / "target/generated-sources/Generated.java").parent.mkdir(parents=True)
    (tmp_path / "target/generated-sources/Generated.java").write_text("class Generated {}", encoding="utf-8")
    (tmp_path / ".git/objects").mkdir(parents=True)
    (tmp_path / ".git/objects/GitCopy.java").write_text("class GitCopy {}", encoding="utf-8")
    (tmp_path / "module").mkdir()
    (tmp_path / "pom.xml").write_text("<project><artifactId>root</artifactId></project>", encoding="utf-8")
    (tmp_path / "module/pom.xml").write_text("<project><artifactId>module</artifactId></project>", encoding="utf-8")

    result = scan_project(tmp_path)

    assert result["files"] == ["module/pom.xml", "pom.xml"]
    assert [pom["path"] for pom in result["pom_files"]] == ["module/pom.xml", "pom.xml"]


def test_invalid_project_path_returns_structured_error(tmp_path: Path) -> None:
    result = scan_project(tmp_path / "does-not-exist")

    assert result["files"] == []
    assert result["main_sources"] == []
    assert result["test_sources"] == []
    assert result["other_java_files"] == []
    assert result["pom_files"] == []
    assert result["risk_signals"] == []
    assert result["errors"] == [f"invalid_project_directory: {tmp_path / 'does-not-exist'}"]


def test_unreadable_source_is_reported_without_aborting_scan(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "src/main/java/App.java"
    source.parent.mkdir(parents=True)
    source.write_text("class App {}", encoding="utf-8")
    (tmp_path / "pom.xml").write_text("<project><artifactId>app</artifactId></project>", encoding="utf-8")
    original_read_text = Path.read_text

    def read_text(path: Path, *args, **kwargs):
        if path == source:
            raise PermissionError("denied")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)

    result = scan_project(tmp_path)

    assert result["main_sources"] == ["src/main/java/App.java"]
    assert result["pom_files"][0]["artifact_id"] == "app"
    assert any(error.startswith("file_read_error: src/main/java/App.java:") for error in result["errors"])


def test_scan_output_is_deterministic(tmp_path: Path) -> None:
    (tmp_path / "src/main/java").mkdir(parents=True)
    (tmp_path / "src/main/java/B.java").write_text("class B {}", encoding="utf-8")
    (tmp_path / "src/main/java/A.java").write_text("class A {}", encoding="utf-8")
    (tmp_path / "pom.xml").write_text("<project><artifactId>demo</artifactId></project>", encoding="utf-8")

    assert scan_project(tmp_path) == scan_project(tmp_path)
