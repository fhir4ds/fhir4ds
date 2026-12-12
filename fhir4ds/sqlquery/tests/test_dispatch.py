"""AMUX-35: single-dispatch entry point + static SQL dialect lint."""

import base64
import json
from pathlib import Path
from typing import Any, Dict

import duckdb
import pytest

import fhir4ds

from ..dispatch import run_sql, SQLDispatchError
from ..lint import lint_sql_body
from ..types import SQLQUERY_PROFILE_CANONICAL, SQLVIEW_PROFILE_CANONICAL
from ..errors import (
    SQLError,
    SQLQueryCycleError,
    SQLQueryMaterializationError,
    SQLQueryParseError,
)


def _b64(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def _sqlview_dict(*, url: str, sql: str, related=None) -> Dict[str, Any]:
    lib: Dict[str, Any] = {
        "resourceType": "Library",
        "id": url.split("/")[-1] if "/" in url else url,
        "url": url,
        "meta": {"profile": [SQLVIEW_PROFILE_CANONICAL]},
        "status": "active",
        "type": {"coding": [{"code": "sql-view"}]},
        "content": [{"contentType": "application/sql", "data": _b64(sql)}],
    }
    if related:
        lib["relatedArtifact"] = related
    return lib


def _sqlquery_dict(*, url: str, sql: str, params=None, related=None) -> Dict[str, Any]:
    lib: Dict[str, Any] = {
        "resourceType": "Library",
        "id": url.split("/")[-1] if "/" in url else url,
        "url": url,
        "meta": {"profile": [SQLQUERY_PROFILE_CANONICAL]},
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "content": [{"contentType": "application/sql", "data": _b64(sql)}],
    }
    if params:
        lib["parameter"] = params
    if related:
        lib["relatedArtifact"] = related
    return lib


@pytest.fixture()
def con():
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)")
    patient = {
        "resourceType": "Patient", "id": "p1",
        "name": [{"given": ["John"], "family": "Doe"}],
    }
    con.execute("INSERT INTO resources VALUES ('p1', 'Patient', ?, 'p1')",
                [json.dumps(patient)])
    return con


VIEWDEF_DICT = {
    "resource": "Patient",
    "select": [{"column": [{"path": "id", "name": "patient_id"}]}],
}


# ----------------------------------------------------------------------
# Routing: Library / ViewDefinition / manifest
# ----------------------------------------------------------------------

class TestRunSqlRouting:
    def test_sqlview_dict_routes_to_rows(self, con):
        lib = _sqlview_dict(
            url="https://ex.org/vd",
            sql="SELECT patient_id FROM patient_names_vd",
            related=[{"type": "depends-on", "label": "patient_names_vd",
                      "resource": "https://ex.org/names"}],
        )
        vd = {
            "url": "https://ex.org/names",
            "resource": "Patient",
            "select": [
                {"column": [{"path": "id", "name": "patient_id"}]},
            ],
        }
        rows = run_sql(con, lib, resolver=lambda canonical: vd)
        assert rows == [("p1",)]

    def test_sqlquery_dict_with_parameter(self, con):
        con.execute("CREATE TABLE t AS SELECT 1 AS x UNION ALL SELECT 2 AS x")
        lib = _sqlquery_dict(
            url="https://ex.org/q",
            sql="SELECT x FROM t WHERE x > $threshold",
            params=[{"name": "threshold", "use": "in",
                     "type": "integer"}],
        )
        rows = run_sql(con, lib, parameters={"threshold": 1})
        assert rows == [(2,)]

    def test_missing_resolver_is_typed_and_actionable(self, con):
        lib = _sqlview_dict(
            url="https://ex.org/vd",
            sql="SELECT 1",
            related=[{"type": "depends-on", "label": "dep",
                      "resource": "https://ex.org/dep"}],
        )
        # The runner wraps dependency-materialization failures typed
        # (SOF-SQ-03 doctrine); the actionable resolver message survives
        # in the chain.
        with pytest.raises(SQLError) as excinfo:
            run_sql(con, lib)
        chain = str(excinfo.value)
        root = excinfo.value
        while getattr(root, "__cause__", None) is not None:
            root = root.__cause__
            chain += f" :: {root}"
        assert "resolver" in chain

    def test_viewdefinition_dict_routes_to_rows(self, con):
        rows = run_sql(con, VIEWDEF_DICT)
        assert rows == [("p1",)]

    def test_library_json_path_routes(self, con, tmp_path):
        p = tmp_path / "lib.json"
        p.write_text(json.dumps(_sqlview_dict(url="https://ex.org/vd",
                                              sql="SELECT 42 AS answer")))
        assert run_sql(con, p) == [(42,)]

    def test_viewdefinition_json_path_routes(self, con, tmp_path):
        p = tmp_path / "vd.json"
        p.write_text(json.dumps(VIEWDEF_DICT))
        assert run_sql(con, p) == [("p1",)]

    def test_manifest_path_routes_to_composition(self, con, tmp_path):
        (tmp_path / "names.json").write_text(json.dumps({
            "name": "patient_names",
            "resource": "Patient",
            "select": [{"column": [{"path": "id", "name": "patient_id"}]}],
        }))
        manifest = {
            "view_schema": "test_schema",
            "views": {"names": "test composition"},
        }
        p = tmp_path / "manifest.json"
        p.write_text(json.dumps(manifest))
        created = run_sql(con, p)
        # The composition map keys tables by their manifest stem (plus a
        # reserved __join_targets__ entry); the view name comes from the
        # ViewDefinition's `name`.
        assert created["names"] == '"test_schema"."names"'
        assert con.execute(
            'SELECT patient_id FROM test_schema."names"').fetchall() == [("p1",)]

    def test_manifest_dict_is_rejected_with_reason(self, con):
        with pytest.raises(SQLDispatchError, match="PATH"):
            run_sql(con, {"views": {"a": "b"}})

    def test_unroutable_dict_names_present_keys(self, con):
        with pytest.raises(SQLDispatchError, match="resourceType"):
            run_sql(con, {"foo": 1})

    def test_non_json_path_rejected(self, con, tmp_path):
        with pytest.raises(SQLDispatchError, match=r"\.json"):
            run_sql(con, tmp_path / "lib.sql")

    def test_bad_type_rejected(self, con):
        # SQLDispatchError (a SQLError) — the documented class for "the artifact
        # is not routable"; a bare TypeError was the one shape outside it.
        with pytest.raises(SQLDispatchError, match="must be a SQLQuery"):
            run_sql(con, 42)


