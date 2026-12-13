"""Search the local Java migration knowledge base with Hugging Face embeddings."""

from __future__ import annotations

import argparse

from src.rag.knowledge_base import search_knowledge_base


def main() -> int:
    """Print matching cards/document chunks and their source links."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="+", help="Migration symptom or question")
    parser.add_argument("--top-k", type=int, default=3)
    args = parser.parse_args()

    matches = search_knowledge_base(" ".join(args.query), k=args.top_k)
    for index, match in enumerate(matches, start=1):
        metadata = match["metadata"]
        result_id = metadata.get("card_id") or metadata.get("source_id") or match["id"]
        title = metadata.get("title") or metadata.get("source_title")
        print(f"\n{index}. {result_id}: {title}")
        if metadata.get("locator"):
            print(f"Section: {metadata['locator']}")
        print(match["document"])
        print("Sources:")
        sources = metadata.get("source_urls") or ([metadata["source_url"]] if metadata.get("source_url") else [])
        for source in sources:
            print(f"  - {source}")
        print(f"Cosine distance: {match['distance']:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
