"""Planning a SQLQuery without a DuckDB connection (``SQLQueryRunner.plan``).

The plan is the connection-free half of ``execute``: parse, resolve
``relatedArtifact`` entries in declaration order, detect cycles, and render
each dependency as a ``CREATE OR REPLACE VIEW``. These tests pin that the
split changed nothing for ``execute`` (a plan describes exactly the views
``execute`` creates, in the same order) and that the plan is complete enough
for a different engine to run it.
"""

from __future__ import annotations

import base64
import json
from typing import Any, Dict

import pytest

from fhir4ds.sqlquery import (
    SQLQueryCycleError,
    SQLQueryMaterializationError,
    SQLQueryRunner,
    UnsupportedDialectError,
    plan_sqlquery,
    plan_sqlquery_parts,
)
from fhir4ds.sqlquery.types import (
    SQLQUERY_PROFILE_CANONICAL,
    SQLVIEW_PROFILE_CANONICAL,
    SQLQuery,
    SQLView,
)
from fhir4ds.viewdef.utils import quote_identifier

_PATIENT_VD: Dict[str, Any] = {
    "resource": "Patient",
    "select": [{"column": [{"name": "pid", "path": "id", "type": "string"}]}],
}
_OBS_VD: Dict[str, Any] = {
    "resource": "Observation",
    "select": [
        {
            "column": [
                {"name": "obs_pid", "path": "subject.reference", "type": "string"},
                {"name": "loinc", "path": "code.coding.first().code", "type": "string"},
            ]
        }
    ],
}
_DEPS = {
    "https://example.org/vd/patient": _PATIENT_VD,
    "https://example.org/vd/observation": _OBS_VD,
}


@pytest.fixture
def duckdb_con():
    """A real connection with two patients and one observation per patient."""
    pytest.importorskip("duckdb")
    import duckdb

    from fhir4ds.fhirpath.duckdb import register_fhirpath

    con = duckdb.connect(":memory:")
    register_fhirpath(con)
    con.execute("CREATE TABLE resources (resource JSON)")
    rows = [{"resourceType": "Patient", "id": rid} for rid in ("p1", "p2")]
    rows += [
        {
            "resourceType": "Observation",
            "id": f"o-{rid}",
            "status": "final",
            "subject": {"reference": f"Patient/{rid}"},
            "code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
        }
        for rid in ("p1", "p2")
    ]
    for row in rows:
        con.execute("INSERT INTO resources VALUES (?::JSON)", [json.dumps(row)])
    return con


