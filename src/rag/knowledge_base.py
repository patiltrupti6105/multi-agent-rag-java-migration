"""Build and search the local Java migration knowledge base."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CARD_DIR = PROJECT_ROOT / "rag" / "cards"
DEFAULT_DB_DIR = PROJECT_ROOT / "data" / "knowledge_base" / "chroma"
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"
COLLECTION_NAME = "java-migration-guidance"


@dataclass(frozen=True)
class KnowledgeChunk:
    """A verified card rendered as searchable text and flat metadata."""

    chunk_id: str
    document: str
    metadata: dict[str, Any]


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
    """Embed verified cards and persist them in the local Chroma collection."""
    chunks, skipped = load_verified_cards(card_dir)
    if not chunks:
        raise RuntimeError("No verified migration cards were found to index.")

    collection, google_client, model = _get_collection()
    vectors = _embed_texts(
        google_client,
        model,
        [chunk.document for chunk in chunks],
        task_type="RETRIEVAL_DOCUMENT",
    )
    collection.upsert(
        ids=[chunk.chunk_id for chunk in chunks],
        embeddings=vectors,
        documents=[chunk.document for chunk in chunks],
        metadatas=[chunk.metadata for chunk in chunks],
    )
    return {
        "indexed": len(chunks),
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
