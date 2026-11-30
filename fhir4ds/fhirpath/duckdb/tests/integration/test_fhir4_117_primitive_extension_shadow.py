"""FHIR4-117: a primitive element with `_field` metadata and no value IS an element.

FHIR splits a primitive element into the value key (`birthDate`) and its
metadata companion (`_birthDate`, carrying `id`/`extension`). A primitive that
carries an extension but no scalar value is therefore still an element of the
resource: it counts, it exists, and its extensions navigate — while it has no
value of its own (`hasValue()` false, `toString()` empty) and contributes
nothing to the FINAL result collection.

The Python fallback has done this since SOF-VD-07 EXPLORER, where the fix was a
PROVENANCE flag (`ResourceNode._is_shadow_extension`, set at synthesis, tested
by the top-level filters) rather than a shape test. Native dropped the node
entirely; it now synthesizes it from the `_field` metadata and marks it with the
same provenance (`FPValue::is_shadow_extension`) so nothing anywhere has to
guess from the JSON's shape — a genuine element whose only member happens to be
`extension` is a VALUE, not a shadow.
"""

from __future__ import annotations

import json

import duckdb
import pytest

from fhir4ds.fhirpath.duckdb import register_fhirpath

EXT = lambda url: [{"url": url, "valueString": "v"}]  # noqa: E731


def _connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    register_fhirpath(con)
    return con


def _python_fallback_connection(monkeypatch: pytest.MonkeyPatch) -> duckdb.DuckDBPyConnection:
    monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is False
    return con


def _value(con: duckdb.DuckDBPyConnection, resource: dict, expression: str):
    return con.execute(
        "SELECT fhirpath(?::JSON, ?)", [json.dumps(resource), expression]
    ).fetchone()[0]


def _json_value(con: duckdb.DuckDBPyConnection, resource: dict, expression: str):
    return con.execute(
        "SELECT fhirpath_json(?::JSON, ?)", [json.dumps(resource), expression]
    ).fetchone()[0]


SHADOW_ONLY_PATIENT = {
    "resourceType": "Patient",
    "id": "p1",
    "_birthDate": {"extension": EXT("http://ex/x")},
}

# Every element slot the metadata declares, in slot order.
CASES = [
    # (resource, expression, expected `fhirpath` value, expected `fhirpath_json`)
    # ---- a shadow-only element EXISTS but has no value of its own
    (SHADOW_ONLY_PATIENT, "birthDate.count()", ["1"], "[1]"),
    (SHADOW_ONLY_PATIENT, "birthDate.exists()", ["true"], "[true]"),
    (SHADOW_ONLY_PATIENT, "birthDate.empty()", ["false"], "[false]"),
    (SHADOW_ONLY_PATIENT, "birthDate.hasValue()", ["false"], "[false]"),
    (SHADOW_ONLY_PATIENT, "birthDate.toString()", [], None),
    (SHADOW_ONLY_PATIENT, "select(birthDate).count()", ["1"], "[1]"),
    (SHADOW_ONLY_PATIENT, "birthDate.distinct().count()", ["1"], "[1]"),
    (SHADOW_ONLY_PATIENT, "birthDate = ''", ["false"], "[false]"),
    # ---- its metadata navigates
    (SHADOW_ONLY_PATIENT, "birthDate.extension.url", ["http://ex/x"], '["http://ex/x"]'),
    (SHADOW_ONLY_PATIENT, "birthDate.extension.valueString", ["v"], '["v"]'),
    (SHADOW_ONLY_PATIENT, "birthDate.extension.exists()", ["true"], "[true]"),
    (SHADOW_ONLY_PATIENT, "birthDate.children().count()", ["1"], "[1]"),
    (SHADOW_ONLY_PATIENT, "birthDate.type().name", ["date"], '["date"]'),
    (SHADOW_ONLY_PATIENT, "birthDate is FHIR.date", ["true"], "[true]"),
    # ---- the raw element itself contributes no value to the result
    (SHADOW_ONLY_PATIENT, "birthDate", [], None),
    # ---- and the companion key still navigates on its own
    (SHADOW_ONLY_PATIENT, "_birthDate.extension.url", ["http://ex/x"], '["http://ex/x"]'),
    # ---- explicit JSON null where the value would be is the same element
    (
        {
            "resourceType": "Patient",
            "id": "p2",
            "birthDate": None,
            "_birthDate": {"extension": EXT("http://null")},
        },
        "birthDate.extension.url",
        ["http://null"],
        '["http://null"]',
    ),
    (
        {
            "resourceType": "Patient",
            "id": "p2",
            "birthDate": None,
            "_birthDate": {"extension": EXT("http://null")},
        },
        "birthDate.count()",
        ["1"],
        "[1]",
    ),
    # ---- an array slot with metadata but no value is an element of its own
    (
        {
            "resourceType": "Patient",
            "id": "p3",
            "name": [{"_given": [{"extension": EXT("http://e")}]}],
        },
        "name.given.count()",
        ["1"],
        "[1]",
    ),
    (
        {
            "resourceType": "Patient",
            "id": "p3",
            "name": [{"_given": [{"extension": EXT("http://e")}]}],
        },
        "name.given.extension.url",
        ["http://e"],
        '["http://e"]',
    ),
    # ---- `_field` may be longer than the value array: the extra slot is an element
    (
        {
            "resourceType": "Patient",
            "id": "p4",
            "name": [{"given": ["A"], "_given": [None, {"extension": EXT("http://trail")}]}],
        },
        "name.given.count()",
        ["2"],
        "[2]",
    ),
    (
        {
            "resourceType": "Patient",
            "id": "p4",
            "name": [{"given": ["A"], "_given": [None, {"extension": EXT("http://trail")}]}],
        },
        "name.given.extension.url",
        ["http://trail"],
        '["http://trail"]',
    ),
    # ---- a choice arm with metadata but no value behaves the same way
    (
        {"resourceType": "Observation", "id": "o1", "status": "final",
         "_valueString": {"extension": EXT("http://choice")}},
        "value.count()",
        ["1"],
        "[1]",
    ),
    (
        {"resourceType": "Observation", "id": "o1", "status": "final",
         "_valueString": {"extension": EXT("http://choice")}},
        "value.extension.url",
        ["http://choice"],
        '["http://choice"]',
    ),
]

