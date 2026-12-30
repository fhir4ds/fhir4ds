"""``datasets/manifest.json``: the shared contract between the reference workstreams.

    python -m rt_a.manifest --prepared tutorial=<dir> [--prepared smoke100=<dir> ...] --out datasets/manifest.json

The manifest is DATA, not code: nothing reads a cohort's absolute path from it, and every
path in it is relative to the REPOSITORY ROOT (one base; review F-16). Each field is measured or ``null`` with its
reason. A tier that was not generated has ``patient_count: null`` — never a zero.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import sys
from pathlib import Path
from typing import Any

import duckdb

import fhir4ds
from fhir4ds.native_slots import SUPPORTED_SLOTS

from . import digest, generate, gold, schema
from .schema import validate_manifest

WORKFLOWS = Path(__file__).resolve().parents[1]
REPO = WORKFLOWS.parents[1]
TUTORIAL = Path("examples/reference-workflows/fixtures/synthea_v4_tutorial")
OPEN_DECISIONS = (
    "1. Where the tiny public bundle is distributed (repo, as now, or the Hugging Face dataset convention) and cadence.",
    "2. Whether 100 / 1,000 are the right tier sizes and whether smoke100 should be committed.",
    "3. Whether dev42 is retired once smoke100 exists (RT-B's and RT-D's numbers were measured on it).",
    "4. The third diabetes/medication measure.",
    "5. Whether a measure with a zero denominator at the tutorial tier is acceptable as the tutorial's measure example.",
)
# A reason a consumer of this checkout can follow (review F-17): the evidence files are not in it.
PENDING = "not prepared in this checkout; see examples/reference-workflows/README.md, 'Larger tiers' (AMUX-334)"
EXAMPLE = "examples/reference-workflows/"


_INCLUDE = re.compile(r"(?m)^\s*include\s+([\w.]+)(?:\s+version\s+'[^']*')?\s+called\s+(\w+)")


def _includes(cql: Path, include_paths: list[Path], repo: Path) -> dict[str, Any]:
    """Every library the measure loads, directly or through another, and where each was resolved from.

    Each include is resolved with the rule of the public ``evaluate_measure`` loader over the suite's include
    paths (``gold.SUITES``), and every resolved file is LOADED with the public ``fhir4ds.cql.parse_cql``: a
    file that exists but does not parse is not evaluable. Returns the include records in load order and, for a
    library that does not load, what stopped it.
    """
    from fhir4ds.cql import parse_cql

    records: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    problem: str | None = None

    def visit(path: Path) -> None:
        nonlocal problem
        for name, alias in _INCLUDE.findall(path.read_text()):
            if (name, alias) in seen or problem is not None:
                continue
            seen.add((name, alias))
            found = gold.load_library_file(name, include_paths)
            record: dict[str, Any] = {"library": name, "alias": alias, "file": None, "file_reason": None, "file_sha256": None, "file_sha256_reason": None, "loaded": None}
            records.append(record)
            if found is None:
                record["file_reason"] = "no file <name>.cql or <short name>.cql in the suite's include paths"
                record["file_sha256_reason"] = record["file_reason"]
                problem = f"{name} (alias {alias}) has no file in the suite's include paths"
                return
            record["file"] = found.relative_to(repo).as_posix()
            record["file_sha256"] = digest.sha256_file(found)
            try:
                parse_cql(found.read_text())
            except Exception as error:  # noqa: BLE001 -- the loader's own failure is the fact to record
                record["loaded"] = False
                problem = f"{name} (alias {alias}) does not load: {type(error).__name__}: {error}"[:400]
                return
            record["loaded"] = True
            visit(found)

    if cql.is_file():
        visit(cql)
    return {"includes": records, "problem": problem}


def _measure_entry(repo: Path, measure: str, valueset_dir: Path | None) -> dict[str, Any]:
    """One measure of ``gold.MEASURES``: its library, period and the identity of every expansion its criteria read.

    The files come from the measure's own suite (``gold.SUITES``): qi-core-2025 for CMS125 and CMS50, us-core-2025
    for CMS69, CMS130 and CMS124. ``--valuesets`` names another directory for the qi-core suite only.
    """
    sources = gold.measure_sources(repo)[measure]
    cql, resource = sources["library"], sources["measure"]
    directory = valueset_dir or sources["valuesets"]
    expansions: dict[str, Any] = {}
    for criterion, oids in gold.VALUESETS[measure].items():
        for oid in oids:
            # the file is looked up exactly where the gold's loader finds it: every suite directory, in its order
            found = gold.valueset_file(oid, [directory] if valueset_dir is not None else [repo / d for d in gold.VALUESET_DIRS])
            present = found is not None
            version = json.loads(found.read_text()).get("version") if present else None
            in_repo = present and repo in found.parents
            expansions[oid] = {
                "criterion": criterion,
                "file": found.relative_to(repo).as_posix() if in_repo else None,
                "file_reason": None if in_repo else "expansion file not in this checkout",
                "version": version,
                "version_reason": None if version else ("the ValueSet resource states no version" if present else "expansion file not in this checkout"),
                # identity of what the gold and the measure engine actually read: the (system, code) pairs of the expansion
                "expansion_sha256": gold.expansion_digest(found) if present else None,
                "expansion_sha256_reason": None if present else "expansion file not in this checkout",
            }
    resolved = _includes(cql, sources["include_paths"], repo)
    includes, problem = resolved["includes"], resolved["problem"]
    if not cql.is_file():
        problem = f"measure library {cql.as_posix()} is not in this checkout"
    evaluable = cql.is_file() and problem is None
    return {
        "id": measure,
        "version": json.loads(resource.read_text()).get("version") if resource.is_file() else None,
        "version_reason": None if resource.is_file() else "Measure resource not in this checkout",
        "suite": gold.MEASURE_SUITE[measure],
        "library": cql.relative_to(repo).as_posix(),
        # the Measure resource the public MeasureEvaluator reads to name its populations
        "measure_resource": resource.relative_to(repo).as_posix() if resource.is_file() else None,
        "measure_resource_reason": None if resource.is_file() else "Measure resource not in this checkout",
        "measure_resource_sha256": digest.sha256_file(resource) if resource.is_file() else None,
        "file_sha256": digest.sha256_file(cql) if cql.is_file() else None,
        "file_sha256_reason": None if cql.is_file() else "library file not in this checkout",
        "measurement_period": {"start": gold.PERIOD["start"], "end": gold.PERIOD["end"]},
        "valueset_expansion_identity": expansions,
        "terminology": "the repository's own ValueSet files (" + sources["valuesets"].as_posix() + "); no licensed terminology content is used",
        # where the engine looks for this measure's includes (the harness's include paths for the suite)
        "include_paths": [path.relative_to(repo).as_posix() for path in sources["include_paths"]],
        "includes": includes,
        # whether the public evaluate_measure can load the library on this checkout: every include, at every
        # depth, resolved over the include paths and parsed with the public parser; the gold is derived regardless
        "evaluable": evaluable,
        # written only when the measure is not evaluable (a note belongs beside the fact it explains)
        **({} if evaluable else {"evaluable_note": problem}),
    }


GENERATION_FILE = "examples/reference-workflows/datasets/generation.json"


def _tier_entry(name: str, prepared: dict[str, Any] | None, generation: dict[str, Any]) -> dict[str, Any]:
    """One tier: measured from its prepared.json, or null with a reason when it was not prepared."""
    facts = generation["runs"][name]
    base = {
        "location": "committed" if name == "tutorial" else "data_root",
        "generator": {"patients_requested": facts["patients_requested"], "patients_generated": facts["patients_generated"], "generated_utc": facts["generated_utc"], "run_metadata": facts["run_metadata"]},
    }
    if name != "tutorial":
        base["data_root_location"] = generation["data_root_location_template"].replace("<tier>", name)
        base["gold"] = generation["gold_location"][name]
        if base["gold"] is None:
            base["gold_reason"] = "the gold file is 2.5 MB; its digest is recorded in datasets/prepared/scale1000.json and the file stays under the data root (<data_root>/scale1000/prepared/gold.json)"
    if prepared is None:
        base.update(
            {
                "patient_count": None,
                "patient_count_reason": PENDING,
                "patient_ids_digest": None,
                "sources": {"csv": {"files": None, "sha256": None, "rows": None}, "fhir": {"files": None, "sha256": None, "rows": None}},
                "closure": {"shared_entity_counts": None},
                "crosswalk_digest": None,
                "digests": {"clean": None, "corrupted": None, "repaired": None},
                "gold_digest": None,
                "defects": None,
                "reason": PENDING,
            }
        )
        return base
    base.update(
        {
            "patient_count": prepared["patients"],
            "patient_ids_digest": prepared["patient_ids_digest"],
            "sources": {
                "csv": {"files": prepared["csv"]["files"], "sha256": prepared["csv"]["sha256"], "rows": prepared["csv"]["rows"]},
                "fhir": {"files": prepared["fhir"]["files"], "sha256": prepared["fhir_bytes"], "rows": prepared["fhir"]["resources"]},
            },
            "closure": {"shared_entity_counts": prepared["closure"]["by_type"]},
            "crosswalk_digest": prepared["crosswalk_digest"],
            "digests": {variant: prepared["variants"][variant]["digest"] for variant in ("clean", "corrupted", "repaired")},
            "gold_digest": prepared["gold_digest"],
            "defects": list(prepared["variants"]["corrupted"]["defects"]),
        }
    )
    if prepared["crosswalk"].get("skipped"):
        base["crosswalk_note"] = prepared["crosswalk"]["skipped"]
    return base


def build(prepared_by_tier: dict[str, dict[str, Any]], valueset_dir: Path | None = None, generation: dict[str, Any] | None = None) -> dict[str, Any]:
    """The manifest from each tier's ``prepared.json`` (the tutorial tier is required)."""
    if prepared_by_tier.get("tutorial", {}).get("tier") != "tutorial":
        raise ValueError("the manifest is built from a prepared tutorial tier (python -m rt_a.prepare)")
    prepared = prepared_by_tier["tutorial"]
    generation = generation or json.loads((REPO / GENERATION_FILE).read_text())
    repo = REPO
    tutorial = repo / TUTORIAL
    variants: dict[str, Any] = {
        name: {
            "of_tier": "tutorial",
            "definition": {"clean": "the patient-complete slice; immutable; its content digest is the reference", "corrupted": "clean plus the named defects of scenarios/defects.json", "repaired": "corrupted plus the inverse operations; its content digest equals clean"}[name],
            "digest": prepared["variants"][name]["digest"],
            "gold": EXAMPLE + "expected/gold/tutorial.json",
            "gold_holds": "facts, populations, detections" if name == "corrupted" else "facts and populations",
        }
        for name in ("clean", "corrupted", "repaired")
    }
    deliveries = json.loads((WORKFLOWS / "scenarios" / "deliveries.json").read_text())["deliveries"]
    for name, definition in sorted(deliveries.items()):
        directory = tutorial / "variants" / name
        variants[name] = {
            "of_tier": "tutorial",
            "definition": {
                "source": "CSV",
                "contents": definition["contents"],
                "rt_b_scenario": definition["rt_b_scenario"],
                "rt_b_scenario_reason": definition.get("note") or None,
                "expected": definition["expected"],
            },
            "digest": digest.tree_digest(directory)["sha256"],
            "gold": EXAMPLE + "expected/synthea_v4_tutorial.json",
            "gold_holds": "RT-B facts derived from the same source CSV",
        }
    policies = json.loads((WORKFLOWS / "scenarios" / "enrichment_policies.json").read_text())["variants"]
    for name, definition in sorted(policies.items()):
        directory = tutorial / "variants" / name
        variants[name] = {
            "of_tier": "tutorial",
            "definition": {"input": "clean", "derivation": definition["derivation"], "policy": EXAMPLE + "scenarios/enrichment_policies.json#" + name},
            "digest": digest.tree_digest(directory)["sha256"],
            "gold": None,
            "gold_reason": "expected enrichment output is not derivable without the terminology engine; the run is recorded unavailable until medterm4ds provides the service",
        }
    return _compact({
        "format_version": schema.FORMAT_VERSION,
        "generated_by": {
            "fhir4ds_version": fhir4ds.__version__,
            "python": platform.python_version(),
            "duckdb": duckdb.__version__,
            "native_engine_slot": SUPPORTED_SLOTS.get(duckdb.__version__, "python fallback"),
        },
        "generator": {
            "tool": "synthea",
            "version": "4.0.0 (release asset; the dev42 run metadata reports v3.4.0-18-ga07a65555)",
            "artifact_url": generate.JAR_URL,
            # not a *_reason key: the url is known; what is not verified is that the pinned jar IS that asset (review F-19)
            "artifact_url_verification": "not verified against the release asset: the pinned sha256 is that of the scratch jar the dev42 cohort was generated with",
            "artifact_sha256": generate.JAR_SHA256,
            "seed": generate.SEED,
            "flags": list(generate.FLAGS),
            "reference_time": {
                "requested": None,
                "requested_reason": "no -r/-e was given to the dev42 run; Synthea v4.0.0 accepts -r referenceDate and -e endDate (verified with --help on the pinned jar), so a later regeneration on another day does not reproduce the committed content unless they are set",
                "observed": "20261222 (the run date; Synthea's simulation end is the run date)",
            },
            "java_version": "17.0.21.1 (the dev42 run)",
            "licence": None,
            "licence_reason": "not verified from a file in this checkout (Synthea is distributed under the Apache License 2.0; confirm before publishing)",
            "citation": "Walonoski J, et al. Synthea: An approach, method, and software mechanism for generating synthetic patients and the synthetic electronic health care record. J Am Med Inform Assoc. 2018;25(3):230-238.",
        },
        "inventory": "examples/reference-workflows/datasets/inventory.json",
        "generator_runs": {
            name: {"patients_requested": facts["patients_requested"], "patients_generated": facts["patients_generated"], "generated_utc": facts["generated_utc"]}
            for name, facts in generation["runs"].items()
        },
        "tiers_are_disjoint": generation["tiers_are_disjoint"],
        "tiers": {name: _tier_entry(name, prepared_by_tier.get(name), generation) for name in ("tutorial", "smoke100", "scale1000")},
        "defect_rules": {
            rule: {k: v for k, v in status.items() if v is not None}
            for rule, status in json.loads((WORKFLOWS / "scenarios" / "defects.json").read_text())["rule_status"].items()
        },
        "defect_rules_note": "rules whose status is 'planned, no product check yet (RT-C)' are names RT-C will implement; no product check exists for them",
        "crosswalk": {
            "rule": "claims Patient.identifier == clinical Patient.id == csv patients.Id",
            "verification": {
                "linked": len(prepared["crosswalk"]["linked"]),
                "unmatched": len(prepared["crosswalk"]["claims_patients_unmatched"]),
                "demographic_disagreements": len(prepared["demographics"]["disagreements"]),
            },
        },
        "variants": variants,
        "measures": [_measure_entry(repo, measure, valueset_dir) for measure in gold.MEASURE_IDS],
        "terminology": {
            "fixture": "tests/data/ecqm-content-qicore-2025 (committed tree at HEAD)",
            "licensed_content": "not used",
        },
        "tools": {
            "fhir4ds": fhir4ds.__version__,
            "medterm4ds": None,
            "medterm4ds_reason": "optional; never imported by a committed test. The runner measures it at run time (run_manifest.json), the manifest does not pin it.",
        },
        "open_decisions": list(OPEN_DECISIONS),
    })


