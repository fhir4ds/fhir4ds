"""``fhir4ds profile`` — capture a workload profile and render it (AMUX-312, plan 5.7).

    fhir4ds profile run --suite qi-core-2025 --measure CMS50 [--engine native|fallback]
                        [--repeats N] --output PROFILE.json
    fhir4ds profile run --snapshot FILE LIBRARY.cql --workload-id ID [--version V] [--canonical URL]
                        [--kind measure|library] [--source-table NAME] [--population LABEL=DEF ...]
                        [--include-dir DIR ...] [--parameter "NAME=START..END" ...]
                        [--valuesets FILE_OR_DIR ...] [--engine native|fallback] [--repeats N]
                        --output PROFILE.json
    fhir4ds profile report PROFILE.json [--output-dir DIR]
    fhir4ds profile compare BEFORE.json AFTER.json --out DIR

``run`` captures ONE profile of one CQL library on one dataset and writes the
schema-1 artifact (``fhir4ds.profile``). The dataset is a conformance suite
fixture (``--suite`` / ``--measure``, loaded by the conformance harness's own
loader; the profile covers the fixture's patients and every non-SDE
definition) or a DuckDB snapshot file (``--snapshot``: a table of ``id,
resourceType, resource, patient_id|patient_ref``, attached READ-ONLY and read
through a view, as ``fhir4ds workload`` does; the profile covers every patient
in the table, and its populations are the ``--population`` labels).
``--engine`` is ``native`` (default: what ``fhir4ds.register`` loads) or
``fallback`` (the documented version spoof). Two engine profiles are two
invocations: a ``LOAD`` ed extension is permanent in a process.

A statement that fails does not exit 2: the artifact is written with the
failure recorded and every later figure ``unavailable``, and the command exits
``1``.

``compare`` reads two artifacts of the same workload and writes ``compare.json``
and ``compare.md`` to ``--out``. It refuses (exit 2, nothing written, one line per
differing input) profiles of another schema major version or another workload identity
(snapshot, contract hash, terminology, populations, parameters), and - whatever the results
are - profiles whose INPUTS differ: ``identity.input_identity`` (the source relation's content,
the loaded terminology, the patient scope, a library text by alias, the suite fixture;
PR124-R01). An input nobody could take on either side (or an artifact without the block) does
not refuse: the header warns and the comparison is labelled "inputs unverified". It warns in
the header and goes on
when the workload id or version, the engine or a setting differs; it decides whether the RESULTS are
equivalent before any cost is compared, and prints no cost table when they are
not (exit 1). A profile with a capture ``error``, an incomplete execute stage, an
unstable result or a ``plan-only`` / ``translate-only`` mode is "not comparable" with
either of the others: exit 1, the statement names the profile, the failed stage or
the mode, and no cost table is printed (PR124-R03).

``--translate-only`` translates and stops: no plan, no execution. ``--repeats 0``
plans (``PREPARE``) and stops. Both are for a statement that is too slow to run;
every figure they do not measure is ``unavailable`` with that reason.

``report`` reads an artifact and writes ``profile.md`` and a self-contained
``index.html`` (``--output-dir``, default the artifact's directory); it never
re-runs anything.

Exit codes: ``0`` success · ``1`` the profile records a failed statement (``run``)
or the two profiles' results are not equivalent (``compare``) · ``2`` invalid
command-line input, a file that cannot be read, or profiles ``compare`` refuses.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import typing as _t
from pathlib import Path

from fhir4ds.cli.exit_codes import report, run_phase

from .workload import write_json_atomic

if _t.TYPE_CHECKING:  # annotations only: these modules are imported inside the commands
    import duckdb

    from fhir4ds.profile.schema import Profile

__all__ = ["ENGINES", "configure_parser", "run", "main"]

#: ``--engine`` value -> the ``capture_profile`` engine argument.
ENGINES = {"native": "as-is", "fallback": "fallback"}
_SDE_PREFIX = "SDE"
_SNAPSHOT = "profile_snapshot"


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="profile_command", required=True)

    run_parser = sub.add_parser("run", help="Capture a profile of a CQL library on a dataset")
    dataset = run_parser.add_mutually_exclusive_group(required=True)
    dataset.add_argument("--suite", help="Conformance suite of the fixture (e.g. qi-core-2025)")
    dataset.add_argument("--snapshot", type=Path, help="Snapshot database file (opened read-only)")
    run_parser.add_argument("--measure", help="With --suite: the measure id of the fixture")
    run_parser.add_argument("cql", nargs="?", type=Path, help="With --snapshot: the main library")
    run_parser.add_argument("--workload-id", help="With --snapshot: workload id of the identity")
    run_parser.add_argument("--version", help="With --snapshot: workload version (default: the library's)")
    run_parser.add_argument("--canonical", help="With --snapshot: workload canonical URL")
    run_parser.add_argument("--kind", choices=("measure", "library"), default="library")
    run_parser.add_argument("--source-table", default="resources", metavar="TABLE",
                            help="With --snapshot: the unqualified name of the table in the snapshot's main "
                                 "schema (no schema prefix such as main.; default resources)")
    run_parser.add_argument("--population", action="append", default=[], metavar="LABEL=DEFINITION",
                            help="With --snapshot: a population label and its Boolean definition (repeatable)")
    run_parser.add_argument("--include-dir", action="append", default=[], type=Path, metavar="DIR",
                            help="With --snapshot: a directory of included libraries (repeatable)")
    run_parser.add_argument("--parameter", action="append", default=[], metavar="NAME=START..END",
                            help="With --snapshot: an interval parameter (repeatable)")
    run_parser.add_argument("--valuesets", action="append", default=[], type=Path, metavar="FILE_OR_DIR",
                            help="With --snapshot: ValueSet resources to load (repeatable)")
    run_parser.add_argument("--engine", choices=tuple(ENGINES), default="native",
                            help="native (default) or fallback; two engines are two invocations")
    run_parser.add_argument("--repeats", type=int,
                            help="Timed executions after the warm-up (default 5; 0 plans and stops; with "
                                 "--translate-only only 0 is accepted)")
    run_parser.add_argument("--translate-only", action="store_true",
                            help="Translate only: do not plan or execute (implies --repeats 0); for a statement "
                                 "whose plan stage is itself slow")
    run_parser.add_argument("--output", required=True, type=Path, help="Profile JSON to write")

    cmp = sub.add_parser("compare", help="Compare two profiles: equivalence first, then cost")
    cmp.add_argument("before", type=Path, help="PROFILE.json of the state before the change")
    cmp.add_argument("after", type=Path, help="PROFILE.json of the state after the change")
    cmp.add_argument("--out", required=True, type=Path, help="Directory for compare.json and compare.md")

    report = sub.add_parser("report", help="Render a profile as Markdown and HTML")
    report.add_argument("profile", type=Path, help="A PROFILE.json written by `fhir4ds profile run`")
    report.add_argument("--output-dir", type=Path,
                        help="Directory for profile.md and index.html (default: the profile's directory)")


class _Inputs(_t.TypedDict, total=False):
    """What ``capture_profile`` is called with, plus ``connection`` / ``close``."""

    connection: duckdb.DuckDBPyConnection
    close: _t.Callable[[], None]


def _canonical(parameters: _t.Mapping[str, object] | None) -> dict[str, object] | None:
    return json.loads(json.dumps(parameters, sort_keys=True)) if parameters else None


# -- the suite fixture -----------------------------------------------------------------


def _suite_inputs(suite: str, measure_id: str | None, engine: str) -> _Inputs:
    """The harness's inputs of one fixture measure (its loader, its patients and
    the measurement period), on a ``BenchmarkDatabase`` that holds that measure.
    The database registers the UDFs itself, so ``fallback`` goes through the
    harness's own switch ``USE_CPP_EXTENSIONS=0`` (this command runs one
    profile per process)."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.parser.ast_nodes import Definition
    from fhir4ds.dqm.tests.conformance.cli import _discover_measures
    from fhir4ds.dqm.tests.conformance.database import BenchmarkDatabase
    from fhir4ds.dqm.tests.conformance.loader import load_test_suite
    from fhir4ds.profile.capture import InputSources
    from fhir4ds.workload.identity import WorkloadIdentity

    if not measure_id:
        raise ValueError("--suite needs --measure ID")
    configs = [c for c in _discover_measures(suite) if c.id == measure_id]
    if not configs:
        raise ValueError(f"the suite {suite!r} has no measure {measure_id!r}")
    config = configs[0]
    text = config.cql_path.read_text(encoding="utf-8")
    library = parse_cql(text)
    populations = {
        statement.name: statement.name
        for statement in library.statements
        if isinstance(statement, Definition) and not statement.name.startswith(_SDE_PREFIX)
    }
    if not populations:
        raise ValueError(f"{measure_id} declares no non-SDE definition to profile")
    suite_data = load_test_suite(config)
    parameters = {"Measurement Period": suite_data.measurement_period} if suite_data.measurement_period else None
    include_paths = list(config.include_paths)
    # PR124-R01: the fixture files this capture reads, for identity.input_identity.fixture: the
    # measure's CQL, every CQL under its include directories (a superset of those the loader
    # resolves), its value-set files and every file of its test directory (the bundles loaded).
    fixture_files = [config.cql_path]
    for directory in include_paths:
        fixture_files.extend(_files_under(directory, ("*.cql",)))
    for value_set in config.valueset_paths:
        fixture_files.extend(_files_under(value_set))
    fixture_files.extend(_files_under(config.test_dir))
    # Only files that exist: the harness skips a value-set path it cannot read, so nothing
    # of that path ran (a path that appears later changes the digest).
    fixture_files = [file for file in fixture_files if file.is_file()]

    def loader(alias: str, version: str | None = None) -> str | None:
        for path in include_paths:
            if (path / f"{alias}.cql").exists():
                return (path / f"{alias}.cql").read_text(encoding="utf-8")
        return None

    os.environ["USE_CPP_EXTENSIONS"] = "0" if engine == "fallback" else "1"
    database = BenchmarkDatabase()
    database.load_all_test_data([config])
    database.load_all_valuesets(list(config.valueset_paths))
    terminology: list[str] = []
    if database.conn.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'valueset_codes'"
    ).fetchone()[0]:
        terminology = sorted(
            str(row[0])
            for row in database.conn.execute(
                "SELECT DISTINCT valueset_url FROM valueset_codes WHERE valueset_url IS NOT NULL ORDER BY 1"
            ).fetchall()
        )
    return {
        "connection": database.conn,
        "close": database.conn.close,
        "identity": WorkloadIdentity(
            measure_id, suite, hashlib.sha256(text.encode()).hexdigest(),
            {"kind": "named", "name": f"{suite} fixture"}, tuple(terminology),
            {label: (name,) for label, name in populations.items()}, _canonical(parameters),
        ),
        "cql_text": text,
        "library_loader": loader,
        "populations": populations,
        "parameters": parameters,
        "patient_ids": [case.patient_id for case in suite_data.test_cases],
        # The statement reads the fixture's ``resources`` relation of the harness database;
        # the harness loads the value sets into ``valueset_codes`` (the FHIRDataLoader default).
        "input_sources": InputSources("resources", "valueset_codes", terminology, fixture_files),
    }


