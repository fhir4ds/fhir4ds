"""
Command-line interface for benchmarking runner.
"""
import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from .config import (
    CANONICAL_SUITES,
    SUITE_QI_CORE_2025,
    SUITE_QI_CORE_2026,
    SUITE_US_CORE_2025,
    normalize_suite,
)
from .content_digest import measure_content, suite_content, write_digest_file
from .error_reporting import format_measure_error, safe_unscope_resources


def _normalize_suite_arg(value: str) -> str:
    """argparse ``type=`` adapter accepting canonical AND legacy suite names."""
    try:
        return normalize_suite(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def main():
    # Deeply-nested CQL libraries (e.g. with many included fluent functions)
    # can exceed Python's default recursion limit during AST translation.
    # Scoped to execution and restored on exit so in-process callers/tests
    # never inherit an inflated recursion limit.
    saved_recursion_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(saved_recursion_limit, 8000))
    try:
        _run_main()
    finally:
        sys.setrecursionlimit(saved_recursion_limit)


def _run_main():
    parser = argparse.ArgumentParser(
        description="Run CQL measure benchmarks"
    )
    parser.add_argument(
        "--measure", "-m",
        help="Measure ID(s) to run (e.g., CMS165 or CMS165,CMS124). If not specified, runs all discovered measures.",
    )
    parser.add_argument(
        "--all-columns",
        action="store_true",
        help="Output all definition columns (not just population definitions)",
    )
    parser.add_argument(
        "--bind-check",
        action="store_true",
        help=(
            "Bind-only gate (FHIR4-64): instead of evaluating, translate every "
            "discovered measure with all_columns=True and EXPLAIN its SQL on a "
            "strict connection. Catches measures whose full SQL cannot even be "
            "planned (missing function/signature, missing table, bad SQL shape) "
            "— the class the population-only projection never binds. Reads no "
            "expected results and scans no rows."
        ),
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="Run with audit_mode=True to capture evidence structs and measure overhead vs. baseline",
    )
    parser.add_argument(
        "--output", "-o",
        type=Path,
        default=None,
        help="Output directory",
    )
    parser.add_argument(
        "--sql-format",
        choices=["raw", "mozilla", "default"],
        default="raw",
        help="SQL output format. Use 'mozilla' or 'default' to pretty-print small SQL files.",
    )
    parser.add_argument(
        "--measurement-period-start",
        default=None,
        help="Measurement period start date for --bind-check only (YYYY-MM-DD; "
        "default 2026-01-01). The scored path takes the period from each "
        "measure's test cases, so giving it there is refused"
    )
    parser.add_argument(
        "--measurement-period-end",
        default=None,
        help="Measurement period end date for --bind-check only (YYYY-MM-DD; "
        "default 2026-12-31)"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of measures to run",
    )
    parser.add_argument(
        "--skip-errors",
        action="store_true",
        help=(
            "Continue past an error so the rest of the suite is measured instead of "
            "stopping at the first one. This NEVER makes an error acceptable: the "
            "verdict is OK only if every measure passed or is a declared result "
            "difference (KNOWN_FAILURES at a sub-100%% score); a run in which any "
            "measure errored (whatever its id) or fell below 100%% undeclared prints "
            "BASELINE NOT OK (or BASELINE REGRESSION), names those measures, and "
            "exits 1. Counts: passed, failed (ran, below 100%%, not declared), errored."
        ),
    )
    parser.add_argument(
        "--allow-errors",
        action="store_true",
        help=(
            "Exploratory use only, and NOT a gate verdict: with --skip-errors, a run "
            "in which measures errored prints BASELINE OK WITH ERRORS (allowed by "
            "--allow-errors), names them, and exits 0. A measure below 100%% that is "
            "not in KNOWN_FAILURES is still a regression and still exits 1. Implies "
            "--skip-errors."
        ),
    )
    parser.add_argument(
        "--suite",
        type=_normalize_suite_arg,
        choices=list(CANONICAL_SUITES),
        default=SUITE_QI_CORE_2025,
        metavar="{" + ",".join(CANONICAL_SUITES) + "}",
        help=(
            "Content suite: 'qi-core-2025' (ecqm-content-qicore-2025, "
            "default), 'us-core-2025' (dqm-content-cms-2025 CMS US Core "
            "measures), or 'qi-core-2026' (dqm-content-qicore-2026). Legacy "
            "spellings '2025', 'cms2025', '2026' and the unversioned "
            "'qi-core'/'us-core' are still accepted."
        ),
    )
    parser.add_argument(
        "--cell-digests",
        action="store_true",
        help=(
            "Also write each measure's result cells as text rows "
            "(results/<ID>.cells.json) so a repeat-compare can name the cells that "
            "moved between two runs. The content digests themselves are always written "
            "(content_digests.json)."
        ),
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Print verbose output",
    )
    parser.add_argument(
        "--no-strict-profiles",
        action="store_true",
        help=(
            "Disable STRICT PROFILE MODE (on by default). Profiled retrieves "
            "then match the base resource type instead of requiring the profile "
            "canonical in meta.profile — use for data that does not populate "
            "meta.profile. Negation-profile exclusion stays active."
        ),
    )

    args = parser.parse_args()

    # QA-D09-002: the flags belong to --bind-check. The scored path is scored
    # against each measure's test cases, whose own measurement period is the one
    # the expected results were computed on; a period given there is refused
    # rather than accepted and ignored, and the period is checked as a date.
    period_given = (
        args.measurement_period_start is not None or args.measurement_period_end is not None
    )
    if period_given:
        if not args.bind_check:
            print(
                "ERROR: --measurement-period-start/--end apply to --bind-check only; the "
                "scored path uses each measure's test-case measurement period",
                file=sys.stderr,
            )
            sys.exit(2)
        for flag, value in (
            ("--measurement-period-start", args.measurement_period_start),
            ("--measurement-period-end", args.measurement_period_end),
        ):
            if value is None:
                continue
            try:
                date.fromisoformat(value)
            except ValueError:
                print(f"ERROR: {flag} must be YYYY-MM-DD, got {value!r}", file=sys.stderr)
                sys.exit(2)
        args.measurement_period_start = args.measurement_period_start or "2026-01-01"
        args.measurement_period_end = args.measurement_period_end or "2026-12-31"

    # Import modules (deferred to handle dependencies)
    from .config import KNOWN_FAILURES, OUTPUT_CQL_PY_DIR, SKIP_ON_FAILURE
    from .database import BenchmarkDatabase
    from .loader import load_test_suite
    from .result_writer import write_cell_rows, write_results
    from .runner import run_measure

    # Set output directory
    output_dir = args.output or OUTPUT_CQL_PY_DIR

    # Auto-discover measures from selected suite
    discovered = _discover_measures(suite=args.suite)
    configs = discovered
    in_suite = len(discovered)

    # Filter by measure ID if specified (before applying limit)
    if args.measure:
        measure_ids = [m.strip().upper() for m in args.measure.split(",")]
        configs = [c for c in configs if c.id.upper() in measure_ids]
        missing = [mid for mid in measure_ids if mid not in [c.id.upper() for c in configs]]
        if missing:
            # FHIR4-169: a typo'd id is an error, not a smaller run that prints OK.
            print(f"ERROR: Measures not found: {missing}")
            print(f"  Available: {[c.id for c in discovered][:10]}...")
            sys.exit(2)
    else:
        # Pre-filter measures known to hang/not-exist so they never block the run.
        # These are skipped unconditionally even without --skip-errors.
        pre_skip = [c for c in configs if c.id in SKIP_ON_FAILURE]
        if pre_skip:
            for c in pre_skip:
                print(f"Skipping {c.id} (in SKIP_ON_FAILURE)")
            configs = [c for c in configs if c.id not in SKIP_ON_FAILURE]

    if args.limit:
        configs = configs[:args.limit]

    # FHIR4-169: "BASELINE" is a claim about the suite. A run of some of it says which.
    subset = (
        {"run": len(configs), "in_suite": in_suite, "suite": args.suite}
        if len(configs) < in_suite
        else None
    )

    if not configs:
        print("ERROR: No valid measures found.")
        sys.exit(1)

    if args.bind_check:
        # FHIR4-64: bind-only mode. Nothing is scored and no row is read, so
        # this path deliberately skips test-data / valueset loading: binding is
        # static (generated text + table schema), and the whole point is that a
        # measure which cannot PLAN must fail loudly even when its fixtures are
        # unavailable.
        sys.exit(
            _run_bind_check(
                configs,
                measurement_period=(
                    args.measurement_period_start,
                    args.measurement_period_end,
                ),
                strict_profiles=not getattr(args, "no_strict_profiles", False),
            )
        )

    # Initialize database once
    print("Initializing database...")
    db = BenchmarkDatabase()
    # S116: say once per run which engine answered; the digest and the summary record it.
    _engine = db.engine_identity()
    if db.is_cpp:
        print(">>> C++ extension and Python fallback UDFs loaded successfully")
    else:
        print(
            ">>> Python fallback UDFs loaded successfully "
            "(C++ extension NOT loaded)"
        )
    print(f">>> engine: {_engine}")

    print(f"\nLoading test data for {len(configs)} measures...")
    try:
        data_stats = db.load_all_test_data(configs)
        print(f"  Loaded {data_stats['total_patients']} patients, "
              f"{data_stats['total_resources']} resources in {data_stats['load_time_s']:.2f}s")
    except Exception as e:
        print(f"  Warning: Data loading issue: {e}")

    # Load all valuesets
    print("Loading valuesets...")
    try:
        # Collect all unique valueset paths from all configs
        all_vs_paths = []
        seen = set()
        for c in configs:
            for p in c.valueset_paths:
                if str(p) not in seen:
                    seen.add(str(p))
                    all_vs_paths.append(p)
        vs_stats = db.load_all_valuesets(all_vs_paths)
        print(f"  Loaded {vs_stats['total_valuesets']} valuesets, "
              f"{vs_stats['total_codes']} codes in {vs_stats['load_time_s']:.2f}s")
    except Exception as e:
        print(f"  Warning: ValueSet loading issue: {e}")

    # Run each measure
    print(f"\nRunning {len(configs)} measures...")

    # Track results for summary
    results_summary = []
    content_by_measure = {}
    errored_by_measure: dict[str, dict[str, str]] = {}
    successful = 0  # ran to a result (perfect, known failure or regression)
    errored_count = 0
    skipped = 0
    library_cache = {}
    # --skip-errors only decides whether the loop stops at the first error; --allow-errors
    # (which implies it) additionally decides whether an error keeps the verdict from being OK.
    skip_errors = args.skip_errors or args.allow_errors
    stopped_at: str | None = None

    for config in configs:
        print(f"\n{'='*60}")
        print(f"Measure: {config.id} - {config.name}")
        print(f"{'='*60}")

        # Free memory from previous measure's translator/SQL to avoid OOM
        # on memory-intensive measures like CMS1056
        import gc
        gc.collect()

        summary_entry: dict | None = None
        try:
            # Clear module-level state from previous measure to prevent contamination
            try:
                from fhir4ds.cql.duckdb.udf.variable import clear_variables
                clear_variables(db.conn)
            except ImportError:
                pass
            # Scope data to this measure to prevent cross-contamination
            # when multiple measures share patient IDs
            if len(configs) > 1:
                db.scope_to_measure(config.id)

            # Load test suite
            test_suite = load_test_suite(config)
            print(f"Test cases: {test_suite.total_patients}")
            period = getattr(test_suite, "measurement_period", None)
            print(f"  Measurement period: {period or 'per test case'}")

            # Run measure (pass all_columns and audit flags)
            result = run_measure(
                db.conn,
                config,
                test_suite,
                verbose=args.verbose,
                all_columns=args.all_columns,
                audit=args.audit,
                library_cache=library_cache,
                strict_profiles=not getattr(args, "no_strict_profiles", False),
            )

            # Write outputs
            paths = write_results(result, output_dir, args.sql_format)
            if args.cell_digests:
                write_cell_rows(
                    result, output_dir / "results" / f"{result.measure_id}.cells.json"
                )

            # FHIR4-110: digest the output itself. ``normalised`` is the one two runs of one
            # tree must share; ``exact`` also keeps order, so a run pair that differs only
            # there moved on order, not on content.
            content = measure_content(result.results)
            content_by_measure[config.id] = content
            print(f"\nContent digest ({content['cells']} cells): "
                  f"normalised {content['digest_normalised']} | exact {content['digest_exact']}")

            # Print summary
            print("\nResults:")
            print(f"  Patients: {result.patient_count}")
            print(f"  Total time: {result.timings.get('total_ms', 0):.1f}ms")

            if 'cql_parse_ms' in result.timings:
                print(f"  - Parse: {result.timings['cql_parse_ms']:.1f}ms")
            if 'sql_generation_ms' in result.timings:
                print(f"  - Translate: {result.timings['sql_generation_ms']:.1f}ms")
            if 'sql_execution_ms' in result.timings:
                print(f"  - Execute: {result.timings['sql_execution_ms']:.1f}ms")

            total_ms = result.timings.get('total_ms', 1)
            if total_ms > 0:
                print(f"  Patients/sec: {result.patient_count / (total_ms / 1000):.0f}")

            if result.comparison:
                print(f"\nAccuracy: {result.comparison.accuracy_pct:.1f}% "
                      f"({result.comparison.matching_patients}/{result.comparison.total_patients})")

                if result.comparison.mismatched_patients:
                    print(f"\nMismatches ({len(result.comparison.mismatched_patients)}):")
                    for mm in result.comparison.mismatched_patients:
                        print(f"  - {mm['patient_id']}: {mm['mismatches']}")

            print("\nOutputs:")
            for name, path in paths.items():
                print(f"  {name}: {path}")

            # Track for summary
            summary_entry = {
                "id": config.id,
                "name": config.name,
                "status": "success",
                "patient_count": result.patient_count,
                "accuracy_pct": result.comparison.accuracy_pct if result.comparison else 0,
                "total_ms": result.timings.get('total_ms', 0),
                "audit_fallback": getattr(result, 'audit_fallback', False),
                "audit_tier": getattr(result, 'audit_tier', None),
                "content": content,
                # S115: the run records the period it answered on (the test cases').
                "measurement_period": getattr(test_suite, "measurement_period", None),
            }
            results_summary.append(summary_entry)
            successful += 1

        except Exception as e:
            err_info = format_measure_error(e)
            summary_entry = {
                "id": config.id,
                "name": config.name,
                "status": "error",
                "error": err_info["error"],
                "error_type": err_info["error_type"],
                "traceback": err_info["traceback"],
            }
            if err_info["error_chain"]:
                summary_entry["error_chain"] = err_info["error_chain"]
            results_summary.append(summary_entry)
            # FHIR4-169: the digest file names the measure too, so an errored run never reads
            # like a run that was never asked for it.
            errored_by_measure[config.id] = {
                "error": err_info["error"],
                "error_type": err_info["error_type"],
            }

            if config.id in SKIP_ON_FAILURE or skip_errors:
                print(f"  WARNING: {config.id} failed, skipping: {err_info['error']}")
                print(err_info["traceback"], file=sys.stderr, end="")
                errored_count += 1
                continue
            else:
                print(f"  ERROR: {config.id} failed: {err_info['error']}")
                print(err_info["traceback"], file=sys.stderr, end="")
                errored_count += 1
                if not skip_errors:
                    # Stop the loop, not the process (FHIR4-169): the artifacts and the verdict
                    # are still written, so a previous run's "OK" cannot stay on disk.
                    print("\nStopping due to error. Use --skip-errors to continue.")
                    stopped_at = config.id
                    break
        finally:
            if len(configs) > 1:
                cleanup_warning = safe_unscope_resources(db)
                if cleanup_warning is not None:
                    print(
                        f"  WARNING: {config.id} cleanup (unscope_resources) failed: "
                        f"{cleanup_warning}",
                        file=sys.stderr,
                    )
                    if summary_entry is not None:
                        summary_entry["cleanup_warning"] = cleanup_warning

    answered = {r["id"] for r in results_summary}
    not_run_ids = [c.id for c in configs if c.id not in answered]

    # FHIR4-110: the run's content digest. Two runs of one tree share ``digest_normalised``.
    suite_digest = suite_content(content_by_measure)
    digest_path = output_dir / "content_digests.json"
    write_digest_file(
        digest_path,
        content_by_measure,
        suite=args.suite,
        errored=errored_by_measure,
        engine=_engine,
        not_run_ids=[c.id for c in configs if c.id not in answered],
    )
    print(f"\n{'='*60}")
    print("CONTENT DIGEST (FHIR4-110)")
    print(f"  Measures: {suite_digest['measures']} | patients: {suite_digest['patients']} | "
          f"cells: {suite_digest['cells']}")
    print(f"  normalised: {suite_digest['digest_normalised']}")
    print(f"  exact:      {suite_digest['digest_exact']}")
    print(f"  per measure: {digest_path}")
    if errored_by_measure:
        print(f"  errored (recorded in the digest file): {', '.join(sorted(errored_by_measure))}")

    # Classify every measure. For a one-measure run too: the verdict is the contract of the
    # command, and a run that only printed "failed, skipping" used to exit 0 (FHIR4-169).
    perfect = []
    known = []
    regressions = []
    errors = []

    for r in results_summary:
        mid = r["id"]
        # Order is the contract: an error is errored whatever its id. A KNOWN_FAILURES entry
        # declares a difference in RESULTS (a sub-100% score), never permission to crash.
        if r["status"] == "error":
            errors.append(r)
        elif r.get("accuracy_pct", 0) == 100:
            perfect.append(r)
        elif mid in KNOWN_FAILURES:
            known.append(r)
        else:
            regressions.append(r)

    errored_ids = [r["id"] for r in errors]
    failed_ids = [r["id"] for r in regressions]
    # Passed = measured and not an unexpected difference: the perfect measures plus the
    # declared (known) ones.
    passed = len(perfect) + len(known)
    # One form for the three counts, on every verdict line: a reader or a script never has
    # to infer them from the blocks above.
    counts = (
        f"passed {passed} ({len(perfect)} perfect + {len(known)} known), "
        f"failed {len(failed_ids)} [{', '.join(failed_ids)}], "
        f"errored {len(errored_ids)} [{', '.join(errored_ids)}]"
    )
    head = f"{len(perfect)}/{len(configs)} perfect, {len(known)} known failures (all upstream)"

    # Print summary if running multiple measures
    if len(configs) > 1:
        print(f"\n{'='*60}")
        print("SUMMARY")
        print(f"{'='*60}")
        print(f"Total measures: {len(configs)}")
        # One vocabulary (the verdict line's): ran, failed (below 100%, not declared), errored.
        print(f"  Ran: {successful}")
        print(f"  Failed: {len(regressions)}")
        print(f"  Errored: {len(errors)}")
        print(f"  Skipped: {skipped}")

        # Calculate overall accuracy
        success_results = [r for r in results_summary if r['status'] == 'success' and r.get('patient_count', 0) > 0]
        if success_results:
            total_patients = sum(r['patient_count'] for r in success_results)
            total_time = sum(r['total_ms'] for r in success_results)
            print("\nOverall:")
            print(f"  Total patients: {total_patients}")
            print(f"  Total time: {total_time/1000:.1f}s")
            if total_time > 0:
                print(f"  Avg patients/sec: {total_patients / (total_time / 1000):.0f}")

        print(f"\n  PERFECT: {len(perfect)}/{len(configs)}")

        if known:
            print(f"\n  Known failures ({len(known)}) — upstream test-data issues:")
            for r in known:
                info = KNOWN_FAILURES.get(r["id"], {})
                acc = f"{r['accuracy_pct']:.1f}%" if r.get("accuracy_pct") is not None else "error"
                print(f"    {r['id']}: {acc} — {info.get('reason', r.get('error', 'unknown'))}")

        if regressions:
            print(f"\n  REGRESSIONS ({len(regressions)}) — NEEDS INVESTIGATION:")
            for r in regressions:
                print(f"    {r['id']}: {r.get('accuracy_pct', 0):.1f}%")

        if errors:
            print(f"\n  ERRORS ({len(errors)}):")
            for r in errors:
                print(f"    {r['id']}: {r.get('error', 'unknown')}")

        # Report audit fallback status when running with --audit
        if args.audit:
            audit_full = [r for r in success_results if r.get("audit_tier") == "full"]
            audit_pop = [r for r in success_results if r.get("audit_tier") == "population"]
            audit_fb = [r for r in success_results if r.get("audit_fallback")]
            audit_ok = [r for r in success_results if not r.get("audit_fallback")]
            print(f"\n  Audit coverage: {len(audit_ok)}/{len(success_results)} measures with audit evidence")
            if audit_full:
                print(f"    Full audit: {len(audit_full)}")
            if audit_pop:
                print(f"    Population-only audit: {len(audit_pop)}")
            if audit_fb:
                print(f"    Non-audit fallback: {', '.join(r['id'] for r in audit_fb)}")

    # The verdict (FHIR4-169). OK requires every measure to have passed or to be a declared
    # difference. An unexpected sub-100% measure is a REGRESSION; an unexpected error is NOT
    # OK unless the caller asked for --allow-errors, and then the verdict line says so.
    print()
    scope = f" (subset: {subset['run']} of {subset['in_suite']} measures in {subset['suite']})" if subset else ""
    # A run that stopped on an error says so on either verdict line: the measures it did not
    # reach were not judged, whatever the verdict word is.
    stopped = (
        f"; the run stopped at {stopped_at} and {len(not_run_ids)} measure(s) were not run "
        f"({', '.join(not_run_ids)})" if not_run_ids else ""
    )
    if failed_ids:
        verdict = "REGRESSION"
        # One line, and the counts on it name the errored measures as well.
        print(f"  BASELINE REGRESSION{scope}: {len(failed_ids)} measure(s) below 100% "
              f"that are NOT in KNOWN_FAILURES ({', '.join(failed_ids)})! — {counts}{stopped}")
    elif errored_ids and not args.allow_errors:
        verdict = "NOT OK"
        print(f"  BASELINE NOT OK{scope}: {len(errored_ids)} measure(s) errored "
              f"({', '.join(errored_ids)}); an error is never an OK verdict, whatever "
              f"KNOWN_FAILURES declares{stopped} — {counts}")
    elif errored_ids:
        verdict = "OK WITH ERRORS"
        print(f"  BASELINE OK WITH ERRORS (allowed by --allow-errors){scope}: {head} — {counts}")
    else:
        verdict = "OK"
        print(f"  BASELINE OK{scope}: {head} — {counts}")

    # Write summary JSON
    summary_path = output_dir / "all_measures_summary.json"
    with open(summary_path, 'w') as f:
        json.dump({
            "total_measures": len(configs),
            "successful": successful,
            # One vocabulary: passed = 100 % or a declared (KNOWN_FAILURES) result; failed = ran,
            # below 100 %, not declared; errored = raised. ``regressions`` / ``regression_ids``
            # are the older spelling of ``failed`` / ``failed_ids``.
            "failed": len(failed_ids),
            "failed_ids": failed_ids,
            "legacy_failed_errors": errored_count,
            "skipped": skipped,
            "perfect": len(perfect),
            "passed": passed,
            "known_failures": len(known),
            "regressions": len(regressions),
            "regression_ids": failed_ids,
            "errored": len(errored_ids),
            "errored_ids": errored_ids,
            "verdict": verdict,
            # FHIR4-169: a reader of this file alone must see that errors were allowed (the
            # verdict is then not a gate result) and, when the run stopped, what was not run.
            "errors_allowed": bool(args.allow_errors),
            "subset": subset,
            "stopped_at": stopped_at,
            "not_run_ids": not_run_ids,
            "engine": _engine,
            "library_cache_entries": len(library_cache),
            "content_digest": suite_digest,
            "measures": results_summary
        }, f, indent=2)
    print(f"\nSummary written to: {summary_path}")

    # Always an explicit exit: a run that merely returns would leave the caller's exit code
    # at whatever it was, which is how an errored run used to exit 0.
    sys.exit(0 if verdict in ("OK", "OK WITH ERRORS") else 1)


