"""PR124-R05: the capture's ``PREPARE`` never touches a prepared statement the caller
already had, and deallocates only - and exactly - the one it made (INV-2, ADR 0014)."""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.profile import capture as capture_module
from fhir4ds.profile.capture import PLAN_NAME, capture_profile
from fhir4ds.profile.schema import Profile

from .test_capture import _TINY_IDENTITY, TRIVIAL_CQL
from .test_schema import assert_every_number_is_labelled


def _connection() -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    connection.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)")
    connection.execute(
        "INSERT INTO resources VALUES (?, ?, ?, ?)",
        ["p1", "Patient", '{"resourceType":"Patient","id":"p1","gender":"female"}', "p1"],
    )
    connection.execute("CREATE TABLE caller_table AS SELECT 5 AS n")
    return connection


def _capture(connection: duckdb.DuckDBPyConnection, repeats: int = 0) -> Profile:
    return capture_profile(
        connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
        populations={"IP": "IP"}, patient_ids=["p1"], repeats=repeats,
    )


def _prepared(connection: duckdb.DuckDBPyConnection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM duckdb_prepared_statements()").fetchall()}


def _assert_caller_intact(connection: duckdb.DuckDBPyConnection) -> None:
    assert connection.execute(f"EXECUTE {PLAN_NAME}").fetchall() == [(42,)]
    assert connection.execute("SELECT n FROM caller_table").fetchall() == [(5,)]
    assert connection.execute("SELECT current_setting('threads') IS NOT NULL").fetchall() == [(True,)]


def test_a_callers_prepared_statement_of_the_old_fixed_name_survives() -> None:
    """Acceptance: a pre-existing prepared statement of the old fixed name survives a capture
    (values equal before/after); caller statements, settings and tables survive."""
    connection = _connection()
    try:
        connection.execute(f"PREPARE {PLAN_NAME} AS SELECT 42 AS old")
        before = connection.execute(f"EXECUTE {PLAN_NAME}").fetchall()
        profile = _capture(connection)
        assert profile.error is None
        assert connection.execute(f"EXECUTE {PLAN_NAME}").fetchall() == before
        _assert_caller_intact(connection)
        name = profile.identity.run.prepared_statement
        assert name and name != PLAN_NAME
        assert name not in _prepared(connection), "the capture's own statement is deallocated"
        assert profile.identity.run.prepared_statement_cleanup == "deallocated"
        # The recorded prefix is the one that ran, and the statement body is behind it unchanged.
        prefix = profile.identity.run.execution_prefixes["plan"]
        assert prefix == f"PREPARE {capture_module.quote_identifier(name)} AS "
        assert prefix.endswith(" AS ")
        assert_every_number_is_labelled(profile)
        assert Profile.from_dict(profile.to_dict()) == profile
    finally:
        connection.close()


def test_a_free_connection_keeps_the_documented_name_and_repeated_captures_do_not_pile_up() -> None:
    connection = _connection()
    try:
        names = []
        for _ in range(3):
            profile = _capture(connection, repeats=1)
            assert profile.error is None
            names.append(profile.identity.run.prepared_statement)
        assert names == [PLAN_NAME, PLAN_NAME, PLAN_NAME]
        assert _prepared(connection) == set()
    finally:
        connection.close()


def test_prepare_failure_deallocates_nothing_of_the_caller_and_is_recorded() -> None:
    """Acceptance: prepare failure - the caller's statements stay and the artifact says so."""
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})  # no resources table
    try:
        connection.execute(f"PREPARE {PLAN_NAME} AS SELECT 42 AS old")
        profile = _capture(connection)
        assert profile.error is not None and profile.error.stage == "plan"
        assert profile.identity.run.prepared_statement not in ("", PLAN_NAME)
        assert profile.identity.run.prepared_statement_cleanup == (
            "nothing to deallocate: PREPARE left no statement"
        )
        assert connection.execute(f"EXECUTE {PLAN_NAME}").fetchall() == [(42,)]
        assert _prepared(connection) == {PLAN_NAME}
    finally:
        connection.close()


def test_an_injected_cleanup_failure_is_recorded_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """Acceptance: injected cleanup failure - recorded in the artifact, not raised, not swallowed."""
    real = capture_module._execute

    def refusing(connection: duckdb.DuckDBPyConnection, sql: str, parameters: list | None = None):
        if sql.startswith("DEALLOCATE"):
            raise duckdb.Error("DEALLOCATE refused")
        return real(connection, sql, parameters)

    monkeypatch.setattr(capture_module, "_execute", refusing)
    connection = _connection()
    try:
        profile = _capture(connection)
        assert profile.error is None
        cleanup = profile.identity.run.prepared_statement_cleanup
        assert "DEALLOCATE refused" in cleanup and "Error" in cleanup
        assert profile.identity.run.prepared_statement in _prepared(connection)
    finally:
        connection.close()