# -- the snapshot ------------------------------------------------------------------------


def _open_snapshot(snapshot: Path, source_table: str, value_set_paths: list[Path]) -> tuple[duckdb.DuckDBPyConnection, list[str]]:
    """``(connection, loaded value-set URLs)``: an in-memory connection with the
    snapshot attached read-only and its table exposed as ``resources``
    (``patient_ref`` whatever it is called), as ``fhir4ds.workload.replay``
    does. NOT registered: the capture registers, so ``--engine fallback`` still
    takes effect."""
    import duckdb

    from fhir4ds.sources.base import quote_identifier as quote_sql_identifier
    from fhir4ds.sources.base import quote_sql_literal
    from fhir4ds.workload.replay import load_terminology, table_exists

    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
    try:
        connection.execute(
            f"ATTACH {quote_sql_literal(str(snapshot.resolve(strict=True)))} AS {_SNAPSHOT} (READ_ONLY)"
        )
        original = f"{_SNAPSHOT}.main.{quote_sql_identifier(source_table)}"
        if not table_exists(connection, original):
            raise ValueError(f"the snapshot {snapshot} has no table {source_table!r} in its main schema")
        columns = [row[0] for row in connection.execute(f"DESCRIBE {original}").fetchall()]
        required = ("id", "resourceType", "resource")
        missing = [c for c in required if c not in columns]
        patient_column = next((c for c in ("patient_id", "patient_ref") if c in columns), None)
        if patient_column is None:
            missing.append("patient_id|patient_ref")
        if missing:
            raise ValueError(
                f"table {source_table!r} of the snapshot {snapshot} lacks the column(s) {', '.join(missing)}; "
                f"it has: {', '.join(columns)}. `fhir4ds profile run --snapshot` reads a table of "
                "id, resourceType, resource, patient_id|patient_ref"
            )
        connection.execute(
            "CREATE VIEW resources AS SELECT id, resourceType, resource, "
            f"{quote_sql_identifier(patient_column)} AS patient_ref FROM {original}"
        )
        loaded = load_terminology(
            connection, snapshot_valueset_table=f"{_SNAPSHOT}.main.valueset_codes",
            value_set_paths=value_set_paths,
        )
    except Exception:
        connection.close()
        raise
    return connection, sorted(loaded)