def _run_bind_check(
    configs,
    *,
    measurement_period: tuple,
    strict_profiles: bool = True,
) -> int:
    """FHIR4-64 bind-only sweep over ``configs``. Returns the process exit code.

    Translates each measure with ``all_columns=True`` and plans the statement
    with ``EXPLAIN`` on a STRICT connection — no rows are read and no expected
    results are consulted, so an unbuildable measure fails here even when its
    fixtures are missing. This is the check that would have caught CMS986's
    unbuildable ``all_columns`` SQL while the population-only projection was
    printing PASSED.
    """
    import time

    from .bind_check import BindCheckError, bind_check_suite
    from .database import BenchmarkDatabase

    started = time.perf_counter()
    print("Initializing database (bind-only: schema only, no rows loaded)...")
    db = BenchmarkDatabase()
    if db.is_cpp:
        print(">>> C++ extension and Python fallback UDFs loaded successfully")
    else:
        print(
            ">>> Python fallback UDFs loaded successfully "
            "(C++ extension NOT loaded)"
        )

    # The measurement period is spliced into the SQL as literals; it cannot
    # change whether the statement binds, so the CLI's period is enough and the
    # (potentially large) fixture bundles are never parsed here.
    parameters = {}
    period_start, period_end = measurement_period
    if period_start and period_end:
        parameters["Measurement Period"] = (period_start, period_end)

    total = len(configs)
    done = 0

    def _progress(result) -> None:
        nonlocal done
        done += 1
        status = "PASS" if result.ok else "FAIL"
        print(
            f"  [{done}/{total}] {result.measure_id}: {status} "
            f"({result.total_ms / 1000:.1f}s, "
            f"{result.sql_bytes / 1024:.0f}KB SQL)",
            flush=True,
        )

    try:
        summary = bind_check_suite(
            db.conn,
            configs,
            strict_profiles=strict_profiles,
            parameters=parameters,
            on_result=_progress,
        )
    except BindCheckError as exc:
        # The check could not be run honestly (e.g. masked connection); that is
        # a gate failure, never a pass.
        print(f"ERROR: {exc}")
        return 2
    finally:
        db.conn.close()

    elapsed = time.perf_counter() - started
    print()
    print(summary.format_report())
    print(f"  {summary.total} measures bind-checked in {elapsed:.1f}s")
    return 0 if summary.ok else 1


