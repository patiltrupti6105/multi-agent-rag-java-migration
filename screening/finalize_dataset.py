
from __future__ import annotations

import argparse
import csv
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

from pathlib import Path
from typing import Any


# ---------------------------------------------------------
# Configuration
# ---------------------------------------------------------

JAVA_TAGS = {
    "maven.compiler.source",
    "maven.compiler.target",
    "maven.compiler.release",
    "java.version",
    "jdk.version",
    "javaVersion",
    "source",
    "target",
    "release",
}

JAVA8_VALUES = {"1.8", "8", "1.8.0"}
JAVA17_VALUES = {"17", "17.0"}

EXTERNAL_PATTERNS = {
    "database": re.compile(
        r"jdbc:|mysql|postgresql|mongodb|redis|"
        r"datasource|hibernate|testcontainers",
        re.I,
    ),
    "remote_http_services": re.compile(
        r"https?://|HttpClient|RestTemplate|"
        r"WebClient|URLConnection|FeignClient",
        re.I,
    ),
    "credentials_or_environment": re.compile(
        r"API_KEY|API_TOKEN|PASSWORD|SECRET|"
        r"System\.getenv|os\.environ",
        re.I,
    ),
    "docker_or_containers": re.compile(
        r"docker|testcontainers|localhost:",
        re.I,
    ),
}

AUDIT_FIELDS = [
    "repo",
    "repo_url",
    "base_commit",
    "java8_status",
    "java8_evidence",
    "external_service_indicators",
    "external_review_status",
    "external_review_notes",
    "free_fix_status",
    "free_fix_classification",
    "free_fix_tests",
    "free_fix_seconds",
    "free_fix_error",
    "a1_pilot_status",
    "a2_pilot_status",
    "a3_pilot_status",
    "pilot_status",
    "final_decision",
    "final_decision_reason",
]


# ---------------------------------------------------------
# General utilities
# ---------------------------------------------------------

def run_command(
    command: list[str],
    cwd: Path | None = None,
    timeout: int = 300,
) -> dict[str, Any]:

    started = time.time()

    try:
        result = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            errors="replace",
        )

        return {
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "seconds": round(time.time() - started, 2),
            "error": "",
        }

    except subprocess.TimeoutExpired:
        return {
            "returncode": -1,
            "stdout": "",
            "stderr": "",
            "seconds": round(time.time() - started, 2),
            "error": f"Timed out after {timeout} seconds",
        }

    except OSError as exc:
        return {
            "returncode": -1,
            "stdout": "",
            "stderr": "",
            "seconds": round(time.time() - started, 2),
            "error": str(exc),
        }


def get_value(row: dict, *names: str, default=""):
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return default


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"CSV not found: {path}")

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict], fields: list[str]):
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fields,
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)


def normalize_status(value: str) -> str:
    value = str(value or "").strip().lower()

    if value in {"pass", "passed", "success", "yes", "true"}:
        return "pass"

    if value in {"fail", "failed", "failure", "no", "false"}:
        return "fail"

    return "pending"


# ---------------------------------------------------------
# Repository checkout
# ---------------------------------------------------------

def clone_pinned_repository(
    repo_url: str,
    commit: str,
    destination: Path,
) -> tuple[bool, str]:

    clone = run_command(
        [
            "git",
            "-c",
            "core.longpaths=true",
            "clone",
            "--quiet",
            "--no-checkout",
            repo_url,
            str(destination),
        ],
        timeout=300,
    )

    if clone["returncode"] != 0:
        return False, clone["error"] or clone["stderr"]

    checkout = run_command(
        ["git", "checkout", "--quiet", commit],
        cwd=destination,
        timeout=180,
    )

    if checkout["returncode"] != 0:
        return False, checkout["error"] or checkout["stderr"]

    head = run_command(
        ["git", "rev-parse", "HEAD"],
        cwd=destination,
        timeout=30,
    )

    actual = head["stdout"].strip().lower()

    if head["returncode"] != 0 or actual != commit.lower():
        return False, "Checked-out commit does not match requested commit"

    return True, ""


# ---------------------------------------------------------
# Java 8 evidence
# ---------------------------------------------------------

def inspect_java8(project: Path) -> tuple[str, str]:

    poms = list(project.rglob("pom.xml"))

    if len(poms) != 1:
        return "pending", (
            f"Expected one pom.xml; found {len(poms)}"
        )

    pom = poms[0]

    try:
        root = ET.parse(pom).getroot()
    except ET.ParseError as exc:
        return "pending", f"Cannot parse POM: {exc}"

    evidence = []

    for element in root.iter():
        tag = element.tag.split("}")[-1]

        if tag not in JAVA_TAGS:
            continue

        value = (element.text or "").strip()

        if value in JAVA8_VALUES:
            evidence.append(f"{tag}={value}")

    if evidence:
        return "pass", "; ".join(sorted(set(evidence)))

    return "pending", (
        "No explicit Java 8 compiler property found. "
        "Manual verification required."
    )


