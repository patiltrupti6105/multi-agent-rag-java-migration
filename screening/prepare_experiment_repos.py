
from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path


OUTPUT_COLUMNS = [
    "validation_status",
    "validated_commit",
    "observed_pom_count",
    "root_declares_modules",
    "module_count",
    "original_java_level",
    "jdk17_build_status",
    "jdk17_build_seconds",
    "actual_tests_run",
    "actual_test_failures",
    "actual_test_errors",
    "actual_tests_skipped",
    "main_compile_status",
    "test_compile_status",
    "external_services_review",
    "external_service_indicators",
    "persistent_repo_path",
    "free_fix_status",
    "person1_pilot_status",
    "final_selection",
    "validation_error",
]

JAVA_PROPERTIES = (
    "maven.compiler.release",
    "maven.compiler.source",
    "maven.compiler.target",
    "java.version",
    "jdk.version",
)

EXTERNAL_PATTERNS = {
    "database": re.compile(
        r"postgresql|mysql|mariadb|mongodb|jdbc:|"
        r"spring-boot-starter-data|hibernate|redis|h2database",
        re.I,
    ),
    "docker_or_containers": re.compile(
        r"testcontainers|docker-compose|dockerfile|org\.testcontainers",
        re.I,
    ),
    "remote_http_services": re.compile(
        r"https?://|RestTemplate|WebClient|HttpClient|"
        r"OkHttpClient|URLConnection",
        re.I,
    ),
    "credentials_or_environment": re.compile(
        r"API_KEY|ACCESS_TOKEN|PASSWORD|SECRET|"
        r"System\.getenv|System\.getProperty",
        re.I,
    ),
}


def run(command, cwd=None, timeout=300):
    """Run commands, including Windows .cmd/.bat programs."""
    started = time.perf_counter()

    executable = shutil.which(str(command[0])) or str(command[0])
    command = [executable, *map(str, command[1:])]

    is_batch = (
        os.name == "nt"
        and Path(executable).suffix.lower() in {".cmd", ".bat"}
    )

    prepared = subprocess.list2cmdline(command) if is_batch else command

    process = subprocess.Popen(
        prepared,
        cwd=str(cwd) if cwd else None,
        shell=is_batch,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )

    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
        raise TimeoutError(
            f"Command exceeded {timeout}s:\n{output[-4000:]}"
        )

    return (
        process.returncode,
        output or "",
        time.perf_counter() - started,
    )


def repository_url(repo):
    repo = repo.strip()
    if repo.startswith(("https://", "http://", "git@")):
        return repo

    if not re.fullmatch(r"[^/\s]+/[^/\s]+", repo):
        raise ValueError(f"Invalid repository identifier: {repo}")

    return f"https://github.com/{repo}.git"


def safe_name(repo):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", repo)


def local_tag(tag):
    return tag.rsplit("}", 1)[-1]


def inspect_pom(pom):
    try:
        root = ET.parse(pom).getroot()
    except (ET.ParseError, OSError):
        return False, 0, ""

    modules = []
    properties = {}

    for child in root:
        name = local_tag(child.tag)

        if name == "modules":
            modules = [
                (item.text or "").strip()
                for item in child
                if local_tag(item.tag) == "module"
            ]

        if name == "properties":
            for item in child:
                properties[local_tag(item.tag)] = (
                    item.text or ""
                ).strip()

    java_level = ""
    for key in JAVA_PROPERTIES:
        if properties.get(key):
            java_level = properties[key]
            break

    return bool(modules), len(modules), java_level


def inspect_project(repo_dir):
    poms = [
        p for p in repo_dir.rglob("pom.xml")
        if ".git" not in p.parts and "target" not in p.parts
    ]

    root_pom = repo_dir / "pom.xml"

    declares_modules = False
    declared_modules = 0
    java_level = ""

    if root_pom.exists():
        declares_modules, declared_modules, java_level = (
            inspect_pom(root_pom)
        )

    module_count = max(
        len(poms),
        declared_modules + 1 if declares_modules else 1,
    )

    return {
        "pom_count": len(poms),
        "declares_modules": declares_modules,
        "module_count": module_count,
        "java_level": java_level,
    }


def actual_test_results(repo_dir):
    totals = {
        "tests": 0,
        "failures": 0,
        "errors": 0,
        "skipped": 0,
    }

    reports = list(
        repo_dir.glob("**/target/surefire-reports/TEST-*.xml")
    )

    for report in reports:
        try:
            root = ET.parse(report).getroot()
            suites = (
                [root]
                if local_tag(root.tag) == "testsuite"
                else list(root)
            )

            for suite in suites:
                if local_tag(suite.tag) != "testsuite":
                    continue

                for key in totals:
                    try:
                        totals[key] += int(
                            float(suite.attrib.get(key, "0"))
                        )
                    except ValueError:
                        pass

        except (ET.ParseError, OSError):
            continue

    return totals