def _snapshot_inputs(args: argparse.Namespace) -> _Inputs:
    """The library on a snapshot: the workload's own loaders (include
    directories, populations, parameters), its contract hash in the identity."""
    from fhir4ds.cli.workload import _contract, _library_loader, _parameters, _populations
    from fhir4ds.profile.capture import InputSources
    from fhir4ds.workload.identity import WorkloadIdentity, file_snapshot_identity

    if not args.cql or not args.workload_id:
        raise ValueError("--snapshot needs LIBRARY.cql and --workload-id")
    if args.measure:
        raise ValueError("--measure names a fixture measure; it goes with --suite, not --snapshot")
    if args.repeats is not None and args.repeats < 0:
        raise ValueError("--repeats must be >= 0")
    loader = _library_loader(args.include_dir)[0]
    source = args.cql.read_text(encoding="utf-8")
    populations = _populations(args.population, [])
    # PR124-R02: one output column maps to one definition (the workload replay rule). The
    # workload CLI keeps every definition of a shared label; a profile cannot: the label is
    # the output column's name, so the second definition would be dropped silently.
    shared = {label: names for label, names in sorted(populations.items()) if len(names) > 1}
    if shared:
        label, names = next(iter(shared.items()))
        raise ValueError(
            f"--population {label} is given {len(names)} definitions ({', '.join(names)}); a profile "
            "evaluates one definition per label, as workload replay does: give each definition its "
            f"own label (--population {label}=..., --population {names[1]}=...)"
        )
    contract = _contract(source, args, loader, populations)
    single = {label: names[0] for label, names in populations.items()}
    parameters = _parameters(args.parameter) or None
    connection, loaded = _open_snapshot(args.snapshot, args.source_table, list(args.valuesets))
    patients = [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT patient_ref FROM resources WHERE patient_ref IS NOT NULL ORDER BY 1"
        ).fetchall()
    ]
    return {
        "connection": connection,
        "close": connection.close,
        "identity": WorkloadIdentity(
            contract.workload.id, contract.workload.version, contract.contract_hash,
            file_snapshot_identity(args.snapshot), tuple(loaded),
            {label: (name,) for label, name in single.items()}, _canonical(parameters),
        ),
        "cql_text": source,
        "library_loader": loader,
        "populations": single,
        "parameters": parameters,
        "patient_ids": patients,
        # PR124-R01: the physical table that was selected (not the ``resources`` view the
        # statement names), the table the value-set loader filled and the URLs it loaded
        # (empty expansions included). A snapshot is not a suite fixture: no fixture files.
        "input_sources": InputSources(
            f"{_SNAPSHOT}.main.{args.source_table}", "valueset_codes", loaded, None
        ),
    }


