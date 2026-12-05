"""A3 Migrator agent: propose and safely apply structured file edits."""

from __future__ import annotations

import json
import time

from src import contracts
from src.agents.common import call_agent
from src.agents.planner import _knowledge_section
from src.agents.schemas import A3EditSet
from src.agents.state import A3State
from src.migration.engine import (
    _disables_maven_tests,
    _edit_rejection_message,
    _is_test_path,
)
from src.schemas import EditSet


def migrator_node(state: A3State) -> dict[str, object]:
    proposed_attempt = int(state.get("attempt", 0)) + 1
    plan = state.get("current_plan", {})
    prompt = f"""Implement the approved migration plan for Java 8 to Java 17.
Preserve behavior, make the smallest valid changes, and prefer pom.xml changes where appropriate.
Never modify, delete, skip, disable, or exclude tests. Keep the compiler level at Java 17.
Use retrieved knowledge only when relevant. Return complete file replacements in the required structured edit format.
Report model-reported reference IDs in used_knowledge_ids only if they informed your proposal.
{_knowledge_section(state.get('knowledge_text', ''))}

Migration plan:
{json.dumps(plan, ensure_ascii=False, default=str)}

Project context:
<project_context>
{state.get('context', '')}
</project_context>
"""
    output, update = call_agent(
        state,
        name="Migrator",
        prompt=prompt,
        schema=A3EditSet,
        input_summary={"attempt": proposed_attempt, "plan": plan},
        attempt=proposed_attempt,
    )
    if output is None:
        return update

    editset = EditSet(changes=output.changes, summary=output.summary)
    attempt_record: dict[str, object] = {
        "attempt": proposed_attempt,
        "summary": editset.summary,
        "edited_files": [change.path.replace("\\", "/") for change in editset.changes],
        "edit_result": None,
        "maven_result": None,
        "validation_errors": [],
        "status": "proposal_generated",
        "error": None,
        "plan": plan,
        "diagnosis": state.get("current_diagnosis", {}),
        "retrieved_ids": list(state.get("retrieved_ids", [])),
        "included_knowledge_ids": list(state.get("included_knowledge_ids", [])),
        "model_reported_used_knowledge_ids": list(output.used_knowledge_ids),
        "duration_seconds": 0.0,
        "_started_at": time.monotonic(),
    }
    history = list(state.get("attempt_history", []))
    history.append(attempt_record)
    update.update(
        pending_editset=editset,
        attempt=proposed_attempt,
        attempt_history=history,
    )
    if proposed_attempt > 1 and state.get("repair_history"):
        repairs = [dict(entry) for entry in state["repair_history"]]
        repairs[-1]["proposal_attempt"] = proposed_attempt
        update["repair_history"] = repairs

    forbidden_tests = [change.path for change in editset.changes if _is_test_path(change.path)]
    skipping_poms = [
        change.path
        for change in editset.changes
        if change.path.lower().endswith("pom.xml") and _disables_maven_tests(change.new_content)
    ]
    if forbidden_tests or skipping_poms:
        details = []
        if forbidden_tests:
            details.append("Test files are read-only; rejected: " + ", ".join(sorted(set(forbidden_tests))))
        if skipping_poms:
            details.append("POM edits that disable Maven tests are not allowed: " + ", ".join(sorted(set(skipping_poms))))
        return _finish_proposal_error(update, history, "; ".join(details), "edit_rejected")

    try:
        edit_result = contracts.apply_edits(state["workspace"], editset)
    except Exception as error:
        return _finish_proposal_error(update, history, f"{type(error).__name__}: {error}", "edit_error")
    if not isinstance(edit_result, dict) or not edit_result.get("success"):
        return _finish_proposal_error(
            update,
            history,
            _edit_rejection_message(edit_result),
            "edit_rejected",
            edit_result=edit_result if isinstance(edit_result, dict) else None,
        )

    updated_history = [dict(entry) for entry in update["attempt_history"]]
    updated_history[-1]["edit_result"] = edit_result
    updated_history[-1]["status"] = "edits_applied"
    changed_files = list(state.get("changed_files", []))
    for path in edit_result.get("changed_files", edit_result.get("paths", [])):
        if isinstance(path, str) and path not in changed_files:
            changed_files.append(path)
    update["attempt_history"] = updated_history
    update["changed_files"] = changed_files
    return update


def _finish_proposal_error(
    update: dict[str, object],
    history: list[dict[str, object]],
    message: str,
    status: str,
    *,
    edit_result: dict[str, object] | None = None,
) -> dict[str, object]:
    updated_history = [dict(entry) for entry in update["attempt_history"]]
    started = updated_history[-1].pop("_started_at", None)
    duration = round(time.monotonic() - started, 6) if isinstance(started, (int, float)) else 0.0
    updated_history[-1].update(
        status=status,
        error=message,
        edit_result=edit_result,
        duration_seconds=duration,
    )
    update["attempt_history"] = updated_history
    update["terminal_status"] = status
    update["terminal_error"] = message
    return update

