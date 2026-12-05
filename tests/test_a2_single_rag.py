"""Offline tests for A2 retrieval, prompt grounding, and shared repair flow."""

from __future__ import annotations

from src import contracts
from src.approaches.single_rag import run_single_rag_migration
from src.llm.client import AskResult
from src.migration.engine import (
    DEFAULT_KNOWLEDGE_TOKEN_BUDGET,
    KNOWLEDGE_TOKEN_COUNT_METHOD,
    build_knowledge_block,
    estimate_knowledge_tokens,
    format_knowledge_block,
    initial_retrieval_queries,
    normalize_error_signature,
    repair_retrieval_queries,
    retrieve_knowledge,
)
from src.rag.retriever import KnowledgeItem
from src.schemas import A2EditSet, EditSet
from tests.test_a1_migration import (
    _editset,
    _make_project,
    _maven,
    _mock_workspace,
)


class FakeRetriever:
    def __init__(self, by_query=None):
        self.by_query = by_query or {}
        self.queries: list[str] = []

    def retrieve(self, query: str, *, k: int = 5):
        self.queries.append(query)
        return self.by_query.get(query, [])[:k]


def _run(monkeypatch, tmp_path, *, retriever, outcomes=None, ask_responses=None):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    scan_project = contracts.scan_project
    monkeypatch.setattr(
        contracts,
        "scan_project",
        lambda workspace: {
            **scan_project(workspace),
            "risk_signals": [{"category": "removed_java_ee_module", "symbol": "javax.xml.bind"}],
        },
    )
    prompts: list[str] = []
    proposals = iter(ask_responses or [AskResult(_editset(), 100, 20, 1)])
    monkeypatch.setattr(contracts, "ask_with_usage", lambda prompt, **kwargs: prompts.append(prompt) or next(proposals))
    maven = iter(outcomes or [_maven(ok=True)])
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: next(maven))
    result = run_single_rag_migration(str(source), 1, retriever)
    return result, prompts


def test_a2_retrieves_before_initial_migration_and_records_ids(monkeypatch, tmp_path):
    item = KnowledgeItem("rc-001", "Oracle migration guide", "JAXB was removed after JDK 8.", 0.9)
    retriever = FakeRetriever({"javax.xml.bind removed Java EE module Java 17 migration": [item]})
    result, prompts = _run(monkeypatch, tmp_path, retriever=retriever)

    assert retriever.queries
    assert "<knowledge id=\"rc-001\" source=\"Oracle migration guide\"" in prompts[0]
    assert result["attempt_history"][0]["retrieved_ids"] == ["rc-001"]
    assert result["attempt_history"][0]["retrieval_seconds"] >= 0
    assert result["retrieval_history"][0]["retrieved_ids"] == ["rc-001"]
    assert result["retrieval_history"][0]["stage"] == "initial"
    assert result["llm_call_count"] == 1
    assert result["prompt_tokens"] == 100
    assert result["completion_tokens"] == 20
    assert result["total_tokens"] is None
    assert result["started_at"] and result["ended_at"]
    assert result["maven_execution_seconds"] >= 0


def test_a2_retrieves_again_after_failed_validation(monkeypatch, tmp_path):
    retriever = FakeRetriever()
    result, _ = _run(
        monkeypatch,
        tmp_path,
        retriever=retriever,
        outcomes=[
            _maven(ok=False, status="failure", errors=["[ERROR] COMPILATION FAILURE /tmp/a/src/App.java:[8,2] cannot find symbol"]),
            _maven(ok=True),
        ],
        ask_responses=[AskResult(_editset(), 100, 20), AskResult(_editset(), 80, 15)],
    )

    assert result["success"] is True
    assert len(retriever.queries) >= 2
    assert "cannot find symbol" in retriever.queries[-1]
    assert len(result["attempt_history"]) == 2


def test_retrieval_deduplicates_ranks_and_caps_at_five():
    retriever = FakeRetriever({
        "first": [KnowledgeItem(f"id-{i}", f"source-{i}", "body", float(i)) for i in (5, 4, 3, 2, 1)],
        "second": [KnowledgeItem("id-5", "s2", "better body", 6.0)],
    })

    items = retrieve_knowledge(retriever, ["first", "second"])

    assert len(items) == 5
    assert len({item.id for item in items}) == 5
    assert items[0].id == "id-5"
    assert sum(item.id == "id-5" for item in items) == 1


