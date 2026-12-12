#!/usr/bin/env python3
"""
Run DQM (Data Quality Measures) conformance tests.

Leverages the benchmarking runner infrastructure to execute all 2025 QI Core
measures and verify their accuracy against official test cases.
"""

import argparse
import json
import os
import sys
import time
import warnings
from pathlib import Path

# Ensure we can import fhir4ds and benchmarking
sys.path.insert(0, os.getcwd())
sys.path.insert(0, str(Path(__file__).parent))
from conformance_log import log_run  # noqa: E402

from fhir4ds.dqm.tests.conformance.cli import _discover_measures  # noqa: E402
from fhir4ds.dqm.tests.conformance.config import (  # noqa: E402
    CANONICAL_SUITES,
    SKIP_ON_FAILURE,
    SUITE_QI_CORE_2025,
    normalize_suite,
)
from fhir4ds.dqm.tests.conformance.content_digest import (  # noqa: E402
    measure_content,
    suite_content,
)
from fhir4ds.dqm.tests.conformance.database import BenchmarkDatabase  # noqa: E402
from fhir4ds.dqm.tests.conformance.error_reporting import (  # noqa: E402
    format_measure_error,
    safe_unscope_resources,
)
from fhir4ds.dqm.tests.conformance.loader import load_test_suite  # noqa: E402
from fhir4ds.dqm.tests.conformance.runner import run_measure  # noqa: E402

# One report per content suite. The qi-core-2025 path is unchanged so existing
# CI artifacts and docs keep resolving; us-core-2025 gets its own file.
DEFAULT_REPORTS = {
    "qi-core-2025": Path("conformance/reports/dqm_report.json"),
    "us-core-2025": Path("conformance/reports/us_core_dqm_report.json"),
    "qi-core-2026": Path("conformance/reports/dqm_2026_report.json"),
}

# Human labels used in the conformance log / console output.
SUITE_LABELS = {
    "qi-core-2025": "DQM (QI-Core 2025)",
    "us-core-2025": "DQM (US-Core 2025)",
    "qi-core-2026": "DQM (QI-Core 2026)",
}

def _elapsed_ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000


def _time_phase(timings: dict, name: str, func):
    start = time.perf_counter()
    result = func()
    timings[name] = _elapsed_ms(start)
    return result


def _print_slowest(report: dict, timing_key: str, label: str, limit: int = 8) -> None:
    rows = []
    for measure_id, measure_report in report.items():
        if measure_id.startswith("_"):
            continue
        timings = measure_report.get("timings_ms", {})
        value = timings.get(timing_key, 0)
        if value:
            rows.append((value, measure_id))
    if not rows:
        return
    print(f"\nSlowest by {label}:")
    for value, measure_id in sorted(rows, reverse=True)[:limit]:
        print(f"  {measure_id}: {value / 1000:.2f}s")


def main():
    # Deeply-nested CQL libraries can exceed Python's default recursion
    # limit during AST translation. Scoped to execution and restored on exit
    # so in-process callers/tests never inherit an inflated recursion limit.
    saved_recursion_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(saved_recursion_limit, 8000))
    try:
        with warnings.catch_warnings():
            # Suppress UserWarnings (like unresolved CQL definition fallbacks)
            # during CLI execution without leaking filter state to importers.
            warnings.simplefilter("ignore", UserWarning)
            _run_main()
    finally:
        sys.setrecursionlimit(saved_recursion_limit)