def _compact(value: Any) -> Any:
    """A ``<field>_reason`` is written only when its value is null (one rule, no empty reasons)."""
    if isinstance(value, dict):
        return {k: _compact(v) for k, v in value.items() if not (k.endswith("_reason") and v is None)}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_a.manifest", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--prepared", action="append", required=True, metavar="TIER=DIR", help="a directory written by rt_a.prepare, per tier (tutorial is required; repeatable); a data-root tier may name its committed sidecar datasets/prepared/<tier>.json instead")
    parser.add_argument("--valuesets", type=Path, help="directory holding valueset-<oid>.json expansions")
    parser.add_argument("--out", type=Path, default=WORKFLOWS / "datasets" / "manifest.json")
    args = parser.parse_args(argv)
    prepared_by_tier = {}
    for item in args.prepared:
        tier, _, directory = item.partition("=")
        if not directory:
            parser.error(f"--prepared expects TIER=DIR, got {item!r}")
        # a prepared directory (its prepared.json) or that file itself (datasets/prepared/<tier>.json)
        document = json.loads((Path(directory) if Path(directory).is_file() else Path(directory) / "prepared.json").read_text())
        if document["tier"] != tier:
            parser.error(f"{directory} was prepared as {document['tier']!r}, not {tier!r}")
        prepared_by_tier[tier] = document
    manifest = build(prepared_by_tier, args.valuesets)
    validate_manifest(manifest)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"tiers={sorted(manifest['tiers'])} variants={len(manifest['variants'])} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
