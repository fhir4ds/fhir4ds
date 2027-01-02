"""The list-of-intervals ``expand`` overloads hand a list consumer a CONSTANT
``from_json`` structure (CMS871, v0.0.33 final sweep).

``expand({Interval[low, high]})`` returns ``List<Interval<T>>`` (CQL 1.5 §9.10
"returns the set of intervals of size per"): the JSON array's elements are
INTERVALS' text. When the high bound is only known at run time
(``Interval[1, duration in days between start of E.period and end of
E.period]``, CMS871 ``Days in Hospitalization``) the expansion goes through
the engines' ``expand1`` (REV2B-001), and the list consumer that parses the
JSON array back had no static element type: it sniffed the first element with
a ``CASE`` over ``json_type``, which is not a constant once the call depends
on a row. DuckDB refused the whole statement at bind time:

    Binder Error: JSON structure must be a constant!

(dev lowered the same interval to a typed ``generate_series`` and never
parsed JSON). Two translator defects, both fixed:

* ``_coerce_json_list_source``: the list-of-intervals overloads
  (``expand`` / ``expand1``, like ``collapse_intervals``) always yield
  intervals, so their structure is the constant ``["VARCHAR"]``; only
  ``expand_points`` / ``expand_points1`` are point lists.
* ``_expand_without_per_lowering``: an Integer interval with ONE static and
  one run-time bound is an Integer interval (the bound's type is its static
  numeric type or, failing that, the type the type map infers); it took the
  untyped general path.
"""

from __future__ import annotations

import json
import re

import duckdb
import pytest

from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)

#: The run-time sniff that must not reach a list-of-intervals expansion.
_SNIFF = re.compile(r"json_type\(json_extract\((expand|expand1)\(")

_LIBRARY = """library SweepExpand
using FHIR version '4.0.1'
context Patient

define "Encs": [Encounter]
define "DayNumbers": flatten("Encs" E
  return expand({Interval[1, Coalesce(ToInteger(Substring(First(E.id), 1, 5)), 3)]}) N return ToString(start of N))
define "HasTwo": '2' in "DayNumbers"
define "HasFour": '4' in "DayNumbers"
"""

_ENCOUNTERS = [
    # `start of` an Integer interval travels as the bound TEXT ('1'), on dev
    # too (a separate, pre-existing gap); ToString keeps the pin on the
    # expansion and its membership, not on that transport. The run-time bound
    # reads the id: Substring is 0-based, ToInteger('2') = 2 -> [1, 2]
    {"resourceType": "Encounter", "id": "e2", "status": "finished",
     "subject": {"reference": "Patient/p1"}},
    # ToInteger('6') = 6 -> [1 .. 6]
    {"resourceType": "Encounter", "id": "e6", "status": "finished",
     "subject": {"reference": "Patient/p2"}},
]

_COLUMNS = {"HasTwo": "HasTwo", "HasFour": "HasFour"}


def _translate(cql_text: str, con) -> str:
    library = parse_cql(cql_text)
    translator = CQLToSQLTranslator(connection=con)
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library, output_columns=_COLUMNS,
    )


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
        "resource JSON, patient_ref VARCHAR)"
    )
    for pid in ("p1", "p2"):
        con.execute(
            "INSERT INTO resources VALUES (?, 'Patient', ?::JSON, ?)",
            [pid, json.dumps({"resourceType": "Patient", "id": pid}), pid],
        )
    for r in _ENCOUNTERS:
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [r["id"], r["resourceType"], json.dumps(r),
             r["subject"]["reference"].split("/")[-1]],
        )


def test_the_list_of_intervals_expand_parses_with_a_constant_structure(connection):
    """Root level: no run-time element-type sniff around ``expand`` / ``expand1``."""
    sql = _translate(_LIBRARY, connection)
    assert "expand1(" in sql, sql
    assert "generate_series" not in sql, sql
    assert not _SNIFF.search(sql), sql
    assert re.search(r"from_json\(expand1\(.{0,2000}?\), '\[\"VARCHAR\"\]'\)", sql,
                     re.S), sql


def test_a_mixed_static_and_run_time_integer_bound_is_the_bounded_expand(connection):
    """`Interval[1, <run-time Integer>]` is an Integer interval (REV2B-001 path)."""
    sql = _translate(_LIBRARY, connection)
    # The engine-default lowering writes the bounds through `intervalFromBounds`
    # inside a one-element `list_value`; the general path wrote a bare array.
    # through the inverted-bounds CASE (see the inverted test below)
    assert re.search(r"expand1\(list_value\(CASE WHEN TRY_CAST\(1 AS DOUBLE\) <= TRY_CAST\(.{0,400}?"
                     r"THEN intervalFromBounds\(", sql, re.S), sql


@pytest.mark.parametrize(
    ("definition", "expected"),
    [("HasTwo", {("p1", True), ("p2", True)}),
     ("HasFour", {("p1", False), ("p2", True)})],
    ids=["two", "four"],
)
def test_membership_over_a_run_time_expansion_answers_by_value(connection, definition, expected):
    _load(connection)
    sql = _translate(_LIBRARY, connection)
    rows = connection.execute(sql).df()
    got = {(row["patient_id"], bool(row[definition])) for _, row in rows.iterrows()}
    assert got == expected


def test_the_python_engine_refuses_a_run_time_expansion_past_the_cap(connection):
    """The bounded engine still owns the cap for a run-time width."""
    library = _LIBRARY.replace(
        'Interval[1, Coalesce(ToInteger(Substring(First(E.id), 1, 5)), 3)]', 'Interval[1, Coalesce(ToInteger(Substring(First(E.id), 1, 5)), 3) + 20000000]',
    )
    sql = _translate(library, connection)
    _load(connection)
    with pytest.raises(duckdb.Error, match="more than 10000 points"):
        connection.execute(sql).fetchall()


def test_a_run_time_inverted_integer_interval_contributes_nothing(connection):
    """`Interval[1, 0]` is a null interval: `expand` answers `[]`, never the
    engine's `intervalFromBounds` refusal (CMS871: duration 0 for a same-day
    stay). A null BOUND is untouched (the half-open interval reaches the engine)."""
    library = parse_cql(_LIBRARY.split("define \"Encs\"")[0]
                        + "define Zero: ToInteger('0')\n"
                        + "define X: expand({Interval[1, Zero]})\n")
    translator = CQLToSQLTranslator(connection=connection)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={"X": "X"},
    )
    assert "CASE WHEN TRY_CAST(1 AS DOUBLE) <= TRY_CAST" in sql, sql
    connection.execute("CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)")
    connection.execute("INSERT INTO resources VALUES ('p', 'Patient', '{\"resourceType\":\"Patient\",\"id\":\"p\"}'::JSON, 'p')")
    row = connection.execute(sql).fetchone()
    assert json.loads(row[-1]) == [], row
