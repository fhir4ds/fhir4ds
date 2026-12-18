"""``BCDASource`` against a real DuckDB and the local stub (FHIR4-138 §6).

The referee for "the connector lands BCDA data correctly" is the SAME question
the real sandbox answered (design §1.1): rows by type, a ``patient_ref`` on
every row, and a re-run that does not duplicate.
"""

from __future__ import annotations

import logging

import duckdb
import pytest

from fhir4ds.sources.bcda.errors import BCDAConfigError, BCDAPartialError
from fhir4ds.sources.bcda.source import BCDASource
from fhir4ds.sources.bcda.types import BCDACredentials

from ._stub import (
    COVERAGE_LINES,
    EOB_LINES,
    NOT_FOUND_ERROR_LINES,
    PATIENT_LINES,
    WARNING_LINES,
    BCDAStubServer,
    StubScript,
)


def _source(server: BCDAStubServer, **overrides) -> BCDASource:
    """A source pointed at the stub. Syncs on register unless told otherwise."""

    clock_state = {}

    def make_client(**kw):
        client = server.make_client(**kw)
        clock_state["client"] = client
        return client

    overrides.setdefault("sync_on_register", True)
    source = BCDASource(
        credentials=BCDACredentials(client_id="stub-id", client_secret="stub-secret"),
        client=None,
        **overrides,
    )
    # the client must point at the stub
    client = server.make_client()
    object.__setattr__(source, "client", client)
    return source


def _counts(con) -> dict[str, int]:
    return dict(
        con.execute("SELECT resourceType, count(*) FROM resources GROUP BY 1 ORDER BY 1").fetchall()
    )


# ---------------------------------------------------------------------------
# the happy path
# ---------------------------------------------------------------------------


def test_register_syncs_lands_every_type_and_mounts_a_valid_view():
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server)
        source.register(con)

        assert _counts(con) == {
            "Coverage": len(COVERAGE_LINES),
            "ExplanationOfBenefit": len(EOB_LINES),
            "Patient": len(PATIENT_LINES),
        }
        report = source.last_report
        assert report.total_rows == len(PATIENT_LINES) + len(COVERAGE_LINES) + len(EOB_LINES)
        assert report.transaction_time == "2026-12-11T00:00:00Z"
        assert report.environment == "sandbox"
        assert report.error_report is not None and report.error_report.is_empty

        # every row is attributed to a patient — Coverage through `beneficiary`
        assert con.execute(
            "SELECT count(*) FROM resources WHERE patient_ref IS NULL"
        ).fetchone()[0] == 0
        # the query the card's acceptance names
        assert (
            con.execute(
                "SELECT count(*) FROM resources WHERE resourceType = 'ExplanationOfBenefit'"
            ).fetchone()[0]
            == len(EOB_LINES)
        )


def test_a_viewdefinition_runs_over_the_synced_data():
    """The card's 'one existing ViewDefinition runs over the result'.

    Uses the public generator exactly as the viewdef docs do: a ViewDefinition
    over ``Patient``, generated with ``source_table='resources'`` — the view this
    adapter mounts — with no connector-specific SQL anywhere.
    """
    import fhir4ds
    from fhir4ds.viewdef import SQLGenerator, parse_view_definition

    with BCDAStubServer() as server:
        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        fhir4ds.register(con)  # the generated SQL uses the fhirpath UDFs, as always
        _source(server).register(con)

        view = parse_view_definition(
            {
                "resource": "Patient",
                "select": [
                    {"column": [{"path": "id", "name": "pid"}, {"path": "gender", "name": "gender"}]}
                ],
            }
        )
        sql = SQLGenerator(source_table="resources").generate(view)
        rows = con.execute(sql).fetchall()
        assert len(rows) == len(PATIENT_LINES)
        assert {row[1] for row in rows} == {"female"}


