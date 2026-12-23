"""Python-fallback vs native parity for non-Quantity JSON reaching the
quantity UDFs (FHIR4-168).

CMS832 raises ``TypeError: unhashable type: 'dict'`` on the fallback engine:
``CQLListElementEqual`` routes two JSON objects that merely CONTAIN the text
``"value"`` and ``"unit"`` through ``quantityCompare`` — two Observation
resources whose ``valueQuantity`` carries those keys. The Observation's own
``code`` is a CodeableConcept (a JSON object), so ``_parse_quantity`` put a
dict in the ``code`` slot and ``_compare_cql_duration_quantities`` hashed it.
The native ``parse_quantity_json`` only accepts a STRING ``code``/``unit``.
"""

from __future__ import annotations

import json

import duckdb
import pytest

import fhir4ds
from fhir4ds.cql.duckdb import register
from fhir4ds.cql.duckdb.extension import _register_python_supplements
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator

OBSERVATION = {
    "resourceType": "Observation",
    "id": "obs-1",
    "status": "final",
    "code": {"coding": [{"system": "http://loinc.org", "code": "2160-0"}]},
    "valueQuantity": {"value": 1.5, "unit": "mg/dL", "system": "http://unitsofmeasure.org"},
}
# An object whose `unit` is structured and `value` is numeric: native reads no
# unit at all ("" -> "1").
STRUCTURED_UNIT = {"value": 3.0, "unit": {"code": "mg"}, "code": {"code": "mg"}}


def _fallback_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    return con


def _native_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
    assert fhir4ds.register(con).get("cql_cpp") is True
    register(con, include_fhirpath=True)
    return con


@pytest.fixture(params=["fallback", "native"])
def con(request: pytest.FixtureRequest) -> duckdb.DuckDBPyConnection:
    factory = _fallback_connection if request.param == "fallback" else _native_connection
    connection = factory()
    try:
        yield connection
    finally:
        connection.close()


def _compare(connection, left, right, op, fn="quantityCompare") -> object:
    row = connection.execute(
        f"SELECT {fn}(CAST(? AS VARCHAR), CAST(? AS VARCHAR), ?)",
        [json.dumps(left), json.dumps(right), op],
    ).fetchone()
    return row[0]


@pytest.mark.parametrize(
    ("left", "right", "op"),
    [
        # CMS832: two Observation resources compared as "quantities".
        (OBSERVATION, OBSERVATION, "=="),
        (OBSERVATION, {"value": 1.5, "unit": "mg/dL"}, ">"),
        # Structured code/unit: native reads the unit as "" (dimensionless 1).
        (STRUCTURED_UNIT, {"value": 3.0, "unit": "1"}, "=="),
        (STRUCTURED_UNIT, {"value": 4.0, "unit": "mg"}, "<"),
        # A non-string code falls back to a string unit, as in native.
        ({"value": 2.0, "code": {"code": "mg"}, "unit": "mg"}, {"value": 2000.0, "unit": "mg"}, "=="),
    ],
)
def test_quantity_compare_agrees_with_native_for_non_quantity_json(con, left, right, op):
    assert _compare(con, left, right, op) == _compare(_native_connection(), left, right, op)


def test_list_element_equal_agrees_with_native_for_two_observations(con):
    text = json.dumps(OBSERVATION)
    row = con.execute(
        "SELECT CQLListElementEqual(CAST(? AS VARCHAR), CAST(? AS VARCHAR))", [text, text]
    ).fetchone()
    native = _native_connection().execute(
        "SELECT CQLListElementEqual(CAST(? AS VARCHAR), CAST(? AS VARCHAR))", [text, text]
    ).fetchone()
    assert row[0] == native[0]


LIBRARY = """
library F168 version '1.0.0'
using FHIR version '4.0.1'
include FHIRHelpers version '4.0.1'
context Patient
define Obs: [Observation] O where O.status = 'final' return O
define DistinctObs: distinct Obs
define "Distinct Observation Count": Count(DistinctObs)
"""