def _run_main():
    parser = argparse.ArgumentParser(
        description="Run DQM (Data Quality Measures) conformance tests."
    )
    # QA-019: --audit flag lets CI exercise audit SQL emission so that
    # audit-mode bugs (e.g. QA-016) are caught by the release gate rather
    # than masked by a silent fallback. Default remains audit=False to
    # preserve the historical 47/47 baseline.
    parser.add_argument(
        "--audit",
        action="store_true",
        help=(
            "Enable audit-mode SQL emission. Audit failures are reported "
            "via the runner's verbose path; they do not fail the "
            "conformance suite because the runner has a documented silent "
            "fallback for measures whose FULL-audit SQL still fails to "
            "bind (see QA-016 for the remaining binder issues)."
        ),
    )
    parser.add_argument(
        "--suite",
        type=normalize_suite,
        choices=list(CANONICAL_SUITES),
        default=SUITE_QI_CORE_2025,
        metavar="{" + ",".join(CANONICAL_SUITES) + "}",
        help=(
            "Content suite to run: 'qi-core-2025' (ecqm-content-qicore-2025, "
            "default), 'us-core-2025' (dqm-content-cms-2025 CMS US Core "
            "measures) or 'qi-core-2026'. Legacy spellings '2025', 'cms2025', "
            "'2026' and the unversioned 'qi-core'/'us-core' are still accepted."
        ),
    )
    parser.add_argument(
        "--output",
        default=None,
        help=(
            "Report path. Defaults per suite: qi-core -> "
            "conformance/reports/dqm_report.json, us-core -> "
            "conformance/reports/us_core_dqm_report.json."
        ),
    )
    args = parser.parse_args()
    audit_enabled = bool(args.audit)

    suite = args.suite
    output_file = Path(args.output) if args.output else DEFAULT_REPORTS[suite]
    suite_start = time.perf_counter()
    suite_timings = {}

    if audit_enabled:
        print(">>> Audit-mode SQL emission ENABLED (POPULATION tier)")

    print(f">>> Discovering DQM measures (suite: {suite})...")
    configs = _time_phase(
        suite_timings,
        "measure_discovery_ms",
        lambda: _discover_measures(suite=suite),
    )

    # Filter out known bad measures
    configs = [c for c in configs if c.id not in SKIP_ON_FAILURE]

    if not configs:
        print("ERROR: No valid measures found.")
        sys.exit(1)

    print("Initializing database...")
    db = _time_phase(suite_timings, "database_init_ms", BenchmarkDatabase)
    if db.is_cpp:
        print(">>> C++ extension and Python fallback UDFs loaded successfully")
    else:
        print(">>> Python fallback UDFs loaded successfully (C++ extension NOT loaded)")

    print(f"Loading test data for {len(configs)} measures...")
    _time_phase(
        suite_timings,
        "test_data_load_ms",
        lambda: db.load_all_test_data(configs),
    )

    print("Loading valuesets...")
    all_vs_paths = []
    seen = set()
    for c in configs:
        for p in c.valueset_paths:
            if str(p) not in seen:
                seen.add(str(p))
                all_vs_paths.append(p)
    _time_phase(
        suite_timings,
        "valueset_load_ms",
        lambda: db.load_all_valuesets(all_vs_paths),
    )
    suite_timings["valueset_file_count"] = len(all_vs_paths)

    report = {}
    total_measures = len(configs)
    passed_measures = 0
    total_patients = 0
    library_cache = {}

    print(f"\nRunning {total_measures} measures...")

    for config in configs:
        print(f"  {config.id}: ", end="", flush=True)
        measure_wall_start = time.perf_counter()
        try:
            # Scope data to this measure
            scope_start = time.perf_counter()
            db.scope_to_measure(config.id)
            scope_ms = _elapsed_ms(scope_start)

            # Load test suite
            test_suite_start = time.perf_counter()
            test_suite = load_test_suite(config)
            test_suite_load_ms = _elapsed_ms(test_suite_start)

            # Run measure
            # QA-019: when --audit is passed, exercise the audit SQL path
            # so bugs surface. The conformance runner has a silent fallback
            # that masks audit failures (runner.py:201-213); the flag makes
            # those failures visible without breaking CI.
            result = run_measure(
                db.conn,
                config,
                test_suite,
                verbose=False,
                all_columns=False, # Only population definitions for conformance
                audit=audit_enabled,
                library_cache=library_cache,
            )

            accuracy = result.comparison.accuracy_pct if result.comparison else 0
            passed = (accuracy == 100.0)
            total_patients += result.patient_count

            test_obj = {
                "name": "Full Logic Accuracy",
                "result": {
                    "passed": passed
                }
            }
            if not passed:
                test_obj["result"]["error"] = f"Accuracy: {accuracy:.1f}%"
                print(f"FAILED ({accuracy:.1f}%)")
            else:
                passed_measures += 1
                print("PASSED")

            timings = dict(result.timings)
            timings["resource_scope_ms"] = scope_ms
            timings["test_suite_load_ms"] = test_suite_load_ms
            timings["measure_wall_ms"] = _elapsed_ms(measure_wall_start)
            report[config.id] = {
                "tests": [test_obj],
                "patient_count": result.patient_count,
                "accuracy_pct": accuracy,
                "sql_size_bytes": len(result.sql),
                "timings_ms": timings,
                # FHIR4-110: the output's own digest. Two runs of one tree share
                # ``digest_normalised``; a pair that differs only in ``digest_exact``
                # moved on order.
                "content": measure_content(result.results),
            }

        except Exception as e:
            err_info = format_measure_error(e)
            print(f"ERROR: {err_info['error']}")
            print(err_info["traceback"], file=sys.stderr, end="")
            result_entry = {
                "passed": False,
                "error": err_info["error"],
                "error_type": err_info["error_type"],
                "traceback": err_info["traceback"],
            }
            if err_info["error_chain"]:
                result_entry["error_chain"] = err_info["error_chain"]
            report[config.id] = {
                "tests": [{
                    "name": "Full Logic Accuracy",
                    "result": result_entry,
                }],
                "timings_ms": {
                    "measure_wall_ms": _elapsed_ms(measure_wall_start),
                },
            }
        finally:
            cleanup_warning = safe_unscope_resources(db)
            if cleanup_warning is not None:
                print(
                    f"  WARNING: {config.id} cleanup (unscope_resources) failed: {cleanup_warning}",
                    file=sys.stderr,
                )
                measure_entry = report.get(config.id)
                if isinstance(measure_entry, dict) and measure_entry.get("tests"):
                    measure_entry["tests"][0]["result"]["cleanup_warning"] = cleanup_warning

    suite_timings["measure_run_ms"] = sum(
        measure.get("timings_ms", {}).get("measure_wall_ms", 0)
        for key, measure in report.items()
        if not key.startswith("_")
    )
    suite_timings["suite_wall_ms"] = _elapsed_ms(suite_start)
    report["_summary"] = {
        "suite": suite,
        "total_measures": total_measures,
        "passed_measures": passed_measures,
        "accuracy_pct": (passed_measures / total_measures * 100) if total_measures else 0,
        "total_patients": total_patients,
        "library_cache_entries": len(library_cache),
        "timings_ms": suite_timings,
        "content_digest": suite_content(
            {
                measure_id: measure["content"]
                for measure_id, measure in report.items()
                if not measure_id.startswith("_") and "content" in measure
            }
        ),
    }

    # Save report
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "w") as f:
        json.dump(report, f, indent=2)

    print(f"\nConformance report generated at {output_file}")
    print(f"Summary: {passed_measures}/{total_measures} measures passed ({passed_measures/total_measures:.1%})")
    content_digest = report["_summary"]["content_digest"]
    print(
        f"Content digest ({content_digest['cells']} cells in {content_digest['measures']} measures): "
        f"normalised {content_digest['digest_normalised']} | exact {content_digest['digest_exact']}"
    )
    print("\nSuite timings:")
    for key, value in suite_timings.items():
        if key.endswith("_ms"):
            print(f"  {key}: {value / 1000:.2f}s")
        else:
            print(f"  {key}: {value}")
    print(f"  library_cache_entries: {len(library_cache)}")
    _print_slowest(report, "total_ms", "measure total")
    _print_slowest(report, "library_translation_ms", "library translation")
    _print_slowest(report, "sql_generation_ms", "SQL generation")
    _print_slowest(report, "sql_execution_ms", "SQL execution")
    _print_slowest(report, "sql_write_ms", "SQL writing")
    _print_slowest(report, "test_suite_load_ms", "test suite loading")
    log_run(SUITE_LABELS[suite], output_file)

if __name__ == "__main__":
    main()