# ----------------------------------------------------------------------
# Lint integration
# ----------------------------------------------------------------------

class TestRunSqlLint:
    def test_lint_logs_non_duckdb(self, con, caplog):
        lib = _sqlview_dict(url="https://ex.org/vd",
                            sql="SELECT TOP 5 * FROM t")
        with caplog.at_level("WARNING", logger="fhir4ds.sqlquery.dispatch"):
            # Raw-SQL body errors escape as duckdb parser errors by the
            # documented SOF-SQ-03 doctrine; the lint warning fires first.
            with pytest.raises(Exception):
                run_sql(con, lib)
        assert any("non-duckdb-top" in r.message for r in caplog.records)

    def test_lint_false_disables(self, con, caplog):
        lib = _sqlview_dict(url="https://ex.org/vd",
                            sql="SELECT TOP 5 * FROM t")
        with caplog.at_level("WARNING", logger="fhir4ds.sqlquery.dispatch"):
            with pytest.raises(Exception):
                run_sql(con, lib, lint=False)
        assert not caplog.records


# ----------------------------------------------------------------------
# lint_sql_body unit surface
# ----------------------------------------------------------------------

class TestLintSqlBody:
    @pytest.mark.parametrize("sql,code", [
        ("SELECT TOP 5 * FROM t", "non-duckdb-top"),
        ("SELECT ISNULL(a, 0) FROM t", "non-duckdb-isnull"),
        ("SELECT IFNULL(a, 0) FROM t", "non-duckdb-ifnull"),
        ("SELECT NVL(a, 0) FROM t", "non-duckdb-nvl"),
        ("SELECT GETDATE()", "non-duckdb-getdate"),
        ("SELECT * FROM t WHERE d > SYSDATE", "non-duckdb-sysdate"),
        ("SELECT * FROM t WHERE ROWNUM <= 5", "non-duckdb-rownum"),
        ("SELECT `weird` FROM t", "non-duckdb-backtick-identifier"),
        ("SELECT N'unicode'", "non-duckdb-n-string"),
        ("SELECT * FROM t LIMIT 5, 10", "non-duckdb-limit-comma"),
        ("SELECT DISTINCT ON (a) a, b FROM t", "non-duckdb-distinct-on"),
        ("SELECT DATEADD(day, 1, d)", "non-duckdb-dateadd"),
        ("SELECT a [col] FROM t", "non-duckdb-bracket-identifier"),
    ])
    def test_patterns_fire(self, sql, code):
        warnings = lint_sql_body(sql)
        assert any(w.code == code for w in warnings), (code, warnings)

    def test_valid_duckdb_is_clean(self):
        sql = "\n".join([
            "SELECT p.id, CAST(p.age AS INTEGER) AS age, -- :: casts are fine",
            "       p.name || '!'",
            "FROM patients p",
            "WHERE p.name ILIKE 'jo%' AND LIST([1, 2])[1] = 1",
            "ORDER BY p.id LIMIT 10 OFFSET 5",
        ])
        assert lint_sql_body(sql) == []

    def test_literals_and_comments_do_not_fire(self):
        sql = "\n".join([
            "-- the docs say SELECT TOP 5 is T-SQL, do not use it",
            "SELECT 'use COALESCE not ISNULL(a,b)' AS note,",
            "       'backtick `id` inside a string' AS other",
            "FROM t",
        ])
        assert lint_sql_body(sql) == []

    def test_line_numbers_are_reported(self):
        sql = "SELECT 1\nFROM t\nSELECT TOP 5 * FROM t"
        (w,) = lint_sql_body(sql)
        assert w.line == 3
        assert "TOP 5" in w.excerpt

    def test_empty_and_non_string_inputs(self):
        assert lint_sql_body("") == []
        assert lint_sql_body("   ") == []


