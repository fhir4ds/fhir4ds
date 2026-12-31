"""``fhir4ds enrich``: run, compare and measure terminology enrichment."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import duckdb

from fhir4ds.cli.exit_codes import EXIT_RUN_FAILED, InvalidInputError, exit_code_for, run_phase

_RUN_FILES = ("enriched.ndjson", "enrichment_run.json", "conceptmap.json", "findings.json")


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="enrich_command", required=True)

    run = sub.add_parser("run", help="enrich FHIR resources through medterm4ds (opt-in)")
    run.add_argument("--input", required=True, help="FHIR NDJSON or a JSON Bundle")
    run.add_argument("--terminology-db", required=True, help="medterm4ds terminology DuckDB file")
    run.add_argument("--out", required=True, help="output directory")
    run.add_argument(
        "--paths",
        help="Path to a JSON file: resource type -> [coding locations]",
    )
    run.add_argument(
        "--policy",
        help="Path to a JSON file with the enrichment policy (catalogue, "
        "automatic_max_targets, resolve_mode); omitted keys take medterm4ds's defaults, "
        "unknown keys are refused",
    )
    run.add_argument(
        "--no-normalize-formats",
        action="store_true",
        help="send codes exactly as written (default: undotted ICD-10-CM and non-5-4-2 NDC "
        "spellings are normalised for lookup; the source coding is never changed)",
    )

    compare = sub.add_parser("compare", help="before/after report of two enrichment runs")
    compare.add_argument("before")
    compare.add_argument("after")
    compare.add_argument("--out", help="write the report here instead of stdout")

    measure = sub.add_parser("measure", help="precision and coverage against expectations")
    measure.add_argument("run")
    measure.add_argument("expectations")
    measure.add_argument("--out", help="write the numbers here instead of stdout")


def run(args: argparse.Namespace) -> int:
    # Every artifact of this command can carry patient-linked clinical evidence: create
    # it privately whatever the caller's umask, restored on every exit path.
    previous_umask = os.umask(0o077)
    try:
        return _dispatch(args)
    finally:
        os.umask(previous_umask)


def _dispatch(args: argparse.Namespace) -> int:
    try:
        if args.enrich_command == "run":
            return _run(args)
        if args.enrich_command == "compare":
            return _compare(args)
        return _measure(args)
    except (ValueError, OSError, RuntimeError, duckdb.Error) as exc:
        detail = str(exc)
        if isinstance(exc, duckdb.CatalogException):
            # Typed, not matched on text: only a missing catalog object says the
            # file is not a terminology database; an unreadable or absent path is
            # reported by ``open_terminology_engine`` before any query runs.
            detail = (
                f"{getattr(args, 'terminology_db', None)} is not a medterm4ds terminology "
                f"database (a vocabulary table is missing): {detail.splitlines()[0]}"
            )
        if isinstance(exc, duckdb.CatalogException):
            # Decided by type, not by phase: the file the user named is the problem.
            exc = InvalidInputError(detail)
        print(f"enrich: {detail}", file=sys.stderr)
        return _exit_code(exc)


def _exit_code(exc: Exception) -> int:
    from .contract import EnrichmentContractError
    from .service import EnrichmentUnavailable

    # A resource the run needs but cannot use is a failure of the run; every
    # other error is classified by the shared CLI rule (CR2-P-003).
    if isinstance(exc, (EnrichmentContractError, EnrichmentUnavailable)):
        return EXIT_RUN_FAILED
    return exit_code_for(exc)


def _read_resources(path: str) -> list[dict[str, Any]]:
    """The FHIR resources of ``path``: one JSON document (a Bundle or a resource) or NDJSON.

    A Bundle contributes ``entry[].resource``: an empty Bundle has no resources, an entry
    without a ``resource`` contributes nothing, any other entry is an error. NDJSON is one
    resource per non-blank line. The whole file is parsed before anything is returned, so
    a malformed line late in the file publishes nothing.
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        document = None
        if _starts_a_pretty_document(text):
            raise _unreadable(path, text) from None
    if isinstance(document, dict) and document.get("resourceType") == "Bundle":
        documents = _bundle_resources(path, document)
    elif document is not None:
        documents = [document]
    else:
        documents = []
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                documents.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}: line {number} is not JSON: {exc.msg}") from exc
    resources: list[dict[str, Any]] = []
    for document in documents:
        if not isinstance(document, dict) or not isinstance(document.get("resourceType"), str):
            raise ValueError(f"{path}: every entry must be a FHIR resource with a resourceType")
        resources.append(document)
    if not resources:
        raise ValueError(f"{path}: no FHIR resources found")
    return resources


