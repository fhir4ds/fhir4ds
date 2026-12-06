"""QA-06-004 (creation order) and QA-06-003 (a bounded intermediate relation).

Two findings from the Domain 7 scale pass, both reachable at shipped document
sizes and both about the same gap: the planner produced views in the order the
author PICKED dependencies, and nothing bounded what a view's ``joins`` could
multiply its own rows into.

* **QA-06-004** — ``CREATE OR REPLACE VIEW`` binds its body immediately, so a
  document that declares a View before the View it joins could not be
  materialised AT ALL (``CatalogException: Table with name lk0 does not
  exist``), while the same two Libraries picked in the other order ran. The
  dependence a join expresses is a fact about the document, not about the
  order the author clicked, so the plan now carries a CREATION order (a
  ``joins[].view`` target before the view joining it) that ``execute``,
  ``SQLQueryPlan.ddl`` and a per-block adapter all apply. ``views`` stays in
  declaration order — that is the fact ``plan_sqlquery_parts`` answers in
  request order — so nothing is reordered in the document's own output.

* **QA-06-003** — a ``joins[].view`` whose ON key is not unique multiplies
  every row of the consuming view, and composing a few such views ended in
  ``duckdb.OutOfMemoryException: Failed to allocate block``: an error naming
  no node, no join and no cause, after 63 s of work. The multiplication is
  correct relational semantics, so the plan does not forbid it; the runner
  bounds what a JOIN-BEARING view may produce and refuses at the bound, naming
  the view, its join target, the rows it observed and the cap — the failure a
  user can act on.
"""

from __future__ import annotations

import base64
import json

import pytest

from .. import (
    SQLQueryMaterializationError,
    SQLQueryRowLimitError,
    SQLQueryRunner,
    SQLQueryValidationError,
    plan_sqlquery,
    plan_sqlquery_parts,
)

SQLVIEW_PROFILE = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"


def _sqlview(*, url: str, sql: str, related=None) -> dict:
    library = {
        "resourceType": "Library",
        "id": url.split("/")[-1],
        "url": url,
        "meta": {"profile": [SQLVIEW_PROFILE]},
        "status": "active",
        "type": {"coding": [{"code": "sql-view"}]},
        "content": [{
            "contentType": "application/sql",
            "data": base64.b64encode(sql.encode()).decode("ascii"),
        }],
    }
    if related:
        library["relatedArtifact"] = related
    return library


def _query(*, url: str, sql: str, related) -> dict:
    return {
        "resourceType": "Library",
        "id": url.split("/")[-1],
        "url": url,
        "meta": {"profile": [
            "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"]},
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "content": [{
            "contentType": "application/sql;dialect=duckdb",
            "data": base64.b64encode(sql.encode()).decode("ascii"),
        }],
        "relatedArtifact": related,
    }


def _depends_on(label: str, resource: str) -> dict:
    return {"type": "depends-on", "label": label, "resource": resource}


# ---------------------------------------------------------------------------
# QA-06-004: the same two Libraries, in either declaration order.
# ---------------------------------------------------------------------------

LOOKUP_SQL = (
    "SELECT 'male' AS key, 'm' || i AS label FROM range(2) t(i) "
    "UNION ALL SELECT 'female', 'f' || i FROM range(2) t(i)"
)


def _patients_and_lookup(*, reader_first: bool):
    """A View joining a sibling label, plus the label's own dependency.

    ``reader_first`` is the QA reproduction: the join target is declared AFTER
    the View that joins it, which is the order a user gets by picking the
    dependents in the order they thought of them.
    """
    deps = {
        "https://example.org/vd/base": {
            "url": "https://example.org/vd/base",
            "name": "base",
            "resource": "Patient",
            "select": [{"column": [
                {"name": "pid", "path": "id", "type": "string"},
                {"name": "gender", "path": "gender", "type": "string"},
                {"name": "label", "path": "tgt.label", "type": "string"},
            ]}],
            "joins": [{
                "name": "tgt", "view": "lk", "type": "left",
                "on": [{"path": "gender"}, {"path": "tgt.key"}],
            }],
        },
        "https://example.org/lk": _sqlview(url="https://example.org/lk", sql=LOOKUP_SQL),
    }
    labels = ["base", "lk"] if reader_first else ["lk", "base"]
    resources = {"base": "https://example.org/vd/base", "lk": "https://example.org/lk"}
    query = _query(
        url="https://example.org/SQL/JoinOrder",
        sql='SELECT pid, label FROM "base" ORDER BY pid, label',
        related=[_depends_on(label, resources[label]) for label in labels],
    )
    return query, deps


