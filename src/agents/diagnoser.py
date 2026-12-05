"""A3 Diagnoser agent: classify the latest Maven failure for a repair plan."""

from __future__ import annotations

import json

from src.agents.common import call_agent
from src.agents.schemas import A3Diagnosis
from src.agents.state import A3State


def diagnoser_node(state: A3State) -> dict[str, object]:
    attempt = int(state.get("attempt", 0))
    validation_errors = list(state.get("validation_errors", []))
    maven_result = state.get("maven_result", {})
    prompt = f"""Diagnose the latest failed Java 17 Maven validation.
Classify the errors, identify likely causes and affected files, and recommend targeted repair actions.
Do not claim the build passed and do not suggest modifying or disabling tests.

Migration analysis:
{json.dumps(state.get('analysis', {}), ensure_ascii=False, default=str)}

Validation errors:
{json.dumps(validation_errors, ensure_ascii=False)}

Maven result summary:
{json.dumps({key: maven_result.get(key) for key in ('status', 'exit_code', 'tests_run', 'tests_failed', 'tests_errored', 'tests_skipped')}, ensure_ascii=False, default=str)}
"""
    output, update = call_agent(
        state,
        name="Diagnoser",
        prompt=prompt,
        schema=A3Diagnosis,
        input_summary={"attempt": attempt, "validation_errors": validation_errors},
        attempt=attempt,
        include_knowledge=False,
    )
    if output is not None:
        diagnosis = output.model_dump(mode="json")
        update["current_diagnosis"] = diagnosis
        diagnoses = list(state.get("diagnoses", []))
        diagnoses.append(diagnosis)
        update["diagnoses"] = diagnoses
        if state.get("repair_history"):
            repairs = [dict(entry) for entry in state["repair_history"]]
            repairs[-1]["diagnosis"] = diagnosis
            update["repair_history"] = repairs
    return update

