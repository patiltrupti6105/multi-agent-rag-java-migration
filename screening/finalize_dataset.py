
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
from urllib.parse import urlparse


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
    "persistent_repo_path",
    "validated_commit",
    "repo_url_status",
    "repo_url_notes",
    "pinned_commit_status",
    "pin_conflict_notes",
    "clean_checkout_status",
    "clean_checkout_notes",
    "project_structure_status",
    "project_structure_notes",
    "project_size_status",
    "project_size_notes",
    "java8_status",
    "java8_evidence",
    "jdk17_baseline_status",
    "jdk17_baseline_notes",
    "validation_status",
    "original_java_level",
    "observed_pom_count",
    "root_declares_modules",
    "module_count",
    "num_java_files",
    "num_loc",
    "num_src_test_java_files",
    "num_test_cases",
    "license",
    "jdk17_build_status",
    "jdk17_compile_status",
    "jdk17_test_status",
    "jdk17_build_seconds",
    "baseline_test_integrity_status",
    "baseline_test_integrity_notes",
    "main_compile_status",
    "test_compile_status",
    "actual_tests_run",
    "actual_test_failures",
    "actual_test_errors",
    "actual_tests_skipped",
    "screening_recommendation",
    "screening_error",
    "prefilter_status",
    "prefilter_reasons",
    "external_service_indicators",
    "external_review_status",
    "external_review_notes",
    "free_fix_status",
    "free_fix_recorded_classification",
    "free_fix_classification",
    "free_fix_tests",
    "free_fix_seconds",
    "free_fix_error",
    "free_fix_log_diagnosis",
    "free_fix_screening_status",
    "a1_pilot_status",
    "a2_pilot_status",
    "a3_pilot_status",
    "pilot_status",
    "eligibility_status",
    "dataset_role",
    "final_decision",
    "final_decision_reason",
]

FINAL_FIELDS = [
    "project_id",
    "path",
    "repository_url",
    "commit",
    "license",
    "java8_status",
    "java8_evidence",
    "project_structure_status",
    "project_structure_evidence",
    "project_size_status",
    "project_size_evidence",
    "jdk17_baseline_status",
    "jdk17_build_status",
    "jdk17_compile_status",
    "jdk17_test_status",
    "main_compile_status",
    "test_compile_status",
    "jdk17_build_seconds",
    "baseline_test_integrity_status",
    "baseline_test_integrity_notes",
    "actual_tests_run",
    "actual_test_failures",
    "actual_test_errors",
    "actual_tests_skipped",
    "external_service_decision",
    "external_service_indicators",
    "external_service_notes",
    "free_fix_status",
    "free_fix_classification",
    "free_fix_recorded_classification",
    "free_fix_tests",
    "free_fix_seconds",
    "free_fix_error",
    "free_fix_log_diagnosis",
    "free_fix_interpretation",
    "cohort_status",
    "selection_reason",
]

MIN_JAVA_FILES = 5
MIN_PRODUCTION_LOC = 200
MIN_TEST_SOURCE_FILES = 2
MIN_RECORDED_TEST_CASES = 10
MIN_EXECUTED_TESTS = 10
MAX_BUILD_SECONDS = 300
MIN_FINAL_PROJECTS = 6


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

    if actual_commit.lower() != expected_commit.lower():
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
    external: dict,
    repos_dir: Path,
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
    })
    for field in (
        "free_fix_status",
        "free_fix_classification",
        "free_fix_recorded_classification",
        "free_fix_tests",
        "free_fix_seconds",
        "free_fix_error",
    ):
        result[field] = get_value(row, field)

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
    # 5. Final decision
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

def index_by_repo(rows: list[dict]) -> dict[str, list[dict]]:
    indexed: dict[str, list[dict]] = {}

    for row in rows:
        repo = get_value(row, "repo", "repository").lower()

        if repo:
            indexed.setdefault(repo, []).append(row)

    return indexed


def parse_int(value: Any) -> int | None:
    try:
        if value is None or not str(value).strip():
            return None

        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def parse_float(value: Any) -> float | None:
    try:
        if value is None or not str(value).strip():
            return None

        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def valid_repository_url(value: str) -> bool:
    value = value.strip()

    if re.fullmatch(r"git@[^:/\s]+:[^/\s]+/[^/\s]+(?:\.git)?", value):
        return True

    parsed = urlparse(value)
    return (
        parsed.scheme in {"http", "https", "ssh", "git"}
        and bool(parsed.hostname)
        and len([part for part in parsed.path.split("/") if part]) >= 2
    )