def test_re_running_the_same_window_does_not_duplicate():
    """Card acceptance: `_since` re-sends full histories, so the load must upsert."""
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server, resource_types=["Patient"])
        source.register(con)
        first = _counts(con)
        source.sync(con)
        source.sync(con)
        assert _counts(con) == first


def test_since_and_type_are_sent_to_cms():
    with BCDAStubServer() as server:
        con = duckdb.connect()
        _source(server, resource_types=["Patient", "Coverage"], since="2026-12-01T00:00:00.000+00:00").register(con)
        assert server.state.last_start_query["_type"] == ["Patient,Coverage"]
        assert server.state.last_start_query["_since"] == ["2026-12-01T00:00:00.000+00:00"]


def test_resume_skips_start_and_polls_the_known_job():
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server, resume_job_id="4242")
        report = source.sync(con)
        assert server.state.start_requests == 0, "resume must not start a new export"
        assert report.resumed is True
        assert report.job_id == "4242"


def test_a_custom_table_name_is_quoted_and_the_view_still_validates():
    with BCDAStubServer() as server:
        con = duckdb.connect()
        _source(server, table_name="bcda_claims").register(con)
        assert con.execute("SELECT count(*) FROM bcda_claims").fetchone()[0] > 0
        assert con.execute("SELECT count(*) FROM resources").fetchone()[0] > 0


def test_the_backing_table_cannot_be_named_resources():
    """The adapter mounts a VIEW called 'resources' over the backing table."""
    with BCDAStubServer() as server:
        with pytest.raises(BCDAConfigError, match="must not be 'resources'"):
            _source(server, table_name="resources")


def test_unregister_drops_the_view_and_leaves_the_table():
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server)
        source.register(con)
        source.unregister(con)
        with pytest.raises(duckdb.CatalogException):
            con.execute("SELECT * FROM resources")
        # the backing table is intact, so re-registering needs no new sync
        assert con.execute("SELECT count(*) FROM bcda_resources").fetchone()[0] > 0
        source.register(con)
        assert con.execute("SELECT count(*) FROM resources").fetchone()[0] > 0


def test_supports_incremental_is_true():
    with BCDAStubServer() as server:
        assert _source(server).supports_incremental() is True


# ---------------------------------------------------------------------------
# the partial-error policy  (design §3.3 / D-004 — severity decides)
# ---------------------------------------------------------------------------


def test_errors_with_severity_error_raise_by_default_and_load_nothing():
    with BCDAStubServer(StubScript(error_files=[NOT_FOUND_ERROR_LINES])) as server:
        con = duckdb.connect()
        source = _source(server)
        with pytest.raises(BCDAPartialError) as excinfo:
            source.sync(con)
        err = excinfo.value
        # it NAMES the file(s) and the counts
        assert "error-0.ndjson" in str(err)
        assert "6 x error/not-found" in str(err)
        assert "Nothing was loaded" in str(err)
        assert err.report.has_blocking_errors
        # and nothing was: no table was created, because the policy runs before any download
        assert (
            con.execute(
                "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'bcda_resources'"
            ).fetchone()[0]
            == 0
        )
        assert server.state.download_requests == 0


def test_warn_policy_loads_the_complete_files_and_reports_the_errors(caplog):
    with BCDAStubServer(StubScript(error_files=[NOT_FOUND_ERROR_LINES])) as server:
        con = duckdb.connect()
        source = _source(server, on_partial_error="warn")
        with caplog.at_level(logging.WARNING, logger="fhir4ds.sources.bcda.source"):
            report = source.sync(con)
        assert report.total_rows > 0
        assert report.error_report.has_blocking_errors
        assert any("error/not-found" in message for message in caplog.messages)


def test_warning_only_error_files_load_with_the_report_attached():
    """The sandbox's routine `warnings-and-info` file must not block a load."""
    with BCDAStubServer(StubScript(error_files=[WARNING_LINES])) as server:
        con = duckdb.connect()
        source = _source(server)  # default policy: raise
        report = source.sync(con)
        assert report.total_rows > 0
        assert report.error_report is not None
        assert not report.error_report.has_blocking_errors
        assert report.error_report.issue_counts == {("warning", "processing"): 1}


