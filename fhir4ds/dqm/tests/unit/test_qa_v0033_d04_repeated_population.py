"""v0.0.33 Domain 4 — two populations with one code in a group (QA-D04-003).

CMS1017 and CMS871 declare ``measure-observation`` twice in one group. FHIR R4
``Measure.group.population`` is 0..* with no code-uniqueness rule. The evaluator
keyed its output columns by the code's column name, so the first declaration
was never evaluated and never reported (DQ013: "a dropped population is a report
that misstates its measure"). Each declaration is now its own column
(``measure_observation``, ``measure_observation__2``), evaluated and published.
"""

import pytest

import fhir4ds
from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.dqm import MeasureEvaluator

LIBRARY = "http://example.org/Library/QaD04Repeat"

CQL = f"""library {LIBRARY.rsplit("/", 1)[-1]} version '1.0.0'
using FHIR version '4.0.1'
parameter "Measurement Period" Interval<DateTime>
  default Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]
context Patient
define "MP": Patient.id in {{ 'p1', 'p2', 'p3' }}
define "Obs A": Patient.id in {{ 'p1', 'p3' }}
define "Obs B": Patient.id in {{ 'p2' }}
"""


def _population(code: str, expression: str, identifier: str | None = None) -> dict:
    population = {"code": {"coding": [{"code": code}]}, "criteria": {"expression": expression}}
    if identifier is not None:
        population["id"] = identifier
    return population


MEASURE = {
    "resourceType": "Measure", "id": "qa-d04-repeat", "status": "active",
    "library": [LIBRARY],
    "scoring": {"coding": [{"code": "continuous-variable"}]},
    "group": [{"id": "g1", "population": [
        _population("measure-population", "MP", "mp"),
        _population("measure-observation", "Obs A", "obs-a"),
        _population("measure-observation", "Obs B", "obs-b"),
    ]}],
}

PEOPLE = ("p1", "p2", "p3", "p4")


@pytest.fixture(scope="module")
def evaluated(tmp_path_factory):
    path = tmp_path_factory.mktemp("qa-d04-repeat") / "QaD04Repeat.cql"
    path.write_text(CQL)
    con = fhir4ds.create_connection()
    fhir4ds.register(con)
    loader = FHIRDataLoader(con)
    for pid in PEOPLE:
        loader.load_resource({"resourceType": "Patient", "id": pid, "gender": "female",
                              "birthDate": "1980-01-01"})
    evaluator = MeasureEvaluator(con)
    result = evaluator.evaluate(
        measure_bundle=MEASURE, cql_library_path=path,
        parameters={"Measurement Period": ("2026-01-01", "2026-12-31")},
    )
    return evaluator, result


def _truth(evaluator, result, column: str) -> dict[str, bool]:
    from fhir4ds.dqm.evaluator import _audit_cell_is_true

    frame = result.dataframe
    return {str(pid): _audit_cell_is_true(cell)
            for pid, cell in zip(frame["patient_id"], frame[column], strict=True)}


class TestBothDeclarationsAreEvaluated:
    def test_each_declaration_has_its_own_column(self, evaluated):
        _, result = evaluated
        columns = set(result.dataframe.columns)
        assert {"measure_population", "measure_observation", "measure_observation__2"} <= columns
        assert result.populations == {
            "measure_population": "MP",
            "measure_observation": "Obs A",
            "measure_observation__2": "Obs B",
        }

    def test_the_two_observations_carry_their_own_criteria(self, evaluated):
        evaluator, result = evaluated
        first = _truth(evaluator, result, "measure_observation")
        second = _truth(evaluator, result, "measure_observation__2")
        # hand-derived from the CQL: Obs A = p1, p3; Obs B = p2
        assert first == {"p1": True, "p2": False, "p3": True, "p4": False}
        assert second == {"p1": False, "p2": True, "p3": False, "p4": False}


class TestBothDeclarationsAreReported:
    def test_the_summary_counts_each_observation(self, evaluated):
        evaluator, result = evaluated
        summary = evaluator.summary_report(result)
        assert summary["measure_population"] == 3
        assert (summary["measure_observation"], summary["measure_observation__2"]) == (2, 1)

    def test_the_measure_report_publishes_three_populations(self, evaluated):
        evaluator, result = evaluated
        report = evaluator.to_measure_report(
            result, period_start="2026-01-01", period_end="2026-12-31")
        published = [
            (p["code"]["coding"][0]["code"], p.get("id"), p["count"])
            for p in report["group"][0]["population"]
        ]
        assert published == [
            ("measure-population", "mp", 3),
            ("measure-observation", "obs-a", 2),
            ("measure-observation", "obs-b", 1),
        ]

    def test_the_first_declaration_keeps_the_plain_column_name(self):
        """A code declared once is spelled exactly as before (the 47/47 and 74/74 digests)."""
        from fhir4ds.dqm.evaluator import MeasureEvaluator as E

        assert E._population_columns([
            type("P", (), {"population_code": "initial-population"})(),
            type("P", (), {"population_code": "denominator"})(),
        ]) == ["initial_population", "denominator"]
        assert E._population_columns([
            type("P", (), {"population_code": "measure-observation"})(),
            type("P", (), {"population_code": "measure-observation"})(),
            type("P", (), {"population_code": "measure-observation"})(),
        ]) == ["measure_observation", "measure_observation__2", "measure_observation__3"]
