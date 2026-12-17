"""Prepare one ten-repository cohort and reuse prior measured outcomes."""
from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from experiments import runner

ROOT = Path(__file__).resolve().parents[1]
DATE_TAG = "2026-12-16"
SOURCES = {
    1: "person2-mixed-final-part1-2026-12-14",
    2: "person2-mixed-final-part2-2026-12-14",
    3: "person2-mixed-final-part3-2026-12-14",
}
SELECTED = {
    "Addicticks/jTextTime": (2, "too_easy"),
    "coenvl/jSAM": (2, "too_easy"),
    "dianpoint/summer": (3, "too_easy"),
    "Contargo/intermodal-domain": (1, "too_easy"),
    "confluentinc/castle": (2, "too_easy"),
    "cloudspannerecosystem/pgadapter": (1, "too_easy"),
    "CleverTap/supertest-maven-plugin": (1, "inconclusive"),
    "artipie/cargo-adapter": (3, "inconclusive"),
    "artipie/npm-proxy-adapter": (3, "inconclusive"),
    "antkorwin/xsync": (2, "infrastructure_blocked"),
}


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f"CSV has no header: {path}")
        return list(reader.fieldnames), list(reader)


def write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"Invalid JSON at {path}:{line_number}") from error
        if isinstance(record, dict):
            records.append(record)
    return records


def reusable(record: dict[str, Any]) -> bool:
    result = record.get("run_result")
    if not isinstance(result, dict):
        return False
    return (result.get("status") == "success" and result.get("success") is True) or result.get("status") == "max_attempts_reached"


