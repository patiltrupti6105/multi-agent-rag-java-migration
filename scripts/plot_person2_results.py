"""Plot runtime and LLM-call distributions for Person 2's balanced subset."""

from __future__ import annotations

import argparse
import csv
import random
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


APPROACHES = ("A1", "A2", "A3")
COLORS = {"A1": "#4C78A8", "A2": "#2A9D6F", "A3": "#E09F3E"}


def load_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise SystemExit(f"No run rows found in {path}")
    if set(row.get("approach", "") for row in rows) != set(APPROACHES):
        raise SystemExit(f"Input must contain exactly approaches {', '.join(APPROACHES)}")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("data/person2_reduced10_balanced_subset.csv"),
    )
    parser.add_argument(
        "--output-stem",
        type=Path,
        default=Path("paper/figures/person2_runtime_and_calls"),
    )
    args = parser.parse_args()
    rows = load_rows(args.input)

    runtime = {
        approach: [
            float(row["duration_seconds"]) / 60
            for row in rows
            if row["approach"] == approach and row.get("duration_seconds", "").strip()
        ]
        for approach in APPROACHES
    }
    calls = {
        approach: [
            float(row["llm_call_count"])
            for row in rows
            if row["approach"] == approach and row.get("llm_call_count", "").strip()
        ]
        for approach in APPROACHES
    }
    if any(not runtime[a] or not calls[a] for a in APPROACHES):
        raise SystemExit("Every approach must have runtime and LLM-call measurements")

    fig, axes = plt.subplots(1, 2, figsize=(10.8, 4.4), constrained_layout=True)
    positions = list(range(1, len(APPROACHES) + 1))
    rng = random.Random(2026)

    for ax, values, title, ylabel, use_log in (
        (axes[0], runtime, "Elapsed time", "Minutes per run (log scale)", True),
        (axes[1], calls, "LLM calls", "Calls per run", False),
    ):
        data = [values[a] for a in APPROACHES]
        boxes = ax.boxplot(
            data,
            positions=positions,
            widths=0.48,
            patch_artist=True,
            showfliers=False,
            medianprops={"color": "#222222", "linewidth": 1.5},
            whiskerprops={"color": "#555555", "linewidth": 1.0},
            capprops={"color": "#555555", "linewidth": 1.0},
        )
        for approach, box in zip(APPROACHES, boxes["boxes"]):
            box.set_facecolor(COLORS[approach])
            box.set_alpha(0.55)
        for position, approach in zip(positions, APPROACHES):
            yvalues = values[approach]
            jitter = [position + rng.uniform(-0.12, 0.12) for _ in yvalues]
            ax.scatter(
                jitter,
                yvalues,
                s=20,
                color=COLORS[approach],
                alpha=0.78,
                edgecolors="white",
                linewidths=0.4,
                zorder=3,
            )
            mean = sum(yvalues) / len(yvalues)
            label = f"mean {mean:.2f} min" if use_log else f"mean {mean:.2f}"
            ax.annotate(
                label,
                (position, max(yvalues)),
                xytext=(0, 5),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=8,
                color="#333333",
            )
        ax.set_xticks(positions, [f"{a}\n(n={len(values[a])})" for a in APPROACHES])
        ax.set_title(title)
        ax.set_ylabel(ylabel)
        ax.grid(axis="y", color="#D8DDE3", linewidth=0.7, alpha=0.8)
        ax.set_axisbelow(True)
        all_values = [value for approach in APPROACHES for value in values[approach]]
        if use_log:
            ax.set_yscale("log")
            ax.set_ylim(min(all_values) * 0.7, max(all_values) * 1.8)
        else:
            ax.set_ylim(0.5, max(all_values) + 2.0)

    fig.suptitle("Runtime and model-call distributions across six repositories", fontsize=12)
    fig.text(
        0.5,
        -0.01,
        "Each point is one run; box shows the median and interquartile range. Three repetitions per repository.",
        ha="center",
        fontsize=8,
        color="#444444",
    )

    args.output_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.output_stem.with_suffix(".png"), dpi=300, bbox_inches="tight")
    fig.savefig(args.output_stem.with_suffix(".pdf"), bbox_inches="tight")
    plt.close(fig)
    print(f"Wrote {args.output_stem.with_suffix('.png')} and {args.output_stem.with_suffix('.pdf')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
