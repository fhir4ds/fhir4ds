"""The official CMS125 case with its mammogram's ``status`` removed (FHIR4-191 T15,
acceptance (a) on the official fixture's construction).

There is NO official CMS125 case whose Observation lacks a status (all 30 under
``tests/data/ecqm-content-qicore-2025/input/tests/measure/CMS125FHIRBreastCancerScreening``
carry one; orchestrator's ruling 1). This is RT-C's authored removal
(``rt_c/workload.py::official_run``): case ``6226b04f-…`` has exactly one
Observation, ``fd6d4034-…``, whose status is ``final``; the MeasureReport in the
case directory counts the numerator 1. With the status removed the numerator is
expected False (``Status.isFinal()`` cannot hold), and True again once a final
status is back.

Expected values come from the fixture's source files and the CQL, never from an
engine's output. Needs the committed QI-Core 2025 tree.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from fhir4ds.cql import parse_cql
from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.sources.base import quote_identifier as quote_sql_identifier
from fhir4ds.sources.base import quote_sql_literal
from fhir4ds.workload import (
    CandidateBasis,
    CandidateStatus,
    Sufficiency,
    build_candidates,
    extract_workload,
    run_baseline,
    run_replay,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
INPUT = REPO_ROOT / "tests" / "data" / "ecqm-content-qicore-2025" / "input"
CASE_ID = "6226b04f-5e2d-4977-9169-8e9451ffa939"
MAMMOGRAM = "fd6d4034-71cf-4946-97b9-45292eeb05e1"
POPULATIONS = {"initial_population": "Initial Population", "denominator": "Denominator",
               "numerator": "Numerator"}


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _library_loader(directory: Path):
    def load(name: str, version: str | None = None) -> str | None:
        choices = [
            directory / f"{name}-{version}.cql", directory / str(version) / f"{name}.cql",
            directory / f"{name}.cql",
        ]
        return next((path.read_text(encoding="utf-8") for path in choices if path.is_file()), None)

    return load


@pytest.fixture(scope="module")
def official(tmp_path_factory):
    """The case as a snapshot file with the mammogram's status removed, the
    CMS125 contract, and the official expansions of its declared value sets."""
    from fhir4ds.workload.identity import file_snapshot_identity

    case = INPUT / "tests" / "measure" / "CMS125FHIRBreastCancerScreening" / CASE_ID
    assert case.is_dir(), f"the committed QI-Core 2025 tree has no case {case}"  # never a skip: an empty scan is a failure
    cql_dir = INPUT / "cql"
    loader = _library_loader(cql_dir)
    source = (cql_dir / "CMS125FHIRBreastCancerScreening.cql").read_text(encoding="utf-8")
    contract = extract_workload(source, loader, workload_id="CMS125",
                                workload_version=parse_cql(source).version, kind="measure",
                                populations=POPULATIONS)
    records = [_read(path) for path in sorted(case.glob("*.json"))]
    report = next(r for r in records if r["resourceType"] == "MeasureReport")
    # the case's own counts for the three populations this workload evaluates (IP 1 / DENOM 1 / NUM 1)
    counted = {pop["code"]["coding"][0]["code"].replace("-", "_"): bool(pop["count"])
               for pop in report["group"][0]["population"]}
    gold = {label: counted[label] for label in POPULATIONS}
    assert gold == {"initial_population": True, "denominator": True, "numerator": True}
    observation = [r for r in records if r["resourceType"] == "Observation"]
    assert len(observation) == 1 and observation[0]["id"] == MAMMOGRAM  # the reviewed case
    removed = observation[0].pop("status")
    assert removed == "final"
    snapshot = tmp_path_factory.mktemp("cms125") / "corrupted.duckdb"
    with duckdb.connect(str(snapshot)) as con:
        FHIRDataLoader(con).load_resources([r for r in records if r["resourceType"] != "MeasureReport"])
    # the official expansions of every value set the authored include closure declares
    declared = {term.id for term in parse_cql(source).valuesets}
    for library in contract.libraries[1:]:
        included = loader(library.name, library.declared_version or library.version)
        if included is not None:
            declared.update(term.id for term in parse_cql(included).valuesets)
    files = [*sorted((INPUT / "vocabulary" / "valueset" / "external").glob("*.json")),
             *sorted((REPO_ROOT / "tests" / "data" / "valuesets").glob("*.json"))]
    value_set_paths = [path for path in files if _read(path).get("url") in declared]
    assert value_set_paths
    # the measurement period the case's own MeasureReport was reported for
    parameters = {"Measurement Period": dict(report["period"])}
    assert parameters == {"Measurement Period": {"start": "2026-01-01", "end": "2026-12-31"}}
    baseline = run_baseline(snapshot, contract=contract, cql_text=source, library_loader=loader,
                            populations=POPULATIONS, value_set_paths=value_set_paths,
                            parameters=parameters)
    with duckdb.connect(config={"allow_unsigned_extensions": "true"}) as connection:
        connection.execute(
            f"ATTACH {quote_sql_literal(str(snapshot.resolve(strict=True)))} AS s (READ_ONLY)")
        table = quote_sql_identifier("resources")
        connection.execute(f"CREATE VIEW {table} AS SELECT * FROM s.main.{table}")
        valuesets = [json.loads(path.read_text(encoding="utf-8")) for path in value_set_paths]
        FHIRDataLoader(connection, create_table=False).load_valuesets(valuesets)
        candidates = build_candidates(
            contract, connection, snapshot_identity=file_snapshot_identity(snapshot),
            loaded_valuesets={v["url"] for v in valuesets}, baseline=baseline.to_dict(),
        )
    return {
        "parameters": parameters,"snapshot": snapshot, "contract": contract, "source": source, "loader": loader,
            "value_set_paths": value_set_paths, "baseline": baseline, "candidates": candidates,
            "gold": gold}


def _status_predicates(contract):
    """The Numerator's status requirement(s): the predicate on
    ``Observation.status`` reached from the ``numerator`` population."""
    return [r for r in contract.requirements
            if r.resource_type == "Observation" and r.element_path == "status" and r.predicate
            and any(dep.population == "numerator" for dep in r.dependency)]


def test_cms125_official_mammogram_without_status(official):
    contract, result, baseline = official["contract"], official["candidates"], official["baseline"]
    flags = baseline.flags[CASE_ID]
    assert flags == official["gold"] | {"numerator": False}  # IP 1 / DENOM 1 / NUM 0 after removal
    observed = [o for o in result.observed if o.resource_id == f"Observation/{MAMMOGRAM}"
                and o.element_path == "status"]
    assert observed and all(o.patient_id == CASE_ID and o.absent_as == "missing_key" for o in observed)
    assert all(o.membership == flags and o.records_satisfying_requirement == 0 for o in observed)
    # the requirement the CQL states: status in {'final', 'amended', 'corrected'} (Status.isFinal())
    requirements = _status_predicates(contract)
    assert requirements, [r.element_path for r in contract.requirements if r.predicate]
    for requirement in requirements:
        assert requirement.predicate.operator == "in" and requirement.predicate.value.type == "list"
        assert [item.value for item in requirement.predicate.value.items] == [
            "final", "amended", "corrected"]
        candidate = next(c for c in result.candidates if c.observed.requirement_id == requirement.id)
        assert candidate.status is CandidateStatus.PROPOSED and candidate.basis is CandidateBasis.ADDED_VALUE
        assert candidate.value == "final"  # the first declared item
        assert candidate.provenance.source == "list_member"
        assert candidate.provenance.admits == "any_member_of_list"
        assert candidate.provenance.operator == "in" and candidate.provenance.selected_index == 0
        assert candidate.provenance.expansion_size == 3
        # Not known to be enough: ``unknown``, as the design expected. The sibling
        # ``category ~ "imaging"`` is SATISFIED on this record — it carries exactly that
        # category — because the assessment folds BOTH sides of the system comparison
        # through the equivalence key (FHIR4-198; before that fix the record's system
        # alone was lowercased, the mammogram's ``.../CodeSystem/...`` URL never matched
        # and the candidate said ``blocked_by_present_values``). No present value fails
        # a sibling now; what keeps it from ``alone`` are the temporal predicates on
        # ``effective[x]``, which are ``partial`` and so unevaluated. The replay is the
        # arbiter (next test) and confirms.
        assert candidate.siblings.unevaluated
        assert all(
            contract.requirement(i).status.value == "partial"
            and contract.requirement(i).element_path.startswith("effective")
            for i in candidate.siblings.unevaluated
        )  # the temporal predicates on ``effective[x]``: not evaluable
        imaging = [i for i in candidate.siblings.satisfied
                   if contract.requirement(i).element_path == "category"
                   and contract.requirement(i).predicate is not None
                   and contract.requirement(i).predicate.value.items[0].value == "imaging"]
        assert len(imaging) == 1  # the category sibling the assessment now answers True
        assert candidate.siblings.present_not_satisfying == ()
        assert candidate.siblings.unresolved == ()
        assert candidate.sufficiency is Sufficiency.UNKNOWN
        assert candidate.siblings.absent == ()  # the ``effective[x]`` spellings are one choice
        assert candidate.ops == ({"op": "add_field", "resource": f"Observation/{MAMMOGRAM}",
                                 "path": "status", "value": "final"},)
    # nothing in the candidates file is a confirmation
    document = result.to_dict()
    assert set(document) == {"schema_version", "identity", "observed", "candidates", "counts"}
    assert all(item["category"] == "candidate" for item in document["candidates"])


def test_cms125_official_replay_adds_the_field_and_the_numerator_goes_false_to_true(official):
    contract, result = official["contract"], official["candidates"]
    (candidate,) = [c for c in result.candidates
                    if c.status is CandidateStatus.PROPOSED and c.observed.element_path == "status"
                    and c.observed.resource_id == f"Observation/{MAMMOGRAM}"
                    and any(dep.population == "numerator" for dep in
                            contract.requirement(c.observed.requirement_id).dependency)]
    outcome = run_replay(
        official["snapshot"], contract=contract, cql_text=official["source"],
        library_loader=official["loader"], populations=POPULATIONS, findings=[], edits={},
        candidates=[candidate], candidates_identity=result.identity,
        value_set_paths=official["value_set_paths"], parameters=official["parameters"],
    )
    item = outcome.to_dict()["impacts"][candidate.id]
    assert item["state"] == "replay_confirmed"
    assert item["before"] == official["gold"] | {"numerator": False}
    assert item["after"] == official["gold"]  # the MeasureReport's own counts: numerator 1
    assert item["changed"] == [{"population": "numerator", "before": False, "after": True}]
    assert item["edit_basis"] == "added_value" and item["confirmation"] == "confirmed"
    assert outcome.to_dict()["confirmed"] == [candidate.id]
    assert candidate.predicted == ("numerator",)