def _starts_a_pretty_document(text: str) -> bool:
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first in ("{", "[")


def _unreadable(path: str, text: str) -> ValueError:
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        return ValueError(
            f"{path}: not one JSON document ({exc.msg} at line {exc.lineno} column "
            f"{exc.colno}) and not NDJSON: a multi-line document must be complete, with "
            "nothing after it"
        )
    raise AssertionError("unreachable: the document failed to parse a moment ago")


def _bundle_resources(path: str, bundle: dict[str, Any]) -> list[Any]:
    if "entry" in bundle and not isinstance(bundle["entry"], list):
        raise ValueError(f"{path}: Bundle.entry must be a list")
    documents = []
    for index, entry in enumerate(bundle.get("entry", [])):
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: Bundle.entry[{index}] must be an object")
        if entry.get("resource") is not None:
            documents.append(entry["resource"])
    return documents


def _run(args: argparse.Namespace) -> int:
    from .apply import enrich_resources
    from .collect import CODING_PATHS
    from .concept_map import build_concept_map
    from .findings import neutral_findings
    from .normalize import policy_from_dict
    from .publish import publish_files, refuse_aliases
    from .service import MedtermEnricher, MedtermStrategyEngine, open_terminology_engine

    paths = CODING_PATHS
    if args.paths:
        raw = json.loads(Path(args.paths).read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not all(
            isinstance(k, str) and isinstance(v, list) and all(isinstance(p, str) for p in v)
            for k, v in raw.items()
        ):
            raise ValueError("--paths must map a resource type to a list of coding locations")
        paths = {k: tuple(v) for k, v in raw.items()}
    # Everything that can be refused is refused before the output directory is touched.
    policy_data = _read_json(args.policy) if args.policy else None
    policy = policy_from_dict(policy_data) if policy_data is not None else None
    resources = _read_resources(args.input)
    out = Path(args.out)
    refuse_aliases(out, list(_inputs(args.input, args.policy, args.terminology_db, args.paths)))
    # Opening the terminology file the user named is still input validation
    # (CR2-P-003: a file that is not a terminology database is exit 2).
    engine = open_terminology_engine(args.terminology_db)
    with run_phase():
        enricher = MedtermEnricher(engine, policy=policy)
        result = enrich_resources(
            resources,
            enricher,
            paths=paths,
            normalize_formats=not args.no_normalize_formats,
            policy_data=policy_data,
            strategy_engine=MedtermStrategyEngine(engine),
        )
        publish_files(
            Path(args.out),
            {
                "enriched.ndjson": "".join(json.dumps(r, sort_keys=True) + "\n" for r in resources),
                "enrichment_run.json": _json(result.to_dict()),
                "conceptmap.json": _json(build_concept_map(result)),
                "findings.json": _json({"schema_version": 1, "findings": neutral_findings(result)}),
            },
        )
        print(
            json.dumps({"out": str(args.out), "files": list(_RUN_FILES), **result.counters()}, indent=2)
        )
        return 0


def _compare(args: argparse.Namespace) -> int:
    # ``from .compare import ...`` would bind the SUBMODULE as the package's
    # ``compare`` attribute and shadow the lazily exported function of the same
    # name (QA-D11-001); import the module and take the function from it.
    from . import compare as _compare_module
    from .records import EnrichmentRun

    report = _compare_module.compare_runs(
        EnrichmentRun.from_dict(_read_json(args.before)),
        EnrichmentRun.from_dict(_read_json(args.after)),
    )
    return _emit(report, args.out, _inputs(args.before, args.after))


def _measure(args: argparse.Namespace) -> int:
    from . import precision as _precision_module
    from .records import EnrichmentRun

    expectations = _read_json(args.expectations)
    if not isinstance(expectations, dict):
        raise ValueError("expectations must be a JSON object")
    return _emit(
        _precision_module.measure(EnrichmentRun.from_dict(_read_json(args.run)), expectations),
        args.out,
        _inputs(args.run, args.expectations),
    )


def _inputs(*paths: str | None) -> tuple[Path, ...]:
    return tuple(Path(path) for path in paths if path)


def _read_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _emit(report: dict[str, Any], out: str | None, protected: tuple[Path, ...]) -> int:
    if out:
        from .publish import write_private_file

        write_private_file(Path(out), _json(report), protected=protected)
        print(out)
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0
