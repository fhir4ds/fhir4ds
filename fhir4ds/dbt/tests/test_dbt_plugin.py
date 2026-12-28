"""The dbt-duckdb plugin: engine registration, staging lifecycle, atomic refresh (PR121-R02/R04).

These tests need ``dbt-duckdb`` (the plugin base class) and skip, saying so, without it.
They use real DuckDB connections and synthetic resources only.
"""

from __future__ import annotations

import pytest

pytest.importorskip("dbt.adapters.duckdb", reason="dbt-duckdb is not installed (fhir4ds-v2[dbt])")

import duckdb

from fhir4ds.dbt.plugin import CANDIDATE_PREFIX, Plugin, quoted_source

PATIENT = '{"resourceType":"Patient","id":"%s"}\n'


def _connection():
    return duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})


def _write(data_dir, name: str, text: str):
    (data_dir / name).write_text(text, encoding="utf-8")


def _plugin(**config) -> Plugin:
    plugin = Plugin.__new__(Plugin)  # BasePlugin.__init__ needs dbt credentials
    plugin.initialize({"source_ndjson": str(_plugin.data_dir / "*.ndjson"), **config})
    return plugin


@pytest.fixture()
def data_dir(tmp_path):
    (tmp_path / "data").mkdir()
    _plugin.data_dir = tmp_path / "data"
    return tmp_path / "data"


def _ids(con, table: str) -> list:
    return sorted(r[0] for r in con.execute(f"select id from {quoted_source(table)[2]}").fetchall())


def _tables(con) -> set:
    return {
        (r[0], r[1])
        for r in con.execute(
            "select table_schema, table_name from information_schema.tables"
        ).fetchall()
    }


def test_engine_is_registered_and_the_first_source_is_staged(data_dir):
    _write(data_dir, "01.ndjson", PATIENT % "old")
    con = _connection()
    _plugin().configure_connection(con)
    assert con.execute(
        "select count(*) from duckdb_functions() where function_name = 'fhirpath'"
    ).fetchone() == (1,)
    assert _ids(con, "resources") == ["old"]


def test_a_malformed_later_file_leaves_the_previous_snapshot_intact(data_dir):
    _write(data_dir, "01.ndjson", PATIENT % "old")
    con = _connection()
    plugin = _plugin()
    plugin.configure_connection(con)
    _write(data_dir, "01.ndjson", PATIENT % "new")
    _write(data_dir, "02.ndjson", "invalid")
    with pytest.raises(ValueError, match="Malformed JSON"):
        plugin.configure_connection(con)
    assert _ids(con, "resources") == ["old"], "the failed refresh must not publish anything"
    assert not [
        t for t in _tables(con) if t[1].startswith(CANDIDATE_PREFIX)
    ], "candidate cleaned up"


def test_a_retired_file_and_an_unchanged_reload(data_dir):
    _write(data_dir, "01.ndjson", PATIENT % "old")
    con = _connection()
    plugin = _plugin()
    plugin.configure_connection(con)
    _write(data_dir, "02.ndjson", PATIENT % "later")
    plugin.configure_connection(con)
    assert _ids(con, "resources") == ["later", "old"]
    (data_dir / "02.ndjson").unlink()  # the file set is listed at refresh time
    plugin.configure_connection(con)
    assert _ids(con, "resources") == ["old"]
    plugin.configure_connection(con)
    assert _ids(con, "resources") == ["old"], "identical input loads identically"


def test_a_successful_replacement_removes_omitted_rows(data_dir):
    _write(data_dir, "01.ndjson", PATIENT % "a")
    _write(data_dir, "02.ndjson", PATIENT % "b")
    con = _connection()
    plugin = _plugin()
    plugin.configure_connection(con)
    assert _ids(con, "resources") == ["a", "b"]
    (data_dir / "02.ndjson").unlink()
    plugin.configure_connection(con)
    assert _ids(con, "resources") == ["a"]


def test_refresh_runs_only_for_build_commands(data_dir, monkeypatch):
    _write(data_dir, "01.ndjson", PATIENT % "old")
    con = _connection()
    plugin = _plugin()
    plugin.configure_connection(con)
    _write(data_dir, "01.ndjson", PATIENT % "new")

    class _Flags:
        WHICH = "debug"

    import dbt.flags

    monkeypatch.setattr(dbt.flags, "get_flags", lambda: _Flags())
    plugin.configure_connection(con)
    assert _ids(con, "resources") == ["old"], "a diagnostic command must not touch the source"
    _Flags.WHICH = "run"
    plugin.configure_connection(con)
    assert _ids(con, "resources") == ["new"]