# -- the commands ------------------------------------------------------------------------


def _inputs(args: argparse.Namespace) -> _Inputs:
    if args.snapshot is not None:
        if args.suite:
            raise ValueError("--suite and --snapshot are different datasets; pass one")
        return _snapshot_inputs(args)
    if args.measure is None:
        raise ValueError("--suite needs --measure ID")
    return _suite_inputs(args.suite, args.measure, args.engine)


def _files_under(path: Path, patterns: tuple[str, ...] = ("*",)) -> list[Path]:
    """``path`` itself, or (a directory) every file below it matching one of ``patterns``."""
    if not path.is_dir():
        return [path]
    return sorted({found for pattern in patterns for found in path.rglob(pattern) if found.is_file()})


def _protected_inputs(args: argparse.Namespace) -> list[Path]:
    """Every file this command READS (PR124-R04): the snapshot, the main library, every CQL
    file under each include directory (a superset of the includes the loader resolves, which
    picks ``<Name>[-<version>].cql`` or ``<version>/<Name>.cql`` below them), every file under
    a ``--valuesets`` directory (the loader reads ``*.json`` and ``*.ndjson`` there), and for
    ``--suite`` the fixture's CQL, its include and value-set files and every file of its test
    directory (the bundles the harness loads)."""
    paths = [p for p in (args.snapshot, args.cql) if p is not None]
    for directory in args.include_dir:
        paths.extend(_files_under(directory, ("*.cql",)))
    for value_set in args.valuesets:
        paths.extend(_files_under(value_set))
    if args.snapshot is None:
        from fhir4ds.dqm.tests.conformance.cli import _discover_measures

        configs = [c for c in _discover_measures(args.suite) if c.id == args.measure]
        if not configs:
            raise ValueError(f"the suite {args.suite!r} has no measure {args.measure!r}")
        config = configs[0]
        paths.append(config.cql_path)
        for directory in config.include_paths:
            paths.extend(_files_under(directory, ("*.cql",)))
        for value_set in config.valueset_paths:
            paths.extend(_files_under(value_set))
        paths.extend(_files_under(config.test_dir))
    return paths


