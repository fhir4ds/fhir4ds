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
from typing import TYPE_CHECKING, Any

from fhir4ds.cql.errors import CQLError
from fhir4ds.cli.exit_codes import report, run_phase

from .coverage import compute
from .decisionpoints import DecisionPointSet, extract_from_measure_workspace
from .generate import GenerateOptions, RunEvaluator, generate_candidates, reidentify
from .mutations import Edit, Fixture, apply_edits, reference_identity
from .records import (
    candidate_id,
    fixture_digest,
    write_candidate_fixture,
    write_candidates_json,
    write_tests_json,
)

if TYPE_CHECKING:
    from fhir4ds.operations.envelopes import LibraryText

_NON_DATA_TYPES = frozenset({"Bundle", "MeasureReport"})


# -- loading --------------------------------------------------------------


def _add_resource(fixture: Fixture, resource: dict[str, Any]) -> None:
    """Keep bare keys for unique ids and qualified keys for type collisions."""
    rid, kind = str(resource["id"]), str(resource["resourceType"])
    qualified = f"{kind}/{rid}"
    if rid in fixture and fixture[rid]["resourceType"] != kind:
        old = fixture.pop(rid)
        fixture[f"{old['resourceType']}/{rid}"] = old
    key = qualified if any(k.endswith(f"/{rid}") for k in fixture) else rid
    if key in fixture and fixture[key] != resource:
        raise ValueError(f"conflicting fixture resources for {qualified}")
    fixture[key] = resource


def _owner_patient_id(resource: dict[str, Any]) -> str | None:
    if resource.get("resourceType") == "Patient":
        return str(resource["id"])
    from fhir4ds.cql.loader.fhir_loader import _patient_id_from_reference

    for key in ("subject", "patient", "beneficiary", "for"):
        value = resource.get(key)
        for element in value if isinstance(value, list) else [value]:
            reference = element.get("reference") if isinstance(element, dict) else None
            if isinstance(reference, str) and (patient_id := _patient_id_from_reference(reference)):
                return patient_id
    return None


def _references(node: Any):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "reference" and isinstance(value, str):
                yield value
            else:
                yield from _references(value)
    elif isinstance(node, list):
        for value in node:
            yield from _references(value)


def _bundle_resources(document: dict[str, Any]) -> list[dict[str, Any]]:
    entries = document.get("entry") or []
    aliases = {
        entry["fullUrl"]: f"{entry['resource']['resourceType']}/{entry['resource']['id']}"
        for entry in entries
        if entry.get("fullUrl")
        and isinstance(entry.get("resource"), dict)
        and entry["resource"].get("resourceType")
        and entry["resource"].get("id")
    }

    def rewrite(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: (
                    aliases.get(value, value)
                    if key == "reference" and isinstance(value, str)
                    else rewrite(value)
                )
                for key, value in node.items()
            }
        if isinstance(node, list):
            return [rewrite(value) for value in node]
        return node

    return [rewrite(entry.get("resource")) for entry in entries]


