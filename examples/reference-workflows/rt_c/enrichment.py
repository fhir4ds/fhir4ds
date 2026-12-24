"""Traceable RT-C enrichment evidence through the public API and CLI.

The tiny oracle describes invented atoms, never observed engine answers. The
optional local terminology run has no independent gold labels. Its results
remain in the caller's private output directory.
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rt_b.run import assert_same_product, run_cli

from fhir4ds.enrichment import (
    EnrichmentContractError,
    EnrichmentRun,
    apply_enrichment,
    open_terminology_engine,
    parse_result,
)
from fhir4ds.enrichment.measure import measure
from fhir4ds.enrichment.normalize import validate_policy
from fhir4ds.enrichment.tests.terminology_fixture import build_terminology_db

ICD = "http://hl7.org/fhir/sid/icd-10-cm"
NDC = "http://hl7.org/fhir/sid/ndc"
CPT = "http://www.ama-assn.org/go/cpt"
SNOMED = "http://snomed.info/sct"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
HCPCS = "http://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets"
UNKNOWN = "https://example.invalid/codes"
MANAGED = ("enriched.ndjson", "enrichment_run.json", "conceptmap.json", "findings.json")


@dataclass(frozen=True)
class Case:
    id: str
    system: str
    code: str
    outcome: str
    target: tuple[str, str] | None = None
    version: str | None = None
    lookup: str | None = None

    def resource(self) -> dict:
        coding = {"system": self.system, "code": self.code, "display": "authored fixture"}
        if self.version:
            coding["version"] = self.version
        return {
            "resourceType": "Condition",
            "id": self.id,
            "subject": {"reference": f"Patient/{self.id}"},
            "code": {"coding": [coding]},
        }


# Gold follows the fixture's authored shared CUI, NDC attributes and suppression
# rows, with additional NDC rows sharing an attribute to create ambiguity.
# No clinical recommendation or licensed mapping is implied.
CASES = (
    Case("icd", ICD, "E11.9", "auto_enriched", (SNOMED, "44054006")),
    Case("icd-repeat", ICD, "E11.9", "auto_enriched", (SNOMED, "44054006")),
    Case("icd-undotted", ICD, "E119", "auto_enriched", (SNOMED, "44054006"), lookup="E11.9"),
    Case("icd-version", ICD, "E11.9", "auto_enriched", (SNOMED, "44054006"), version="1900"),
    Case("icd-active", ICD, "I21.9", "validated"),
    Case("icd-retired", ICD, "I21.4", "inactive"),
    Case("icd-unresolved", ICD, "Z99.999", "unresolved"),
    Case("cpt-active", CPT, "99214", "validated"),
    Case("cpt-retired", CPT, "99213", "inactive"),
    Case("ndc", NDC, "00093-7267-10", "auto_enriched", (RXNORM, "6809")),
    Case("ndc-4-4-2", NDC, "0002-0821-01", "auto_enriched", (RXNORM, "861004")),
    Case("ndc-ambiguous", NDC, "33333-3333-33", "ambiguous"),
    Case("ndc-unresolved", NDC, "99999-9999-99", "unresolved"),
    Case("hcpcs-unresolved", HCPCS, "G0008", "unresolved"),
    Case("unknown-system", UNKNOWN, "E11.9", "invalid_code"),
)
CANDIDATE_POLICY = {
    "catalogue": [
        {"source": "ICD10CM", "target": "SNOMEDCT_US", "mode": "candidates_only"},
        {"source": "NDC", "target": "RXNORM", "mode": "candidates_only"},
    ]
}


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text())


def write_ndjson(path: Path, resources: list[dict]) -> None:
    path.write_text("".join(json.dumps(resource) + "\n" for resource in resources))


def read_ndjson(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def fixture_score(cases: tuple[Case, ...], run: dict, resources: list[dict], *, candidate=False):
    """Check actual resource additions separately from the run's stated outcome."""
    entries = defaultdict(list)
    for entry in run["entries"]:
        entries[entry["resource_ref"]].append(entry)
    actual = defaultdict(list)
    for resource in resources:
        actual[(resource["resourceType"], resource["id"])].append(resource)
    rows = []
    for case in cases:
        expected_outcome = "candidate" if candidate and case.target else case.outcome
        expected_target = {case.target} if case.target and not candidate else set()
        matches = entries[f"Condition/{case.id}"]
        outputs = actual[("Condition", case.id)]
        entry = matches[0] if len(matches) == 1 else {}
        resource = outputs[0] if len(outputs) == 1 else {}
        codings = resource.get("code", {}).get("coding", [])
        added = [(coding.get("system"), coding.get("code")) for coding in codings[1:]]
        expected_resource = case.resource()
        source_preserved = (
            bool(codings)
            and {**resource, "code": {**resource["code"], "coding": codings[:1]}}
            == expected_resource
        )
        proposed = {
            (target.get("system_uri"), target["code"]) for target in entry.get("targets", [])
        }
        proposed_agrees = proposed == ({case.target} if case.target else set())
        provenance_ok = all(
            coding.get("userSelected") is False
            and any(
                ext.get("url", "").endswith("/terminology-enrichment")
                and {
                    "source-system": case.system,
                    "source-code": case.code,
                    "terminology-release": run["terminology_release"],
                    "policy-digest": run["policy_digest"],
                }.items()
                <= {
                    item["url"]: next(
                        value for key, value in item.items() if key.startswith("value")
                    )
                    for item in ext["extension"]
                }.items()
                for ext in coding.get("extension", [])
            )
            for coding in codings[1:]
        )
        rows.append(
            {
                "id": case.id,
                "system": case.system,
                "code": case.code,
                "version": case.version,
                "target_system": case.target[0] if case.target else None,
                "expected_outcome": expected_outcome,
                "actual_outcome": entry.get("outcome"),
                "expected_automatic": bool(expected_target),
                "actual_added": len(added),
                "tp": len(expected_target & set(added)),
                "fp": sum((Counter(added) - Counter(expected_target)).values()),
                "fn": len(expected_target - set(added)),
                "source_preserved": source_preserved,
                "entry_count_agrees": len(matches) == 1,
                "resource_count_agrees": len(outputs) == 1,
                "outcome_agrees": entry.get("outcome") == expected_outcome,
                "proposals_agree": proposed_agrees,
                "provenance_agrees": provenance_ok,
                "location_agrees": entry.get("patient_id") == case.id
                and entry.get("path") == "code.coding[0]",
                "lookup_agrees": entry.get("lookup_code") == case.lookup,
                "version_finding_agrees": (case.version is not None)
                == ("declared_version_differs" in entry.get("engine_findings", [])),
            }
        )
    return rows