def compile_results(output, build_ok):
    text = output.lower()

    main_seen = bool(re.search(
        r"compiler:[^\n]*:compile\b",
        text,
    ))
    test_seen = bool(re.search(
        r"compiler:[^\n]*:testcompile\b",
        text,
    ))

    main_failed = bool(re.search(
        r"maven-compiler-plugin.*:compile\b.*"
        r"compilation failure|"
        r"compilation error",
        text,
        re.S,
    ))

    test_failed = bool(re.search(
        r"maven-compiler-plugin.*:testcompile\b.*"
        r"compilation failure|"
        r"test compilation failure",
        text,
        re.S,
    ))

    if main_failed:
        main_status = "fail"
    elif build_ok or test_seen:
        main_status = "pass"
    elif main_seen:
        main_status = "unknown"
    else:
        main_status = "unknown"

    if test_failed:
        test_status = "fail"
    elif test_seen or build_ok:
        test_status = "pass"
    else:
        test_status = "unknown"

    return main_status, test_status


def inspect_external_services(repo_dir):
    found = set()

    roots = [
        repo_dir / "pom.xml",
        repo_dir / "src" / "test",
        repo_dir / "src" / "main" / "resources",
    ]

    extensions = {
        ".xml", ".java", ".properties",
        ".yml", ".yaml", ".json", ".conf",
    }

    for item in roots:
        if item.is_file():
            files = [item]
        elif item.exists():
            files = list(item.rglob("*"))
        else:
            continue

        for path in files:
            if not path.is_file() or path.suffix.lower() not in extensions:
                continue

            try:
                if path.stat().st_size > 1_000_000:
                    continue
                content = path.read_text(
                    encoding="utf-8",
                    errors="ignore",
                )
            except OSError:
                continue

            for label, pattern in EXTERNAL_PATTERNS.items():
                if pattern.search(content):
                    found.add(label)

    indicators = ";".join(sorted(found))

    if not indicators:
        indicators = "no_obvious_indicator_found"

    # Even no matches is not proof of independence.
    return "manual_review_required", indicators


def validate_candidate(row, repos_dir, timeout):
    result = dict(row)

    for column in OUTPUT_COLUMNS:
        result.setdefault(column, "")

    repo = row["repo"].strip()
    commit = row["base_commit"].strip()

    result["validation_status"] = "failed"
    result["free_fix_status"] = "not_run"
    result["person1_pilot_status"] = "not_run"
    result["final_selection"] = "not_selected"

    if not re.fullmatch(r"[0-9a-fA-F]{7,64}", commit):
        result["validation_error"] = "Invalid base_commit"
        return result

    destination = repos_dir / safe_name(repo)

    if destination.exists():
        shutil.rmtree(destination)

    try:
        repos_dir.mkdir(parents=True, exist_ok=True)

        print(f"\nValidating {repo}", flush=True)

        # Clone repository.
        rc, output, _ = run(
            ["git", "clone", "--quiet", repository_url(repo),
             str(destination)],
            timeout=timeout,
        )

        if rc != 0:
            raise RuntimeError("Clone failed:\n" + output[-3000:])

        # Checkout exact dataset commit.
        rc, output, _ = run(
            ["git", "-C", str(destination),
             "checkout", "--quiet", "--detach", commit],
            timeout=timeout,
        )

        if rc != 0:
            raise RuntimeError("Checkout failed:\n" + output[-3000:])

        # Verify actual HEAD.
        rc, output, _ = run(
            ["git", "-C", str(destination), "rev-parse", "HEAD"],
            timeout=30,
        )

        actual_commit = output.strip()

        if rc != 0 or actual_commit.lower() != commit.lower():
            raise RuntimeError(
                f"Commit mismatch: expected {commit}, got {actual_commit}"
            )

        result["validated_commit"] = actual_commit

        # Inspect Maven structure.
        info = inspect_project(destination)

        result["observed_pom_count"] = str(info["pom_count"])
        result["root_declares_modules"] = str(
            info["declares_modules"]
        ).lower()
        result["module_count"] = str(info["module_count"])
        result["original_java_level"] = info["java_level"]

        # Run unchanged project under JDK 17.
        rc, output, seconds = run(
            ["mvn", "-B", "-ntp", "clean", "test"],
            cwd=destination,
            timeout=timeout,
        )

        tests = actual_test_results(destination)
        main_compile, test_compile = compile_results(
            output, rc == 0
        )

        result["jdk17_build_status"] = (
            "pass" if rc == 0 else "fail"
        )
        result["jdk17_build_seconds"] = f"{seconds:.3f}"

        result["actual_tests_run"] = str(tests["tests"])
        result["actual_test_failures"] = str(tests["failures"])
        result["actual_test_errors"] = str(tests["errors"])
        result["actual_tests_skipped"] = str(tests["skipped"])

        result["main_compile_status"] = main_compile
        result["test_compile_status"] = test_compile

        ext_status, ext_indicators = inspect_external_services(
            destination
        )
        result["external_services_review"] = ext_status
        result["external_service_indicators"] = ext_indicators

        result["persistent_repo_path"] = str(destination.resolve())

        recorded_tests = int(row.get("num_test_cases") or 0)

        checks = {
            "one_pom": info["pom_count"] == 1,
            "one_module": info["module_count"] == 1,
            "metadata_tests_at_least_10": recorded_tests >= 10,
            "actual_tests_at_least_10": tests["tests"] >= 10,
            "build_passes": rc == 0,
            "zero_test_failures": tests["failures"] == 0,
            "zero_test_errors": tests["errors"] == 0,
            "build_under_300_seconds": seconds < 300,
        }

        failed = [
            name for name, passed in checks.items()
            if not passed
        ]

        if not failed:
            result["validation_status"] = "provisional_candidate"
            result["validation_error"] = ""
        else:
            result["validation_status"] = "rejected_or_review"
            result["validation_error"] = (
                "Criteria not met: " + ";".join(failed)
            )

        print(
            f"  Build: {result['jdk17_build_status']}; "
            f"tests: {tests['tests']}; "
            f"time: {seconds:.1f}s; "
            f"status: {result['validation_status']}",
            flush=True,
        )

    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        result["validation_error"] = str(exc)

        if destination.exists():
            result["persistent_repo_path"] = str(destination.resolve())

    return result