def test_there_is_no_ignore_policy():
    with BCDAStubServer() as server:
        with pytest.raises(BCDAConfigError, match="no 'ignore'"):
            _source(server, on_partial_error="ignore")


def test_an_error_file_that_cannot_be_read_raises_under_both_policies():
    """An unreadable error report is never a green light (design D-004)."""
    from fhir4ds.sources.bcda.errors import BCDATransportError

    script = StubScript(error_files=[NOT_FOUND_ERROR_LINES])
    with BCDAStubServer(script) as server:
        con = duckdb.connect()
        source = _source(server, on_partial_error="warn")
        # repoint the error URL at a path the server 404s. It must stay on the
        # API host: an off-host URL is refused earlier, by the token guard, and
        # this test is about an unreadable error report, not about that guard.
        original = source.client.fetch_error_report

        def sabotaged(manifest):
            from dataclasses import replace

            broken = replace(
                manifest, error=({"type": "OperationOutcome", "url": f"{server.base}/nope"},)
            )
            return original(broken)

        object.__setattr__(source.client, "fetch_error_report", sabotaged)
        with pytest.raises(BCDATransportError, match="could not be fetched"):
            source.sync(con)


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------


def test_a_bad_environment_a_bad_policy_and_a_bad_table_name_are_typed_errors():
    creds = BCDACredentials(client_id="id", client_secret="secret")
    with pytest.raises(BCDAConfigError, match="unknown BCDA environment"):
        BCDASource(credentials=creds, environment="staging")
    with pytest.raises(BCDAConfigError, match="on_partial_error"):
        BCDASource(credentials=creds, on_partial_error="whatever")
    with pytest.raises(BCDAConfigError, match="valid SQL identifier"):
        BCDASource(credentials=creds, table_name="claims; DROP TABLE x")
    with pytest.raises(BCDAConfigError, match="at least one resource type"):
        BCDASource(credentials=creds, resource_types=())


def test_production_logs_that_it_is_untested(caplog):
    with BCDAStubServer() as server:
        source = _source(server)
        object.__setattr__(source, "environment", "production")
        with caplog.at_level(logging.WARNING, logger="fhir4ds.sources.bcda.source"):
            source._warn_production_once()
            source._warn_production_once()
    assert sum("UNTESTED" in message for message in caplog.messages) == 1


def test_an_export_with_no_output_files_is_a_successful_no_op():
    """*(measured)* `_since = <previous transactionTime>` answers `output: []`.

    That is a complete export of zero resources — "nothing changed" — and must
    leave the table exactly as it was rather than raising.
    """
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server)
        source.register(con)  # syncs, then mounts the view the counts are read from
        first = source.last_report
        before = _counts(con)

        server.script.empty_output = True
        server.script.polls_in_progress = 0
        second = source.sync(con, since=first.transaction_time)

        assert second.total_rows == 0
        assert second.rows_by_type == {}
        assert second.transaction_time == first.transaction_time
        assert _counts(con) == before, "a no-op sync must not modify the table"
        assert server.state.download_requests == len(first.files)


def test_an_empty_export_still_runs_the_error_policy():
    """An `output: []` manifest can carry error files; they still decide the outcome."""
    with BCDAStubServer(StubScript(error_files=[NOT_FOUND_ERROR_LINES])) as server:
        con = duckdb.connect()
        source = _source(server)
        server.script.empty_output = True
        with pytest.raises(BCDAPartialError, match="Nothing was loaded"):
            source.sync(con)


# ---------------------------------------------------------------------------
# register() is a mount, not a download  (review R-138-02)
# ---------------------------------------------------------------------------


