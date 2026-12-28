"""QA-D09-001: full audit mode evaluates `First(<list>).value` shapes.

Two full-audit defects, both pre-existing at the v0.0.30 base and masked in
the conformance corpus by the runner's non-audit fallback:

1. `audit_comparison`'s evidence target for `First(<filtered query>).value`
   was an aggregate (`list()`) that also carried the lookup's ORDER BY on a
   non-aggregated column — a DuckDB binder error.
2. `First(<stored list define>).value`: the definition's expression lives in
   its `__pre_<name>` value CTE, which read the `_cse_deflist_*` let-CTE
   emitted AFTER it — a forward reference (catalog error).
"""

import json

import pytest

CQL = """library Mini version '1.0.0'
using FHIR version '4.0.1'
valueset "Lab VS": 'http://example.org/ValueSet/lab'
parameter "Measurement Period" Interval<DateTime>
context Patient

{defs}

define "Initial Population": exists [Encounter] E where E.period starts during day of "Measurement Period"
define "Denominator": "Initial Population"
define "Numerator": "Denominator" and "NumLab"
"""

#: The two failing shapes, with the two that already worked as controls.
CASES = {
    "first_filtered_query_property": (
        'define "NumLab": (First([Observation: "Lab VS"] O '
        'where O.effective during day of "Measurement Period").value as Quantity) '
        "> 50 'mg/dL'"
    ),
    "first_stored_list_property": (
        'define "Labs": [Observation: "Lab VS"] O '
        'where O.effective during day of "Measurement Period"\n'
        'define "NumLab": (First("Labs").value as Quantity) > 50 \'mg/dL\''
    ),
    "first_plain_query_property": (
        'define "NumLab": (First([Observation: "Lab VS"]).value as Quantity) > 50 \'mg/dL\''
    ),
    "first_alone": (
        'define "NumLab": First([Observation: "Lab VS"] O '
        'where O.effective during day of "Measurement Period") is not null'
    ),
}

MEASURE = {
    "resourceType": "Measure",
    "id": "mini",
    "url": "http://example.org/Measure/Mini",
    "library": ["http://example.org/Library/Mini|1.0.0"],
    "group": [{"population": [
        {"code": {"coding": [{"code": "initial-population"}]},
         "criteria": {"expression": "Initial Population"}},
        {"code": {"coding": [{"code": "denominator"}]},
         "criteria": {"expression": "Denominator"}},
        {"code": {"coding": [{"code": "numerator"}]},
         "criteria": {"expression": "Numerator"}},
    ]}],
}

VALUESET = {
    "resourceType": "ValueSet",
    "id": "lab",
    "url": "http://example.org/ValueSet/lab",
    "compose": {"include": [{"system": "http://loinc.org",
                             "concept": [{"code": "2823-3"}]}]},
}

RESOURCES = [
    {"resourceType": "Patient", "id": "p1", "birthDate": "1980-01-01"},
    {"resourceType": "Encounter", "id": "e1", "status": "finished",
     "subject": {"reference": "Patient/p1"},
     "period": {"start": "2026-02-01", "end": "2026-02-01"}},
    {"resourceType": "Observation", "id": "o1", "status": "final",
     "subject": {"reference": "Patient/p1"}, "effectiveDateTime": "2026-03-10",
     "code": {"coding": [{"system": "http://loinc.org", "code": "2823-3"}]},
     "valueQuantity": {"value": 80, "unit": "mg/dL", "system": "http://unitsofmeasure.org",
                       "code": "mg/dL"}},
]


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    import fhir4ds
    from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader
    tmp_path = tmp_path_factory.mktemp("d009")
    (tmp_path / "vs_lab.json").write_text(json.dumps(VALUESET))
    con = fhir4ds.create_connection()
    FHIRDataLoader(con).load_resources(RESOURCES)
    return con, tmp_path


def _evaluate(con, tmp_path, case, audit_mode):
    from fhir4ds.dqm.evaluator import MeasureEvaluator
    lib = tmp_path / f"mini_{case}.cql"
    lib.write_text(CQL.format(defs=CASES[case]))
    return MeasureEvaluator(con).evaluate(
        measure_bundle=MEASURE,
        cql_library_path=str(lib),
        parameters={"Measurement Period": ("2026-01-01", "2026-12-31")},
        valueset_paths=[str(tmp_path / "vs_lab.json")],
        audit_mode=audit_mode,
    )


def _targets(cell):
    return {
        finding.get("target")
        for item in (cell.get("evidence") or [])
        for finding in (item.get("findings") or [])
    }


@pytest.mark.parametrize("case", sorted(CASES))
def test_full_audit_answers_like_no_audit(case, con):
    con, tmp_path = con
    full = _evaluate(con, tmp_path, case, audit_mode="full").dataframe.to_dict("records")
    plain = _evaluate(con, tmp_path, case, audit_mode="none").dataframe.to_dict("records")
    assert len(full) == len(plain) == 1
    assert full[0]["numerator"]["result"] is True
    plain_numerator = plain[0]["numerator"]
    if isinstance(plain_numerator, dict):
        plain_numerator = plain_numerator["result"]
    assert full[0]["numerator"]["result"] == plain_numerator
    assert full[0]["denominator"]["result"] is True
