"""REV-010 — ``cql_library_url`` must survive one level down.

v0.0.29 split ``MeasureResult.measure_url`` (the MEASURE canonical) from the CQL Library
canonical, now carried in the new ``MeasureResult.cql_library_url``. Three writers rebuild a
per-patient copy of the result — the batch runner's individual-report loop
(``batch._write_measure_outputs``) and the two materialization workers
(``hapi_materialization._persist_successful_measure``,
``mongo_materialization._persist_successful_measure``) — and each enumerated the fields by
hand, so the copy carried ``measure_url`` but not ``cql_library_url``:

    result.cql_library_url            -> 'http://example.org/Library/Rev010'
    patient_result.cql_library_url    -> None

No consumer reads it yet, so nothing failed; the field simply was not the same value one
level down. ``MeasureResult.per_patient`` is now the ONE place a per-patient copy is built,
and every writer goes through it, so a future identity field cannot be missed by one writer.
"""

from __future__ import annotations

import pandas as pd

from fhir4ds.dqm.batch import _write_measure_outputs
from fhir4ds.dqm.config import DQMRunConfig, MeasureSpec, OutputSpec, SourceSpec
from fhir4ds.dqm.hapi_materialization import (
    ClaimedPatient,
    HapiMaterializedMeasure,
)
from fhir4ds.dqm.hapi_materialization import (
    _persist_successful_measure as hapi_persist_successful_measure,
)
from fhir4ds.dqm.models import MeasureResult
from fhir4ds.dqm.mongo_materialization import (
    ClaimedPatient as MongoClaimedPatient,
)
from fhir4ds.dqm.mongo_materialization import (
    MongoMaterializedMeasure,
)
from fhir4ds.dqm.mongo_materialization import (
    _persist_successful_measure as mongo_persist_successful_measure,
)

_MEASURE_URL = "http://example.org/Measure/Rev010"
_LIBRARY_URL = "http://example.org/Library/Rev010"


def _result() -> MeasureResult:
    frame = pd.DataFrame(
        {
            "patient_id": ["p1", "p2"],
            "Initial Population": [True, True],
            "Numerator": [True, False],
        }
    )
    populations = {
        "Initial Population": ("Initial Population",),
        "Numerator": ("Numerator",),
    }
    return MeasureResult(
        dataframe=frame,
        populations=populations,
        parameters={},
        measure_url=_MEASURE_URL,
        cql_library_url=_LIBRARY_URL,
    )


class _CapturingEvaluator:
    """Records every per-patient ``MeasureResult`` handed to a report writer."""

    def __init__(self) -> None:
        self.summaries: list[MeasureResult] = []
        self.reports: list[MeasureResult] = []

    def summary_report(self, result):
        self.summaries.append(result)
        return {"total_patients": len(result.dataframe)}

    def to_measure_report(self, result, **kwargs):
        self.reports.append(result)
        return {"resourceType": "MeasureReport"}

    def to_csv(self, result, path):  # pragma: no cover - not exercised here
        raise AssertionError("the individual-report writer must not write CSV")

    def to_json(self, result, path):  # pragma: no cover
        raise AssertionError("the individual-report writer must not write JSON")


class TestThePerPatientCopyKeepsTheIdentityFields:
    def test_the_copy_carries_both_canonicals_and_is_restricted_to_one_patient(self):
        result = _result()
        copy = result.per_patient(result.dataframe[result.dataframe["patient_id"] == "p1"])

        assert copy is not result
        assert copy.cql_library_url == _LIBRARY_URL
        assert copy.measure_url == _MEASURE_URL
        assert copy.pop_map is result.pop_map
        assert list(copy.dataframe["patient_id"]) == ["p1"]
        # the identity fields cannot drift again by hand-copying: one constructor.
        assert type(copy) is type(result)


class TestTheBatchIndividualReportsCarryIt:
    def test_each_individual_report_is_built_from_a_result_that_keeps_the_library_url(
        self, tmp_path, monkeypatch
    ):
        evaluator = _CapturingEvaluator()
        config = DQMRunConfig(
            measures=[MeasureSpec(path=tmp_path / "Measure.json")],
            source=SourceSpec(type="filesystem", path=str(tmp_path / "resources")),
            outputs=OutputSpec(directory=tmp_path, formats=[], measure_reports="individual"),
        )
        # The real writer calls evaluator.to_csv/to_json per configured format; the report
        # half is what this finding is about, so only the report mode is exercised.
        monkeypatch.setattr(
            "fhir4ds.dqm.batch._write_definition_outputs",
            lambda *args, **kwargs: {},
        )

        _write_measure_outputs(
            evaluator,
            config,
            "Rev010",
            _result(),
            {"total_patients": 2},
            tmp_path / "Rev010.cql",
        )

        assert [list(copy.dataframe["patient_id"]) for copy in evaluator.reports] == [["p1"], ["p2"]]
        assert [copy.cql_library_url for copy in evaluator.reports] == [_LIBRARY_URL] * 2
        assert [copy.measure_url for copy in evaluator.reports] == [_MEASURE_URL] * 2


class TestTheMaterializedRowsCarryIt:
    def test_the_hapi_worker_persists_a_result_that_keeps_the_library_url(self, monkeypatch):
        persisted: list[dict] = []
        monkeypatch.setattr(
            "fhir4ds.dqm.hapi_materialization.persist_patient_measure_result",
            lambda conn, **kwargs: persisted.append(kwargs) or 1,
        )
        evaluator = _CapturingEvaluator()
        measure = HapiMaterializedMeasure(measure_id="Rev010")

        hapi_persist_successful_measure(
            object(),
            evaluator,
            object(),
            1,
            [ClaimedPatient(patient_id="p1")],
            measure,
            _result(),
            {"p1": None},
        )

        assert len(persisted) == 1
        assert persisted[0]["status"] == "ok"
        assert [copy.cql_library_url for copy in evaluator.summaries] == [_LIBRARY_URL]

    def test_the_mongo_worker_persists_a_result_that_keeps_the_library_url(self, monkeypatch):
        persisted: list[dict] = []
        monkeypatch.setattr(
            "fhir4ds.dqm.mongo_materialization.persist_patient_measure_result",
            lambda db, **kwargs: persisted.append(kwargs) or 1,
        )
        evaluator = _CapturingEvaluator()
        measure = MongoMaterializedMeasure(measure_id="Rev010")
        config = type("Config", (), {"collections": {}})()

        mongo_persist_successful_measure(
            object(),
            evaluator,
            config,
            "run-1",
            [MongoClaimedPatient(patient_id="p1")],
            measure,
            _result(),
            {"p1": None},
        )

        assert len(persisted) == 1
        assert persisted[0]["status"] == "ok"
        assert [copy.cql_library_url for copy in evaluator.summaries] == [_LIBRARY_URL]