def url_matches_repo(url: str, repo: str) -> bool:
    match = re.fullmatch(
        r"git@[^:/\s]+:([^/\s]+/[^/\s]+?)(?:\.git)?",
        url.strip(),
    )

    if match:
        remote_repo = match.group(1)
    else:
        parsed = urlparse(url.strip())
        remote_repo = parsed.path.strip("/")
        if remote_repo.lower().endswith(".git"):
            remote_repo = remote_repo[:-4]

    return remote_repo.casefold() == repo.strip().casefold()


def origin_url(project: Path) -> str:
    result = run_command(
        ["git", "-C", str(project), "remote", "get-url", "origin"],
        timeout=30,
    )
    return result["stdout"].strip() if result["returncode"] == 0 else ""


def classify_free_fix(previous: dict) -> tuple[str, str, str]:
    status = get_value(previous, "free_fix_status").lower()
    recorded_classification = get_value(
        previous,
        "free_fix_recorded_classification",
        "free_fix_classification",
        default="inconclusive",
    )
    error = get_value(previous, "free_fix_error")
    if status == "fail" and recorded_classification == "infrastructure_blocked":
        return status, "infrastructure_blocked", "unresolved"
    if status == "pass" and recorded_classification == "inconclusive":
        return status, "inconclusive", "unresolved"
    combined = f"{error} {recorded_classification}".lower()

    if status == "pass":
        return status, "too_easy", "too_easy_signal"

    if status == "fail" and (
        "unsupported class file major version 61" in combined
        or ("jacoco" in combined and "instrument" in combined)
    ):
        return status, "infrastructure_blocked", "unresolved"

    if status in {"fail", "pending", "not_run", ""}:
        return status or "not_run", "inconclusive", "unresolved"

    return status, recorded_classification or "inconclusive", "unresolved"


def evaluate_structure(row: dict) -> str:
    pom_count = parse_int(row.get("observed_pom_count"))
    module_count = parse_int(row.get("module_count"))
    declares_modules = get_value(row, "root_declares_modules").lower()

    if pom_count is None or module_count is None or not declares_modules:
        return "pending"

    if pom_count != 1 or module_count != 1 or declares_modules != "false":
        return "fail"

    return "pass"


def evaluate_size(row: dict, prefilter_rows: list[dict]) -> str:
    if not prefilter_rows:
        return "pending"

    commits = {
        get_value(item, "base_commit", "commit").lower()
        for item in prefilter_rows
    }
    candidate_commit = get_value(row, "base_commit", "commit").lower()

    if len(commits) != 1 or candidate_commit not in commits:
        return "fail"

    prefilter_status = {
        get_value(item, "prefilter_status").lower()
        for item in prefilter_rows
    }

    if prefilter_status != {"accepted"}:
        return "fail" if "rejected" in prefilter_status else "pending"

    values = [
        parse_int(row.get("num_java_files")),
        parse_int(row.get("num_loc")),
        parse_int(row.get("num_src_test_java_files")),
        parse_int(row.get("num_test_cases")),
    ]

    if any(value is None for value in values):
        return "pending"

    java_files, production_loc, test_files, test_cases = values

    if (
        java_files < MIN_JAVA_FILES
        or production_loc < MIN_PRODUCTION_LOC
        or test_files < MIN_TEST_SOURCE_FILES
        or test_cases < MIN_RECORDED_TEST_CASES
    ):
        return "fail"

    return "pass"


def describe_structure(row: dict) -> str:
    pom_count = parse_int(row.get("observed_pom_count"))
    module_count = parse_int(row.get("module_count"))
    declares_modules = get_value(row, "root_declares_modules").lower()

    if pom_count is None or module_count is None or not declares_modules:
        return "Required POM/module evidence is missing."

    return (
        f"Observed POMs={pom_count}, modules={module_count}, "
        f"root declares modules={declares_modules}; required one POM, "
        "one module, and no root module list."
    )


def describe_size(row: dict, prefilter_rows: list[dict]) -> str:
    if not prefilter_rows:
        return "No matching prefilter evidence exists."

    values = {
        "Java files": (parse_int(row.get("num_java_files")), MIN_JAVA_FILES),
        "production LOC": (
            parse_int(row.get("num_loc")),
            MIN_PRODUCTION_LOC,
        ),
        "test source files": (
            parse_int(row.get("num_src_test_java_files")),
            MIN_TEST_SOURCE_FILES,
        ),
        "recorded test cases": (
            parse_int(row.get("num_test_cases")),
            MIN_RECORDED_TEST_CASES,
        ),
    }
    return "; ".join(
        f"{name}={value if value is not None else 'missing'} "
        f"(minimum {minimum})"
        for name, (value, minimum) in values.items()
    )