def _b64(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


_QUERY_SQL = "SELECT p.pid, o.loinc FROM pt p JOIN obs o ON o.obs_pid = 'Patient/' || p.pid"


def _library(sql: str, related=None, profile=SQLQUERY_PROFILE_CANONICAL) -> Dict[str, Any]:
    lib: Dict[str, Any] = {
        "resourceType": "Library",
        "id": "plan-test",
        "url": "https://example.org/SQL/PlanTest",
        "meta": {"profile": [profile]},
        "status": "active",
        "type": {"coding": [{"code": "sql-query" if profile == SQLQUERY_PROFILE_CANONICAL else "sql-view"}]},
        "content": [{"contentType": "application/sql;dialect=duckdb", "data": _b64(sql)}],
    }
    if related:
        lib["relatedArtifact"] = related
    return lib


def _related(label: str, canonical: str) -> Dict[str, str]:
    return {"type": "depends-on", "label": label, "resource": canonical}


_TWO_VIEW_QUERY = _library(
    _QUERY_SQL,
    related=[
        _related("pt", "https://example.org/vd/patient"),
        _related("obs", "https://example.org/vd/observation"),
    ],
)


def _runner(dependencies=_DEPS) -> SQLQueryRunner:
    return SQLQueryRunner(None, lambda canonical: dependencies[canonical], source_table="resources")


class TestPlanIsConnectionFree:
    def test_plan_needs_no_connection_and_returns_ddl_in_declaration_order(self):
        plan = _runner().plan(_TWO_VIEW_QUERY)

        assert [view.label for view in plan.views] == ["pt", "obs"]
        assert [view.resource for view in plan.views] == [
            "https://example.org/vd/patient",
            "https://example.org/vd/observation",
        ]
        assert plan.sql == "SELECT p.pid, o.loinc FROM pt p JOIN obs o ON o.obs_pid = 'Patient/' || p.pid"

    def test_every_ddl_statement_is_the_runner_s_own_create_view_form(self):
        plan = _runner().plan(_TWO_VIEW_QUERY)

        for view, ddl in zip(plan.views, plan.ddl):
            assert ddl == view.create_sql
            assert ddl.startswith(f"CREATE OR REPLACE VIEW {quote_identifier(view.label)} AS ")
            assert ddl.endswith(view.sql)

    def test_each_view_body_reads_the_runner_s_source_table_and_filters_its_type(self):
        plan = _runner().plan(_TWO_VIEW_QUERY)

        patient_body, observation_body = (view.sql for view in plan.views)
        assert '"resources"' in patient_body and "'Patient'" in patient_body
        assert '"resources"' in observation_body and "'Observation'" in observation_body

    def test_plan_accepts_a_parsed_library_as_well_as_a_dict(self):
        from fhir4ds.sqlquery import parse_library

        from_dict = _runner().plan(_TWO_VIEW_QUERY)
        from_parsed = _runner().plan(parse_library(_TWO_VIEW_QUERY))

        assert from_dict.ddl == from_parsed.ddl
        assert from_dict.sql == from_parsed.sql

    def test_a_dict_that_is_not_a_library_is_a_parse_error_like_execute(self):
        from fhir4ds.sqlquery import SQLQueryParseError

        with pytest.raises(SQLQueryParseError, match="Expected resourceType='Library'"):
            _runner().plan({"resourceType": "Patient"})  # type: ignore[arg-type]

    def test_a_non_library_object_is_a_typed_materialization_error(self):
        with pytest.raises(SQLQueryMaterializationError, match="Expected SQLQuery or SQLView, got int"):
            _runner().plan(42)  # type: ignore[arg-type]


class TestPlanMatchesExecute:
    def test_execute_creates_exactly_the_views_the_plan_describes(self, duckdb_con):
        created: list[str] = []

        class RecordingConnection:
            """DuckDB connections do not allow patching ``execute``; proxy it."""

            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, *args, **kwargs):
                if isinstance(sql, str) and sql.startswith("CREATE OR REPLACE VIEW"):
                    created.append(sql)
                return self._inner.execute(sql, *args, **kwargs)

        con = RecordingConnection(duckdb_con)
        runner = SQLQueryRunner(con, lambda c: _DEPS[c], source_table="resources")  # type: ignore[arg-type]
        plan = runner.plan(_TWO_VIEW_QUERY)
        rows = runner.execute(_TWO_VIEW_QUERY)

        assert created == plan.ddl
        # Two patients × one observation each in the fixture connection.
        assert len(rows) == 2

    def test_plan_of_a_re_executed_query_is_stable(self, duckdb_con):
        runner = SQLQueryRunner(duckdb_con, lambda c: _DEPS[c], source_table="resources")

        before = runner.plan(_TWO_VIEW_QUERY).ddl
        runner.execute(_TWO_VIEW_QUERY)

        assert runner.plan(_TWO_VIEW_QUERY).ddl == before


class TestNestedViewsAndCycles:
    def test_nested_sqlview_dependencies_are_flattened_before_their_consumer(self):
        inner = _library(
            "SELECT pid FROM base",
            related=[_related("base", "https://example.org/vd/patient")],
            profile=SQLVIEW_PROFILE_CANONICAL,
        )
        outer = _library(
            "SELECT b.pid FROM b",
            related=[_related("b", "https://example.org/sql/inner")],
        )
        plan = _runner({**_DEPS, "https://example.org/sql/inner": inner}).plan(outer)

        assert [view.label for view in plan.views] == ["base", "b"]
        # The consumer view is the inner library's own SQL body.
        assert plan.views[1].sql == "SELECT pid FROM base"

    def test_cycle_is_detected_without_a_connection(self):
        a = _library("SELECT 1", related=[_related("b", "https://example.org/sql/b")], profile=SQLVIEW_PROFILE_CANONICAL)
        b = _library("SELECT 2", related=[_related("a", "https://example.org/sql/a")], profile=SQLVIEW_PROFILE_CANONICAL)
        deps = {"https://example.org/sql/a": a, "https://example.org/sql/b": b}

        with pytest.raises(SQLQueryCycleError, match="Cycle detected"):
            _runner(deps).plan(a)

    def test_unresolvable_dependency_names_its_label_and_canonical(self):
        query = _library("SELECT 1", related=[_related("missing", "https://example.org/vd/none")])

        with pytest.raises(SQLQueryMaterializationError) as excinfo:
            _runner({}).plan(query)

        message = str(excinfo.value)
        assert "Resolver failed" in message
        assert "label='missing'" in message and "https://example.org/vd/none" in message

    def test_unsupported_dialect_is_reported_by_the_plan(self):
        query = _library("SELECT 1")
        query["content"][0]["contentType"] = "application/sql;charset=utf-8"

        with pytest.raises(UnsupportedDialectError):
            _runner().plan(query).sql


