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