def test_register_does_no_network_by_default():
    """``create_connection(source=...)`` is a local mount for every adapter.

    For BCDA that cannot be taken for granted — mounting could hide an export —
    so the default is explicit: no request leaves the machine.
    """
    from fhir4ds.sources.bcda.client import BCDAClient

    calls: list[tuple] = []

    class NoNetwork:
        def request(self, method, url, **kwargs):
            calls.append((method, url))
            raise AssertionError(f"register() made a network call: {method} {url}")

    source = BCDASource(
        credentials=BCDACredentials(client_id="id", client_secret="s"),
        client=BCDAClient(credentials=BCDACredentials(client_id="id", client_secret="s"), transport=NoNetwork()),
    )
    con = duckdb.connect()
    source.register(con)
    assert calls == []
    # an empty view with the contract's columns, not an error
    assert con.execute("SELECT count(*) FROM resources").fetchone()[0] == 0
    assert [row[0] for row in con.execute("DESCRIBE resources").fetchall()] == [
        "id",
        "resourceType",
        "resource",
        "patient_ref",
    ]


def test_register_does_not_resync_because_a_table_is_empty():
    """An empty table is a real outcome (an export can return nothing), not 'never synced'."""
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server, sync_on_register=True)
        source.register(con)
        assert server.state.start_requests == 1
        # empty the backing table, as an export with no matching data would leave it
        con.execute("DELETE FROM bcda_resources")
        source.register(con)
        assert server.state.start_requests == 1, "an empty table must not trigger a re-download"


def test_sync_on_register_is_opt_in_and_syncs_once():
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server, sync_on_register=True)
        source.register(con)
        assert server.state.start_requests == 1
        source.register(con)  # the table exists: no second export
        assert server.state.start_requests == 1


# ---------------------------------------------------------------------------
# kept download files are PHI: the mode is a guarantee, not an inheritance
# ---------------------------------------------------------------------------


def test_kept_files_are_0600_in_a_0700_directory(tmp_path):
    """Production downloads are real Medicare claims, so the mode is enforced.

    ``mkdir(mode=0o700)`` only applies at creation and is subject to the umask,
    and ``shutil.copy`` preserves whatever mode the source happened to have.
    Both are implementation details; the chmod calls make the promise explicit.
    """
    import stat

    keep = tmp_path / "kept"
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server, keep_files_dir=keep)
        source.sync(con)

    kept = sorted(keep.iterdir())
    assert kept, "the files were kept"
    assert stat.S_IMODE(keep.stat().st_mode) == 0o700
    assert {stat.S_IMODE(p.stat().st_mode) for p in kept} == {0o600}


def test_an_already_loose_keep_directory_is_tightened(tmp_path):
    """A directory the caller pre-created as world-readable must not stay that way."""
    import os
    import stat

    keep = tmp_path / "loose"
    keep.mkdir(mode=0o755)
    os.chmod(keep, 0o755)
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server, keep_files_dir=keep)
        source.sync(con)

    assert stat.S_IMODE(keep.stat().st_mode) == 0o700, "the directory was tightened before PHI landed"


# ---------------------------------------------------------------------------
# review R-138-05 (independent review, HIGH): the export is ONE unit
# ---------------------------------------------------------------------------


def _rows(con) -> int:
    return con.execute("SELECT count(*) FROM bcda_resources").fetchone()[0]


def test_a_failing_file_rolls_back_the_whole_export():
    """A multi-file export that fails on its LAST file must land nothing.

    ``strict=True`` is all-or-nothing per FILE, which is not enough: one resource
    type routinely spans several files, and the patients/Coverage precede the
    claims. Before the batch transaction, the earlier files stayed committed, so
    a measure scored a population that was missing part of its claims - plausible
    and wrong, the worst failure class here.
    """
    script = StubScript(
        outputs={
            "Patient": [PATIENT_LINES],
            "Coverage": [COVERAGE_LINES],
            # the last file is truncated mid-JSON, as a corrupt download would be
            "ExplanationOfBenefit": [EOB_LINES[:1], ['{"resourceType": "Explanat']],
        }
    )
    with BCDAStubServer(script) as server:
        con = duckdb.connect()
        source = _source(server)
        with pytest.raises(ValueError):
            source.sync(con)
    assert (
        con.execute(
            "SELECT count(*) FROM duckdb_tables() "
            "WHERE database_name = current_database() "
            "AND schema_name = current_schema() AND table_name = 'bcda_resources'"
        ).fetchone()[0]
        == 0
    ), "a failed initial batch must roll back table creation too, not leave an empty table"