def score_table(rows: list[dict]) -> list[dict]:
    """Recall/precision for additions by pair, with distinct and occurrence denominators."""
    groups = defaultdict(list)
    for row in rows:
        groups[(row["system"], row["target_system"])].append(row)
    table = []
    for (source, target), group in sorted(groups.items(), key=lambda item: str(item[0])):
        distinct = defaultdict(list)
        for row in group:
            distinct[(row["code"], row["version"])].append(row)
        for level, units in (
            ("occurrences", [[row] for row in group]),
            ("distinct-source-code-version", list(distinct.values())),
        ):
            if level == "occurrences":
                tp = sum(row["tp"] for row in group)
                fp = sum(row["fp"] for row in group)
                fn = sum(row["fn"] for row in group)
                metric_unit = "target-coding-addition"
            else:
                tp = sum(all(row["tp"] for row in unit) for unit in units)
                fp = sum(any(row["fp"] for row in unit) for unit in units)
                fn = sum(any(row["fn"] for row in unit) for unit in units)
                metric_unit = "distinct-source-code-version-with-any-error"
            table.append(
                {
                    "source": source,
                    "target": target,
                    "level": level,
                    "metric_unit": metric_unit,
                    "reviewed": len(units),
                    "outcome_agreement": sum(
                        all(row["outcome_agrees"] for row in unit) for unit in units
                    ),
                    "expected_automatic": sum(
                        any(row["expected_automatic"] for row in unit) for unit in units
                    ),
                    "tp": tp,
                    "fp": fp,
                    "fn": fn,
                    "precision": tp / (tp + fp) if tp + fp else None,
                    "recall": tp / (tp + fn) if tp + fn else None,
                }
            )
    return table


