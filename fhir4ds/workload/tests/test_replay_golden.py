"""The wrong-value case is unchanged, and this is how it is proved (FHIR4-191 T01-T03, T13).

The goldens under ``fixtures/golden/`` were captured on the untouched tree at
``dev`` ``8e87a218eb5`` (``_capture_golden.py``): the per-op replay's
``measure_impacts()`` and the grouped assessment query per resource type.
"""

from __future__ import annotations

import json
import tempfile

import duckdb
import pytest

import fhir4ds.workload.assess as assess_module
import fhir4ds.workload.replay as replay
from fhir4ds.workload.replay import EDIT_OPS
from fhir4ds.workload.tests import _golden_case as case
from fhir4ds.workload.tests import test_replay as fixture


@pytest.fixture()
def db(tmp_path) -> fixture.Path:
    return fixture.snapshot(tmp_path / "snapshot.duckdb")


def _replay(db):
    return fixture.run(db, case.PER_OP_FINDINGS, case.per_op_edits(fixture.encounter))


def test_wrong_value_impacts_are_byte_identical_to_the_base(db):
    """T01. Authored ``set_field`` / ``add_coding`` / ``delete_field`` /
    ``add_resource`` / ``remove_resource`` edits answer exactly what they
    answered at ``8e87a218eb5``."""
    assert case.GOLDEN_BASE == "8e87a218eb5"
    impacts = _replay(db).measure_impacts()
    golden = case.MEASURE_IMPACTS_GOLDEN.read_text(encoding="utf-8")
    # ONE sanctioned difference: the ``outside`` item's error text names the edit
    # vocabulary, which now ends with ``add_field``. Nothing else may differ.
    old_vocabulary = repr(replay.EDIT_OPS[:-1])
    new_vocabulary = repr(replay.EDIT_OPS)
    assert golden.count(old_vocabulary) == 1
    assert json.dumps(impacts, sort_keys=True, indent=1, ensure_ascii=False) + "\n" == \
        golden.replace(old_vocabulary, new_vocabulary)
    assert EDIT_OPS[-1] == "add_field"


def test_v2_impacts_carry_the_legacy_keys_unchanged_for_authored_edits(db):
    """T02. The version-2 file adds keys beside the four legacy ones; the
    legacy keys' values equal the v1 mapping's."""
    assert replay.IMPACTS_SCHEMA_VERSION == "2"
    document = _replay(db).to_dict()
    assert document["schema_version"] == "2"
    golden = case.MEASURE_IMPACTS_GOLDEN.read_text(encoding="utf-8").replace(
        repr(replay.EDIT_OPS[:-1]), repr(replay.EDIT_OPS))  # the one sanctioned difference (see T01)
    legacy = json.loads(golden)
    assert set(document["impacts"]) == set(legacy)
    for finding_id, item in document["impacts"].items():
        assert {key: item[key] for key in ("state", "before", "after")} | (
            {"error": item["error"]} if "error" in item else {}
        ) == legacy[finding_id], finding_id
        assert set(item) - {"state", "before", "after", "error"}  # the new keys are additive
    # counts are three sibling objects; nothing is summed across categories
    assert set(document["counts"]) == {"observed", "candidate", "confirmed"}
    assert document["counts"]["observed"] == {"findings_or_candidates": len(legacy)}
    assert document["counts"]["candidate"] == {"proposed": 0, "not_proposed": 0}
    assert set(document["confirmed"]) == {
        name for name, item in legacy.items() if item["state"] == "replay_confirmed"}
    for key in ("observed", "candidate", "confirmed"):
        assert all(isinstance(value, int) for value in document["counts"][key].values())
        assert "total" not in document["counts"][key]


def test_set_field_still_refuses_an_absent_field(tmp_path: fixture.Path):
    """T03. ``set_field`` is untouched: a field the record lacks is refused."""
    db = fixture.snapshot(tmp_path / "s.duckdb")
    without_status = json.dumps({k: v for k, v in fixture.encounter("e1", "planned", "ov").items()
                                 if k != "status"})
    with duckdb.connect(str(db)) as con:  # the status key removed, nothing else
        con.execute("UPDATE resources SET resource = ? WHERE id = 'e1'", [without_status])
    result = fixture.run(db, [replay.ReplayFinding("f", "p1", True)], {
        "f": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"}]})
    impact = result.impacts["f"]
    assert impact["state"] == "undetermined" and impact["after"] is None
    assert "edit outside the vocabulary: EditError: field 'status' is not present" == impact["error"]


class _Recorder:
    def __init__(self, connection) -> None:
        self._connection = connection
        self.statements: list[str] = []

    def execute(self, sql: str, *args):
        self.statements.append(sql)
        return self._connection.execute(sql, *args)


def test_build_grouped_query_text_is_unchanged():
    """T13. The grouped assessment query keeps the text it had at the base."""
    with tempfile.TemporaryDirectory() as directory:
        db = fixture.snapshot(fixture.Path(directory) / "snapshot.duckdb")
        with duckdb.connect(str(db), read_only=True) as connection:
            recorder = _Recorder(connection)
            assess_module.assess_workload(fixture.CONTRACT, recorder, snapshot_identity="golden")
    recorded = [s for s in recorder.statements
                if s.startswith('WITH "fhir4ds_workload_rows" AS MATERIALIZED')]
    assert recorded == json.loads(case.GROUPED_QUERY_GOLDEN.read_text(encoding="utf-8"))


def test_a_result_built_with_the_public_two_argument_constructor_still_serialises(db):
    """FHIR4-191 review CR-04: ``ReplayResult(baseline, impacts)`` (no details)
    must not raise from ``to_dict()``; its items are the legacy keys plus the
    defaults of the added ones, and nothing in it is a candidate or confirmed."""
    result = _replay(db)
    plain = replay.ReplayResult(result.baseline, result.measure_impacts())
    document = plain.to_dict()
    assert document["counts"]["candidate"] == {"proposed": 0, "not_proposed": 0}
    assert document["confirmed"] == []
    for key, item in document["impacts"].items():
        assert item["replayed"] is False and "confirmation" not in item
        assert {k: item[k] for k in ("state", "before", "after")} == {
            k: result.measure_impacts()[key][k] for k in ("state", "before", "after")}
    assert plain.measure_impacts() == result.measure_impacts()