def _discover_measures(suite: str = SUITE_QI_CORE_2025):
    """Auto-discover all measures from the selected content suite.

    Args:
        suite: canonical suite name — "qi-core-2025", "us-core-2025",
            "qi-core-2026" (legacy "2025"/"cms2025"/"2026" and the unversioned
            "qi-core"/"us-core" accepted),
            or "cms2025" (dqm-content-cms-2025 US Core measures).
    """
    from .config import (
        SUPPLEMENTAL_VALUESET_DIR,
        VALIDATOR_VALUESET_DIR,
        MeasureConfig,
        get_suite_paths,
    )

    suite_paths = get_suite_paths(suite)
    cql_dir = suite_paths["cql_dir"]
    valueset_dir = suite_paths["valueset_dir"]
    tests_dir = suite_paths["tests_dir"]
    bundle_dir = suite_paths["bundle_dir"]

    measures = []

    if not tests_dir.exists():
        print(f"ERROR: Test directory not found: {tests_dir}")
        return measures

    cql_files = sorted(cql_dir.glob("*.cql"))
    cql_by_stem = {path.stem: path for path in cql_files}

    for entry in sorted(os.scandir(tests_dir), key=lambda e: e.name):
        if not entry.is_dir():
            continue

        measure_name = entry.name

        # dqm-content-cms-2025 ships its own CQL-engine unit tests
        # (testE15*, ...) under input/tests/measure — they are not measures.
        if measure_name.startswith("test"):
            continue

        test_dir = Path(entry.path)

        # Find CQL file
        cql_path = cql_by_stem.get(measure_name)
        if cql_path is None:
            # Try alternate naming (some measures have different CQL names)
            for cql_file in cql_files:
                if measure_name in cql_file.stem or cql_file.stem in measure_name:
                    cql_path = cql_file
                    break

        if cql_path is None:
            continue

        # Get population definitions from a MeasureReport in the test directory
        pop_defs = _extract_population_definitions(test_dir)
        if not pop_defs:
            continue

        # Build valueset paths including measure-specific bundle
        vs_paths = [valueset_dir, VALIDATOR_VALUESET_DIR, SUPPLEMENTAL_VALUESET_DIR]
        measure_vs_bundle = (
            bundle_dir / measure_name / f"{measure_name}-files"
            / f"valuesets-{measure_name}-bundle.json"
        )
        if measure_vs_bundle.exists():
            vs_paths.append(measure_vs_bundle)

        # For qi-core-2026 and us-core, also include the qi-core CQL dir for
        # shared libraries
        # (CumulativeMedicationDuration, FHIRHelpers, etc.). The CMS US Core
        # repo references hl7.fhir.uv.cql.FHIRHelpers 4.0.1 but does not ship
        # the CQL source (IG tooling resolves it at build time).
        inc_paths = [cql_dir]
        if _normalize_suite_arg(suite) in (SUITE_QI_CORE_2026, SUITE_US_CORE_2025):
            from .config import SUITE_2025_DIR
            fallback_cql = SUITE_2025_DIR / "input" / "cql"
            if fallback_cql.exists():
                inc_paths.append(fallback_cql)
        if _normalize_suite_arg(suite) in (SUITE_QI_CORE_2026, SUITE_US_CORE_2025):
            # Vendored shared libraries (FHIRCommon, USCoreCommon,
            # USCoreElements) that the CMS repo — and the 2026 QI-Core repo
            # since its US CQL 1.0.0 dependency update — reference but do not
            # ship. See tests/data/cql/dqm-content-cms-2025/README.md for
            # provenance.
            from .config import DATA_DIR
            supplemental_cql = DATA_DIR / "cql" / "dqm-content-cms-2025"
            if supplemental_cql.exists():
                inc_paths.append(supplemental_cql)

        measures.append(MeasureConfig(
            id=_extract_measure_id(measure_name),
            name=measure_name,
            cql_path=cql_path,
            test_dir=test_dir,
            include_paths=inc_paths,
            valueset_paths=vs_paths,
            population_definitions=pop_defs,
        ))

    print(f"Discovered {len(measures)} measures from suite '{suite}'")
    return measures