def resource_inventory_diff(cases: tuple[Case, ...], resources: list[dict]) -> dict:
    expected = Counter(("Condition", case.id) for case in cases)
    observed = Counter((resource.get("resourceType"), resource.get("id")) for resource in resources)
    return {
        "missing": [
            {"type": key[0], "id": key[1], "count": count}
            for key, count in (expected - observed).items()
        ],
        "unexpected": [
            {"type": key[0], "id": key[1], "count": count}
            for key, count in (observed - expected).items()
        ],
    }


def finding_scores(cases: tuple[Case, ...], report: dict, *, candidate: bool) -> list[dict]:
    """An independent finding oracle from the authored outcome, location and version."""
    rules = {
        "candidate": "terminology.candidate",
        "inactive": "terminology.inactive",
        "unresolved": "terminology.unresolved",
        "ambiguous": "terminology.ambiguous",
        "invalid_code": "terminology.invalid-code",
    }
    expected = Counter()
    actual = Counter()
    for case in cases:
        outcome = "candidate" if candidate and case.target else case.outcome
        if outcome in rules:
            expected[(rules[outcome], f"Condition/{case.id}", case.id, "code.coding[0]")] += 1
        if case.version:
            expected[
                ("terminology.version-mismatch", f"Condition/{case.id}", case.id, "code.coding[0]")
            ] += 1
    for finding in report["findings"]:
        actual[
            (finding["rule"], finding["resource_ref"], finding["patient_id"], finding["path"])
        ] += 1
    correct = expected & actual
    fp = actual - expected
    fn = expected - actual
    return [
        {
            "rule": rule,
            "expected": sum(n for key, n in expected.items() if key[0] == rule),
            "actual": sum(n for key, n in actual.items() if key[0] == rule),
            "tp": sum(n for key, n in correct.items() if key[0] == rule),
            "fp": sum(n for key, n in fp.items() if key[0] == rule),
            "fn": sum(n for key, n in fn.items() if key[0] == rule),
        }
        for rule in sorted({key[0] for key in expected.keys() | actual.keys()})
    ]


def public_measure_probe(record: dict, *, candidate: bool = False) -> dict:
    """Exercise the advertised scoring API, without substituting its metric for our oracle.

    Its wire format allows one version per system|code; this projection intentionally
    covers unversioned cases and keeps the versioned occurrence unreviewed by this API.
    Our occurrence-level gold still covers every case.
    """
    expectations = {}
    for case in CASES:
        if case.version:
            continue
        expected = {"outcome": "candidate" if candidate and case.target else case.outcome}
        if case.target:
            target_system = "SNOMEDCT_US" if case.target[0] == SNOMED else "RXNORM"
            expected["target"] = [target_system, case.target[1]]
        expectations[f"{case.system}|{case.code}"] = expected
    scores = measure(EnrichmentRun.from_dict(record), expectations)
    return {
        "versioned_case_unreviewed_by_public_api": 1,
        "scores": scores,
        "impossible_agreement": {
            pair: score["outcome_agreement"]
            for pair, score in scores.items()
            if score["outcome_agreement"] is not None and not 0 <= score["outcome_agreement"] <= 1
        },
    }


def terminology_identity(db: Path) -> dict:
    """Read the producer's public database verification independently of the consumer."""
    from medterm4ds.services.schema_reporting import terminology_snapshot

    identity = terminology_snapshot(open_terminology_engine(str(db)))
    size = db.stat().st_size
    return {**identity, "database_bytes": size}


def conceptmap_agrees(
    cases: tuple[Case, ...], conceptmap: dict, release: str, *, candidate: bool
) -> bool:
    expected = (
        set()
        if candidate
        else {
            (case.system, case.code, case.target[0], case.target[1], "equivalent")
            for case in cases
            if case.target
        }
    )
    actual = {
        (group["source"], element["code"], group["target"], target["code"], target["equivalence"])
        for group in conceptmap.get("group", [])
        for element in group["element"]
        for target in element.get("target", [])
    }
    return (
        conceptmap["resourceType"] == "ConceptMap"
        and conceptmap["version"] == release
        and actual == expected
    )