def _load_patient(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute(
        "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    connection.execute(
        "INSERT INTO resources VALUES (?, ?, ?, ?)",
        ["p-1", "Patient", json.dumps({"resourceType": "Patient", "id": "p-1"}), "p-1"],
    )
    for obs_id in ("obs-1", "obs-2"):
        resource = dict(OBSERVATION, id=obs_id)
        connection.execute(
            "INSERT INTO resources VALUES (?, ?, ?, ?)",
            [obs_id, "Observation", json.dumps(resource), "p-1"],
        )


@pytest.mark.parametrize("fallback", [True, False])
def test_distinct_over_observation_resources_end_to_end(fallback: bool) -> None:
    connection = _fallback_connection() if fallback else _native_connection()
    try:
        _load_patient(connection)
        translator = CQLToSQLTranslator(connection=connection)
        library = parse_cql(LIBRARY)
        translator.prepare_population_metadata(library)
        sql = translator.translate_library_to_population_sql(
            library=library,
            output_columns={"Distinct Observation Count": "Distinct Observation Count"},
            parameters={"Measurement Period": ("2026-01-01", "2026-12-31")},
        )
        rows = connection.execute(sql).fetchall()
    finally:
        connection.close()
    assert rows == [("p-1", 2)]


# ---------------------------------------------------------------------------
# CMS145: a table unit that starts with a separator ('/min', heart rate)
# ---------------------------------------------------------------------------
#
# `HeartRateExam.value < 50 '/min'` lowers to
# `quantity_compare(parse_quantity(value), parse_quantity(literal), '<')`.
# Both units are identical and '/min' is in the UCUM conversion table, so the
# comparison is by value (CQL 1.5 §Equal: null only for INVALID units). The
# fallback's same-code validity guard split '/min' at the '/' and rejected
# the empty leading component; native checks whole-unit table membership
# first. Result: the fallback answered null, native answered TRUE.

HEART_RATE = {"value": 40.0, "unit": "/min", "system": "http://unitsofmeasure.org", "code": "/min"}
FIFTY_PER_MIN = {"value": 50, "unit": "/min", "system": "http://unitsofmeasure.org"}


@pytest.mark.parametrize(
    ("left", "right", "op", "fn"),
    [
        (HEART_RATE, FIFTY_PER_MIN, "<", "quantity_compare"),
        (HEART_RATE, FIFTY_PER_MIN, "<", "quantityCompare"),
        (FIFTY_PER_MIN, HEART_RATE, ">", "quantity_compare"),
        ({"value": 40, "unit": "/h"}, {"value": 50, "unit": "/h"}, "<", "quantity_compare"),
        # Unknown units stay null on both engines.
        ({"value": 40, "unit": "xyz"}, {"value": 50, "unit": "xyz"}, "<", "quantity_compare"),
        ({"value": 40, "unit": "M"}, {"value": 50, "unit": "M"}, "<", "quantity_compare"),
        ({"value": 40, "unit": "/s"}, {"value": 50, "unit": "/s"}, "<", "quantity_compare"),
        ({"value": 40, "unit": "mg/dL"}, {"value": 50, "unit": "mg/dL"}, "<", "quantity_compare"),
        # UCUM year/month: not definite durations; ordering is null on both
        # engines (the fallback used to raise KeyError).
        ({"value": 40, "unit": "a"}, {"value": 50, "unit": "a"}, "<", "quantity_compare"),
        ({"value": 1, "unit": "mo"}, {"value": 29, "unit": "d"}, ">", "quantity_compare"),
        # Quoted UCUM spellings the conversion table lists as own entries.
        ({"value": 40, "unit": "'ms'"}, {"value": 50, "unit": "'ms'"}, "<", "quantity_compare"),
        ({"value": 40, "unit": "'mg'"}, {"value": 50, "unit": "'mg'"}, "<", "quantity_compare"),
    ],
)
def test_same_code_unit_validity_agrees_with_native(left, right, op, fn):
    sql = (
        f"SELECT {fn}(parse_quantity(CAST(? AS VARCHAR)), parse_quantity(CAST(? AS VARCHAR)), ?)"
    )
    args = [json.dumps(left), json.dumps(right), op]
    fallback = _fallback_connection()
    try:
        native = _native_connection()
        try:
            expected = native.execute(sql, args).fetchone()[0]
        finally:
            native.close()
        actual = fallback.execute(sql, args).fetchone()[0]
    finally:
        fallback.close()
    assert actual == expected


def _native_table_units() -> list[str]:
    import re

    from .wasm_runtime_helpers import repo_root

    header = (repo_root() / "extensions" / "cql" / "src" / "include" / "shared" / "ucum_units.hpp").read_text()
    units = re.findall(r'^\s*\{"([^"]+)",\s*\{', header, re.M)
    assert len(units) > 50, "the shared UCUM table was not read"
    return units


def test_every_table_unit_is_comparable_by_value_on_both_engines() -> None:
    """A same-unit comparison of a conversion-table unit is by value (CQL 1.5
    §Equal: null only for an INVALID unit), whatever separators it contains."""
    fallback = _fallback_connection()
    native = _native_connection()
    sql = "SELECT quantity_compare(parse_quantity(?), parse_quantity(?), '<')"
    try:
        for unit in _native_table_units():
            low = json.dumps({"value": 40.0, "unit": unit})
            high = json.dumps({"value": 50.0, "unit": unit})
            assert fallback.execute(sql, [low, high]).fetchone()[0] == native.execute(sql, [low, high]).fetchone()[0], unit
    finally:
        fallback.close()
        native.close()


# ---------------------------------------------------------------------------
# Step 4 search: an unhashable FHIR array element put into a set
# ---------------------------------------------------------------------------
#
# `claim_principal_diagnosis` / `claim_principal_procedure` collect a Claim
# item's `diagnosisSequence` / `procedureSequence` into a set. FHIR types
# them as positiveInt, but malformed data can carry an object there; the
# fallback raised `TypeError: unhashable type: 'dict'`, native answers NULL.

PRINCIPAL_DIAGNOSIS_TYPE = "http://terminology.hl7.org/CodeSystem/ex-diagnosistype"
PRINCIPAL_PROCEDURE_TYPE = "http://terminology.hl7.org/CodeSystem/ex-procedure-type"


def _claim(item_sequences: object, diagnosis_sequence: object = 1) -> dict:
    return {
        "resourceType": "Claim",
        "id": "claim-1",
        "item": [{"encounter": [{"reference": "Encounter/e1"}], "diagnosisSequence": item_sequences,
                  "procedureSequence": item_sequences}],
        "diagnosis": [{"sequence": diagnosis_sequence,
                       "type": [{"coding": [{"system": PRINCIPAL_DIAGNOSIS_TYPE, "code": "principal"}]}],
                       "diagnosisReference": [{"reference": "Condition/d1"}]}],
        "procedure": [{"sequence": diagnosis_sequence,
                       "type": [{"coding": [{"system": PRINCIPAL_PROCEDURE_TYPE, "code": "primary"}]}],
                       "procedureReference": [{"reference": "Procedure/p1"}]}],
    }


@pytest.mark.parametrize(
    ("item_sequences", "diagnosis_sequence"),
    [
        ([{"value": 1}], 1),  # object where a positiveInt belongs
        ([1], {"value": 1}),
        ([[1]], 1),
        (1, 1),  # not an array at all
        ([1], 1),  # well-formed control: the principal entry is returned
    ],
)
def test_claim_principal_lookups_agree_with_native_on_malformed_sequences(
    item_sequences: object, diagnosis_sequence: object
) -> None:
    text = json.dumps(_claim(item_sequences, diagnosis_sequence))
    fallback = _fallback_connection()
    native = _native_connection()
    try:
        results = []
        for connection in (fallback, native):
            row = connection.execute(
                "SELECT claim_principal_diagnosis(CAST(? AS VARCHAR), CAST(? AS VARCHAR)), "
                "claim_principal_procedure(CAST(? AS VARCHAR), CAST(? AS VARCHAR))",
                [text, "e1", text, "e1"],
            ).fetchone()
            results.append(row)
        assert results[0] == results[1]
    finally:
        fallback.close()
        native.close()
