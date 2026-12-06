"""A declared ``decimal`` parameter must bind EXACTLY (QA-09-003).

FHIR ``decimal`` is an exact base-10 value (18 digits of precision), but the
registry mapped it to DuckDB ``DOUBLE`` and ``_coerce`` converted a Python
``Decimal`` with ``float()``. Binary64 carries 15-16 significant digits, so the
bind silently lost digit 17:

* ``Decimal('9007199254740993')`` (2**53 + 1) matched a row holding
  ``9007199254740992`` — a value that is NOT in the table;
* two rows holding ``123456789012345678.1`` and ``...2`` were BOTH matched by
  either value (two rows where one is right).

No error, no warning, lint clean: a wrong row set that looks like a real answer.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from .. import SQLQueryRunner, SQLQueryTypeError
from .builders import sqlquery_dict


def _runner(con):
    return SQLQueryRunner(connection=con, resolver=lambda c: None)


def _decimal_query(con, *, url: str, sql: str):
    return sqlquery_dict(
        url=url,
        sql=sql,
        params=[{"name": "p", "type": "decimal", "use": "in"}],
    )


def test_above_2_pow_53_matches_only_its_own_row(duckdb_con):
    duckdb_con.execute("CREATE TABLE d (v DECIMAL(38,8))")
    duckdb_con.execute(
        "INSERT INTO d VALUES (9007199254740992), (9007199254740993)"
    )
    lib = _decimal_query(
        duckdb_con, url="https://example.org/SQL/ExactDecimal",
        sql="SELECT count(*) FROM d WHERE v = $p",
    )
    rows = _runner(duckdb_con).execute(
        lib, parameters={"p": Decimal("9007199254740993")}
    )
    # Pre-fix: (1,) for a table WITHOUT that value (the ...992 row matched).
    assert rows == [(1,)]


def test_17_significant_digits_do_not_collide(duckdb_con):
    duckdb_con.execute("CREATE TABLE d (v DECIMAL(38,8))")
    duckdb_con.execute(
        "INSERT INTO d VALUES (123456789012345678.1), (123456789012345678.2)"
    )
    lib = _decimal_query(
        duckdb_con, url="https://example.org/SQL/ExactDecimal17",
        sql="SELECT v FROM d WHERE v = $p",
    )
    rows = _runner(duckdb_con).execute(
        lib, parameters={"p": Decimal("123456789012345678.2")}
    )
    # Pre-fix both rows matched (binary64 cannot separate them).
    assert rows == [(Decimal("123456789012345678.20"),)]


def test_declared_type_is_decimal_on_the_engine(duckdb_con):
    lib = _decimal_query(
        duckdb_con, url="https://example.org/SQL/DecimalTypeof",
        sql="SELECT typeof($p) AS t",
    )
    rows = _runner(duckdb_con).execute(lib, parameters={"p": Decimal("1.5")})
    assert rows[0][0].startswith("DECIMAL")


def test_integer_value_binds_exactly_as_decimal(duckdb_con):
    lib = _decimal_query(
        duckdb_con, url="https://example.org/SQL/DecimalFromInt",
        sql="SELECT $p AS v",
    )
    rows = _runner(duckdb_con).execute(lib, parameters={"p": 9007199254740993})
    assert rows == [(Decimal("9007199254740993"),)]


def test_unrepresentable_decimal_is_a_typed_error(duckdb_con):
    # DECIMAL(38,8) holds 30 integer digits; beyond that the value cannot be
    # represented and must be refused (never rounded, never silently dropped).
    lib = _decimal_query(
        duckdb_con, url="https://example.org/SQL/DecimalHuge",
        sql="SELECT $p AS v",
    )
    with pytest.raises(SQLQueryTypeError, match="declared 'decimal'"):
        _runner(duckdb_con).execute(lib, parameters={"p": Decimal("1" + "0" * 40)})


def test_non_finite_decimal_still_refused(duckdb_con):
    lib = _decimal_query(
        duckdb_con, url="https://example.org/SQL/DecimalNaN",
        sql="SELECT $p AS v",
    )
    with pytest.raises(SQLQueryTypeError, match="non-finite"):
        _runner(duckdb_con).execute(lib, parameters={"p": Decimal("NaN")})
