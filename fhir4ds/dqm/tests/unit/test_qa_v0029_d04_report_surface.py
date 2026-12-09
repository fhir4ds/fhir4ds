"""v0.0.29 QA wave 2, Domain 4 — the DQM report/monitor surface.

Three findings from the v0.0.29 QA sweep:

``QA-D04-001`` ``MeasureParser.POPULATION_CODES`` accepted only seven of the nine FHIR
``MeasurePopulationType`` codes, so ``measure-population-exclusion``,
``measure-observation`` and ``measure-population-observation`` were dropped at parse with a
WARNING — and an unsupported code was a warning too, which loses a population silently.
CMS986 declares measure-population + measure-population-exclusion + measure-observation in
every one of its six groups, CMS1017 and CMS871 declare measure-observation.

``QA-D04-002`` ``to_measure_report()`` never emitted ``group.measureScore`` (FHIR R4
14.15.3: "the measure score for this population group"), so a multi-group measure published
ONE pooled rate in a report-level DEQM extension and zero scored groups. Six of the 47
qi-core-2025 measures are multi-group.

``QA-D04-003`` ``_filter_to_initial_population`` used ``astype(bool)`` (presence) while every
count used ``_audit_cell_is_true`` (element truthiness for LIST()-encoded Boolean cells), so a
``['false']`` initial-population cell was kept in the filtered frame and excluded from every
count: a filtered frame can contain patients outside the initial population.
"""

import json

import numpy as np
import pandas as pd
import pytest

import fhir4ds
from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.dqm import MeasureEvaluator
from fhir4ds.dqm.errors import MeasureParseError
from fhir4ds.dqm.parser import MeasureParser
from fhir4ds.dqm.types import AuditPersona

def _measure(*groups) -> dict:
    return {
        "resourceType": "Measure", "id": "qa-d04", "status": "active",
        "library": ["http://example.org/Library/QaD04"],
        "scoring": {"coding": [{"code": "proportion"}]},
        "group": list(groups),
    }


def _population(code: str, expression: str) -> dict:
    return {"code": {"coding": [{"code": code}]},
            "criteria": {"expression": expression}}


# ---------------------------------------------------------------------------
# QA-D04-001 — every MeasurePopulationType code parses, anything else is typed
# ---------------------------------------------------------------------------

class TestEveryMeasurePopulationTypeParses:
    def test_the_continuous_variable_codes_are_populations(self):
        """CMS986's shape: measure-population, -exclusion and -observation in one group."""
        pop_map = MeasureParser().parse(_measure({
            "id": "cv-group",
            "population": [
                _population("initial-population", "Initial Population"),
                _population("measure-population", "Measure Population"),
                _population("measure-population-exclusion", "Measure Population Exclusion"),
                _population("measure-observation", "Measure Observation 1"),
            ],
        }))
        parsed = {p.population_code: p.audit_persona for p in pop_map.groups[0].populations}
        assert parsed == {
            "initial-population": AuditPersona.INCLUSION,
            "measure-population": AuditPersona.INCLUSION,
            "measure-population-exclusion": AuditPersona.EXCLUSION,
            "measure-observation": AuditPersona.INCLUSION,
        }

    def test_measure_population_observation_also_parses(self):
        """The third code the sweep names: a CV measure's population observation."""
        pop_map = MeasureParser().parse(_measure({
            "id": "cv-group",
            "population": [
                _population("initial-population", "Initial Population"),
                _population("measure-population", "Measure Population"),
                _population("measure-population-observation", "Measure Population Observation"),
            ],
        }))
        codes = [p.population_code for p in pop_map.groups[0].populations]
        assert "measure-population-observation" in codes

    def test_an_unsupported_population_code_is_a_typed_error(self):
        """A warning that drops a population publishes a report missing one of its groups."""
        with pytest.raises(MeasureParseError) as raised:
            MeasureParser().parse(_measure({
                "id": "bad-group",
                "population": [
                    _population("initial-population", "Initial Population"),
                    _population("measure-population-exclusions", "Typo"),
                ],
            }))
        message = str(raised.value)
        assert "measure-population-exclusions" in message
        assert "MeasurePopulationType" in message, message


# ---------------------------------------------------------------------------
# The end-to-end surface: one 3-group measure, evaluated once
# ---------------------------------------------------------------------------

PEOPLE = {
    "p1": {"G1-DEN", "G1-NUM", "G3-MP"},
    "p2": {"G1-DEN", "G1-NUM", "G3-MP", "G3-MPE"},
    "p3": {"G1-DEN", "G1-NUM", "G1-NUMEX"},
    "p4": {"G1-DEN", "G1-NUMEX"},
    "p5": {"G2-DEN", "G2-NUM"},
    "p6": {"G2-DEN"},
    "p7": {"G2-DEN"},
}

CQL = "library QaD04 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"
for tag in ("G1-DEN", "G1-NUM", "G1-NUMEX", "G2-DEN", "G2-NUM",
            "G3-MP", "G3-MPE"):
    members = ", ".join(f"'{pid}'" for pid, tags in PEOPLE.items() if tag in tags)
    CQL += f'define "{tag}": Patient.id in {{ {members} }}\n'
CQL += 'define "G3-OBS": 1\n'

