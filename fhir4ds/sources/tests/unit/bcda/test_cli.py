"""The ``fhir4ds bcda`` CLI against the local stub (FHIR4-138 §4.3).

Two properties are pinned hard: no credential can be supplied on the command
line (there is no flag for it), and the exit codes separate "the export reported
errors" (1) from "the connector could not run" (2).
"""

from __future__ import annotations

import json

import pytest

from fhir4ds.cli.main import main

from ._stub import BCDAStubServer, StubScript

CLIENT_SECRET = "cli-test-secret-never-in-argv"


@pytest.fixture
def stub():
    with BCDAStubServer() as server:
        yield server


def test_help_lists_the_subcommands(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["bcda", "--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for command in ("sync", "cancel", "jobs"):
        assert command in out


def test_there_is_no_way_to_pass_a_credential_on_the_command_line(capsys):
    """A secret in argv is visible in `ps` and in shell history; no flag exists."""
    with pytest.raises(SystemExit):
        main(["bcda", "sync", "--client-secret", CLIENT_SECRET])
    assert "unrecognized arguments" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["bcda", "sync", "--client-id", "x"])
    assert "unrecognized arguments" in capsys.readouterr().err


def test_sync_without_credentials_exits_2_with_an_actionable_message(monkeypatch, capsys):
    monkeypatch.delenv("BCDA_CLIENT_ID", raising=False)
    monkeypatch.delenv("BCDA_CLIENT_SECRET", raising=False)
    assert main(["bcda", "sync"]) == 2
    err = capsys.readouterr().err
    assert "BCDA_CLIENT_ID" in err and "BCDA_CLIENT_SECRET" in err
    assert "Traceback" not in err


def _stub_environment(monkeypatch, base):
    """Point the CLI's 'sandbox' at the stub and give it credentials."""
    import fhir4ds.sources.bcda.client as client_module

    monkeypatch.setenv("BCDA_CLIENT_ID", "id")
    monkeypatch.setenv("BCDA_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setitem(client_module.ENVIRONMENTS, "sandbox", base)


def test_sync_prints_a_report_and_writes_json(monkeypatch, capsys, tmp_path):
    report = tmp_path / "report.json"
    with BCDAStubServer() as server:
        _stub_environment(monkeypatch, server.base)
        out = tmp_path / "out"
        code = main(
            [
                "bcda", "sync",
                "--since", "2026-12-01T00:00:00.000Z",
                "--on-partial-error", "warn",
                "--out", str(out),
                "--json", str(report),
            ]
        )
        assert code == 0
        assert server.state.last_start_query["_since"] == ["2026-12-01T00:00:00.000Z"]
        kept = sorted(p.name for p in out.iterdir())
        assert kept, "--out keeps the downloaded NDJSON files"
        assert all((p.stat().st_mode & 0o777) == 0o600 for p in out.iterdir()), "kept files are private"

    text = capsys.readouterr().out
    assert "rows:" in text and "total" in text
    assert CLIENT_SECRET not in text
    payload = json.loads(report.read_text())
    assert payload["total_rows"] > 0
    assert set(payload["rows_by_type"]) == {"Patient", "Coverage", "ExplanationOfBenefit"}
    assert CLIENT_SECRET not in report.read_text()
    assert "token-a" not in report.read_text()


def test_sync_exits_1_when_the_export_reports_blocking_errors(monkeypatch, capsys):
    from ._stub import NOT_FOUND_ERROR_LINES

    with BCDAStubServer(StubScript(error_files=[NOT_FOUND_ERROR_LINES])) as server:
        _stub_environment(monkeypatch, server.base)
        code = main(["bcda", "sync"])  # default policy: raise
    assert code == 1
    err = capsys.readouterr().err
    assert "error/not-found" in err and "nothing was loaded" in err.lower()
    assert CLIENT_SECRET not in err


def test_cancel_and_jobs(monkeypatch, capsys):
    script = StubScript(job_history=[("9", "completed", "2026-12-01T00:00:00Z", "2026-12-01T00:01:00Z")])
    with BCDAStubServer(script) as server:
        _stub_environment(monkeypatch, server.base)
        assert main(["bcda", "cancel", "4242"]) == 0
        assert main(["bcda", "jobs"]) == 0
    assert server.state.delete_requests == 1
    assert '"job_id": "9"' in capsys.readouterr().out


def test_the_json_report_names_error_files_without_the_job_bearing_url(monkeypatch, capsys, tmp_path):
    """A report gets pasted into tickets and committed. A manifest URL carries
    the job id (``/data/<job id>/<file>``), and a job id is enough to poll the
    job and re-download its files while they are valid — so the report keeps the
    file NAME, which is what identifies an error file, and drops the id."""
    from ._stub import NOT_FOUND_ERROR_LINES

    report = tmp_path / "report.json"
    with BCDAStubServer(StubScript(error_files=[NOT_FOUND_ERROR_LINES])) as server:
        _stub_environment(monkeypatch, server.base)
        assert main(["bcda", "sync", "--on-partial-error", "warn", "--json", str(report)]) == 0
        job_id = server.state.job_id
    text = report.read_text()
    payload = json.loads(text)
    assert payload["error_report"]["files"] == ["error-0.ndjson"]
    assert f"/data/{job_id}/" not in text, "no id-bearing download URL in the report"
    # the job id itself is still reported where it is useful: as the job's identity
    assert payload["job_id"] == job_id


def test_sync_uses_the_public_connection_so_the_native_engines_load(tmp_path):
    """A bare duckdb.connect() silently runs on Python UDFs and logs warnings.

    The live CLI run showed four "Falling back to Python UDFs" warnings because
    sync opened its own connection. It must ask ``fhir4ds.create_connection``,
    which enables the native C++ extensions — the same path every other
    entry point uses.
    """
    import fhir4ds.cli.bcda as cli

    opened: list = []

    def recording_factory(database=None, **kwargs):
        opened.append((database, kwargs))
        raise _Stop()

    class _Stop(Exception):
        pass

    # everything after the connection is irrelevant; stop as soon as it is opened
    monkey = pytest.MonkeyPatch()
    monkey.setattr("fhir4ds.sources.bcda.source.BCDASource.__init__", lambda self, **kw: None)
    try:
        cli._sync(
            _args(tmp_path),
            BCDACredentials(client_id="id", client_secret=CLIENT_SECRET),
            type("Fhir4ds", (), {"create_connection": staticmethod(recording_factory)}),
        )
    except _Stop:
        pass
    finally:
        monkey.undo()
    assert opened == [(None, {})], "the connection came from fhir4ds.create_connection()"


@pytest.mark.parametrize("bad_type", ["", ",,", "   ", "Patient,,Coverage", "Patient, bad type"])
def test_sync_rejects_malformed_type_flag_with_exit_2(monkeypatch, capsys, bad_type):
    """Malformed --type values fail locally with exit 2 and never send a request to CMS."""
    with BCDAStubServer() as server:
        _stub_environment(monkeypatch, server.base)
        code = main(["bcda", "sync", "--type", bad_type])
        assert code == 2
        assert server.state.token_requests == 0
    err = capsys.readouterr().err
    assert "CONFIGURATION ERROR" in err
    assert "Traceback" not in err


def test_sync_trims_valid_comma_separated_types(monkeypatch):
    with BCDAStubServer() as server:
        _stub_environment(monkeypatch, server.base)
        code = main(["bcda", "sync", "--type", "Patient, Coverage", "--on-partial-error", "warn"])
        assert code == 0
        assert server.state.last_start_query["_type"] == ["Patient,Coverage"]


def test_sync_expands_tilde_writes_json_atomically_0600_and_returns_exit_2_on_io_error(
    monkeypatch, capsys, tmp_path
):
    """REV-017: ~ expansion on --db/--out/--json, atomic 0600 JSON report, exit 2 on I/O errors."""
    import stat

    monkeypatch.setenv("HOME", str(tmp_path))
    with BCDAStubServer() as server:
        _stub_environment(monkeypatch, server.base)
        code = main(
            [
                "bcda", "sync",
                "--on-partial-error", "warn",
                "--db", "~/claims.duckdb",
                "--out", "~/kept",
                "--json", "~/reports/sync-report.json",
            ]
        )
        assert code == 0

    db_file = tmp_path / "claims.duckdb"
    kept_dir = tmp_path / "kept"
    report_file = tmp_path / "reports" / "sync-report.json"
    assert db_file.exists()
    assert kept_dir.is_dir() and stat.S_IMODE(kept_dir.stat().st_mode) == 0o700
    assert report_file.exists()
    assert stat.S_IMODE(report_file.stat().st_mode) == 0o600
    assert list((tmp_path / "reports").glob("*.tmp")) == []
    payload = json.loads(report_file.read_text(encoding="utf-8"))
    assert payload["total_rows"] > 0

    # Non-BCDA operational failure (directory passed as --json file) exits 2 with no traceback
    bad_json_target = tmp_path / "dir-as-json"
    bad_json_target.mkdir()
    with BCDAStubServer() as server:
        _stub_environment(monkeypatch, server.base)
        code = main(
            [
                "bcda", "sync",
                "--on-partial-error", "warn",
                "--json", str(bad_json_target),
            ]
        )
    assert code == 2
    err = capsys.readouterr().err
    assert "BCDA ERROR:" in err
    assert "Traceback" not in err


def _args(tmp_path):
    import argparse

    return argparse.Namespace(
        bcda_command="sync", environment="sandbox", resource_types=None, since=None,
        resume=None, on_partial_error="raise", out=None, table="bcda_resources",
        db=None, json_out=str(tmp_path / "r.json"), max_workers=4,
    )


from fhir4ds.sources.bcda.types import BCDACredentials  # noqa: E402