class TestPlanSqlqueryJson:
    def test_returns_json_data_with_ddl_sql_and_lint(self):
        result = plan_sqlquery(_TWO_VIEW_QUERY, _DEPS)

        assert set(result) == {"ddl", "sql", "lint", "views", "max_view_rows"}
        assert len(result["ddl"]) == 2
        assert result["sql"].startswith("SELECT p.pid, o.loinc")
        assert result["lint"] == []
        # Every value is JSON-serialisable: this is what crosses to JS.
        json.dumps(result)

    def test_lint_findings_are_reported_not_raised(self):
        query = _library("SELECT TOP 1 pid FROM pt", related=[_related("pt", "https://example.org/vd/patient")])

        result = plan_sqlquery(query, _DEPS)

        assert [w["code"] for w in result["lint"]] == ["non-duckdb-top"]
        assert result["sql"] == "SELECT TOP 1 pid FROM pt"

    def test_missing_dependency_is_a_typed_error_naming_the_canonical(self):
        query = _library("SELECT 1", related=[_related("pt", "https://example.org/vd/none")])

        with pytest.raises(SQLQueryMaterializationError, match="no dependency was supplied"):
            plan_sqlquery(query, _DEPS)

    def test_parameterised_queries_are_rejected_rather_than_silently_unbound(self):
        query = _library("SELECT pid FROM pt WHERE pid = :pid", related=[_related("pt", "https://example.org/vd/patient")])
        query["parameter"] = [{"name": "pid", "type": "string", "use": "in"}]

        with pytest.raises(SQLQueryMaterializationError, match="does not bind parameters"):
            plan_sqlquery(query, _DEPS)

    def test_source_table_reaches_every_view_body(self):
        result = plan_sqlquery(_TWO_VIEW_QUERY, _DEPS, source_table="__staged")

        assert all('"__staged"' in ddl for ddl in result["ddl"])

    def test_plan_json_carries_structured_views(self):
        """Each view travels with the statements an adapter replays it with.

        ``create_sql`` is what the Create step applies, ``drop_sql`` retires
        the label, and ``columns_sql`` reads the view's columns back from the
        engine (which doubles as the presence probe). ``create_order`` is the
        view's rank in the document's CREATION order (a ``joins[].view`` target
        before its consumer, QA-06-004); a document whose declaration order
        already works ranks 0..n-1 in place, which is why ``ddl`` is still the
        ``create_sql`` list here. ``join_targets``/``row_count_sql`` carry the
        row multiplication a join can cause: an adapter on another engine can
        refuse a runaway product with the same statement and bound the runner
        applies (QA-06-003).
        """
        result = plan_sqlquery(_TWO_VIEW_QUERY, _DEPS)

        assert result["ddl"] == [view["create_sql"] for view in result["views"]]
        assert [view["label"] for view in result["views"]] == ["pt", "obs"]
        assert [view["resource"] for view in result["views"]] == [
            "https://example.org/vd/patient",
            "https://example.org/vd/observation",
        ]
        assert [view["create_order"] for view in result["views"]] == [0, 1]
        for view in result["views"]:
            assert set(view) == {
                "label", "resource", "sql", "create_sql", "drop_sql", "columns_sql",
                "create_order", "join_targets", "row_count_sql",
            }
            # Neither ViewDefinition declares `joins`, so neither can multiply
            # its own rows and neither carries the bound's probe.
            assert view["join_targets"] == []
            assert view["row_count_sql"] is None
            assert view["create_sql"] == f'CREATE OR REPLACE VIEW "{view["label"]}" AS {view["sql"]}'
            assert view["drop_sql"] == f'DROP VIEW IF EXISTS "{view["label"]}"'
            assert view["columns_sql"] == f'SELECT * FROM "{view["label"]}" LIMIT 0'
        # Everything crosses to JS as JSON.
        json.dumps(result)


