
from __future__ import annotations

import argparse
import csv
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

from pathlib import Path
from typing import Any


# =========================================================
# CONFIGURATION
# =========================================================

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
    "repository_path",
    "validated_commit",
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


# =========================================================
# GENERAL UTILITIES
# =========================================================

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
            "stdout": result.stdout or "",
            "stderr": result.stderr or "",
            "seconds": round(time.time() - started, 2),
            "error": "",
        }

    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": -1,
            "stdout": exc.stdout or "",
            "stderr": exc.stderr or "",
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


def get_value(row: dict, *names: str, default: str = "") -> str:
    for name in names:
        value = row.get(name)

        if value is not None and str(value).strip():
            return str(value).strip()

    return default


def read_csv(path: Path) -> list[dict]:

    if not path.exists():
        raise FileNotFoundError(f"CSV not found: {path}")

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        return list(csv.DictReader(handle))


def write_csv(
    path: Path,
    rows: list[dict],
    fields: list[str],
):

    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as handle:

        writer = csv.DictWriter(
            handle,
            fieldnames=fields,
            extrasaction="ignore",
        )

        writer.writeheader()
        writer.writerows(rows)


def normalize_status(value: str) -> str:

    value = str(value or "").strip().lower()

    if value in {
        "pass", "passed", "success", "yes", "true",
        "approved", "accepted",
    }:
        return "pass"

    if value in {
        "fail", "failed", "failure", "no", "false",
        "rejected",
    }:
        return "fail"

    return "pending"


def safe_repo_name(repo: str) -> str:
    """Convert owner/repository into the folder naming convention."""

    return re.sub(r"[^A-Za-z0-9_.-]+", "_", repo.strip())


def make_repo_url(repo: str, supplied_url: str = "") -> str:
    """Use a supplied URL or derive the normal GitHub URL from owner/repo."""

    if supplied_url:
        return supplied_url

    repo = repo.strip()

    if repo.startswith(("https://", "http://", "git@")):
        return repo

    if re.fullmatch(r"[^/\s]+/[^/\s]+", repo):
        return f"https://github.com/{repo}.git"

    return ""


# =========================================================
# EXISTING REPOSITORY VALIDATION
# =========================================================

def locate_existing_repository(
    row: dict,
    repos_dir: Path,
) -> Path:

    """
    Find an already-cloned repository.

    Priority:
    1. persistent_repo_path from the CSV, if it exists.
    2. repos_dir/<safe owner_repo name>.

    This function never clones, deletes, or checks out a repository.
    """

    stored_path = get_value(row, "persistent_repo_path")

    if stored_path:
        stored = Path(stored_path).expanduser()

        if stored.is_dir():
            return stored.resolve()

    repo = get_value(row, "repo", "repository")

    if not repo:
        raise ValueError("Missing repo identifier in CSV")

    fallback = repos_dir / safe_repo_name(repo)

    if fallback.is_dir():
        return fallback.resolve()

    raise FileNotFoundError(
        "Existing repository was not found.\n"
        f"CSV persistent_repo_path: {stored_path or '(empty)'}\n"
        f"Fallback location checked: {fallback.resolve()}"
    )


def verify_existing_repository(
    project: Path,
    expected_commit: str,
) -> tuple[bool, str, str]:

    """
    Verify the existing clone without changing it.

    Returns:
        (success, actual_commit, error_message)
    """

    if not project.is_dir():
        return False, "", f"Repository folder does not exist: {project}"

    inside = run_command(
        [
            "git",
            "-C",
            str(project),
            "rev-parse",
            "--is-inside-work-tree",
        ],
        timeout=30,
    )

    if (
        inside["returncode"] != 0
        or inside["stdout"].strip().lower() != "true"
    ):
        return False, "", "Folder is not a valid Git working tree"

    head = run_command(
        [
            "git",
            "-C",
            str(project),
            "rev-parse",
            "HEAD",
        ],
        timeout=30,
    )

    actual_commit = head["stdout"].strip()

    if head["returncode"] != 0 or not actual_commit:
        return False, "", "Could not read repository HEAD"

    # The CSV may contain either a full or abbreviated commit hash.
    if not actual_commit.lower().startswith(expected_commit.lower()):
        return (
            False,
            actual_commit,
            (
                f"Commit mismatch: expected {expected_commit}, "
                f"but existing repository is at {actual_commit}"
            ),
        )

    # Do not run experiments against a modified working tree.
    status = run_command(
        [
            "git",
            "-C",
            str(project),
            "status",
            "--porcelain",
            "--untracked-files=normal",
        ],
        timeout=30,
    )

    if status["returncode"] != 0:
        return (
            False,
            actual_commit,
            "Could not inspect Git working-tree status",
        )

    if status["stdout"].strip():
        return (
            False,
            actual_commit,
            (
                "Repository has local modifications or untracked files. "
                "Restore a clean copy before finalization. "
                "Git status: " + status["stdout"].strip()[:1500]
            ),
        )

    return True, actual_commit, ""


