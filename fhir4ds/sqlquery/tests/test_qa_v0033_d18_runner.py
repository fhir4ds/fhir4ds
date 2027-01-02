"""v0.0.33 Domain 18 runner findings: the ``:Name`` placeholder case (QA-D18-001) and a
by-NAME join target declared after its consumer (QA-D18-002).

DuckDB binds named-parameter tokens case-insensitively; ADR 0008 promises "both
declaration orders answer identical rows" for a join target.
"""

from __future__ import annotations

import json

import duckdb
import pytest

from fhir4ds.sqlquery import SQLQueryRunner, plan_sqlquery, plan_sqlquery_parts
from fhir4ds.sqlquery.errors import SQLError

from .builders import sqlquery_dict
from .test_view_target_join_names import PATIENT_ROWS, _genders_view

# --- QA-D18-001 ---


@pytest.mark.parametrize("placeholder", [":Age", ":AGE", ":age", "$AGE", "$age"])
def test_a_placeholder_in_another_case_is_the_declared_parameter(duckdb_con, placeholder):
    library = sqlquery_dict(
        url="https://example.org/SQL/Case",
        sql=f"SELECT {placeholder} AS age",
        params=[{"name": "age", "type": "integer", "use": "in"}],
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda canonical: None)
    assert runner.execute(library, {"age": 42}) == [(42,)]


def test_a_placeholder_in_another_case_never_escapes_as_a_parser_error(duckdb_con):
    library = sqlquery_dict(
        url="https://example.org/SQL/Case",
        sql="SELECT :Age AS age",
        params=[{"name": "age", "type": "integer", "use": "in"}],
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda canonical: None)
    try:
        runner.execute(library, {"age": 42})
    except duckdb.Error as exc:  # pragma: no cover - the regression path
        pytest.fail(f"a raw DuckDB error escaped: {type(exc).__name__}: {exc}")
    except SQLError:
        raise


def test_the_declared_spelling_is_what_the_statement_binds():
    from fhir4ds.sqlquery.runner import SQLQueryRunner as R

    assert R._rewrite_named_placeholders(
        "SELECT :Age, :AGE, $AGE, ':Age', E'\\':Age', x::Age FROM t WHERE Age = :AGE",
        {"age": 1}) == "SELECT $age, $age, $AGE, ':Age', E'\\':Age', x::Age FROM t WHERE Age = $age"


# --- QA-D18-002 ---

BASE = {
    "url": "https://example.org/vd/base",
    "resource": "Patient",
    "select": [{"column": [
        {"name": "pid", "path": "id", "type": "string"},
        {"name": "label", "path": "tgt.label", "type": "string"},
    ]}],
    "joins": [{
        "name": "tgt", "view": "genders_flat", "type": "left",
        "on": [{"path": "gender"}, {"path": "tgt.code"}],
    }],
}


def _library(order: tuple[str, str]) -> dict:
    return sqlquery_dict(
        url="https://example.org/SQL/JoinByNameLater",
        sql="SELECT pid, label FROM base ORDER BY pid",
        related=[{"type": "depends-on", "label": label, "resource": f"https://example.org/vd/{label}"}
                 for label in order],
    )


def _deps() -> dict:
    return {
        "https://example.org/vd/genders": _genders_view(name="genders_flat"),
        "https://example.org/vd/base": BASE,
    }


@pytest.mark.parametrize("order", [("genders", "base"), ("base", "genders")],
                         ids=["target-first", "target-declared-later"])
def test_a_by_name_join_target_answers_identical_rows_in_both_orders(duckdb_con, order):
    for row in PATIENT_ROWS:
        duckdb_con.execute("INSERT INTO resources VALUES (?::JSON)", [json.dumps(row)])
    runner = SQLQueryRunner(connection=duckdb_con, resolver=_deps().__getitem__)
    assert runner.execute(_library(order)) == [("p1", "male"), ("p2", "female")]


def test_the_sql_of_a_later_target_is_rendered_against_its_relation():
    plan = plan_sqlquery(_library(("base", "genders")), _deps(), source_table="resources")
    base = next(v for v in plan["views"] if v["label"] == "base")
    assert 'LEFT JOIN "genders"' in base["sql"]
    assert '"omop"' not in base["sql"]
    assert [v["label"] for v in sorted(plan["views"], key=lambda v: v["create_order"])] == [
        "genders", "base"]


def test_the_parts_plan_a_browser_replays_names_the_relation():
    """The browser path: the consumer block is REQUESTED first, the target block
    after it; the consumer's SQL must still name the target's relation."""
    parts = plan_sqlquery_parts(_library(("base", "genders")), _deps(), parts=[0, 1])
    assert [v["label"] for v in parts["views"]] == ["base", "genders"]
    assert 'LEFT JOIN "genders"' in parts["views"][0]["sql"]
    assert '"omop"' not in parts["views"][0]["sql"]