class TestMaterializationErrorFormat:
    def test_materialization_error_has_one_format(self):
        """``for_view`` is the one place a CREATE failure's text is built.

        Pins today's literal text so the browser (which wraps engine errors
        itself through the classmethod) and desktop stay indistinguishable.
        """
        from fhir4ds.sqlquery.errors import SQLQueryMaterializationError

        err = SQLQueryMaterializationError.for_view(
            "pt", "https://example.org/vd/patient", ValueError("boom")
        )

        assert str(err) == (
            "Failed to materialize relatedArtifact.label='pt' "
            "resource='https://example.org/vd/patient': boom"
        )
        assert isinstance(err.__cause__, ValueError)

    def test_execute_and_plan_name_the_view_through_the_same_format(self, duckdb_con):
        from fhir4ds.sqlquery.errors import SQLQueryMaterializationError

        # A view whose body the engine rejects: the CREATE fails on desktop.
        bad_dep = {
            "resource": "Patient",
            "select": [{"column": [{"name": "x", "path": "id", "type": "string"}]}],
        }
        con = duckdb_con
        runner = SQLQueryRunner(con, lambda c: bad_dep, source_table="no_such_table")

        with pytest.raises(SQLQueryMaterializationError) as excinfo:
            runner.execute(_library("SELECT 1", related=[_related("pt", "https://example.org/x")]))

        assert str(excinfo.value).startswith(
            "Failed to materialize relatedArtifact.label='pt' "
            "resource='https://example.org/x': "
        )


class TestDuplicateLabels:
    def test_duplicate_labels_are_rejected_before_any_view_is_created(self, duckdb_con):
        """Two views with one label silently replaced each other (plan M-4)."""
        from fhir4ds.sqlquery import SQLQueryValidationError

        created: list[str] = []

        class RecordingConnection:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, *args, **kwargs):
                if isinstance(sql, str) and sql.startswith("CREATE OR REPLACE VIEW"):
                    created.append(sql)
                return self._inner.execute(sql, *args, **kwargs)

        query = _library(
            "SELECT 1 FROM pt",
            related=[
                _related("pt", "https://example.org/vd/patient"),
                _related("obs", "https://example.org/vd/observation"),
                _related("pt", "https://example.org/vd/observation"),
            ],
        )

        with pytest.raises(SQLQueryValidationError) as excinfo:
            SQLQueryRunner(RecordingConnection(duckdb_con), lambda c: _DEPS[c]).execute(query)

        message = str(excinfo.value)
        assert "'pt'" in message
        assert "relatedArtifact[0]" in message and "relatedArtifact[2]" in message
        assert created == []

    def test_duplicate_labels_are_rejected_by_the_plan_and_plan_sqlquery(self):
        from fhir4ds.sqlquery import SQLQueryValidationError

        query = _library(
            "SELECT 1 FROM pt",
            related=[
                _related("pt", "https://example.org/vd/patient"),
                _related("pt", "https://example.org/vd/observation"),
            ],
        )

        with pytest.raises(SQLQueryValidationError, match="unique"):
            _runner().plan(query)
        with pytest.raises(SQLQueryValidationError, match="'pt'"):
            plan_sqlquery(query, _DEPS)

    def test_the_same_label_for_two_resources_across_libraries_is_refused(self):
        """QA-03-001: uniqueness is per Library, but ONE plan has one namespace.

        This previously pinned the opposite: an inner SQLView reusing an outer
        label with a DIFFERENT canonical planned two ``CREATE OR REPLACE VIEW
        "pt"`` statements, so the later one silently rebound the earlier view
        and the outer query read the inner definition (wrong rows, no error).
        Labels are the user's to disambiguate, so the plan now refuses it.
        """
        from fhir4ds.sqlquery import SQLQueryValidationError

        inner = _library(
            "SELECT pid FROM pt",
            related=[_related("pt", "https://example.org/vd/patient")],
            profile=SQLVIEW_PROFILE_CANONICAL,
        )
        outer = _library(
            "SELECT 1 FROM base JOIN pt ON true",
            related=[
                _related("base", "https://example.org/sql/inner"),
                _related("pt", "https://example.org/vd/observation"),
            ],
        )

        with pytest.raises(SQLQueryValidationError) as excinfo:
            _runner({**_DEPS, "https://example.org/sql/inner": inner}).plan(outer)

        message = str(excinfo.value)
        assert "'pt'" in message
        # both owners and both canonicals are named
        assert "https://example.org/vd/patient" in message
        assert "https://example.org/vd/observation" in message
        assert "https://example.org/sql/inner" in message

    def test_the_same_label_for_the_same_resource_across_libraries_is_allowed(self):
        """The same label on the same canonical is idempotent, not a collision."""
        inner = _library(
            "SELECT pid FROM pt",
            related=[_related("pt", "https://example.org/vd/patient")],
            profile=SQLVIEW_PROFILE_CANONICAL,
        )
        outer = _library(
            "SELECT 1 FROM base JOIN pt ON true",
            related=[
                _related("base", "https://example.org/sql/inner"),
                _related("pt", "https://example.org/vd/patient"),
            ],
        )

        plan = _runner({**_DEPS, "https://example.org/sql/inner": inner}).plan(outer)

        assert [(v.label, v.resource) for v in plan.views] == [
            ("pt", "https://example.org/vd/patient"),
            ("base", "https://example.org/sql/inner"),
            ("pt", "https://example.org/vd/patient"),
        ]