def describe_jdk17_baseline(
    row: dict,
    screening_rows: list[dict],
) -> str:
    values = {
        "build": get_value(row, "jdk17_build_status") or "missing",
        "screening compile": get_value(
            screening_rows[0] if screening_rows else {},
            "jdk17_compile_status",
        ) or "missing",
        "screening test": get_value(
            screening_rows[0] if screening_rows else {},
            "jdk17_test_status",
        ) or "missing",
        "main compile": get_value(row, "main_compile_status") or "missing",
        "test compile": get_value(row, "test_compile_status") or "missing",
        "tests": get_value(row, "actual_tests_run") or "missing",
        "failures": get_value(row, "actual_test_failures") or "missing",
        "errors": get_value(row, "actual_test_errors") or "missing",
        "skipped": get_value(row, "actual_tests_skipped") or "missing",
        "build seconds": get_value(row, "jdk17_build_seconds") or "missing",
        "baseline test integrity": get_value(row, "baseline_test_integrity_status") or "missing",
    }
    return "; ".join(f"{key}={value}" for key, value in values.items())


def evaluate_jdk17_baseline(
    row: dict,
    screening_rows: list[dict],
) -> str:
    if not screening_rows:
        return "pending"

    screening_commits = {
        get_value(item, "base_commit", "commit").lower()
        for item in screening_rows
    }
    candidate_commit = get_value(row, "base_commit", "commit").lower()

    if len(screening_commits) != 1 or candidate_commit not in screening_commits:
        return "fail"

    # screen.py is the first-pass triage. A later evidence-completion run
    # repeats Maven on a clean disposable copy and is the authoritative
    # baseline for finalization, so an earlier unknown/failure must not
    # permanently block a verified rerun.
    if not get_value(row, "evidence_run_id"):
        return "pending"

    required_statuses = [
        get_value(row, "jdk17_build_status").lower(),
        get_value(row, "main_compile_status").lower(),
        get_value(row, "test_compile_status").lower(),
        get_value(row, "baseline_test_integrity_status").lower(),
    ]

    if "fail" in required_statuses:
        return "fail"

    if any(value != "pass" for value in required_statuses):
        return "pending"

    tests = parse_int(row.get("actual_tests_run"))
    failures = parse_int(row.get("actual_test_failures"))
    errors = parse_int(row.get("actual_test_errors"))
    skipped = parse_int(row.get("actual_tests_skipped"))
    seconds = parse_float(row.get("jdk17_build_seconds"))

    if any(value is None for value in (tests, failures, errors, skipped, seconds)):
        return "pending"

    recorded_tests = parse_int(row.get("num_test_cases"))
    required_tests = max(MIN_EXECUTED_TESTS, recorded_tests or MIN_EXECUTED_TESTS)
    if failures > 0 or errors > 0 or tests < required_tests:
        return "fail"

    if tests - skipped < required_tests:
        return "fail"

    if seconds >= MAX_BUILD_SECONDS:
        return "fail"

    return "pass"


def evaluate_external_review(review_rows: list[dict]) -> tuple[str, str]:
    if not review_rows:
        return "pending", "No external-service review rows found."

    statuses = [
        get_value(row, "review_status", "external_review_status").lower()
        for row in review_rows
    ]
    notes = []

    for row in review_rows:
        service = get_value(row, "service_name", default="service finding")
        status = get_value(
            row,
            "review_status",
            "external_review_status",
            default="pending",
        ).lower()
        detail = get_value(row, "review_notes", "external_review_notes")
        if status != "pass":
            notes.append(f"{service}: {status}; {detail}".rstrip("; "))

    if all(status == "pass" for status in statuses):
        return "pass", f"All {len(review_rows)} reviewed finding(s) are approved."

    if "blocker" in statuses or "auto_excluded" in statuses:
        return "fail", "; ".join(notes)

    return "pending", "; ".join(notes) or "External-service review is incomplete."


def checkout_status(
    project: Path | None,
    expected_commit: str,
) -> tuple[str, str, str]:
    if project is None or not project.is_dir():
        return "pending", "", "Repository checkout path is missing."

    valid, actual_commit, error = verify_existing_repository(
        project,
        expected_commit,
    )

    if valid:
        return "pass", actual_commit, "Clean checkout at the exact pinned commit."

    return "fail", actual_commit, error


def source_pin_status(
    repo: str,
    base_commit: str,
    *indexes: dict[str, list[dict]],
) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{40}", base_commit):
        return "fail"

    key = repo.lower()
    for index in indexes:
        records = index.get(key, [])
        if not records:
            return "pending"

        commits = {
            get_value(record, "base_commit", "commit").lower()
            for record in records
        }
        if commits != {base_commit.lower()}:
            return "fail"

    return "pass"