# ---------------------------------------------------------
# External-service scanning
# ---------------------------------------------------------

def scan_external_services(project: Path) -> str:

    indicators = set()

    relevant_parts = {
        "src",
        "test",
        "resources",
        "pom.xml",
        "application.properties",
        "application.yml",
        "application.yaml",
        "docker-compose.yml",
        "docker-compose.yaml",
    }

    for file in project.rglob("*"):

        if not file.is_file():
            continue

        if any(
            part in {".git", "target", ".idea", ".venv"}
            for part in file.parts
        ):
            continue

        if (
            file.name != "pom.xml"
            and not any(part in relevant_parts for part in file.parts)
        ):
            continue

        if file.suffix.lower() not in {
            ".java", ".xml", ".properties", ".yml", ".yaml", ".json"
        } and file.name not in {
            "pom.xml", "docker-compose.yml", "docker-compose.yaml"
        }:
            continue

        try:
            content = file.read_text(
                encoding="utf-8",
                errors="ignore",
            )
        except OSError:
            continue

        for name, pattern in EXTERNAL_PATTERNS.items():
            if pattern.search(content):
                indicators.add(name)

    return ";".join(sorted(indicators)) if indicators else "none_detected"


# ---------------------------------------------------------
# Free-fix: change only Java version settings in POM
# ---------------------------------------------------------

def change_java_level_to_17(pom: Path) -> tuple[bool, str]:

    text = pom.read_text(encoding="utf-8")

    replacements = 0

    for tag in JAVA_TAGS:

        pattern = re.compile(
            rf"(<{re.escape(tag)}\b[^>]*>)"
            rf"(\s*)(1\.8|8|1\.8\.0)"
            rf"(\s*)(</{re.escape(tag)}>)",
            re.I,
        )

        text, count = pattern.subn(
            lambda m: (
                m.group(1)
                + m.group(2)
                + "17"
                + m.group(4)
                + m.group(5)
            ),
            text,
        )

        replacements += count

    if replacements == 0:
        return False, (
            "No explicit Java 8 version setting could be safely "
            "changed automatically."
        )

    pom.write_text(text, encoding="utf-8")

    return True, f"Changed {replacements} Java version setting(s) to 17"


def parse_test_reports(project: Path) -> tuple[int, int, int, int]:

    tests = failures = errors = skipped = 0

    reports = list(project.rglob("target/surefire-reports/TEST-*.xml"))

    for report in reports:
        try:
            root = ET.parse(report).getroot()

            suites = (
                [root]
                if root.tag.endswith("testsuite")
                else root.findall(".//testsuite")
            )

            for suite in suites:
                tests += int(suite.attrib.get("tests", 0))
                failures += int(suite.attrib.get("failures", 0))
                errors += int(suite.attrib.get("errors", 0))
                skipped += int(suite.attrib.get("skipped", 0))

        except (ET.ParseError, ValueError):
            continue

    return tests, failures, errors, skipped


def perform_free_fix(
    repo_url: str,
    commit: str,
    timeout: int,
) -> dict:

    result = {
        "free_fix_status": "pending",
        "free_fix_classification": "inconclusive",
        "free_fix_tests": 0,
        "free_fix_seconds": "",
        "free_fix_error": "",
    }

    with tempfile.TemporaryDirectory(prefix="java17_freefix_") as temp:

        project = Path(temp) / "project"

        ok, error = clone_pinned_repository(
            repo_url,
            commit,
            project,
        )

        if not ok:
            result["free_fix_status"] = "failed"
            result["free_fix_error"] = "Clone/checkout: " + error
            return result

        pom = project / "pom.xml"

        if not pom.exists():
            result["free_fix_error"] = "Root pom.xml not found"
            return result

        changed, message = change_java_level_to_17(pom)

        if not changed:
            result["free_fix_error"] = message
            return result

        # Only the POM may be modified by this free-fix experiment.
        git_status = run_command(
            ["git", "status", "--short"],
            cwd=project,
            timeout=30,
        )

        changed_files = [
            line[3:].strip()
            for line in git_status["stdout"].splitlines()
            if len(line) >= 4
        ]

        if changed_files != ["pom.xml"]:
            result["free_fix_error"] = (
                "Unexpected files modified: " + str(changed_files)
            )
            return result

        # Run on the installed JDK 17 + Maven environment.
        maven = run_command(
            ["mvn", "-B", "-ntp", "clean", "test"],
            cwd=project,
            timeout=timeout,
        )

        tests, failures, errors, skipped = parse_test_reports(project)

        result["free_fix_seconds"] = maven["seconds"]
        result["free_fix_tests"] = tests

        if maven["returncode"] == 0 and tests > 0 and failures == 0 and errors == 0:
            result["free_fix_status"] = "pass"
            result["free_fix_classification"] = "too_easy"
        elif maven["returncode"] == 0 and tests == 0:
            result["free_fix_error"] = (
                "Maven succeeded, but no Surefire test reports were found"
            )
        elif maven["returncode"] == -1:
            result["free_fix_error"] = maven["error"]
        else:
            result["free_fix_status"] = "fail"
            result["free_fix_classification"] = "not_too_easy"

            result["free_fix_error"] = (
                f"Maven failed. Failures={failures}, "
                f"errors={errors}, skipped={skipped}. "
                + maven["stderr"][-1500:]
            )

    return result