def save_results(path, rows, original_headers):
    path.parent.mkdir(parents=True, exist_ok=True)

    headers = list(dict.fromkeys(
        original_headers + OUTPUT_COLUMNS
    ))

    with path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=headers,
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/experiment_candidates.csv"),
    )
    parser.add_argument(
        "--repos-dir",
        type=Path,
        default=Path("experiments/candidate_repos"),
    )
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument(
        "--include-manual",
        action="store_true",
        help="Also process rows marked manual_review_incomplete_screen",
    )

    args = parser.parse_args()

    if not args.input.exists():
        print(f"CSV not found: {args.input}", file=sys.stderr)
        return 2

    with args.input.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames or []
        rows = list(reader)

    # Tolerate a pasted/exported header named .repo.
    if ".repo" in headers and "repo" not in headers:
        headers[headers.index(".repo")] = "repo"
        for row in rows:
            row["repo"] = row.pop(".repo", "")

    required = {
        "repo", "base_commit", "screening_recommendation"
    }

    if not required.issubset(headers):
        print(
            f"CSV needs these columns: {sorted(required)}",
            file=sys.stderr,
        )
        return 2

    candidates = []

    for row in rows:
        recommendation = row.get(
            "screening_recommendation", ""
        ).strip()

        if recommendation.startswith("passes"):
            candidates.append(row)
        elif (
            args.include_manual
            and recommendation == "manual_review_incomplete_screen"
        ):
            candidates.append(row)

    if not candidates:
        print("No eligible rows found in the input CSV.")
        return 1

    # Verify JDK and Maven runtime.
    rc, java_output, _ = run(["java", "-version"], timeout=20)

    if rc != 0 or not re.search(
        r'version\s+"(?:1\.)?17(?:[.+\-" ])',
        java_output,
    ):
        print("Select JDK 17 before running this script.")
        print(java_output)
        return 2

    rc, maven_output, _ = run(["mvn", "-version"], timeout=20)

    if rc != 0 or not re.search(
        r"Java version:\s*(?:1\.)?17(?:[.,+\-\s]|$)",
        maven_output,
        re.I,
    ):
        print("Maven must run under JDK 17.")
        print(maven_output)
        return 2

    print(f"Original rows: {len(rows)}")
    print(f"Candidates to revalidate: {len(candidates)}")

    results = []

    for index, row in enumerate(candidates, start=1):
        print(f"\n[{index}/{len(candidates)}]")

        result = validate_candidate(
            row,
            args.repos_dir,
            args.timeout,
        )

        results.append(result)

        # Checkpoint after every repository.
        save_results(args.output, results, headers)

    provisional = sum(
        r["validation_status"] == "provisional_candidate"
        for r in results
    )

    print("\n========== COMPLETE ==========")
    print(f"Revalidated: {len(results)}")
    print(f"Provisional candidates: {provisional}")
    print(f"CSV: {args.output.resolve()}")
    print(f"Repository copies: {args.repos_dir.resolve()}")
    print("External service review is still required.")
    print("Final/practice splits have NOT been assigned.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