def evaluate_candidate_evidence(
    row: dict,
    previous: dict,
    prefilter_rows: list[dict],
    screening_rows: list[dict],
    review_rows: list[dict],
    prefilter_index: dict[str, list[dict]],
    screening_index: dict[str, list[dict]],
    audit_index: dict[str, list[dict]],
) -> dict:
    result = dict(previous)
    result.update({key: value for key, value in row.items() if value not in (None, "")})
    for field in AUDIT_FIELDS:
        result.setdefault(field, "")

    repo = get_value(row, "repo", "repository")
    commit = get_value(row, "base_commit", "commit")
    result["repo"] = repo
    result["base_commit"] = commit
    result["repository_path"] = get_value(
        row,
        "persistent_repo_path",
        default=get_value(previous, "repository_path"),
    )
    result["persistent_repo_path"] = get_value(
        row,
        "persistent_repo_path",
        default=get_value(previous, "persistent_repo_path"),
    )
    project_path = (
        Path(result["persistent_repo_path"]).expanduser()
        if result["persistent_repo_path"]
        else None
    )

    remote = (
        origin_url(project_path)
        if project_path is not None and project_path.is_dir()
        else ""
    )
    recorded_url = get_value(
        row,
        "repo_url",
        "repository_url",
        default=get_value(previous, "repo_url"),
    )
    result["repo_url"] = recorded_url or remote

    if not result["repo_url"] or not valid_repository_url(result["repo_url"]):
        result["repo_url_status"] = "pending"
        result["repo_url_notes"] = "No valid repository URL is recorded."
    elif not url_matches_repo(result["repo_url"], repo):
        result["repo_url_status"] = "fail"
        result["repo_url_notes"] = (
            f"Repository URL does not identify candidate {repo}."
        )
    elif remote and not url_matches_repo(remote, repo):
        result["repo_url_status"] = "fail"
        result["repo_url_notes"] = (
            f"Local origin URL does not identify candidate {repo}."
        )
    else:
        result["repo_url_status"] = "pass"
        result["repo_url_notes"] = "Recorded URL identifies the candidate repository."

    # A prior audit is an optional input. Requiring its row on a fresh run
    # makes every candidate pending even when the current screening and
    # prefilter sources agree with the candidate's pinned commit.
    pin_indexes = [prefilter_index, screening_index]
    if audit_index:
        pin_indexes.append(audit_index)
    result["pinned_commit_status"] = source_pin_status(
        repo,
        commit,
        *pin_indexes,
    )
    commits = {commit.lower()} if commit else set()
    commits.update({
        get_value(item, "base_commit", "commit").lower()
        for collection in (
            prefilter_rows,
            screening_rows,
            review_rows,
        )
        for item in collection
        if get_value(item, "base_commit", "commit")
    })
    if len(commits) > 1:
        result["pinned_commit_status"] = "fail"
        result["pin_conflict_notes"] = (
            "Conflicting base commits recorded across evidence files: "
            + ", ".join(sorted(commits))
        )
    elif not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        result["pin_conflict_notes"] = (
            "The base commit is missing or is not a full 40-character SHA."
        )
    elif result["pinned_commit_status"] == "pending":
        result["pin_conflict_notes"] = (
            "One or more required evidence files do not record this commit."
        )
    else:
        result["pin_conflict_notes"] = "All recorded commit pins agree."

    checkout, actual_commit, checkout_notes = checkout_status(
        project_path,
        commit,
    )
    result["clean_checkout_status"] = checkout
    result["clean_checkout_notes"] = checkout_notes
    result["validated_commit"] = actual_commit or get_value(
        previous,
        "validated_commit",
    )

    if result["pinned_commit_status"] == "fail":
        result["clean_checkout_status"] = "fail"

    result["project_structure_status"] = evaluate_structure(row)
    result["project_structure_notes"] = describe_structure(row)
    result["project_size_status"] = evaluate_size(row, prefilter_rows)
    result["project_size_notes"] = describe_size(row, prefilter_rows)

    java_status = get_value(
        row,
        "java8_status",
        default=get_value(previous, "java8_status"),
    ).lower()
    result["java8_status"] = java_status or "pending"
    if result["java8_status"] not in {"pass", "fail", "pending"}:
        result["java8_status"] = "pending"
    java8_evidence = get_value(
        row,
        "java8_evidence",
        default=get_value(previous, "java8_evidence"),
    )
    result["java8_evidence"] = (
        java8_evidence or "No recorded Java 8 evidence."
    )

    result["jdk17_compile_status"] = get_value(
        screening_rows[0] if screening_rows else {},
        "jdk17_compile_status",
    )
    result["jdk17_test_status"] = get_value(
        screening_rows[0] if screening_rows else {},
        "jdk17_test_status",
    )
    result["jdk17_baseline_status"] = evaluate_jdk17_baseline(
        row,
        screening_rows,
    )
    result["jdk17_baseline_notes"] = describe_jdk17_baseline(
        row,
        screening_rows,
    )

    external_status, external_notes = evaluate_external_review(review_rows)
    result["external_review_status"] = external_status
    result["external_review_notes"] = external_notes

    free_fix_evidence = dict(previous)
    for field in (
        "free_fix_status", "free_fix_classification",
        "free_fix_recorded_classification", "free_fix_tests",
        "free_fix_seconds", "free_fix_error",
    ):
        if get_value(row, field):
            free_fix_evidence[field] = get_value(row, field)
    recorded_classification = get_value(
        free_fix_evidence,
        "free_fix_recorded_classification",
        "free_fix_classification",
        default="inconclusive",
    )
    free_fix_status, classification, free_fix_signal = classify_free_fix(free_fix_evidence)
    result["free_fix_status"] = free_fix_status
    result["free_fix_recorded_classification"] = recorded_classification
    result["free_fix_classification"] = classification
    result["free_fix_screening_status"] = free_fix_signal

    gates = [
        "repo_url_status",
        "pinned_commit_status",
        "clean_checkout_status",
        "project_structure_status",
        "project_size_status",
        "java8_status",
        "jdk17_baseline_status",
        "external_review_status",
    ]
    failed = [gate for gate in gates if result[gate] == "fail"]
    pending = [gate for gate in gates if result[gate] == "pending"]

    gate_notes = {
        "repo_url_status": "repo_url_notes",
        "clean_checkout_status": "clean_checkout_notes",
        "project_structure_status": "project_structure_notes",
        "project_size_status": "project_size_notes",
        "java8_status": "java8_evidence",
        "jdk17_baseline_status": "jdk17_baseline_notes",
        "external_review_status": "external_review_notes",
        "pinned_commit_status": "pin_conflict_notes",
    }

    if failed:
        details = [
            f"{gate}: {get_value(result, gate_notes.get(gate, ''), default=result[gate])}"
            for gate in failed
        ]
        result["eligibility_status"] = "excluded"
        result["final_decision"] = "not_selected"
        result["dataset_role"] = "excluded"
        result["final_decision_reason"] = "Required gate(s) failed: " + "; ".join(details)
    elif pending:
        details = [
            f"{gate}: {get_value(result, gate_notes.get(gate, ''), default=result[gate])}"
            for gate in pending
        ]
        result["eligibility_status"] = "pending"
        result["final_decision"] = "pending"
        result["dataset_role"] = "pending"
        result["final_decision_reason"] = "Required evidence pending: " + "; ".join(details)
    else:
        result["eligibility_status"] = "pass"
        result["final_decision"] = "eligible"
        result["dataset_role"] = "unassigned"
        result["final_decision_reason"] = (
            "All required repository-level gates passed. "
            f"Free-fix result remains {free_fix_status} "
            f"({classification}) and is a screening signal only."
        )

    if (
        result["eligibility_status"] != "pass"
        and result.get("free_fix_status") == "pass"
    ):
        result["free_fix_classification"] = "inconclusive"
        result["free_fix_screening_status"] = "unresolved"

    return result


