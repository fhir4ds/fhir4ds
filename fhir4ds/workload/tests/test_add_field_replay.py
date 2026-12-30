"""The ``add_field`` replay operation (FHIR4-191 §4, tests T21-T29, T26).

``add_field`` adds ONE absent field: present -> refused, parent absent ->
refused, type unknown or unsupported -> refused, value valid for the field's
type -> else refused (workload INV-12). Every refusal is the replay state
``undetermined`` with the reason, and the scratch copy is restored.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

import fhir4ds.workload.replay as replay
from fhir4ds.workload.replay import ReplayFinding
from fhir4ds.workload.tests import test_replay as fixture

IP, NUM = fixture.IP, fixture.NUM
P1 = {IP: True, NUM: False}


def snapshot_with(path: Path, rows: list[tuple[str, str, dict, str | None]]) -> Path:
    """A snapshot file of ``(id, resourceType, resource, patient_id)`` rows with
    the fixture's value-set table."""
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
        db.executemany("INSERT INTO resources VALUES (?, ?, ?, ?)",
                       [(rid, kind, json.dumps(resource), pat) for rid, kind, resource, pat in rows])
        db.execute("CREATE TABLE valueset_codes(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)")
        db.execute("INSERT INTO valueset_codes VALUES ('http://x/vs-office', 'http://sn', 'ov', NULL)")
    return path


def without(path: Path, rid: str, *keys: str, **set_to) -> Path:
    """Remove ``keys`` from resource ``rid`` of the fixture snapshot (and set
    ``set_to`` keys to the given values)."""
    with duckdb.connect(str(path)) as con:
        (resource,) = con.execute("SELECT resource FROM resources WHERE id = ?", [rid]).fetchone()
        edited = {k: v for k, v in json.loads(resource).items() if k not in keys} | set_to
        con.execute("UPDATE resources SET resource = ? WHERE id = ?", [json.dumps(edited), rid])
    return path


def add(path: str, value, resource: str = "Encounter/e1") -> dict:
    return {"op": "add_field", "resource": resource, "path": path, "value": value}


def one(db: Path, ops: list[dict], finding_id: str = "f", patient: str = "p1"):
    return fixture.run(db, [ReplayFinding(finding_id, patient, True)], {finding_id: ops})


def refused(result, error: str, *words: str) -> None:
    impact = result.impacts["f"]
    assert impact["state"] == "undetermined" and impact["after"] is None, impact
    assert impact["before"] == P1
    assert "edit outside the vocabulary: " in impact["error"]
    assert error in impact["error"], impact["error"]
    for word in words:
        assert word in impact["error"], word
    item = result.to_dict()["impacts"]["f"]
    assert item["confirmation"] == "not_applied" and item["changed"] == []
    assert item["category"] == "observed" and "f" not in result.to_dict()["confirmed"]


# ---------------------------------------------------------------------------
# T21: an absent field is added and the replay confirms the population change
# ---------------------------------------------------------------------------
def test_add_field_adds_an_absent_field_and_the_replay_confirms(tmp_path: Path):
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", "status")
    before = fixture.digest(db)
    result = one(db, [add("status", "finished")])
    assert result.impacts["f"] == {"state": "replay_confirmed", "before": P1,
                                  "after": {IP: True, NUM: True}}
    item = result.to_dict()["impacts"]["f"]
    assert item["confirmation"] == "confirmed" and item["edit_basis"] == "added_value"
    assert item["changed"] == [{"population": NUM, "before": False, "after": True}]
    assert item["predicted"] == [] and item["category"] == "confirmed"
    assert result.to_dict()["confirmed"] == ["f"]
    assert result.to_dict()["counts"]["confirmed"] == {"as_predicted": 1, "no_change": 0, "undetermined": 0}
    assert fixture.digest(db) == before
    # replaying the same op again gives the same impact: each replay is rolled back
    assert one(db, [add("status", "finished")]).impacts == result.impacts
    # a value the requirement does not accept is still a valid field: added, nothing moves
    kept = one(db, [add("status", "arrived")])
    assert kept.impacts["f"]["state"] == "no_change"
    assert kept.to_dict()["impacts"]["f"]["confirmation"] == "not_confirmed_no_change"