class TestPerViewSourceTable:
    def test_a_callable_source_table_answers_per_dependency_canonical(self):
        tables = {
            "https://example.org/vd/patient": "__reports",
            "https://example.org/vd/observation": "resources",
        }
        calls: list[str] = []

        def source_table(canonical: str) -> str:
            calls.append(canonical)
            return tables[canonical]

        plan = SQLQueryRunner(None, lambda c: _DEPS[c], source_table=source_table).plan(_TWO_VIEW_QUERY)

        assert calls == ["https://example.org/vd/patient", "https://example.org/vd/observation"]
        assert '"__reports"' in plan.views[0].sql and '"resources"' not in plan.views[0].sql
        assert '"resources"' in plan.views[1].sql and '"__reports"' not in plan.views[1].sql

    def test_plan_sqlquery_passes_a_callable_through(self):
        result = plan_sqlquery(
            _TWO_VIEW_QUERY, _DEPS, source_table=lambda canonical: "__staged_reports"
        )

        assert all('"__staged_reports"' in ddl for ddl in result["ddl"])

    def test_a_plain_name_still_applies_to_every_view(self):
        result = plan_sqlquery(_TWO_VIEW_QUERY, _DEPS, source_table="resources")

        assert all('"resources"' in ddl for ddl in result["ddl"])


class TestParsedLibraryTypesStillAccepted:
    def test_plan_returns_the_parsed_library_it_was_given(self):
        from fhir4ds.sqlquery import parse_sqlquery

        parsed = parse_sqlquery(_TWO_VIEW_QUERY)
        plan = _runner().plan(parsed)

        assert isinstance(plan.library, SQLQuery)
        assert plan.library is parsed

    def test_sqlview_plans_have_no_parameters(self):
        from fhir4ds.sqlquery import parse_sqlview

        view = _library("SELECT 1", profile=SQLVIEW_PROFILE_CANONICAL)
        plan = _runner().plan(parse_sqlview(view))

        assert isinstance(plan.library, SQLView)
        assert plan.views == ()


# A composition whose top-level entries are both kinds: a ViewDefinition on
# its own, an SQLView pulling in a nested SQLView and a ViewDefinition, and a
# further ViewDefinition. Blocks are contiguous, so this is the shape the
# TypeScript merge (feature plan §6.6 c) relies on.
_NESTED_INNER = _library(
    "SELECT pid FROM base",
    related=[_related("base", "https://example.org/vd/patient")],
    profile=SQLVIEW_PROFILE_CANONICAL,
)
_NESTED_OUTER = _library(
    "SELECT b.pid AS pid FROM b",
    related=[_related("b", "https://example.org/sql/inner")],
    profile=SQLVIEW_PROFILE_CANONICAL,
)
_NESTED_DEPS = {**_DEPS, "https://example.org/sql/inner": _NESTED_INNER, "https://example.org/sql/outer": _NESTED_OUTER}
_NESTED_QUERY = _library(
    "SELECT s.pid, o.loinc FROM summary s JOIN obs o ON true",
    related=[
        _related("obs", "https://example.org/vd/observation"),
        _related("summary", "https://example.org/sql/outer"),
        _related("pt", "https://example.org/vd/patient"),
    ],
)


def _block_labels(library):
    """What ``plan_sqlquery_parts`` returns for each single entry, by label."""
    n = len(library["relatedArtifact"])
    return [
        [v["label"] for v in plan_sqlquery_parts(library, _NESTED_DEPS, parts=[i])["views"]]
        for i in range(n)
    ]