def count_gate_statuses(rows: list[dict], field: str) -> dict[str, int]:
    return {
        status: sum(row.get(field) == status for row in rows)
        for status in ("pass", "pending", "fail")
    }


def write_finalization_summary(
    path: Path,
    rows: list[dict],
    final_rows: list[dict],
    duplicate_count: int,
    commit_conflict_count: int,
    practice_project_count: int,
) -> None:
    gate_fields = [
        "repo_url_status",
        "pinned_commit_status",
        "clean_checkout_status",
        "project_structure_status",
        "project_size_status",
        "java8_status",
        "jdk17_baseline_status",
        "external_review_status",
    ]
    lines = [
        "# Dataset Finalization Summary",
        "",
        f"- Candidate repositories reviewed: {len(rows)}",
        f"- Selected final projects: {len(final_rows)}",
        f"- Practice projects identified separately: {practice_project_count}",
        f"- Duplicate repository identifiers: {duplicate_count}",
        f"- Conflicting commit pins across evidence files: {commit_conflict_count}",
        "",
        "## Gate results",
        "",
        "| Gate | Pass | Pending | Fail |",
        "| --- | ---: | ---: | ---: |",
    ]

    for field in gate_fields:
        counts = count_gate_statuses(rows, field)
        lines.append(
            f"| {field} | {counts['pass']} | "
            f"{counts['pending']} | {counts['fail']} |"
        )

    decisions = {
        value: sum(row.get("final_decision") == value for row in rows)
        for value in (
            "selected",
            "eligible",
            "practice",
            "pending",
            "not_selected",
        )
    }
    lines.extend([
        "",
        "",
        "## Free-fix screening signals",
        "",
        f"- Easy-signal passes: {sum(row.get('free_fix_classification') == 'too_easy' for row in rows)}",
        f"- Infrastructure-blocked/inconclusive: {sum(row.get('free_fix_classification') == 'infrastructure_blocked' for row in rows)}",
        f"- Pending, not run, or otherwise inconclusive: {sum(row.get('free_fix_classification') == 'inconclusive' for row in rows)}",
        "",
        "Free-fix results are not an independent eligibility gate. The "
        "too-easy classification does not exclude otherwise eligible "
        "repositories; pending and infrastructure-blocked results remain "
        "explicitly recorded.",
        "",
        "## Decision status",
        "",
        f"- Selected: {decisions['selected']}",
        f"- Passed repository gates but not finalized: {decisions['eligible']}",
        f"- Eligible practice-only projects: {decisions['practice']}",
        f"- Pending required evidence: {decisions['pending']}",
        f"- Excluded by a failed gate: {decisions['not_selected']}",
        f"- Cohort threshold ({MIN_FINAL_PROJECTS}): "
        f"{'met' if len(final_rows) >= MIN_FINAL_PROJECTS else 'below minimum'}",
        "",
        "## Selected final projects",
        "",
    ])

    if final_rows:
        lines.extend(
            f"- `{row['repo']}` at `{row['base_commit']}`"
            for row in final_rows
        )
    else:
        lines.append("None passed all required repository-level gates.")

    lines.extend([
        "",
        "## Projects not selected",
        "",
    ])

    for row in rows:
        if row.get("final_decision") != "selected":
            lines.append(
                f"- `{row.get('repo', '')}`: "
                f"{row.get('final_decision_reason', 'No reason recorded.')}"
            )

    lines.extend([
        "",
        "## Free-fix interpretation",
        "",
        "- A recorded free-fix pass is treated as the study's `too_easy` "
        "screening signal only; it does not exclude the repository.",
        "- A failure reporting JaCoCo instrumentation with unsupported "
        "class-file major version 61 is classified as "
        "`infrastructure_blocked`; it is not counted as a meaningful "
        "migration failure.",
        "- Pending and `not_run` results remain unresolved. They do not "
        "automatically include or exclude a repository.",
        "",
        "## Practice-project separation",
        "",
        f"Practice projects identified: {practice_project_count}. No candidate "
        "repository was reclassified as practice based on pilot outcomes. "
        "Practice repositories must be supplied separately from the final "
        "candidate manifest.",
        "",
        "Pilot outcomes are not used to determine eligibility and are not "
        "included in the final repository manifest.",
    ])

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_final_manifest_row(row: dict, cohort_status: str) -> dict:
    free_fix_status = get_value(row, "free_fix_status", default="not_run")
    free_fix_classification = get_value(
        row,
        "free_fix_classification",
        default="inconclusive",
    )

    if free_fix_classification == "infrastructure_blocked":
        free_fix_interpretation = (
            "Infrastructure/tooling failure; not treated as a migration failure."
        )
    elif free_fix_status == "pass":
        free_fix_interpretation = (
            "Passed free-fix screening; recorded as a signal, not an eligibility gate."
        )
    elif free_fix_status in {"pending", "not_run"}:
        free_fix_interpretation = (
            "Unresolved or not run; recorded as a signal, not an eligibility gate."
        )
    else:
        free_fix_interpretation = (
            "Recorded as a screening signal only; not used as an eligibility gate."
        )

    return {
        "project_id": get_value(row, "repo"),
        "path": get_value(row, "persistent_repo_path", "repository_path"),
        "repository_url": get_value(row, "repo_url"),
        "commit": get_value(row, "base_commit"),
        "license": get_value(row, "license"),
        "java8_status": get_value(row, "java8_status"),
        "java8_evidence": get_value(row, "java8_evidence"),
        "project_structure_status": get_value(row, "project_structure_status"),
        "project_structure_evidence": get_value(row, "project_structure_notes"),
        "project_size_status": get_value(row, "project_size_status"),
        "project_size_evidence": get_value(row, "project_size_notes"),
        "jdk17_baseline_status": get_value(row, "jdk17_baseline_status"),
        "jdk17_build_status": get_value(row, "jdk17_build_status"),
        "jdk17_compile_status": get_value(row, "jdk17_compile_status"),
        "jdk17_test_status": get_value(row, "jdk17_test_status"),
        "main_compile_status": get_value(row, "main_compile_status"),
        "test_compile_status": get_value(row, "test_compile_status"),
        "jdk17_build_seconds": get_value(row, "jdk17_build_seconds"),
        "baseline_test_integrity_status": get_value(row, "baseline_test_integrity_status"),
        "baseline_test_integrity_notes": get_value(row, "baseline_test_integrity_notes"),
        "actual_tests_run": get_value(row, "actual_tests_run"),
        "actual_test_failures": get_value(row, "actual_test_failures"),
        "actual_test_errors": get_value(row, "actual_test_errors"),
        "actual_tests_skipped": get_value(row, "actual_tests_skipped"),
        "external_service_decision": get_value(row, "external_review_status"),
        "external_service_indicators": get_value(row, "external_service_indicators"),
        "external_service_notes": get_value(row, "external_review_notes"),
        "free_fix_status": free_fix_status,
        "free_fix_classification": free_fix_classification,
        "free_fix_recorded_classification": get_value(
            row,
            "free_fix_recorded_classification",
        ),
        "free_fix_tests": get_value(row, "free_fix_tests"),
        "free_fix_seconds": get_value(row, "free_fix_seconds"),
        "free_fix_error": get_value(row, "free_fix_error"),
        "free_fix_log_diagnosis": get_value(row, "free_fix_log_diagnosis"),
        "free_fix_interpretation": free_fix_interpretation,
        "cohort_status": cohort_status,
        "selection_reason": (
            "All required non-pilot eligibility gates passed and source "
            "records agree on the pinned commit. Free-fix is recorded as a "
            "screening signal only."
        ),
    }