def _refuse_aliasing(outputs: list[Path], inputs: list[Path]) -> None:
    """The workload CLI's contract (resolved path, then inode and device, so relative paths,
    symlinks and hard links are all caught; outputs also against each other), with a message
    for this command's own options."""
    from fhir4ds.cli.workload import OutputPathError, validate_output_paths

    try:
        validate_output_paths(outputs, inputs)
    except OutputPathError as exc:
        raise ValueError(
            f"{exc}; outputs ({', '.join(map(str, outputs))}) are written, inputs are read-only"
        ) from exc


def _check_paths(args: argparse.Namespace) -> None:
    """Refuse an output that aliases an input or another output, before any work and again
    before the artifact is written (the list is complete before the capture starts)."""
    _refuse_aliasing([args.output], _protected_inputs(args))


def _run_capture(args: argparse.Namespace) -> int:
    from fhir4ds.profile.capture import capture_profile

    # ``None``: the user passed no --repeats. Its default is 5, or 0 under --translate-only,
    # which accepts 0 as its ONLY explicit value (the message says so).
    repeats = args.repeats
    if repeats is None:
        repeats = 0 if args.translate_only else 5
    if args.translate_only and repeats != 0:
        raise ValueError("--translate-only plans and executes nothing: it implies --repeats 0, so pass no other --repeats")
    _check_paths(args)
    inputs = _inputs(args)
    connection = inputs.pop("connection")
    close = inputs.pop("close", connection.close)
    try:
        with run_phase():
            profile = capture_profile(
                connection, **inputs, repeats=repeats,
                engine=ENGINES[args.engine], plan=not args.translate_only,
            )
    finally:
        close()
    _check_paths(args)
    write_json_atomic(args.output, json.dumps(profile.to_dict(), sort_keys=True, indent=1) + "\n")
    engine = profile.identity.engine
    print(f"{profile.identity.workload['workload_id']!r} on {engine.mode} engine (DuckDB {engine.duckdb_version}); "
          f"{profile.mapping_status.value}; profile written to {args.output}")
    if profile.error is not None:
        print(f"fhir4ds profile: the statement failed at {profile.error.stage}: "
              f"{profile.error.exception_type}: {profile.error.message[:300]}", file=sys.stderr)
        return 1
    return 0


