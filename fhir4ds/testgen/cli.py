"""``fhir4ds testgen`` — decision coverage, candidate generation and replay.

Verbs (AMUX-309, plan §5.7):

- ``coverage``  — which CQL decisions the supplied fixtures exercise;
- ``generate``  — bounded, seeded candidate fixtures for every coverage gap;
- ``replay``    — re-apply recorded edits to the seeds and re-check results.

Output is JSON on stdout (schema 1); exit 0 success, 1 failures/mismatches,
2 invalid input.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any

from .coverage import compute
from .decisionpoints import DecisionPointSet, extract_from_measure_workspace
from .generate import GenerateOptions, RunEvaluator, generate_candidates, reidentify
from .mutations import Edit, Fixture, apply_edits
from .records import write_candidate_fixture, write_candidates_json, write_tests_json

_NON_DATA_TYPES = frozenset({"Bundle", "MeasureReport"})


# -- loading --------------------------------------------------------------


def _add_resource(fixture: dict[str, dict[str, Any]], resource: Any) -> None:
    if not isinstance(resource, dict):
        return
    if resource.get("resourceType") in _NON_DATA_TYPES or not resource.get("id"):
        return
    fixture[str(resource["id"])] = resource


def _owner_patient_id(resource: Any) -> str | None:
    """The patient a resource belongs to: itself for a Patient, else its subject."""
    if not isinstance(resource, dict):
        return None
    if resource.get("resourceType") == "Patient":
        return str(resource.get("id")) if resource.get("id") else None
    for key in ("subject", "patient", "beneficiary"):
        reference = (
            (resource.get(key) or {}).get("reference")
            if isinstance(resource.get(key), dict)
            else None
        )
        if isinstance(reference, str) and reference.startswith("Patient/"):
            return reference.split("/", 1)[1]
    return None


def _fixture_patient_id(fixture: Fixture) -> str | None:
    for rid, resource in sorted(fixture.items()):
        if resource.get("resourceType") == "Patient":
            return str(resource.get("id") or rid)
    return None


def load_fixtures(paths: list[str]) -> tuple[dict[str, Fixture], list[str]]:
    """Load per-patient fixtures from files or directories.

    Accepted layouts: NDJSON (one file = one or more patients, split by the
    Patient each resource's ``subject`` names when several), transaction
    Bundles (unpacked; Bundle and MeasureReport entries dropped), and
    one-resource-per-file directories (MADiE ``tests/<patientId>/``).
    """
    files: list[Path] = []
    for entry in paths:
        path = Path(entry)
        if path.is_dir():
            # followlinks: fixture directories are often symlinked into a workspace
            for root, _dirs, names in os.walk(path, followlinks=True):
                files.extend(
                    Path(root) / name
                    for name in sorted(names)
                    if name.endswith((".json", ".ndjson"))
                )
        else:
            files.append(path)

    groups: dict[str, Fixture] = {}
    skipped: list[str] = []
    for path in files:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
            if path.suffix == ".ndjson":
                buckets: dict[str, Fixture] = {}
                for line in text.splitlines():
                    if not line.strip():
                        continue
                    resource = json.loads(line)
                    owner = _owner_patient_id(resource)
                    if owner is None:
                        skipped.append(
                            f"{path}: {resource.get('resourceType', 'resource')}/"
                            f"{resource.get('id', '?')} has no patient reference"
                        )
                        continue
                    _add_resource(buckets.setdefault(owner, {}), resource)
                for owner, fixture in buckets.items():
                    groups[owner] = fixture
            else:
                document = json.loads(text)
                if isinstance(document, dict) and document.get("resourceType") == "Bundle":
                    fixture = {}
                    for entry_resource in document.get("entry") or []:
                        _add_resource(fixture, (entry_resource or {}).get("resource"))
                    groups[path.stem] = fixture
                else:
                    _add_resource(groups.setdefault(f"dir:{path.parent}", {}), document)
        except (OSError, json.JSONDecodeError, AttributeError, TypeError) as exc:
            skipped.append(f"{path}: {exc}")

    fixtures: dict[str, Fixture] = {}
    for key, fixture in groups.items():
        if not fixture:
            continue
        patient_id = _fixture_patient_id(fixture)
        if patient_id is None:
            skipped.append(f"{key}: no Patient resource")
            continue
        fixtures[patient_id] = fixture
    return fixtures, skipped


def load_valuesets(paths: list[str] | None) -> list[dict[str, Any]]:
    """ValueSet resources from JSON files, NDJSON files or directories."""
    valuesets: list[dict[str, Any]] = []
    files: list[Path] = []
    for entry in paths or []:
        path = Path(entry)
        if path.is_dir():
            files.extend(sorted(p for p in path.rglob("*.json") if p.is_file()))
        else:
            files.append(path)
    for path in files:
        text = path.read_text(encoding="utf-8-sig")
        documents = (
            [json.loads(line) for line in text.splitlines() if line.strip()]
            if path.suffix == ".ndjson"
            else [json.loads(text)]
        )
        valuesets.extend(
            d for d in documents if isinstance(d, dict) and d.get("resourceType") == "ValueSet"
        )
    return valuesets


def referenced_valueset_urls(sources: dict[str, str]) -> set[str]:
    """URLs of the value sets the libraries declare (parsed, not pattern-matched)."""
    from fhir4ds.cql.parser import parse_cql

    urls: set[str] = set()
    for source in sources.values():
        for definition in parse_cql(source).valuesets:
            if definition.id:
                urls.add(str(definition.id).split("|", 1)[0])
    return urls


def narrow_valuesets(valuesets: list[dict[str, Any]], urls: set[str]) -> list[dict[str, Any]]:
    """Keep only the declared value sets: loading terminology dominates run time."""
    return [v for v in valuesets if str(v.get("url", "")).split("|", 1)[0] in urls]


def _load_include_sources(include_dirs: list[str] | None) -> dict[str, str]:
    sources: dict[str, str] = {}
    for directory in include_dirs or []:
        for path in sorted(Path(directory).glob("*.cql")):
            sources[path.stem] = path.read_text(encoding="utf-8")
    return sources


def _json_object(raw: str | None, name: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--{name} is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"--{name} must be a JSON object")
    return value


def _iso_date(raw: str | None, name: str) -> date | None:
    if raw is None:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"--{name} must be YYYY-MM-DD: {exc}") from exc


# -- parser ---------------------------------------------------------------


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--library", required=True, help="main CQL library")
    parser.add_argument(
        "--include-dir", action="append", default=[], help="directory of included .cql files"
    )
    parser.add_argument(
        "--data", action="append", default=[], help="NDJSON, Bundle JSON or a directory of fixtures"
    )
    parser.add_argument("--valueset", action="append", default=[], help="ValueSet JSON/NDJSON")
    parser.add_argument("--parameters", help="JSON object of CQL parameters")
    parser.add_argument(
        "--populations", help='JSON object label -> define, e.g. {"ipp": "Initial Population"}'
    )
    parser.add_argument("--period-start", help="measurement period start (YYYY-MM-DD)")
    parser.add_argument("--period-end", help="measurement period end (YYYY-MM-DD)")
    parser.add_argument(
        "--max-seeds",
        type=int,
        default=25,
        help="seed patients to load, in id order (bounded search)",
    )


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(command="testgen")
    verbs = parser.add_subparsers(dest="verb", required=True)

    coverage = verbs.add_parser("coverage", help="report which decisions the fixtures exercise")
    _common(coverage)
    coverage.add_argument("--out", help="write the coverage report here instead of stdout")

    generate = verbs.add_parser(
        "generate", help="propose candidate fixtures for every coverage gap"
    )
    _common(generate)
    generate.add_argument("--out", required=True, help="output directory")
    generate.add_argument("--seed", type=int, default=20261219)
    generate.add_argument("--max-per-gap", type=int, default=3)
    generate.add_argument("--max-total", type=int, default=200)
    generate.add_argument(
        "--exclusion-template", help="Condition JSON used by add_exclusion_condition"
    )

    replay = verbs.add_parser("replay", help="re-apply recorded edits and re-check the results")
    _common(replay)
    replay.add_argument("--candidates", required=True, help="candidates.json from a generate run")
    replay.add_argument("--out", required=True, help="output directory for the replay report")


# -- shared setup ---------------------------------------------------------


class _Setup:
    def __init__(self, args: argparse.Namespace) -> None:
        from fhir4ds.operations.envelopes import LibraryText

        library_path = Path(args.library)
        if not library_path.exists():
            raise ValueError(f"library not found: {args.library}")
        self.main = LibraryText(
            name=library_path.stem, text=library_path.read_text(encoding="utf-8")
        )
        self.includes = [
            LibraryText(name=name, text=text)
            for name, text in sorted(_load_include_sources(args.include_dir).items())
        ]
        self.points: DecisionPointSet = extract_from_measure_workspace(
            self.main.text,
            {lib.name: lib.text for lib in self.includes},
            main_name=self.main.name,
            populations=_json_object(args.populations, "populations") or {},
        )
        self.populations = _json_object(args.populations, "populations") or {}
        loaded, self.skipped = load_fixtures(args.data)
        # Bounded search: at most --max-seeds seed patients, in id order.
        # Replay is not a search: it must hold every seed a candidate names.
        limit = None if args.verb == "replay" else getattr(args, "max_seeds", None)
        self.fixtures_total = len(loaded)
        self.fixtures = dict(sorted(loaded.items())[:limit])
        self.skipped = [
            *self.skipped,
            *(
                []
                if limit is None or len(loaded) <= limit
                else [f"{len(loaded) - limit} further patients not loaded (--max-seeds {limit})"]
            ),
        ]
        sources = {self.main.name: self.main.text, **{lib.name: lib.text for lib in self.includes}}
        self.valuesets = narrow_valuesets(
            load_valuesets(args.valueset), referenced_valueset_urls(sources)
        )
        self.options = GenerateOptions(
            period_start=_iso_date(args.period_start, "period-start"),
            period_end=_iso_date(args.period_end, "period-end"),
            parameters=_json_object(args.parameters, "parameters"),
            exclusion_template=(
                json.loads(Path(args.exclusion_template).read_text(encoding="utf-8"))
                if getattr(args, "exclusion_template", None)
                else None
            ),
            seed=args.seed if hasattr(args, "seed") else 20261219,
            max_per_gap=args.max_per_gap if hasattr(args, "max_per_gap") else 3,
            max_total=args.max_total if hasattr(args, "max_total") else 200,
        )
        if not self.fixtures:
            raise ValueError("no fixtures loaded from --data")

    def fixture_summary(self) -> dict[str, Any]:
        return {
            "loaded": self.fixtures_total,
            "used": len(self.fixtures),
            "valuesets": len(self.valuesets),
            "skipped": self.skipped,
        }


# -- verbs ----------------------------------------------------------------


def run_coverage(args: argparse.Namespace) -> int:
    setup = _Setup(args)
    observations = []
    errors: list[dict[str, str]] = []
    with RunEvaluator(
        setup.points,
        setup.main,
        setup.includes,
        populations=setup.populations,
        valuesets=setup.valuesets,
        parameters=setup.options.parameters,
    ) as evaluator:
        evaluator.load(setup.fixtures)
        for patient_id in sorted(setup.fixtures):
            _, observation, diagnostics = evaluator.observe(patient_id)
            if diagnostics:
                errors.append({"patient_id": patient_id, "diagnostics": diagnostics[:5]})
                continue
            observations.append(observation)
    report = compute(setup.points, observations).to_dict()
    report["fixtures"] = setup.fixture_summary()
    report["errors"] = errors
    _emit(report, args.out)
    if errors:
        print(
            f"ERROR: {len(errors)} of {len(setup.fixtures)} patients failed to evaluate; "
            "see 'errors' in the report",
            file=sys.stderr,
        )
        return 1
    return 0


def run_generate(args: argparse.Namespace) -> int:
    setup = _Setup(args)
    result = generate_candidates(
        setup.points,
        setup.fixtures,
        setup.main,
        setup.includes,
        populations=setup.populations,
        valuesets=setup.valuesets,
        options=setup.options,
    )
    out = Path(args.out)
    candidates = list(result.candidates)
    write_candidates_json(candidates, out / "candidates.json")
    errors = list(result.errors)
    _write_json(out / "coverage_before.json", result.coverage_before.to_dict())
    _write_json(out / "coverage_after.json", result.coverage_after.to_dict())
    cases = write_tests_json(candidates, setup.populations, out / "tests.json")
    for candidate in candidates:
        fixture = result.fixtures.get(candidate.patient_id)
        if fixture is not None:
            write_candidate_fixture(candidate, fixture, out / "fixtures")
    summary = {
        "schema": 1,
        "ok": True,
        "out": str(out),
        "stats": result.stats.to_dict(),
        "verify_cases": cases,
        "coverage_before": result.coverage_before.to_dict()["header"],
        "coverage_after": result.coverage_after.to_dict()["header"],
        "fixtures": setup.fixture_summary(),
        "decision_points": len(setup.points.points),
        "errors": [{"patient_id": pid, "diagnostics": d[:5]} for pid, d in result.errors],
    }
    print(json.dumps(summary, indent=2))
    if errors and len(errors) == len(setup.fixtures):
        print(
            f"ERROR: every seed patient failed to evaluate ({len(errors)}); see 'errors'",
            file=sys.stderr,
        )
        return 1
    return 0


def run_replay(args: argparse.Namespace) -> int:
    setup = _Setup(args)
    document = json.loads(Path(args.candidates).read_text(encoding="utf-8"))
    raw_candidates = document.get("candidates") if isinstance(document, dict) else document
    if not isinstance(raw_candidates, list) or not all(isinstance(c, dict) for c in raw_candidates):
        raise ValueError("--candidates must hold a JSON object with a 'candidates' list of objects")
    outcomes: list[dict[str, Any]] = []
    mismatches = 0
    with RunEvaluator(
        setup.points,
        setup.main,
        setup.includes,
        populations=setup.populations,
        valuesets=setup.valuesets,
        parameters=setup.options.parameters,
    ) as evaluator:
        for raw in raw_candidates:
            outcome = _replay_one(evaluator, setup, raw)
            mismatches += outcome["result"] in ("error", "mismatch")
            outcomes.append(outcome)
    report = {
        "schema": 1,
        "ok": mismatches == 0,
        "replayed": len(outcomes),
        "mismatches": mismatches,
        "outcomes": outcomes,
    }
    _write_json(Path(args.out) / "replay.json", report)
    print(json.dumps({k: report[k] for k in ("schema", "ok", "replayed", "mismatches")}, indent=2))
    return 0 if mismatches == 0 else 1


def _replay_one(evaluator: RunEvaluator, setup: _Setup, raw: dict[str, Any]) -> dict[str, Any]:
    outcome: dict[str, Any] = {"id": raw.get("id"), "patient_id": raw.get("patient_id")}
    seed = setup.fixtures.get(raw.get("seed_patient_id"))
    if seed is None or raw.get("status") != "needs_review":
        outcome["result"] = "skipped"
        return outcome
    edits = tuple(_edit(e) for e in raw.get("edits", []))
    try:
        fixture = deepcopy(seed)
        apply_edits(fixture, edits)
        reidentify(fixture, raw["seed_patient_id"], raw["patient_id"])
    except (KeyError, IndexError, ValueError) as exc:
        outcome["result"] = "error"
        outcome["detail"] = str(exc)
        return outcome
    observed, _, diagnostics = evaluator.observe(raw["patient_id"], fixture)
    if diagnostics:
        outcome["result"] = "error"
        outcome["detail"] = diagnostics[0]
    elif observed == raw.get("observed"):
        outcome["result"] = "ok"
    else:
        outcome["result"] = "mismatch"
        outcome["expected"] = raw.get("observed")
        outcome["actual"] = observed
    return outcome


def _edit(raw: dict[str, Any]) -> Edit:
    return Edit(
        resource_id=raw["resource_id"],
        pointer=raw["pointer"],
        before=raw.get("before"),
        after=raw.get("after"),
    )


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def _emit(payload: Any, out: str | None) -> None:
    text = json.dumps(payload, indent=2, default=str)
    if out:
        _write_json(Path(out), payload)
    else:
        print(text)


def run(args: argparse.Namespace) -> int:
    try:
        if args.verb == "coverage":
            return run_coverage(args)
        if args.verb == "generate":
            return run_generate(args)
        return run_replay(args)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