def rekey(record: dict[str, Any], experiment_id: str) -> dict[str, Any]:
    updated = dict(record)
    updated["source_experiment_id"] = record.get("experiment_id")
    updated["experiment_id"] = experiment_id
    updated["run_key"] = json.dumps(
        [experiment_id, str(record["project_id"]), str(record["approach"]), int(record["run_no"])],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return updated


def prepare() -> dict[str, Any]:
    source_rows: dict[str, dict[str, str]] = {}
    fields: list[str] | None = None
    for part, source_id in SOURCES.items():
        csv_fields, rows = read_csv(ROOT / "data" / f"final_experiment_repos_part{part}.csv")
        if fields is None:
            fields = csv_fields
        for row in rows:
            if row["project_id"] in SELECTED:
                source_rows[row["project_id"]] = row
    if fields is None or set(source_rows) != set(SELECTED):
        raise ValueError(f"Could not resolve selected rows: {set(SELECTED) - set(source_rows)}")
    for project_id, (part, expected_category) in SELECTED.items():
        if SOURCES[part] not in SOURCES.values():
            raise ValueError(f"Unknown source part for {project_id}")
        if source_rows[project_id].get("free_fix_classification") != expected_category:
            raise ValueError(f"Screening category mismatch for {project_id}")

    experiment_id = f"person2-reduced10-final-{DATE_TAG}"
    manifest = ROOT / "data" / "final_experiment_repos_reduced10.csv"
    config_path = ROOT / "experiments" / "experiment_person2_reduced10_final.json"
    output_dir = ROOT / "results" / experiment_id
    retry_plan = ROOT / "data" / "final_experiment_reduced10_retry_plan.csv"
    protocol = ROOT / "data" / "final_experiment_reduced10_protocol.md"
    targets = [manifest, config_path, output_dir, retry_plan, protocol]
    existing = [str(path) for path in targets if path.exists()]
    if existing:
        raise FileExistsError("Refusing to overwrite reduced-ten files: " + ", ".join(existing))

    ordered_rows = [source_rows[project_id] for project_id in SELECTED]
    write_csv(manifest, fields, ordered_rows)
    config = {
        "experiment_id": experiment_id,
        "project_manifest": "../data/final_experiment_repos_reduced10.csv",
        "approaches": ["A1", "A2", "A3"],
        "repetitions": 3,
        "first_run_no": 1,
        "output_root": "../results",
        "knowledge_token_budget": 3000,
        "max_migration_attempts": 4,
        "gemini_model": "gemini-3.8-flash",
    }
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    parsed = runner.load_experiment_config(config_path)
    output_dir, _metadata = runner._open_experiment(parsed, experiment_id, output_dir)

    all_prior: list[dict[str, Any]] = []
    for part, source_id in SOURCES.items():
        ids = {project_id for project_id, (source_part, _cat) in SELECTED.items() if source_part == part}
        all_prior.extend(
            row for row in read_jsonl(ROOT / "results" / source_id / "raw_results.jsonl")
            if row.get("project_id") in ids
        )
    saved = [rekey(row, experiment_id) for row in all_prior if reusable(row)]
    prior_by_key = {
        (row.get("project_id"), row.get("approach"), int(row.get("run_no", 0))): row
        for row in all_prior
    }
    saved_keys = {
        (row.get("project_id"), row.get("approach"), int(row.get("run_no", 0)))
        for row in saved
    }
    checkpoint = {}
    raw_path = output_dir / "raw_results.jsonl"
    timestamp = datetime.now(timezone.utc).isoformat()
    for row in saved:
        runner._append_raw_record(raw_path, [], row)
        checkpoint[row["run_key"]] = {"state": "completed", "updated_at": timestamp, "record": row}
    runner._write_checkpoint(output_dir / "checkpoint.json", checkpoint)

    plan = []
    for project_id, (_part, category) in SELECTED.items():
        for run_no in (1, 2, 3):
            for approach in ("A1", "A2", "A3"):
                key = (project_id, approach, run_no)
                previous = prior_by_key.get(key, {})
                disposition = "reuse_saved_outcome" if key in saved_keys else (
                    "retry_prior_error" if previous else "not_yet_run"
                )
                plan.append({
                    "project_id": project_id,
                    "free_fix_classification": category,
                    "approach": approach,
                    "run_no": run_no,
                    "disposition": disposition,
                    "prior_status": (previous.get("run_result") or {}).get("status", ""),
                    "source_experiment_id": previous.get("experiment_id", SOURCES[SELECTED[project_id][0]]),
                    "new_experiment_id": experiment_id,
                })
    write_csv(
        retry_plan,
        ["project_id", "free_fix_classification", "approach", "run_no", "disposition", "prior_status", "source_experiment_id", "new_experiment_id"],
        plan,
    )
    retry_count = sum(row["disposition"] == "retry_prior_error" for row in plan)
    new_count = sum(row["disposition"] == "not_yet_run" for row in plan)
    protocol.write_text(
        "# Reduced Person 2 ten-repository cohort\n\n"
        "This exploratory protocol revision uses 10 repositories: 6 easy, 3 inconclusive, and 1 infrastructure-blocked. "
        "Each runs A1/A2/A3 three times, for 90 planned run identities. The six easy projects include all repositories "
        "with previously recorded successes, so all 22 such outcomes are reused. This convenience sample preserves work "
        "and category variation; it is not a fresh random sample.\n\n"
        "Prior provider/network errors in retained repositories are omitted from the new raw results and retried. "
        "Unattempted run cells run normally. The original 36-project result folders remain unchanged. Analyze only this "
        "new reduced-ten output for the revised execution and report the protocol change as exploratory. The retry plan "
        "lists each run disposition.\n",
        encoding="utf-8",
    )
    return {
        "planned_runs": len(plan),
        "reused_outcomes": len(saved),
        "prior_errors_to_retry": retry_count,
        "not_yet_run": new_count,
        "remaining_run_cells": retry_count + new_count,
        "category_counts": {
            "easy": sum(category == "too_easy" for _part, category in SELECTED.values()),
            "inconclusive": sum(category == "inconclusive" for _part, category in SELECTED.values()),
            "infrastructure_blocked": sum(category == "infrastructure_blocked" for _part, category in SELECTED.values()),
        },
        "retry_plan": str(retry_plan),
    }


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(prepare(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