def test_the_caller_is_refused_when_every_candidate_name_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    """Explicit refusal before any mutation when no free name can be allocated."""
    real = capture_module.PLAN_NAME_ATTEMPTS
    monkeypatch.setattr(capture_module, "PLAN_NAME_ATTEMPTS", 2)
    connection = _connection()
    try:
        for name in (PLAN_NAME, f"{PLAN_NAME}_2"):
            connection.execute(f"PREPARE {name} AS SELECT 42 AS old")
        profile = _capture(connection)
        assert profile.error is not None and profile.error.stage == "plan"
        assert "prepared-statement name" in profile.error.message
        assert profile.identity.run.prepared_statement == ""
        assert _prepared(connection) == {PLAN_NAME, f"{PLAN_NAME}_2"}
        for name in (PLAN_NAME, f"{PLAN_NAME}_2"):
            assert connection.execute(f"EXECUTE {name}").fetchall() == [(42,)]
    finally:
        connection.close()
    assert real > 2


def test_sent_text_carries_the_quoted_name_and_an_unchanged_body(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    real = capture_module._execute

    def recording(
        connection: duckdb.DuckDBPyConnection, sql: str, parameters: list | None = None
    ) -> duckdb.DuckDBPyConnection:
        sent.append(sql)
        return real(connection, sql, parameters)

    monkeypatch.setattr(capture_module, "_execute", recording)
    connection = _connection()
    try:
        connection.execute(f"PREPARE {PLAN_NAME} AS SELECT 42 AS old")
        profile = _capture(connection)
    finally:
        connection.close()
    name = profile.identity.run.prepared_statement
    prefix = profile.identity.run.execution_prefixes["plan"]
    assert sent.count(prefix + profile.sql) == 1
    assert f"DEALLOCATE {capture_module.quote_identifier(name)}" in sent
    assert [s for s in sent if s.startswith("DEALLOCATE")] == [f"DEALLOCATE {capture_module.quote_identifier(name)}"]
    assert not [s for s in sent if s.startswith("DEALLOCATE") and name not in s]


# -- PR124-R2-002 / R2-009 ------------------------------------------------------------------


@pytest.mark.parametrize("spelling", ["_Fhir4ds_Profile", "_FHIR4DS_PROFILE", "_FHIR4DS_profile"])
def test_a_callers_statement_in_another_case_of_the_fixed_name_survives_repeated_captures(
    spelling: str,
) -> None:
    """PR124-R2-002: DuckDB resolves prepared-statement names case-insensitively while the
    catalog reports them as written. ``_Fhir4ds_Profile`` was replaced by the capture's
    statement and never deallocated (the lower-case name was "not there")."""
    connection = _connection()
    try:
        connection.execute(f"PREPARE {spelling} AS SELECT 42 AS old")
        assert _prepared(connection) == {spelling}
        for _ in range(2):
            profile = _capture(connection, repeats=1)
            assert profile.error is None
            name = profile.identity.run.prepared_statement
            assert name is not None and name != PLAN_NAME  # the caller's name is taken, in any case
            assert _prepared(connection) == {spelling}, _prepared(connection)
            assert connection.execute(f"EXECUTE {spelling}").fetchall() == [(42,)]
            assert profile.identity.run.prepared_statement_cleanup == "deallocated"
    finally:
        connection.close()


def test_the_allocation_never_picks_a_case_variant_of_a_taken_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_FHIR4DS_PROFILE_2`` on the connection: the capture must skip candidate 2 as well."""
    connection = _connection()
    try:
        for spelling in ("_FHIR4DS_PROFILE", "_fhir4ds_profile_2"):
            connection.execute(f"PREPARE {spelling} AS SELECT 42 AS old")
        profile = _capture(connection, repeats=1)
        name = profile.identity.run.prepared_statement
        assert name == f"{PLAN_NAME}_3"
        assert _prepared(connection) == {"_FHIR4DS_PROFILE", "_fhir4ds_profile_2"}
    finally:
        connection.close()


def test_an_exception_after_prepare_still_deallocates_the_capture_s_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR124-R2-009: an exception between PREPARE and the end of the run (here raised by the
    raw execution, which is not a duckdb.Error the capture records) used to leave the
    capture's statement on the caller's connection."""
    def explode(self: object, *args: object, **kwargs: object) -> None:
        raise RuntimeError("injected after PREPARE")

    monkeypatch.setattr(capture_module._Capture, "_execute_repeats", explode, raising=True)
    connection = _connection()
    try:
        with pytest.raises(RuntimeError, match="injected after PREPARE"):
            _capture(connection, repeats=1)
        assert _prepared(connection) == set(), _prepared(connection)
    finally:
        connection.close()
