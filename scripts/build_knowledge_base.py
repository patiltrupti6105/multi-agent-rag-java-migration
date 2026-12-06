"""Create/update the local Chroma database from verified cards and official docs."""

from __future__ import annotations

from src.rag.knowledge_base import build_knowledge_base


def main() -> int:
    """Build the collection and print a small non-secret summary."""
    result = build_knowledge_base()
    print(
        f"Indexed {result['indexed_cards']} cards and "
        f"{result['indexed_document_chunks']} official-document chunks; "
        f"skipped {result['skipped_unverified']} unverified cards "
        f"in collection '{result['collection']}' "
        f"using {result['embedding_model']}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
