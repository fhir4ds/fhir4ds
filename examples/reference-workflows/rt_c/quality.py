"""Run quality assessments through the public PIQI, loader and dedup APIs.

From examples/reference-workflows, with the checkout on PYTHONPATH:
  python -m rt_c.quality --clean DIR/fhir --prepared RT_A_OUTPUT --out LOCAL_OUT
  python -m rt_c.quality --mimic DIR/fhir --out LOCAL_OUT
  python -m rt_c.quality --combined RT_B_SNAPSHOT --out LOCAL_OUT

The prepared directory contains RT-A's gold.json, prepared.json and overlay.
MIMIC findings are observations only. Keep the output directory local.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
from rt_b.reconcile import canonical_json, normalized_digest

from fhir4ds import register
from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.dedup import run_dedup
from fhir4ds.piqi import build_rubric, build_sam_catalog, evaluate_rubric
from fhir4ds.piqi.reporting import (
    DEFAULT_CHECKS,
    Check,
    SourceContext,
    build_quality_report,
    write_quality_report,
)

CHECKS = DEFAULT_CHECKS + (
    Check(
        "quantity-unit-absent",
        "Observation",
        "$.valueQuantity.unit",
        "laboratory",
        "Verify the unit against the original result.",
        when_path="$.valueQuantity.value",
        alternate_field="$.valueQuantity.code",
    ),
    Check(
        "codeable-concept-without-coding",
        "Condition",
        "$.code",
        "coding",
        "Review the source diagnosis coding.",
        coding_path="$.code.coding",
    ),
)
# Existing SAMs, selected as a reference rubric with deliberately explicit scope.
SAM_IDS = (
    "demographics-birthdate-isvaliddate",
    "demographics-genderidentity-ispopulated",
    "condition-condition-hascode",
    "condition-condition-hasrecognizedcodesystem",
    "labresult-test-hascode",
    "labresult-resultstatus-ispopulated",
    "procedure-procedure-hascode",
    "medication-medication-hascode",
)
GOLD_RULES = {
    "observation-status-missing": "observation-status",
    "observation-status": "observation-status",
    "encounter-period-invalid": "encounter-period-order",
    "encounter-period-order": "encounter-period-order",
    "quantity-unit-absent": "quantity-unit-absent",
    "codeable-concept-without-coding": "codeable-concept-without-coding",
    "duplicate-event": "duplicate-event",
}
UNAVAILABLE_RULES = {
    "referral-unresolved": "No approved cross-resource missing consultant report check in general PIQI reporting.",
    "code-system-mismatch": "Requires terminology validation, beyond recognition of the system URI.",
    "code-version-unknown": "Requires an authorized versioned terminology snapshot.",
    "resource-type-missing": "No configured feed-wide required resource type presence check in PIQI reporting.",
}
DEDUP_TYPES = {"Observation", "Condition"}


def reference_rubric():
    catalog = {spec.instance_id: spec for spec in build_sam_catalog()}
    criteria = [
        {
            "sam": name,
            "data_class": catalog[name].data_class,
            "entity": catalog[name].entity,
            "scoring_effect": "scoring",
            "criticality": False,
        }
        for name in SAM_IDS
    ]
    return build_rubric("rt-c-reference", "Reference workflow selected PIQI checks", criteria)


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def bundle_resources(directory: Path, overlay: Path | None = None) -> Iterator[dict]:
    paths = {p.name: p for p in directory.glob("*.json")}
    if overlay is not None:
        paths.update({p.name: p for p in overlay.glob("*.json")})
    if not paths:
        raise ValueError(f"No FHIR bundles in {directory}")
    for name in sorted(paths):
        doc = json.loads(paths[name].read_text())
        if doc.get("resourceType") != "Bundle":
            raise ValueError(f"Expected a FHIR Bundle: {paths[name]}")
        yield from (entry["resource"] for entry in doc["entry"])


def ndjson_resources(directory: Path, *, compressed: bool = False) -> Iterator[dict]:
    files = sorted(directory.glob("*.ndjson.gz" if compressed else "*.ndjson"))
    if not files:
        raise ValueError(f"No NDJSON input files in {directory}")
    for path in files:
        opener = gzip.open if compressed else open
        with opener(path, "rt", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    yield json.loads(line)


def input_file_digest(directory: Path, pattern: str) -> str:
    files = {}
    for path in sorted(directory.glob(pattern)):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        files[path.name] = digest.hexdigest()
    if not files:
        raise ValueError(f"No matching input files in {directory}")
    return hashlib.sha256(canonical_json(files).encode()).hexdigest()


def _snapshot_digest(connection) -> str:
    # Stream canonical rows rather than materializing MIMIC's whole snapshot in Python.
    cursor = connection.execute("SELECT resource FROM resources ORDER BY resourceType, id")
    digest = hashlib.sha256()
    while rows := cursor.fetchmany(4096):
        for (resource,) in rows:
            digest.update((canonical_json(json.loads(resource)) + "\n").encode())
    return digest.hexdigest()


def run_report(
    resources: Iterable[dict],
    out: Path,
    *,
    variant: str,
    run_deduplication: bool = True,
    workload_assessments: tuple[Mapping[str, Any], ...] = (),
    source_digest: str | None = None,
) -> dict:
    """Source -> loaded snapshot -> dedup findings -> PIQI report, twice on the same snapshot."""
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    counts: Counter[str] = Counter()
    dedup_input: list[dict] = []
    with duckdb.connect(config={"allow_unsigned_extensions": "true"}) as connection:
        backends = register(connection)
        loader = FHIRDataLoader(connection)
        batch = []
        for resource in resources:
            counts[resource["resourceType"]] += 1
            batch.append(resource)
            if run_deduplication and resource["resourceType"] in DEDUP_TYPES:
                dedup_input.append(resource)
            if len(batch) == 32768:
                loader.load_resources(batch)
                batch = []
        if batch:
            loader.load_resources(batch)
        loaded = dict(
            connection.execute("SELECT resourceType, count(*) FROM resources GROUP BY 1").fetchall()
        )
        before = _snapshot_digest(connection)
        loaded_seconds = time.perf_counter() - started
        dedup_started = time.perf_counter()
        linkage = []
        dedup = {"status": "not requested", "resource_types": sorted(DEDUP_TYPES)}
        if run_deduplication:
            try:
                # The public option excludes only the quadratic curation queue sweep.
                result = run_dedup(dedup_input, "rt-c", cross_bucket_near_misses=False)
                linkage = result.linkage_resources
                repeated = run_dedup(dedup_input, "rt-c", cross_bucket_near_misses=False)
                if repeated.linkage_resources != linkage:
                    raise RuntimeError("Identical dedup run changed Linkage resources")
                dedup = {
                    "status": "completed",
                    "resource_types": sorted(DEDUP_TYPES),
                    "input_records": len(dedup_input),
                    "linkages": len(linkage),
                    "rerun_identical": True,
                }
            except (
                Exception
            ) as exc:  # Record a failed stage, never report empty linkage as successful.
                linkage = []
                dedup = {
                    "status": "failed",
                    "resource_types": sorted(DEDUP_TYPES),
                    "input_records": len(dedup_input),
                    "error": f"{type(exc).__name__}: {exc}",
                }
        if dedup["status"] == "completed":
            write_json(out / "dedup-linkage.json", linkage)
        dedup_seconds = time.perf_counter() - dedup_started
        assessment_started = time.perf_counter()
        source = SourceContext("rt-c", variant)
        rubric = reference_rubric()
        report = build_quality_report(
            connection,
            rubric,
            source,
            checks=CHECKS,
            dedup_linkage=linkage,
            workload_assessments=workload_assessments,
        )
        write_quality_report(report, out)
        rerun = build_quality_report(
            connection,
            rubric,
            source,
            checks=CHECKS,
            dedup_linkage=linkage,
            workload_assessments=workload_assessments,
        )
        scorecard = evaluate_rubric(connection, rubric)
        write_json(
            out / "piqi-scorecard.json",
            {
                **scorecard.to_dict(),
                "per_data_class": scorecard.per_data_class,
                "dimension_rollup": scorecard.dimension_rollup,
                "criteria": rubric[1],
            },
        )
        after = _snapshot_digest(connection)
        if before != after:
            raise RuntimeError("Quality assessment modified the loaded source snapshot")
        if rerun != report:
            raise RuntimeError("Identical quality assessment changed findings or summary")
        ids = sorted(f.finding_id for f in report.findings)
        result_doc = {
            "variant": variant,
            "source_digest": source_digest,
            "source_counts": dict(counts),
            "loaded_counts": loaded,
            "native_backends": backends,
            "dedup": dedup,
            "rubric_sams": list(SAM_IDS),
            "snapshot_digest": before,
            "snapshot_unchanged": True,
            "rerun_identical": True,
            "finding_ids_digest": hashlib.sha256(canonical_json(ids).encode()).hexdigest(),
            "finding_count": len(ids),
            "timings_seconds": {
                "load_and_digest": loaded_seconds,
                "dedup_and_repeat": dedup_seconds,
                "assessment_export_and_repeat": time.perf_counter() - assessment_started,
            },
            "accuracy_claim": "unlabelled observations unless scored with gold",
        }
    write_json(out / "run.json", result_doc)
    return result_doc


def eligible_resources(records: Iterable[dict], rule: str, patient: str) -> set[str]:
    """Source-side eligibility for the labelled rules, independent of report results."""
    eligible = set()
    types = {
        "observation-status": {"Observation"},
        "encounter-period-order": {"Encounter"},
        "quantity-unit-absent": {"Observation"},
        "codeable-concept-without-coding": {"Condition"},
        "duplicate-event": DEDUP_TYPES,
    }[rule]
    for record in records:
        subject = record.get("subject")
        reference = subject.get("reference") if isinstance(subject, dict) else None
        if not isinstance(reference, str):
            continue
        if record["resourceType"] not in types or reference not in {
            f"Patient/{patient}",
            f"urn:uuid:{patient}",
        }:
            continue
        if rule == "quantity-unit-absent":
            quantity = record.get("valueQuantity")
            if not isinstance(quantity, dict) or quantity.get("value") is None:
                continue
        if rule == "encounter-period-order":
            period = record.get("period")
            if not isinstance(period, dict):
                continue
            start, end = period.get("start"), period.get("end")
            if not isinstance(start, str) or not isinstance(end, str):
                continue
            try:
                bounds = [
                    datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (start, end)
                ]
            except ValueError:
                continue
            if not (
                len(start) == len(end) == 10 or all(bound.tzinfo is not None for bound in bounds)
            ):
                continue
        eligible.add(f"{record['resourceType']}/{record['id']}")
    return eligible


def score_gold(report: dict, gold: dict, variant: str, run: dict, records: list[dict]) -> dict:
    """Score labelled patient/rule cases and additionally require resource attribution.

    Unlabelled findings outside the manifest are counted separately. Missing prerequisites
    and unsupported rules are explicit unassessed cases, never successful negative controls.
    A seeded patient is detected only when a finding identifies its gold target resource.
    """
    if variant not in {"clean", "corrupted", "repaired"}:
        raise ValueError(f"Unsupported gold variant {variant!r}")
    by_patient = defaultdict(list)
    for record in records:
        subject = record.get("subject")
        reference = subject.get("reference") if isinstance(subject, dict) else None
        if not isinstance(reference, str):
            continue
        if reference.startswith("Patient/"):
            by_patient[reference.removeprefix("Patient/")].append(record)
        elif reference.startswith("urn:uuid:"):
            by_patient[reference.removeprefix("urn:uuid:")].append(record)
    findings = report["findings"]
    by_finding = defaultdict(list)
    for finding in findings:
        by_finding[(finding["rule"], finding["patient_id"])].append(finding)
    summaries = {row["rule"]: row for row in report["summary"]}
    cases = []
    for row in gold["defects"]["expected_detections"]:
        for patient in row["patients"] or [None]:
            cases.append(
                {
                    "rule": row["rule"],
                    "patient": patient,
                    "resource_ids": row["resource_ids"],
                    "defect_id": row["defect_id"],
                    "expected": variant == "corrupted",
                }
            )
    for row in gold["defects"]["negative_controls"]:
        # The gold states the control's basis (PR136-R06): ``not detected`` (or the
        # pre-R06 shape with no key) is a hard expected negative; ``unknown`` means a
        # source predicate found natural instances in the patient's own clean resources,
        # so the case is neither a negative nor a seeded positive (AMUX-352).
        expectation = row.get("expected", "not detected")
        if expectation not in {"not detected", "unknown", "detected"}:
            raise ValueError(
                f"negative control for {row['rule']}/{row['patient_id']} states an "
                f"expectation the scorer does not understand: {expectation!r}"
            )
        cases.append(
            {
                "rule": row["rule"],
                "patient": row["patient_id"],
                # an explicit natural positive (expected 'detected') names its target
                # resources, or the case is refused as unattributable below
                "resource_ids": list(row.get("resource_ids", ())),
                "defect_id": None,
                "expected": expectation == "detected",
                "control_expectation": expectation,
                "natural_occurrences": row.get("natural_occurrences"),
                "source_predicate": row.get("source_predicate"),
            }
        )
    scores = defaultdict(Counter)
    matched_ids = set()
    for case in cases:
        rule = case["rule"]
        finding_rule = GOLD_RULES.get(rule)
        category = "dedup" if rule == "duplicate-event" else "feed-check"
        if not finding_rule:
            category = (
                "terminology"
                if rule in {"code-system-mismatch", "code-version-unknown"}
                else "unavailable-check"
            )
        case["category"] = category
        reason = UNAVAILABLE_RULES.get(rule)
        if finding_rule is None and reason is None:
            reason = "No configured report rule for this gold criterion."
        patient = case["patient"]
        if finding_rule and patient is None:
            reason = "Gold manifest has no patient attribution."
        targets = set()
        if finding_rule and patient is not None:
            eligible = eligible_resources(by_patient.get(patient, []), finding_rule, patient)
            if finding_rule == "duplicate-event" and run["dedup"]["status"] != "completed":
                reason = "Dedup assessment unavailable."
            elif (
                finding_rule == "duplicate-event"
                and case["expected"]
                and len(set(case["resource_ids"])) < 2
            ):
                reason = "Gold seed repeats the same resource identity; temporal Linkage represents distinct identities."
            elif not eligible or (finding_rule == "duplicate-event" and len(eligible) < 2):
                reason = "No applicable source records for this labelled patient and rule."
            elif finding_rule != "duplicate-event" and not summaries.get(finding_rule, {}).get(
                "assessed_records"
            ):
                reason = "Check has no assessable records."
            elif case["expected"]:
                # an explicit natural positive control (expected 'detected') carries the
                # same attribution discipline as a seeded detection: no gold targets, no TP
                if case["defect_id"] is None and not case["resource_ids"]:
                    reason = "An explicit natural positive control must name its gold target resources."
                else:
                    # Resolve every bare gold ID against the patient and expected resource type(s).
                    for resource_id in case["resource_ids"]:
                        matches = {ref for ref in eligible if ref.rsplit("/", 1)[-1] == resource_id}
                        if len(matches) != 1:
                            reason = "Gold target absent, inapplicable or ambiguous in this variant."
                            break
                        targets.update(matches)
        candidates = by_finding.get((finding_rule, patient), [])
        if case["expected"] and targets:
            if finding_rule == "duplicate-event":
                candidates = [f for f in candidates if targets <= set(f["evidence"].split(", "))]
            else:
                candidates = [f for f in candidates if f["resource"] in targets]
        if reason:
            outcome = "unassessed"
        elif case["expected"]:
            outcome = "TP" if candidates else "FN"
        elif case.get("control_expectation") == "unknown":
            # Source-verified natural occurrence (AMUX-352): the gold says the rule MAY
            # fire without any seeded defect, so firing is a correct detection of a real
            # issue and not firing breaks no seeded contract. Neither FP nor TN: the
            # case sits outside the labelled precision/recall denominators, reported in
            # its own class so precision at scale can be asserted over decided cases.
            outcome = "natural"
        else:
            outcome = "FP" if candidates else "TN"
        scores[rule][outcome] += 1
        case.update(
            outcome=outcome,
            reason=reason
            or ("No finding attributes the labelled target." if outcome == "FN" else None),
            finding_ids=[f["finding_id"] for f in candidates],
        )
        if not reason:
            matched_ids.update(case["finding_ids"])
    rows = []
    categories = defaultdict(Counter)
    for rule, count in sorted(scores.items()):
        category = next(c["category"] for c in cases if c["rule"] == rule)
        categories[category].update(count)
        rows.append(_score_row(rule, category, count))
    totals = Counter()
    for count in scores.values():
        totals.update(count)
    return {
        "unit": "labelled patient/rule case, with resource attribution for positive cases",
        "totals": _score_row("all", "all", totals),
        "scored_cases_exact": not (totals["FP"] or totals["FN"])
        and bool(totals["TP"] or totals["TN"]),
        "all_cases_assessed": bool(cases) and not totals["unassessed"],
        "rules": rows,
        "categories": [_score_row(k, k, c) for k, c in sorted(categories.items())],
        "cases": cases,
        "unreviewed_findings": len(findings) - len(matched_ids),
        "unreviewed_findings_by_rule": dict(
            Counter(f["rule"] for f in findings if f["finding_id"] not in matched_ids)
        ),
    }


def _score_row(rule: str, category: str, count: Counter) -> dict:
    tp, fp, fn, tn, unavailable, natural = (
        count[k] for k in ("TP", "FP", "FN", "TN", "unassessed", "natural")
    )
    return {
        "rule": rule,
        "category": category,
        "TP": tp,
        "FP": fp,
        "FN": fn,
        "TN": tn,
        "unassessed": unavailable,
        "natural": natural,
        "labelled": tp + fp + fn + tn + unavailable + natural,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
    }


def run_prepared(clean: Path, prepared: Path, out: Path) -> dict:
    gold = json.loads((prepared / "gold.json").read_text())
    manifest = json.loads((prepared / "prepared.json").read_text())
    variants = manifest["variants"]
    if hashlib.sha256(canonical_json(gold).encode()).hexdigest() != manifest["gold_digest"]:
        raise ValueError("RT-A gold manifest digest does not match prepared.json")
    repair = json.loads((prepared / "variants" / "repaired" / "repair_log.json").read_text())
    if repair["digest"] != variants["clean"]["digest"] or repair["equals_clean"] is not True:
        raise ValueError("RT-A repair proof does not restore the clean input")
    summary = {}
    for variant in ("clean", "corrupted", "repaired"):
        # RT-A commits a corrupted overlay and a repair proof, where repaired content
        # has the same source digest as clean. Re-use the clean input only after checking that proof.
        overlay = prepared / "variants" / "corrupted" / "fhir" if variant == "corrupted" else None
        resources = list(bundle_resources(clean, overlay))
        digest = normalized_digest(resources)
        if digest != variants[variant]["digest"]:
            raise ValueError(f"{variant} input disagrees with RT-A prepared manifest digest")
        directory = out / variant
        run = run_report(resources, directory, variant=variant, source_digest=digest)
        report = json.loads((directory / "findings.json").read_text())
        scores = score_gold(report, gold, variant, run, resources)
        write_json(directory / "gold-diff.json", scores)
        for key, filename in (("rules", "rule-scores.csv"), ("categories", "category-scores.csv")):
            rows = scores[key]
            with (directory / filename).open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
        summary[variant] = {
            **run,
            "gold_scores": scores["categories"],
            "gold_totals": scores["totals"],
            "scored_cases_exact": scores["scored_cases_exact"],
            "all_cases_assessed": scores["all_cases_assessed"],
        }
        if variant == "repaired":
            summary[variant]["input_note"] = (
                "RT-A repair log proves equal content digest; assessed clean files as that equivalent snapshot. This step does not execute the repair."
            )
    if summary["clean"]["finding_ids_digest"] != summary["repaired"]["finding_ids_digest"]:
        raise RuntimeError("Repaired variant with clean digest has different finding identities")
    write_json(out / "summary.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--clean", type=Path)
    source.add_argument("--mimic", type=Path)
    source.add_argument("--combined", "--snapshot", dest="combined", type=Path)
    parser.add_argument("--prepared", type=Path)
    parser.add_argument(
        "--mimic-dedup",
        action="store_true",
        help="Also assess Observation/Condition duplicates in the MIMIC corpus",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.clean:
        if args.prepared:
            run_prepared(args.clean, args.prepared, args.out)
        else:
            run_report(bundle_resources(args.clean), args.out, variant="clean")
    elif args.mimic:
        old_umask = os.umask(0o077)
        try:
            args.out.mkdir(parents=True, mode=0o700, exist_ok=False)
            before = input_file_digest(args.mimic, "*.ndjson.gz")
            run_report(
                ndjson_resources(args.mimic, compressed=True),
                args.out,
                variant="mimic",
                run_deduplication=args.mimic_dedup,
                source_digest=before,
            )
            if input_file_digest(args.mimic, "*.ndjson.gz") != before:
                raise RuntimeError("MIMIC input files changed during assessment")
        finally:
            os.umask(old_umask)
    else:
        # Assess both clinical and claims records together without modifying source identity.
        # RT-B patient crosswalk Linkage expresses identity, not duplicate events.
        from itertools import chain

        from .snapshot import verify_snapshot

        manifest = verify_snapshot(args.combined)
        run_report(
            chain(
                bundle_resources(args.combined / "clinical"),
                ndjson_resources(args.combined / "claims"),
                ndjson_resources(args.combined / "linkage"),
            ),
            args.out,
            variant="combined",
            source_digest=hashlib.sha256(canonical_json(manifest).encode()).hexdigest(),
        )
        if verify_snapshot(args.combined) != manifest:
            raise RuntimeError("Combined snapshot manifest changed during assessment")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
