"""Record verified Java 8 evidence from pinned Maven or CI configuration."""

from __future__ import annotations

import argparse
import csv
import re
import subprocess
from pathlib import Path


# Each entry is an approved, checked-in declaration that the pinned project
# builds or runs under Java 8. The pattern is verified against the local pin.
EVIDENCE = {
    "52North/wps-client-lib": (".travis.yml", re.compile(r"openjdk8", re.I)),
    "AmoVanB/eces-dnm": (
        ".github/workflows/main.yml",
        re.compile(r"java-version:\s*['\"]?8\b", re.I),
    ),
    "apache/sling-org-apache-sling-testing-clients": (
        "pom.xml",
        re.compile(r"<sling\.java\.version>\s*8\s*</sling\.java\.version>", re.I),
    ),
    "artipie/cargo-adapter": (
        ".github/workflows/maven.yml",
        re.compile(r"java:\s*\[[^\]]*1\.8", re.I),
    ),
    "artipie/cocoa-adapter": (
        ".github/workflows/maven.yml",
        re.compile(r"java:\s*\[[^\]]*1\.8", re.I),
    ),
    "artipie/npm-proxy-adapter": (
        ".github/workflows/maven.yml",
        re.compile(r"java:\s*\[[^\]]*1\.8", re.I),
    ),
    "artipie/vertx-server": (
        ".github/workflows/release.yml",
        re.compile(r"java-version:\s*['\"]?8\b", re.I),
    ),
    "codahale/aes-gcm-siv": (".travis.yml", re.compile(r"openjdk8", re.I)),
    "denger/sendcloud4j": (".travis.yml", re.compile(r"oraclejdk8", re.I)),
}


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    fields, rows = read_csv(args.input)
    updated: list[str] = []
    for row in rows:
        repo = row.get("repo", "")
        evidence_spec = EVIDENCE.get(repo)
        if evidence_spec is None:
            continue
        relative_path, pattern = evidence_spec
        root = Path(row.get("persistent_repo_path", ""))
        if not root.is_dir():
            raise SystemExit(f"Missing pinned checkout for {repo}: {root}")
        commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        expected = row.get("base_commit", "").strip().lower()
        if commit.lower() != expected:
            raise SystemExit(f"Pinned checkout mismatch for {repo}: {commit} != {expected}")
        evidence_file = root / relative_path
        if not evidence_file.is_file():
            raise SystemExit(f"Java 8 evidence file missing for {repo}: {evidence_file}")
        lines = evidence_file.read_text(encoding="utf-8", errors="replace").splitlines()
        match = next(
            ((number, line.strip()) for number, line in enumerate(lines, 1) if pattern.search(line)),
            None,
        )
        if match is None:
            raise SystemExit(f"Expected Java 8 evidence pattern not found for {repo}: {relative_path}")
        number, text = match
        row["java8_status"] = "pass"
        row["java8_evidence"] = (
            f"Pinned build/CI evidence: {relative_path}:{number}: {text}"
        )
        updated.append(repo)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"Java 8 evidence verified for {len(updated)} repositories")
    for repo in updated:
        print(f"- {repo}")
    print(f"Output: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