def _extract_measure_id(measure_name: str) -> str:
    """
    Extract measure ID from measure name.

    Handles patterns:
    - CMS165FHIRControllingHighBloodPressure -> CMS165
    - CMS0334FHIRPCCesareanBirth -> CMS0334
    - CMSFHIR844HybridHospitalWideMortality -> CMSFHIR844
    - NHSNGlycemicControlHypoglycemiaInitialPopulation -> NHSNGlycemicControl
    """

    # CMS with optional FHIR prefix/suffix
    match = re.match(r'^(CMS(?:FHIR)?\d+)', measure_name)
    if match:
        return match.group(1)

    # NHSN prefix - capture first CamelCase word group after NHSN
    # e.g., NHSNGlycemicControlHypoglycemiaInitialPopulation -> NHSNGlycemicControl
    match = re.match(r'^(NHSN[A-Z][a-z]+(?:[A-Z][a-z]+)?)', measure_name)
    if match:
        return match.group(1)

    # Fallback
    return measure_name


def _extract_population_definitions(test_dir: Path) -> list:
    """Extract population definitions from MeasureReports in test directory.

    For multi-group measures, produces numbered definitions (e.g.
    ``"Denominator 1"``, ``"Denominator 2"``).  Single-group measures
    produce plain names (``"Denominator"``).
    """
    for patient_entry in sorted(os.scandir(test_dir), key=lambda e: e.name):
        if not patient_entry.is_dir():
            continue
        patient_dir = patient_entry.path
        with os.scandir(patient_dir) as report_iter:
            report_entries = [
                entry for entry in report_iter
                if entry.is_file()
                and entry.name.startswith("MeasureReport-")
                and entry.name.endswith(".json")
            ]
        for report_entry in sorted(report_entries, key=lambda e: e.name):
            try:
                with open(report_entry.path) as f:
                    data = json.load(f)
            except Exception:
                continue
            definitions = _extract_population_definitions_from_report(data)
            if definitions:
                return definitions
    return []


