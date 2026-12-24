"""Bounded preparation of one tier: slice -> closure -> crosswalk -> variants -> gold -> digests.

    python -m rt_a.prepare --dataset-root DIR --tier tutorial --out DIR
                           [--count N | --patient ID ...] [--valuesets DIR | --no-valuesets] [--skip-claims]

The result is deterministic: the same inputs give the same digests (tested by running it
twice). What it writes under ``--out``:

| Path | Content |
|---|---|
| ``source/`` | only when the tier is sliced out of a larger cohort (``--count``) |
| ``gold.json`` | the expected facts, populations and detections (=> ``expected/gold/<tier>.json``) |
| ``variants/corrupted`` | the FHIR bundle files a defect changed, plus ``variant.json`` |
| ``variants/repaired`` | the repair operations and the digest the repaired content must have |
| ``variants/delivery_*`` | delivery directories of CSV (``scenarios/deliveries.json``) |
| ``variants/enrichment_*`` | the policy of each enrichment variant (``scenarios/enrichment_policies.json``) |
| ``work/`` | the first RT-B delivery (its claims Patients feed the crosswalk) |
| ``prepared.json`` | counts, closure, crosswalk and every digest |

A committed variant is a *delta*: ``materialise_variant`` overlays its files on the clean tier.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import duckdb
from rt_b import reconcile, synthea
from rt_b import run as rt_b_run
from rt_b import scenarios as rt_b_scenarios

from fhir4ds.sources.base import quote_identifier

from . import crosswalk, digest, gold, variants

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "scenarios"
REPO = ROOT.parents[1]


def dump(path: Path, value: Any) -> None:
    """Write JSON deterministically (sorted keys, fixed indentation, trailing newline)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def write_bundle(path: Path, bundle: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n")


# --- slice ------------------------------------------------------------------------------------


def load_tier(source: Path) -> dict[str, Any]:
    bundles = digest.load_bundles(source / "fhir")
    return {
        "csv_rows": crosswalk.read_csv_dir(source / "csv"),
        "bundles": bundles,
        "resources": digest.resources_of(bundles),
    }


def resolve_dataset_root(dataset_root: Path) -> Path:
    """The directory that holds ``csv/`` and ``fhir/``.

    ``rt_a.generate`` writes the generator's layout ``<dataset-root>/output/{csv,fhir,metadata}``; a
    prepared or committed tier holds ``csv/`` and ``fhir/`` directly. Both are accepted, and anything
    else is refused by name instead of being read as an empty tier.
    """
    root = Path(dataset_root)
    for candidate in (root, root / "output"):
        if (candidate / "csv").is_dir() and (candidate / "fhir").is_dir():
            return candidate
    raise FileNotFoundError(f"{root} holds neither csv/ and fhir/ nor output/csv/ and output/fhir/")


def slice_tier(dataset_root: Path, tier: str, out: Path, count: int | None, patient_ids: list[str] | None) -> tuple[Path, list[str]]:
    """The tier's source directory and its patient scope (sorted-id inclusion order)."""
    dataset_root = resolve_dataset_root(dataset_root)
    rows = crosswalk.read_csv_dir(dataset_root / "csv")
    ids = list(crosswalk.csv_patients(rows))
    scope = crosswalk.patient_scope(ids, count=count, patient_ids=patient_ids)
    if count is not None:
        source = out / "source"
        synthea.slice_cohort(Path(dataset_root) / "csv", Path(dataset_root) / "fhir", set(scope), source)
        return source, scope
    return Path(dataset_root), scope


# --- claims patients for the crosswalk ---------------------------------------------------------


def claims_patients(source: Path, work: Path, skip: bool) -> tuple[list[dict[str, Any]] | None, str | None]:
    """The Patients the public claims conversion derives from the tier's CSV, and why it could not (if so).

    A refused feed is a fact about the tier, not a reason to abandon its preparation: the gold
    needs only the sources. ``(None, reason)`` records the refusal with the converter's own rules.
    """
    if skip:
        return None, "--skip-claims was given"
    report = rt_b_run.run_all(source, work, only=["first_delivery"])
    first = report["scenarios"][0]["deliveries"][0]
    if first["accepted"] is True:
        return _patients(rt_b_run.load_ndjson_dir(work / "work" / "first_delivery" / "delivery-1" / "out")), None
    return None, f"the public claims conversion refused this tier's feed (exit {first['exit_code']}); its findings: {_refusal_findings(source, work) or first.get('findings') or 'report not captured'}"


def _refusal_findings(source: Path, work: Path) -> dict[str, Any]:
    """The refused feed's findings, read from the report the CLI prints on stderr (RT-B keeps only a tail)."""
    work = work / "refusal"
    work.mkdir(parents=True, exist_ok=True)
    database = work / "state.duckdb"
    rt_b_run.prepare_database(source / "csv", database)
    mapping = rt_b_run.write_mapping(rt_b_run.MAPPING, "delivery-1", work / "mapping.json")
    _, stdout, stderr = rt_b_run.run_cli(["claims", "convert", str(mapping), "--out", str(work / "out"), "--db", str(database)])
    report = rt_b_run.extract_json(stdout, require="mapping_id") or rt_b_run.extract_json(stderr, require="findings") or {}
    return {"findings": [f"{f.get('severity')} {f.get('rule')}: {f.get('evidence')}" for f in report.get("findings", [])], "ok": report.get("ok")}


def _patients(resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in resources if r.get("resourceType") == "Patient"]


# --- deliveries -------------------------------------------------------------------------------


def _copy_csv(source: Path, dest: Path, names: tuple[str, ...] = synthea.SYNTHEA_CSV_FILES) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copyfile(source / f"{name}.csv", dest / f"{name}.csv")


def _rewrite_csv(source: Path, dest: Path, transform) -> None:
    """Rewrite each raw CSV with ``transform(header, body) -> body``; line endings fixed to LF."""
    dest.mkdir(parents=True, exist_ok=True)
    for name in synthea.SYNTHEA_CSV_FILES:
        rows = digest.read_csv_rows(source / f"{name}.csv")
        header, body = rows[0], rows[1:]
        with (dest / f"{name}.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(transform(header, body))


def _first_claim_with_lines(con) -> str:
    rows = con.execute(
        """
        SELECT h.claim_id FROM synthea_contract_medical_header AS h
        WHERE EXISTS (SELECT 1 FROM synthea_contract_medical_line l
                      WHERE l.claim_id = h.claim_id AND l.claim_version = h.claim_version)
          AND EXISTS (SELECT 1 FROM synthea_contract_diagnosis d
                      WHERE d.claim_id = h.claim_id AND d.claim_version = h.claim_version)
        ORDER BY h.claim_id LIMIT 1
        """
    ).fetchall()
    return str(rows[0][0])


_VERSION = re.compile(r"REPLACE \('(\d+)' AS claim_version")


def _materialise_out_of_order(source: Path, dest: Path) -> dict[str, Any]:
    """Versions 5 then 3 of one claim, as contract-table CSV, using RT-B's own overlays."""
    dest.mkdir(parents=True, exist_ok=True)
    db = dest / "state.duckdb"
    rt_b_run.prepare_database(source / "csv", db)
    with duckdb.connect(str(db)) as con:
        scenario = rt_b_scenarios.scenarios(con)["out_of_order"]
        claim = _first_claim_with_lines(con)
        written: dict[str, Any] = {}
        for delivery in scenario.deliveries[1:]:
            # RT-B's overlay names the version it delivers: SELECT * REPLACE ('5' AS claim_version ...)
            versions = {m.group(1) for statement in delivery.overlays if (m := _VERSION.search(statement))}
            if len(versions) != 1:
                raise ValueError(f"{delivery.delivery_id} does not deliver exactly one claim version: {versions}")
            version = versions.pop()
            for statement in delivery.overlays:
                con.execute(statement)
            for table in ("medical_header", "medical_line", "diagnosis"):
                target = dest / delivery.delivery_id / f"{table}.csv"
                target.parent.mkdir(parents=True, exist_ok=True)
                # identifier quoted, values bound; the CSV is written here, not by COPY ... TO (review F-15)
                cursor = con.execute(
                    f"SELECT * FROM {quote_identifier('synthea_contract_' + table)} "
                    "WHERE claim_id = ? AND claim_version = ? ORDER BY 1, 2",
                    [claim, version],
                )
                names = [d[0] for d in cursor.description]
                with target.open("w", newline="", encoding="utf-8") as handle:
                    writer = csv.writer(handle, lineterminator="\n")
                    writer.writerow(names)
                    writer.writerows(cursor.fetchall())
                written[f"{delivery.delivery_id}/{table}.csv"] = table
    db.unlink()
    return {"claim_id": claim, "files": sorted(written)}


def materialise_deliveries(source: Path, variants_dir: Path) -> dict[str, Any]:
    definitions = json.loads((SCENARIOS / "deliveries.json").read_text())["deliveries"]
    csv_dir = source / "csv"
    out: dict[str, Any] = {}
    _copy_csv(csv_dir, variants_dir / "delivery_1" / "csv")
    _rewrite_csv(csv_dir, variants_dir / "delivery_2" / "csv", lambda header, body: list(reversed(body)))
    _copy_csv(csv_dir, variants_dir / "delivery_retry" / "retry" / "csv")

    def blank_first_charge(header: list[str], body: list[list[str]]) -> list[list[str]]:
        """claims_transactions.csv: the required line code is PROCEDURECODE (one CHARGE row loses it)."""
        if "PROCEDURECODE" not in header:
            return body
        code, kind = header.index("PROCEDURECODE"), header.index("TYPE")
        for row in body:
            if row[kind] == "CHARGE" and row[code]:
                row[code] = ""
                break
        return body

    _rewrite_csv(csv_dir, variants_dir / "delivery_retry" / "invalid" / "csv", blank_first_charge)
    out["delivery_out_of_order"] = _materialise_out_of_order(source, variants_dir / "delivery_out_of_order")
    start = "START_DATE"  # payer_transitions.csv (Synthea v4); review F-04
    _rewrite_csv(csv_dir, variants_dir / "delivery_eligibility" / "csv", lambda header, body: body if start not in header else [r for r in body if r[header.index(start)] >= "2012-01-01"])
    _copy_csv(csv_dir, variants_dir / "delivery_missing_table" / "csv", tuple(n for n in synthea.SYNTHEA_CSV_FILES if n != "medications"))
    for name in definitions:
        dump(variants_dir / name / "variant.json", {"of_tier": definitions[name]["of_tier"], "rt_b_scenario": definitions[name]["rt_b_scenario"], "expected": definitions[name]["expected"]})
    out["definitions"] = sorted(definitions)
    return out


# --- enrichment -------------------------------------------------------------------------------


def materialise_enrichment(variants_dir: Path) -> dict[str, Any]:
    definitions = json.loads((SCENARIOS / "enrichment_policies.json").read_text())["variants"]
    for name, definition in sorted(definitions.items()):
        directory = variants_dir / name
        dump(directory / "variant.json", {"of_tier": definition["of_tier"], "input": definition["input"], "derivation": definition["derivation"], "policy": "policy.json" if definition["policy"] is not None else None, "run_status": "defined; the run needs medterm4ds (0.0.18+) with a terminology database and is recorded unavailable without them"})
        if definition["policy"] is not None:
            dump(directory / "policy.json", definition["policy"])
    return {"variants": sorted(definitions)}


# --- the whole preparation --------------------------------------------------------------------


def prepare(dataset_root: Path, tier: str, out: Path, *, count: int | None = None, patient_ids: list[str] | None = None, valuesets: Path | None = None, skip_claims: bool = False, use_checkout_valuesets: bool = True) -> dict[str, Any]:
    if (count is None) == (patient_ids is None):
        raise ValueError("the tier is either a slice (count) or an explicit inclusion list (patient_ids)")
    out.mkdir(parents=True, exist_ok=True)
    source, scope = slice_tier(Path(dataset_root), tier, out, count, patient_ids)
    loaded = load_tier(source)
    rows, resources = loaded["csv_rows"], loaded["resources"]
    clinical = [r for r in resources if r.get("resourceType") == "Patient"]
    if sorted(p["id"] for p in clinical) != sorted(scope):
        raise ValueError(f"the FHIR Patients are not the scope: {sorted(p['id'] for p in clinical)} against {sorted(scope)}")
    parts = crosswalk.partition(resources, scope)
    if parts["orphans"]:
        raise ValueError(f"the slice is not patient-complete; orphan resources by patient: {parts['orphans']}")
    closure = crosswalk.shared_entity_closure(resources)
    unknown = sorted({str(r.get("resourceType")) for r in parts["shared"]} - set(crosswalk.SHARED_TYPES))
    if unknown:
        raise ValueError(f"shared resource types the closure does not know: {unknown}")

    claims, claims_note = claims_patients(source, out / "work", skip_claims)
    if claims is None:
        crosswalk_doc = {"rule": "claims Patient.identifier == clinical Patient.id == csv patients.Id", "linked": [], "skipped": f"no claims leg: {claims_note}"}
    else:
        crosswalk_doc = crosswalk.build_crosswalk(scope, clinical, claims)
    demographics = crosswalk.demographic_agreement(rows, clinical)

    defects = variants.load_defects(SCENARIOS / "defects.json")
    corrupted, log = variants.apply_defects(loaded["bundles"], scope, defects)
    repaired = variants.apply_repairs(corrupted, log)
    clean_resources = digest.resources_of(loaded["bundles"])
    corrupted_resources = digest.resources_of(corrupted)
    repaired_resources = digest.resources_of(repaired)

    clean_digest = reconcile.normalized_digest(clean_resources)
    corrupted_digest = reconcile.normalized_digest(corrupted_resources)
    repaired_digest = reconcile.normalized_digest(repaired_resources)
    if repaired_digest != clean_digest:
        raise RuntimeError("the repaired variant does not restore the clean content")

    # committed form: only the bundle files a defect changed
    changed = sorted({c["file"] for record in log for c in record["changes"]})
    for name in changed:
        write_bundle(out / "variants" / "corrupted" / "fhir" / name, next(b["bundle"] for b in corrupted if b["file"] == name))
    dump(out / "variants" / "corrupted" / "variant.json", {"of_tier": tier, "defects": [d["id"] for d in defects], "changed_files": changed, "unchanged_files": sorted(b["file"] for b in loaded["bundles"] if b["file"] not in changed), "digests": {"clean": clean_digest, "corrupted": corrupted_digest, "repaired": repaired_digest}, "materialise": "rt_a.prepare.materialise_variant(clean_fhir_dir, this_dir, dest)"})
    dump(out / "variants" / "repaired" / "repair_log.json", {"of_tier": tier, "digest": repaired_digest, "equals_clean": repaired_digest == clean_digest, "operations": variants.repair_operations(log)})

    # the checkout's own expansions unless told otherwise: a fact the sources decide is never left null (review F-05)
    # the checkout's own expansions (every suite it carries) unless a directory was named
    expansions = gold.load_valuesets(valuesets) if valuesets is not None else gold.checkout_valuesets(REPO) if use_checkout_valuesets else gold.load_valuesets(None)
    detections = gold.detections(defects, log, clean_resources, scope)
    gold_doc = gold.derive(rows, clean_resources, scope, expansions, detections, repo_root=REPO)
    dump(out / "gold.json", gold_doc)

    prepared = {
        "format_version": 1,
        "tier": tier,
        "scope_rule": f"first {count} of the sorted patient ids" if count is not None else "explicit inclusion list, sorted",
        "patients": len(scope),
        "patient_ids_digest": digest.digest_of(scope),
        "csv": digest.csv_content_digest(source / "csv"),
        "fhir": {"files": len(loaded["bundles"]), **digest.fhir_digests(source / "fhir")},
        "fhir_bytes": digest.tree_digest(source / "fhir")["sha256"],
        "closure": closure,
        "crosswalk": crosswalk_doc,
        "demographics": demographics,
        "variants": {
            "clean": {"resources": len(clean_resources), "digest": clean_digest},
            "corrupted": {"resources": len(corrupted_resources), "digest": corrupted_digest, "defects": [d["id"] for d in defects]},
            "repaired": {"resources": len(repaired_resources), "digest": repaired_digest},
        },
        "deliveries": materialise_deliveries(source, out / "variants"),
        "enrichment": materialise_enrichment(out / "variants"),
        "value_sets": {oid: None if v is None else len(v) for oid, v in sorted(expansions.items())},
        "value_set_status": gold.valueset_status(expansions),
        "gold_digest": digest.digest_of(gold_doc),
        "crosswalk_digest": digest.digest_of(crosswalk_doc),
    }
    dump(out / "prepared.json", prepared)
    return prepared


def materialise_variant(base_fhir: Path, variant_dir: Path, dest: Path) -> Path:
    """A full tier directory for a committed delta variant: the clean FHIR files plus the overlay.

    ``dest`` is replaced when it exists, so it must be outside the clean tier: a wrong
    argument must never delete the committed fixtures (review F-14).
    """
    base, target = Path(base_fhir).resolve(), Path(dest).resolve()
    if target == base or target in base.parents or base in target.parents:
        raise ValueError(f"dest {target} is the clean tier or overlaps it; materialise into a separate directory")
    if target.exists():
        if any(target.iterdir()) and not (target / "fhir").is_dir():
            raise ValueError(f"dest {target} exists and is not a materialised variant")
        shutil.rmtree(target)
    shutil.copytree(base_fhir, dest / "fhir")
    overlay = variant_dir / "fhir"
    if overlay.is_dir():
        for path in sorted(overlay.glob("*.json")):
            shutil.copyfile(path, dest / "fhir" / path.name)
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_a.prepare", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset-root", required=True)
    parser.add_argument("--tier", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--count", type=int)
    parser.add_argument("--patient", action="append", help="explicit inclusion list (repeatable)")
    parser.add_argument("--valuesets", type=Path, help="directory holding valueset-<oid>.json expansions (default: the checkout's own)")
    parser.add_argument("--no-valuesets", action="store_true", help="derive without expansions: value-set facts are null with a reason")
    parser.add_argument("--skip-claims", action="store_true")
    args = parser.parse_args(argv)
    if args.valuesets and args.no_valuesets:
        parser.error("--valuesets and --no-valuesets exclude each other")
    prepared = prepare(Path(args.dataset_root), args.tier, Path(args.out), count=args.count, patient_ids=args.patient, valuesets=args.valuesets, skip_claims=args.skip_claims, use_checkout_valuesets=not args.no_valuesets)
    print(f"tier={args.tier} patients={prepared['patients']} clean={prepared['variants']['clean']['digest'][:12]} corrupted={prepared['variants']['corrupted']['digest'][:12]} gold={prepared['gold_digest'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
