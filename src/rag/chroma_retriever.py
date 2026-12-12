"""Retriever adapter that exposes the project's Chroma index to A2 and A3."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from src.rag.knowledge_base import DEFAULT_DB_DIR, PROJECT_ROOT, _get_embedding_model, search_knowledge_base
from src.rag.retriever import KnowledgeItem


class ChromaRetriever:
    """Query Chroma with locally computed Hugging Face embeddings."""

    def __init__(self) -> None:
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        configured = os.getenv("CHROMA_DB_DIR", "").strip()
        path = Path(configured) if configured else DEFAULT_DB_DIR
        self.database_dir = path if path.is_absolute() else PROJECT_ROOT / path

    def validate_ready(self) -> None:
        """Check the index and load local model weights before experiment output."""
        if not self.database_dir.is_dir() or not (self.database_dir / "chroma.sqlite3").is_file():
            raise RuntimeError(
                "The Chroma knowledge base is not built. Run "
                "'python -m scripts.build_knowledge_base' before starting A2/A3."
            )
        try:
            import chromadb  # noqa: F401
            _get_embedding_model()
        except ImportError as exc:
            raise RuntimeError(
                "ChromaDB or Sentence Transformers is not installed. "
                "Run 'python -m pip install -r requirements.txt'."
            ) from exc

    def retrieve(self, query: str, *, k: int = 5) -> list[KnowledgeItem]:
        """Return Chroma matches with source provenance and higher-is-better scores."""
        if not query.strip():
            raise ValueError("query must not be empty")
        if k < 1:
            raise ValueError("k must be at least 1")

        matches = search_knowledge_base(query, k=k)
        items: list[KnowledgeItem] = []
        for match in matches:
            metadata = match.get("metadata") or {}
            source_urls = metadata.get("source_urls") or []
            if not source_urls and metadata.get("source_url"):
                source_urls = [metadata["source_url"]]
            source_name = metadata.get("title") or metadata.get("source_title") or "Java migration guidance"
            source = (
                f"{source_name} ({', '.join(str(url) for url in source_urls)})"
                if source_urls
                else str(source_name)
            )
            distance = match.get("distance")
            score = 1.0 - float(distance) if distance is not None else None
            items.append(
                KnowledgeItem(
                    id=str(match["id"]),
                    source=source,
                    content=str(match.get("document") or ""),
                    score=score,
                )
            )
        return items
