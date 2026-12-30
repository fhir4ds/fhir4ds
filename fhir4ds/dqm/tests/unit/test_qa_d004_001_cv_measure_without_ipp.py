"""QA-D04-001: a continuous-variable measure need not declare an initial population.

FHIR R4 ``Measure.group.population``: a continuous-variable measure is defined by
its measure-population / measure-population-exclusion / measure-observation
populations; nothing makes them subsets of an initial population. The summary
gated the measure population on the IPP mask, and an UNDECLARED IPP column is
an all-False mask — every CV count silently read 0. All 121 corpus bundles
declare IPP in every group, which is how it stayed hidden.
"""

import pytest

CQL = """library CV version '1.0.0'
using FHIR version '4.0.1'
context Patient

define "MP": exists ([Observation] O where O.code.coding.code = 'den')
define "MPX": exists ([Observation] O where O.code.coding.code = 'dex')
define "MO": exists ([Observation] O where O.code.coding.code = 'num')
"""

POPULATIONS = [
    ("measure-population", "MP"),
    ("measure-population-exclusion", "MPX"),
    ("measure-observation", "MO"),
]

MEASURE = {
    "resourceType": "Measure",
    "id": "cv",
    "url": "http://example.org/Measure/CV",
    "library": ["http://example.org/Library/CV|1.0.0"],
    "group": [{"population": [
        {"code": {"coding": [{"code": code}]}, "criteria": {"expression": name}}
        for code, name in POPULATIONS
    ]}],
}

#: (patient, codes of its Observations): p2 is excluded, p3 is observed.
FLAGS = {"p1": ["den"], "p2": ["den", "dex"], "p3": ["den", "num"]}


@pytest.fixture(scope="module")
def evaluated(tmp_path_factory):
    import fhir4ds
    from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader
    from fhir4ds.dqm.evaluator import MeasureEvaluator

    tmp_path = tmp_path_factory.mktemp("d004")
    lib = tmp_path / "cv.cql"
    lib.write_text(CQL)
    con = fhir4ds.create_connection()
    rows = []
    for pid, codes in FLAGS.items():
        rows.append({"resourceType": "Patient", "id": pid, "birthDate": "1980-01-01"})
        for i, code in enumerate(codes):
            rows.append({
                "resourceType": "Observation", "id": f"o-{pid}-{i}", "status": "final",
                "subject": {"reference": f"Patient/{pid}"},
                "code": {"coding": [{"system": "http://example.org", "code": code}]},
                "valueBoolean": True,
            })
    FHIRDataLoader(con).load_resources(rows)
    evaluator = MeasureEvaluator(con)
    return evaluator, evaluator.evaluate(
        measure_bundle=MEASURE, cql_library_path=str(lib)
    )


def test_no_initial_population_column_is_synthesized(evaluated):
    _, result = evaluated
    assert "initial_population" not in result.dataframe.columns
    assert result.dataframe["measure_population"].tolist() == [True, True, True]


def test_measure_population_counts_come_from_their_own_criteria(evaluated):
    evaluator, result = evaluated
    counts = evaluator.summary_report(result)
    assert counts["initial_population"] == 0
    assert counts["measure_population"] == 2
    assert counts["measure_population_exclusion"] == 1
    assert counts["measure_observation"] == 1
