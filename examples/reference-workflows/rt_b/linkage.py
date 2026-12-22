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
    dedup_metrics = dedup_evaluation.evaluate_dedup_golden(
        identity.dedup_corpus(records, seeded_records, record_seeds), conn=duckdb.connect()
    )

    crosswalk_resources = crosswalk_linkages(crosswalk)
    linkage_dir = out / "linkage"
    linkage_dir.mkdir(exist_ok=True)
    _write_ndjson(linkage_dir / "Linkage.ndjson", crosswalk_resources + matcher_linkages)
    (linkage_dir / "crosswalk.json").write_text(json.dumps(crosswalk, indent=2) + "\n")
    (linkage_dir / "seeds.json").write_text(json.dumps({"patients": seeds, "records": record_seeds}, indent=2) + "\n")

    return {
        "clinical_patients": len(clinical),
        "claims_patients": len(claims),
        "crosswalk": {
            "linked": len(crosswalk["linked"]),
            "claims_patients_unmatched": crosswalk["claims_patients_unmatched"],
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
        "dedup": _metrics(dedup_metrics),
        "linkage_resources": {
            "crosswalk": len(crosswalk_resources),
            "from_matcher": len(matcher_linkages),
            "digest": normalized_digest(crosswalk_resources + matcher_linkages),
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
        f"dedup precision={report['dedup']['precision']:.3f} recall={report['dedup']['recall']:.3f} "
        f"(clusters={report['dedup']['labeled_clusters']}, negatives={report['dedup']['labeled_negatives']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
