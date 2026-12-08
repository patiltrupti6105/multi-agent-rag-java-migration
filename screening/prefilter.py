
"""Metadata-only pre-filter for MigrationBench test.csv."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Sequence


REQUIRED_COLUMNS = (
    "repo",
    "base_commit",
    "num_java_files",
    "num_loc",
    "num_pom_xml",
    "num_src_test_java_files",
    "num_test_cases",
    "license",
)

OUTPUT_COLUMNS = (
    "prefilter_status",
    "prefilter_reasons",
)

OWNER_REPO = re.compile(
    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
)

COMMIT_PATTERN = re.compile(r"^[0-9a-fA-F]{7,64}$")


def parse_int(row, column):
    """Parse a non-negative integer from a CSV field."""
    value = (row.get(column) or "").strip()

    if not value:
        return None

    try:
        number = int(value)
    except (ValueError, TypeError):
        return None

    return number if number >= 0 else None


def normalize_repo(value):
    """Normalize GitHub URL or owner/repository format."""
    repo = (value or "").strip()

    repo = re.sub(
        r"\.git$", "", repo, flags=re.IGNORECASE
    )

    repo = re.sub(
        r"^https?://github\.com/",
        "",
        repo,
        flags=re.IGNORECASE,
    )

    return repo.strip("/")


def normalize_license(value):
    """Normalize common MIT and Apache license spellings."""
    raw = (value or "").strip().casefold()

    compact = re.sub(r"[^a-z0-9]", "", raw)

    if compact == "mit":
        return "MIT"

    if compact in {
        "apache20",
        "apache2",
        "apachelicense20",
        "apachelicenseversion20",
    }:
        return "Apache-2.0"

    return None


def evaluate_row(row, min_tests=10):
    """
    Check whether a dataset row is eligible for further screening.

    Returns:
        (accepted: bool, rejection_reasons: list[str])
    """
    reasons = []

    repo = normalize_repo(row.get("repo", ""))

    if not OWNER_REPO.fullmatch(repo):
        reasons.append("missing_or_invalid_repo")

    commit = (row.get("base_commit") or "").strip()

    if not COMMIT_PATTERN.fullmatch(commit):
        reasons.append("missing_or_invalid_base_commit")

    license_id = normalize_license(
        row.get("license", "")
    )

    if license_id is None:
        reasons.append("missing_or_unsupported_license")

    elif license_id not in {"MIT", "Apache-2.0"}:
        reasons.append("license_not_allowed")

    java_files = parse_int(row, "num_java_files")

    if java_files is None or java_files < 1:
        reasons.append("missing_or_zero_java_files")

    pom_count = parse_int(row, "num_pom_xml")

    if pom_count is None:
        reasons.append("missing_or_invalid_num_pom_xml")

    elif pom_count != 1:
        reasons.append("not_exactly_one_pom_metadata")

    test_count = parse_int(row, "num_test_cases")

    if test_count is None:
        reasons.append("missing_or_invalid_num_test_cases")

    elif test_count < min_tests:
        reasons.append("below_minimum_test_count")

    return len(reasons) == 0, reasons


def prefilter_csv(
    input_csv,
    output_csv,
    rejected_csv,
    summary_json,
    min_tests=10,
):
    """Read dataset and produce accepted/rejected audit CSVs."""

    if min_tests < 1:
        raise ValueError("Minimum tests must be at least 1")

    with input_csv.open(
        "r", encoding="utf-8-sig", newline=""
    ) as source:

        reader = csv.DictReader(source)
        headers = reader.fieldnames or []

        missing = [
            col for col in REQUIRED_COLUMNS
            if col not in headers
        ]

        if missing:
            raise ValueError(
                "Missing required columns: "
                + ", ".join(missing)
            )

        rows = list(reader)

    if not rows:
        raise ValueError("Input CSV contains no data rows")

    accepted = []
    rejected = []

    seen = set()
    reason_counts = Counter()

    for source_row in rows:

        row = {
            key: (value or "")
            for key, value in source_row.items()
            if key is not None
        }

        repo_key = normalize_repo(
            row.get("repo", "")
        ).casefold()

        commit_key = (
            row.get("base_commit") or ""
        ).strip().casefold()

        duplicate_key = (repo_key, commit_key)

        is_eligible, reasons = evaluate_row(
            row,
            min_tests=min_tests,
        )

        if (
            repo_key
            and commit_key
            and duplicate_key in seen
        ):
            reasons.append("duplicate_repo_commit")
            is_eligible = False

        elif repo_key and commit_key:
            seen.add(duplicate_key)

        row["prefilter_status"] = (
            "accepted" if is_eligible else "rejected"
        )

        row["prefilter_reasons"] = ";".join(reasons)

        if is_eligible:
            accepted.append(row)

        else:
            rejected.append(row)
            reason_counts.update(reasons)

    output_headers = list(
        dict.fromkeys(headers + list(OUTPUT_COLUMNS))
    )

    for path, data in (
        (output_csv, accepted),
        (rejected_csv, rejected),
    ):

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with path.open(
            "w", encoding="utf-8", newline=""
        ) as target:

            writer = csv.DictWriter(
                target,
                fieldnames=output_headers,
                extrasaction="ignore",
            )

            writer.writeheader()
            writer.writerows(data)

    summary = {
        "input_file": str(input_csv),
        "total_rows": len(rows),
        "accepted_rows": len(accepted),
        "rejected_rows": len(rejected),
        "minimum_test_count": min_tests,
        "rejection_reason_counts": dict(
            sorted(reason_counts.items())
        ),
    }

    summary_json.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    summary_json.write_text(
        json.dumps(summary, indent=2),
        encoding="utf-8",
    )

    return {
        "total": len(rows),
        "accepted": len(accepted),
        "rejected": len(rejected),
    }


def build_parser():

    parser = argparse.ArgumentParser(
        description="MigrationBench CSV pre-filter"
    )

    parser.add_argument(
        "--input",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/prefiltered.csv"),
    )

    parser.add_argument(
        "--rejected-output",
        type=Path,
        default=Path("data/prefilter_rejected.csv"),
    )

    parser.add_argument(
        "--summary-output",
        type=Path,
        default=Path("data/prefilter_summary.json"),
    )

    parser.add_argument(
        "--min-tests",
        type=int,
        default=10,
    )

    return parser


def main(argv: Sequence[str] | None = None):

    args = build_parser().parse_args(argv)

    try:
        counts = prefilter_csv(
            args.input,
            args.output,
            args.rejected_output,
            args.summary_output,
            min_tests=args.min_tests,
        )

    except (OSError, ValueError, csv.Error) as exc:

        print(
            f"Pre-filter failed: {exc}",
            file=sys.stderr,
        )

        return 2

    print(
        f"Total: {counts['total']} | "
        f"Accepted: {counts['accepted']} | "
        f"Rejected: {counts['rejected']}"
    )

    print(f"Accepted CSV: {args.output}")
    print(f"Rejected CSV: {args.rejected_output}")
    print(f"Summary: {args.summary_output}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
