"""PR136-R03: the measures stage compares every KNOWN per-patient flag over the tier's own patients.

On the PR head the stage summed each population and compared counts (evidence/before.md): flags moved
from one patient to another, a patient missing from the engine's answer or from the gold, and a wrong
known cell beside an unknown one all passed. The cases below plant exactly those shapes behind the
public ``fhir4ds.evaluate_measure`` call the stage makes.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path

import duckdb
import pytest

import fhir4ds

ROOT = Path(__file__).resolve().parents[1]
GOLD = ROOT / "expected" / "gold" / "tutorial.json"
MANIFEST = ROOT / "datasets" / "manifest.json"
# These probes target the per-patient comparison on CMS125 and CMS50 (the answers below are built for them). The
# manifest declares five measures; the three us-core ones run through the same code path and are exercised end to
# end by tests/test_rt_a_runner.py on the real manifest.
PROBED = ("CMS125", "CMS50")
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"

pytestmark = pytest.mark.integration


def _load():
    spec = importlib.util.spec_from_file_location("run_reference_workflows", ROOT / "run_reference_workflows.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner():
    return _load()


PATIENTS = [row["patient_id"] for row in json.loads(GOLD.read_text())["populations"]["CMS125"]["per_patient"]]


class Relation:
    """What the public API returns on the DuckDB stack: ``description`` and ``fetchall``."""

    def __init__(self, rows):
        self.description = [(name,) for name in rows[0]]
        self._rows = [tuple(row[name] for name in row) for row in rows]

    def fetchall(self):
        return list(self._rows)


def _probed_manifest():
    """The committed manifest restricted to the probed measures (same libraries, periods and value-set identities)."""
    document = json.loads(MANIFEST.read_text())
    document["measures"] = [m for m in document["measures"] if m["id"] in PROBED]
    assert [m["id"] for m in document["measures"]] == list(PROBED)
    return document


def _gold(**changes):
    document = json.loads(GOLD.read_text())
    for path, value in changes.items():
        target = document
        parts = path.split(".")
        for part in parts[:-1]:
            target = target[int(part)] if part.isdigit() else target[part]
        last = parts[-1]
        if last.isdigit():
            target[int(last)] = value
        else:
            target[last] = value
    return document


def _stage(runner, monkeypatch, gold, answers):
    """The measures stage with the loader out of the way and ``fhir4ds.evaluate_measure`` answering ``answers``."""
    calls = []

    def evaluate(library, con, **kwargs):
        calls.append((Path(library).name, kwargs))
        measure = next(name for name in ("CMS125", "CMS50") if name in library)
        return Relation([{"patient_id": patient, **flags} for patient, flags in answers[measure].items()])

    monkeypatch.setattr(fhir4ds, "evaluate_measure", evaluate)
    monkeypatch.setattr(fhir4ds, "create_connection", lambda path: duckdb.connect())
    # these probes run on a bare connection with no registered UDFs: the public MeasureEvaluator cannot score
    # there, so the scoring comparison (b) is given nothing to compare; (a) is what they test
    monkeypatch.setattr(runner, "scored_counts", lambda *args, **kwargs: {})
    monkeypatch.setattr(runner, "_load_tier", lambda con, root: 777)
    monkeypatch.setattr(runner, "_load_valuesets", lambda loader, directory: {"value_sets": 0, "value_set_files": 0})
    monkeypatch.setattr(runner, "_loaded_patients", lambda con: list(PATIENTS))
    stage = runner.Stage("measures", "test")
    runner.run_measures(FIXTURE, gold, Path("/tmp/pr136-measures-unused"), stage, manifest=_probed_manifest())
    stage.finish()
    return stage, calls


def _false(**override):
    return {"initial_population": False, "denominator": False, "numerator": False, **override}


def test_flags_moved_to_another_patient_behind_an_identical_count_fail(runner, monkeypatch):
    gold = _gold(**{"populations.CMS125.counts.numerator": 1, "populations.CMS125.per_patient.0.numerator": True, "populations.CMS125.per_patient.1.numerator": False})
    moved = {PATIENTS[0]: _false(numerator=False), PATIENTS[1]: _false(numerator=True), PATIENTS[2]: _false()}
    stage, _ = _stage(runner, monkeypatch, gold, {"CMS125": moved, "CMS50": {patient: _false() for patient in PATIENTS}})
    failed = [c for c in stage.checks if not c["ok"]]
    assert stage.status == "failed" and [c["name"] for c in failed] == ["CMS125: every KNOWN per-patient population flag equals the gold"], [c["name"] for c in failed]
    assert sorted((cell["patient_id"], cell["population"]) for cell in failed[0]["detail"]) == [(PATIENTS[0], "numerator"), (PATIENTS[1], "numerator")]
    assert stage.counts["CMS125_measured"]["numerator"] == 1 == gold["populations"]["CMS125"]["counts"]["numerator"]  # the count alone would have passed


def test_a_patient_missing_from_the_engines_answer_fails(runner, monkeypatch):
    stage, _ = _stage(runner, monkeypatch, json.loads(GOLD.read_text()), {measure: {patient: _false() for patient in PATIENTS[:2]} for measure in ("CMS125", "CMS50")})
    failed = [c["name"] for c in stage.checks if not c["ok"]]
    assert stage.status == "failed" and failed == ["CMS125: one row per tier patient, none omitted, none duplicated, none unexpected", "CMS50: one row per tier patient, none omitted, none duplicated, none unexpected"]


def test_a_patient_omitted_from_the_gold_fails_even_though_the_engine_answers_for_everyone(runner, monkeypatch):
    gold = _gold(**{"populations.CMS125.per_patient": json.loads(GOLD.read_text())["populations"]["CMS125"]["per_patient"][:2], "populations.CMS50.per_patient": json.loads(GOLD.read_text())["populations"]["CMS50"]["per_patient"][:2]})
    stage, _ = _stage(runner, monkeypatch, gold, {measure: {patient: _false() for patient in PATIENTS} for measure in ("CMS125", "CMS50")})
    assert stage.status == "failed"
    assert [c["name"] for c in stage.checks if not c["ok"]] == [f"{measure}: the gold names exactly the tier's patients, each once" for measure in ("CMS125", "CMS50")]


def test_a_duplicated_patient_row_fails(runner, monkeypatch):
    def evaluate(library, con, **kwargs):
        return Relation([{"patient_id": PATIENTS[0], **_false()}, {"patient_id": PATIENTS[0], **_false()}] + [{"patient_id": p, **_false()} for p in PATIENTS[1:]])

    monkeypatch.setattr(fhir4ds, "evaluate_measure", evaluate)
    monkeypatch.setattr(fhir4ds, "create_connection", lambda path: duckdb.connect())
    # these probes run on a bare connection with no registered UDFs: the public MeasureEvaluator cannot score
    # there, so the scoring comparison (b) is given nothing to compare; (a) is what they test
    monkeypatch.setattr(runner, "scored_counts", lambda *args, **kwargs: {})
    monkeypatch.setattr(runner, "_load_tier", lambda con, root: 777)
    monkeypatch.setattr(runner, "_load_valuesets", lambda loader, directory: {"value_sets": 0, "value_set_files": 0})
    monkeypatch.setattr(runner, "_loaded_patients", lambda con: list(PATIENTS))
    stage = runner.Stage("measures", "test")
    runner.run_measures(FIXTURE, json.loads(GOLD.read_text()), Path("/tmp"), stage, manifest=_probed_manifest())
    stage.finish()
    failed = next(c for c in stage.checks if not c["ok"])
    assert stage.status == "failed" and failed["name"] == "CMS125: one row per tier patient, none omitted, none duplicated, none unexpected" and failed["detail"]["measured_patients_duplicated"] == [PATIENTS[0]]


def _unknown_numerator(runner, monkeypatch, answers, first_gold):
    unknown = [{"population": "numerator", "patients": [PATIENTS[1]]}]
    gold = _gold(**{"populations.CMS125.counts.numerator": None, "populations.CMS125.unknown": unknown, "populations.CMS125.per_patient.0.numerator": first_gold, "populations.CMS125.per_patient.1.numerator": None, "populations.CMS125.per_patient.2.numerator": None})
    return _stage(runner, monkeypatch, gold, answers)


def test_a_wrong_known_cell_fails_beside_an_unknown_cell_however_the_aggregate_turns_out(runner, monkeypatch):
    wrong = {PATIENTS[0]: _false(numerator=True), PATIENTS[1]: _false(), PATIENTS[2]: _false()}
    stage, _ = _unknown_numerator(runner, monkeypatch, {"CMS125": wrong, "CMS50": {patient: _false() for patient in PATIENTS}}, False)
    failed = [c for c in stage.checks if not c["ok"]]
    assert stage.status == "failed" and [c["name"] for c in failed] == ["CMS125: every KNOWN per-patient population flag equals the gold"]
    assert [(cell["patient_id"], cell["gold"], cell["measured"]) for cell in failed[0]["detail"]] == [(PATIENTS[0], False, True)]


def test_unknown_cells_stay_unknown_and_are_counted_not_judged(runner, monkeypatch):
    # the engine answers True on the two UNKNOWN cells and the gold's own value on the known one: nothing to judge but the known cell
    judged_free = {PATIENTS[0]: _false(numerator=False), PATIENTS[1]: _false(numerator=True), PATIENTS[2]: _false(numerator=True)}
    stage, _ = _unknown_numerator(runner, monkeypatch, {"CMS125": judged_free, "CMS50": {patient: _false() for patient in PATIENTS}}, False)
    assert stage.status == "ran" and not [c for c in stage.checks if not c["ok"]]
    assert stage.counts["CMS125_not_compared"] == {"populations": ["numerator"], "cells": {"numerator": 2}, "reason": "the gold is unknown for ['numerator'] on 2 patient cells; those cells are recorded, not judged"}
    assert stage.counts["CMS125_per_patient"]["unknown_gold_cells"] == {"numerator": 2} and stage.counts["CMS125_per_patient"]["known_cells_compared"] == 7
    assert "some gold cells are unknown" in stage.reason  # never 'every check passed'


def test_the_patient_scope_comes_from_the_tier_not_from_the_gold(runner, monkeypatch):
    stage, calls = _stage(runner, monkeypatch, json.loads(GOLD.read_text()), {measure: {patient: _false() for patient in PATIENTS} for measure in ("CMS125", "CMS50")})
    assert stage.status == "ran" and len(calls) == 2
    # the ids are not handed to the engine (the database holds the verified tier; see run_measures): the answer is
    # held to the tier's patients row by row, so a row for anyone else, or a missing one, fails
    assert all(call[1]["patient_ids"] is None for call in calls)
    assert stage.counts["CMS125_per_patient"]["known_cells_compared"] == len(PATIENTS) * len(runner.POPULATION_COLUMNS)  # every cell of every tier patient was judged


def test_the_period_is_parsed_at_full_precision_and_offset():
    parse = _load().parse_period
    assert parse("2026-12-31T00:00:00.0") == dt.datetime(2026, 12, 31, tzinfo=dt.timezone.utc)
    assert parse("2026-12-31T23:59:59.123456") == dt.datetime(2026, 12, 31, 23, 59, 59, 123456, tzinfo=dt.timezone.utc)
    assert parse("2026-12-31T23:59:59.5-05:00") == dt.datetime(2026, 12, 31, 23, 59, 59, 500000, tzinfo=dt.timezone(-dt.timedelta(hours=5)))
    assert parse("2026-12-31T00:00Z").utcoffset() == dt.timedelta(0) and parse("2026-12-31T00:00+14:00").utcoffset() == dt.timedelta(hours=14)
    assert parse("2026") == dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc) and parse("2026-01") == dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    for junk in ("2026-13-01", "2026-12-31T25:00", "2026-12-31T00:00+14:30", "2026-12-31 00:00:00", "2026-12-31T00:00:00.1234567+99:00"):
        with pytest.raises(ValueError):
            parse(junk)


def test_compare_patients_is_pure_and_reports_each_shape():
    expected = [{"patient_id": "a", "initial_population": False, "denominator": None, "numerator": False}, {"patient_id": "b", "initial_population": True, "denominator": None, "numerator": None}]
    answer = {"initial_population": True, "denominator": False, "numerator": False}
    rows = [{"patient_id": "a", **answer}, {"patient_id": "a", **answer}, {"patient_id": "b", **answer}]
    compare = _load().compare_patients
    found = compare(expected, rows, ["a", "b", "c"])
    assert found["wrong_known_cells"] == [{"patient_id": "a", "population": "initial_population", "gold": False, "measured": True}]
    assert found["unknown_gold_cells"] == {"denominator": 2, "numerator": 1} and found["known_cells_compared"] == 6
    assert found["measured_patients_duplicated"] == ["a"] and found["measured_patients_missing"] == ["c"] and found["gold_patients_missing"] == ["c"]
    # a count that is null names the patients it is unknown for, even where a stale flag remains
    declared = compare(expected, rows, ["a", "b"], {("initial_population", "a")})
    assert declared["wrong_known_cells"] == [] and declared["unknown_gold_cells"] == {"initial_population": 1, "denominator": 2, "numerator": 1}


def test_a_manifest_period_other_than_the_golds_fails_before_the_engine_answers(runner, monkeypatch):
    manifest = _probed_manifest()
    next(m for m in manifest["measures"] if m["id"] == "CMS125")["measurement_period"]["end"] = "2025-12-31T00:00:00.0"

    def evaluate(library, con, **kwargs):
        assert "CMS50" in library, "the engine must not be asked for a period the gold was not derived for"
        return Relation([{"patient_id": patient, **_false()} for patient in PATIENTS])

    monkeypatch.setattr(fhir4ds, "evaluate_measure", evaluate)
    monkeypatch.setattr(fhir4ds, "create_connection", lambda path: duckdb.connect())
    # these probes run on a bare connection with no registered UDFs: the public MeasureEvaluator cannot score
    # there, so the scoring comparison (b) is given nothing to compare; (a) is what they test
    monkeypatch.setattr(runner, "scored_counts", lambda *args, **kwargs: {})
    monkeypatch.setattr(runner, "_load_tier", lambda con, root: 777)
    monkeypatch.setattr(runner, "_load_valuesets", lambda loader, directory: {"value_sets": 0, "value_set_files": 0})
    monkeypatch.setattr(runner, "_loaded_patients", lambda con: list(PATIENTS))
    stage = runner.Stage("measures", "test")
    runner.run_measures(FIXTURE, json.loads(GOLD.read_text()), Path("/tmp"), stage, manifest=manifest)
    stage.finish()
    failed = [c["name"] for c in stage.checks if not c["ok"]]
    assert failed == ["CMS125: the manifest's measurement period is the period the gold was derived for"] and stage.status == "failed"
    assert stage.counts["CMS125_bound"] is False and stage.counts["CMS50_bound"] is True  # the bound measure was still evaluated
