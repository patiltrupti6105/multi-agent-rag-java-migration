"""Offline tests for MigrationBench screening helpers."""

from screening.screen import (
    DATASET_COLUMNS,
    CommandTimeoutError,
    SCREENING_COLUMNS,
    _recommendation,
    parse_maven_output,
    repository_url,
    screen_candidate,
    screen_csv,
)
from screening.screen import CommandResult


def test_dataset_schema_matches_migrationbench_metadata() -> None:
    assert DATASET_COLUMNS == (
        "repo",
        "base_commit",
        "num_java_files",
        "num_loc",
        "num_pom_xml",
        "num_src_test_java_files",
        "num_test_cases",
        "license",
    )


def test_repository_slug_is_converted_to_github_clone_url() -> None:
    assert repository_url("amazon-science/example") == (
        "https://github.com/amazon-science/example.git"
    )
    assert repository_url("https://example.org/team/repo.git") == (
        "https://example.org/team/repo.git"
    )


def test_maven_output_separates_compile_and_test_failures() -> None:
    output = """[INFO] Tests run: 12, Failures: 1, Errors: 0, Skipped: 0
[INFO] BUILD FAILURE
"""
    assert parse_maven_output(output) == ("pass", "fail")

    compile_error = "[ERROR] COMPILATION ERROR : cannot find symbol"
    assert parse_maven_output(compile_error) == ("fail", "unknown")
    old_surefire_output = "[INFO] Tests run: 12, Failures: 0, Errors: 0"
    assert parse_maven_output(old_surefire_output) == ("pass", "pass")


def test_screening_recommendation_does_not_select_final_split() -> None:
    recommendation = _recommendation("pass", "pass", 42.0, 1, 12)
    assert recommendation == "passes_automatic_filters_review_external_services"
    assert _recommendation("unknown", "unknown", None, None, None) == (
        "manual_review_incomplete_screen"
    )
    assert _recommendation("pass", "pass", 42.0, 2, 12) == (
        "does_not_meet_automatic_filters"
    )


def test_java_and_maven_preflight_requires_maven_39_and_java17(monkeypatch) -> None:
    monkeypatch.setattr("screening.screen.shutil.which", lambda name: name)
    outputs = iter(
        [
            CommandResult(0, 'openjdk version "17.0.21"', 0.01),
            CommandResult(
                0,
                "Apache Maven 3.9.4\nJava version: 17.0.21, vendor: Eclipse Adoptium",
                0.01,
            ),
        ]
    )
    monkeypatch.setattr("screening.screen.run_command", lambda *args, **kwargs: next(outputs))

    from screening.screen import check_java17_maven

    check_java17_maven()


def test_candidate_timeout_records_duration_and_error(monkeypatch) -> None:
    monkeypatch.setattr("screening.screen.shutil.which", lambda _: "mvn")
    monkeypatch.setattr("screening.screen._pom_count", lambda _: 1)

    def fake_command(command, **kwargs):
        if command[-2:] == ["rev-parse", "HEAD"]:
            return CommandResult(0, "abc123\n", 0.01)
        if command[0] == "git":
            return CommandResult(0, "", 0.01)
        raise CommandTimeoutError("Maven timeout", seconds=300.0, output="partial output")

    monkeypatch.setattr("screening.screen.run_command", fake_command)
    row = {
        "repo": "owner/repo",
        "base_commit": "abc123",
        "num_test_cases": "12",
        "license": "MIT",
    }

    screened = screen_candidate(row)

    assert screened["jdk17_build_seconds"] == "300.000"
    assert screened["screening_error"] == "Maven timeout\npartial output"
    assert screened["screening_recommendation"] == "does_not_meet_automatic_filters"


def test_candidate_records_only_mocked_maven_outcome(monkeypatch) -> None:
    monkeypatch.setattr("screening.screen.shutil.which", lambda _: "mvn")
    monkeypatch.setattr("screening.screen._pom_count", lambda _: 1)

    def fake_command(command, **kwargs):
        if command[-2:] == ["rev-parse", "HEAD"]:
            return CommandResult(0, "abc123\n", 0.01)
        if "test" in command:
            return CommandResult(
                0,
                "[INFO] Tests run: 12, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS",
                3.25,
            )
        return CommandResult(0, "", 0.01)

    monkeypatch.setattr("screening.screen.run_command", fake_command)
    row = {
        "repo": "owner/repo",
        "base_commit": "abc123",
        "num_test_cases": "12",
        "license": "MIT",
    }
    screened = screen_candidate(row)

    assert screened["jdk17_compile_status"] == "pass"
    assert screened["jdk17_test_status"] == "pass"
    assert screened["jdk17_build_seconds"] == "3.250"
    assert screened["observed_pom_count"] == "1"
    assert screened["screening_recommendation"] == (
        "passes_automatic_filters_review_external_services"
    )


def test_screen_csv_preserves_dataset_fields_and_adds_screen_columns(tmp_path, monkeypatch) -> None:
    import csv

    input_csv = tmp_path / "input.csv"
    output_csv = tmp_path / "repos_candidates.csv"
    headers = ",".join(DATASET_COLUMNS)
    input_csv.write_text(
        f"{headers}\nowner/repo,abc123,12,300,1,4,12,MIT\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("screening.screen.check_java17_maven", lambda: None)
    monkeypatch.setattr(
        "screening.screen.screen_candidate",
        lambda row: {
            **row,
            "jdk17_compile_status": "pass",
            "jdk17_test_status": "pass",
            "jdk17_build_seconds": "4.250",
            "observed_pom_count": "1",
            "screening_recommendation": "passes_automatic_filters_review_external_services",
            "screening_error": "",
            "external_services_review": "",
            "manual_split": "",
        },
    )

    assert screen_csv(input_csv, output_csv) == 1

    with output_csv.open("r", encoding="utf-8", newline="") as result_file:
        reader = csv.DictReader(result_file)
        row = next(reader)
        assert set(DATASET_COLUMNS + SCREENING_COLUMNS) == set(reader.fieldnames)
        assert row["repo"] == "owner/repo"
        assert row["jdk17_build_seconds"] == "4.250"
