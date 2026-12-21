"""Create descriptive summaries for Person 2's balanced experiment subset."""

from __future__ import annotations

import argparse
import csv
import statistics
from collections import defaultdict
from pathlib import Path


APPROACHES = ("A1", "A2", "A3")


def number(rows: list[dict[str, str]], field: str) -> list[float]:
    return [float(row[field]) for row in rows if row.get(field, "").strip()]


def summarize(rows: list[dict[str, str]]) -> list[dict[str, object]]:
    by_approach: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        by_approach[row["approach"]].append(row)

    output: list[dict[str, object]] = []
    for approach in APPROACHES:
        group = by_approach[approach]
        elapsed = number(group, "duration_seconds")
        maven = number(group, "maven_execution_seconds")
        calls = number(group, "llm_call_count")
        tokens = number(group, "total_tokens")
        successes = sum(row.get("success", "").casefold() == "true" for row in group)
        validation_passes = sum(
            row.get("validation_status", "").casefold() == "success" for row in group
        )
        output.append(
            {
                "approach": approach,
                "run_count": len(group),
                "recorded_success_count": successes,
                "recorded_success_rate": successes / len(group) if group else 0.0,
                "validation_pass_count": validation_passes,
                "elapsed_n": len(elapsed),
                "elapsed_mean_seconds": statistics.mean(elapsed) if elapsed else "",
                "elapsed_median_seconds": statistics.median(elapsed) if elapsed else "",
                "elapsed_min_seconds": min(elapsed) if elapsed else "",
                "elapsed_max_seconds": max(elapsed) if elapsed else "",
                "maven_n": len(maven),
                "maven_mean_seconds": statistics.mean(maven) if maven else "",
                "llm_calls_n": len(calls),
                "llm_calls_mean": statistics.mean(calls) if calls else "",
                "llm_calls_median": statistics.median(calls) if calls else "",
                "tokens_n": len(tokens),
                "tokens_missing": len(group) - len(tokens),
                "tokens_mean_when_recorded": statistics.mean(tokens) if tokens else "",
            }
        )
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("data/person2_reduced10_balanced_subset.csv"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/person2_reduced10_approach_summary.csv"),
    )
    args = parser.parse_args()

    with args.input.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise SystemExit(f"No run rows found in {args.input}")
    if set(row.get("approach", "") for row in rows) != set(APPROACHES):
        raise SystemExit(f"Input must contain exactly approaches {', '.join(APPROACHES)}")

    summaries = summarize(rows)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summaries[0]))
        writer.writeheader()
        writer.writerows(summaries)
    print(f"Summarized {len(rows)} run rows into {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
