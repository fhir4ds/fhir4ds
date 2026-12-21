"""``fhir4ds enrich``: run, compare and measure terminology enrichment."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import duckdb

_RUN_FILES = ("enriched.ndjson", "enrichment_run.json", "conceptmap.json", "findings.json")


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="enrich_command", required=True)

    run = sub.add_parser("run", help="enrich FHIR resources through medterm4ds (opt-in)")
    run.add_argument("--input", required=True, help="FHIR NDJSON or a JSON Bundle")
    run.add_argument("--terminology-db", required=True, help="medterm4ds terminology DuckDB file")
    run.add_argument("--out", required=True, help="output directory")
    run.add_argument("--paths", help="JSON object: resource type -> [coding locations]")
    run.add_argument(
        "--policy",
        help="JSON file with the enrichment policy (catalogue, automatic_max_targets, "
        "resolve_mode); omitted keys take medterm4ds's defaults",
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
    try:
        if args.enrich_command == "run":
            return _run(args)
        if args.enrich_command == "compare":
            return _compare(args)
        return _measure(args)
    except (ValueError, OSError, RuntimeError, duckdb.Error) as exc:
        detail = str(exc)
        if isinstance(exc, duckdb.Error) and "does not exist" in detail:
            detail = (
                f"{args.terminology_db} is not a medterm4ds terminology database "
                f"(a vocabulary table is missing): {detail.splitlines()[0]}"
            )
        print(f"enrich: {detail}", file=sys.stderr)
        return 1 if isinstance(exc, duckdb.Error) else _exit_code(exc)


def _exit_code(exc: Exception) -> int:
    from .contract import EnrichmentContractError
    from .service import EnrichmentUnavailable

    return 1 if isinstance(exc, (EnrichmentContractError, EnrichmentUnavailable)) else 2


def _read_resources(path: str) -> list[dict[str, Any]]:
    lines = [line for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    first = json.loads(lines[0]) if lines else None
    documents: list[Any]
    if isinstance(first, dict) and first.get("resourceType") == "Bundle":
        documents = first.get("entry")  # a Bundle is one JSON document per file
        if not isinstance(documents, list):
            raise ValueError(f"{path}: the Bundle has no entry list")
        documents = [
            entry.get("resource") if isinstance(entry, dict) else entry for entry in documents
        ]
    else:
        documents = [json.loads(line) for line in lines]
    resources: list[dict[str, Any]] = []
    for document in documents:
        if not isinstance(document, dict) or not isinstance(document.get("resourceType"), str):
            raise ValueError(f"{path}: every entry must be a FHIR resource with a resourceType")
        resources.append(document)
    if not resources:
        raise ValueError(f"{path}: no FHIR resources found")
    return resources


def _run(args: argparse.Namespace) -> int:
    from .apply import enrich_resources
    from .collect import CODING_PATHS
    from .concept_map import build_concept_map
    from .findings import neutral_findings
    from .normalize import policy_from_dict
    from .service import MedtermEnricher, open_terminology_engine

    paths = CODING_PATHS
    if args.paths:
        raw = json.loads(Path(args.paths).read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not all(
            isinstance(k, str) and isinstance(v, list) and all(isinstance(p, str) for p in v)
            for k, v in raw.items()
        ):
            raise ValueError("--paths must map a resource type to a list of coding locations")
        paths = {k: tuple(v) for k, v in raw.items()}
    resources = _read_resources(args.input)
    policy = policy_from_dict(_read_json(args.policy)) if args.policy else None
    enricher = MedtermEnricher(open_terminology_engine(args.terminology_db), policy=policy)
    result = enrich_resources(
        resources, enricher, paths=paths, normalize_formats=not args.no_normalize_formats
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "enriched.ndjson").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in resources), encoding="utf-8"
    )
    _write_json(out / "enrichment_run.json", result.to_dict())
    _write_json(out / "conceptmap.json", build_concept_map(result))
    _write_json(out / "findings.json", {"schema_version": 1, "findings": neutral_findings(result)})
    print(json.dumps({"out": str(out), "files": list(_RUN_FILES), **result.counters()}, indent=2))
    return 0


def _compare(args: argparse.Namespace) -> int:
    from .compare import compare_runs
    from .records import EnrichmentRun

    report = compare_runs(
        EnrichmentRun.from_dict(_read_json(args.before)),
        EnrichmentRun.from_dict(_read_json(args.after)),
    )
    return _emit(report, args.out)


def _measure(args: argparse.Namespace) -> int:
    from .measure import measure
    from .records import EnrichmentRun

    expectations = _read_json(args.expectations)
    if not isinstance(expectations, dict):
        raise ValueError("expectations must be a JSON object")
    return _emit(measure(EnrichmentRun.from_dict(_read_json(args.run)), expectations), args.out)


def _read_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _emit(report: dict[str, Any], out: str | None) -> int:
    if out:
        _write_json(Path(out), report)
        print(out)
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0