class TestPlanSqlqueryParts:
    """``plan_sqlquery_parts``: the per-block entry point a cache needs."""

    def test_parts_concatenate_to_the_full_plan(self):
        full = plan_sqlquery(_TWO_VIEW_QUERY, _DEPS)
        parts = plan_sqlquery_parts(_TWO_VIEW_QUERY, _DEPS, parts=[0, 1, "query"])

        assert [v["create_sql"] for v in parts["views"]] == full["ddl"]
        assert parts["sql"] == full["sql"] and parts["lint"] == full["lint"]
        assert [v["root_index"] for v in parts["views"]] == [0, 1]
        json.dumps(parts)

    def test_parts_concatenate_to_the_full_plan_for_nested_sqlviews(self):
        full = plan_sqlquery(_NESTED_QUERY, _NESTED_DEPS)

        # One call per entry, in declaration order, concatenated.
        per_entry = [
            view
            for i in range(3)
            for view in plan_sqlquery_parts(_NESTED_QUERY, _NESTED_DEPS, parts=[i])["views"]
        ]

        assert [v["create_sql"] for v in per_entry] == full["ddl"]
        assert [v["root_index"] for v in per_entry] == [0, 1, 1, 1, 2]
        # The SQLView's block carries its nested dependencies, contiguous,
        # dependencies first — Python's own order inside the block.
        assert _block_labels(_NESTED_QUERY) == [["obs"], ["base", "b", "summary"], ["pt"]]

    def test_a_subset_returns_only_that_subset_and_may_repeat(self):
        result = plan_sqlquery_parts(_TWO_VIEW_QUERY, _DEPS, parts=[1])

        assert [v["label"] for v in result["views"]] == ["obs"]
        assert "sql" not in result and "lint" not in result

        reordered = plan_sqlquery_parts(_TWO_VIEW_QUERY, _DEPS, parts=[1, 0, 1])
        assert [v["label"] for v in reordered["views"]] == ["obs", "pt", "obs"]

    @pytest.mark.parametrize(
        "make",
        [
            pytest.param(lambda: _cycle(), id="cycle"),
            pytest.param(
                lambda: (_library("SELECT 1", related=[_related("x", "https://example.org/vd/none")]), {}),
                id="missing-dependency",
            ),
            pytest.param(
                lambda: (_library("SELECT 1", related=[{"type": "depends-on", "label": "1bad", "resource": "https://example.org/vd/patient"}]), _DEPS),
                id="bad-label",
            ),
            pytest.param(lambda: _parameterised(), id="parameterised"),
        ],
    )
    def test_parts_errors_match_the_full_plan(self, make):
        library, deps = make()

        with pytest.raises(Exception) as full_exc:
            plan_sqlquery(library, deps)
        with pytest.raises(Exception) as parts_exc:
            plan_sqlquery_parts(library, deps, parts=list(range(len(library["relatedArtifact"]))) + ["query"])

        assert type(parts_exc.value) is type(full_exc.value)
        assert str(parts_exc.value) == str(full_exc.value)

    def test_parts_never_return_a_partial_result(self):
        """The first failing part raises; nothing from the call is usable."""
        query = _library(
            "SELECT 1",
            related=[
                _related("pt", "https://example.org/vd/patient"),
                _related("x", "https://example.org/vd/none"),
            ],
        )

        with pytest.raises(SQLQueryMaterializationError, match="Resolver failed"):
            plan_sqlquery_parts(query, _DEPS, parts=[0, 1, "query"])

    def test_parts_query_only(self):
        result = plan_sqlquery_parts(_TWO_VIEW_QUERY, _DEPS, parts=["query"])

        assert result == {
            "views": [],
            "sql": "SELECT p.pid, o.loinc FROM pt p JOIN obs o ON o.obs_pid = 'Patient/' || p.pid",
            "lint": [],
            # What a view that declares `joins` is held to; a query-only call
            # plans no view, so nothing can be over it (QA-06-003).
            "max_view_rows": 100_000,
        }

    def test_parts_accept_a_parsed_library_and_a_callable_source_table(self):
        from fhir4ds.sqlquery import parse_sqlquery

        result = plan_sqlquery_parts(
            parse_sqlquery(_TWO_VIEW_QUERY), _DEPS, parts=[0], source_table=lambda c: "__staged"
        )

        assert '"__staged"' in result["views"][0]["sql"]

    @pytest.mark.parametrize("parts", [[-1], [2], ["views"], [True], ["0"]])
    def test_parts_rejects_anything_but_indexes_and_query(self, parts):
        from fhir4ds.sqlquery import SQLQueryValidationError

        with pytest.raises(SQLQueryValidationError, match="parts"):
            plan_sqlquery_parts(_TWO_VIEW_QUERY, _DEPS, parts=parts)

    @pytest.mark.parametrize(
        "parts",
        [
            pytest.param(1, id="int"),
            pytest.param(None, id="none"),
            pytest.param("query", id="bare-string"),
            pytest.param(1.0, id="float"),
        ],
    )
    def test_parts_rejects_a_non_sequence_with_the_documented_typed_error(self, parts):
        """A bad ``parts`` is a typed refusal, never a raw ``TypeError``.

        ``parts=1`` iterated the int and leaked ``TypeError: 'int' object is
        not iterable`` where the docstring promises
        ``SQLQueryValidationError`` (QA-10-004). A bare string is refused for
        the same reason: ``"query"`` would otherwise be read as six characters.
        """
        from fhir4ds.sqlquery import SQLQueryValidationError

        with pytest.raises(SQLQueryValidationError, match="parts must be a sequence"):
            plan_sqlquery_parts(_TWO_VIEW_QUERY, _DEPS, parts=parts)

    def test_plan_is_deterministic(self):
        """Same inputs, same plan — the property an all-cached run relies on."""
        first = json.dumps(plan_sqlquery_parts(_NESTED_QUERY, _NESTED_DEPS, parts=[0, 1, 2, "query"]), sort_keys=True)
        second = json.dumps(plan_sqlquery_parts(_NESTED_QUERY, _NESTED_DEPS, parts=[0, 1, 2, "query"]), sort_keys=True)
        full = plan_sqlquery(_NESTED_QUERY, _NESTED_DEPS)

        assert first == second
        assert json.loads(first)["sql"] == full["sql"]