def load_fixtures(paths: list[str]) -> tuple[dict[str, Fixture], list[str]]:
    """Assemble patients across files, preserving typed identity and shared references."""
    files: list[Path] = []
    seen_dirs: set[Path] = set()
    for entry in paths:
        path = Path(entry)
        if not path.exists():
            # An explicitly named input that is not there is invalid input,
            # never an empty fixture set (the command used to exit 0).
            raise ValueError(f"fixture path not found: {path}")
        if path.is_dir():
            for root, dirs, names in os.walk(path, followlinks=True):
                resolved = Path(root).resolve()
                if resolved in seen_dirs:
                    dirs[:] = []
                    continue
                seen_dirs.add(resolved)
                dirs.sort()
                files.extend(
                    Path(root) / name
                    for name in sorted(names)
                    if name.endswith((".json", ".ndjson"))
                )
        else:
            files.append(path)

    fixtures: dict[str, Fixture] = {}
    group_owners: dict[str, set[str]] = {}
    unowned: list[tuple[str, Path, dict[str, Any]]] = []
    records: list[tuple[str, Path, dict[str, Any]]] = []
    case_patients: dict[str, set[str]] = {}
    skipped: list[str] = []
    for path in sorted(set(files)):
        if not path.is_file():
            skipped.append(f"{path}: file not found")
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
            group = str(path.parent)
            if path.suffix == ".ndjson":
                # NDJSON can be partitioned by resource type or patient.
                group = str(path)
                resources = [json.loads(line) for line in text.splitlines() if line.strip()]
            else:
                document = json.loads(text)
                if isinstance(document, dict) and document.get("resourceType") == "Bundle":
                    group = str(path)
                    resources = _bundle_resources(document)
                else:
                    resources = [document]
        except (OSError, json.JSONDecodeError, AttributeError, TypeError) as exc:
            # Reported on stderr as well as in the report: a seed that cannot be
            # read narrows the coverage denominator and must not do so silently.
            skipped.append(f"{path}: {exc}")
            print(f"testgen: skipping unreadable fixture {path}: {exc}", file=sys.stderr)
            continue
        for resource in resources:
            if (
                not isinstance(resource, dict)
                or not resource.get("resourceType")
                or not resource.get("id")
            ):
                skipped.append(f"{path}: resource missing resourceType or id")
                continue
            if resource["resourceType"] in _NON_DATA_TYPES:
                continue
            records.append((group, path, resource))
            if path.suffix != ".ndjson" and resource["resourceType"] == "Patient":
                case_patients.setdefault(group, set()).add(str(resource["id"]))

    for group, path, resource in records:
        # A single-patient authored case can intentionally contain resources
        # referencing another patient. Keep that evidence in its input case.
        patients = case_patients.get(group, set())
        owner = next(iter(patients)) if len(patients) == 1 else _owner_patient_id(resource)
        if owner is None:
            unowned.append((group, path, resource))
        else:
            _add_resource(fixtures.setdefault(owner, {}), resource)
            group_owners.setdefault(group, set()).add(owner)

    # Ownerless rows in a single-patient fixture directory/bundle belong to
    # that fixture. Other shared rows are pulled in via typed references.
    used: set[int] = set()
    shared: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for index, (group, _, resource) in enumerate(unowned):
        owners = group_owners.get(group, set())
        if len(owners) == 1:
            _add_resource(fixtures[next(iter(owners))], resource)
            used.add(index)
        key = f"{resource['resourceType']}/{resource['id']}"
        shared.setdefault(key, []).append((index, resource))
    for owner, fixture in list(fixtures.items()):
        if not any(
            r.get("resourceType") == "Patient" and r.get("id") == owner for r in fixture.values()
        ):
            skipped.append(f"{owner}: no Patient resource")
            del fixtures[owner]
            continue
        seen: set[str] = set()
        pending = list(fixture.values())
        while pending:
            for reference in _references(pending.pop()):
                identity = reference_identity(reference)
                if identity is not None:
                    reference = "/".join(identity)
                if reference in seen:
                    continue
                seen.add(reference)
                if any(f"{r['resourceType']}/{r['id']}" == reference for r in fixture.values()):
                    continue
                for index, resource in shared.get(reference, []):
                    _add_resource(fixture, resource)
                    pending.append(resource)
                    used.add(index)
    for index, (_, path, resource) in enumerate(unowned):
        if index not in used:
            skipped.append(
                f"{path}: {resource['resourceType']}/{resource['id']} has no patient reference"
            )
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