# ---------------------------------------------------------
# Person 1 A1/A2/A3 pilot results
# ---------------------------------------------------------

def load_pilot_results(path: Path | None) -> dict:

    if path is None or not path.exists():
        return {}

    results = {}

    for row in read_csv(path):

        repo = get_value(row, "repo", "repository")

        if not repo:
            continue

        results[repo.lower()] = {
            "a1_pilot_status": normalize_status(
                get_value(row, "a1_status", "a1_pilot_status")
            ),
            "a2_pilot_status": normalize_status(
                get_value(row, "a2_status", "a2_pilot_status")
            ),
            "a3_pilot_status": normalize_status(
                get_value(row, "a3_status", "a3_pilot_status")
            ),
        }

    return results


# ---------------------------------------------------------
# External review input
# ---------------------------------------------------------

def prepare_external_review_template(
    candidates: list[dict],
    path: Path,
):

    if path.exists():
        return

    rows = []

    for row in candidates:
        repo = get_value(row, "repo", "repository")

        rows.append({
            "repo": repo,
            "external_review_status": "",
            "external_review_notes": "",
        })

    write_csv(
        path,
        rows,
        [
            "repo",
            "external_review_status",
            "external_review_notes",
        ],
    )


def load_external_reviews(path: Path) -> dict:

    if not path.exists():
        return {}

    results = {}

    for row in read_csv(path):

        repo = get_value(row, "repo", "repository")

        if not repo:
            continue

        results[repo.lower()] = {
            "external_review_status": normalize_status(
                get_value(
                    row,
                    "external_review_status",
                    "review_status",
                )
            ),
            "external_review_notes": get_value(
                row,
                "external_review_notes",
                "notes",
            ),
        }

    return results


# ---------------------------------------------------------
# Final decision
# ---------------------------------------------------------

def validate_candidate(
    row: dict,
    pilot: dict,
    external: dict,
    timeout: int,
) -> dict:

    repo = get_value(row, "repo", "repository")
    repo_url = get_value(row, "repo_url", "url")
    commit = get_value(row, "base_commit", "commit")

    result = {
        field: ""
        for field in AUDIT_FIELDS
    }

    result.update({
        "repo": repo,
        "repo_url": repo_url,
        "base_commit": commit,
        "final_decision": "not_selected",
    })

    reasons = []

    if not repo_url or not commit:
        result["final_decision_reason"] = "Missing repository URL or commit"
        return result

    # Use a disposable checkout for inspection.
    with tempfile.TemporaryDirectory(prefix="dataset_review_") as temp:

        project = Path(temp) / "project"

        ok, error = clone_pinned_repository(
            repo_url,
            commit,
            project,
        )

        if not ok:
            result["final_decision_reason"] = "Checkout failed: " + error
            return result

        java_status, java_evidence = inspect_java8(project)
        indicators = scan_external_services(project)

        result["java8_status"] = java_status
        result["java8_evidence"] = java_evidence
        result["external_service_indicators"] = indicators

    # Read human external-service review.
    ext = external.get(repo.lower(), {})

    result["external_review_status"] = ext.get(
        "external_review_status",
        "pending",
    )

    result["external_review_notes"] = ext.get(
        "external_review_notes",
        "",
    )

    # Run the free-fix test.
    freefix = perform_free_fix(
        repo_url,
        commit,
        timeout,
    )

    result.update(freefix)

    # Read A1/A2/A3 pilot results.
    pilot_row = pilot.get(repo.lower(), {})

    for key in [
        "a1_pilot_status",
        "a2_pilot_status",
        "a3_pilot_status",
    ]:
        result[key] = pilot_row.get(key, "pending")

    pilot_values = [
        result["a1_pilot_status"],
        result["a2_pilot_status"],
        result["a3_pilot_status"],
    ]

    result["pilot_status"] = (
        "pass"
        if all(value == "pass" for value in pilot_values)
        else "fail"
        if "fail" in pilot_values
        else "pending"
    )

    # All required gates.
    if result["java8_status"] != "pass":
        reasons.append("Java 8 starting version not verified")

    if result["external_review_status"] != "pass":
        reasons.append("External-service review not approved")

    if result["free_fix_status"] not in {"pass", "fail"}:
        reasons.append("Free-fix experiment inconclusive")

    if result["pilot_status"] != "pass":
        reasons.append("A1/A2/A3 pilot not fully passed")

    result["final_decision_reason"] = (
        "; ".join(reasons) if reasons else "All required checks passed"
    )

    return result