PATIENTS = [
    {"resourceType": "Patient", "id": "p1", "gender": "male"},
    {"resourceType": "Patient", "id": "p2", "gender": "female"},
]


@pytest.fixture
def con():
    pytest.importorskip("duckdb")
    import duckdb

    from ...fhirpath.duckdb import register_fhirpath

    connection = duckdb.connect(":memory:")
    register_fhirpath(connection)
    connection.execute("CREATE TABLE resources (resource JSON)")
    for row in PATIENTS:
        connection.execute("INSERT INTO resources VALUES (?::JSON)", [json.dumps(row)])
    return connection


@pytest.mark.parametrize("reader_first", [True, False])
def test_either_declaration_order_plans_the_same_creation_order(reader_first):
    """The pick order must not show up in what runs, or in what is produced.

    ``views`` stays in DECLARATION order (the document's own order, which is
    what the per-block cache and ``plan_sqlquery_parts`` answer in) while
    ``ddl``/``create_order`` carry the order ``CREATE VIEW`` can bind in.
    """
    query, deps = _patients_and_lookup(reader_first=reader_first)

    plan = plan_sqlquery(query, deps, source_table="resources")

    declared = [entry["label"] for entry in query["relatedArtifact"]]
    assert [view["label"] for view in plan["views"]] == declared
    # The target is created first in BOTH documents; only the declaration
    # order differs.
    assert [view["label"] for view in plan["views"] if view["create_order"] == 0] == ["lk"]
    assert plan["ddl"] == [
        view["create_sql"]
        for view in sorted(plan["views"], key=lambda view: view["create_order"])
    ]


def test_a_view_declared_before_the_view_it_joins_now_runs(con):
    """The QA reproduction: replaying the plan used to raise `CatalogException`.

    Both declaration orders answer the SAME rows, which is the property a user
    picking dependencies in either order is entitled to.
    """
    answers = []
    for reader_first in (True, False):
        query, deps = _patients_and_lookup(reader_first=reader_first)
        plan = plan_sqlquery(query, deps, source_table="resources")

        for statement in plan["ddl"]:
            con.execute(statement)
        answers.append(con.execute(plan["sql"]).fetchall())

    assert answers[0] == answers[1] == [
        ("p1", "m0"), ("p1", "m1"), ("p2", "f0"), ("p2", "f1"),
    ]


def test_the_runner_executes_either_declaration_order(con):
    """`SQLQueryRunner.execute` applies the same creation order as the plan."""
    from .. import parse_library

    answers = []
    for reader_first in (True, False):
        query, deps = _patients_and_lookup(reader_first=reader_first)
        answers.append(
            SQLQueryRunner(con, lambda canonical: deps[canonical], source_table="resources")
            .execute(parse_library(query))
        )
    assert answers[0] == answers[1] == [
        ("p1", "m0"), ("p1", "m1"), ("p2", "f0"), ("p2", "f1"),
    ]


def test_parts_plan_in_the_document_creation_order(con):
    """A part answers in REQUEST order and carries the DOCUMENT's rank.

    The two facts a per-block cache needs, and the documented equivalence they
    must not disturb: the views of ``parts=[0, 1]`` concatenated are
    ``plan_sqlquery(...)["views"]`` — declaration order, block contiguous.
    """
    query, deps = _patients_and_lookup(reader_first=True)
    whole = plan_sqlquery(query, deps, source_table="resources")
    parts = plan_sqlquery_parts(query, deps, parts=[0, 1], source_table="resources")

    # Request order is kept (the contract), so the reader comes first...
    assert [view["label"] for view in parts["views"]] == ["base", "lk"]
    # ...and each view carries the document-wide rank, so the blocks apply
    # target-first anyway.
    assert {view["label"]: view["create_order"] for view in parts["views"]} == {
        view["label"]: view["create_order"] for view in whole["views"]
    }
    assert [view["root_index"] for view in parts["views"]] == [0, 1]

    # The documented equivalence, still exact (a part carries `root_index` on
    # top, so it is compared on the fields the whole plan answers).
    for part_view, whole_view in zip(parts["views"], whole["views"]):
        shared = {key: value for key, value in part_view.items() if key != "root_index"}
        assert shared == whole_view

    # And the parts' own statements, applied in the rank order they carry,
    # materialise the document.
    for view in sorted(parts["views"], key=lambda view: view["create_order"]):
        con.execute(view["create_sql"])
    assert con.execute(whole["sql"]).fetchall() == [
        ("p1", "m0"), ("p1", "m1"), ("p2", "f0"), ("p2", "f1"),
    ]