def _load_include_sources(
    main_text: str, main_name: str, include_dirs: list[str]
) -> list[LibraryText]:
    """The libraries of ``main``'s include closure, transitive, as the product resolves them.

    Each include is resolved by the identifier the library names (qualified or
    not): the include directories' ``<Name>.cql`` files first, as explicit
    copies; then the bundled standard libraries. Only referenced libraries are
    read, so an unrelated file in a directory is never parsed. A referenced
    include that does not parse or cannot be found is an error naming it.
    """
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.operations.library_sources import (
        DirectoryLibrarySource,
        LibraryParseError,
        _load_bundled,
        library_name_candidates,
    )

    source = DirectoryLibrarySource(include_dirs)
    seen: set[str] = set()
    stack = [(parse_cql(main_text), main_name)]
    while stack:
        library, includer = stack.pop()
        for include in library.includes:
            alias = include.alias or include.path
            if alias in seen:
                continue
            seen.add(alias)
            try:
                resolved = source(include.path)
            except LibraryParseError as exc:
                raise ValueError(f"{includer!r}: {exc}") from exc
            if resolved is None:
                resolved = next(
                    (lib for lib in map(_load_bundled, library_name_candidates(include.path)) if lib),
                    None,
                )
            if resolved is None:
                names = ", ".join(f"{n}.cql" for n in library_name_candidates(include.path))
                raise ValueError(
                    f"{includer!r} includes library '{include.path}' (alias '{alias}') but it "
                    f"was not found: looked for {names} in {[str(d) for d in source.directories]} "
                    "and among the bundled libraries"
                )
            stack.append((resolved, alias))
    return list(source.texts.values())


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
        main_text = library_path.read_text(encoding="utf-8")
        self.main = LibraryText(name=library_path.stem, text=main_text)
        self.includes = sorted(
            _load_include_sources(main_text, self.main.name, args.include_dir),
            key=lambda lib: lib.name,
        )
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
                _exclusion_template(Path(args.exclusion_template))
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
    with run_phase():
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
    with run_phase():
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
            "ok": not errors,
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
        if errors:
            print(
                f"ERROR: {len(errors)} seed or candidate evaluations failed; see 'errors'",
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
    with run_phase():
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
            "replayed": sum(outcome["result"] != "skipped" for outcome in outcomes),
            "mismatches": mismatches,
            "outcomes": outcomes,
        }
        _write_json(Path(args.out) / "replay.json", report)
        print(json.dumps({k: report[k] for k in ("schema", "ok", "replayed", "mismatches")}, indent=2))
        return 0 if mismatches == 0 else 1


def _replay_one(evaluator: RunEvaluator, setup: _Setup, raw: dict[str, Any]) -> dict[str, Any]:
    outcome: dict[str, Any] = {"id": raw.get("id"), "patient_id": raw.get("patient_id")}
    seed = setup.fixtures.get(raw.get("seed_patient_id"))
    if raw.get("status") == "blocked":
        outcome["result"] = "skipped"
        return outcome
    if seed is None or raw.get("status") != "needs_review":
        outcome.update(
            result="error", detail="missing seed fixture or unsupported candidate status"
        )
        return outcome
    try:
        edits = tuple(_edit(e) for e in raw["edits"])
        if candidate_id(fixture_digest(seed), raw["mutation"], edits) != raw["id"]:
            raise ValueError("candidate seed or recorded edits changed")
        fixture = deepcopy(seed)
        apply_edits(fixture, edits)
        reidentify(fixture, raw["seed_patient_id"], raw["patient_id"])
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        outcome["result"] = "error"
        outcome["detail"] = str(exc)
        return outcome
    observed, observation, diagnostics = evaluator.observe(raw["patient_id"], fixture)
    if diagnostics:
        outcome["result"] = "error"
        outcome["detail"] = diagnostics[0]
    elif observed == raw.get("observed") and all(
        dp_id in observation.statuses
        and str(observation.statuses[dp_id]).startswith("exercised")
        == raw.get("intended_exercised")
        for dp_id in raw.get("intended_decision_ids", [])
    ):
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


def _exclusion_template(path: Path) -> dict[str, Any]:
    """The exclusion template: a JSON object with a ``resourceType``.

    Raises ``ValueError`` naming ``path`` for text that is not JSON and for a
    document that is not a resource object (a list used to surface as an
    ``AttributeError`` deep inside the mutation).
    """
    try:
        template = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"exclusion template {path} is not JSON: {exc.msg}") from exc
    if not isinstance(template, dict) or not isinstance(template.get("resourceType"), str):
        raise ValueError(
            f"exclusion template {path} must be a FHIR resource object with a "
            f"resourceType, got {type(template).__name__}"
            if not isinstance(template, dict)
            else " whose resourceType is not a string"
        )
    return template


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
    except (ValueError, OSError, json.JSONDecodeError, CQLError) as exc:
        # QA-D08-001: a CQL parse error is input (exit 2), never a traceback.
        return report("ERROR", exc)