def main():

    parser = argparse.ArgumentParser(
        description=(
            "Evaluate dataset eligibility using recorded evidence and "
            "read-only local Git checks"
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
        default=Path("experiments/candidate_repos"),
        help="Directory containing already-cloned candidate repositories",
    )

    parser.add_argument(
        "--prefilter",
        type=Path,
        default=Path("data/prefiltered.csv"),
    )

    parser.add_argument(
        "--screening",
        type=Path,
        default=Path("data/screening_test_results.csv"),
    )

    parser.add_argument(
        "--external-review",
        type=Path,
        default=Path("data/external_service_review.csv"),
    )

    parser.add_argument(
        "--practice-manifest",
        type=Path,
        default=Path("experiments/pilot_projects.csv"),
        help="Optional local project manifest whose projects must remain practice-only",
    )

    parser.add_argument(
        "--audit-output",
        type=Path,
        default=Path("data/final_validation_audit.csv"),
    )

    parser.add_argument(
        "--previous-audit",
        type=Path,
        default=None,
        help="Prior audit whose reviewed notes/statuses should be preserved; may be omitted or missing",
    )

    parser.add_argument(
        "--final-output",
        type=Path,
        default=Path("data/final_experiment_repos.csv"),
    )

    parser.add_argument(
        "--summary-output",
        type=Path,
        default=Path("data/finalization_summary.md"),
    )

    args = parser.parse_args()

    candidates = read_csv(args.input)
    if not candidates:
        raise ValueError(f"No candidate rows found in {args.input}")

    prefilter_rows = read_csv(args.prefilter)
    screening_rows = read_csv(args.screening)
    review_rows = read_csv(args.external_review)
    previous_audit = (
        read_csv(args.previous_audit)
        if args.previous_audit is not None and args.previous_audit.exists()
        else []
    )
    practice_keys = set()
    if args.practice_manifest.exists():
        practice_rows = read_csv(args.practice_manifest)
        practice_keys = {
            get_value(item, "project_id", "repo", "repository").lower()
            for item in practice_rows
            if get_value(item, "project_id", "repo", "repository")
        }

    candidate_index = index_by_repo(candidates)
    prefilter_index = index_by_repo(prefilter_rows)
    screening_index = index_by_repo(screening_rows)
    review_index = index_by_repo(review_rows)
    audit_index = index_by_repo(previous_audit)

    all_evidence = (
        candidates
        + prefilter_rows
        + screening_rows
        + review_rows
        + previous_audit
    )
    commits_by_repo: dict[str, set[str]] = {}
    for evidence in all_evidence:
        repo = get_value(evidence, "repo", "repository").lower()
        commit = get_value(evidence, "base_commit", "commit").lower()
        if repo and commit:
            commits_by_repo.setdefault(repo, set()).add(commit)

    conflicting_repos = {
        repo: commits
        for repo, commits in commits_by_repo.items()
        if len(commits) > 1
    }
    duplicate_count = sum(
        len(rows) > 1
        for rows in candidate_index.values()
    )

    audit = []
    for row in candidates:
        repo = get_value(row, "repo", "repository")
        key = repo.lower()
        commit = get_value(row, "base_commit", "commit").lower()

        prior_rows = audit_index.get(key, [])
        previous = next(
            (
                item for item in prior_rows
                if get_value(item, "base_commit", "commit").lower() == commit
            ),
            prior_rows[0] if prior_rows else {},
        )

        # Keep recorded review, free-fix, Java 8, and pilot evidence while
        # taking the repository metrics from their current evidence files.
        merged = dict(row)
        if (
            key in practice_keys
            or get_value(row, "manual_split", "dataset_role").lower()
            in {"practice", "practice_project"}
        ):
            merged["manual_split"] = "practice"
            merged["dataset_role"] = "practice"
        preserved_fields = {
            "repo_url",
            "java8_status",
            "java8_evidence",
            "external_service_indicators",
            "free_fix_status",
            "free_fix_classification",
            "free_fix_tests",
            "free_fix_seconds",
            "free_fix_error",
            "a1_pilot_status",
            "a2_pilot_status",
            "a3_pilot_status",
            "pilot_status",
        }
        for field, value in previous.items():
            if value is not None and str(value).strip():
                if field in preserved_fields or not str(merged.get(field, "")).strip():
                    merged[field] = value

        repo_path = get_value(
            merged,
            "persistent_repo_path",
            default=str(args.repos_dir / safe_repo_name(repo)),
        )
        merged["persistent_repo_path"] = repo_path

        result = evaluate_candidate_evidence(
            row=merged,
            previous=previous,
            prefilter_rows=prefilter_index.get(key, []),
            screening_rows=screening_index.get(key, []),
            review_rows=review_index.get(key, []),
            prefilter_index=prefilter_index,
            screening_index=screening_index,
            audit_index=audit_index,
        )

        if key in conflicting_repos:
            result["pinned_commit_status"] = "fail"
            result["pin_conflict_notes"] = (
                "Conflicting commits across candidate, prefilter, "
                "screening, review, or audit evidence: "
                + ", ".join(sorted(conflicting_repos[key]))
            )
            result["eligibility_status"] = "excluded"
            result["final_decision"] = "not_selected"
            result["dataset_role"] = "excluded"
            result["final_decision_reason"] = (
                "Required gate failed: pinned_commit_status: "
                + result["pin_conflict_notes"]
            )

        audit.append(result)

    practice_project_count = 0
    for row in audit:
        if row.get("eligibility_status") != "pass":
            continue
        if get_value(row, "manual_split", "dataset_role").lower() in {
            "practice", "practice_project",
        }:
            row["final_decision"] = "practice"
            row["dataset_role"] = "practice"
            row["final_decision_reason"] = (
                "Eligible repository retained for practice/pilot work; "
                "practice projects are excluded from the final evaluation manifest."
            )
            practice_project_count += 1

    eligible = [
        row for row in audit
        if row.get("eligibility_status") == "pass"
        and row.get("final_decision") != "practice"
    ]

    unique_eligible = []
    seen_repos = set()
    for row in eligible:
        key = row["repo"].lower()
        if key in seen_repos:
            row["final_decision"] = "not_selected"
            row["dataset_role"] = "duplicate"
            row["final_decision_reason"] = (
                "Duplicate candidate row; only one row per distinct "
                "repository can enter the final cohort."
            )
            continue
        seen_repos.add(key)
        unique_eligible.append(row)

    final_rows = unique_eligible
    cohort_status = (
        "minimum_met"
        if len(final_rows) >= MIN_FINAL_PROJECTS
        else "below_minimum"
    )
    for row in final_rows:
        row["final_decision"] = "selected"
        row["dataset_role"] = "final"
        row["final_decision_reason"] = (
            "All required non-pilot gates passed; free-fix is a screening "
            "signal only."
        )

    write_csv(args.audit_output, audit, AUDIT_FIELDS)
    manifest_rows = [
        make_final_manifest_row(row, cohort_status)
        for row in final_rows
    ]
    write_csv(args.final_output, manifest_rows, FINAL_FIELDS)
    write_finalization_summary(
        path=args.summary_output,
        rows=audit,
        final_rows=final_rows,
        duplicate_count=duplicate_count,
        commit_conflict_count=len(conflicting_repos),
        practice_project_count=practice_project_count,
    )

    print(f"Candidates reviewed: {len(candidates)}")
    print(f"Distinct repository identifiers: {len(candidate_index)}")
    print(f"Duplicate candidate identifiers: {duplicate_count}")
    print(f"Repositories with conflicting commits: {len(conflicting_repos)}")
    print(f"Fully eligible unique projects: {len(unique_eligible)}")
    print(f"Cohort threshold status: {cohort_status}")
    print(f"Final projects selected: {len(final_rows)}")
    print(f"Audit CSV: {args.audit_output.resolve()}")
    print(f"Final dataset CSV: {args.final_output.resolve()}")
    print(f"Summary: {args.summary_output.resolve()}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