# ---------------------------------------------------------
# Main
# ---------------------------------------------------------

def main():

    parser = argparse.ArgumentParser(
        description="Final Java migration experiment dataset validation"
    )

    parser.add_argument(
        "--input",
        default="data/experiment_candidates.csv",
    )

    parser.add_argument(
        "--external-review",
        default="data/external_service_review.csv",
    )

    parser.add_argument(
        "--pilot-csv",
        default="data/person1_pilot_results.csv",
    )

    parser.add_argument(
        "--audit-output",
        default="data/final_validation_audit.csv",
    )

    parser.add_argument(
        "--final-output",
        default="data/final_experiment_repos.csv",
    )

    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
    )

    parser.add_argument(
        "--max-easy",
        type=int,
        default=2,
        help="Maximum number of projects passing the free-fix test",
    )

    args = parser.parse_args()

    input_path = Path(args.input)
    external_path = Path(args.external_review)
    pilot_path = Path(args.pilot_csv)

    candidates = read_csv(input_path)

    print("=" * 65)
    print("FINAL JAVA MIGRATION DATASET VALIDATION")
    print("=" * 65)
    print(f"Candidates loaded: {len(candidates)}")

    # Generate manual review template if needed.
    prepare_external_review_template(
        candidates,
        external_path,
    )

    external = load_external_reviews(external_path)

    pilot = load_pilot_results(pilot_path)

    audit = []

    for index, row in enumerate(candidates, start=1):

        repo = get_value(row, "repo", "repository")

        print(f"\n[{index}/{len(candidates)}] {repo}")

        try:
            result = validate_candidate(
                row,
                pilot,
                external,
                args.timeout,
            )

        except Exception as exc:
            result = {
                field: ""
                for field in AUDIT_FIELDS
            }

            result.update({
                "repo": repo,
                "final_decision": "not_selected",
                "final_decision_reason": f"Unexpected error: {exc}",
            })

        audit.append(result)

        print(
            "  Java 8:", result.get("java8_status"),
            "| External:", result.get("external_review_status"),
            "| Free fix:", result.get("free_fix_status"),
            "| Pilot:", result.get("pilot_status"),
        )

        # Save after every candidate, so progress is not lost.
        write_csv(
            Path(args.audit_output),
            audit,
            AUDIT_FIELDS,
        )

    # A free-fix pass indicates an easy project.
    # The blueprint permits retaining only one or two such projects.
    easy_count = 0
    final_rows = []

    for row in audit:

        if row["final_decision"] == "not_selected":
            continue

        if row["free_fix_classification"] == "too_easy":
            if easy_count >= args.max_easy:
                row["final_decision_reason"] = (
                    "Excluded: maximum number of free-fix-easy "
                    "projects already selected"
                )
                continue

            easy_count += 1

        final_rows.append(row)

    write_csv(
        Path(args.audit_output),
        audit,
        AUDIT_FIELDS,
    )

    write_csv(
        Path(args.final_output),
        final_rows,
        AUDIT_FIELDS,
    )

    print("\n" + "=" * 65)
    print("VALIDATION COMPLETE")
    print("=" * 65)
    print(f"Candidates reviewed: {len(candidates)}")
    print(f"Final repositories: {len(final_rows)}")
    print(f"Free-fix-easy repositories selected: {easy_count}")
    print(f"Audit: {args.audit_output}")
    print(f"Final dataset: {args.final_output}")

    if len(final_rows) < 6:
        print(
            "\nWARNING: Fewer than six repositories passed. "
            "Do not freeze the dataset yet."
        )


if __name__ == "__main__":
    main()
