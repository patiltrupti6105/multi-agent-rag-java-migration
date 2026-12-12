"""Offline tests for knowledge-card loading, chunking, indexing, and search."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.rag import knowledge_base as kb


def _card(card_id: str = "rc-100") -> dict[str, object]:
    return {
        "id": card_id,
        "title": "Example migration rule",
        "applies": {"jdk_from": 8, "jdk_to": 17, "tags": ["modules", "example"]},
        "symptoms": ["An example compile failure."],
        "cause": "An example API was removed.",
        "fix": "Use a separately provided supported API.",
        "before_after": "Before and after example.",
        "pitfalls": ["Check the project's namespace."],
        "sources": ["https://example.org/migration"],
    }


def _write_card(path: Path, card: dict[str, object]) -> None:
    path.write_text(yaml.safe_dump(card, sort_keys=False), encoding="utf-8")


def test_load_verified_cards_renders_content_metadata_and_skips_unverified(tmp_path):
    verified = _card()
    unverified = _card("rc-101")
    unverified["fix"] = "UNVERIFIED: choose a dependency version."
    _write_card(tmp_path / "rc-100.yaml", verified)
    _write_card(tmp_path / "rc-101.yaml", unverified)

    chunks, skipped = kb.load_verified_cards(tmp_path)

    assert skipped == 1
    assert [chunk.chunk_id for chunk in chunks] == ["rc-100"]
    assert "Example migration rule" in chunks[0].document
    assert "Check the project's namespace." in chunks[0].document
    assert chunks[0].metadata == {
        "card_id": "rc-100",
        "title": "Example migration rule",
        "source_type": "verified_card",
        "tags": ["modules", "example"],
        "source_urls": ["https://example.org/migration"],
        "claim_status": "verified",
        "jdk_from": 8,
        "jdk_to": 17,
    }


def test_load_verified_cards_rejects_missing_required_fields(tmp_path):
    invalid = _card()
    del invalid["sources"]
    _write_card(tmp_path / "rc-100.yaml", invalid)

    with pytest.raises(ValueError, match="missing required fields: sources"):
        kb.load_verified_cards(tmp_path)


def test_document_parser_keeps_nearest_heading_and_skips_navigation():
    parser = kb._DocumentSectionParser()
    parser.feed(
        "<nav><p>Ignore this menu</p></nav>"
        "<h2>Compiler options</h2><p>Use the release option.</p>"
        "<h3>Example</h3><pre>mvn test</pre>"
    )
    parser.close()
    parser._flush_block()

    assert parser.sections == [
        ("Compiler options", ["Use the release option."]),
        ("Example", ["mvn test"]),
    ]


def test_split_document_sections_applies_configured_overlap():
    words = [f"word{i}" for i in range(11)]
    chunks = kb._split_document_sections(
        [("Long section", [" ".join(words)])], max_words=6, overlap_words=2
    )

    assert chunks == [
        ("Long section", "word0 word1 word2 word3 word4 word5"),
        ("Long section", "word4 word5 word6 word7 word8 word9"),
        ("Long section", "word8 word9 word10"),
    ]


class FakeCollection:
    def __init__(self) -> None:
        self.metadata = {"embedding_model": kb.DEFAULT_EMBEDDING_MODEL}
        self.deleted: list[dict[str, object]] = []
        self.upserted: dict[str, object] | None = None
        self.query_args: dict[str, object] | None = None
        self.total = 2

    def delete(self, **kwargs):
        self.deleted.append(kwargs)

    def upsert(self, **kwargs):
        self.upserted = kwargs

    def count(self):
        return self.total

    def query(self, **kwargs):
        self.query_args = kwargs
        return {
            "ids": [["rc-100", "doc-guide-0-abcd"]],
            "documents": [["Card guidance", "Official guidance"]],
            "metadatas": [[
                {"card_id": "rc-100", "source_type": "verified_card"},
                {"source_id": "guide", "source_type": "official_doc"},
            ]],
            "distances": [[0.1, 0.2]],
        }


def test_build_indexes_cards_and_official_chunks_without_live_services(monkeypatch, tmp_path):
    card_file = tmp_path / "rc-100.yaml"
    _write_card(card_file, _card())
    card_chunks, _ = kb.load_verified_cards(tmp_path)
    doc_chunk = kb.KnowledgeChunk(
        "doc-guide-0-abcd",
        "Official guide section",
        {"source_id": "guide", "source_type": "official_doc"},
    )
    collection = FakeCollection()
    monkeypatch.setattr(kb, "load_official_document_chunks", lambda: [doc_chunk])
    monkeypatch.setattr(
        kb,
        "_get_collection",
        lambda: (collection, object(), kb.DEFAULT_EMBEDDING_MODEL),
    )
    monkeypatch.setattr(
        kb,
        "_embed_texts",
        lambda _client, _model, texts, *, task_type: [
            [float(index), 1.0] for index, _ in enumerate(texts)
        ],
    )

    result = kb.build_knowledge_base(tmp_path)

    assert result["indexed"] == 2
    assert result["indexed_cards"] == 1
    assert result["indexed_document_chunks"] == 1
    assert collection.deleted == [{"where": {"source_type": "official_doc"}}]
    assert collection.upserted is not None
    assert collection.upserted["ids"] == [card_chunks[0].chunk_id, doc_chunk.chunk_id]
    assert collection.upserted["embeddings"] == [[0.0, 1.0], [1.0, 1.0]]


def test_search_embeds_query_and_returns_card_and_document_metadata(monkeypatch):
    collection = FakeCollection()
    monkeypatch.setattr(
        kb,
        "_get_collection",
        lambda: (collection, "fake-client", "fake-model"),
    )
    calls: list[tuple[list[str], str]] = []

    def embed(_client, _model, texts, *, task_type):
        calls.append((texts, task_type))
        return [[0.5, 0.5]]

    monkeypatch.setattr(kb, "_embed_texts", embed)

    results = kb.search_knowledge_base("  Java module migration  ", k=5)

    assert calls == [(["  Java module migration  "], "RETRIEVAL_QUERY")]
    assert collection.query_args["n_results"] == 2
    assert results[0]["metadata"]["card_id"] == "rc-100"
    assert results[1]["metadata"]["source_id"] == "guide"
    assert results[1]["distance"] == 0.2


@pytest.mark.parametrize(("query", "k", "message"), [(" ", 1, "query must not be empty"), ("Java", 0, "k must be at least 1")])
def test_search_rejects_invalid_arguments(query, k, message):
    with pytest.raises(ValueError, match=message):
        kb.search_knowledge_base(query, k=k)


def test_search_rejects_empty_database(monkeypatch):
    collection = FakeCollection()
    collection.total = 0
    monkeypatch.setattr(
        kb,
        "_get_collection",
        lambda: (collection, object(), kb.DEFAULT_EMBEDDING_MODEL),
    )

    with pytest.raises(RuntimeError, match="knowledge base is empty"):
        kb.search_knowledge_base("Java migration")