def test_a_failed_batch_keeps_the_rows_that_were_already_there():
    """Rollback restores the table's PREVIOUS contents, it does not empty it."""
    good = StubScript()
    broken = StubScript(
        outputs={"ExplanationOfBenefit": [EOB_LINES[:1], ["not json at all"]]}
    )
    con = duckdb.connect()
    with BCDAStubServer(good) as server:
        _source(server).sync(con)
    before = _rows(con)
    assert before > 0

    with BCDAStubServer(broken) as server:
        with pytest.raises(ValueError):
            _source(server).sync(con)
    assert _rows(con) == before, "the failed batch neither added nor removed rows"


def test_a_batch_can_join_a_transaction_the_caller_owns():
    """DuckDB has no nested transactions, so ownership is passed in, not probed.

    A FAILED ``BEGIN`` does not merely return an error - it ABORTS the caller's
    transaction (measured), so ``transaction=False`` is the explicit way to land
    an export inside someone else's unit of work.
    """
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server)
        con.execute("BEGIN TRANSACTION")
        source.sync(con, transaction=False)
        con.execute("ROLLBACK")
    # Everything the sync did is gone, table creation included: the caller's
    # ROLLBACK owns the unit of work and the export stayed inside it.
    assert con.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'bcda_resources'"
    ).fetchone()[0] == 0


def test_syncing_inside_a_callers_transaction_fails_with_guidance():
    """The default must not silently abandon the all-or-nothing guarantee."""
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server)
        con.execute("BEGIN TRANSACTION")
        with pytest.raises(BCDAConfigError) as caught:
            source.sync(con)
    assert "transaction=False" in str(caught.value)


@pytest.mark.parametrize(
    "bad_types",
    ["Patient", (), ("",), ("Patient", ""), ("Patient", "   "), ("patient",), ("Patient;DROP",)],
)
def test_source_rejects_malformed_resource_types(bad_types):
    creds = BCDACredentials(client_id="id", client_secret="secret")
    with pytest.raises(BCDAConfigError):
        BCDASource(credentials=creds, resource_types=bad_types)


def test_source_normalizes_whitespace_around_valid_resource_types():
    creds = BCDACredentials(client_id="id", client_secret="secret")
    source = BCDASource(credentials=creds, resource_types=[" Patient ", "Coverage"])
    assert source.resource_types == ("Patient", "Coverage")


def test_register_checks_table_existence_in_current_schema_only():
    """A same-named table in another schema must not hide a missing table in the current schema."""
    creds = BCDACredentials(client_id="id", client_secret="secret")
    con = duckdb.connect()
    con.execute("CREATE SCHEMA other")
    con.execute("CREATE TABLE other.bcda_resources (x INT)")
    source = BCDASource(credentials=creds, sync_on_register=False)
    source.register(con)
    assert con.execute(
        "SELECT count(*) FROM duckdb_tables() "
        "WHERE database_name = current_database() "
        "AND schema_name = current_schema() AND table_name = 'bcda_resources'"
    ).fetchone()[0] == 1
    assert con.execute("SELECT count(*) FROM resources").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# v0.0.30 Track 4 remediation regressions
# ---------------------------------------------------------------------------