class TestRunSqlErrorTaxonomyIsDocumentedTruth:
    """`run_sql`'s Raises section says exactly what each route raises (QA-10-003).

    It promised ``SQLError`` subclasses for anything the implementation raised;
    the ViewDefinition route raises ``viewdef.ParseError`` (a
    ``SQLOnFHIRError``/``ValueError``), so a caller writing ``except SQLError``
    did not catch a refused ViewDefinition. The documentation now states the
    per-route family and this test pins the two facts it rests on.
    """

    def test_a_refused_view_definition_is_a_sqlonfhir_error_valueerror_not_sqlerror(self, duckdb_con):
        from ...viewdef.errors import SQLOnFHIRError

        with pytest.raises(SQLOnFHIRError) as excinfo:
            run_sql(duckdb_con, {"resource": "Patient", "select": []})

        assert isinstance(excinfo.value, ValueError)
        assert not isinstance(excinfo.value, SQLError)
        # The typed class survives the seam, which is why it is not wrapped.
        assert type(excinfo.value).__name__ == "ParseError"

    def test_an_unroutable_shape_is_a_dispatch_error_on_both_bases(self, duckdb_con):
        from ...viewdef.errors import SQLOnFHIRError

        with pytest.raises(SQLDispatchError) as excinfo:
            run_sql(duckdb_con, 42)

        assert isinstance(excinfo.value, SQLError)
        assert isinstance(excinfo.value, SQLOnFHIRError)
        assert isinstance(excinfo.value, ValueError)


# ----------------------------------------------------------------------
# Bundle routing (FHIR4-136 / plan P8 37)
# ----------------------------------------------------------------------

_FIXTURE_V3 = (
    Path(__file__).resolve().parents[3]
    / "web"
    / "shared"
    / "compose"
    / "__fixtures__"
    / "compose-fixture-v3.json"
)
_FIXTURE_V2 = (
    Path(__file__).resolve().parents[3]
    / "web"
    / "shared"
    / "compose"
    / "__fixtures__"
    / "compose-fixture.json"
)


@pytest.fixture()
def v3_fixture():
    return json.loads(_FIXTURE_V3.read_text(encoding="utf-8"))


@pytest.fixture()
def v3_con(v3_fixture):
    connection = fhir4ds.create_connection()
    connection.execute("CREATE TABLE resources (resource JSON)")
    for resource in v3_fixture["resources"]:
        connection.execute(
            "INSERT INTO resources VALUES (?::JSON)", [json.dumps(resource)]
        )
    return connection


def test_bundle_routes_first_entry_and_resolves_by_url(v3_con, v3_fixture):
    """Plan P8 37 + FHIR4-136 acceptance: exported Query and one-View Bundles run directly."""
    # Two levels deep: Query (summary) -> Query (joined) -> View (patients).
    summary_node = v3_fixture["nodes"]["summary"]
    summary_bundle = summary_node["bundle"]
    entry_lib = summary_bundle["entry"][0]
    deps = {e["url"]: e for e in summary_bundle["entry"][1:]}

    rows_via_bundle = run_sql(v3_con, summary_bundle)
    rows_via_resolver = run_sql(v3_con, entry_lib, resolver=lambda c: deps[c])

    assert sorted(rows_via_bundle) == sorted(rows_via_resolver)
    assert sorted(rows_via_bundle) == sorted(tuple(r) for r in summary_node["expectedRows"])

    # Full multi-branch entry Query (Query -> SQLViews + ViewDefinitions).
    root_node = v3_fixture["nodes"]["sharedComposeFixture"]
    assert [list(r) for r in run_sql(v3_con, root_node["bundle"])] == root_node["expectedRows"]

    # One-View Bundle (Export on a View node in composeNodeBundle).
    patients_bundle = v3_fixture["nodes"]["patients"]["bundle"]
    assert sorted(run_sql(v3_con, patients_bundle)) == [
        ("p1", "1980-01-01"),
        ("p2", "1990-02-02"),
    ]

    # Top-level fhir4ds.run_sql forwards Bundles identically.
    assert sorted(fhir4ds.run_sql(v3_con, summary_bundle)) == sorted(rows_via_resolver)

    # A Bundle with neither a SQLQuery Library nor a single ViewDefinition fails typed.
    with pytest.raises(SQLDispatchError, match=r"entry\[0\]"):
        run_sql(
            v3_con,
            {
                "resourceType": "Bundle",
                "type": "collection",
                "entry": [{"resourceType": "Patient", "id": "p1"}],
            },
        )


