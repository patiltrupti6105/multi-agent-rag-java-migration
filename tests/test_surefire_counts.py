"""Surefire XML is authoritative for Maven test counts when available."""

from pathlib import Path

import pytest

from src.validator import maven as maven_module


class FakeMavenProcess:
    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode

    def communicate(self, timeout=None):
        del timeout
        return self.stdout, self.stderr

    def terminate(self):
        self.returncode = -15

    def kill(self):
        self.returncode = -9


def _run_with_output(monkeypatch, workspace: Path, output: str, returncode: int = 0):
    monkeypatch.setattr(maven_module.shutil, "which", lambda _name: "mvn")
    monkeypatch.setattr(
        maven_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: FakeMavenProcess(output, returncode),
    )
    return maven_module.run_maven(workspace, "test")


def _report(workspace: Path, name: str, xml: str) -> Path:
    directory = workspace / "target" / "surefire-reports"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(xml, encoding="utf-8")
    return path


def test_repeated_maven_summaries_use_final_line_not_sum(tmp_path, monkeypatch):
    summary = "Tests run: 1, Failures: 0, Errors: 0, Skipped: 0"
    result = _run_with_output(monkeypatch, tmp_path, f"[INFO] {summary}\n{summary}\n")

    assert result["tests_run"] == 1
    assert result["tests_failed"] == result["tests_errored"] == result["tests_skipped"] == 0
    assert result["test_counts_source"] == "maven_output_fallback"
    assert any("used the final line" in warning for warning in result["test_report_warnings"])


def test_multiple_surefire_reports_are_aggregated(tmp_path, monkeypatch):
    _report(tmp_path, "TEST-a.xml", '<testsuite tests="2" failures="1" errors="0" skipped="1"/>')
    nested = tmp_path / "module-b" / "target" / "surefire-reports"
    nested.mkdir(parents=True)
    (nested / "TEST-b.xml").write_text(
        '<testsuite tests="3" failures="0" errors="1" skipped="0"/>', encoding="utf-8"
    )

    result = _run_with_output(monkeypatch, tmp_path, "Tests run: 5, Failures: 1, Errors: 1, Skipped: 1\n")

    assert result["tests_run"] == 5
    assert result["tests_failed"] == 1
    assert result["tests_errored"] == 1
    assert result["tests_skipped"] == 1
    assert result["failed"] == 2
    assert result["test_counts_source"] == "surefire_xml"


def test_missing_report_directory_falls_back_to_maven_output(tmp_path, monkeypatch):
    result = _run_with_output(monkeypatch, tmp_path, "Tests run: 4, Failures: 1, Errors: 2, Skipped: 1\n")

    assert (result["tests_run"], result["tests_failed"]) == (4, 1)
    assert (result["tests_errored"], result["tests_skipped"], result["failed"]) == (2, 1, 3)
    assert result["test_counts_source"] == "maven_output_fallback"
    assert any("reports unavailable" in warning for warning in result["test_report_warnings"])


def test_no_reports_or_summary_returns_zero_with_source_none(tmp_path, monkeypatch):
    result = _run_with_output(monkeypatch, tmp_path, "[INFO] BUILD SUCCESS\n")

    assert result["tests_run"] == 0
    assert result["tests_failed"] == result["tests_errored"] == result["tests_skipped"] == 0
    assert result["test_counts_source"] == "none"
    assert result["test_report_warnings"]


def test_malformed_xml_warns_and_uses_output_fallback(tmp_path, monkeypatch):
    _report(tmp_path, "TEST-bad.xml", "<testsuite tests='2'>not closed")
    result = _run_with_output(monkeypatch, tmp_path, "Tests run: 2, Failures: 0, Errors: 1, Skipped: 1\n")

    assert result["tests_run"] == 2
    assert result["tests_errored"] == 1
    assert result["tests_skipped"] == 1
    assert result["test_counts_source"] == "maven_output_fallback"
    assert any("malformed/unreadable" in warning for warning in result["test_report_warnings"])


def test_incomplete_xml_derives_missing_counts_from_testcase_elements(tmp_path, monkeypatch):
    _report(
        tmp_path,
        "TEST-partial.xml",
        '<testsuite><testcase name="fails"><failure/></testcase><testcase name="skips"><skipped/></testcase></testsuite>',
    )
    result = _run_with_output(monkeypatch, tmp_path, "Tests run: 2, Failures: 1, Errors: 0, Skipped: 1\n")

    assert (result["tests_run"], result["tests_failed"]) == (2, 1)
    assert (result["tests_errored"], result["tests_skipped"]) == (0, 1)
    assert result["test_counts_source"] == "surefire_xml_partial"
    assert result["test_report_warnings"]


@pytest.mark.parametrize(
    ("returncode", "expected_ok", "mismatch"),
    [(1, False, False), (0, False, True)],
    ids=["maven-failed", "maven-success-disagrees-with-report"],
)
def test_exit_status_is_preserved_and_report_disagreement_is_noted(
    tmp_path: Path, monkeypatch, returncode: int, expected_ok: bool, mismatch: bool
):
    _report(tmp_path, "TEST-result.xml", '<testsuite tests="1" failures="1" errors="0" skipped="0"/>')
    output = "[INFO] Maven output retained for diagnosis\n"
    result = _run_with_output(monkeypatch, tmp_path, output, returncode)

    assert result["ok"] is expected_ok
    assert result["status"] == "failure"
    assert result["maven_status"] == ("success" if returncode == 0 else "failure")
    assert result["tests_failed"] == 1
    assert result["stdout"] == output
    assert any("although Surefire reports" in warning for warning in result["test_report_warnings"]) is mismatch