def test_initial_queries_are_deterministic_and_one_per_distinct_signal():
    scan = {"risk_signals": [
        {"category": "internal_jdk_api", "symbol": "sun.misc.Unsafe"},
        {"category": "internal_jdk_api", "symbol": "sun.misc.Unsafe"},
        {"category": "reflective_access", "symbol": "setAccessible"},
    ]}
    queries = initial_retrieval_queries(scan)
    assert queries == initial_retrieval_queries(scan)
    assert len(queries) == 2
    assert "sun.misc.Unsafe" in queries[0]


def test_initial_queries_have_deterministic_fallback_when_no_risks_exist():
    first = initial_retrieval_queries({"risk_signals": []})
    assert first == initial_retrieval_queries({"risk_signals": []})
    assert len(first) == 3
    assert any("Maven compiler" in query for query in first)


def test_a2_executes_fallback_retrieval_when_project_has_no_risk_signals(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    monkeypatch.setattr(
        contracts,
        "ask_with_usage",
        lambda prompt, **kwargs: AskResult(A2EditSet(changes=_editset().changes, summary="Ready"), 10, 3),
    )
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: _maven(ok=True))
    retriever = FakeRetriever()

    result = run_single_rag_migration(
        str(source), 1, retriever, knowledge_token_budget=42
    )

    assert retriever.queries == initial_retrieval_queries({"risk_signals": []})
    assert result["attempt_history"][0]["knowledge_token_budget"] == 42


