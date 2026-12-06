"""Search the local Java migration knowledge base with Gemini embeddings."""

from __future__ import annotations

import argparse

from src.rag.knowledge_base import search_knowledge_base


def main() -> int:
    """Print matching card IDs, guidance, and source links."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="+", help="Migration symptom or question")
    parser.add_argument("--top-k", type=int, default=3)
    args = parser.parse_args()

    matches = search_knowledge_base(" ".join(args.query), k=args.top_k)
    for index, match in enumerate(matches, start=1):
        metadata = match["metadata"]
        print(f"\n{index}. {metadata.get('card_id')}: {metadata.get('title')}")
        print(match["document"])
        print("Sources:")
        for source in metadata.get("source_urls", []):
            print(f"  - {source}")
        print(f"Cosine distance: {match['distance']:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
