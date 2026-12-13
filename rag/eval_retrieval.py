"""Evaluate whether expected rule cards appear in the retrieval top-k results.

Run from the repository root with:
    python -m rag.eval_retrieval

The script uses the configured Gemini embedding API and local Chroma database.
It does not modify the index.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from src.rag.knowledge_base import search_knowledge_base

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QUERIES = PROJECT_ROOT / "rag" / "gold_queries.csv"


def load_queries(path: Path) -> list[tuple[str, str]]:
    """Read query/expected-card pairs and reject incomplete evaluation rows."""
    with path.open("r", encoding="utf-8-sig", newline="") as query_file:
        rows = list(csv.DictReader(query_file))
    if not rows:
        raise ValueError(f"No evaluation queries found in {path}.")

    queries: list[tuple[str, str]] = []
    for row_number, row in enumerate(rows, start=2):
        query = (row.get("query") or "").strip()
        expected = (row.get("expected_card_id") or "").strip()
        if not query or not expected:
            raise ValueError(
                f"Row {row_number} in {path} needs query and expected_card_id values."
            )
        queries.append((query, expected))
    return queries


def evaluate(path: Path = DEFAULT_QUERIES, *, top_k: int = 5) -> tuple[int, int]:
    """Print per-query hits and return (hits, total)."""
    if top_k < 1:
        raise ValueError("top_k must be at least 1")

    queries = load_queries(path)
    hits = 0
    print(f"Evaluating {len(queries)} queries at top-{top_k}...\n")
    for index, (query, expected_id) in enumerate(queries, start=1):
        results = search_knowledge_base(query, k=top_k)
        retrieved_ids = [
            str(result.get("metadata", {}).get("card_id", ""))
            for result in results
        ]
        hit = expected_id in retrieved_ids
        hits += int(hit)
        status = "HIT" if hit else "MISS"
        print(
            f"{index:02d}. {status} expected={expected_id} "
            f"retrieved={','.join(card_id or 'document-chunk' for card_id in retrieved_ids)}"
        )

    print(f"\nRecall@{top_k}: {hits}/{len(queries)} = {hits / len(queries):.3f}")
    return hits, len(queries)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queries", type=Path, default=DEFAULT_QUERIES)
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()
    evaluate(args.queries, top_k=args.top_k)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