# Controls that must not move: a value-carrying primitive keeps its value, and a
# genuine element whose only member is `extension` stays a value (this is the
# shape test the fix must never make).
CONTROLS = [
    (
        {"resourceType": "Patient", "id": "c1", "birthDate": "1974-12-25",
         "_birthDate": {"extension": EXT("http://c1")}},
        "birthDate",
        ["1974-12-25"],
    ),
    (
        {"resourceType": "Patient", "id": "c1", "birthDate": "1974-12-25",
         "_birthDate": {"extension": EXT("http://c1")}},
        "birthDate.extension.url",
        ["http://c1"],
    ),
    (
        {"resourceType": "Patient", "id": "c2", "extension": EXT("http://c2")},
        "extension.count()",
        ["1"],
    ),
    (
        {"resourceType": "Patient", "id": "c3",
         "name": [{"given": ["A", "B"], "_given": [{"extension": EXT("http://c3")}, None]}]},
        "name.given.count()",
        ["2"],
    ),
    (
        {"resourceType": "Patient", "id": "c3",
         "name": [{"given": ["A", "B"], "_given": [{"extension": EXT("http://c3")}, None]}]},
        "name.given.extension.url",
        ["http://c3"],
    ),
    (
        {"resourceType": "Observation", "id": "c4", "status": "final",
         "valueQuantity": {"value": 5, "unit": "mg"}},
        "value.value",
        ["5"],
    ),
]


@pytest.mark.parametrize("resource,expression,expected,expected_json", CASES)
def test_extension_only_primitive_is_an_element_in_both_engines(
    monkeypatch: pytest.MonkeyPatch,
    resource: dict,
    expression: str,
    expected: list[str],
    expected_json: str | None,
) -> None:
    native = _connection()
    fallback = _python_fallback_connection(monkeypatch)
    try:
        native_value = _value(native, resource, expression)
        fallback_value = _value(fallback, resource, expression)
        assert native_value == expected, f"native {expression!r}: {native_value!r}"
        assert fallback_value == expected, f"fallback {expression!r}: {fallback_value!r}"
        native_json = _json_value(native, resource, expression)
        fallback_json = _json_value(fallback, resource, expression)
        assert native_json == expected_json, f"native json {expression!r}: {native_json!r}"
        assert fallback_json == expected_json, (
            f"fallback json {expression!r}: {fallback_json!r}"
        )
    finally:
        native.close()
        fallback.close()


@pytest.mark.parametrize("resource,expression,expected", CONTROLS)
def test_value_carrying_primitives_are_unchanged(
    monkeypatch: pytest.MonkeyPatch, resource: dict, expression: str, expected: list[str]
) -> None:
    native = _connection()
    fallback = _python_fallback_connection(monkeypatch)
    try:
        assert _value(native, resource, expression) == expected, expression
        assert _value(fallback, resource, expression) == expected, expression
    finally:
        native.close()
        fallback.close()


def test_shadow_element_survives_a_filter_and_still_reports_no_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provenance flag travels with the item through collection operators.

    `where()` must keep the element (it exists), and the value-less rule must
    still hold afterwards — a shape test could not tell this item from a real
    object, so this is the flag doing the work.
    """
    resource = dict(SHADOW_ONLY_PATIENT)
    native = _connection()
    fallback = _python_fallback_connection(monkeypatch)
    try:
        for expression, expected in [
            ("birthDate.where(true).count()", ["1"]),
            ("birthDate.where($this.hasValue()).count()", ["0"]),
            ("birthDate.combine({}).count()", ["1"]),
            ("birthDate.combine(birthDate).count()", ["2"]),
            ("birthDate.first().hasValue()", ["false"]),
        ]:
            assert _value(native, resource, expression) == expected, expression
            assert _value(fallback, resource, expression) == expected, expression
    finally:
        native.close()
        fallback.close()