@pytest.mark.parametrize(
    ("source_table", "expected"),
    [
        ("resources", ("main", "resources")),
        ("fhir_input", ("main", "fhir_input")),
        ("raw.fhir", ("raw", "fhir")),
        ("select", ("main", "select")),
    ],
)
def test_the_source_table_identity_is_honoured(data_dir, source_table, expected):
    _write(data_dir, "01.ndjson", PATIENT % "x")
    con = _connection()
    con.execute("create table resources (id varchar)")  # unrelated sentinel
    con.execute("insert into resources values ('sentinel')")
    _plugin(source_table=source_table).configure_connection(con)
    schema, table = expected
    assert _ids(con, f"{schema}.{table}") == ["x"]
    assert expected in _tables(con)
    if source_table != "resources":
        assert con.execute("select id from resources").fetchall() == [
            ("sentinel",)
        ], "sentinel untouched"
    columns = [
        d[0]
        for d in con.execute(
            f"select * from {quoted_source(f'{schema}.{table}')[2]} limit 0"
        ).description
    ]
    assert columns == ["id", "resourceType", "resource", "patient_ref"], "the loader's normal shape"


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"source_table": "raw.fhir.x"}, "source_table"),
        ({"source_table": "res;drop"}, "source_table"),
        ({"source_table": "a.b c"}, "source_table"),
        ({"engine": "sql"}, "engine"),
    ],
    ids=["three-parts", "not-identifier", "space", "unknown-engine"],
)
def test_invalid_plugin_configuration_is_refused(data_dir, config, message):
    with pytest.raises(ValueError, match=message):
        _plugin(**config)


def test_a_glob_that_matches_nothing_fails_and_keeps_the_old_data(data_dir):
    _write(data_dir, "01.ndjson", PATIENT % "old")
    con = _connection()
    plugin = _plugin()
    plugin.configure_connection(con)
    empty = data_dir.parent / "empty"
    empty.mkdir()
    plugin = Plugin.__new__(Plugin)
    plugin.initialize({"source_ndjson": str(empty / "*.ndjson")})
    with pytest.raises(FileNotFoundError, match="matches no file"):
        plugin.configure_connection(con)
    assert _ids(con, "resources") == ["old"]


def test_without_source_ndjson_nothing_is_staged_and_nothing_is_dropped(data_dir):
    con = _connection()
    con.execute("create table resources (id varchar)")
    con.execute("insert into resources values ('external')")
    plugin = Plugin.__new__(Plugin)
    plugin.initialize({})
    plugin.configure_connection(con)
    assert con.execute("select id from resources").fetchall() == [("external",)]


def test_the_staging_prefix_collision_is_checked_against_the_current_schema(data_dir):
    """The candidate table is created unqualified (in the CURRENT schema); a
    source table of that name there would be dropped by the staging itself."""
    _write(data_dir, "01.ndjson", PATIENT % "x")
    con = _connection()
    source = f"{CANDIDATE_PREFIX}t"
    con.execute(f'create schema "s"')
    con.execute(f'create table "s"."{source}" (id varchar)')
    con.execute(f"""insert into "s"."{source}" values ('sentinel')""")
    con.execute("set search_path = 's'")
    with pytest.raises(ValueError, match="collides with the staging prefix"):
        _plugin(source_table=f"s.{source}").configure_connection(con)
    assert con.execute(f'select id from "s"."{source}"').fetchall() == [("sentinel",)]


def test_the_same_name_in_another_schema_is_not_a_collision(data_dir):
    _write(data_dir, "01.ndjson", PATIENT % "x")
    con = _connection()
    source = f"{CANDIDATE_PREFIX}t"
    con.execute(f'create schema "s"')
    con.execute(f'create table "s"."{source}" (id varchar)')
    # the connection's current schema is ``main``: the candidate lands there, not in ``s``
    _plugin(source_table=f"s.{source}").configure_connection(con)
    assert _ids(con, f"s.{source}") == ["x"]