# =========================================================
# JAVA 8 EVIDENCE
# =========================================================

def inspect_java8(project: Path) -> tuple[str, str]:

    poms = [
        path for path in project.rglob("pom.xml")
        if ".git" not in path.parts and "target" not in path.parts
    ]

    if len(poms) != 1:
        return "pending", (
            f"Expected exactly one pom.xml; found {len(poms)}"
        )

    try:
        root = ET.parse(poms[0]).getroot()
    except (ET.ParseError, OSError) as exc:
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
        "No explicit Java 8 compiler setting found. "
        "Manual verification required."
    )


# =========================================================
# EXTERNAL-SERVICE SCANNING
# =========================================================

def scan_external_services(project: Path) -> str:

    indicators = set()

    allowed_extensions = {
        ".java",
        ".xml",
        ".properties",
        ".yml",
        ".yaml",
        ".json",
    }

    ignored_parts = {
        ".git",
        "target",
        ".idea",
        ".venv",
        "node_modules",
    }

    for file in project.rglob("*"):

        if not file.is_file():
            continue

        try:
            relative_parts = file.relative_to(project).parts
        except ValueError:
            continue

        if any(part in ignored_parts for part in relative_parts):
            continue

        # Inspect POMs and files within source/resource/test directories.
        is_pom = file.name == "pom.xml"

        is_relevant_directory = any(
            part in {
                "src",
                "main",
                "test",
                "resources",
            }
            for part in relative_parts[:-1]
        )

        if not is_pom and not is_relevant_directory:
            continue

        if file.suffix.lower() not in allowed_extensions and not is_pom:
            continue

        try:
            if file.stat().st_size > 1_000_000:
                continue

            content = file.read_text(
                encoding="utf-8",
                errors="ignore",
            )

        except OSError:
            continue

        for name, pattern in EXTERNAL_PATTERNS.items():
            if pattern.search(content):
                indicators.add(name)

    return (
        ";".join(sorted(indicators))
        if indicators
        else "none_detected"
    )


# =========================================================
# FREE-FIX EXPERIMENT
# =========================================================

def change_java_level_to_17(
    pom: Path,
) -> tuple[bool, str]:

    try:
        text = pom.read_text(encoding="utf-8")
    except OSError as exc:
        return False, f"Could not read POM: {exc}"

    replacements = 0

    for tag in JAVA_TAGS:

        pattern = re.compile(
            rf"(<{re.escape(tag)}\b[^>]*>)"
            rf"(\s*)(1\.8|8|1\.8\.0)"
            rf"(\s*)(</{re.escape(tag)}>)",
            re.I,
        )

        text, count = pattern.subn(
            lambda match: (
                match.group(1)
                + match.group(2)
                + "17"
                + match.group(4)
                + match.group(5)
            ),
            text,
        )

        replacements += count

    if replacements == 0:
        return False, (
            "No explicit Java 8 setting could be safely changed "
            "automatically."
        )

    try:
        pom.write_text(text, encoding="utf-8")
    except OSError as exc:
        return False, f"Could not write modified POM: {exc}"

    return True, (
        f"Changed {replacements} Java version setting(s) to 17"
    )


def parse_test_reports(
    project: Path,
) -> tuple[int, int, int, int]:

    tests = 0
    failures = 0
    errors = 0
    skipped = 0

    reports = list(
        project.rglob("target/surefire-reports/TEST-*.xml")
    )

    for report in reports:

        try:
            root = ET.parse(report).getroot()

            suites = (
                [root]
                if root.tag.split("}")[-1] == "testsuite"
                else [
                    item
                    for item in root.iter()
                    if item.tag.split("}")[-1] == "testsuite"
                ]
            )

            for suite in suites:

                tests += int(suite.attrib.get("tests", 0))
                failures += int(suite.attrib.get("failures", 0))
                errors += int(suite.attrib.get("errors", 0))
                skipped += int(suite.attrib.get("skipped", 0))

        except (ET.ParseError, ValueError, OSError):
            continue

    return tests, failures, errors, skipped


