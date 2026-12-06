"""Build and search the local Java migration knowledge base."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CARD_DIR = PROJECT_ROOT / "rag" / "cards"
DEFAULT_DOCUMENT_MANIFEST = PROJECT_ROOT / "rag" / "documents" / "sources.yaml"
DEFAULT_DB_DIR = PROJECT_ROOT / "data" / "knowledge_base" / "chroma"
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
COLLECTION_NAME = "java-migration-guidance"
DOCUMENT_CHUNK_WORDS = 450
DOCUMENT_CHUNK_OVERLAP_WORDS = 60


@dataclass(frozen=True)
class KnowledgeChunk:
    """A verified card rendered as searchable text and flat metadata."""

    chunk_id: str
    document: str
    metadata: dict[str, Any]


class _DocumentSectionParser(HTMLParser):
    """Extract readable paragraphs and their nearest heading from HTML."""

    _skip_tags = {"script", "style", "nav", "header", "footer", "noscript", "svg", "aside"}
    _block_tags = {"p", "li", "pre", "td", "th", "dt", "dd", "blockquote"}
    _heading_tags = {f"h{level}" for level in range(1, 7)}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections: list[tuple[str, list[str]]] = []
        self.current_heading = "Introduction"
        self.skip_depth = 0
        self.heading_tag: str | None = None
        self.heading_parts: list[str] = []
        self.block_tag: str | None = None
        self.block_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._skip_tags:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag in self._heading_tags:
            self._flush_block()
            self.heading_tag = tag
            self.heading_parts = []
        elif tag in self._block_tags:
            self._flush_block()
            self.block_tag = tag
            self.block_parts = []
        elif tag == "br" and self.block_tag:
            self.block_parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self.skip_depth:
            if tag in self._skip_tags:
                self.skip_depth -= 1
            return
        if tag == self.heading_tag:
            heading = " ".join("".join(self.heading_parts).split())
            if heading:
                self.current_heading = heading
            self.heading_tag = None
            self.heading_parts = []
        elif tag == self.block_tag:
            self._flush_block()

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        if self.heading_tag:
            self.heading_parts.append(data)
        elif self.block_tag:
            self.block_parts.append(data)

    def _flush_block(self) -> None:
        text = " ".join("".join(self.block_parts).split())
        if text:
            if self.sections and self.sections[-1][0] == self.current_heading:
                self.sections[-1][1].append(text)
            else:
                self.sections.append((self.current_heading, [text]))
        self.block_tag = None
        self.block_parts = []


def _setting_path(name: str, default: Path) -> Path:
    value = os.getenv(name, "").strip()
    path = Path(value) if value else default
    return path if path.is_absolute() else PROJECT_ROOT / path


def _contains_unverified(value: Any) -> bool:
    if isinstance(value, str):
        return "unverified" in value.casefold()
    if isinstance(value, dict):
        return any(_contains_unverified(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_unverified(item) for item in value)
    return False


def _as_text_lines(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


def _render_card(card: dict[str, Any]) -> str:
    applies = card.get("applies") or {}
    tags = applies.get("tags") or []
    sections = [
        f"Title: {card['title']}",
        f"Applies to JDK {applies.get('jdk_from', 'unspecified')} through {applies.get('jdk_to', 'unspecified')}.",
        f"Topics: {', '.join(str(tag) for tag in tags)}",
    ]
    for heading, key in (
        ("Symptoms", "symptoms"),
        ("Cause", "cause"),
        ("Suggested fix", "fix"),
        ("Example", "before_after"),
        ("Pitfalls", "pitfalls"),
    ):
        lines = _as_text_lines(card.get(key))
        if lines:
            sections.append(f"{heading}:\n" + "\n".join(f"- {line}" for line in lines))
    return "\n\n".join(sections)


def load_verified_cards(card_dir: Path = DEFAULT_CARD_DIR) -> tuple[list[KnowledgeChunk], int]:
    """Load complete rule cards and skip any card containing UNVERIFIED notes."""
    chunks: list[KnowledgeChunk] = []
    skipped = 0
    for path in sorted(card_dir.glob("rc-*.yaml")):
        with path.open("r", encoding="utf-8") as card_file:
            card = yaml.safe_load(card_file)
        if not isinstance(card, dict):
            raise ValueError(f"{path.name} must contain a YAML object")
        if _contains_unverified(card):
            skipped += 1
            continue

        required = {"id", "title", "applies", "symptoms", "cause", "fix", "sources"}
        missing = sorted(required - card.keys())
        if missing:
            raise ValueError(f"{path.name} is missing required fields: {', '.join(missing)}")

        applies = card.get("applies") or {}
        tags = applies.get("tags") or []
        source_urls = card.get("sources") or []
        metadata: dict[str, Any] = {
            "card_id": str(card["id"]),
            "title": str(card["title"]),
            "source_type": "verified_card",
            "tags": [str(tag) for tag in tags],
            "source_urls": [str(url) for url in source_urls],
            "claim_status": "verified",
        }
        for field in ("jdk_from", "jdk_to"):
            if applies.get(field) is not None:
                metadata[field] = int(applies[field])

        chunks.append(
            KnowledgeChunk(
                chunk_id=str(card["id"]),
                document=_render_card(card),
                metadata=metadata,
            )
        )

    return chunks, skipped


def _split_document_sections(
    sections: list[tuple[str, list[str]]],
    *,
    max_words: int = DOCUMENT_CHUNK_WORDS,
    overlap_words: int = DOCUMENT_CHUNK_OVERLAP_WORDS,
) -> list[tuple[str, str]]:
    """Split extracted sections into overlapping, heading-labelled chunks."""
    chunks: list[tuple[str, str]] = []
    for heading, paragraphs in sections:
        words = " ".join(paragraphs).split()
        if not words:
            continue
        start = 0
        while start < len(words):
            end = min(start + max_words, len(words))
            chunks.append((heading, " ".join(words[start:end])))
            if end == len(words):
                break
            start = end - overlap_words
    return chunks


def load_official_document_chunks(
    manifest_path: Path = DEFAULT_DOCUMENT_MANIFEST,
) -> list[KnowledgeChunk]:
    """Fetch official source pages and turn their sections into Chroma chunks."""
    with manifest_path.open("r", encoding="utf-8") as manifest_file:
        manifest = yaml.safe_load(manifest_file) or {}
    sources = manifest.get("sources") or []
    if not sources:
        raise RuntimeError(f"No sources are listed in {manifest_path}.")

    chunks: list[KnowledgeChunk] = []
    for source in sources:
        source_id = str(source["source_id"])
        source_url = str(source["url"])
        request = Request(
            source_url,
            headers={"User-Agent": "JavaMigrationRAG/1.0 (educational research project)"},
        )
        try:
            with urlopen(request, timeout=30) as response:
                encoding = response.headers.get_content_charset() or "utf-8"
                html = response.read().decode(encoding, errors="replace")
        except Exception as exc:
            raise RuntimeError(f"Could not fetch official document {source_url}: {exc}") from exc

        parser = _DocumentSectionParser()
        parser.feed(html)
        parser.close()
        parser._flush_block()
        source_chunks = _split_document_sections(parser.sections)
        if not source_chunks:
            raise RuntimeError(f"No readable sections were extracted from {source_url}.")

        for index, (locator, text) in enumerate(source_chunks):
            document = f"Document: {source['title']}\nSection: {locator}\n\n{text}"
            digest = hashlib.sha256(document.encode("utf-8")).hexdigest()
            metadata: dict[str, Any] = {
                "schema_version": "1",
                "source_id": source_id,
                "source_type": "official_doc",
                "source_url": source_url,
                "source_title": str(source["title"]),
                "locator": locator,
                "chunk_index": index,
                "chunk_kind": "documentation",
                "tags": [str(tag) for tag in source.get("tags", [])],
                "claim_status": "verified",
                "verified_on": str(source.get("verified_on", date.today().isoformat())),
                "content_sha256": digest,
                "chunker_version": "heading-450words-overlap-60-v1",
            }
            for field in ("jdk_from", "jdk_to"):
                if source.get(field) is not None:
                    metadata[field] = int(source[field])
            chunk_id = f"doc-{source_id}-{index}-{digest[:12]}"
            chunks.append(KnowledgeChunk(chunk_id, document, metadata))

    return chunks


def _get_embedding_client() -> tuple[Any, str]:
    """Create the Google Gen AI client without printing or logging its key."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    api_key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "GOOGLE_API_KEY is missing. Add it to your local .env file; do not paste it into chat."
        )
    try:
        from google import genai
    except ImportError as exc:
        raise RuntimeError(
            "The Google Gen AI SDK is missing. Install project requirements first."
        ) from exc
    model = os.getenv("GEMINI_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL).strip()
    return genai.Client(api_key=api_key), model or DEFAULT_EMBEDDING_MODEL


def _embed_texts(client: Any, model: str, texts: list[str], task_type: str) -> list[list[float]]:
    """Ask Gemini for one embedding per text using the matching retrieval task."""
    from google.genai import types

    response = client.models.embed_content(
        model=model,
        contents=texts,
        config=types.EmbedContentConfig(task_type=task_type),
    )
    embeddings = getattr(response, "embeddings", None) or []
    if len(embeddings) != len(texts):
        raise RuntimeError(
            f"Gemini returned {len(embeddings)} embeddings for {len(texts)} texts."
        )
    vectors: list[list[float]] = []
    for item in embeddings:
        values = getattr(item, "values", None)
        if not values:
            raise RuntimeError("Gemini returned an empty embedding.")
        vectors.append([float(value) for value in values])
    return vectors


def _get_collection() -> tuple[Any, Any, str]:
    """Open the persistent Chroma collection and its matching embedding client."""
    try:
        import chromadb
    except ImportError as exc:
        raise RuntimeError(
            "ChromaDB is missing. Run 'python -m pip install -r requirements.txt'."
        ) from exc

    load_dotenv(PROJECT_ROOT / ".env", override=False)
    db_dir = _setting_path("CHROMA_DB_DIR", DEFAULT_DB_DIR)
    db_dir.mkdir(parents=True, exist_ok=True)
    chroma = chromadb.PersistentClient(path=str(db_dir))
    collection = chroma.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine", "embedding_model": os.getenv("GEMINI_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)},
    )
    google_client, model = _get_embedding_client()
    stored_model = (collection.metadata or {}).get("embedding_model")
    if stored_model and stored_model != model:
        raise RuntimeError(
            f"This database uses {stored_model}, but .env selects {model}. "
            "Use a fresh database directory before changing embedding models."
        )
    return collection, google_client, model


