"""Offline tests for orchestration, recovery and result persistence."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src import contracts
from src.rag.retriever import KnowledgeItem
from experiments import runner


class FakeRetriever:
    def retrieve(self, query: str, *, k: int = 5):
        del query
        return [KnowledgeItem("rule-1", "fixture", "Java 17 guidance", 0.9)][:k]


def _project(root: Path, name: str = "legacy-app") -> runner.ProjectSpec:
    path = root / name
    path.mkdir(parents=True)
    (path / "pom.xml").write_text("<project/>", encoding="utf-8")
    return runner.ProjectSpec(name, path, "https://github.com/example/legacy-app", "abc123")


def _config(tmp_path: Path, projects, *, approaches=("A1",), repetitions=1, experiment_id="test-exp"):
    return runner.ExperimentConfig(
        projects=tuple(projects),
        approaches=tuple(approaches),
        repetitions=repetitions,
        output_root=tmp_path / "results",
        experiment_id=experiment_id,
        gemini_model="gemini-test",
        max_migration_attempts=3,
    )


def _result(project: str, approach: str, run_no: int, *, success=True, metrics=True, workspace=None):
    now = datetime.now(timezone.utc).isoformat()
    return {
        "project": project,
        "project_id": Path(project).name,
        "approach": approach,
        "run_no": run_no,
        "success": success,
        "status": "success" if success else "maven_error",
        "started_at": now,
        "ended_at": now,
        "duration_seconds": 12.0 if metrics else None,
        "llm_call_count": 2 if metrics else None,
        "prompt_tokens": 100 if metrics else None,
        "completion_tokens": 30 if metrics else None,
        "total_tokens": 130 if metrics else None,
        "maven_execution_seconds": 5.0 if metrics else None,
        "attempts": 1 if metrics else None,
        "validation_attempts": 1 if metrics else None,
        "changed_files": ["pom.xml"],
        "validation_status": "success" if success else "failure",
        "error": None if success else "Maven failed",
        "final_maven_result": {"ok": success},
        "java17_validation": success,
        "retrieval_history": [],
        "agent_token_usage": {},
        "workspace": str(workspace) if workspace else None,
    }


def _install_dispatch(monkeypatch, tmp_path, *, fail_project=None, result_factory=_result):
    calls = []
    workspaces = []

    def allocate(project):
        workspace = tmp_path / f"workspace-{len(workspaces) + 1}"
        workspace.mkdir()
        workspaces.append(workspace)
        return workspace

    monkeypatch.setattr(contracts, "copy_project", allocate)
    monkeypatch.setattr(runner, "_git_metadata", lambda _path: (None, None))

    def invoke(approach, project, run_no, *args, **kwargs):
        calls.append((approach, project, run_no, args, kwargs))
        workspace = allocate(project)
        failed = fail_project is not None and Path(project).name == fail_project
        return result_factory(project, approach, run_no, success=not failed, workspace=workspace)

    monkeypatch.setattr(contracts, "run_migration", lambda project, approach, run_no, **kwargs: invoke(approach, project, run_no, **kwargs))
    monkeypatch.setattr(
        "src.approaches.single_rag.run_single_rag_migration",
        lambda project, run_no, retriever, **kwargs: invoke("A2", project, run_no, retriever, **kwargs),
    )
    monkeypatch.setattr(
        "src.approaches.multi_rag.run_multi_rag_migration",
        lambda project, run_no, retriever, **kwargs: invoke("A3", project, run_no, retriever, **kwargs),
    )
    return calls, workspaces


def test_runs_one_approach_and_persists_raw_and_normalized_results(monkeypatch, tmp_path):
    project = _project(tmp_path)
    calls, workspaces = _install_dispatch(monkeypatch, tmp_path)
    config = _config(tmp_path, [project])

    outcome = runner.run_experiment(config)

    output = Path(outcome["output_dir"])
    raw_lines = (output / "raw_results.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in raw_lines]
    assert outcome["planned_runs"] == outcome["completed_runs"] == 1
    assert calls[0][0:3] == ("A1", str(project.path), 1)
    assert calls[0][3] == ()
    assert len(workspaces) == 1
    assert records[0]["run_result"]["success"] is True
    with (output / "normalized_results.csv").open(encoding="utf-8", newline="") as handle:
        normalized = list(csv.DictReader(handle))
    assert len(normalized) == 1
    assert normalized[0]["approach"] == "A1"
    assert normalized[0]["total_tokens"] == "130"
    assert (output / "summary_by_approach.csv").is_file()


def test_runs_all_three_through_independent_entry_points_with_same_run_numbers(monkeypatch, tmp_path):
    project = _project(tmp_path)
    calls, workspaces = _install_dispatch(monkeypatch, tmp_path)
    retriever = FakeRetriever()
    config = _config(tmp_path, [project], approaches=("A1", "A2", "A3"))

    runner.run_experiment(config, retriever=retriever)

    assert [call[0] for call in calls] == ["A1", "A2", "A3"]
    assert [call[2] for call in calls] == [1, 1, 1]
    assert calls[1][3][0] is retriever and calls[2][3][0] is retriever
    assert len({str(workspace) for workspace in workspaces}) == 3
    raw = (Path(config.output_root) / config.experiment_id / "raw_results.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in raw]
    assert records[1]["retrieval_backend"].endswith("FakeRetriever")
    assert records[2]["retrieval_backend"].endswith("FakeRetriever")


def test_repeated_runs_get_unique_run_numbers_and_workspaces(monkeypatch, tmp_path):
    project = _project(tmp_path)
    calls, workspaces = _install_dispatch(monkeypatch, tmp_path)
    config = _config(tmp_path, [project], repetitions=3)

    runner.run_experiment(config)

    assert [call[2] for call in calls] == [1, 2, 3]
    assert len({str(workspace) for workspace in workspaces}) == 3


@pytest.mark.parametrize("approaches", [("A2",), ("A3",), ("A1", "A3")])
def test_rag_approaches_require_retriever_before_creating_output(monkeypatch, tmp_path, approaches):
    project = _project(tmp_path)
    _install_dispatch(monkeypatch, tmp_path)
    config = _config(tmp_path, [project], approaches=approaches)

    with pytest.raises(ValueError, match="require an injected real retriever"):
        runner.run_experiment(config)

    assert not (tmp_path / "results").exists()


def test_failed_project_is_recorded_and_other_project_continues(monkeypatch, tmp_path):
    first = _project(tmp_path, "broken")
    second = _project(tmp_path, "healthy")
    calls, _ = _install_dispatch(monkeypatch, tmp_path, fail_project="broken")

    outcome = runner.run_experiment(_config(tmp_path, [first, second]))

    records = [json.loads(line) for line in (Path(outcome["output_dir"]) / "raw_results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(calls) == len(records) == 2
    assert [record["status"] for record in records] == ["maven_error", "success"]
    assert [record["success"] for record in records] == [False, True]


def test_partial_experiment_recovery_skips_completed_and_retries_running(monkeypatch, tmp_path):
    project = _project(tmp_path)
    config = _config(tmp_path, [project], repetitions=2)
    calls, workspaces = _install_dispatch(monkeypatch, tmp_path)
    original = contracts.run_migration

    def interrupt_on_second(project_path, approach, run_no, **kwargs):
        if run_no == 2:
            raise KeyboardInterrupt("simulated interruption")
        return original(project_path, approach, run_no, **kwargs)

    monkeypatch.setattr(contracts, "run_migration", interrupt_on_second)
    with pytest.raises(KeyboardInterrupt):
        runner.run_experiment(config)

    monkeypatch.setattr(contracts, "run_migration", original)
    outcome = runner.run_experiment(config)

    raw = (Path(outcome["output_dir"]) / "raw_results.jsonl").read_text(encoding="utf-8").splitlines()
    assert outcome["completed_runs"] == 2
    assert len(raw) == 2
    assert [json.loads(line)["run_no"] for line in raw] == [1, 2]
    assert [call[2] for call in calls] == [1, 2]
    assert len(workspaces) == 2


def test_duplicate_invocation_resumes_without_duplicate_records_or_overwrite(monkeypatch, tmp_path):
    project = _project(tmp_path)
    calls, _ = _install_dispatch(monkeypatch, tmp_path)
    config = _config(tmp_path, [project])

    first = runner.run_experiment(config)
    second = runner.run_experiment(config)

    assert first["output_dir"] == second["output_dir"]
    assert len(calls) == 1
    records = (Path(first["output_dir"]) / "raw_results.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(records) == 1
    changed_config = _config(tmp_path, [project], repetitions=2)
    with pytest.raises(FileExistsError, match="different configuration"):
        runner.run_experiment(changed_config)


def test_implicit_experiment_id_is_stable_for_recovery(monkeypatch, tmp_path):
    project = _project(tmp_path)
    calls, _ = _install_dispatch(monkeypatch, tmp_path)
    config = runner.ExperimentConfig(
        projects=(project,), approaches=("A1",), output_root=tmp_path / "results",
    )

    first = runner.run_experiment(config)
    second = runner.run_experiment(config)

    assert first["experiment_id"] == second["experiment_id"]
    assert len(calls) == 1


def test_missing_metrics_stay_empty_and_summary_averages_are_withheld(monkeypatch, tmp_path):
    project = _project(tmp_path)
    calls, _ = _install_dispatch(
        monkeypatch,
        tmp_path,
        result_factory=lambda project, approach, run_no, **kwargs: _result(
            project, approach, run_no, metrics=False, **kwargs
        ),
    )
    config = _config(tmp_path, [project], repetitions=2)
    # Make one terminal record entirely absent from metrics by interrupting its runner result.
    original = contracts.run_migration
    monkeypatch.setattr(
        contracts,
        "run_migration",
        lambda project, approach, run_no, **kwargs: original(project, approach, run_no, **kwargs),
    )

    outcome = runner.run_experiment(config)
    output = Path(outcome["output_dir"])
    with (output / "normalized_results.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    with (output / "summary_by_approach.csv").open(encoding="utf-8", newline="") as handle:
        summary = next(csv.DictReader(handle))
    assert len(calls) == len(rows) == 2
    assert rows[0]["prompt_tokens"] == ""
    assert summary["mean_prompt_tokens"] == ""
    assert summary["prompt_tokens_missing"] == "2"
    assert summary["success_rate"] == "1.0"


def test_manifest_and_config_load_relative_paths(tmp_path):
    project = _project(tmp_path, "manifest-app")
    manifest = tmp_path / "projects.csv"
    manifest.write_text(
        "project_id,path,repo,base_commit\n"
        f"manifest-app,{project.path},https://github.com/example/app,deadbeef\n",
        encoding="utf-8",
    )
    loaded = runner.load_project_manifest(manifest)
    assert loaded[0].project_id == "manifest-app"
    assert loaded[0].repository_url == "https://github.com/example/app"
    assert loaded[0].commit == "deadbeef"

    config_file = tmp_path / "experiment.json"
    config_file.write_text(json.dumps({
        "experiment_id": "manifest-test",
        "project_manifest": "projects.csv",
        "approaches": ["A1"],
        "repetitions": 2,
        "output_root": "results",
    }), encoding="utf-8")
    config = runner.load_experiment_config(config_file)
    assert config.projects[0].path == project.path
    assert config.output_root == tmp_path / "results"
    assert config.repetitions == 2


def test_configuration_secrets_are_redacted_and_models_attempts_are_scoped(monkeypatch, tmp_path):
    project = _project(tmp_path)
    calls, _ = _install_dispatch(monkeypatch, tmp_path)
    config = runner.ExperimentConfig(
        projects=(project,), approaches=("A1",), output_root=tmp_path / "results",
        experiment_id="redaction", gemini_model="configured-model", max_migration_attempts=2,
        extra_configuration={"api_key": "must-not-persist", "note": "https://user:pass@example.com/path?access_token=hidden"},
    )
    monkeypatch.setenv("A1_MAX_ATTEMPTS", "9")
    monkeypatch.setenv("LLM_MODEL", "ambient-model")

    outcome = runner.run_experiment(config)

    assert calls
    assert calls[0][3] == ()
    assert __import__("os").environ["A1_MAX_ATTEMPTS"] == "9"
    assert __import__("os").environ["LLM_MODEL"] == "ambient-model"
    manifest_text = (Path(outcome["output_dir"]) / "experiment.json").read_text(encoding="utf-8")
    assert "must-not-persist" not in manifest_text
    assert "user:pass" not in manifest_text
    assert "access_token=hidden" not in manifest_text
    assert "configured-model" in manifest_text