def test_a1_ignores_an_injected_retriever(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    _mock_workspace(monkeypatch, tmp_path, source)
    monkeypatch.setattr(contracts, "ask_with_usage", lambda _prompt, **_: AskResult(_editset(), None, None))
    monkeypatch.setattr(contracts, "run_maven", lambda *args, **kwargs: _maven(ok=True))

    class ForbiddenRetriever:
        def retrieve(self, *_args, **_kwargs):
            raise AssertionError("A1 must not retrieve knowledge")

    result = contracts.run_migration(
        str(source), "A1", 1, retriever=ForbiddenRetriever()
    )

    assert result["success"] is True
    assert "retrieval_backend" not in result


def test_error_queries_normalize_paths_and_select_top_five_signatures():
    errors = [r"[ERROR] C:\temp\p\App.java:[17,4] cannot find symbol"] * 3
    errors += [f"[ERROR] missing symbol {i}" for i in range(6)]
    queries = repair_retrieval_queries(errors)
    assert len(queries) == 5
    assert "App.java" in queries[0]
    assert "cannot find symbol" in queries[0]
    assert normalize_error_signature("/tmp/a/App.java:[5,2] missing symbol") == "App.java missing symbol"


def test_error_normalization_removes_spaced_windows_and_unix_workspace_paths():
    windows = r"[ERROR] D:\workspace alpha\nested module\src\Main.java:[3,7] cannot find symbol"
    other_drive = r"[ERROR] E:\scratch beta\different\src\Main.java:[88,1] cannot find symbol"
    unix = "[ERROR] /tmp/build workspace/nested/src/Main.java:[6,2] cannot find symbol"

    assert normalize_error_signature(windows) == "[ERROR] Main.java cannot find symbol"
    assert normalize_error_signature(windows) == normalize_error_signature(other_drive)
    assert normalize_error_signature(windows) == normalize_error_signature(unix)


def test_knowledge_block_has_ids_sources_and_respects_token_budget():
    items = [KnowledgeItem(f"rc-{i}", f"guide-{i}", "migration " * 750, 0.9) for i in range(8)]
    block, ids, count = build_knowledge_block(items)
    assert count == estimate_knowledge_tokens(block)
    assert count <= DEFAULT_KNOWLEDGE_TOKEN_BUDGET
    assert ids == ["rc-0"]
    assert '<knowledge id="rc-0" source="guide-0"' in block
    assert block.count("<knowledge ") <= 5
    assert KNOWLEDGE_TOKEN_COUNT_METHOD == "conservative_4_character_chunks_v1"


def test_token_estimator_covers_code_identifiers_and_prose_conservatively():
    samples = [
        "public static void migrateLegacyXmlBinding() { return; }",
        "veryLongCamelCaseIdentifier_with_digits12345",
        "Java 8 to Java 17 migration guidance and compatibility notes.",
    ]
    counts = [estimate_knowledge_tokens(sample) for sample in samples]
    assert all(count > 0 for count in counts)
    assert counts[1] >= 6


def test_budget_keeps_only_complete_items_and_reports_exact_included_ids():
    items = [
        KnowledgeItem("too-large", "first", "x" * 500),
        KnowledgeItem("fits", "second", "short complete guidance"),
    ]
    block, ids, count = build_knowledge_block(items, token_budget=80)

    assert ids == ["fits"]
    assert "too-large" not in block
    assert "short complete guidance" in block
    assert count <= 80


def test_attempt_records_retrieved_included_and_model_reported_ids_separately(monkeypatch, tmp_path):
    items = [
        KnowledgeItem("oversized", "source-a", "x" * 20_000, 0.99),
        KnowledgeItem("included", "source-b", "short guidance", 0.8),
    ]
    retriever = FakeRetriever({
        "javax.xml.bind removed Java EE module Java 17 migration": items,
    })
    reported = A2EditSet(
        changes=_editset().changes,
        summary="Apply guidance",
        used_knowledge_ids=["included", "model-invented"],
    )
    result, prompts = _run(
        monkeypatch,
        tmp_path,
        retriever=retriever,
        ask_responses=[AskResult(reported, 10, 5)],
    )

    attempt = result["attempt_history"][0]
    assert attempt["retrieved_ids"] == ["oversized", "included"]
    assert attempt["included_knowledge_ids"] == ["included"]
    assert attempt["model_reported_used_knowledge_ids"] == ["included", "model-invented"]
    assert "oversized" not in prompts[0]
    assert "model-invented" not in prompts[0]


def test_model_reported_ids_and_usage_are_recorded(monkeypatch, tmp_path):
    item = KnowledgeItem("rc-001", "source", "JAXB note")
    retriever = FakeRetriever({"javax.xml.bind removed Java EE module Java 17 migration": [item]})
    proposal = A2EditSet(changes=_editset().changes, summary="Use JAXB reference", used_knowledge_ids=["rc-001"])
    result, _ = _run(
        monkeypatch,
        tmp_path,
        retriever=retriever,
        ask_responses=[AskResult(proposal, 77, 19, 2)],
    )

    attempt = result["attempt_history"][0]
    assert attempt["model_reported_used_knowledge_ids"] == ["rc-001"]
    assert attempt["tokens_in"] == 77
    assert attempt["tokens_out"] == 19
    assert attempt["llm_call_count"] == 2
    assert attempt["maven_execution_seconds"] >= 0
    assert result["maven_execution_seconds"] == attempt["maven_execution_seconds"]


def test_a2_stops_after_success_and_after_configured_repair_limit(monkeypatch, tmp_path):
    success, _ = _run(monkeypatch, tmp_path, retriever=FakeRetriever())
    assert success["attempts"] == 1

    monkeypatch.setenv("A1_MAX_ATTEMPTS", "2")
    failure, _ = _run(
        monkeypatch,
        tmp_path / "failure",
        retriever=FakeRetriever(),
        outcomes=[_maven(ok=False, status="failure", errors=["compile failed"])] * 2,
        ask_responses=[AskResult(_editset(), 1, 1), AskResult(_editset(), 1, 1)],
    )
    assert failure["status"] == "max_attempts_reached"
    assert failure["attempts"] == 2


def test_missing_retriever_fails_explicitly_without_fake_knowledge(monkeypatch, tmp_path):
    source = _make_project(tmp_path / "source")
    result = contracts.run_migration(str(source), "A2", 1)
    assert result["status"] == "retriever_unavailable"
    assert result["attempts"] == 0