def _cycle():
    a = _library("SELECT 1", related=[_related("b", "https://example.org/sql/b")], profile=SQLVIEW_PROFILE_CANONICAL)
    b = _library("SELECT 2", related=[_related("a", "https://example.org/sql/a")], profile=SQLVIEW_PROFILE_CANONICAL)
    return (
        _library("SELECT 1 FROM b", related=[_related("b", "https://example.org/sql/b")]),
        {"https://example.org/sql/a": a, "https://example.org/sql/b": b},
    )


def _parameterised():
    query = _library("SELECT pid FROM pt WHERE pid = :pid", related=[_related("pt", "https://example.org/vd/patient")])
    query["parameter"] = [{"name": "pid", "type": "string", "use": "in"}]
    return query, _DEPS


class TestPlanWideInvariantsAreFailClosed:
    """The plan-wide bookkeeping must not be omissible (ARCH-034).

    ``view_tables`` (which relations a ``joins[].view`` can target) and
    ``label_resources`` (which canonical owns each label) are plan invariants.
    As OPTIONAL parameters a caller could omit them and silently fall back to
    per-call scope — a dependency reading the wrong relation, or two libraries
    claiming one label. Only a plan ROOT may start them empty, so the nested
    resolver requires them.
    """

    def test_nested_resolution_requires_the_plan_maps(self):
        import inspect

        sig = inspect.signature(SQLQueryRunner._resolve_view_sql)
        for name in ("view_tables", "label_resources"):
            assert sig.parameters[name].default is inspect.Parameter.empty, (
                f"{name} must be required: an omitted map degrades the "
                "plan-wide invariant to per-call scope"
            )

    def test_only_the_root_entry_point_defaults_them(self):
        import inspect

        sig = inspect.signature(SQLQueryRunner._iter_views)
        # `_iter_views` is BOTH the root entry point and the recursive one; the
        # root may start empty, the reader above is what enforces threading.
        for name in ("view_tables", "label_resources"):
            assert sig.parameters[name].default is None