def perform_free_fix(
    source_project: Path,
    timeout: int,
) -> dict:

    """
    Run the free-fix experiment on a disposable local copy.

    The original candidate repository is never modified.
    No GitHub clone or download is performed.
    """

    result = {
        "free_fix_status": "pending",
        "free_fix_classification": "inconclusive",
        "free_fix_tests": 0,
        "free_fix_seconds": "",
        "free_fix_error": "",
    }

    with tempfile.TemporaryDirectory(
        prefix="java17_freefix_"
    ) as temp:

        project = Path(temp) / "project"

        try:
            # Copy the already-existing repository locally.
            # Exclude Git metadata and build output.
            shutil.copytree(
                source_project,
                project,
                ignore=shutil.ignore_patterns(
                    ".git",
                    "target",
                    ".idea",
                    ".venv",
                    "__pycache__",
                ),
            )

        except (OSError, shutil.Error) as exc:
            result["free_fix_error"] = (
                f"Could not create disposable local copy: {exc}"
            )
            return result

        poms = [
            path for path in project.rglob("pom.xml")
            if "target" not in path.parts
        ]

        if len(poms) != 1:
            result["free_fix_error"] = (
                f"Expected exactly one POM in copied project; "
                f"found {len(poms)}"
            )
            return result

        pom = poms[0]

        changed, message = change_java_level_to_17(pom)

        if not changed:
            result["free_fix_error"] = message
            return result

        print(f"  Free-fix: {message}", flush=True)

        # Run on the installed JDK 17 + Maven environment.
       
        # Resolve Maven correctly on Windows.
        if shutil.which("mvn.cmd"):
            maven_executable = shutil.which("mvn.cmd")
        else:
            maven_executable = shutil.which("mvn")

        if not maven_executable:
            result["free_fix_error"] = (
                "Maven executable not found in PATH. "
                "Check that Maven is installed and mvn.cmd "
                "is accessible from PowerShell."
            )
            return result

        # Windows .cmd files should be launched through cmd.exe.
        import os

        if os.name == "nt":
            command = [
                os.environ.get("COMSPEC", "cmd.exe"),
                "/c",
                maven_executable,
                "-B",
                "-ntp",
                "clean",
                "test",
            ]
        else:
            command = [
                maven_executable,
                "-B",
                "-ntp",
                "clean",
                "test",
            ]

        maven = run_command(
            command,
            cwd=project,
            timeout=timeout,
        )

        tests, failures, errors, skipped = parse_test_reports(project)

        result["free_fix_seconds"] = maven["seconds"]
        result["free_fix_tests"] = tests

        if (
            maven["returncode"] == 0
            and tests > 0
            and failures == 0
            and errors == 0
        ):

            result["free_fix_status"] = "pass"
            result["free_fix_classification"] = "too_easy"

        elif maven["returncode"] == 0 and tests == 0:

            result["free_fix_error"] = (
                "Maven succeeded, but no Surefire test reports "
                "were found. Result is inconclusive."
            )

        elif maven["returncode"] == -1:

            result["free_fix_error"] = (
                maven["error"]
                or maven["stderr"][-1500:]
            )

        else:

            result["free_fix_status"] = "fail"
            result["free_fix_classification"] = "not_too_easy"

            result["free_fix_error"] = (
                f"Maven failed. Tests={tests}, "
                f"failures={failures}, errors={errors}, "
                f"skipped={skipped}. "
                f"{maven['stderr'][-1500:]}"
            )

    return result


# =========================================================
# PERSON 1 PILOT RESULTS
# =========================================================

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


# =========================================================
# EXTERNAL REVIEW
# =========================================================