def test_temp_dir_is_cleaned_up_even_when_keep_files_dir_is_set(tmp_path, monkeypatch):
    """QA-D06-001: PHI temp directories must never leak in TMPDIR when keep_files_dir is set."""
    import tempfile

    scratch_tmp = tmp_path / "tmpdir"
    scratch_tmp.mkdir()
    keep = tmp_path / "kept"
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_tmp))

    # Success path
    with BCDAStubServer() as server:
        con = duckdb.connect()
        _source(server, keep_files_dir=keep).sync(con)
    assert list(scratch_tmp.glob("fhir4ds-bcda-*")) == []
    assert list(keep.iterdir()), "kept files were copied to keep_files_dir"

    # Failure path (corrupt NDJSON triggers rollback)
    broken = StubScript(outputs={"Patient": [["not valid json"]]})
    with BCDAStubServer(broken) as server:
        con = duckdb.connect()
        with pytest.raises(ValueError):
            _source(server, keep_files_dir=keep).sync(con)
    assert list(scratch_tmp.glob("fhir4ds-bcda-*")) == []


def test_empty_initial_export_with_sync_on_register_mounts_valid_empty_view():
    """QA-D06-002(a): output: [] on initial register(sync_on_register=True) creates an empty table."""
    with BCDAStubServer(StubScript(empty_output=True, polls_in_progress=0)) as server:
        con = duckdb.connect()
        source = _source(server, sync_on_register=True)
        source.register(con)
        assert con.execute("SELECT count(*) FROM resources").fetchone()[0] == 0
        assert source.last_report is not None and source.last_report.total_rows == 0
        assert server.state.start_requests == 1
        # Second register sees the empty backing table and does not re-sync
        source.register(con)
        assert server.state.start_requests == 1


def test_failed_initial_sync_on_register_does_not_block_retry():
    """QA-D06-002(b): rolling back a failed initial sync leaves no table so retry succeeds."""
    broken = StubScript(outputs={"Patient": [PATIENT_LINES], "Coverage": [["bad json"]]})
    con = duckdb.connect()
    with BCDAStubServer(broken) as server:
        with pytest.raises(ValueError):
            _source(server, sync_on_register=True).register(con)
    assert (
        con.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE table_name = 'bcda_resources'"
        ).fetchone()[0]
        == 0
    )

    with BCDAStubServer() as server:
        source = _source(server, sync_on_register=True)
        source.register(con)
        assert server.state.start_requests == 1
        assert con.execute("SELECT count(*) FROM resources").fetchone()[0] > 0


def test_rollback_failure_does_not_mask_primary_load_error(monkeypatch, caplog):
    """REV-005 / QA-D08-004: secondary ROLLBACK failure must never replace primary load error."""
    from fhir4ds.cql import FHIRDataLoader

    con = duckdb.connect()
    original_load = FHIRDataLoader.load_ndjson

    def fail_and_close(self, path, *, strict=True):
        self.con.close()
        raise ValueError("primary load failure sentinel")

    monkeypatch.setattr(FHIRDataLoader, "load_ndjson", fail_and_close)
    try:
        with BCDAStubServer() as server:
            source = _source(server)
            with caplog.at_level(logging.WARNING, logger="fhir4ds.sources.bcda.source"):
                with pytest.raises(ValueError, match="primary load failure sentinel") as exc_info:
                    source.sync(con)
    finally:
        monkeypatch.setattr(FHIRDataLoader, "load_ndjson", original_load)
    assert any("ROLLBACK" in msg for msg in caplog.messages)
    # Second code review (v0.0.30): the OPERATOR is told the load failed, so
    # the raised error itself must say the transaction may still be open.
    primary = exc_info.value
    carried = " ".join([str(primary), *getattr(primary, "__notes__", [])])
    assert "ROLLBACK also failed" in carried, carried
    assert "transaction may still be open" in carried, carried
    # The primary message is preserved (the note is additive, not a replacement).
    assert "primary load failure sentinel" in str(primary)