def _cli(args: list[str]) -> tuple[float, dict]:
    start = time.perf_counter()
    code, stdout, stderr = run_cli(args)
    if code:
        raise RuntimeError(f"enrich CLI exit {code}: {stderr}")
    return time.perf_counter() - start, json.loads(stdout)


def _run(source: Path, db: Path, out: Path, policy: Path | None = None) -> float:
    args = ["enrich", "run", "--input", str(source), "--terminology-db", str(db), "--out", str(out)]
    if policy:
        args.extend(["--policy", str(policy)])
    elapsed, _ = _cli(args)
    return elapsed


def _bytes(out: Path) -> dict[str, bytes]:
    return {name: (out / name).read_bytes() for name in MANAGED}


def _transaction_probes(source: Path, db: Path, out: Path) -> dict:
    """Real CLI refusals with an already complete artifact set on disk."""
    before = _bytes(out)
    bad = source.parent / "malformed.ndjson"
    bad.write_bytes(source.read_bytes() + b"{bad JSON\n")
    invalid = source.parent / "invalid-policy.json"
    write_json(invalid, {"automatic_max_target": 1})
    results = {}
    for name, input_path, policy, expected_error in (
        ("late-malformed-input", bad, None, "not JSON"),
        ("unknown-policy-key", source, invalid, "automatic_max_target"),
        ("managed-input-alias", out / "enriched.ndjson", None, "managed output"),
    ):
        args = [
            "enrich",
            "run",
            "--input",
            str(input_path),
            "--terminology-db",
            str(db),
            "--out",
            str(out),
        ]
        if policy:
            args.extend(["--policy", str(policy)])
        code, _, stderr = run_cli(args)
        results[name] = {
            "exit": code,
            "specific_refusal": expected_error in stderr,
            "prior_set_preserved": before == _bytes(out),
        }
    # Fail after three staged files have replaced their predecessors. Inject the
    # filesystem error in a child interpreter so no private publication API or
    # native ML import enters the workflow test process.
    child = """
import os
import sys
from pathlib import Path
from unittest.mock import patch
from fhir4ds.cli.main import main

destination = Path(sys.argv[1])
real_replace = os.replace
injected = False

def replace(source, target):
    global injected
    if not injected and Path(target) == destination and Path(source).parent.name.startswith(".enrich-"):
        injected = True
        raise OSError("RT-C injected publication failure")
    return real_replace(source, target)

with patch("os.replace", side_effect=replace):
    code = main(sys.argv[2:])
if not injected:
    raise SystemExit("RT-C publication fault did not trigger")
raise SystemExit(code)
"""
    valid_policy = source.parent / "candidate-policy.json"
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            child,
            str(out / "findings.json"),
            "enrich",
            "run",
            "--input",
            str(source),
            "--terminology-db",
            str(db),
            "--out",
            str(out),
            "--policy",
            str(valid_policy),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    results["publication-mid-swap"] = {
        "exit": probe.returncode,
        "specific_refusal": "RT-C injected publication failure" in probe.stderr,
        "prior_set_preserved": before == _bytes(out) and not any(out.glob(".enrich-*")),
    }
    return results