class TestViewTargetJoinWiring:
    """A dependency that joins a sibling dependency must find it (QA-01-002).

    ``plan_sqlquery`` materialises every label as a BARE relation
    (``CREATE OR REPLACE VIEW "<label>"``), but ``SQLGenerator`` resolved a
    ``joins[].view`` target through ``<view_schema>.<name>`` with
    ``view_schema`` defaulting to ``omop`` - so a View node joining another
    View planned to ``"omop"."<label>"`` and applying the plan raised
    ``CatalogException: schema "omop" does not exist``. The planner now passes
    the relations it actually created as the generator's ``view_tables``.
    """

    BASE_VD: Dict[str, Any] = {
        "resource": "Patient",
        "select": [{"column": [
            {"name": "pid", "path": "id", "type": "string"},
            {"name": "gender_label", "path": "tgt.label", "type": "string"},
        ]}],
        "joins": [{
            "name": "tgt", "view": "genders", "type": "left",
            "on": [{"path": "gender"}, {"path": "tgt.code"}],
        }],
    }
    GENDER_VD: Dict[str, Any] = {
        "resource": "Patient",
        "select": [{"column": [
            {"name": "code", "path": "gender", "type": "string"},
            {"name": "label", "path": "gender", "type": "string"},
        ]}],
    }
    DEPS: Dict[str, Any] = {
        "https://example.org/vd/patient": BASE_VD,
        "https://example.org/vd/genders": GENDER_VD,
    }
    LIBRARY: Dict[str, Any] = _library(
        "SELECT pid, gender_label FROM base ORDER BY pid",
        # The joined dependency must be materialised BEFORE its consumer:
        # ``CREATE OR REPLACE VIEW`` binds the body immediately, so the plan's
        # declaration order has to put the join target first (the same
        # constraint the manifest composition path documents).
        related=[
            _related("genders", "https://example.org/vd/genders"),
            _related("base", "https://example.org/vd/patient"),
        ],
    )

    def test_plan_resolves_the_sibling_label_not_the_default_schema(self):
        plan = plan_sqlquery(self.LIBRARY, self.DEPS, source_table="resources")
        base = next(v for v in plan["views"] if v["label"] == "base")
        assert 'LEFT JOIN "genders"' in base["sql"]
        assert '"omop"' not in base["sql"]

    def test_plan_executes_end_to_end(self, duckdb_con):
        duckdb_con.execute(
            "INSERT INTO resources VALUES (?::JSON), (?::JSON)",
            [
                json.dumps({"resourceType": "Patient", "id": "p3", "gender": "male"}),
                json.dumps({"resourceType": "Patient", "id": "p4", "gender": "female"}),
            ],
        )
        plan = plan_sqlquery(self.LIBRARY, self.DEPS, source_table="resources")
        for ddl in plan["ddl"]:
            duckdb_con.execute(ddl)
        rows = duckdb_con.execute(plan["sql"]).fetchall()
        # Pre-fix this raised CatalogException: schema "omop" does not exist
        assert rows == [("p1", None), ("p2", None), ("p3", "male"), ("p4", "female")]


class TestUnvalidatedLabelsAreTypedRefusals:
    """A label that cannot name a relation is a typed refusal (REV-P-006).

    ``parser`` enforces the ``sql-name`` grammar, but the documented public
    classes (``SQLQuery``/``SQLView`` + ``relatedArtifact``) bypass it, and
    quoting such a label leaked a bare ``ValueError`` from the shared
    identifier helper — neither an ``SQLError`` nor a ``ValueError`` a caller
    can tell from a bug in their own code.
    """

    def test_plan_refuses_an_unquotable_label(self):
        from fhir4ds.sqlquery import (
            SQLContent,
            SQLQuery,
            SQLQueryRunner,
            SQLQueryValidationError,
            SQLRelatedArtifact,
        )

        direct = SQLQuery(
            url="https://example.org/SQL/Direct",
            status="active",
            content=[SQLContent(content_type="application/sql", data="SELECT 1")],
            related_artifact=[
                SQLRelatedArtifact(label="1bad", resource="https://example.org/vd/x")
            ],
        )
        runner = SQLQueryRunner(None, lambda c: {
            "resource": "Patient", "select": [{"column": [{"path": "id", "name": "id"}]}],
        })

        with pytest.raises(SQLQueryValidationError, match="cannot name a relation"):
            runner.plan(direct)
        with pytest.raises(SQLQueryValidationError, match="cannot name a relation"):
            plan_sqlquery_parts(direct, {}, parts=[0])

    def test_a_directly_constructed_planned_view_refuses_it_too(self):
        from fhir4ds.sqlquery import SQLQueryValidationError
        from fhir4ds.sqlquery.runner import PlannedView

        view = PlannedView(label="1bad", resource="https://example.org/vd/x", sql="SELECT 1")
        with pytest.raises(SQLQueryValidationError, match="cannot name a relation"):
            view.create_sql
        with pytest.raises(SQLQueryValidationError, match="cannot name a relation"):
            view.drop_sql
