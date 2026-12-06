"""The cross-language seam of the SQLQuery composition (feature plan §5.2, §7 step 7).

ONE fixture, ``web/shared/compose/__fixtures__/compose-fixture.json``, is read by
both languages: the vitest (``web/viewing-room/tests/unit/composeDocument.test.ts``)
asserts the TypeScript builders produce exactly its ``library`` / ``dependencies`` /
``bundle``; this module asserts Python parses, plans and EXECUTES that same
artifact to the expected rows — so what the browser plans IS what the desktop
runs, and the two implementations can drift only by failing one of the two tests.

The desktop recipe for a downloaded Bundle is pinned here: take the first entry
as the Library and resolve the rest by ``url`` (each ViewDefinition is stamped
with the ``url`` its relatedArtifact names).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from fhir4ds.sqlquery import plan_sqlquery, plan_sqlquery_parts

FIXTURE = Path(__file__).resolve().parents[3] / "web" / "shared" / "compose" / "__fixtures__" / "compose-fixture.json"


@pytest.fixture(scope="module")
def fx() -> Dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def con(fx):
    """A real connection holding the fixture's dataset in the `resources` table."""
    pytest.importorskip("duckdb")
    import duckdb

    from fhir4ds.fhirpath.duckdb import register_fhirpath

    connection = duckdb.connect(":memory:")
    register_fhirpath(connection)
    connection.execute("CREATE TABLE resources (resource JSON)")
    for resource in fx["resources"]:
        connection.execute("INSERT INTO resources VALUES (?::JSON)", [json.dumps(resource)])
    return connection


def _tables(fx, canonical: str) -> str:
    return fx["sourceTables"][canonical]


def test_the_fixture_is_self_consistent(fx):
    """The Bundle carries the Library and, by url, exactly the dependencies map."""
    entries = fx["bundle"]["entry"]
    assert entries[0] == fx["library"]
    assert {e["url"]: e for e in entries[1:]} == fx["dependencies"]
    assert [ra["resource"] for ra in fx["library"]["relatedArtifact"]] == list(fx["dependencies"])


def test_plan_sqlquery_runs_the_fixture_library_in_python_s_plan_order(fx):
    plan = plan_sqlquery(fx["library"], fx["dependencies"], source_table=lambda c: _tables(fx, c))

    assert [v["label"] for v in plan["views"]] == fx["expectedPlanLabels"]
    assert plan["ddl"] == [v["create_sql"] for v in plan["views"]]


def test_parts_concatenate_to_the_full_plan_on_the_shared_fixture(fx):
    n = len(fx["library"]["relatedArtifact"])
    full = plan_sqlquery(fx["library"], fx["dependencies"], source_table=lambda c: _tables(fx, c))
    parts = plan_sqlquery_parts(
        fx["library"], fx["dependencies"], parts=[*range(n), "query"], source_table=lambda c: _tables(fx, c)
    )

    assert [v["create_sql"] for v in parts["views"]] == full["ddl"]
    assert [v["root_index"] for v in parts["views"]] == [0, 1, 2, 2, 3, 3, 3]
    assert parts["sql"] == full["sql"]


def test_the_fixture_executes_to_the_expected_rows(con, fx):
    plan = plan_sqlquery(fx["library"], fx["dependencies"], source_table=lambda c: _tables(fx, c))

    for ddl in plan["ddl"]:
        con.execute(ddl)
    cur = con.execute(plan["sql"])
    columns = [d[0] for d in cur.description]
    rows = [list(r) for r in cur.fetchall()]

    assert columns == fx["expectedColumns"]
    assert rows == fx["expectedRows"]


def test_a_downloaded_bundle_runs_on_the_desktop_by_the_one_line_resolver(con, fx):
    """``library = bundle.entry[0]; deps = {e.url: e for e in bundle.entry[1:]}``."""
    entries = fx["bundle"]["entry"]
    deps = {e["url"]: e for e in entries[1:]}

    plan = plan_sqlquery(entries[0], deps, source_table="resources")

    for ddl in plan["ddl"]:
        con.execute(ddl)
    rows = [list(r) for r in con.execute(plan["sql"]).fetchall()]

    assert rows == fx["expectedRows"]
    assert plan["lint"] == []