def test_add_field_then_set_field_add_coding_and_delete_then_add_in_one_list(tmp_path: Path):
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", "status", "type")
    result = one(db, [
        add("status", "arrived"),
        {"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"},  # replace
        add("type", {"coding": [{"system": "http://sn", "code": "ov"}]}),  # CodeableConcept
    ])
    assert result.impacts["f"]["state"] == "replay_confirmed" and result.impacts["f"]["after"][NUM] is True
    assert result.to_dict()["impacts"]["f"]["edit_basis"] == "mixed"
    # delete_field then add_field on one path is allowed: the delete makes the field absent
    db = fixture.snapshot(tmp_path / "t.duckdb")
    result = one(db, [
        {"op": "delete_field", "resource": "Encounter/e1", "path": "status"}, add("status", "finished")])
    assert result.impacts["f"]["after"][NUM] is True


# ---------------------------------------------------------------------------
# T22: present (a JSON null included) -> refused
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("present", ["planned", None])
def test_add_field_is_refused_when_the_field_is_present(tmp_path: Path, present):
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", status=present)
    before = fixture.digest(db)
    refused(one(db, [add("status", "finished")]),
            "field 'status' is present on Encounter/e1; use set_field to replace it", "is present", "set_field")
    assert fixture.digest(db) == before


def test_add_field_twice_in_one_list_is_refused_not_duplicated(tmp_path: Path):
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", "status")
    refused(one(db, [add("status", "finished"), add("status", "finished")]),
            "field 'status' is present on Encounter/e1; use set_field to replace it")
    # on another resource in the same list it is fine
    db = without(without(fixture.snapshot(tmp_path / "t.duckdb"), "e1", "status"), "e3", "status")
    ok = one(db, [add("status", "finished"), add("status", "finished", "Encounter/e3")])
    assert ok.impacts["f"]["after"][NUM] is True


# ---------------------------------------------------------------------------
# T23: the value must be valid for the field's FHIR type
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path, value, expected", [
    ("status", 1, "expected a non-empty string"),
    ("status", True, "expected a non-empty string"),
    ("status", "", "expected a non-empty string"),
    ("class", {"system": "http://sn", "code": "AMB", "extra": 1},
     "a Coding takes code, system, display and version only, not 'extra'"),
    ("class", {"system": "http://sn"}, "expected a non-empty string code"),
    ("class", {"code": "AMB", "system": ""}, "expected a non-empty string for 'system'"),
    ("type", {"coding": []}, "expected a non-empty coding array"),
    ("type", {"coding": [{"code": "x"}], "note": "y"}, "a CodeableConcept takes coding and text only, not 'note'"),
    ("type", {"code": "x"}, "a CodeableConcept takes coding and text only, not 'code'"),
])
def test_add_field_is_refused_when_the_value_is_not_valid_for_the_field(tmp_path: Path, path, value, expected):
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", path)
    type_code = {"status": "code", "class": "Coding", "type": "CodeableConcept"}[path]
    got = {bool: "true", int: "a number", str: "a string"}.get(
        next((t for t in (bool, int, str) if isinstance(value, t)), dict), "an object")
    refused(one(db, [add(path, value)]),
            f"value is not valid for Encounter.{path} ({type_code}): {expected}, got {got}", "is not valid for")


def test_an_unsupported_or_unknown_field_type_is_refused_with_the_type_named(tmp_path: Path):
    db = fixture.snapshot(tmp_path / "s.duckdb")
    refused(one(db, [add("period", {"start": "2024-01-01"})]),
            "add_field does not support the type 'Period' of Encounter.period", "Period")
    refused(one(db, [add("subject", {"reference": "Patient/p1"})]),
            "add_field does not support the type 'Reference' of Encounter.subject", "Reference")
    # a choice path: the registry answers no type
    db = snapshot_with(tmp_path / "o.duckdb", [
        ("p1", "Patient", {"resourceType": "Patient", "id": "p1", "active": True}, "p1"),
        ("o1", "Observation", {"resourceType": "Observation", "id": "o1", "status": "final"}, "p1"),
    ])
    refused(one(db, [add("valueConcept", {"coding": [{"code": "x"}]}, "Observation/o1")]),
            "the type of Observation.valueConcept is unknown", "unknown")
    # a path inside a datatype the registry does not hold
    db = without(fixture.snapshot(tmp_path / "d.duckdb"), "e1", "type", type=[{}])
    refused(one(db, [add("type.0.text", "x")]),
            "the type of Encounter.type.text is unknown", "unknown")