def build_knowledge_base(card_dir: Path = DEFAULT_CARD_DIR) -> dict[str, int | str]:
    """Embed verified cards and official document chunks in local Chroma."""
    card_chunks, skipped = load_verified_cards(card_dir)
    document_chunks = load_official_document_chunks()
    chunks = card_chunks + document_chunks
    if not chunks:
        raise RuntimeError("No verified cards or official document chunks were found to index.")

    collection, google_client, model = _get_collection()
    vectors: list[list[float]] = []
    for start in range(0, len(chunks), 16):
        batch = chunks[start : start + 16]
        vectors.extend(
            _embed_texts(
                google_client,
                model,
                [chunk.document for chunk in batch],
                task_type="RETRIEVAL_DOCUMENT",
            )
        )
    # Remove stale document chunks so changed source pages do not leave duplicates.
    collection.delete(where={"source_type": "official_doc"})
    collection.upsert(
        ids=[chunk.chunk_id for chunk in chunks],
        embeddings=vectors,
        documents=[chunk.document for chunk in chunks],
        metadatas=[chunk.metadata for chunk in chunks],
    )
    return {
        "indexed": len(chunks),
        "indexed_cards": len(card_chunks),
        "indexed_document_chunks": len(document_chunks),
        "skipped_unverified": skipped,
        "collection": COLLECTION_NAME,
        "embedding_model": model,
    }


def search_knowledge_base(query: str, *, k: int = 3) -> list[dict[str, Any]]:
    """Find the closest indexed migration cards for a natural-language query."""
    if not query.strip():
        raise ValueError("query must not be empty")
    if k < 1:
        raise ValueError("k must be at least 1")

    collection, google_client, model = _get_collection()
    total = collection.count()
    if total == 0:
        raise RuntimeError("The knowledge base is empty. Build it before searching.")
    query_vector = _embed_texts(
        google_client,
        model,
        [query],
        task_type="RETRIEVAL_QUERY",
    )[0]
    result = collection.query(
        query_embeddings=[query_vector],
        n_results=min(k, total),
        include=["documents", "metadatas", "distances"],
    )
    ids = (result.get("ids") or [[]])[0]
    docs = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]
    return [
        {
            "id": chunk_id,
            "document": document,
            "metadata": metadata,
            "distance": distance,
        }
        for chunk_id, document, metadata, distance in zip(ids, docs, metadatas, distances)
    ]
