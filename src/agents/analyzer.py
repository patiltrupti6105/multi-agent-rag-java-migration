"""A3 Analyzer agent: structure migration risks without proposing edits."""

from __future__ import annotations

import json

from src.agents.common import call_agent
from src.agents.schemas import A3Analysis
from src.agents.state import A3State


def analyzer_node(state: A3State) -> dict[str, object]:
    scan = state.get("scan", {})
    summary = {
        "risk_signals": scan.get("risk_signals", []),
        "pom_files": scan.get("pom_files", []),
        "source_files": scan.get("files", []),
        "scanner_errors": scan.get("errors", []),
    }
    prompt = f"""Analyze this Java 8 to Java 17 migration context.
Return structured risks, relevant files, dependency issues, and configuration issues.
Do not propose arbitrary source edits or claim validation success. Base every point on supplied evidence.

Scanner summary:
{json.dumps(summary, ensure_ascii=False, default=str)}

Shared project context:
<project_context>
{state.get('context', '')}
</project_context>
"""
    output, update = call_agent(
        state,
        name="Analyzer",
        prompt=prompt,
        schema=A3Analysis,
        input_summary=summary,
        attempt=0,
        include_knowledge=False,
    )
    if output is not None:
        update["analysis"] = output.model_dump(mode="json")
    return update

