"""Measure relevance and correction impact on reference-workflow snapshots.

Run with the local QI-Core 2025 input directory and RT-A/RT-B artifacts. All
patient-level output goes into the caller's local output directory. The official
test case is a second oracle, separate from the synthetic generator's gold.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import duckdb
from rt_b.reconcile import canonical_json, normalized_digest

from fhir4ds import register
from fhir4ds.cql import parse_cql
from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.piqi.reporting import SourceContext, build_quality_report, write_quality_report
from fhir4ds.sources.base import quote_sql_literal
from fhir4ds.workload import (
    CandidateStatus,
    ReplayError,
    ReplayFinding,
    assess_workload,
    build_candidates,
    extract_workload,
    file_snapshot_identity,
    render_listing,
    run_baseline,
    run_replay,
)

from .quality import CHECKS, reference_rubric
from .snapshot import verify_snapshot

MEASURES = {
    "CMS125": "CMS125FHIRBreastCancerScreening",
    "CMS50": "CMS50FHIRCRLReceiptofSpecialistReport",
    "CMS122": "CMS122FHIRDiabetesAssessGreaterThan9Percent",
}
POPULATIONS = {
    "initial_population": "Initial Population",
    "denominator": "Denominator",
    "numerator": "Numerator",
}
PARAMETERS = {"Measurement Period": {"start": "2026-01-01", "end": "2026-12-31"}}
OFFICIAL_CASES = {
    "CMS125": "6226b04f-5e2d-4977-9169-8e9451ffa939",
    "CMS50": "2feec6c6-7250-4391-a4ee-0d5006cc70bc",
}
MAMMOGRAM = "fd6d4034-71cf-4946-97b9-45292eeb05e1"


def dump(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def read(path: Path) -> Any:
    return json.loads(path.read_text())


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resources(paths: list[Path]) -> list[dict]:
    """Read reference bundle entries or individual resources, preserving copies."""
    output = []
    for path in paths:
        docs = (
            [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            if path.suffix == ".ndjson"
            else [read(path)]
        )
        for doc in docs:
            if doc["resourceType"] == "Bundle":
                output.extend(entry["resource"] for entry in doc["entry"])
            else:
                output.append(doc)
    return output


def make_snapshot(path: Path, records: list[dict]) -> dict:
    if path.exists():
        raise FileExistsError(path)
    with duckdb.connect(str(path), config={"threads": 4, "memory_limit": "8GB"}) as con:
        FHIRDataLoader(con).load_resources(records)
        counts = dict(
            con.execute(
                "SELECT resourceType, count(*) FROM resources GROUP BY resourceType"
            ).fetchall()
        )
        ids = [
            row[0]
            for row in con.execute(
                "SELECT id FROM resources WHERE resourceType = 'Patient' ORDER BY id"
            ).fetchall()
        ]
    return {"counts": counts, "patient_ids": ids, "sha256": sha256(path)}


def library_loader(directory: Path):
    def load(name: str, version: str | None = None) -> str | None:
        choices = [
            directory / f"{name}-{version}.cql",
            directory / str(version) / f"{name}.cql",
            directory / f"{name}.cql",
        ]
        return next((path.read_text() for path in choices if path.is_file()), None)

    return load


def compare_flags(expected: dict, actual: dict) -> dict:
    """Count original gold cells independently; unknown cells stay unknown."""
    mismatches = []
    reviewed = unknown = 0
    for patient, flags in sorted(expected.items()):
        for label, value in flags.items():
            if value is None:
                unknown += 1
                continue
            if not isinstance(value, bool):
                raise ValueError(f"Invalid gold value {value!r}")
            reviewed += 1
            observed = actual.get(patient, {}).get(label)
            if observed is not value:
                mismatches.append(
                    {
                        "patient_id": patient,
                        "population": label,
                        "expected": value,
                        "actual": observed,
                    }
                )
    return {
        "reviewed_cells": reviewed,
        "unknown_cells": unknown,
        "matching_cells": reviewed - len(mismatches),
        "mismatches": mismatches,
        "patients_missing": sorted(set(expected) - set(actual)),
        "patients_without_gold": sorted(set(actual) - set(expected)),
    }


def gold_parameters(gold: dict) -> dict:
    period = gold["populations"]["measurement_period"]
    return {"Measurement Period": {"start": period["start"], "end": period["end"]}}


def gold_flags(gold: dict, measure: str) -> dict:
    population = gold["populations"][measure]
    if population["library"] != MEASURES[measure]:
        raise ValueError(f"Gold library differs for {measure}")
    rows = population["per_patient"]
    if len({row["patient_id"] for row in rows}) != len(rows):
        raise ValueError(f"Duplicate patient gold for {measure}")
    return {row["patient_id"]: {label: row[label] for label in POPULATIONS} for row in rows}


def official_gold(case: Path) -> tuple[list[dict], dict]:
    docs = [read(path) for path in sorted(case.glob("*.json"))]
    docs = [doc for doc in docs if doc["resourceType"] != "Bundle"]
    report = next(r for r in docs if r["resourceType"] == "MeasureReport")
    if report["period"] != PARAMETERS["Measurement Period"]:
        raise ValueError("Official fixture measurement period differs from the reference run")
    flags = {
        pop["code"]["coding"][0]["code"].replace("-", "_"): bool(pop["count"])
        for pop in report["group"][0]["population"]
    }
    patients = [r["id"] for r in docs if r["resourceType"] == "Patient"]
    if patients != [case.name]:
        raise ValueError("Official fixture patient identity differs from its directory")
    return [r for r in docs if r["resourceType"] != "MeasureReport"], {
        case.name: {label: flags[label] for label in POPULATIONS}
    }


def valueset_candidates(qicore: Path) -> list[Path]:
    # These are the QI-Core and supplemental fixture sources used by the
    # repository's existing conformance workflow. Every actual input is hashed.
    directories = [
        qicore / "vocabulary" / "valueset" / "external",
        qicore.resolve().parents[1] / "valuesets",
    ]
    return [path for directory in directories for path in sorted(directory.glob("*.json"))]


def options(measure: str, qicore: Path, parameters: dict = PARAMETERS) -> dict:
    source = (qicore / "cql" / f"{MEASURES[measure]}.cql").read_text()
    loader = library_loader(qicore / "cql")
    parsed = parse_cql(source)
    contract = extract_workload(
        source,
        loader,
        workload_id=measure,
        workload_version=parsed.version,
        kind="measure",
        populations=POPULATIONS,
    )
    # Supply the official expansions for every declaration in the authored
    # include closure (including declarations beyond selected populations).
    # Any missing referenced expansion remains missing for the baseline gate.
    declared = {term.id for term in parsed.valuesets}
    for library in contract.libraries[1:]:
        included = loader(library.name, library.declared_version or library.version)
        if included is not None:
            declared.update(term.id for term in parse_cql(included).valuesets)
    value_set_paths = []
    for path in valueset_candidates(qicore):
        if read(path).get("url") in declared:
            value_set_paths.append(path)
    return {
        "contract": contract,
        "cql_text": source,
        "library_loader": loader,
        "populations": POPULATIONS,
        "parameters": parameters,
        "value_set_paths": value_set_paths,
    }


def assess(snapshot: Path, opts: dict, baseline, directory: Path) -> dict:
    """Read the identical snapshot and terminology used by the baseline."""
    with duckdb.connect(
        config={"allow_unsigned_extensions": "true", "threads": 4, "memory_limit": "8GB"}
    ) as con:
        con.execute(
            f"ATTACH {quote_sql_literal(str(snapshot.resolve(strict=True)))} AS rt_c_snapshot (READ_ONLY)"
        )
        con.execute("CREATE VIEW resources AS SELECT * FROM rt_c_snapshot.main.resources")
        valuesets = []
        for path in opts["value_set_paths"]:
            valuesets.extend(resources(sorted(path.glob("*.json")) if path.is_dir() else [path]))
        # The terms are provided verbatim by the official expansion files.
        if valuesets:
            FHIRDataLoader(con, create_table=False).load_valuesets(valuesets)
        assessment = assess_workload(
            opts["contract"],
            con,
            loaded_valuesets={v["url"] for v in valuesets},
            population_flags=baseline.to_dict() if baseline else None,
            snapshot_identity=file_snapshot_identity(snapshot),
        ).to_dict()
    dump(directory / "assessment.json", assessment)
    return assessment


def run_measure(
    snapshot: Path,
    measure: str,
    qicore: Path,
    directory: Path,
    expected: dict | None = None,
    *,
    supplied_options: dict | None = None,
) -> tuple[dict, Any, dict]:
    directory.mkdir(parents=True, exist_ok=True)
    opts = supplied_options if supplied_options is not None else options(measure, qicore)
    contract = opts["contract"]
    dump(directory / "contract.json", contract.to_dict())
    dump(
        directory / "terminology_inputs.json",
        [{"file": path.name, "sha256": sha256(path)} for path in opts["value_set_paths"]],
    )
    (directory / "requirements.md").write_text(render_listing(contract, format="markdown"))
    baseline = None
    outcome: dict = {
        "measure": measure,
        "parameters": opts.get("parameters"),
        "assessment_connection": {"threads": 4, "memory_limit": "8GB"},
    }
    try:
        baseline = run_baseline(snapshot, **opts)
    except ReplayError as exc:
        outcome.update({"baseline_status": "failed", "error": str(exc)})
    else:
        dump(directory / "baseline.json", baseline.to_dict())
        outcome.update(
            {
                "baseline_status": "completed",
                "population_counts": {
                    label: sum(row[label] for row in baseline.flags.values())
                    for label in POPULATIONS
                },
                "gold_comparison": compare_flags(expected, baseline.flags)
                if expected is not None
                else None,
            }
        )
    comparison = outcome.get("gold_comparison")
    verified = (
        comparison is not None
        and comparison["reviewed_cells"] > 0
        and not comparison["mismatches"]
        and not comparison["patients_missing"]
        and not comparison["patients_without_gold"]
        and not comparison["unknown_cells"]
    )
    outcome["contract_coverage"] = contract.to_dict()["coverage"]
    outcome["baseline_attached"] = verified
    outcome["baseline_truth"] = (
        ("independently_verified" if verified else "observed_only") if baseline else "unavailable"
    )
    dump(directory / "summary.json", outcome)
    assessment = assess(snapshot, opts, baseline if verified else None, directory)
    outcome["assessment_statuses"] = {
        status: sum(row["status"] == status for row in assessment["requirements"])
        for status in sorted({row["status"] for row in assessment["requirements"]})
    }
    dump(directory / "summary.json", outcome)
    return assessment, baseline, opts


def report(snapshot: Path, assessments: list[dict], directory: Path, *, full: bool = False):
    with duckdb.connect(
        config={"allow_unsigned_extensions": "true", "threads": 4, "memory_limit": "8GB"}
    ) as con:
        con.execute(
            f"ATTACH {quote_sql_literal(str(snapshot.resolve(strict=True)))} AS rt_c_snapshot (READ_ONLY)"
        )
        con.execute("CREATE VIEW resources AS SELECT * FROM rt_c_snapshot.main.resources")
        register(con)
        result = build_quality_report(
            con,
            reference_rubric() if full else None,
            SourceContext("RT-C", "reference"),
            checks=CHECKS,
            workload_assessments=assessments,
        )
    write_quality_report(result, directory)
    return result


def status_replay(
    snapshot: Path,
    opts: dict,
    finding,
    original_status: str,
    expected_before: dict,
    expected_after: dict,
) -> dict:
    """Replay an authored repair, with its original patient and finding identity."""
    before_digest = sha256(snapshot)
    projection = json.loads(finding.workloads or "[]")
    potential = any(
        row["workload"] == opts["contract"].workload.id and row["relevance"] == "potential"
        for row in projection
    )
    result = run_replay(
        snapshot,
        **opts,
        findings=[ReplayFinding(finding.finding_id, finding.patient_id, potential)],
        edits={
            finding.finding_id: [
                {
                    "op": "set_field",
                    "resource": finding.resource,
                    "path": "status",
                    "value": original_status,
                }
            ]
        },
    )
    impact = result.impacts[finding.finding_id]
    if sha256(snapshot) != before_digest:
        raise RuntimeError("Replay changed original snapshot bytes")
    return {
        "finding_id": finding.finding_id,
        "patient_id": finding.patient_id,
        "resource": finding.resource,
        "candidate_relevance": projection,
        "potential": potential,
        "impact": impact,
        "original_sha256": before_digest,
        "original_unchanged": True,
        "expected_before": expected_before,
        "expected_after": expected_after,
        "before_matches": impact["before"] == expected_before,
        "after_matches": impact["after"] == expected_after,
    }


def candidates_for(snapshot: Path, opts: dict, baseline, directory: Path, name: str) -> dict:
    """OBSERVED absences and CANDIDATE values on the ASSESSMENT connection.

    ``report()`` registers its connection; the record query reads ``trim``,
    which is the CQL ``Trim`` macro there (AMUX-353), so candidates are built
    here, on an unregistered connection with the terminology ``assess`` reads.
    A candidates file never contains a confirmation."""
    with duckdb.connect(
        config={"allow_unsigned_extensions": "true", "threads": 4, "memory_limit": "8GB"}
    ) as con:
        con.execute(
            f"ATTACH {quote_sql_literal(str(snapshot.resolve(strict=True)))} AS rt_c_snapshot (READ_ONLY)"
        )
        con.execute("CREATE VIEW resources AS SELECT * FROM rt_c_snapshot.main.resources")
        valuesets = []
        for path in opts["value_set_paths"]:
            valuesets.extend(resources(sorted(path.glob("*.json")) if path.is_dir() else [path]))
        if valuesets:
            FHIRDataLoader(con, create_table=False).load_valuesets(valuesets)
        result = build_candidates(
            opts["contract"],
            con,
            loaded_valuesets={v["url"] for v in valuesets},
            baseline=baseline.to_dict() if baseline else None,
            snapshot_identity=file_snapshot_identity(snapshot),
        )
    dump(directory / f"{name}_candidates.json", result.to_dict())
    return result.to_dict()


def missing_status_replay(snapshot: Path, opts: dict, finding, baseline, directory: Path) -> dict:
    """Propose the missing status from the requirement and replay the proposal.

    FHIR4-191 (AMUX-351): the absence is OBSERVED, the value is a CANDIDATE
    derived only from the requirement's expected value (a witness, never found
    in the data), and only the replay — on a scratch copy — says whether the
    population changed. Each proposed candidate on the finding's resource is
    replayed on its own."""
    before_digest = sha256(snapshot)
    document = candidates_for(snapshot, opts, baseline, directory, "missing_status")
    contract = opts["contract"]
    proposed = []
    for candidate in document["candidates"]:
        if candidate["status"] != CandidateStatus.PROPOSED.value:
            continue
        if candidate["observed"]["resource_id"] != finding.resource:
            continue
        if not any(
            dep.population == "numerator"
            for dep in contract.requirement(candidate["observed"]["requirement_id"]).dependency
        ):
            continue  # the requirements the numerator does not reach are not this replay's question
        proposed.append(candidate)
    if not proposed:
        dump(directory / "missing_status_replay.json", {"status": "no_candidate"})
        return {"status": "no_candidate", "candidates": document}
    from fhir4ds.workload.evidence import MissingFieldCandidate
    from fhir4ds.workload.identity import WorkloadIdentity

    result = run_replay(
        snapshot,
        **opts,
        findings=[],
        edits={},
        candidates=[MissingFieldCandidate.from_dict(c) for c in proposed],
        candidates_identity=WorkloadIdentity.from_dict(document["identity"]),
    )
    if sha256(snapshot) != before_digest:
        raise RuntimeError("Replay changed original snapshot bytes")
    impacts = result.to_dict()["impacts"]
    confirmed = [
        cid for cid, item in impacts.items()
        if item.get("confirmation") == "confirmed"
        and any(c["population"] == "numerator" and c["before"] is False and c["after"] is True
                for c in item["changed"])
    ]
    outcome = {
        "status": "replayed",
        "finding_id": finding.finding_id,
        "patient_id": finding.patient_id,
        "resource": finding.resource,
        "observed": document["observed"],
        "candidates": proposed,
        "impacts": impacts,
        "confirmed": confirmed,
        "numerator_false_to_true": bool(confirmed),
        "original_sha256": before_digest,
        "original_unchanged": True,
    }
    dump(directory / "missing_status_replay.json", outcome)
    return outcome


def official_run(qicore: Path, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for measure, case_id in OFFICIAL_CASES.items():
        dest = directory / measure
        dest.mkdir()
        records, expected = official_gold(
            qicore / "tests" / "measure" / MEASURES[measure] / case_id
        )
        snapshot = dest / "original.duckdb"
        dump(dest / "original_identity.json", make_snapshot(snapshot, records))
        run_measure(snapshot, measure, qicore, dest / "original", expected)
        if measure != "CMS125":
            continue
        # The official numerator=1 case contains exactly one mammogram.
        # Missing status fails Status.isFinal(), so no qualifying mammogram.
        # The qualifying encounter, birth date and sex are untouched.
        observation = [r for r in records if r["resourceType"] == "Observation"]
        if (
            len(observation) != 1
            or observation[0]["id"] != MAMMOGRAM
            or observation[0]["status"] != "final"
        ):
            raise ValueError("Reviewed official case changed")
        original_status = observation[0].pop("status")
        corrupted = dest / "corrupted.duckdb"
        dump(dest / "corrupted_identity.json", make_snapshot(corrupted, records))
        expected_before = expected[case_id] | {"numerator": False}
        assessment, baseline, opts = run_measure(
            corrupted, measure, qicore, dest / "corrupted", {case_id: expected_before}
        )
        findings = report(corrupted, [assessment], dest / "corrupted" / "report").findings
        target = [
            row
            for row in findings
            if row.rule == "observation-status" and row.resource == f"Observation/{MAMMOGRAM}"
        ]
        if len(target) != 1 or target[0].patient_id != case_id:
            raise RuntimeError("Missing or wrongly attributed gold observation-status finding")
        if baseline is None:
            dump(dest / "replay.json", {"status": "baseline_failed"})
            continue
        dump(
            dest / "replay.json",
            status_replay(
                corrupted, opts, target[0], original_status, expected_before, expected[case_id]
            ),
        )
        # FHIR4-191: the authored removal is proposed from the requirement and replayed
        missing = missing_status_replay(corrupted, opts, target[0], baseline, dest)
        dump(dest / "missing_status_replay.json", missing)


def cohort_run(
    qicore: Path,
    records: list[dict],
    directory: Path,
    gold: dict | None = None,
    parameters: dict | None = None,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = directory / "snapshot.duckdb"
    identity = make_snapshot(snapshot, records)
    dump(directory / "snapshot_identity.json", identity)
    selected = ["CMS125", "CMS50"]
    # CMS68 is encounter-based and returns resource lists rather than patient
    # Booleans, so it is not a valid third workload for this replay API. Use
    # CMS122 when the source actually carries a diabetes ValueSet code.
    diabetes_url = next(
        term.id
        for term in parse_cql((qicore / "cql" / f"{MEASURES['CMS122']}.cql").read_text()).valuesets
        if term.name == "Diabetes"
    )
    diabetes_pairs = set()
    for path in valueset_candidates(qicore):
        value_set = read(path)
        if value_set.get("url") == diabetes_url:
            diabetes_pairs.update(
                (item.get("system"), item.get("code"))
                for item in value_set.get("expansion", {}).get("contains", [])
            )
    diabetes_count = sum(
        1
        for r in records
        if r["resourceType"] == "Condition"
        and any(
            (item.get("system"), item.get("code")) in diabetes_pairs
            for item in r.get("code", {}).get("coding", [])
        )
    )
    if diabetes_count:
        selected.append("CMS122")
    dump(
        directory / "workload_selection.json",
        {
            "selected": selected,
            "diabetes_value_set": diabetes_url,
            "diabetes_expansion_codes": len(diabetes_pairs),
            "matching_condition_occurrences": diabetes_count,
            "interpretation": "Selection evidence only: exact system/code in the supplied diabetes expansion. Does not establish a qualifying encounter or measurement-period denominator.",
        },
    )
    assessments = []
    for measure in selected:
        expected = gold_flags(gold, measure) if gold and measure in gold["populations"] else None
        opts = options(
            measure, qicore, gold_parameters(gold) if gold else (parameters or PARAMETERS)
        )
        assessment, _, _ = run_measure(
            snapshot, measure, qicore, directory / measure, expected, supplied_options=opts
        )
        assessments.append(assessment)
    report(snapshot, assessments, directory / "report", full=True)
    if sha256(snapshot) != identity["sha256"]:
        raise RuntimeError("Assessment or reporting changed original snapshot")


def shared_status_replay(qicore: Path, clean: list[dict], prepared: Path, directory: Path) -> None:
    """Verify the RT-A status removal and isolate that repair in scratch data.

    The RT-A tutorial names this change as having no CMS125/CMS50 impact.
    Require the tutorial scope and independent gold to agree before using that
    expectation. Larger tiers require their own reviewed correction impacts.
    """
    gold = read(prepared / "gold.json")
    manifest = read(prepared / "prepared.json")
    if normalized_digest(clean) != manifest["variants"]["clean"]["digest"]:
        raise ValueError("Clean clinical data does not match RT-A manifest")
    variant = prepared / "variants" / "corrupted"
    # RT-A's changed files are overlays; replace the whole authored bundle.
    # For this tutorial all three patient files changed. Shared entities remain.
    variant_info = read(variant / "variant.json")
    changed_resources = resources(sorted((variant / "fhir").glob("*.json")))
    target = next(
        row
        for row in gold["defects"]["expected_detections"]
        if row["defect_id"] == "observation_status_missing"
    )
    rid, pid = target["resource_ids"][0], target["patients"][0]
    original = next(r for r in clean if r["resourceType"] == "Observation" and r["id"] == rid)
    # The gold manifest identifies the removed status. For replay, isolate that
    # one gold mutation on a scratch input so no other defect changes the
    # expected populations. Verify the overlay contains the exact missing field.
    changed = [
        r for r in changed_resources if r["resourceType"] == "Observation" and r["id"] == rid
    ]
    if len(changed) != 1 or "status" in changed[0]:
        raise ValueError("RT-A status corruption is absent or ambiguous")
    if not variant_info["changed_files"]:
        raise ValueError("RT-A variant has no changed files")
    isolated = [
        r if r is not original else {key: value for key, value in r.items() if key != "status"}
        for r in clean
    ]
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = directory / "snapshot.duckdb"
    dump(directory / "snapshot_identity.json", make_snapshot(snapshot, isolated))
    outcomes = {}
    for measure in ("CMS125", "CMS50"):
        expected = gold_flags(gold, measure)
        if manifest["tier"] != "tutorial" or not all(
            value is False for value in expected[pid].values()
        ):
            outcomes[measure] = {
                "status": "unavailable",
                "reason": "No independent before/after gold for this tier",
            }
            continue
        assessment, baseline, opts = run_measure(
            snapshot,
            measure,
            qicore,
            directory / measure,
            expected,
            supplied_options=options(measure, qicore, gold_parameters(gold)),
        )
        findings = report(snapshot, [assessment], directory / measure / "report").findings
        match = [
            row
            for row in findings
            if row.rule == "observation-status"
            and row.resource == f"Observation/{rid}"
            and row.patient_id == pid
        ]
        if len(match) != 1:
            outcomes[measure] = {
                "status": "finding_missing_or_ambiguous",
                "matching_findings": len(match),
            }
        elif baseline is None:
            outcomes[measure] = {"status": "baseline_failed", "finding_id": match[0].finding_id}
        else:
            outcomes[measure] = status_replay(
                snapshot, opts, match[0], original["status"], expected[pid], expected[pid]
            )
    dump(directory / "gold_replay.json", outcomes)


SMOKE_CQL = """library RTCSmoke version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Initial Population": Patient.active = true
define "Denominator": "Initial Population"
define "Numerator": exists ([Observation] O where O.status = 'final')
"""


def smoke(directory: Path, *, missing_status: bool = True) -> dict:
    """Small independent API smoke; not a substitute for CMS workload gold."""
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = directory / "snapshot.duckdb"
    records = [
        {"resourceType": "Patient", "id": "case-positive", "active": True},
        {
            "resourceType": "Observation",
            "id": "obs-missing-status",
            "subject": {"reference": "Patient/case-positive"},
            "code": {"text": "synthetic"},
        },
        {"resourceType": "Patient", "id": "case-negative", "active": False},
    ]
    if not missing_status:
        records[1]["status"] = "invalid-status"
    dump(directory / "snapshot_identity.json", make_snapshot(snapshot, records))
    contract = extract_workload(
        SMOKE_CQL,
        workload_id="RTCSmoke",
        workload_version="1.0.0",
        kind="measure",
        populations=POPULATIONS,
    )
    opts = {
        "contract": contract,
        "cql_text": SMOKE_CQL,
        "library_loader": None,
        "populations": POPULATIONS,
        "value_set_paths": [],
    }
    expected_before = {
        "case-positive": {"initial_population": True, "denominator": True, "numerator": False},
        "case-negative": {"initial_population": False, "denominator": False, "numerator": False},
    }
    assessment, baseline, _ = run_measure(
        snapshot, "RTCSmoke", Path("."), directory, expected_before, supplied_options=opts
    )
    if baseline is None:
        raise RuntimeError("Authored smoke workload failed baseline")
    findings = report(snapshot, [assessment], directory / "report").findings
    match = [
        row
        for row in findings
        if row.rule == "observation-status" and row.resource == "Observation/obs-missing-status"
    ]
    if len(match) != 1 or match[0].patient_id != "case-positive":
        raise RuntimeError("Missing or wrongly attributed smoke finding")
    expected_after = expected_before["case-positive"] | {"numerator": True}
    outcome = status_replay(
        snapshot, opts, match[0], "final", expected_before["case-positive"], expected_after
    )
    dump(directory / "replay.json", outcome)
    # FHIR4-191: a missing status is proposed from the requirement and replayed;
    # a wrong status has nothing to add (the field is present: not an absence)
    if missing_status:
        outcome["missing_status"] = missing_status_replay(
            snapshot, opts, match[0], baseline, directory)
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qicore", required=True, type=Path, help="QI-Core 2025 input directory")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--clinical", type=Path, help="Directory of clean clinical FHIR bundles")
    parser.add_argument(
        "--gold",
        type=Path,
        help="RT-A gold.json for the clinical scope; supplies period only for combined input",
    )
    parser.add_argument("--combined", type=Path, help="RT-B snapshot directory")
    parser.add_argument("--official", action="store_true")
    parser.add_argument(
        "--smoke", action="store_true", help="Run the small authored replay API check"
    )
    parser.add_argument("--prepared", type=Path, help="RT-A prepared directory for status repair")
    args = parser.parse_args(argv)
    os.umask(0o077)
    if not (args.clinical or args.combined or args.official or args.smoke):
        parser.error("select --clinical, --combined, --official or --smoke")
    if args.prepared and not args.clinical:
        parser.error("--prepared requires --clinical")
    if args.gold and not (args.clinical or args.combined):
        parser.error("--gold requires --clinical or --combined")
    args.out.mkdir(parents=True, mode=0o700, exist_ok=False)
    dump(
        args.out / "owner_decision.json",
        {
            "reference": "PR119-R10",
            "status": "resolved_by_fhir4_191",
            "resolution": (
                "A missing field is OBSERVED (fhir4ds workload candidates: resource type, path, "
                "patient), a value derived only from the requirement's expected value is a CANDIDATE "
                "(labelled proposed, a witness), and only a replay through the add_field operation "
                "writes CONFIRMED. The three are kept apart and never summed (ADR 0017)."
            ),
            "former_gap": "A missing field on the sole relevant resource could not satisfy the "
            "requirement, no candidate was proposed, and set_field refused the absent field.",
        },
    )
    if args.smoke:
        smoke(args.out / "smoke" / "missing")
        smoke(args.out / "smoke" / "invalid", missing_status=False)
    if args.official:
        official_run(args.qicore, args.out / "official")
    if args.clinical:
        clean = resources(sorted(args.clinical.glob("*.json")))
        if not clean:
            raise ValueError("No clinical resources in the supplied directory")
        if args.prepared:
            prepared_gold = args.prepared / "gold.json"
            if args.gold and read(args.gold) != read(prepared_gold):
                raise ValueError("RT-A prepared gold does not match the supplied gold file")
            args.gold = prepared_gold
            prepared_manifest = read(args.prepared / "prepared.json")
            gold_content = read(prepared_gold)
            if (
                hashlib.sha256(canonical_json(gold_content).encode()).hexdigest()
                != prepared_manifest["gold_digest"]
            ):
                raise ValueError("RT-A prepared gold digest differs")
            if normalized_digest(clean) != prepared_manifest["variants"]["clean"]["digest"]:
                raise ValueError("Clean clinical data does not match RT-A prepared manifest")
        cohort_run(
            args.qicore, clean, args.out / "clinical", read(args.gold) if args.gold else None
        )
        if args.prepared:
            shared_status_replay(args.qicore, clean, args.prepared, args.out / "shared_replay")
    if args.combined:
        before = verify_snapshot(args.combined)
        files = sorted((args.combined / "clinical").glob("*.json"))
        files += sorted((args.combined / "claims").glob("*.ndjson"))
        files += sorted((args.combined / "linkage").glob("Linkage.ndjson"))
        cohort_run(
            args.qicore,
            resources(files),
            args.out / "combined",
            parameters=gold_parameters(read(args.gold)) if args.gold else None,
        )
        if verify_snapshot(args.combined) != before:
            raise RuntimeError("Combined manifest changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
