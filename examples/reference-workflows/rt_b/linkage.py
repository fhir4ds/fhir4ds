"""Run the identity step: crosswalk, seeded duplicates, matching, dedup, Linkage output.

    python -m rt_b.linkage --dataset-root DIR --claims-ndjson DIR --out DIR

Calls the public matching and dedup tools and scores them with their own
evaluators against labels that come from the seed list, never from their output.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

import duckdb

from . import identity
from .reconcile import canonical_json, normalized_digest

# Where the matcher's Linkages over seeded duplicates are written: a benchmark
# artifact about test-only patients, never an input to a downstream workstream.
SEED_MATCHER_FILE = "seeded_matcher_Linkage.test-only.ndjson"


def _patients(resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in resources if r.get("resourceType") == "Patient"]


def crosswalk_linkages(crosswalk: dict[str, Any]) -> list[dict[str, Any]]:
    """One Linkage per crosswalk row, built by the public matching builder."""
    from fhir4ds.matching import MatchResult, build_linkage_resource

    resources = []
    for row in crosswalk["linked"]:
        result = MatchResult(
            outcome="match",
            rule_id="rt-b-source-identifier",
            confidence=1.0,
            evidence={"beneficiary_id": row["beneficiary_id"]},
        )
        resources.append(
            build_linkage_resource(result, row["claims_patient_id"], row["clinical_patient_id"])
        )
    return sorted(resources, key=canonical_json)


def crosswalk_field_disagreements(
    clinical: list[dict[str, Any]], claims: list[dict[str, Any]], crosswalk: dict[str, Any]
) -> list[dict[str, str]]:
    """Linked pairs whose shared demographics differ between the two sources."""
    clinical_by_id = {p["id"]: p for p in clinical}
    claims_by_id = {p["id"]: p for p in claims}
    rows: list[dict[str, str]] = []
    for row in crosswalk["linked"]:
        left, right = clinical_by_id[row["clinical_patient_id"]], claims_by_id[row["claims_patient_id"]]
        for field in ("birthDate", "gender"):
            if left.get(field) != right.get(field):
                rows.append(
                    {
                        "beneficiary_id": row["beneficiary_id"],
                        "field": field,
                        "clinical": str(left.get(field)),
                        "claims": str(right.get(field)),
                    }
                )
    return rows


def run_linkage(dataset_root: Path, claims_ndjson: Path, out: Path) -> dict[str, Any]:
    from . import synthea
    from .run import load_ndjson_dir

    out.mkdir(parents=True, exist_ok=True)
    clinical = _patients(synthea.read_fhir_directory(Path(dataset_root) / "fhir"))
    claims = _patients(load_ndjson_dir(claims_ndjson))
    crosswalk = identity.build_crosswalk(clinical, claims)
    seeded, seeds = identity.seed_duplicates(clinical)
    all_clinical = synthea.read_fhir_directory(Path(dataset_root) / "fhir")
    records = [r for r in all_clinical if r.get("resourceType") in identity.RECORD_TYPES]
    seeded_records, record_seeds = identity.seed_record_duplicates(records)

    from fhir4ds.dedup import evaluation as dedup_evaluation
    from fhir4ds.matching import evaluation as matching_evaluation

    conn = duckdb.connect()
    try:
        match_metrics = matching_evaluation.evaluate_golden(
            conn, identity.matching_corpus(clinical, seeded, seeds), run_id="rt-b-linkage"
        )
        matcher_linkages = [
            json.loads(r[0])
            for r in conn.execute("SELECT resource FROM linkage ORDER BY linkage_id").fetchall()
        ]
    finally:
        conn.close()
    # Each step reports its own outcome: a failure in one is recorded by name and
    # leaves the other's result intact. Nothing is swallowed.
    dedup: dict[str, Any] = {"failed": True}
    try:
        dedup_conn = duckdb.connect()
        try:
            dedup_metrics = dedup_evaluation.evaluate_dedup_golden(
                identity.dedup_corpus(records, seeded_records, record_seeds), conn=dedup_conn
            )
        finally:
            dedup_conn.close()
        dedup = _metrics(dedup_metrics)
    except Exception as error:  # noqa: BLE001 -- reported by name in the report
        dedup = {"failed": True, "error": f"{type(error).__name__}: {error}"}

    crosswalk_resources = crosswalk_linkages(crosswalk)
    linkage_dir = out / "linkage"
    linkage_dir.mkdir(exist_ok=True)
    # Two artifacts with two scopes. ``Linkage.ndjson`` asserts identity between
    # the patients of THIS dataset and is the only Linkage the snapshot carries.
    # The matcher's Linkages speak about seeded duplicates, patients that exist
    # only inside this benchmark, so they stay in their own test-only file.
    _write_ndjson(linkage_dir / "Linkage.ndjson", crosswalk_resources)
    _write_ndjson(linkage_dir / SEED_MATCHER_FILE, matcher_linkages)
    (linkage_dir / "crosswalk.json").write_text(json.dumps(crosswalk, indent=2) + "\n")
    (linkage_dir / "seeds.json").write_text(json.dumps({"patients": seeds, "records": record_seeds}, indent=2) + "\n")

    return {
        "clinical_patients": len(clinical),
        "claims_patients": len(claims),
        "crosswalk": {
            "linked": len(crosswalk["linked"]),
            "claims_patients_unmatched": crosswalk["claims_patients_unmatched"],
            "ambiguous": crosswalk["ambiguous"],
            "identifier_system": crosswalk["identifier_system"],
            "clinical_patients_without_claims": crosswalk["clinical_patients_without_claims"],
            "field_disagreements": crosswalk_field_disagreements(clinical, claims, crosswalk),
        },
        "seeded_patient_duplicates": {"count": len(seeds), "kinds": sorted({s["kind"] for s in seeds})},
        "seeded_record_duplicates": {
            "count": len(record_seeds),
            "by_kind": dict(sorted(Counter(s["kind"] for s in record_seeds).items())),
            "records": len(records),
        },
        "matching": _metrics(match_metrics),
        "dedup": dedup,
        "linkage_resources": {
            "crosswalk": len(crosswalk_resources),
            "from_matcher": len(matcher_linkages),
            "digest": normalized_digest(crosswalk_resources),
        },
    }


_LIST_FIELDS = ("misses", "false_positives")


def _metrics(metrics: Any) -> dict[str, Any]:
    """An evaluator's metrics as plain data."""
    return asdict(metrics)