def _extract_population_definitions_from_report(data: dict) -> list:
    """Extract population definitions from one representative MeasureReport."""

    mapping = {
        "initial-population": "Initial Population",
        "denominator": "Denominator",
        "denominator-exclusion": "Denominator Exclusion",
        "denominator-exception": "Denominator Exception",
        "numerator": "Numerator",
        "numerator-exclusion": "Numerator Exclusion",
    }

    groups = data.get("group", [])
    max_groups = len(groups) or 1
    definitions = set()
    for group_idx, group in enumerate(groups):
        for pop in group.get("population", []):
            coding = pop.get("code", {}).get("coding", [])
            if not coding:
                continue
            code = coding[0].get("code", "")
            base_name = mapping.get(code)
            if base_name:
                if max_groups > 1:
                    definitions.add(f"{base_name} {group_idx + 1}")
                else:
                    definitions.add(base_name)

    # Sort by canonical eCQM population gating order so cascaded gating
    # logic in compare_results always processes prerequisites first.
    _CANONICAL_ORDER = [
        "Initial Population",
        "Denominator",
        "Denominator Exclusion",
        "Denominator Exception",
        "Numerator",
        "Numerator Exclusion",
        "Numerator Exception",
        "Measure Population",
        "Measure Population Exclusion",
    ]

    def _sort_key(name: str) -> tuple:
        # Strip trailing group number for canonical lookup, keep it for
        # stable secondary sort within the same base name.
        base = re.sub(r"\s+\d+$", "", name)
        group = re.search(r"\s+(\d+)$", name)
        group_num = int(group.group(1)) if group else 0
        try:
            return (group_num, _CANONICAL_ORDER.index(base), name)
        except ValueError:
            return (group_num, len(_CANONICAL_ORDER), name)

    return sorted(definitions, key=_sort_key)


if __name__ == "__main__":
    main()
