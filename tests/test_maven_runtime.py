"""Deterministic checks for Maven's reported Java runtime."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.validator import maven as maven_module


class FakeProcess:
    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.timeouts: list[int | None] = []
        self.terminated = False
        self.killed = False

    def communicate(self, timeout: int | None = None):
        self.timeouts.append(timeout)
        return self.stdout, self.stderr

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True


def _install(monkeypatch, process: FakeProcess) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    def popen(command, **kwargs):
        calls.append({"command": command, **kwargs})
        return process

    monkeypatch.setattr(maven_module.shutil, "which", lambda name: "mvn")
    monkeypatch.setattr(maven_module.subprocess, "Popen", popen)
    return calls


def test_detects_java_17_from_maven_version_output(tmp_path: Path, monkeypatch) -> None:
    process = FakeProcess(
        stdout="Apache Maven 3.9.16\nJava version: 17.0.21, vendor: Eclipse Adoptium, runtime: hidden"
    )
    calls = _install(monkeypatch, process)

    result = maven_module.inspect_maven_runtime(tmp_path)

    assert result["status"] == "success"
    assert result["java_version"] == "17.0.21"
    assert result["java_major"] == 17
    assert result["vendor"] == "Eclipse Adoptium"
    assert result["compatible_java17"] is True
    assert calls[0]["command"] == ["mvn", "-version"]
    assert calls[0]["shell"] is False


def test_distinguishes_java_17_pom_target_from_non_17_maven_runtime(tmp_path: Path, monkeypatch) -> None:
    process = FakeProcess(stdout="Java version: 11.0.24, vendor: Eclipse Adoptium")
    _install(monkeypatch, process)

    result = maven_module.inspect_maven_runtime(tmp_path)

    assert result["status"] == "success"
    assert result["java_major"] == 11
    assert result["compatible_java17"] is False


@pytest.mark.parametrize(
    ("stdout", "stderr", "expected_status"),
    [
        ("Apache Maven 3.9.16", "", "runtime_unparseable"),
        ("Apache Maven", "JAVA_HOME is not set", "java_unavailable"),
        ("Java version: seventeen", "", "runtime_unparseable"),
    ],
    ids=["missing-version", "java-unavailable", "invalid-version"],
)
def test_missing_or_unparseable_java_version_is_explicit(
    tmp_path: Path, monkeypatch, stdout: str, stderr: str, expected_status: str
) -> None:
    _install(monkeypatch, FakeProcess(stdout=stdout, stderr=stderr, returncode=1 if stderr else 0))

    result = maven_module.inspect_maven_runtime(tmp_path)

    assert result["status"] == expected_status
    assert result["java_version"] is None
    assert result["compatible_java17"] is False
    assert result["error"]


def test_missing_maven_is_reported_as_runtime_verification_failure(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(maven_module.shutil, "which", lambda _name: None)

    result = maven_module.inspect_maven_runtime(tmp_path)

    assert result["status"] == "maven_unavailable"
    assert result["compatible_java17"] is False
    assert "not found on PATH" in result["error"]


def test_maven_runtime_process_start_failure_is_reported(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(maven_module.shutil, "which", lambda _name: "mvn")
    monkeypatch.setattr(
        maven_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError("launch denied")),
    )

    result = maven_module.inspect_maven_runtime(tmp_path)

    assert result["status"] == "runtime_verification_failed"
    assert result["java_version"] is None
    assert "launch denied" in result["error"]


def test_runtime_check_timeout_terminates_maven(tmp_path: Path, monkeypatch) -> None:
    class TimeoutProcess(FakeProcess):
        def communicate(self, timeout=None):
            self.timeouts.append(timeout)
            if len(self.timeouts) == 1:
                raise maven_module.subprocess.TimeoutExpired("mvn -version", timeout)
            self.returncode = -15
            return "partial", ""

    process = TimeoutProcess()
    _install(monkeypatch, process)

    result = maven_module.inspect_maven_runtime(tmp_path, timeout=1)

    assert process.terminated is True
    assert result["status"] == "runtime_verification_timeout"
    assert result["java_version"] is None