def _write_ndjson(path: Path, resources: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for resource in resources:
            handle.write(canonical_json(resource) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_b.linkage", description=__doc__)
    parser.add_argument("--dataset-root", required=True)
    parser.add_argument("--claims-ndjson", required=True, help="a delivery's NDJSON output directory")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    report = run_linkage(Path(args.dataset_root), Path(args.claims_ndjson), Path(args.out))
    (Path(args.out) / "linkage_report.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(
        f"crosswalk linked={report['crosswalk']['linked']} "
        f"unmatched={len(report['crosswalk']['claims_patients_unmatched'])} "
        f"field_disagreements={len(report['crosswalk']['field_disagreements'])} | "
        f"matching precision={report['matching']['precision']:.3f} recall={report['matching']['recall']:.3f} "
        f"(duplicates={report['matching']['duplicate_pairs']}, non-duplicates={report['matching']['non_duplicate_pairs']}) | "
        + dedup_line(report["dedup"])
    )
    ok = (
        not report["dedup"].get("failed")
        and report["matching"]["precision"] == 1.0
        and not report["crosswalk"]["claims_patients_unmatched"]
        and not report["crosswalk"]["field_disagreements"]
    )
    return 0 if ok else 1


def dedup_line(dedup: dict[str, Any]) -> str:
    if dedup.get("failed"):
        return f"dedup FAILED: {dedup.get('error', '')[:200]}"
    return (
        f"dedup precision={dedup['precision']:.3f} recall={dedup['recall']:.3f} "
        f"(clusters={dedup['labeled_clusters']}, negatives={dedup['labeled_negatives']})"
    )


if __name__ == "__main__":
    raise SystemExit(main())