class TestRunSqlBundleRouting:
    """FHIR4-136: run_sql accepts exported SQLQuery/ViewDefinition Bundles directly."""

    def test_v2_compose_fixture_bundle_runs(self, v3_con):
        fx = json.loads(_FIXTURE_V2.read_text(encoding="utf-8"))
        rows = [list(r) for r in run_sql(v3_con, fx["bundle"])]
        assert rows == fx["expectedRows"]

    def test_bundle_input_forms_dict_json_string_and_path_agree(
        self, v3_con, v3_fixture, tmp_path, monkeypatch
    ):
        bundle = v3_fixture["nodes"]["summary"]["bundle"]
        bundle_json = json.dumps(bundle)
        bundle_path = tmp_path / "shared-compose-fixture--summary.bundle.json"
        bundle_path.write_text(bundle_json, encoding="utf-8")
        bom_path = tmp_path / "bom-summary.bundle.json"
        bom_path.write_bytes(b"\xef\xbb\xbf" + bundle_json.encode("utf-8"))
        brace_path = tmp_path / "{exported}.bundle.json"
        brace_path.write_text(bundle_json, encoding="utf-8")

        expected = sorted(tuple(r) for r in v3_fixture["nodes"]["summary"]["expectedRows"])
        assert sorted(run_sql(v3_con, bundle)) == expected
        assert sorted(run_sql(v3_con, bundle_json)) == expected
        assert sorted(run_sql(v3_con, f"\ufeff  \n{bundle_json}")) == expected
        assert sorted(run_sql(v3_con, bundle_path)) == expected
        assert sorted(run_sql(v3_con, str(bundle_path))) == expected
        assert sorted(run_sql(v3_con, bom_path)) == expected
        # Relative `{`-prefixed string path exercises the `.json` path disambiguation (REV-136-009).
        monkeypatch.chdir(tmp_path)
        assert sorted(run_sql(v3_con, "{exported}.bundle.json")) == expected

    def test_plain_library_and_viewdefinition_json_strings_route(self, con):
        lib_json = json.dumps(_sqlview_dict(url="https://ex.org/v-str", sql="SELECT 7 AS n"))
        vd_json = json.dumps(VIEWDEF_DICT)
        assert run_sql(con, lib_json) == [(7,)]
        assert run_sql(con, vd_json) == [("p1",)]

    def test_malformed_json_string_raises_dispatch_error(self, con, tmp_path):
        with pytest.raises(SQLDispatchError, match="not valid JSON"):
            run_sql(con, '{"resourceType": "Bundle", bad')
        # Extreme decimal exponent raises InvalidOperation under parse_float=Decimal (REV-136-008).
        with pytest.raises(SQLDispatchError, match="not valid JSON"):
            run_sql(con, '{"a": 1e999999999999999999999}')
        # Invalid UTF-8 file and embedded-NUL path stay typed SQLDispatchError (REV-136-008).
        bad_utf8 = tmp_path / "bad-utf8.json"
        bad_utf8.write_bytes(b"\xff\xfe{}")
        with pytest.raises(SQLDispatchError, match="cannot read"):
            run_sql(con, bad_utf8)
        with pytest.raises(SQLDispatchError, match="cannot read"):
            run_sql(con, "bad\x00path.json")

    @pytest.mark.parametrize("raw_json", ["[]", "[1, 2]", "null", "123", "true", '"hello"'])
    def test_non_object_json_strings_raise_object_shape_error(self, con, raw_json):
        with pytest.raises(SQLDispatchError, match="does not contain a JSON object"):
            run_sql(con, raw_json)

    def test_deeply_nested_json_raises_dispatch_error_not_recursion_error(
        self, con, tmp_path
    ):
        deep_obj = '{"a":' * 2000 + "1" + "}" * 2000
        with pytest.raises(SQLDispatchError, match="nested too deeply"):
            run_sql(con, deep_obj)

        deep_arr = "[" * 2000 + "1" + "]" * 2000
        with pytest.raises(SQLDispatchError, match="nested too deeply"):
            run_sql(con, deep_arr)

        deep_path = tmp_path / "deep.json"
        deep_path.write_text(deep_obj, encoding="utf-8")
        with pytest.raises(SQLDispatchError, match="nested too deeply"):
            run_sql(con, deep_path)

    def test_json_float_precision_preserved_with_decimal_parsing(self, con, tmp_path):
        """GLOBAL_RULES: 18-digit valueDecimal survives JSON string, path, and Bundle routes."""
        exact = "0.123456789012345678"
        vd_json = (
            '{"url": "https://ex.org/vd-dec", "resource": "Patient", '
            f'"constant": [{{"name": "exact", "valueDecimal": {exact}}}], '
            '"select": [{"column": [{"name": "val", "path": "%exact.toString()", "type": "string"}]}]}'
        )
        bundle_json = (
            '{"resourceType": "Bundle", "type": "collection", '
            f'"entry": [{vd_json}]}}'
        )
        vd_path = tmp_path / "vd-dec.json"
        vd_path.write_text(vd_json, encoding="utf-8")
        bundle_path = tmp_path / "vd-dec.bundle.json"
        bundle_path.write_text(bundle_json, encoding="utf-8")

        assert run_sql(con, vd_json) == [(exact,)]
        assert run_sql(con, vd_path) == [(exact,)]
        assert run_sql(con, bundle_json) == [(exact,)]
        assert run_sql(con, bundle_path) == [(exact,)]

    def test_fhir_wrapped_entries_and_non_zero_entry_index(self, v3_con, v3_fixture):
        """Standard FHIR R4 Bundle.entry[].resource wrappers work regardless of entry order."""
        raw_entries = v3_fixture["nodes"]["summary"]["bundle"]["entry"]
        # Put ViewDefinition first, SQLView second, SQLQuery Library LAST, wrapped in entry.resource.
        wrapped = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {"fullUrl": raw_entries[2]["url"], "resource": raw_entries[2]},
                {"fullUrl": raw_entries[1]["url"], "resource": raw_entries[1]},
                {"fullUrl": raw_entries[0]["url"], "resource": raw_entries[0]},
            ],
        }
        expected = sorted(tuple(r) for r in v3_fixture["nodes"]["summary"]["expectedRows"])
        assert sorted(run_sql(v3_con, wrapped)) == expected

    def test_fhir_wrapped_single_view_bundle_runs(self, v3_con, v3_fixture):
        vd = v3_fixture["nodes"]["patients"]["bundle"]["entry"][0]
        wrapped = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [{"fullUrl": vd["url"], "resource": vd}],
        }
        assert sorted(run_sql(v3_con, wrapped)) == [
            ("p1", "1980-01-01"),
            ("p2", "1990-02-02"),
        ]

    def test_resolver_matches_url_then_id_then_full_url_and_versioned_canonical(self, con):
        vd_by_url = {
            "url": "https://ex.org/ViewDefinition/patients",
            "version": "1.0.0",
            "resource": "Patient",
            "select": [{"column": [{"path": "id", "name": "pid"}]}],
        }
        vd_by_id = {
            "id": "pat-id-only",
            "resource": "Patient",
            "select": [{"column": [{"path": "id", "name": "pid"}]}],
        }
        vd_by_full_url = {
            "resource": "Patient",
            "select": [{"column": [{"path": "id", "name": "pid"}]}],
        }
        entry_query = _sqlquery_dict(
            url="https://ex.org/SQLQuery/multi-match",
            sql=(
                "SELECT u.pid, i.pid, f.pid "
                "FROM by_url u JOIN by_id i ON u.pid = i.pid "
                "JOIN by_full f ON u.pid = f.pid"
            ),
            related=[
                {
                    "type": "depends-on",
                    "label": "by_url",
                    "resource": "https://ex.org/ViewDefinition/patients|1.0.0",
                },
                {
                    "type": "depends-on",
                    "label": "by_id",
                    "resource": "pat-id-only",
                },
                {
                    "type": "depends-on",
                    "label": "by_full",
                    "resource": "urn:uuid:vd-full-url-only",
                },
            ],
        )
        bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {"fullUrl": entry_query["url"], "resource": entry_query},
                {"fullUrl": "urn:uuid:other", "resource": vd_by_url},
                {"fullUrl": "urn:uuid:id-wrapper", "resource": vd_by_id},
                {"fullUrl": "urn:uuid:vd-full-url-only", "resource": vd_by_full_url},
            ],
        }
        assert run_sql(con, bundle) == [("p1", "p1", "p1")]

    def test_resolver_prefers_url_over_id_and_full_url(self, con):
        """Canonical url match takes precedence over another entry's id or fullUrl."""
        winner = {
            "url": "shared-key",
            "resource": "Patient",
            "select": [{"column": [{"path": "'from_url'", "name": "src"}]}],
        }
        loser_full_url = {
            "resource": "Patient",
            "select": [{"column": [{"path": "'from_full_url'", "name": "src"}]}],
        }
        loser_id = {
            "id": "shared-key",
            "resource": "Patient",
            "select": [{"column": [{"path": "'from_id'", "name": "src"}]}],
        }
        entry_query = _sqlquery_dict(
            url="https://ex.org/SQLQuery/precedence",
            sql="SELECT src FROM dep",
            related=[{"type": "depends-on", "label": "dep", "resource": "shared-key"}],
        )
        bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {"resource": loser_full_url, "fullUrl": "shared-key"},
                {"resource": loser_id},
                {"resource": winner},
                {"resource": entry_query},
            ],
        }
        assert run_sql(con, bundle) == [("from_url",)]

    def test_resolver_prefers_id_over_full_url(self, con):
        """id match takes precedence over another entry's fullUrl when no url matches."""
        winner_id = {
            "id": "shared-key",
            "resource": "Patient",
            "select": [{"column": [{"path": "'from_id'", "name": "src"}]}],
        }
        loser_full_url = {
            "resource": "Patient",
            "select": [{"column": [{"path": "'from_full_url'", "name": "src"}]}],
        }
        entry_query = _sqlquery_dict(
            url="https://ex.org/SQLQuery/id-over-fullurl",
            sql="SELECT src FROM dep",
            related=[{"type": "depends-on", "label": "dep", "resource": "shared-key"}],
        )
        bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {"resource": loser_full_url, "fullUrl": "shared-key"},
                {"resource": winner_id},
                {"resource": entry_query},
            ],
        }
        assert run_sql(con, bundle) == [("from_id",)]

    def test_bundle_forwards_parameters_source_table_lint_and_fallback_resolver(
        self, con, caplog
    ):
        # Populate custom_fhir with a DISTINCT patient not in `resources` so
        # source_table="custom_fhir" is genuinely proven (REV-136-006).
        con.execute(
            "CREATE TABLE custom_fhir (id VARCHAR, resourceType VARCHAR, "
            "resource JSON, patient_ref VARCHAR)"
        )
        custom_patient = {"resourceType": "Patient", "id": "p_custom"}
        con.execute(
            "INSERT INTO custom_fhir VALUES ('p_custom', 'Patient', ?, 'p_custom')",
            [json.dumps(custom_patient)],
        )
        vd = {
            "url": "https://ex.org/ViewDefinition/p",
            "resource": "Patient",
            "select": [{"column": [{"path": "id", "name": "pid"}]}],
        }
        ext_vd = {
            "url": "https://ex.org/ViewDefinition/ext",
            "resource": "Patient",
            "select": [{"column": [{"path": "id", "name": "pid"}]}],
        }
        query = _sqlquery_dict(
            url="https://ex.org/SQLQuery/param",
            sql="SELECT p.pid FROM p JOIN ext ON p.pid = ext.pid WHERE p.pid = $target",
            params=[{"name": "target", "use": "in", "type": "string"}],
            related=[
                {"type": "depends-on", "label": "p", "resource": vd["url"]},
                {"type": "depends-on", "label": "ext", "resource": ext_vd["url"]},
            ],
        )
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [query, vd]}
        rows = run_sql(
            con,
            bundle,
            parameters={"target": "p_custom"},
            resolver=lambda c: ext_vd if c == ext_vd["url"] else (_ for _ in ()).throw(KeyError(c)),
            source_table="custom_fhir",
        )
        assert rows == [("p_custom",)]

        # One-View Bundle forwards source_table as well.
        view_bundle = {"resourceType": "Bundle", "type": "collection", "entry": [vd]}
        assert run_sql(con, view_bundle, source_table="custom_fhir") == [("p_custom",)]

        # Lint warning fires on Bundle SQLQuery when lint=True, suppressed when lint=False.
        lint_bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [_sqlquery_dict(url="https://ex.org/q-lint", sql="SELECT TOP 1 * FROM t")],
        }
        with caplog.at_level("WARNING", logger="fhir4ds.sqlquery.dispatch"):
            with pytest.raises(duckdb.ParserException):
                run_sql(con, lint_bundle, lint=True)
        assert any("non-duckdb-top" in r.message for r in caplog.records)
        caplog.clear()
        with caplog.at_level("WARNING", logger="fhir4ds.sqlquery.dispatch"):
            with pytest.raises(duckdb.ParserException):
                run_sql(con, lint_bundle, lint=False)
        assert not caplog.records

    @pytest.mark.parametrize("bad_bundle", [
        {"resourceType": "Bundle", "type": "collection"},
        {"resourceType": "Bundle", "type": "collection", "entry": []},
        {"resourceType": "Bundle", "type": "collection", "entry": "not-a-list"},
    ])
    def test_empty_or_missing_entry_rejected(self, con, bad_bundle):
        with pytest.raises(SQLDispatchError, match=r"Bundle\.entry"):
            run_sql(con, bad_bundle)

    @pytest.mark.parametrize("bad_entry", [
        "not-an-object",
        {"fullUrl": "https://ex.org/missing-resource"},
        {"resource": None},
        {"resource": 123},
        {"fullUrl": None, "resource": VIEWDEF_DICT},
        {"fullUrl": 12345, "resource": VIEWDEF_DICT},
        {"fullUrl": "", "resource": VIEWDEF_DICT},
        {"fullUrl": "   ", "resource": VIEWDEF_DICT},
        {"fullUrl": "https://ex.org/has space", "resource": VIEWDEF_DICT},
    ])
    def test_malformed_bundle_entry_names_entry_index(self, con, bad_entry):
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [bad_entry]}
        with pytest.raises(SQLDispatchError, match=r"entry\[0\]"):
            run_sql(con, bundle)

    def test_bundle_with_only_sqlview_and_no_sqlquery_rejected(self, con):
        sv = _sqlview_dict(url="https://ex.org/SQLView/only", sql="SELECT 1")
        bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [sv, {**VIEWDEF_DICT, "url": "https://ex.org/vd"}],
        }
        with pytest.raises(SQLDispatchError, match=r"SQLQuery.*entry\[0\]"):
            run_sql(con, bundle)

    def test_bundle_with_unprofiled_library_rejected(self, con):
        lib = {"resourceType": "Library", "id": "cql-lib", "status": "active"}
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [lib]}
        with pytest.raises(SQLDispatchError, match=r"entry\[0\]"):
            run_sql(con, bundle)

    def test_bundle_with_two_sqlquery_entries_rejected_naming_both(self, con):
        q1 = _sqlquery_dict(url="https://ex.org/SQLQuery/first", sql="SELECT 1")
        q2 = _sqlquery_dict(url="https://ex.org/SQLQuery/second", sql="SELECT 2")
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [q1, q2]}
        with pytest.raises(SQLDispatchError) as excinfo:
            run_sql(con, bundle)
        msg = str(excinfo.value)
        assert "entry[0]" in msg and "entry[1]" in msg
        assert "https://ex.org/SQLQuery/first" in msg
        assert "https://ex.org/SQLQuery/second" in msg

    def test_bundle_with_two_viewdefinitions_and_no_sqlquery_rejected(self, con):
        vd1 = {**VIEWDEF_DICT, "name": "v1", "url": "https://ex.org/vd1"}
        vd2 = {**VIEWDEF_DICT, "name": "v2", "url": "https://ex.org/vd2"}
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [vd1, vd2]}
        with pytest.raises(SQLDispatchError) as excinfo:
            run_sql(con, bundle)
        msg = str(excinfo.value)
        assert "entry[0]" in msg and "entry[1]" in msg

    def test_bundle_with_missing_dependency_canonical_raises_materialization_error(self, con):
        q = _sqlquery_dict(
            url="https://ex.org/SQLQuery/dangling",
            sql="SELECT * FROM missing_dep",
            related=[
                {
                    "type": "depends-on",
                    "label": "missing_dep",
                    "resource": "https://ex.org/ViewDefinition/nope",
                }
            ],
        )
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [q]}
        with pytest.raises(SQLQueryMaterializationError) as excinfo:
            run_sql(con, bundle)
        msg = str(excinfo.value)
        assert "missing_dep" in msg
        assert "https://ex.org/ViewDefinition/nope" in msg

    def test_bundle_with_ambiguous_duplicate_dependency_canonical_fails_loud(self, con):
        dup_url = "https://ex.org/ViewDefinition/dup"
        vd1 = {**VIEWDEF_DICT, "url": dup_url}
        vd2 = {**VIEWDEF_DICT, "url": dup_url}
        q = _sqlquery_dict(
            url="https://ex.org/SQLQuery/uses-dup",
            sql="SELECT * FROM dup",
            related=[{"type": "depends-on", "label": "dup", "resource": dup_url}],
        )
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [q, vd1, vd2]}
        with pytest.raises(SQLQueryMaterializationError) as excinfo:
            run_sql(con, bundle)
        msg = str(excinfo.value)
        assert "dup" in msg
        assert "entry[1]" in msg and "entry[2]" in msg

    def test_bundle_with_dependency_cycle_raises_cycle_error(self, con):
        q = _sqlquery_dict(
            url="https://ex.org/SQLQuery/root",
            sql="SELECT * FROM a",
            related=[{"type": "depends-on", "label": "a", "resource": "https://ex.org/SQLView/a"}],
        )
        a = _sqlview_dict(
            url="https://ex.org/SQLView/a",
            sql="SELECT * FROM b",
            related=[{"type": "depends-on", "label": "b", "resource": "https://ex.org/SQLView/b"}],
        )
        b = _sqlview_dict(
            url="https://ex.org/SQLView/b",
            sql="SELECT * FROM a",
            related=[{"type": "depends-on", "label": "a", "resource": "https://ex.org/SQLView/a"}],
        )
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [q, a, b]}
        with pytest.raises(SQLQueryCycleError, match="Cycle detected"):
            run_sql(con, bundle)

    def test_bundle_self_cycle_and_root_cycle_raise_cycle_error_even_with_fallback(
        self, con
    ):
        """REV-136-001: entry SQLQuery is indexed so self/root cycles never fall through."""
        q_url = "https://ex.org/SQLQuery/self"
        q_self = _sqlquery_dict(
            url=q_url,
            sql="SELECT * FROM self_ref",
            related=[{"type": "depends-on", "label": "self_ref", "resource": q_url}],
        )
        with pytest.raises(SQLQueryCycleError, match="Cycle detected"):
            run_sql(con, {"resourceType": "Bundle", "type": "collection", "entry": [q_self]})

        root_url = "https://ex.org/SQLQuery/root-ring"
        dep_url = "https://ex.org/SQLView/ring-dep"
        q_root = _sqlquery_dict(
            url=root_url,
            sql="SELECT * FROM dep",
            related=[{"type": "depends-on", "label": "dep", "resource": dep_url}],
        )
        v_dep = _sqlview_dict(
            url=dep_url,
            sql="SELECT * FROM back",
            related=[{"type": "depends-on", "label": "back", "resource": root_url}],
        )
        ring_bundle = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [q_root, v_dep],
        }
        with pytest.raises(SQLQueryCycleError, match="Cycle detected"):
            run_sql(con, ring_bundle)

        # Even with a fallback resolver holding an external copy of root_url,
        # the ring must raise SQLQueryCycleError instead of silently executing stale SQL.
        stale_external = _sqlview_dict(url=root_url, sql="SELECT 'STALE_EXTERNAL' AS src")
        with pytest.raises(SQLQueryCycleError, match="Cycle detected"):
            run_sql(con, ring_bundle, resolver=lambda c: stale_external)

    def test_bundle_duplicate_canonical_with_entry_library_fails_loud(self, con):
        """REV-136-001: a dependency sharing entry[0]'s url is ambiguous, never silently resolved."""
        shared = "https://ex.org/SQL/same"
        q = _sqlquery_dict(
            url=shared,
            sql="SELECT * FROM dep",
            related=[{"type": "depends-on", "label": "dep", "resource": shared}],
        )
        sv = _sqlview_dict(url=shared, sql="SELECT 'from_sqlview' AS src")
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [q, sv]}
        with pytest.raises(SQLQueryMaterializationError) as excinfo:
            run_sql(con, bundle)
        msg = str(excinfo.value)
        assert "entry[0]" in msg and "entry[1]" in msg

    def test_bundle_entry_declaring_both_profiles_raises_parse_error(self, con):
        ambiguous_lib = _sqlquery_dict(url="https://ex.org/SQLQuery/both", sql="SELECT 1")
        ambiguous_lib["meta"]["profile"] = [SQLQUERY_PROFILE_CANONICAL, SQLVIEW_PROFILE_CANONICAL]
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": [ambiguous_lib]}
        with pytest.raises(SQLQueryParseError, match="both SQLQuery and SQLView"):
            run_sql(con, bundle)

    def test_manifest_json_string_and_mixed_key_dict_errors(self, con):
        with pytest.raises(SQLDispatchError, match=r"PATH.*JSON string"):
            run_sql(con, '{"views": {"a": "b"}}')
        with pytest.raises(SQLDispatchError, match="not routable"):
            run_sql(con, {1: "a", "b": 2})
