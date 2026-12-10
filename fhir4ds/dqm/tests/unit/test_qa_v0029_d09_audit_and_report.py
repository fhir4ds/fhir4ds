"""v0.0.29 QA wave 3, Domain 9 — DQM export, attribution and audit evidence.

``MeasureEvaluator`` is not on the conformance path at all (the qi-core fixtures ship no
``input/measures/*.json``; ``run_dqm.py`` scores CQL definition columns directly), so every
defect below was invisible to a 47/47 gate. Also adopted from the domain-4 handoff: when a
check's expected value looks wrong, check the same expression on the base commit first.

``QA-D09-001`` (MEDIUM) FULL-audit evidence cited ``target="/"`` — a string that resolves to no
resource, and a narrative line ``Finding: / value=120.0`` — whenever a comparison's operand was
a NUMERIC ``Min``/``Max`` over a retrieve. The identical expression in the Quantity shape, and
the identical expression in the population tier, cited real ids. Two causes: the numeric
element-list lowering attached no winning-resource twin (so the comparison fell back to
synthesizing a target from the defining CTE's ``resource`` column, which holds the scalar
VALUE), and ``_build_resource_id_expr``'s ``COALESCE(x,'') || '/' || COALESCE(y,'')`` could
never be NULL, so it fabricated ``"/"``.

``QA-D09-002`` (MEDIUM) ``AuditEngine.prune_evidence`` was not idempotent: pruning an
already-pruned evidence list treated each GROUPED item as a flat SQL evidence row, so every
target became ``{"target": None}`` — causal evidence erased with no error.

``QA-D09-003`` (MEDIUM) ``MeasureReport.measure`` carried the CQL LIBRARY canonical in all three
report types, never the Measure's own. ``Measure.url`` was never read; 50/50 shipped measures
have ``url != library[0]``, so no report could name its Measure.

``QA-D09-004`` (MEDIUM) A patient whose stratifier value is null was attributed to NO stratum:
for a non-boolean stratifier the "null" stratum was created but ``Series == None`` matched
nobody, and for a boolean stratifier ``_has_boolean_values`` forced the key set to
``[True, False]`` and dropped the patient. ``sum(stratum IPP)`` disagreed with the group IPP,
and the report published a fabricated ``{"text": "null"}`` stratum value.

``QA-D09-005`` (LOW) A Measure with no ``url`` published ``{"measure": null}`` — FHIR JSON has
no element nulls (0..1 elements are absent).

``QA-D09-006`` (LOW) An empty denominator published ``performanceRate`` 0.0, indistinguishable
from a genuine 0%. A proportion with no denominator has no rate.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

import fhir4ds
from fhir4ds.dqm import MeasureEvaluator
from fhir4ds.dqm.audit import AuditEngine
from fhir4ds.dqm.parser import MeasureParser
from fhir4ds.dqm.tests.conformance.config import get_suite_paths
from fhir4ds.dqm.types import AuditPersona

_SUITE = get_suite_paths("qi-core-2025")
_CQL_DIR = Path(_SUITE["cql_dir"])
_HAS_CORPUS = (_CQL_DIR / "FHIRHelpers.cql").exists()

needs_corpus = pytest.mark.skipif(
    not _HAS_CORPUS, reason="FHIRHelpers not available (content submodule not checked out)"
)

_LIBRARY = "http://example.org/Library/QaD09"
_MEASURE_URL = "http://example.org/Measure/QaD09"


def _measure(*, url: str | None = _MEASURE_URL, stratifiers=(), library=True) -> dict:
    measure: dict = {
        "resourceType": "Measure",
        "id": "qa-d09",
        "status": "active",
        "group": [{
            "id": "G1",
            "population": [
                {"code": {"coding": [{"code": "initial-population"}]},
                 "criteria": {"expression": "Initial Population"}},
                {"code": {"coding": [{"code": "denominator"}]},
                 "criteria": {"expression": "Denominator"}},
                {"code": {"coding": [{"code": "numerator"}]},
                 "criteria": {"expression": "Numerator"}},
            ],
            **({"stratifier": list(stratifiers)} if stratifiers else {}),
        }],
    }
    if library:
        measure["library"] = [_LIBRARY]
    if url is not None:
        measure["url"] = url
    return measure


def _frame(**columns) -> pd.DataFrame:
    base = {
        "patient_id": ["p1", "p2", "p3"],
        "initial_population": [True, True, True],
        "denominator": [True, True, True],
        "numerator": [True, False, False],
    }
    base.update(columns)
    return pd.DataFrame(base)


def _evaluator(measure: dict, df: pd.DataFrame) -> MeasureEvaluator:
    evaluator = MeasureEvaluator(conn=None)
    evaluator._last_pop_map = MeasureParser().parse(measure)
    evaluator._last_parameters = {"Measurement Period": ("2025-01-01", "2025-12-31")}
    return evaluator


# ---------------------------------------------------------------------------
# QA-D09-003 / QA-D09-005 — `measure` names the Measure, or is absent
# ---------------------------------------------------------------------------

class TestMeasureReportMeasureField:
    def test_all_three_report_types_name_the_measure_not_the_library(self):
        evaluator = _evaluator(_measure(), _frame())
        for report_type in ("summary", "subject-list", "individual"):
            report = evaluator.to_measure_report(
                _frame().head(1) if report_type == "individual" else _frame(),
                report_type=report_type,
            )
            assert report["measure"] == _MEASURE_URL, report_type
            assert report["measure"] != _LIBRARY, report_type

    def test_the_measure_canonical_comes_from_the_measure_url(self):
        pop_map = MeasureParser().parse(_measure())
        assert pop_map.measure_canonical == _MEASURE_URL
        assert pop_map.cql_library_ref == _LIBRARY

    def test_a_measure_without_a_url_omits_the_element_entirely(self):
        evaluator = _evaluator(_measure(url=None), _frame())
        report = evaluator.to_measure_report(_frame())
        assert "measure" not in report, "FHIR JSON forbids a primitive null element"

    def test_a_measure_without_a_library_still_carries_its_own_canonical(self):
        evaluator = _evaluator(_measure(library=False), _frame())
        report = evaluator.to_measure_report(_frame())
        assert report["measure"] == _MEASURE_URL

    def test_the_measure_result_keeps_both_canonicals(self):
        from fhir4ds.dqm.models import MeasureResult

        pop_map = MeasureParser().parse(_measure())
        result = MeasureResult(
            dataframe=_frame(),
            populations={},
            parameters={},
            measure_url=pop_map.measure_canonical,
            cql_library_url=pop_map.cql_library_ref,
            pop_map=pop_map,
        )
        assert result.measure_url == _MEASURE_URL
        assert result.cql_library_url == _LIBRARY


# ---------------------------------------------------------------------------
# QA-D09-006 — an empty denominator has no rate
# ---------------------------------------------------------------------------

class TestEmptyDenominatorPublishesNoRate:
    def test_the_summary_does_not_claim_zero_percent(self):
        evaluator = _evaluator(_measure(), _frame())
        empty = pd.DataFrame({
            "patient_id": [],
            "initial_population": [],
            "denominator": [],
            "numerator": [],
        })
        summary = evaluator.summary_report(empty)
        assert summary["denominator_final"] == 0
        assert summary["performance_rate"] is None

    def test_the_summary_report_omits_the_performance_rate_extension(self):
        evaluator = _evaluator(_measure(), _frame())
        empty = pd.DataFrame({
            "patient_id": [],
            "initial_population": [],
            "denominator": [],
            "numerator": [],
        })
        report = evaluator.to_measure_report(empty)
        urls = [ext["url"] for ext in report.get("extension", [])]
        assert not any(url.endswith("performanceRate") for url in urls)

    def test_a_real_zero_percent_is_still_published(self):
        evaluator = _evaluator(_measure(), _frame(numerator=[False, False, False]))
        summary = evaluator.summary_report(_frame(numerator=[False, False, False]))
        assert summary["performance_rate"] == 0.0
        report = evaluator.to_measure_report(_frame(numerator=[False, False, False]))
        extension = next(
            ext for ext in report["extension"] if ext["url"].endswith("performanceRate")
        )
        assert extension["valueDecimal"] == 0.0


# ---------------------------------------------------------------------------
# QA-D09-004 — a null stratifier value gets its own (absent) stratum
# ---------------------------------------------------------------------------

class TestNullStratifierValue:
    @staticmethod
    def _stratifier_sum(measure: dict, df: pd.DataFrame) -> tuple[int, int, list[dict]]:
        evaluator = _evaluator(measure, df)
        summary = evaluator.summary_report(df)
        strata = summary["stratifiers"][0]["strata"]
        total = sum(stratum["population"]["initial-population"] for stratum in strata)
        return total, summary["initial_population"], strata

    def test_a_null_plain_stratifier_keeps_the_sum_invariant(self):
        measure = _measure(stratifiers=[
            {"id": "s1", "criteria": {"expression": "Stratifier"}},
        ])
        df = _frame(stratifier_1=["female", None, "female"])
        stratum_total, group_total, strata = self._stratifier_sum(measure, df)
        assert group_total == 3
        assert stratum_total == group_total, strata
        absent = [s for s in strata if s["value"] is None]
        assert absent and absent[0]["population"]["initial-population"] == 1

    @pytest.mark.parametrize(
        "absent_cell", [float("nan"), pd.NA, pd.NaT, None],
        ids=["nan", "pd_NA", "NaT", "None"],
    )
    def test_every_null_marker_pandas_hands_over_is_one_absence(self, absent_cell):
        """The pinned arrival: a missing cell is a null TEST, not ``is None``.

        A ``str``-dtype column (pandas 3 / duckdb 2.0) stores its missing
        marker as ``float('nan')``, and ``Series.apply`` coerces a normalized
        ``None`` straight back to ``nan`` — so an identity test matched nothing
        and the absent stratum both matched no patient (sum invariant 2 != 3)
        and published a fabricated ``'nan'`` value. ``pd.NA``/``NaT`` are the
        same answer from a different pandas release, hence the parametrization:
        no future null marker may reintroduce the bug.
        """
        measure = _measure(stratifiers=[
            {"id": "s1", "criteria": {"expression": "Stratifier"}},
        ])
        df = _frame(stratifier_1=["female", absent_cell, "female"])
        assert bool(pd.isna(df["stratifier_1"]).iloc[1]), "the cell must actually be null"

        stratum_total, group_total, strata = self._stratifier_sum(measure, df)
        assert group_total == 3
        assert stratum_total == group_total, strata
        absent = [s for s in strata if s["value"] is None]
        assert absent and absent[0]["population"]["initial-population"] == 1
        assert [s["text"] for s in strata if s["value"] is None] == ["unknown"]
        assert "nan" not in str(strata), strata

        report = _evaluator(measure, df).to_measure_report(df)
        published = report["group"][0]["stratifier"][0]["stratum"]
        absent = [s for s in published if "value" not in s]
        assert absent, "the absent stratum must not fabricate a value"
        assert absent[0]["extension"][0]["url"].endswith("dataAbsentReason")
        assert "nan" not in str(absent[0]), "no fabricated 'nan' stratum value"
        counts = {
            entry["code"]["coding"][0]["code"]: entry["count"]
            for entry in absent[0]["population"]
        }
        assert counts["initial-population"] == 1

    @pytest.mark.parametrize("value", [False, 0, 0.0, ""], ids=["false", "zero", "zero_float", "empty"])
    def test_a_falsy_stratum_value_is_a_value_not_an_absence(self, value):
        """Absence is a null test — falsy values must not collapse into it."""
        measure = _measure(stratifiers=[
            {"id": "s1", "criteria": {"expression": "Stratifier"}},
        ])
        df = _frame(stratifier_1=[value, value, "other"])
        _total, _group, strata = self._stratifier_sum(measure, df)
        own = [s for s in strata if s["value"] is not None and s["value"] == value]
        assert len(own) == 1, strata
        assert own[0]["population"]["initial-population"] == 2

        report = _evaluator(measure, df).to_measure_report(df)
        published = report["group"][0]["stratifier"][0]["stratum"]
        valued = [s for s in published if "value" in s]
        assert len(valued) == 2, published
        assert all("extension" not in s for s in valued), published

    def test_a_nan_cell_is_the_same_absence_as_none(self):
        """A ``nan`` and a ``None`` cell must not become TWO absent strata."""
        measure = _measure(stratifiers=[
            {"id": "s1", "criteria": {"expression": "Stratifier"}},
        ])
        df = _frame(stratifier_1=["female", float("nan"), None])
        stratum_total, group_total, strata = self._stratifier_sum(measure, df)
        assert group_total == 3
        assert stratum_total == group_total, strata
        absent = [s for s in strata if s["value"] is None]
        assert len(absent) == 1, strata
        assert absent[0]["population"]["initial-population"] == 2

    def test_a_null_boolean_stratifier_keeps_the_sum_invariant(self):
        measure = _measure(stratifiers=[
            {"id": "s1", "criteria": {"expression": "Stratifier"}},
        ])
        df = _frame(stratifier_1=[True, False, None])
        stratum_total, group_total, strata = self._stratifier_sum(measure, df)
        assert group_total == 3
        assert stratum_total == group_total, strata
        assert sorted(str(s["text"]) for s in strata) == ["false", "true", "unknown"]

    def test_the_report_states_absence_with_data_absent_reason(self):
        measure = _measure(stratifiers=[
            {"id": "s1", "criteria": {"expression": "Stratifier"}},
        ])
        df = _frame(stratifier_1=["female", None, "female"])
        evaluator = _evaluator(measure, df)
        report = evaluator.to_measure_report(df)
        strata = report["group"][0]["stratifier"][0]["stratum"]
        absent = [s for s in strata if "value" not in s]
        assert absent, "the absent stratum must not fabricate a value"
        assert absent[0]["extension"][0]["url"].endswith("dataAbsentReason")
        assert "null" not in str(absent[0]), "no fabricated 'null' stratum value"
        # and the absent stratum still carries the patient it belongs to
        counts = {
            entry["code"]["coding"][0]["code"]: entry["count"]
            for entry in absent[0]["population"]
        }
        assert counts["initial-population"] == 1


# ---------------------------------------------------------------------------
# QA-D09-002 — pruning twice is a no-op, not an erasure
# ---------------------------------------------------------------------------

_FLAT_EVIDENCE = [
    {"trace": [], "attribute": None, "operator": "<", "threshold": "15",
     "target": "Observation/o1", "value": "10"},
    {"trace": [], "attribute": None, "operator": "<", "threshold": "15",
     "target": "Observation/o2", "value": "20"},
]


class TestPruneEvidenceIsIdempotent:
    def _cell(self):
        return {
            "denominator_exclusion": {
                "result": True,
                "evidence": [dict(item) for item in _FLAT_EVIDENCE],
            }
        }

    def test_pruning_twice_keeps_every_target(self):
        engine = AuditEngine()
        once = engine.prune_evidence(self._cell(), "denominator-exclusion", AuditPersona.EXCLUSION)
        targets_once = [f["target"] for group in once for f in group["findings"]]
        assert targets_once == ["Observation/o1", "Observation/o2"]

        twice = engine.prune_evidence(
            {"denominator_exclusion": {"result": True, "evidence": once}},
            "denominator-exclusion",
            AuditPersona.EXCLUSION,
        )
        targets_twice = [f["target"] for group in twice for f in group["findings"]]
        assert targets_twice == targets_once

    def test_pruning_twice_does_not_replace_targets_with_null(self):
        engine = AuditEngine()
        once = engine.prune_evidence(self._cell(), "denominator-exclusion", AuditPersona.EXCLUSION)
        twice = engine.prune_evidence(
            {"denominator_exclusion": {"result": True, "evidence": once}},
            "denominator-exclusion",
            AuditPersona.EXCLUSION,
        )
        for group in twice:
            for finding in group["findings"]:
                assert finding["target"] is not None


# ---------------------------------------------------------------------------
# QA-D09-001 — FULL-audit evidence names the winning resource, numeric or Quantity
# ---------------------------------------------------------------------------

_NUMERIC_DEFINES = (
    'define "BPs": [Observation] O\n'
    'define "MinBP": Min("BPs" O return (O.value as FHIR.Quantity).value)\n'
    'define "Check": "MinBP" < 140\n'
)
_QUANTITY_DEFINES = (
    'define "BPs": [Observation] O\n'
    'define "MinBP": Min("BPs" O return O.value as Quantity)\n'
    'define "Check": "MinBP" < 140 \'mmHg\'\n'
)


def _measure_with_exclusion() -> dict:
    measure = _measure()
    measure["group"][0]["population"] = [
        {"code": {"coding": [{"code": "initial-population"}]},
         "criteria": {"expression": "Initial Population"}},
        {"code": {"coding": [{"code": "denominator"}]},
         "criteria": {"expression": "Denominator"}},
        {"code": {"coding": [{"code": "denominator-exclusion"}]},
         "criteria": {"expression": "Check"}},
    ]
    return measure


@pytest.fixture()
def bp_conn():
    from fhir4ds.cql.loader import FHIRDataLoader

    con = fhir4ds.create_connection()
    fhir4ds.register(con)
    loader = FHIRDataLoader(con)
    loader.load_resource({"resourceType": "Patient", "id": "pat1", "birthDate": "1980-01-01"})
    loader.load_resources([
        {"resourceType": "Observation", "id": "obs-high", "status": "final",
         "subject": {"reference": "Patient/pat1"},
         "code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
         "valueQuantity": {"value": 160, "unit": "mmHg"}},
        {"resourceType": "Observation", "id": "obs-low", "status": "final",
         "subject": {"reference": "Patient/pat1"},
         "code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
         "valueQuantity": {"value": 118, "unit": "mmHg"}},
    ])
    return con


@needs_corpus
class TestNumericMinMaxEvidenceAttribution:
    @staticmethod
    def _run(tmp_path, conn, defines: str):
        library = tmp_path / "BP.cql"
        library.write_text(
            "library BP\nusing FHIR version '4.0.1'\n"
            "include FHIRHelpers version '4.0.1'\ncontext Patient\n"
            "define \"Initial Population\": true\n"
            "define \"Denominator\": true\n" + defines
        )
        evaluator = MeasureEvaluator(conn)
        return evaluator.evaluate(
            measure_bundle=_measure_with_exclusion(),
            cql_library_path=library,
            parameters={"Measurement Period": ("2025-01-01", "2025-12-31")},
            audit_mode="full",
            generate_narratives=True,
            include_paths=[str(_CQL_DIR)],
        )

    @staticmethod
    def _targets(cell) -> list:
        return [
            finding.get("target")
            for group in cell.get("evidence", [])
            for finding in group.get("findings", [])
        ]

    def test_the_numeric_shape_cites_the_winning_observation(self, tmp_path, bp_conn):
        result = self._run(tmp_path, bp_conn, _NUMERIC_DEFINES)
        cell = result.dataframe.iloc[0]["denominator_exclusion"]
        assert self._targets(cell) == ["Observation/obs-low"]

    def test_the_quantity_shape_still_cites_the_winning_observation(self, tmp_path, bp_conn):
        result = self._run(tmp_path, bp_conn, _QUANTITY_DEFINES)
        cell = result.dataframe.iloc[0]["denominator_exclusion"]
        assert self._targets(cell) == ["Observation/obs-low"]

    def test_no_evidence_target_resolves_to_nothing(self, tmp_path, bp_conn):
        result = self._run(tmp_path, bp_conn, _NUMERIC_DEFINES)
        cell = result.dataframe.iloc[0]["denominator_exclusion"]
        for target in self._targets(cell):
            assert target is not None, "evidence must name a resource"
            assert target.strip("/") != "", f"target {target!r} resolves to no resource"
            assert "/" in target and not target.startswith("/"), target

    def test_the_narrative_names_the_resource_not_a_bare_slash(self, tmp_path, bp_conn):
        result = self._run(tmp_path, bp_conn, _NUMERIC_DEFINES)
        cell = result.dataframe.iloc[0]["denominator_exclusion"]
        narrative = " ".join(cell.get("narrative") or [])
        assert "Observation/obs-low" in narrative, narrative
        assert "Finding: / " not in narrative, narrative