def response_atomicity() -> dict:
    """An adversarial response to public apply_enrichment; no service needed."""
    resources = [case.resource() for case in CASES[:1] + CASES[4:5]]
    payload = {
        "input": {"system": ICD, "code": "E11.9", "declared_source_version": None},
        "outcome": "auto_enriched",
        "lookup": None,
        "canonical_display": "fixture",
        "targets": [
            {
                "source": "SNOMEDCT_US",
                "code": "44054006",
                "system_uri": SNOMED,
                "relationship": "equivalent",
                "fhir_equivalence": "equivalent",
                "provenance": {"strategy": "fixture", "steps": [{"op": "fixture"}]},
            }
        ],
        "terminology_release": "fixture",
        "contract_version": "1.0.0",
        "findings": [],
        "policy_digest": "fixture",
    }
    valid = parse_result(payload)
    second = copy.deepcopy(payload)
    second["input"]["code"] = "I21.9"
    second.update(outcome="validated", targets=[])
    normal = parse_result(second)
    alien = copy.deepcopy(second)
    alien["input"]["code"] = "unrequested"
    release = copy.deepcopy(second)
    release["terminology_release"] = "different-release"
    invalid = copy.deepcopy(second)
    invalid["contract_version"] = "999"
    different_policy = copy.deepcopy(second)
    different_policy["policy_digest"] = "different-policy"
    unsafe = copy.deepcopy(payload)
    unsafe["targets"][0]["relationship"] = "related-to"
    unsafe["targets"][0]["fhir_equivalence"] = "relatedto"
    probes = {
        "missing": ([valid], "no enrichment result"),
        "duplicate": ([valid, valid, normal], "two results"),
        "unrequested": ([valid, normal, parse_result(alien)], "without a collected coding"),
        "mixed-release": ([valid, parse_result(release)], "more than one terminology release"),
        "mixed-policy": ([valid, parse_result(different_policy)], "more than one policy digest"),
        "unsafe-automatic-relationship": (
            [parse_result(unsafe), normal],
            "outside the automatic set",
        ),
        "malformed-late": ([valid, invalid], "contract version"),
    }
    results = {}
    for name, (answers, reason) in probes.items():
        scratch = copy.deepcopy(resources)
        try:
            apply_enrichment(
                scratch,
                (
                    answer if not isinstance(answer, dict) else parse_result(answer)
                    for answer in answers
                ),
            )
        except EnrichmentContractError as error:
            results[name] = {
                "refused": True,
                "unchanged": scratch == resources,
                "message": str(error),
                "specific_refusal": reason in str(error),
            }
        else:
            results[name] = {"refused": False, "unchanged": scratch == resources}
    # Two identical source codings under one concept may share a single mapping;
    # both authored coding occurrences must survive.
    duplicate = CASES[0].resource()
    duplicate["code"]["coding"].append(copy.deepcopy(duplicate["code"]["coding"][0]))
    authored = copy.deepcopy(duplicate["code"]["coding"])
    first = apply_enrichment([duplicate], [valid])
    once = copy.deepcopy(duplicate)
    second_run = apply_enrichment([duplicate], [valid])
    results["duplicate-source-coding"] = {
        "first_added": first.applied,
        "second_added": second_run.applied,
        "sources_preserved": duplicate["code"]["coding"][:2] == authored,
        "unchanged": once == duplicate,
        "target_count": len(duplicate["code"]["coding"]) - 2,
    }
    return results