def test_a_join_ring_keeps_declaration_order_and_fails_loud_at_the_create(con):
    """Two Views joining each other have no order that materialises them.

    The planner must not guess or hang: the blocks keep declaration order and
    the CREATE names the relation it cannot find (through the typed
    materialization error, which carries the label).
    """
    deps = {
        "https://example.org/vd/a": {
            "name": "a", "resource": "Patient",
            "select": [{"column": [{"name": "pid", "path": "id", "type": "string"}]}],
            "joins": [{"name": "tgt", "view": "b", "type": "left",
                       "on": [{"path": "id"}, {"path": "tgt.pid"}]}],
        },
        "https://example.org/vd/b": {
            "name": "b", "resource": "Patient",
            "select": [{"column": [{"name": "pid", "path": "id", "type": "string"}]}],
            "joins": [{"name": "tgt", "view": "a", "type": "left",
                       "on": [{"path": "id"}, {"path": "tgt.pid"}]}],
        },
    }
    query = _query(
        url="https://example.org/SQL/Ring",
        sql='SELECT pid FROM "a"',
        related=[
            _depends_on("a", "https://example.org/vd/a"),
            _depends_on("b", "https://example.org/vd/b"),
        ],
    )

    plan = plan_sqlquery(query, deps, source_table="resources")
    assert [view["label"] for view in plan["views"]] == ["a", "b"]
    assert [view["create_order"] for view in plan["views"]] == [0, 1]

    with pytest.raises(SQLQueryMaterializationError, match="label='a'") as excinfo:
        SQLQueryRunner(con, lambda c: deps[c], source_table="resources").execute(query)
    assert "Table with name b does not exist" in str(excinfo.value)


# ---------------------------------------------------------------------------
# QA-06-003: a non-unique join key is bounded, named, and never an OOM.
# ---------------------------------------------------------------------------

def _multiplying_document(*, rows_per_key: int):
    """A View joining a lookup on ``gender``, which is only unique when 1.

    This is the shape people write for a code/category join: the target holds
    ``rows_per_key`` rows per key, so every patient row is multiplied by it.
    ``rows_per_key == 1`` is the well-formed control.
    """
    lookup_sql = (
        f"SELECT 'male' AS key, 'x' || i AS label FROM range({rows_per_key}) t(i)"
    )
    deps = {
        "https://example.org/vd/wide": {
            "name": "wide",
            "resource": "Patient",
            "select": [{"column": [
                {"name": "pid", "path": "id", "type": "string"},
                {"name": "label", "path": "tgt.label", "type": "string"},
            ]}],
            "joins": [{
                "name": "tgt", "view": "lk", "type": "left",
                "on": [{"path": "gender"}, {"path": "tgt.key"}],
            }],
        },
        "https://example.org/lk": _sqlview(url="https://example.org/lk", sql=lookup_sql),
    }
    query = _query(
        url="https://example.org/SQL/Multiplied",
        sql='SELECT pid FROM "wide"',
        related=[
            _depends_on("lk", "https://example.org/lk"),
            _depends_on("wide", "https://example.org/vd/wide"),
        ],
    )
    return query, deps


@pytest.fixture
def many_patients():
    """500 patients of one gender, so a lookup key matches every one of them.

    The connection asks for the bundled native extension
    (``allow_unsigned_extensions``): the runaway check counts up to the bound,
    and a million FHIRPath evaluations through the Python fallback would make
    the test measure the fallback instead of the bound.
    """
    pytest.importorskip("duckdb")
    import duckdb

    from ... import register

    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
    register(connection)
    connection.execute("CREATE TABLE resources (resource JSON)")
    connection.execute(
        "INSERT INTO resources SELECT json_object('resourceType', 'Patient', "
        "'id', 'p' || i, 'gender', 'male')::JSON FROM range(500) t(i)"
    )
    return connection