MEASURE = {
    "resourceType": "Measure", "id": "qa-d04-multigroup", "status": "active",
    "library": ["http://example.org/Library/QaD04"],
    "scoring": {"coding": [{"code": "proportion"}]},
    "group": [
        # G1: denominator 4, numerator 2 after one numerator exclusion -> 0.5
        {"id": "G1", "population": [
            _population("initial-population", "G1-DEN"),
            _population("denominator", "G1-DEN"),
            _population("numerator", "G1-NUM"),
            _population("numerator-exclusion", "G1-NUMEX"),
        ]},
        # G2: numerator 1 / denominator 3
        {"id": "G2", "population": [
            _population("initial-population", "G2-DEN"),
            _population("denominator", "G2-DEN"),
            _population("numerator", "G2-NUM"),
        ]},
        # G3: the CMS986 shape — a measure population with an exclusion + an observation
        {"id": "G3", "population": [
            _population("initial-population", "G3-MP"),
            _population("measure-population", "G3-MP"),
            _population("measure-population-exclusion", "G3-MPE"),
            _population("measure-observation", "G3-OBS"),
        ]},
    ],
}


@pytest.fixture(scope="module")
def evaluated(tmp_path_factory):
    path = tmp_path_factory.mktemp("qa-d04") / "QaD04.cql"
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


def _report(evaluator, result) -> dict:
    return evaluator.to_measure_report(
        result, period_start="2026-01-01", period_end="2026-12-31",
    )


class TestTheReportCarriesEveryDeclaredPopulation:
    """QA-D04-001: a population the measure declares is a population the report publishes."""

    def test_the_measure_population_exclusion_and_observation_are_reported(self, evaluated):
        evaluator, result = evaluated
        report = _report(evaluator, result)
        group = [g for g in report["group"] if g.get("id") == "G3"][0]
        published = {
            population["code"]["coding"][0]["code"]: population["count"]
            for population in group["population"]
        }
        assert published == {
            "initial-population": 2,
            "measure-population": 1,      # p1 and p2 are in the population, p2 is excluded
            "measure-population-exclusion": 1,
            # the observation is evaluated over the members the exclusion left
            "measure-observation": 1,
        }

    def test_the_measure_population_exclusion_is_applied(self, evaluated):
        """The exclusion must narrow the population, not merely be counted beside it."""
        evaluator, result = evaluated
        summary = evaluator.summary_report(result)["groups"]["G3"]
        assert summary["measure_population"] == 1
        assert summary["measure_population_exclusion"] == 1


class TestEveryGroupCarriesItsOwnScore:
    """QA-D04-002: MeasureReport.group.measureScore (FHIR R4 14.15.3), per group."""

    def test_each_group_publishes_the_rate_it_earned(self, evaluated):
        """G1 earns 2/4, G2 earns 1/3 — and neither is the pooled 3/7 (0.4286)."""
        evaluator, result = evaluated
        report = _report(evaluator, result)
        scores = {
            group["id"]: group["measureScore"]["value"]
            for group in report["group"]
            if "measureScore" in group
        }
        assert scores == {"G1": 0.5, "G2": 0.3333}, scores
        assert 0.4286 not in scores.values(), "a group must not carry the pooled rate"

    def test_a_group_without_a_denominator_publishes_no_fabricated_rate(self, evaluated):
        """G3 is a measure-population group: no rate is computable, so no score is claimed."""
        evaluator, result = evaluated
        report = {g["id"]: g for g in _report(evaluator, result)["group"]}
        assert "measureScore" not in report["G3"]

    def test_the_group_score_agrees_with_its_own_summary(self, evaluated):
        evaluator, result = evaluated
        report = {g["id"]: g for g in _report(evaluator, result)["group"]}
        summary = evaluator.summary_report(result)["groups"]
        for group_id, group_summary in summary.items():
            if group_summary["denominator_final"] == 0:
                continue
            assert report[group_id]["measureScore"]["value"] == group_summary["performance_rate"]

    def test_the_report_level_extension_is_kept(self, evaluated):
        evaluator, result = evaluated
        report = _report(evaluator, result)
        assert report["extension"][0]["url"].endswith("performanceRate")
        assert report["extension"][0]["valueDecimal"] == evaluator.summary_report(result)["performance_rate"]


class TestTheInitialPopulationFilterUsesOnePredicate:
    """QA-D04-003: `astype(bool)` is presence; a population cell needs truthiness."""

    @staticmethod
    def _filter(cells):
        from fhir4ds.dqm.types import AuditMode

        frame = pd.DataFrame({"patient_id": ["p1", "p2"], "initial_population": cells})
        evaluator = MeasureEvaluator.__new__(MeasureEvaluator)
        return evaluator._filter_to_initial_population(frame, AuditMode.NONE)

    def test_a_list_encoded_false_is_not_in_the_initial_population(self):
        kept = self._filter([["true"], ["false"]])
        assert kept["patient_id"].tolist() == ["p1"], (
            "an ['false'] initial-population cell is not in the initial population, and every "
            "published count agrees — the filtered frame must too"
        )

    def test_the_other_cell_shapes_keep_their_meaning(self):
        frame = pd.DataFrame({
            "patient_id": ["p1", "p2", "p3", "p4"],
            "initial_population": [True, False, np.array(["true"]), np.array(["false"])],
        })
        evaluator = MeasureEvaluator.__new__(MeasureEvaluator)
        from fhir4ds.dqm.types import AuditMode
        kept = evaluator._filter_to_initial_population(frame, AuditMode.NONE)
        assert kept["patient_id"].tolist() == ["p1", "p3"]

    def test_audit_cells_keep_reading_their_result_field(self):
        frame = pd.DataFrame({
            "patient_id": ["p1", "p2"],
            "initial_population": [{"result": True, "evidence": []},
                                   {"result": False, "evidence": []}],
        })
        evaluator = MeasureEvaluator.__new__(MeasureEvaluator)
        from fhir4ds.dqm.types import AuditMode
        kept = evaluator._filter_to_initial_population(frame, AuditMode.FULL)
        assert kept["patient_id"].tolist() == ["p1"]