def _run_report(args: argparse.Namespace) -> int:
    from fhir4ds.profile.report import HTML_NAME, MARKDOWN_NAME, render_reports
    from fhir4ds.profile.schema import Profile

    profile = Profile.from_dict(json.loads(args.profile.read_text(encoding="utf-8")))
    directory = args.output_dir or args.profile.parent
    _refuse_aliasing([directory / MARKDOWN_NAME, directory / HTML_NAME], [args.profile])
    markdown, page = render_reports(profile)
    write_json_atomic(directory / MARKDOWN_NAME, markdown)
    write_json_atomic(directory / HTML_NAME, page)
    print(f"report written to {directory / MARKDOWN_NAME} and {directory / HTML_NAME}")
    return 0


def _read_profile(path: Path) -> Profile:
    from fhir4ds.profile.schema import Profile

    return Profile.from_dict(json.loads(path.read_text(encoding="utf-8")))


def _compare(args: argparse.Namespace) -> int:
    from fhir4ds.profile import bindings
    from fhir4ds.profile.compare import (
        COMPARE_JSON_NAME,
        COMPARE_MARKDOWN_NAME,
        INPUTS_UNVERIFIED,
        compare_profiles,
        render_markdown,
        result_to_dict,
    )

    _refuse_aliasing(
        [args.out / COMPARE_JSON_NAME, args.out / COMPARE_MARKDOWN_NAME], [args.before, args.after]
    )
    comparison = compare_profiles(
        _read_profile(args.before), _read_profile(args.after),
        classify=bindings.classify_results, verify_field=bindings.verify_identity_field,
        before_name=str(args.before), after_name=str(args.after),
    )
    if comparison.refusal is not None:  # PR124-R01: one line per differing input, nothing else
        first = comparison.refusal
        for refusal in comparison.input_refusals or [first]:
            print(f"fhir4ds profile compare: REFUSED, {refusal.field}: {refusal.reason}: "
                  f"{refusal.before} vs {refusal.after}", file=sys.stderr)
        return comparison.exit_code
    for warning in comparison.input_warnings:
        print(f"fhir4ds profile compare: WARNING, {INPUTS_UNVERIFIED}, {warning.field}: "
              f"{warning.before} before, {warning.after} after", file=sys.stderr)
    args.out.mkdir(parents=True, exist_ok=True)
    write_json_atomic(args.out / COMPARE_JSON_NAME, json.dumps(result_to_dict(comparison), sort_keys=True, indent=1) + "\n")
    write_json_atomic(args.out / COMPARE_MARKDOWN_NAME, render_markdown(comparison))
    if comparison.not_comparable is not None:
        print(f"fhir4ds profile compare: not comparable: {comparison.not_comparable}", file=sys.stderr)
        return comparison.exit_code
    equivalence = comparison.equivalence
    print(f"results: {equivalence.statement} (class {equivalence.cls}); "
          f"{len(comparison.warnings)} workload, engine or setting difference(s); "
          f"{INPUTS_UNVERIFIED + '; ' if comparison.inputs_unverified else ''}written to {args.out}")
    return comparison.exit_code


def run(args: argparse.Namespace) -> int:
    """Entry for the top-level ``fhir4ds`` parser."""
    try:
        if args.profile_command == "run":
            return _run_capture(args)
        if args.profile_command == "compare":
            return _compare(args)
        return _run_report(args)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        # The profile files, the CQL and the options are input (exit 2); the
        # capture and a refused write are the run (exit 1).
        return report("fhir4ds profile", exc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fhir4ds profile", description=__doc__)
    configure_parser(parser)
    return run(parser.parse_args(argv))