def test_a_non_unique_join_key_is_a_typed_refusal_not_an_oom(many_patients):
    """The QA reproduction: a 250-rows-per-key lookup multiplies 500 patients
    into a 125,000-row View, which is over the bound. It is refused and named,
    and nothing else is tried.

    The error names the View, the join target, the rows observed and the cap,
    and says what to change — the whole point of the finding was that an
    ``OutOfMemoryException`` named none of that.
    """
    from .. import parse_library

    query, deps = _multiplying_document(rows_per_key=250)
    runner = SQLQueryRunner(
        many_patients, lambda canonical: deps[canonical], source_table="resources"
    )

    with pytest.raises(SQLQueryRowLimitError) as excinfo:
        runner.execute(parse_library(query))

    message = str(excinfo.value)
    assert "label='wide'" in message            # the View
    assert "'lk'" in message                    # the join target
    assert "more than 100,000 rows" in message  # the rows observed
    assert "100,001" in message                 # where the count stopped
    assert "not unique" in message              # the cause, in a user's words
    assert "max_view_rows" in message           # what they can change
    # It IS a materialization failure, so existing handlers keep catching it,
    # and it is not the engine's OOM.
    assert isinstance(excinfo.value, SQLQueryMaterializationError)


def test_the_probe_stops_at_the_cap_so_the_check_stays_cheap():
    """The bound is enforced by a BOUNDED count, never by counting it all.

    Counting 2,000,000 rows to learn they exceed 1,000,000 is the work the
    bound exists to avoid; the statement an adapter replays stops at the cap.
    """
    query, deps = _multiplying_document(rows_per_key=250)
    view = next(
        view for view in plan_sqlquery(query, deps)["views"] if view["label"] == "wide"
    )

    assert view["join_targets"] == ["lk"]
    assert view["row_count_sql"] == (
        'SELECT count(*) AS rows FROM (SELECT 1 AS _one FROM "wide" LIMIT 100001) '
        "AS _bounded"
    )


def test_a_well_formed_join_of_the_same_views_still_succeeds(many_patients):
    """The control: one row per key is not multiplication, and it runs."""
    from .. import parse_library

    query, deps = _multiplying_document(rows_per_key=1)
    rows = SQLQueryRunner(
        many_patients, lambda canonical: deps[canonical], source_table="resources"
    ).execute(parse_library(query))

    assert len(rows) == 500


def test_a_view_that_declares_no_joins_is_never_bounded(many_patients):
    """A large View is the parser's job, not a runaway product.

    The bound applies only to a view that DECLARES ``joins``, because that is
    the only way a view multiplies its own base relation. Bounding every view
    would refuse the 200,000-resource View the same scale pass measured as
    GOOD (35 MB, 11 ms), so a join-free View is never counted.
    """
    from .. import parse_library

    deps = {
        "https://example.org/vd/plain": {
            "name": "plain", "resource": "Patient",
            "select": [{"column": [{"name": "pid", "path": "id", "type": "string"}]}],
        }
    }
    query = _query(
        url="https://example.org/SQL/Plain",
        sql='SELECT pid FROM "plain"',
        related=[_depends_on("plain", "https://example.org/vd/plain")],
    )

    rows = SQLQueryRunner(
        many_patients,
        lambda canonical: deps[canonical],
        source_table="resources",
        max_view_rows=10,
    ).execute(parse_library(query))

    assert len(rows) == 500


def test_the_bound_is_configurable_and_validated(many_patients):
    """The knob moves both ways, and a nonsense value is refused.

    A user with a genuinely large join raises it; a user whose join multiplies
    can lower it to catch the multiplication earlier; ``None`` is the
    documented "this product is what I want" form.
    """
    from .. import parse_library

    query, deps = _multiplying_document(rows_per_key=1)  # 500 rows, 1 per key
    resolver = lambda canonical: deps[canonical]  # noqa: E731

    def run(**kwargs):
        return len(
            SQLQueryRunner(many_patients, resolver, source_table="resources", **kwargs)
            .execute(parse_library(query))
        )

    # Lowered below the (well-formed) view's own row count: refused, named.
    with pytest.raises(SQLQueryRowLimitError, match="more than 5 rows"):
        run(max_view_rows=5)
    # At or above it: answers.
    assert run(max_view_rows=500) == 500
    # Disabled: the bound is the author's to accept.
    assert run(max_view_rows=None) == 500

    for bad in (0, -1, "1000", 1.5, True):
        with pytest.raises(SQLQueryValidationError, match="max_view_rows"):
            SQLQueryRunner(many_patients, resolver, max_view_rows=bad)
