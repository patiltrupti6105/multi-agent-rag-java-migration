"""Tests for Maven execution using mocked subprocesses."""

from pathlib import Path
import subprocess

import pytest

from src import contracts
from src.validator import maven as maven_module
from src.validator.maven import ALLOWED_GOALS, run_maven


class FakeProcess:
    def __init__(
        self,
        *,
        stdout: str = "",
        stderr: str = "",
        returncode: int = 0,
        timeout_once: bool = False,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.timeout_once = timeout_once
        self.communicate_calls = 0
        self.timeouts: list[float | None] = []
        self.terminated = False
        self.killed = False

    def communicate(self, timeout=None):
        self.communicate_calls += 1
        self.timeouts.append(timeout)
        if self.timeout_once and self.communicate_calls == 1:
            raise subprocess.TimeoutExpired("mvn", timeout, output=b"partial output", stderr=b"partial error")
        return self.stdout, self.stderr

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


def _install_fake_process(monkeypatch, process: FakeProcess, calls: list[dict[str, object]]) -> None:
    monkeypatch.setattr(maven_module.shutil, "which", lambda name: "mvn.exe")

    def popen(command, **kwargs):
        calls.append({"command": command, **kwargs})
        return process

    monkeypatch.setattr(maven_module.subprocess, "Popen", popen)


@pytest.mark.parametrize("goal", sorted(ALLOWED_GOALS))
def test_supported_goals_are_passed_as_separate_arguments(
    tmp_path: Path, monkeypatch, goal: str
) -> None:
    process = FakeProcess(stdout="[INFO] BUILD SUCCESS\n")
    calls: list[dict[str, object]] = []
    _install_fake_process(monkeypatch, process, calls)

    result = run_maven(tmp_path, goal)

    assert result["ok"] is True
    assert result["status"] == "success"
    assert result["exit_code"] == 0
    assert result["command"][-1] == goal
    assert calls[0]["command"] == result["command"]
    assert calls[0]["cwd"] == tmp_path.resolve()
    assert calls[0]["shell"] is False
    assert "-Dmaven.repo.local=" + str(tmp_path.resolve() / ".maven-repository") in result["command"]


def test_success_captures_output_exit_code_duration_and_contract_shape(
    tmp_path: Path, monkeypatch
) -> None:
    process = FakeProcess(
        stdout="[INFO] Tests run: 4, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n",
        stderr="warning from Maven\n",
    )
    calls: list[dict[str, object]] = []
    _install_fake_process(monkeypatch, process, calls)
    times = iter([20.0, 21.75])
    monkeypatch.setattr(maven_module.time, "monotonic", lambda: next(times))

    result = contracts.run_maven(tmp_path, "test", timeout=23)

    assert result["ok"] is True
    assert result["status"] == "success"
    assert result["exit_code"] == 0
    assert result["stdout"].startswith("[INFO] Tests run: 4")
    assert result["stderr"] == "warning from Maven\n"
    assert "[stderr]" in result["log"]
    assert result["tests_run"] == 4
    assert result["failed"] == 0
    assert result["duration_seconds"] == 1.75
    assert process.timeouts == [23]
    assert calls[0]["text"] is True
    assert calls[0]["stdout"] == subprocess.PIPE
    assert calls[0]["stderr"] == subprocess.PIPE


@pytest.mark.parametrize(
    ("goal", "summary", "tests_run", "failed"),
    [
        ("compile", "[ERROR] Compilation failure: cannot find symbol", 0, 0),
        ("test", "[ERROR] Tests run: 6, Failures: 2, Errors: 1, Skipped: 0", 6, 3),
    ],
)
def test_nonzero_exit_preserves_maven_diagnostics(
    tmp_path: Path,
    monkeypatch,
    goal: str,
    summary: str,
    tests_run: int,
    failed: int,
) -> None:
    process = FakeProcess(stdout=f"{summary}\n[INFO] BUILD FAILURE\n", returncode=1)
    calls: list[dict[str, object]] = []
    _install_fake_process(monkeypatch, process, calls)

    result = run_maven(tmp_path, goal)

    assert result["ok"] is False
    assert result["status"] == "failure"
    assert result["exit_code"] == 1
    assert any("[ERROR]" in line for line in result["errors"])
    assert summary in result["stdout"]
    assert result["tests_run"] == tests_run
    assert result["failed"] == failed


def test_maven_unavailable_returns_actionable_error(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(maven_module.shutil, "which", lambda name: None)

    result = run_maven(tmp_path, "compile")

    assert result["ok"] is False
    assert result["status"] == "error"
    assert result["exit_code"] is None
    assert "not found on PATH" in result["stderr"]
    assert result["command"][0] == "mvn"


def test_timeout_terminates_process_and_keeps_partial_diagnostics(
    tmp_path: Path, monkeypatch
) -> None:
    process = FakeProcess(stdout="completed stdout", stderr="completed stderr", timeout_once=True)
    calls: list[dict[str, object]] = []
    _install_fake_process(monkeypatch, process, calls)

    result = run_maven(tmp_path, "package", timeout=2)

    assert process.terminated is True
    assert process.killed is False
    assert process.communicate_calls == 2
    assert result["status"] == "timeout"
    assert result["ok"] is False
    assert result["exit_code"] == -15
    assert result["errors"][0] == "Maven command timed out after 2 seconds"
    assert process.timeouts[0] == 2


def test_timeout_kills_process_if_termination_does_not_finish(
    tmp_path: Path, monkeypatch
) -> None:
    process = FakeProcess(stdout="done", timeout_once=True)
    calls: list[dict[str, object]] = []
    _install_fake_process(monkeypatch, process, calls)

    def communicate(timeout=None):
        process.communicate_calls += 1
        process.timeouts.append(timeout)
        if process.communicate_calls <= 2:
            raise subprocess.TimeoutExpired("mvn", timeout)
        return process.stdout, process.stderr

    monkeypatch.setattr(process, "communicate", communicate)

    result = run_maven(tmp_path, "test", timeout=1)

    assert process.terminated is True
    assert process.killed is True
    assert result["status"] == "timeout"


def test_missing_or_invalid_workspace_does_not_start_process(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    process = FakeProcess()
    _install_fake_process(monkeypatch, process, calls)

    missing = run_maven(tmp_path / "missing", "test")
    file_path = tmp_path / "file"
    file_path.write_text("not a workspace", encoding="utf-8")
    not_directory = run_maven(file_path, "test")

    assert missing["status"] == "error"
    assert "Invalid workspace path" in missing["stderr"]
    assert not_directory["status"] == "error"
    assert "not a directory" in not_directory["stderr"]
    assert calls == []


def test_unsupported_goal_and_shell_injection_are_rejected(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    _install_fake_process(monkeypatch, FakeProcess(), calls)

    unsupported = run_maven(tmp_path, "test; whoami")
    empty = run_maven(tmp_path, "  ")

    assert unsupported["status"] == "error"
    assert "Unsupported Maven goal" in unsupported["stderr"]
    assert empty["status"] == "error"
    assert calls == []


def test_process_start_error_is_reported(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(maven_module.shutil, "which", lambda name: "mvn")

    def fail_popen(command, **kwargs):
        del command, kwargs
        raise PermissionError("execution denied")

    monkeypatch.setattr(maven_module.subprocess, "Popen", fail_popen)

    result = run_maven(tmp_path, "compile")

    assert result["status"] == "error"
    assert "execution denied" in result["stderr"]
    assert result["exit_code"] is None
