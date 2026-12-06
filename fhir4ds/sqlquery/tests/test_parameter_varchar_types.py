"""A declared parameter's VARCHAR-registry type must reach DuckDB (QA-07-001).

The ten VARCHAR-registry FHIR types — ``string, id, code, markdown, url, uri,
canonical, oid, uuid, base64Binary`` — are declared types like any other. Before
this file, ``_coerce`` ended in a bare ``return value`` for them, so the declared
type never reached the engine and three things went wrong at once:

* SILENT WRONG ROWS — a declared ``string`` bound to the integer ``5`` bound as
  INTEGER, so DuckDB coerced the COLUMN to INTEGER instead: a ``VARCHAR`` column
  holding ``{'5', '05'}`` answered TWO rows where the string bind answers one.
* SILENT DECLARED-TYPE DRIFT — ``SELECT typeof($p)`` reported INTEGER for a
  declared ``string``.
* A RAW ENGINE ERROR — a dict/date/bytes value raised DuckDB's
  ``ConversionException`` naming only the user's SQL body: not an ``SQLError``,
  and no parameter, declared type or Library in the message.
"""

from __future__ import annotations

import datetime

import pytest

from .. import SQLQueryRunner, SQLError, SQLQueryTypeError
from .builders import sqlquery_dict

VARCHAR_TYPES = [
    "string", "id", "code", "markdown", "url", "uri", "canonical", "oid",
    "uuid", "base64Binary",
]


def _runner(con):
    return SQLQueryRunner(connection=con, resolver=lambda c: None)


@pytest.mark.parametrize("fhir_type", VARCHAR_TYPES)
def test_declared_type_is_varchar_on_the_engine(duckdb_con, fhir_type):
    lib = sqlquery_dict(
        url=f"https://example.org/SQL/VarcharType{fhir_type}",
        sql="SELECT typeof($p) AS t",
        params=[{"name": "p", "type": fhir_type, "use": "in"}],
    )
    assert _runner(duckdb_con).execute(lib, parameters={"p": "abc"}) == [("VARCHAR",)]


def test_declared_string_value_still_binds(duckdb_con):
    duckdb_con.execute("CREATE TABLE codes (c VARCHAR)")
    duckdb_con.execute("INSERT INTO codes VALUES ('5'), ('05')")
    lib = sqlquery_dict(
        url="https://example.org/SQL/StringVsCodes",
        sql="SELECT c FROM codes WHERE c = $p",
        params=[{"name": "p", "type": "string", "use": "in"}],
    )
    assert _runner(duckdb_con).execute(lib, parameters={"p": "5"}) == [("5",)]


def test_declared_string_rejects_a_non_string_value(duckdb_con):
    # Pre-fix: 5 bound as INTEGER, the VARCHAR column was cast to INTEGER, and
    # '05' matched as well — two rows where one is right.
    duckdb_con.execute("CREATE TABLE codes (c VARCHAR)")
    duckdb_con.execute("INSERT INTO codes VALUES ('5'), ('05')")
    lib = sqlquery_dict(
        url="https://example.org/SQL/StringVsCodes",
        sql="SELECT c FROM codes WHERE c = $p",
        params=[{"name": "p", "type": "string", "use": "in"}],
    )
    with pytest.raises(SQLQueryTypeError) as excinfo:
        _runner(duckdb_con).execute(lib, parameters={"p": 5})
    message = str(excinfo.value)
    # A catchable SQLError that names the parameter, its declared type, the
    # value's kind and the Library.
    assert isinstance(excinfo.value, SQLError)
    assert "Parameter 'p' declared 'string'" in message
    assert "got int=5" in message
    assert "https://example.org/SQL/StringVsCodes" in message


@pytest.mark.parametrize(
    "value", [{"a": 1}, datetime.date(2020, 1, 1), True, 5.5, ["x"]]
)
def test_declared_string_rejects_every_non_string_kind(duckdb_con, value):
    # Pre-fix these reached DuckDB as STRUCT/DATE/BOOLEAN/DOUBLE/LIST and the
    # comparison raised a raw ConversionException.
    lib = sqlquery_dict(
        url="https://example.org/SQL/StringKind",
        sql="SELECT $p AS v",
        params=[{"name": "p", "type": "string", "use": "in"}],
    )
    with pytest.raises(SQLQueryTypeError, match="declared 'string'"):
        _runner(duckdb_con).execute(lib, parameters={"p": value})


def test_base64binary_binds_its_base64_text(duckdb_con):
    # base64Binary crosses the seam as the base64 TEXT (it is a JSON string in
    # FHIR and the registry type is VARCHAR). ``bytes`` is a Python transport
    # detail, not a FHIR value, so it is refused rather than silently decoded.
    lib = sqlquery_dict(
        url="https://example.org/SQL/B64",
        sql="SELECT $p AS v",
        params=[{"name": "p", "type": "base64Binary", "use": "in"}],
    )
    runner = _runner(duckdb_con)
    assert runner.execute(lib, parameters={"p": "aGVsbG8="}) == [("aGVsbG8=",)]
    with pytest.raises(SQLQueryTypeError, match="declared 'base64Binary'"):
        runner.execute(lib, parameters={"p": b"hello"})