@pytest.mark.parametrize("bad_name", ["resources", "RESOURCES", "Resources"])
def test_table_name_rejects_case_variants_of_resources(bad_name):
    """QA-D06-008: DuckDB identifiers are case-insensitive; all casings of 'resources' fail."""
    creds = BCDACredentials(client_id="id", client_secret="secret")
    with pytest.raises(BCDAConfigError, match="must not be 'resources'"):
        BCDASource(credentials=creds, table_name=bad_name)


def test_register_wraps_wrong_schema_existing_table_as_schema_validation_error():
    """QA-D06-008: incompatible pre-existing backing table raises SchemaValidationError."""
    from fhir4ds.sources.base import SchemaValidationError

    creds = BCDACredentials(client_id="id", client_secret="secret")
    con = duckdb.connect()
    con.execute("CREATE TABLE bcda_resources (wrong_col INT)")
    source = BCDASource(credentials=creds, sync_on_register=False)
    with pytest.raises(SchemaValidationError, match="bcda_resources"):
        source.register(con)


def test_keep_files_dir_string_is_coerced_to_path_and_persists(tmp_path):
    """QA-D11-003: passing keep_files_dir as str coerces to Path at construction."""
    import stat

    keep_str = str(tmp_path / "kept-from-str")
    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server, keep_files_dir=keep_str)
        assert str(source.keep_files_dir) == keep_str
        report = source.sync(con)
    assert report.total_rows > 0
    assert source.last_report is report
    kept_dir = tmp_path / "kept-from-str"
    assert stat.S_IMODE(kept_dir.stat().st_mode) == 0o700
    assert {stat.S_IMODE(p.stat().st_mode) for p in kept_dir.iterdir()} == {0o600}


def test_post_commit_keep_files_failure_reports_committed_rows(tmp_path, monkeypatch):
    """REV-006: post-commit keep_files_dir copy failure reports committed rows and cleans temp_dir."""
    import tempfile

    from fhir4ds.sources.bcda.errors import BCDAError

    scratch_tmp = tmp_path / "tmpdir"
    scratch_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_tmp))

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("file blocking mkdir", encoding="utf-8")

    with BCDAStubServer() as server:
        con = duckdb.connect()
        source = _source(server, keep_files_dir=blocker)
        with pytest.raises(BCDAError, match=r"committed \d+ row\(s\).*copying downloaded files"):
            source.sync(con)
        assert source.last_report is not None and source.last_report.total_rows > 0
        assert _rows(con) == source.last_report.total_rows
    assert list(scratch_tmp.glob("fhir4ds-bcda-*")) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"credentials": None},
        {"max_workers": True},
        {"max_workers": False},
        {"max_workers": "4"},
        {"max_workers": 0},
        {"keep_files_dir": ""},
        {"keep_files_dir": 123},
        {"sync_on_register": "yes"},
        {"client": 123},
        {"resume_job_id": "../bad"},
        {"resume_job_id": 4242},
        {"environment": 123},
        {"on_partial_error": None},
    ],
)
def test_source_constructor_validates_argument_types_with_bcda_config_error(kwargs):
    """QA-D08-005 / QA-D11-003: malformed constructor arguments raise BCDAConfigError."""
    creds = BCDACredentials(client_id="id", client_secret="secret")
    params = {"credentials": creds, **kwargs}
    with pytest.raises(BCDAConfigError):
        BCDASource(**params)


def test_source_docstrings_match_sync_on_register_false_default():
    """QA-D11-004: docstrings must match sync_on_register=False default and not-exists trigger."""
    import fhir4ds.sources.bcda.source as source_mod

    creds = BCDACredentials(client_id="id", client_secret="secret")
    assert BCDASource(credentials=creds).sync_on_register is False
    assert "unless ``sync_on_register=False``" not in (BCDASource.__doc__ or "")
    assert "sync_on_register=False" in (BCDASource.__doc__ or "")
    assert "register()`` runs (or reuses)" not in (source_mod.__doc__ or "")
