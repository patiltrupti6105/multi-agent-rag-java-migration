"""Complete pre-finalization evidence for screened MigrationBench projects.

This stage verifies immutable local checkouts, records Java 8 evidence, runs an
unchanged Java 17 baseline, runs the compiler-only free-fix on a disposable
copy, and writes static external-service findings for human review. It never
edits or deletes an existing candidate checkout.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path


OUTPUT_COLUMNS = [
    "evidence_run_id", "validation_status", "validated_commit",
    "observed_pom_count", "root_declares_modules", "module_count",
    "original_java_level", "java8_status", "java8_evidence",
    "jdk17_build_status", "jdk17_build_seconds", "actual_tests_run",
    "actual_test_failures", "actual_test_errors", "actual_tests_skipped",
    "baseline_test_integrity_status", "baseline_test_integrity_notes",
    "main_compile_status", "test_compile_status", "git_clean_status",
    "git_status_summary", "external_services_review",
    "external_service_indicators", "external_service_evidence_file",
    "persistent_repo_path", "free_fix_status", "free_fix_classification",
    "free_fix_tests", "free_fix_failures", "free_fix_errors",
    "free_fix_skipped", "free_fix_seconds", "free_fix_error",
    "free_fix_artifact_dir", "person1_pilot_status", "final_selection",
    "validation_error",
]

JAVA8_VALUES = {"8", "1.8", "1.8.0"}
JAVA_PROPERTY_NAMES = {
    "maven.compiler.source", "maven.compiler.target", "maven.compiler.release",
    "maven.compiler.testSource", "maven.compiler.testTarget",
    "java.version", "jdk.version",
}
JAVA_CONFIG_NAMES = {"source", "target", "release", "testSource", "testTarget"}
XML_COMMENT = re.compile(r"<!--.*?-->", re.S)

IGNORE_DIRS = {
    ".git", "target", ".idea", ".venv", "venv", "node_modules",
    "__pycache__", ".codex", ".pytest_cache",
}
SCAN_EXTENSIONS = {
    ".java", ".xml", ".properties", ".yml", ".yaml", ".json",
    ".conf", ".config", ".sh", ".ps1", ".bat", ".cmd",
}
SCAN_ROOTS = ("pom.xml", "src", ".github/workflows", ".gitlab-ci.yml")

# These patterns produce review leads, not an automatic pass/fail decision.
SERVICE_PATTERNS = {
    "database": re.compile(
        r"jdbc:|spring\.datasource\.(?:url|username)|"
        r"spring-boot-starter-data-(?:jpa|mongodb|redis)|"
        r"(?:MongoClient|MongoTemplate|Jedis|RedisClient|LettuceConnectionFactory|"
        r"MongoRepository|RedisTemplate)|"
        r"(?:postgresql|mysql|mariadb|mongodb|cassandra)-(?:driver|java|client)", re.I,
    ),
    "http_api": re.compile(
        r"\b(?:RestTemplate|WebClient|HttpClient|OkHttpClient|URLConnection|"
        r"FeignClient|retrofit2)\b|"
        r"https?://(?!maven\.apache\.org/POM|www\.w3\.org/|"
        r"www\.apache\.org/licenses/)[^\s\"'<>]+", re.I,
    ),
    "cloud_or_messaging": re.compile(
        r"aws-sdk|software\.amazon\.awssdk|google-cloud|azure-storage|"
        r"\b(?:kafka|rabbitmq|activemq|sqs|sns|pubsub|ServiceBus)\b", re.I,
    ),
    "smtp_or_mail": re.compile(r"\b(?:smtp|JavaMailSender|javax\.mail|jakarta\.mail)\b", re.I),
    "containers": re.compile(r"testcontainers|docker-compose|dockerfile|org\.testcontainers", re.I),
    "credentials_or_environment": re.compile(
        r"\b(?:API[_-]?KEY|ACCESS[_-]?TOKEN|PASSWORD|CLIENT[_-]?SECRET|SECRET[_-]?KEY)\b\s*[:=]|"
        r"System\.getenv\s*\(\s*\"[^\"]*(?:KEY|TOKEN|PASSWORD|SECRET|CREDENTIAL)[^\"]*\"|"
        r"\$\{\{\s*secrets\.[A-Za-z0-9_]+", re.I,
    ),
}
INFRA_FAILURE = re.compile(
    r"could not resolve (?:dependencies|plugin)|could not transfer artifact|"
    r"unknownhostexception|name or service not known|connection timed out|"
    r"read timed out|connection refused|temporary failure in name resolution|"
    r"pkix path building failed|failed to read artifact descriptor",
    re.I,
)

SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:api[_-]?key|access[_-]?token|password|secret|credential)\b\s*[:=]\s*)\S+"
)
XML_SECRET = re.compile(
    r"(?is)(<(?:[\w.-]*:)?(?:password|secret|apiKey|accessToken|clientSecret)[^>]*>).*?(</(?:[\w.-]*:)?(?:password|secret|apiKey|accessToken|clientSecret)\s*>)"
)
QUERY_SECRET = re.compile(
    r"(?i)([?&](?:api[_-]?key|access[_-]?token|password|secret)=)[^&#\s]+"
)
URL_CREDENTIALS = re.compile(r"(https?://)[^/@\s]+:[^/@\s]+@", re.I)
AUTH_HEADER = re.compile(r"(?i)(authorization\s*:\s*)(?:bearer|basic)\s+\S+")
AWS_ACCESS_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")


def redact(text: str) -> str:
    """Redact common credential forms before saving command output."""
    text = SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", text)
    text = XML_SECRET.sub(r"\1[REDACTED]\2", text)
    text = QUERY_SECRET.sub(r"\1[REDACTED]", text)
    text = URL_CREDENTIALS.sub(r"\1[REDACTED]@", text)
    text = AUTH_HEADER.sub(r"\1[REDACTED]", text)
    return AWS_ACCESS_KEY.sub("[REDACTED_AWS_KEY]", text)


def run(command: list[str], *, cwd: Path | None = None, timeout: int = 300):
    executable = shutil.which(command[0]) or command[0]
    full = [executable, *command[1:]]
    is_batch = os.name == "nt" and Path(executable).suffix.casefold() in {".cmd", ".bat"}
    prepared = subprocess.list2cmdline(full) if is_batch else full
    start = time.perf_counter()
    try:
        p = subprocess.run(
            prepared, cwd=str(cwd) if cwd else None,
            shell=is_batch, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        return p.returncode, redact((p.stdout or "") + (p.stderr or "")), time.perf_counter() - start
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        err = exc.stderr or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", errors="replace")
        return -1, redact(str(out) + str(err))[-12000:], time.perf_counter() - start
    except OSError as exc:
        return -1, redact(str(exc)), time.perf_counter() - start


def write_log(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(redact(content), encoding="utf-8")


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames or []), list(reader)


def write_csv(path: Path, rows: list[dict[str, str]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def repository_url(row: dict[str, str]) -> str:
    supplied = (row.get("repo_url") or row.get("repository_url") or "").strip()
    repo = (row.get("repo") or "").strip()
    if supplied:
        return supplied
    if re.fullmatch(r"[^/\s]+/[^/\s]+", repo):
        return f"https://github.com/{repo}.git"
    if repo.startswith(("https://", "http://", "git@")):
        return repo
    raise ValueError(f"Cannot determine repository URL for {repo!r}")


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._") or "repo"


def git(repo: Path, *args: str, timeout: int = 30):
    return run(["git", "-C", str(repo), *args], timeout=timeout)


def ensure_checkout(row: dict[str, str], repos_dir: Path) -> tuple[Path, str, str]:
    repo = (row.get("repo") or "").strip()
    commit = (row.get("base_commit") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("base_commit must be a full 40-character SHA")
    url = repository_url(row)
    destination = repos_dir / f"{safe_name(repo)}__{commit[:12]}"
    repos_dir.mkdir(parents=True, exist_ok=True)

    if not destination.exists():
        # Clone to a fresh unique sibling. Never replace an existing directory.
        with tempfile.TemporaryDirectory(prefix="candidate_clone_", dir=repos_dir) as td:
            staged = Path(td) / "checkout"
            rc, output, _ = run(["git", "clone", "--quiet", "--no-checkout", url, str(staged)], timeout=600)
            if rc != 0:
                raise RuntimeError(f"git clone failed: {output[-2500:]}")
            rc, output, _ = run(["git", "-C", str(staged), "checkout", "--quiet", "--detach", commit], timeout=120)
            if rc != 0:
                raise RuntimeError(f"pinned checkout failed: {output[-2500:]}")
            staged.replace(destination)

    inside_rc, inside, _ = git(destination, "rev-parse", "--is-inside-work-tree")
    head_rc, head, _ = git(destination, "rev-parse", "HEAD")
    origin_rc, origin, _ = git(destination, "remote", "get-url", "origin")
    status_rc, status, _ = git(destination, "status", "--porcelain", "--untracked-files=normal")
    actual = head.strip().lower()
    if inside_rc or inside.strip().lower() != "true":
        raise RuntimeError("commit-specific destination is not a Git working tree")
    if head_rc or actual != commit:
        raise RuntimeError(f"checkout commit mismatch: expected {commit}, got {actual or 'unavailable'}")
    if origin_rc == 0 and origin.strip().rstrip("/").removesuffix(".git").casefold() != url.rstrip("/").removesuffix(".git").casefold():
        raise RuntimeError("checkout origin does not match the candidate URL")
    if status_rc:
        raise RuntimeError("could not inspect checkout status")
    if status.strip():
        raise RuntimeError(f"checkout is dirty; not changing it: {status.strip()[:1000]}")
    return destination.resolve(), actual, url


def pom_details(project: Path) -> tuple[list[Path], bool, int, str, str, str]:
    poms = sorted(p for p in project.rglob("pom.xml") if not any(x in IGNORE_DIRS for x in p.parts))
    root_pom = project / "pom.xml"
    if not root_pom.exists():
        return poms, False, max(0, len(poms)), "", "pending", "Root pom.xml is missing."
    try:
        root = ET.parse(root_pom).getroot()
    except (ET.ParseError, OSError) as exc:
        return poms, False, max(0, len(poms)), "", "pending", f"Could not parse root POM: {exc}"
    modules = [el for el in root.iter() if el.tag.split("}")[-1] == "module"]
    declares_modules = bool(modules)
    module_count = max(len(poms), len(modules) + 1 if declares_modules else 1)
    levels: list[tuple[str, str]] = []
    properties: dict[str, str] = {}
    for el in root.iter():
        if el.tag.split("}")[-1] == "properties":
            for item in el:
                value = (item.text or "").strip()
                if value:
                    properties[item.tag.split("}")[-1]] = value
    for el in root.iter():
        name = el.tag.split("}")[-1]
        val = (el.text or "").strip()
        if name in JAVA_PROPERTY_NAMES and val:
            levels.append((name, val))
        if name == "plugin":
            artifact = next(
                (item for item in el if item.tag.split("}")[-1] == "artifactId"),
                None,
            )
            if artifact is not None and (artifact.text or "").strip() == "maven-compiler-plugin":
                for item in el.iter():
                    config_name = item.tag.split("}")[-1]
                    config_value = (item.text or "").strip()
                    if config_name in JAVA_CONFIG_NAMES and config_value:
                        levels.append((f"maven-compiler-plugin.{config_name}", config_value))
    # Resolve simple POM property references such as <source>${java.version}</source>.
    resolved_levels = []
    for name, value in levels:
        resolved = value
        for _ in range(5):
            match = re.fullmatch(r"\$\{([^}]+)\}", resolved)
            if not match or match.group(1) not in properties:
                break
            resolved = properties[match.group(1)]
        resolved_levels.append((name, resolved))
    levels = resolved_levels
    java8 = [(k, v) for k, v in levels if v in JAVA8_VALUES]
    other = [(k, v) for k, v in levels if v and v not in JAVA8_VALUES]
    if java8 and other:
        java_status = "pending"
        java_evidence = (
            "Conflicting explicit Java levels need manual review: "
            + "; ".join(f"{k}={v}" for k, v in java8 + other)
        )
        java_level = ",".join(sorted({v for _, v in java8 + other}))
    elif java8:
        java_status, java_evidence = "pass", "; ".join(f"{k}={v}" for k, v in java8)
        java_level = ",".join(sorted({v for _, v in java8}))
    elif other:
        java_status, java_evidence = "fail", "Explicit Java level found: " + "; ".join(f"{k}={v}" for k, v in other)
        java_level = ",".join(sorted({v for _, v in other}))
    else:
        java_status, java_evidence, java_level = "pending", "No explicit Java 8 setting found; inspect inherited/profile/toolchain settings.", ""
    return poms, declares_modules, module_count, java_level, java_status, java_evidence


def test_totals(project: Path) -> dict[str, int] | None:
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    reports = list(project.rglob("target/surefire-reports/TEST-*.xml"))
    if not reports:
        return None
    for report in reports:
        try:
            root = ET.parse(report).getroot()
            suites = [root] if root.tag.split("}")[-1] == "testsuite" else [x for x in root.iter() if x.tag.split("}")[-1] == "testsuite"]
            for suite in suites:
                for key in totals:
                    totals[key] += int(float(suite.attrib.get(key, "0")))
        except (ET.ParseError, OSError, ValueError):
            continue
    return totals


def content_fingerprints(project: Path, roots: tuple[str, ...] = ("src/main", "src/test")) -> dict[str, str]:
    result = {}
    for name in roots:
        root = project / name
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.is_file() and not any(x in IGNORE_DIRS for x in path.parts):
                result[path.relative_to(project).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def copy_for_build(source: Path, destination: Path) -> None:
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns(*IGNORE_DIRS))


def run_maven(project: Path, timeout: int) -> tuple[int, str, float, dict[str, int] | None]:
    executable = shutil.which("mvn.cmd") or shutil.which("mvn")
    if not executable:
        raise RuntimeError("Maven was not found on PATH")
    command = [executable, "-B", "-ntp", "clean", "test"]
    rc, output, seconds = run(command, cwd=project, timeout=timeout)
    return rc, output, seconds, test_totals(project)


def freefix_pom(pom: Path) -> tuple[int, str]:
    """Change only explicit Java 8 compiler properties/configuration to 17."""
    try:
        text = pom.read_text(encoding="utf-8")
    except OSError as exc:
        return 0, f"Could not read POM: {exc}"
    comments: list[str] = []

    def stash_comment(match: re.Match[str]) -> str:
        token = f"__CODEX_XML_COMMENT_{len(comments)}__"
        comments.append(match.group(0))
        return token

    text = XML_COMMENT.sub(stash_comment, text)
    replacements = 0

    def replace_tags(block: str, tags: set[str]) -> tuple[str, int]:
        changed = 0
        for tag in sorted(tags, key=len, reverse=True):
            pattern = re.compile(
                rf"(<{re.escape(tag)}\b[^>]*>\s*)(?:1\.8\.0|1\.8|8)(\s*</{re.escape(tag)}>)",
                re.I,
            )
            block, count = pattern.subn(lambda m: m.group(1) + "17" + m.group(2), block)
            changed += count
        return block, changed

    # Version properties are safe to update wherever they are declared.
    text, replacements = replace_tags(text, JAVA_PROPERTY_NAMES)

    # Generic <source>/<target> tags are edited only inside Maven compiler
    # plugin declarations, never in unrelated plugin configuration.
    plugin_pattern = re.compile(r"<plugin\b[^>]*>.*?</plugin\s*>", re.I | re.S)

    def update_compiler_plugin(match: re.Match[str]) -> str:
        nonlocal replacements
        block = match.group(0)
        if not re.search(r"<artifactId\s*>\s*maven-compiler-plugin\s*</artifactId\s*>", block, re.I):
            return block
        updated, count = replace_tags(block, JAVA_CONFIG_NAMES)
        replacements += count
        return updated

    text = plugin_pattern.sub(update_compiler_plugin, text)
    if replacements == 0:
        return 0, "No explicit Java 8 compiler setting could be changed safely."
    for index, comment in enumerate(comments):
        text = text.replace(f"__CODEX_XML_COMMENT_{index}__", comment)
    try:
        pom.write_text(text, encoding="utf-8")
    except OSError as exc:
        return 0, f"Could not write disposable POM: {exc}"
    return replacements, f"Changed {replacements} explicit Java 8 compiler setting(s) to 17."


def scan_external_services(project: Path, repo: str, commit: str, scan_id: str) -> list[dict[str, str]]:
    groups: dict[str, dict[str, object]] = {}
    for root_name in SCAN_ROOTS:
        root = project / root_name
        files = [root] if root.is_file() else list(root.rglob("*")) if root.is_dir() else []
        for path in files:
            if not path.is_file() or path.suffix.lower() not in SCAN_EXTENSIONS:
                continue
            if any(part in IGNORE_DIRS for part in path.parts):
                continue
            try:
                if path.stat().st_size > 1_000_000:
                    continue
                lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                stripped = line.lstrip()
                if stripped.startswith(("//", "/*", "*", "<!--", "#")):
                    continue
                for category, pattern in SERVICE_PATTERNS.items():
                    if category == "http_api" and path.name.casefold() == "pom.xml":
                        # POM namespace, license, SCM, and artifact URLs do
                        # not show that a build/test needs a runtime HTTP API.
                        continue
                    match = pattern.search(line)
                    if not match:
                        continue
                    relative = path.relative_to(project).as_posix()
                    group = groups.setdefault(category, {"count": 0, "samples": []})
                    group["count"] = int(group["count"]) + 1
                    samples = group["samples"]
                    if len(samples) < 3:
                        samples.append((relative, number, redact(match.group(0))[:100], redact(line.strip())[:200]))
    findings: list[dict[str, str]] = []
    for category, group in sorted(groups.items()):
        samples = group["samples"]
        references = [f"{file}:{line}; match={signal}" for file, line, signal, _ in samples]
        findings.append({
            "repo": repo, "base_commit": commit, "scan_id": scan_id,
            "service_category": category,
            "service_name": f"Static indicator category: {category} ({group['count']} matches)",
            "evidence_file": samples[0][0], "source_file": samples[0][0],
            "line_number": ";".join(str(sample[1]) for sample in samples),
            "signal": "; ".join(sorted({sample[2] for sample in samples})),
            "evidence_excerpt": "\n---\n".join(sample[3] for sample in samples),
            "evidence_reference": " | ".join(references),
            "usage_description": f"Static scan found {group['count']} matching line(s); examples are listed. Reviewer determines whether standard build/test paths require the service.",
            "test_dependency_status": "pending", "credentials_required": "pending",
            "local_mock_possible": "pending", "experiment_impact": "pending manual review",
            "recommended_action": "Review these examples and record one category-level decision for the candidate.",
            "review_status": "pending", "external_review_status": "pending",
            "review_notes": "Static indicators are review leads, not proof of a runtime dependency.",
        })
    if not findings:
        findings.append({
            "repo": repo, "base_commit": commit, "scan_id": scan_id,
            "service_category": "none_detected", "service_name": "No static indicator matched",
            "evidence_file": "", "source_file": "",
            "line_number": "", "signal": "No configured static indicator matched.",
            "evidence_excerpt": "", "evidence_reference": "Static scan found no configured pattern.",
            "usage_description": "Absence of a static match does not establish runtime independence.",
            "test_dependency_status": "pending", "credentials_required": "pending",
            "local_mock_possible": "pending", "experiment_impact": "pending manual review",
            "recommended_action": "Manually confirm build and test behavior, configuration, and required services.",
            "review_status": "pending",
            "external_review_status": "pending",
            "review_notes": "No static match is not proof of independence; manually confirm the standard test/build path.",
        })
    return findings


def check_environment() -> str:
    rc, java, _ = run(["java", "-version"], timeout=20)
    if rc or not re.search(r'version\s+"(?:1\.)?17(?:[.+\-" ])', java):
        raise RuntimeError("The active java executable is not JDK 17.")
    maven = shutil.which("mvn.cmd") or shutil.which("mvn")
    if not maven:
        raise RuntimeError("Maven was not found on PATH.")
    rc, output, _ = run([maven, "-version"], timeout=20)
    if rc or not re.search(r"Java version:\s*(?:1\.)?17(?:[.,+\-\s]|$)", output, re.I):
        raise RuntimeError("Maven is not running under JDK 17: " + output[-1000:])
    if not re.search(r"Apache Maven\s+3\.", output):
        raise RuntimeError("Could not confirm Maven 3.x: " + output[-1000:])
    return output.strip()


def process_candidate(row: dict[str, str], repos_dir: Path, artifacts_dir: Path, timeout: int, scan_id: str):
    result = dict(row)
    result.update({field: "" for field in OUTPUT_COLUMNS})
    repo = (row.get("repo") or "").strip()
    commit = (row.get("base_commit") or "").strip().lower()
    result.update({"repo": repo, "base_commit": commit, "evidence_run_id": scan_id,
                   "validation_status": "pending", "free_fix_status": "pending",
                   "free_fix_classification": "inconclusive", "external_services_review": "pending",
                   "person1_pilot_status": "not_run", "final_selection": "not_selected"})
    project, actual_commit, url = ensure_checkout(row, repos_dir)
    result["persistent_repo_path"] = str(project)
    result["validated_commit"] = actual_commit
    result["repo_url"] = url
    result["git_clean_status"] = "pass"
    result["git_status_summary"] = "Clean working tree at exact pinned commit."

    poms, declares_modules, module_count, java_level, java_status, java_evidence = pom_details(project)
    result.update({"observed_pom_count": str(len(poms)),
                   "root_declares_modules": str(declares_modules).lower(),
                   "module_count": str(module_count), "original_java_level": java_level,
                   "java8_status": java_status, "java8_evidence": java_evidence})

    findings = scan_external_services(project, repo, commit, scan_id)
    result["external_service_indicators"] = ";".join(sorted({f["service_category"] for f in findings if f["service_category"] != "none_detected"})) or "none_detected"

    artifact_dir = artifacts_dir / safe_name(repo) / commit[:12] / scan_id
    result["external_service_evidence_file"] = ""
    try:
        with tempfile.TemporaryDirectory(prefix="baseline_copy_") as temp:
            baseline = Path(temp) / "project"
            copy_for_build(project, baseline)
            before = content_fingerprints(baseline)
            before_tests = content_fingerprints(baseline, ("src/test",))
            rc, output, seconds, tests = run_maven(baseline, timeout)
            write_log(artifact_dir / "baseline.log", output)
            infrastructure_blocked = rc == -1 or bool(INFRA_FAILURE.search(output))
            result["jdk17_build_status"] = "pass" if rc == 0 else "pending" if infrastructure_blocked else "fail"
            result["jdk17_build_seconds"] = f"{seconds:.3f}"
            if tests is not None:
                result["actual_tests_run"] = str(tests["tests"])
                result["actual_test_failures"] = str(tests["failures"])
                result["actual_test_errors"] = str(tests["errors"])
                result["actual_tests_skipped"] = str(tests["skipped"])
                result["main_compile_status"] = "pass" if rc == 0 else "fail"
                result["test_compile_status"] = "pass" if rc == 0 else "fail"
            else:
                result["actual_tests_run"] = ""
                result["actual_test_failures"] = ""
                result["actual_test_errors"] = ""
                result["actual_tests_skipped"] = ""
                result["main_compile_status"] = "unknown"
                result["test_compile_status"] = "unknown"
            after = content_fingerprints(baseline)
            after_tests = content_fingerprints(baseline, ("src/test",))
            if before_tests == after_tests:
                result["baseline_test_integrity_status"] = "pass"
                result["baseline_test_integrity_notes"] = "Test source fingerprints unchanged by baseline build."
            else:
                result["baseline_test_integrity_status"] = "fail"
                result["baseline_test_integrity_notes"] = "Baseline build changed test source files in the disposable copy."
            if before != after:
                result["validation_error"] = "Baseline build modified Java source/test files; inspect log."

        expected_tests = int(row.get("num_test_cases") or 0)
        baseline_ok = (
            result.get("jdk17_build_status") == "pass" and tests is not None
            and tests["failures"] == 0 and tests["errors"] == 0
            and tests["tests"] - tests["skipped"] >= max(1, expected_tests)
            and float(result["jdk17_build_seconds"]) < 300
            and result.get("baseline_test_integrity_status") == "pass"
        )
        if len(poms) != 1 or module_count != 1:
            result["validation_status"] = "excluded"
            result["validation_error"] = (result.get("validation_error", "") + f" Required single-module Maven project; found POMs={len(poms)}, modules={module_count}.").strip()
        elif result.get("jdk17_build_status") == "fail" or (tests is not None and (tests["failures"] or tests["errors"])):
            result["validation_status"] = "excluded"
        elif baseline_ok and java_status == "pass":
            result["validation_status"] = "provisional_candidate"
        else:
            result["validation_status"] = "pending"

        # Free-fix is a distinct experiment on a fresh disposable copy.
        if len(poms) != 1:
            result["free_fix_error"] = f"Expected exactly one POM; found {len(poms)}."
        else:
            with tempfile.TemporaryDirectory(prefix="freefix_copy_") as temp:
                freefix = Path(temp) / "project"
                copy_for_build(project, freefix)
                original_hashes = content_fingerprints(freefix)
                ff_pom = freefix / poms[0].relative_to(project)
                changed, message = freefix_pom(ff_pom)
                if not changed:
                    result["free_fix_error"] = message
                else:
                    diff_rc, diff, _ = run(["git", "diff", "--no-index", "--", str(project / "pom.xml"), str(ff_pom)], timeout=30)
                    # git diff --no-index uses 1 when differences are present.
                    write_log(artifact_dir / "freefix.patch", diff if diff else message)
                    result["free_fix_artifact_dir"] = str(artifact_dir.resolve())
                    rc, output, seconds, ff_tests = run_maven(freefix, timeout)
                    write_log(artifact_dir / "freefix.log", output)
                    result["free_fix_seconds"] = f"{seconds:.3f}"
                    if ff_tests is not None:
                        for col, key in (("free_fix_tests", "tests"), ("free_fix_failures", "failures"), ("free_fix_errors", "errors"), ("free_fix_skipped", "skipped")):
                            result[col] = str(ff_tests[key])
                    source_intact = original_hashes == content_fingerprints(freefix)
                    if not source_intact:
                        result["free_fix_error"] = "Free-fix build changed Java sources/tests; result is inconclusive."
                    elif rc == 0 and ff_tests is not None and ff_tests["failures"] == 0 and ff_tests["errors"] == 0 and ff_tests["tests"] - ff_tests["skipped"] >= max(1, expected_tests):
                        result["free_fix_status"] = "pass"
                        result["free_fix_classification"] = "too_easy"
                    elif rc == -1 or INFRA_FAILURE.search(output):
                        result["free_fix_status"] = "fail"
                        result["free_fix_classification"] = "infrastructure_blocked"
                        result["free_fix_error"] = "Maven free-fix run was blocked by timeout or dependency/network infrastructure. See freefix.log."
                    elif rc > 0 and ff_tests is not None:
                        result["free_fix_status"] = "fail"
                        result["free_fix_classification"] = "not_too_easy"
                        result["free_fix_error"] = f"Maven exit={rc}; tests={ff_tests['tests']}, failures={ff_tests['failures']}, errors={ff_tests['errors']}, skipped={ff_tests['skipped']}. See freefix.log."
                    else:
                        result["free_fix_error"] = "Free-fix build timed out or produced no parseable Surefire reports; inconclusive."
        result["free_fix_artifact_dir"] = str(artifact_dir.resolve())
    except (OSError, RuntimeError, TimeoutError, ValueError, shutil.Error) as exc:
        result["validation_error"] = str(exc)
        result["git_clean_status"] = "pending"
        result["validation_status"] = "pending"

    # A passing compiler-only trial is a "too easy" signal only after the
    # unchanged Java 17 baseline and Java 8 starting point are verified.
    if result.get("free_fix_status") == "pass" and result.get("validation_status") != "provisional_candidate":
        result["free_fix_classification"] = "inconclusive"

    return result, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="screen.py output CSV")
    parser.add_argument("--output", type=Path, default=Path("data/experiment_candidates.csv"))
    parser.add_argument("--repos-dir", type=Path, default=Path("experiments/candidate_repos"))
    parser.add_argument("--artifacts-dir", type=Path, default=Path("screening/screening_artifacts"))
    parser.add_argument("--external-findings", type=Path, default=Path("data/external_service_scan_findings.csv"))
    parser.add_argument("--external-review-worklist", type=Path, default=Path("data/external_service_review_worklist.csv"))
    parser.add_argument("--existing-external-review", type=Path, default=Path("data/external_service_review.csv"))
    parser.add_argument("--no-existing-external-review", action="store_true",
                        help="Start a new review worklist without importing the previous review CSV")
    parser.add_argument("--environment-output", type=Path, default=Path("data/screening_environment.txt"))
    parser.add_argument("--timeout", type=int, default=600, help="Per Maven build timeout in seconds")
    parser.add_argument("--include-manual", action="store_true", help="Also process rows whose screen recommendation is manual review")
    parser.add_argument(
        "--manual-only",
        action="store_true",
        help="Process only rows marked manual_review_incomplete_screen; skip automatic-pass rows",
    )
    parser.add_argument("--repo", action="append", help="Limit to this repository identifier; may be repeated")
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    if not args.input.is_file():
        print(f"Input CSV not found: {args.input}", file=sys.stderr)
        return 2
    try:
        _, rows = read_csv(args.input)
        if not rows:
            raise ValueError("Input CSV contains no rows")
        environment = check_environment()
        scan_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        existing_rows: list[dict[str, str]] = []
        if args.output.exists():
            _, existing_rows = read_csv(args.output)
        by_key = {(r.get("repo", "").casefold(), r.get("base_commit", "").casefold()): r for r in existing_rows}
        findings: list[dict[str, str]] = []
        if args.manual_only:
            eligible = [
                r for r in rows
                if r.get("screening_recommendation") == "manual_review_incomplete_screen"
            ]
        else:
            eligible = [
                r for r in rows
                if r.get("screening_recommendation", "").startswith("passes")
                or (
                    args.include_manual
                    and r.get("screening_recommendation") == "manual_review_incomplete_screen"
                )
            ]
        if args.repo:
            requested = {name.strip().casefold() for name in args.repo}
            eligible = [r for r in eligible if (r.get("repo") or "").strip().casefold() in requested]
            found = {(r.get("repo") or "").strip().casefold() for r in eligible}
            missing = requested - found
            if missing:
                raise ValueError("Requested repository is missing or not eligible for this run: " + ", ".join(sorted(missing)))
        for index, row in enumerate(eligible, 1):
            repo = row.get("repo", "")
            print(f"[{index}/{len(eligible)}] Completing evidence: {repo}", flush=True)
            try:
                result, candidate_findings = process_candidate(row, args.repos_dir, args.artifacts_dir, args.timeout, scan_id)
                result["external_service_evidence_file"] = str(args.external_findings.resolve())
                key = (repo.casefold(), row.get("base_commit", "").casefold())
                merged = dict(by_key.get(key, {}))
                merged.update({k: v for k, v in result.items() if v is not None})
                by_key[key] = merged
                findings.extend(candidate_findings)
            except Exception as exc:
                print(f"  Evidence incomplete: {redact(str(exc))}", flush=True)
                result = dict(row)
                result.update({"evidence_run_id": scan_id, "validation_status": "pending", "git_clean_status": "pending", "free_fix_status": "pending", "free_fix_classification": "inconclusive", "external_services_review": "pending", "validation_error": redact(str(exc))})
                result["external_service_evidence_file"] = str(args.external_findings.resolve())
                key = (repo.casefold(), row.get("base_commit", "").casefold())
                merged = dict(by_key.get(key, {})); merged.update(result); by_key[key] = merged
        output_rows = list(by_key.values())
        fields = list(dict.fromkeys([*(rows[0].keys()), *OUTPUT_COLUMNS]))
        write_csv(args.output, output_rows, fields)
        finding_fields = ["repo", "base_commit", "scan_id", "service_category", "service_name", "evidence_file", "source_file", "line_number", "signal", "evidence_excerpt", "evidence_reference", "usage_description", "test_dependency_status", "credentials_required", "local_mock_possible", "experiment_impact", "recommended_action", "review_status", "external_review_status", "review_notes"]
        prior_findings = []
        if args.external_findings.exists():
            _, prior_findings = read_csv(args.external_findings)
        # Preserve prior scan rows. A new scan is a new auditable record.
        write_csv(args.external_findings, prior_findings + findings, finding_fields)
        # Directly consumable by finalize_dataset.py after a human reviewer
        # has resolved every pending row. Existing reviewed findings are kept.
        prior_review_rows: list[dict[str, str]] = []
        if args.external_review_worklist.exists():
            _, prior_review_rows = read_csv(args.external_review_worklist)
        reviewed_rows: list[dict[str, str]] = []
        if not args.no_existing_external_review and args.existing_external_review.exists():
            _, all_reviewed_rows = read_csv(args.existing_external_review)
            current_commits = {
                (r.get("repo", "").casefold(), r.get("base_commit", "").casefold())
                for r in eligible
            }
            reviewed_rows = [
                r for r in all_reviewed_rows
                if (r.get("repo", "").casefold(), r.get("base_commit", "").casefold()) in current_commits
            ]

        def service_key(value: str) -> str:
            key = re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")
            aliases = {
                "none_identified": "none_detected",
                "no_external_service_indicators_identified": "none_detected",
                "remote_http_services": "http_api",
                "http": "http_api",
                "cloud_services": "cloud_or_messaging",
                "messaging": "cloud_or_messaging",
                "docker_or_containers": "containers",
                "credentials_or_environment": "credentials_or_environment",
            }
            return aliases.get(key, key)

        prior_coverage = reviewed_rows + prior_review_rows
        coverage: dict[tuple[str, str, str], list[str]] = {}
        for item in prior_coverage:
            key = (
                item.get("repo", "").casefold(),
                item.get("base_commit", "").casefold(),
                service_key(item.get("service_category", "")),
            )
            coverage.setdefault(key, []).append(
                (item.get("review_status") or item.get("external_review_status") or "pending").casefold()
            )
        actionable_findings = []
        for finding in findings:
            key = (
                finding.get("repo", "").casefold(),
                finding.get("base_commit", "").casefold(),
                service_key(finding.get("service_category", "")),
            )
            # A same-commit completed human review already covers this signal.
            # Keep new/uncovered categories pending for focused follow-up.
            if key[2] == "none_detected":
                all_existing = [
                    status for (repo_key, commit_key, _), statuses in coverage.items()
                    if repo_key == key[0] and commit_key == key[1]
                    for status in statuses
                ]
                if all_existing and all(status == "pass" for status in all_existing):
                    continue
            elif coverage.get(key) and all(status == "pass" for status in coverage[key]):
                continue
            actionable_findings.append(finding)
        worklist_rows = reviewed_rows + prior_review_rows + actionable_findings
        unique_worklist: list[dict[str, str]] = []
        seen_review_items = set()
        for item in worklist_rows:
            item_key = (
                item.get("repo", "").casefold(),
                item.get("base_commit", "").casefold(),
                item.get("scan_id", "") or item.get("service_category", ""),
                item.get("service_name", ""),
                item.get("evidence_file", "") or item.get("evidence_reference", ""),
            )
            if item_key not in seen_review_items:
                seen_review_items.add(item_key)
                unique_worklist.append(item)
        review_fields = ["repo", "base_commit", "service_category", "service_name",
                         "evidence_file", "evidence_reference", "usage_description",
                         "test_dependency_status", "credentials_required",
                         "local_mock_possible", "experiment_impact",
                         "recommended_action", "review_status", "review_notes",
                         "scan_id", "source_file", "line_number", "signal",
                         "evidence_excerpt"]
        write_csv(args.external_review_worklist, unique_worklist, review_fields)
        env_path = args.environment_output
        write_log(env_path, f"Evidence run: {scan_id}\nPython: {sys.version}\nOS: {sys.platform}\nMaven/JDK: {environment}\nGOOGLE_API_KEY configured: not checked by this screening stage.\n")
        print(f"Candidate evidence: {args.output.resolve()}")
        print(f"External-service findings (manual review pending): {args.external_findings.resolve()}")
        print(f"Review worklist (edit statuses/notes, then pass to finalizer): {args.external_review_worklist.resolve()}")
        print(f"Environment record: {env_path.resolve()}")
        print("Next: complete/confirm data/external_service_review.csv, then run screening.finalize_dataset.")
        return 0
    except (OSError, csv.Error, RuntimeError, ValueError) as exc:
        print(f"Evidence completion stopped: {redact(str(exc))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