def prepare_external_review_template(
    candidates: list[dict],
    path: Path,
):

    if path.exists():
        return

    rows = []

    for row in candidates:

        rows.append({
            "repo": get_value(row, "repo", "repository"),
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

    print(
        f"\nCreated external review template: {path}",
        flush=True,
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


# =========================================================
# CANDIDATE VALIDATION AND DECISION
# =========================================================

def validate_candidate(
    row: dict,
    pilot: dict,
    external: dict,
    repos_dir: Path,
    timeout: int,
) -> dict:

    repo = get_value(row, "repo", "repository")
    commit = get_value(row, "base_commit", "commit")

    supplied_url = get_value(
        row,
        "repo_url",
        "repository_url",
        "github_url",
        "url",
    )

    repo_url = make_repo_url(repo, supplied_url)

    result = {
        field: ""
        for field in AUDIT_FIELDS
    }

    result.update({
        "repo": repo,
        "repo_url": repo_url,
        "base_commit": commit,
        "final_decision": "not_selected",
        "free_fix_status": "not_run",
        "free_fix_classification": "inconclusive",
        "pilot_status": "pending",
    })

    reasons = []

    if not repo:
        result["final_decision_reason"] = "Missing repository identifier"
        return result

    if not re.fullmatch(r"[0-9a-fA-F]{7,64}", commit):
        result["final_decision_reason"] = "Invalid or missing base_commit"
        return result

    # -----------------------------------------------------
    # 1. Find and verify existing local repository
    # -----------------------------------------------------

    try:
        project = locate_existing_repository(row, repos_dir)

        result["repository_path"] = str(project)

        print(
            f"  Using existing repository: {project}",
            flush=True,
        )

        valid, actual_commit, error = verify_existing_repository(
            project,
            commit,
        )

        result["validated_commit"] = actual_commit

        if not valid:
            result["final_decision_reason"] = (
                "Existing repository validation failed: " + error
            )
            return result

    except (OSError, ValueError) as exc:
        result["final_decision_reason"] = str(exc)
        return result

    # -----------------------------------------------------
    # 2. Check previous screening/validation result
    # -----------------------------------------------------

    previous_validation = get_value(
        row,
        "validation_status",
    )

    if (
        previous_validation
        and previous_validation != "provisional_candidate"
    ):
        reasons.append(
            f"Previous repository validation status is "
            f"{previous_validation}"
        )

    # -----------------------------------------------------
    # 3. Java 8 evidence and external-service scan
    # -----------------------------------------------------

    java_status, java_evidence = inspect_java8(project)

    result["java8_status"] = java_status
    result["java8_evidence"] = java_evidence

    result["external_service_indicators"] = (
        scan_external_services(project)
    )

    if java_status != "pass":
        reasons.append("Java 8 starting version not verified")

    # -----------------------------------------------------
    # 4. External-service manual review
    # -----------------------------------------------------

    ext = external.get(repo.lower(), {})

    result["external_review_status"] = ext.get(
        "external_review_status",
        "pending",
    )

    result["external_review_notes"] = ext.get(
        "external_review_notes",
        "",
    )

    if result["external_review_status"] != "pass":
        reasons.append("External-service review not approved")

    # -----------------------------------------------------
    # 5. Free-fix experiment on disposable local copy
    # -----------------------------------------------------

    freefix = perform_free_fix(
        project,
        timeout,
    )

    result.update(freefix)

    if result["free_fix_status"] not in {"pass", "fail"}:
        reasons.append("Free-fix experiment inconclusive")

    # -----------------------------------------------------
    # 6. Person 1 A1/A2/A3 pilot results
    # -----------------------------------------------------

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

    if all(value == "pass" for value in pilot_values):
        result["pilot_status"] = "pass"

    elif "fail" in pilot_values:
        result["pilot_status"] = "fail"

    else:
        result["pilot_status"] = "pending"

    if result["pilot_status"] != "pass":
        reasons.append("A1/A2/A3 pilot not fully passed")

    # -----------------------------------------------------
    # 7. Final decision
    # -----------------------------------------------------

    if reasons:

        result["final_decision"] = "not_selected"
        result["final_decision_reason"] = "; ".join(reasons)

    else:

        result["final_decision"] = "selected"
        result["final_decision_reason"] = (
            "All required checks passed"
        )

    return result


# =========================================================
# MAIN
# =========================================================

def main():

    parser = argparse.ArgumentParser(
        description=(
            "Finalize the Java migration experiment dataset "
            "using existing candidate repositories"
        )
    )

    parser.add_argument(
        "--input",
        type=Path,
        default=Path("data/experiment_candidates.csv"),
    )

    parser.add_argument(
        "--repos-dir",
        type=Path,
        default=Path("experiments/candidates"),
        help="Directory containing already-cloned candidate repositories",
    )

    parser.add_argument(
        "--external-review",
        type=Path,
        default=Path("data/external_service_review.csv"),
    )

    parser.add_argument(
        "--pilot-csv",
        type=Path,
        default=Path("data/person1_pilot_results.csv"),
    )

    parser.add_argument(
        "--audit-output",
        type=Path,
        default=Path("data/final_validation_audit.csv"),
    )

    parser.add_argument(
        "--final-output",
        type=Path,
        default=Path("data/final_experiment_repos.csv"),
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
        help="Maximum number of free-fix-easy projects to retain",
    )

    args = parser.parse_args()

    # -----------------------------------------------------
    # Load candidate CSV
    # -----------------------------------------------------

    candidates = read_csv(args.input)

    print("=" * 70)
    print("FINAL JAVA MIGRATION DATASET VALIDATION")
    print("=" * 70)

    print(f"Rows loaded: {len(candidates)}")
    print(f"Existing repositories directory: {args.repos_dir.resolve()}")

    # If screening recommendation exists, only process passing rows.
    if candidates and "screening_recommendation" in candidates[0]:

        candidates = [
            row for row in candidates
            if get_value(
                row,
                "screening_recommendation",
            ).lower().startswith("passes")
        ]

    print(f"Eligible screening candidates: {len(candidates)}")

    if not candidates:
        print("No eligible candidates found.")
        return 1

    # -----------------------------------------------------
    # Prepare external review and load other inputs
    # -----------------------------------------------------

    prepare_external_review_template(
        candidates,
        args.external_review,
    )

    external = load_external_reviews(args.external_review)
    pilot = load_pilot_results(args.pilot_csv)

    if not pilot:
        print(
            "\nWARNING: Person 1 pilot results were not found. "
            "Pilot gates will remain pending.",
            flush=True,
        )

    # -----------------------------------------------------
    # Validate candidates
    # -----------------------------------------------------

    audit = []

    for index, row in enumerate(candidates, start=1):

        repo = get_value(row, "repo", "repository")

        print(
            f"\n[{index}/{len(candidates)}] {repo}",
            flush=True,
        )

        try:

            result = validate_candidate(
                row=row,
                pilot=pilot,
                external=external,
                repos_dir=args.repos_dir,
                timeout=args.timeout,
            )

        except Exception as exc:

            result = {
                field: ""
                for field in AUDIT_FIELDS
            }

            result.update({
                "repo": repo,
                "base_commit": get_value(row, "base_commit"),
                "final_decision": "not_selected",
                "final_decision_reason": (
                    f"Unexpected error: {type(exc).__name__}: {exc}"
                ),
            })

        audit.append(result)

        print(
            "  Java 8:", result.get("java8_status"),
            "| External:", result.get("external_review_status"),
            "| Free fix:", result.get("free_fix_status"),
            "| Pilot:", result.get("pilot_status"),
            "| Decision:", result.get("final_decision"),
            flush=True,
        )

        # Save a checkpoint after every repository.
        write_csv(
            args.audit_output,
            audit,
            AUDIT_FIELDS,
        )

    # -----------------------------------------------------
    # Apply maximum free-fix-easy project limit
    # -----------------------------------------------------

    easy_count = 0
    final_rows = []

    for row in audit:

        if row["final_decision"] != "selected":
            continue

        if row["free_fix_classification"] == "too_easy":

            if easy_count >= args.max_easy:

                row["final_decision"] = "not_selected"

                row["final_decision_reason"] = (
                    "Excluded: maximum number of free-fix-easy "
                    "projects already selected"
                )

                continue

            easy_count += 1

        final_rows.append(row)

    # -----------------------------------------------------
    # Save final audit and final dataset
    # -----------------------------------------------------

    write_csv(
        args.audit_output,
        audit,
        AUDIT_FIELDS,
    )

    write_csv(
        args.final_output,
        final_rows,
        AUDIT_FIELDS,
    )

    # -----------------------------------------------------
    # Summary
    # -----------------------------------------------------

    selected_count = sum(
        row["final_decision"] == "selected"
        for row in audit
    )

    rejected_count = sum(
        row["final_decision"] == "not_selected"
        for row in audit
    )

    print("\n" + "=" * 70)
    print("FINALIZATION COMPLETE")
    print("=" * 70)

    print(f"Candidates reviewed: {len(candidates)}")
    print(f"Selected: {selected_count}")
    print(f"Not selected: {rejected_count}")
    print(f"Free-fix-easy projects retained: {easy_count}")
    print(f"Audit CSV: {args.audit_output.resolve()}")
    print(f"Final dataset CSV: {args.final_output.resolve()}")

    if len(final_rows) < 6:

        print(
            "\nWARNING: Fewer than six repositories passed. "
            "Do not freeze the dataset yet."
        )

    else:

        print(
            "\nThe minimum six-repository threshold has been reached. "
            "Review the audit before freezing the dataset."
        )

    print(
        "\nNOTE: Original candidate repositories were not cloned, "
        "deleted, checked out, or modified by this script."
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
