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