def run_fixture(out: Path) -> dict:
    assert_same_product()
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    if any(out.iterdir()):
        raise ValueError("fixture output directory must be empty")
    db = build_terminology_db(
        out / "fixture.duckdb",
        extra_ndcs=[
            ("6809", "RXNORM", "NDC", "33333333333"),
            ("861004", "RXNORM", "NDC", "33333333333"),
        ],
    )
    source = out / "source.ndjson"
    write_ndjson(source, [case.resource() for case in CASES])
    policy = out / "candidate-policy.json"
    validate_policy(CANDIDATE_POLICY)
    write_json(policy, CANDIDATE_POLICY)
    reports = {
        "fixture_database": {
            **terminology_identity(db),
            "sha256": hashlib.sha256(db.read_bytes()).hexdigest(),
        }
    }
    for label, candidate in (("automatic", False), ("candidate", True)):
        destination = out / label
        seconds = _run(source, db, destination, policy if candidate else None)
        record = read_json(destination / "enrichment_run.json")
        enriched = read_ndjson(destination / "enriched.ndjson")
        rows = fixture_score(CASES, record, enriched, candidate=candidate)
        scores = score_table(rows)
        write_json(destination / "gold_diff.json", rows)
        with (destination / "scores.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(scores[0]))
            writer.writeheader()
            writer.writerows(scores)
        rerun = out / (label + "-rerun")
        _run(destination / "enriched.ndjson", db, rerun, policy if candidate else None)
        again = read_json(rerun / "enrichment_run.json")
        findings = read_json(destination / "findings.json")
        unique = len(
            {
                (entry["system"], entry["lookup_code"] or entry["code"], entry["version"])
                for entry in record["entries"]
            }
        )
        reports[label] = {
            "reviewed_occurrences": len(rows),
            "resource_inventory_diff": resource_inventory_diff(CASES, enriched),
            "reviewed_distinct_lookup_keys": len(
                {(case.system, case.lookup or case.code, case.version) for case in CASES}
            ),
            "observed_distinct_lookup_keys": unique,
            "observed_occurrences": len(record["entries"]),
            "unreviewed_occurrences": sum(
                entry["resource_ref"] not in {f"Condition/{case.id}" for case in CASES}
                for entry in record["entries"]
            ),
            "observed_outcomes": dict(Counter(entry["outcome"] for entry in record["entries"])),
            "seconds_including_cli_startup": seconds,
            "distinct_lookup_keys_per_second": unique / seconds,
            "occurrences_per_second": len(record["entries"]) / seconds,
            "source_digest": digest(read_ndjson(source)),
            "source_input_preserved": read_ndjson(source) == [case.resource() for case in CASES],
            "enriched_digest": digest(enriched),
            "rerun_digest": digest(read_ndjson(rerun / "enriched.ndjson")),
            "rerun_added": again["counters"]["applied"],
            "findings_unchanged": findings == read_json(rerun / "findings.json"),
            "finding_scores": finding_scores(CASES, findings, candidate=candidate),
            "conceptmap_agrees": conceptmap_agrees(
                CASES,
                read_json(destination / "conceptmap.json"),
                record["terminology_release"],
                candidate=candidate,
            ),
            "terminology_release": record["terminology_release"],
            "policy_digest": record["policy_digest"],
            "scores": scores,
            "public_measure": public_measure_probe(record, candidate=candidate),
            "disagreements": [
                row
                for row in rows
                if row["fp"]
                or row["fn"]
                or not all(
                    row[key]
                    for key in (
                        "source_preserved",
                        "entry_count_agrees",
                        "resource_count_agrees",
                        "outcome_agrees",
                        "proposals_agree",
                        "provenance_agrees",
                        "location_agrees",
                        "lookup_agrees",
                        "version_finding_agrees",
                    )
                )
            ],
        }
    previous_umask = os.umask(0o022)
    try:
        _run(source, db, out / "permissions")
    finally:
        os.umask(previous_umask)
    reports["private_permissions"] = {
        "directory": oct((out / "permissions").stat().st_mode & 0o777),
        "files": {
            name: oct((out / "permissions" / name).stat().st_mode & 0o777) for name in MANAGED
        },
    }
    reports["release_verification_preserved"] = release_verification_preserved()
    reports["response_atomicity"] = response_atomicity()
    reports["output_transaction"] = _transaction_probes(source, db, out / "automatic")
    reports["acceptance"] = fixture_accepts(reports)
    write_json(out / "enrichment_summary.json", reports)
    return reports


def release_verification_preserved() -> bool:
    """Report whether producer verification survives the public contract parser."""
    release_wire = {
        "input": {"system": ICD, "code": "E11.9", "declared_source_version": None},
        "outcome": "validated",
        "lookup": None,
        "canonical_display": "fixture",
        "targets": [],
        "terminology_release": "fixture",
        "contract_version": "1.0.0",
        "findings": [],
        "policy_digest": "fixture",
        "release_verification": "unverified",
    }
    return (
        parse_result(release_wire).to_dict().get("release_verification")
        == release_wire["release_verification"]
    )


def fixture_accepts(report: dict) -> bool:
    if not report["release_verification_preserved"]:
        return False
    for label in ("automatic", "candidate"):
        variant = report[label]
        if (
            variant["disagreements"]
            or any(variant["resource_inventory_diff"].values())
            or variant["public_measure"]["impossible_agreement"]
            or variant["unreviewed_occurrences"]
            or not variant["source_input_preserved"]
            or not variant["conceptmap_agrees"]
            or not variant["findings_unchanged"]
            or variant["rerun_added"]
            or variant["enriched_digest"] != variant["rerun_digest"]
            or any(row["fp"] or row["fn"] for row in variant["finding_scores"])
        ):
            return False
    for name, probe in report["response_atomicity"].items():
        if name == "duplicate-source-coding":
            if probe != {
                "first_added": 1,
                "second_added": 0,
                "sources_preserved": True,
                "unchanged": True,
                "target_count": 1,
            }:
                return False
        elif not (probe["refused"] and probe["unchanged"] and probe["specific_refusal"]):
            return False
    permissions = report["private_permissions"]
    if permissions["directory"] != "0o700" or set(permissions["files"].values()) != {"0o600"}:
        return False
    return all(
        probe["exit"] != 0 and probe["specific_refusal"] and probe["prior_set_preserved"]
        for probe in report["output_transaction"].values()
    )


def flatten_snapshot(root: Path, destination: Path) -> dict:
    """Preserve all RT-B resource occurrences, including colliding logical IDs."""
    from rt_b.run import load_ndjson_dir
    from rt_c.quality import bundle_resources
    from rt_c.snapshot import verify_snapshot

    manifest = verify_snapshot(root)
    clinical = list(bundle_resources(root / "clinical"))
    claims = load_ndjson_dir(root / "claims")
    linkage = load_ndjson_dir(root / "linkage")
    if (
        len(clinical) != manifest["counts"]["clinical_resources"]
        or len(claims) != manifest["counts"]["claims_resources"]
    ):
        raise ValueError("Snapshot resource counts differ from the manifest")
    resources = clinical + claims + linkage
    identities = Counter((resource["resourceType"], resource.get("id")) for resource in resources)
    write_ndjson(destination, resources)
    if verify_snapshot(root) != manifest:
        raise ValueError("RT-B manifest changed during flattening")
    return {
        "clinical_resources": len(clinical),
        "claims_resources": len(claims),
        "linkage_resources": len(linkage),
        "combined_occurrences": len(resources),
        "repeated_resource_identities": sum(n > 1 for n in identities.values()),
        "snapshot_manifest_sha256": hashlib.sha256(
            (root / "manifest.json").read_bytes()
        ).hexdigest(),
    }


def resources_from_file(source: Path) -> list[dict]:
    """Read the supported demonstration input formats; no data conversion."""
    try:
        doc = read_json(source)
    except json.JSONDecodeError:
        return read_ndjson(source)
    else:
        return (
            [entry["resource"] for entry in doc["entry"] if "resource" in entry]
            if doc.get("resourceType") == "Bundle"
            else [doc]
        )


def bounded_sample(source: Path, destination: Path, per_type: int = 10) -> dict:
    """First N coded resources per type, in source order; use no clinical truth claims."""
    from fhir4ds.enrichment.collect import collect_codings

    resources = resources_from_file(source)
    counts = Counter()
    sample = []
    for resource in resources:
        kind = resource["resourceType"]
        if counts[kind] < per_type and collect_codings([resource]):
            sample.append(resource)
            counts[kind] += 1
    if not sample:
        raise ValueError("No coded resource in the linked snapshot")
    write_ndjson(destination, sample)
    return {
        "selection": f"first {per_type} coded resources per type in source order",
        "resource_counts": dict(counts),
        "resource_occurrences": len(sample),
        "coding_occurrences": len(collect_codings(sample)),
    }


def source_evidence(source: Any, result: Any, field: str | None = None) -> tuple[bool, int]:
    """All source fields and list order survive; only appended enriched Codings are allowed."""
    if isinstance(source, dict) and isinstance(result, dict):
        if source.keys() != result.keys():
            return False, 0
        details = [source_evidence(value, result[key], key) for key, value in source.items()]
    elif isinstance(source, list) and isinstance(result, list):
        if len(result) < len(source):
            return False, 0
        extra = result[len(source) :]
        if extra and (
            field != "coding"
            or not all(
                isinstance(coding, dict)
                and any(
                    ext.get("url", "").endswith("/terminology-enrichment")
                    for ext in coding.get("extension", [])
                )
                for coding in extra
            )
        ):
            return False, 0
        details = [
            source_evidence(before, after)
            for before, after in zip(source, result[: len(source)], strict=True)
        ]
        details.append((True, len(extra)))
    else:
        return type(source) is type(result) and source == result, 0
    return all(ok for ok, _ in details), sum(n for _, n in details)


def linked_integrity(summary: dict) -> bool:
    """The unlabelled run can still prove source and rerun integrity."""
    return (
        summary["source_unchanged"]
        and summary["source_evidence_preserved"]
        and summary["observed_added_codings"] == summary["reported_added_codings"]
        and summary["rerun_added_codings"] == 0
        and summary["enriched_output_sha256"] == summary["rerun_output_sha256"]
        and summary["findings_unchanged"]
    )


def run_linked(source: Path, db: Path, out: Path, policy: Path | None = None) -> dict:
    """Unlabelled shared or local snapshot: count observed outcomes only."""
    source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    seconds = _run(source, db, out, policy)
    record = read_json(out / "enrichment_run.json")
    preserved, observed_additions = source_evidence(
        resources_from_file(source), read_ndjson(out / "enriched.ndjson")
    )
    rerun = out.with_name(out.name + "-rerun")
    if rerun.exists():
        raise ValueError("rerun directory already exists")
    _run(out / "enriched.ndjson", db, rerun, policy)
    again = read_json(rerun / "enrichment_run.json")
    occurrences = len(record["entries"])
    distinct = len(
        {
            (entry["system"], entry["lookup_code"] or entry["code"], entry["version"])
            for entry in record["entries"]
        }
    )
    summary = {
        "truth_basis": "observed, no independent mapping labels",
        "source_sha256": source_digest,
        "source_unchanged": source_digest == hashlib.sha256(source.read_bytes()).hexdigest(),
        "source_evidence_preserved": preserved,
        "observed_added_codings": observed_additions,
        "reported_added_codings": record["counters"]["applied"],
        "rerun_added_codings": again["counters"]["applied"],
        "enriched_output_sha256": hashlib.sha256(
            (out / "enriched.ndjson").read_bytes()
        ).hexdigest(),
        "rerun_output_sha256": hashlib.sha256((rerun / "enriched.ndjson").read_bytes()).hexdigest(),
        "findings_unchanged": (out / "findings.json").read_bytes()
        == (rerun / "findings.json").read_bytes(),
        "occurrences": occurrences,
        "distinct_lookup_keys": distinct,
        "unreviewed_occurrences": occurrences,
        "outcomes": record["counters"]["by_outcome"],
        "seconds_including_cli_startup": seconds,
        "occurrences_per_second": occurrences / seconds,
        "distinct_lookup_keys_per_second": distinct / seconds,
        "terminology_release": record["terminology_release"],
        "policy_digest": record["policy_digest"],
        "database_identity": terminology_identity(db),
    }
    summary["integrity_passed"] = linked_integrity(summary)
    write_json(out / "enrichment_summary.json", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--linked-snapshot",
        type=Path,
        help="optional verified RT-B snapshot directory, Bundle or NDJSON",
    )
    parser.add_argument(
        "--terminology-db",
        type=Path,
        help="local authorized terminology database; results stay private",
    )
    args = parser.parse_args()
    os.umask(0o077)
    if args.terminology_db and not args.linked_snapshot:
        parser.error("--terminology-db needs --linked-snapshot")
    args.out.mkdir(parents=True, mode=0o700, exist_ok=False)
    report = run_fixture(args.out)
    integrity = []
    if args.linked_snapshot:
        source = args.linked_snapshot
        if source.is_dir():
            source = args.out / "linked-source.ndjson"
            scope = flatten_snapshot(args.linked_snapshot, source)
            write_json(args.out / "linked-scope.json", scope)
        integrity.append(
            run_linked(source, args.out / "fixture.duckdb", args.out / "linked")["integrity_passed"]
        )
        if args.terminology_db:
            local_source = args.out / "local-sample.ndjson"
            write_json(args.out / "local-scope.json", bounded_sample(source, local_source))
            integrity.append(
                run_linked(local_source, args.terminology_db, args.out / "local-authorized")[
                    "integrity_passed"
                ]
            )
    if not report["acceptance"] or not all(integrity):
        raise SystemExit(
            "Enrichment acceptance or linked integrity failed; inspect enrichment_summary.json files"
        )


if __name__ == "__main__":
    main()