def test_integer_decimal_and_temporal_values_are_checked_for_range_and_shape(tmp_path: Path):
    def observation(extra: dict, name: str = "o") -> Path:
        return snapshot_with(tmp_path / f"{name}.duckdb", [
            ("p1", "Patient", {"resourceType": "Patient", "id": "p1", "active": True}, "p1"),
            ("o1", "Observation", {"resourceType": "Observation", "id": "o1", "status": "final"} | extra, "p1"),
        ])
    cases = [
        ("valueInteger", True, "expected an integer"),
        ("valueInteger", 2 ** 31, "expected an integer in the integer range -2147483648 to 2147483647, got a number"),
        ("valueDecimal", float("inf"), "expected a finite number"),
        ("valueBoolean", 1, "expected a Boolean"),
        ("effectiveDate", "2024-01-01T00:00", "expected a date as YYYY, YYYY-MM or YYYY-MM-DD"),
        ("effectiveDate", "2024-02-30", "not a calendar date or time"),
        ("effectiveDateTime", "2024-13-01", "not a calendar date or time"),
        ("valueTime", "12:00", "expected a time as HH:mm:ss with optional fraction"),
    ]
    for index, (path, value, expected) in enumerate(cases):
        db = observation({}, name=f"case{index}")
        refused(one(db, [add(path, value, "Observation/o1")]), expected, path)
    # valid shapes are applied; none of them moves the Encounter-based population
    db = observation({}, name="valid")
    result = one(db, [
        add("valueInteger", 3, "Observation/o1"), add("valueDecimal", 2.5, "Observation/o1"),
        add("valueBoolean", False, "Observation/o1"), add("effectiveDate", "2024-02", "Observation/o1"),
        add("valueTime", "12:00:00.000", "Observation/o1"),
        add("effectiveDateTime", "2024-02-29T10:00+05:00", "Observation/o1"),
    ])
    assert result.impacts["f"]["state"] == "no_change", result.impacts["f"]


# ---------------------------------------------------------------------------
# T24: a parent is never created
# ---------------------------------------------------------------------------
def test_add_field_never_creates_a_parent(tmp_path: Path):
    db = fixture.snapshot(tmp_path / "s.duckdb")
    refused(one(db, [add("hospitalization.dischargeDisposition", {"coding": [{"code": "x"}]})]),
            "parent path 'hospitalization' is not present on Encounter/e1; add_field adds one absent "
            "field and never creates a parent", "never creates a parent")
    # a parent that exists is used
    db = fixture.snapshot(tmp_path / "h.duckdb")
    with duckdb.connect(str(db)) as con:
        con.execute("UPDATE resources SET resource = json_merge_patch(resource, "
                    "'{\"hospitalization\":{}}') WHERE id = 'e1'")
    result = one(db, [add("hospitalization.dischargeDisposition", {"coding": [{"code": "x"}]})])
    assert result.impacts["f"]["state"] == "no_change", result.impacts["f"]
    # a parent that is JSON null or a non-object names no field
    db = without(fixture.snapshot(tmp_path / "n.duckdb"), "e1", hospitalization=None)
    refused(one(db, [add("hospitalization.dischargeDisposition", {"coding": [{"code": "x"}]})]),
            "path 'hospitalization.dischargeDisposition' names a field inside a non-object")


def test_a_path_that_names_the_resource_or_ends_in_an_index_is_refused(tmp_path: Path):
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", "type")
    refused(one(db, [add("type.0", {"coding": [{"code": "ov"}]})]),
            "add_field names a field: path 'type.0' does not (it ends in an index)", "ends in an index")
    for bad in ({"op": "add_field", "resource": "Encounter/e1", "value": 1},
                {"op": "add_field", "resource": "Encounter/e1", "path": "status"},
                {"op": "add_field", "resource": "Encounter/e1", "path": "status", "value": 1, "coding": {}}):
        refused(one(db, [bad]), f"add_field takes exactly {sorted(replay._OP_KEYS['add_field'])}, got {sorted(bad)}")
    # a non-JSON value is refused at validation
    refused(one(db, [{"op": "add_field", "resource": "Encounter/e1", "path": "status", "value": {1, 2}}]),
            "add_field value is not JSON")


# ---------------------------------------------------------------------------
# T26: a repeated element stores a one-item array; the op never carries the array
# ---------------------------------------------------------------------------
def test_add_field_on_a_repeated_element_stores_a_one_item_array(tmp_path: Path, monkeypatch):
    written: list[tuple[str, str, dict]] = []
    original = replay._Session.write
    monkeypatch.setattr(replay._Session, "write",
                        lambda self, rid, kind, resource: (written.append((rid, kind, resource)),
                                                           original(self, rid, kind, resource)))
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", "type", status="finished")
    result = one(db, [add("type", {"coding": [{"system": "http://sn", "code": "ov"}]})])
    assert result.impacts["f"]["after"][NUM] is True  # the measure reads the added type
    ((rid, kind, resource),) = written
    assert (rid, kind) == ("e1", "Encounter")
    assert resource["type"] == [{"coding": [{"system": "http://sn", "code": "ov"}]}]  # an array of ONE
    # a single-valued element stores the value itself
    written.clear()
    without(fixture.snapshot(tmp_path / "u.duckdb"), "e1", "status")
    one(tmp_path / "u.duckdb", [add("status", "finished")])
    assert written[0][2]["status"] == "finished"
    # an array for a repeated element is refused: the op names ONE element value
    db = without(fixture.snapshot(tmp_path / "v.duckdb"), "e1", "type")
    refused(one(db, [add("type", [{"coding": [{"code": "ov"}]}])]),
            "value is not valid for Encounter.type (CodeableConcept): expected a CodeableConcept object, got an array")


def test_an_indexed_path_inside_one_repeated_item_is_resolved(tmp_path: Path):
    """``type.0.text`` names a field inside the one item of a repeated element:
    the item is found; its type is one the registry does not hold (inside a
    ``CodeableConcept``), so the value is refused for THAT reason, not for the
    path. A path through an array's missing item is refused as out of range."""
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", type=[{"userSelected": True}])
    refused(one(db, [add("type.0.text", "office")]),
            "the type of Encounter.type.text is unknown", "unknown")
    refused(one(db, [add("type.3.text", "office")]),
            "index 3 is outside the array at 'type.3'")


# ---------------------------------------------------------------------------
# T27 / T29: the existing rules hold for add_field
# ---------------------------------------------------------------------------
def test_add_field_still_refuses_an_absent_resource_and_another_patients_resource(tmp_path: Path):
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1", "status")
    refused(one(db, [add("status", "finished", "Encounter/zz")]), "Encounter/zz is not in the snapshot")
    refused(one(db, [add("status", "finished", "Encounter/e2")]),
            "Encounter/e2 belongs to patient 'p2', not to the finding's patient 'p1'", "belongs to patient")
    result = one(db, [add("status", "finished")], finding_id="g", patient="p9")
    assert result.impacts["g"]["state"] == "undetermined" and "no row in the baseline" in result.impacts["g"]["error"]


def test_add_field_keeps_identity_and_patient(tmp_path: Path):
    """The identity fields are not strings the tool can retype, and a reference
    to another patient's resource is a ``Reference``: neither is a value
    ``add_field`` accepts, so an edit can never move or retype the resource."""
    db = without(fixture.snapshot(tmp_path / "s.duckdb"), "e1",
                 subject={"reference": "Patient/p1"})
    refused(one(db, [add("serviceProvider", {"reference": "Organization/o1"})]),
            "add_field does not support the type 'Reference' of Encounter.serviceProvider")
    # the identity and the patient survive a valid add
    result = one(fixture.snapshot(tmp_path / "ok.duckdb"), [add("class", {"code": "AMB", "system": "http://sn"})])
    assert result.impacts["f"]["state"] == "no_change"


@pytest.mark.parametrize("path, value, expected", [
    ("status", "final ", "expected a code (no leading, trailing or doubled whitespace)"),
    ("status", " final", "expected a code (no leading, trailing or doubled whitespace)"),
    ("status", "final  amended", "expected a code"),
    ("status", "final amended", None),  # single spaces between words are a code
    ("status", "a|b", None),  # not a valueset separator here: lexically a code
    ("implicitRules", "not a uri", "expected a uri with no whitespace"),
    ("implicitRules", "http://x/y", None),
    # ``Encounter.id`` is answered `http://hl7.org/fhirpath/System.String` by the registry
    # and refused as an unsupported type before any lexical check (documented in AGENTS.md)
])
def test_the_lexical_shape_of_code_id_and_uri_fields_is_checked(tmp_path, path, value, expected):
    """FHIR4-191 review CR-11."""
    from fhir4ds.cql.translator.fhir_schema import FHIRSchemaRegistry
    from fhir4ds.workload.field_values import InvalidFieldValue, validate_field_value

    registry = FHIRSchemaRegistry()
    if expected is None:
        assert validate_field_value("Encounter", path, value, registry)
    else:
        with pytest.raises(InvalidFieldValue, match=re.escape(expected)):
            validate_field_value("Encounter", path, value, registry)
