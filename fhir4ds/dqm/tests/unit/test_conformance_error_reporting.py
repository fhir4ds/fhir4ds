"""Regression tests for DQM conformance error reporting (AMUX-116).

A measure failure in ``conformance/scripts/run_dqm.py`` or
``fhir4ds/dqm/tests/conformance/cli.py`` must ALWAYS report the primary
exception class, message, causal chain, and traceback — never strip the
exception type to bare ``str(e)``, and never let a secondary formatting or
cleanup (``unscope_resources``) error mask the primary diagnosis.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest


def _load_run_dqm_module():
    script_path = Path(__file__).resolve().parents[4] / "conformance" / "scripts" / "run_dqm.py"
    saved_sys_path = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location("run_dqm_amux116_test", script_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved_sys_path


class _UnprintableError(RuntimeError):
    """Exception whose __str__ raises a secondary formatting error."""

    def __str__(self) -> str:
        raise TypeError("secondary __str__ boom")


class _FullyUnprintableError(RuntimeError):
    """Exception whose __str__ AND __repr__ both raise."""

    def __str__(self) -> str:
        raise TypeError("secondary __str__ boom")

    def __repr__(self) -> str:
        raise ValueError("secondary __repr__ boom")


def _fake_config(measure_id: str = "CMS145"):
    return SimpleNamespace(
        id=measure_id,
        name=f"Measure {measure_id}",
        valueset_paths=[],
    )


class _FakeConn:
    pass


def test_format_measure_error_preserves_class_chain_and_traceback() -> None:
    from fhir4ds.dqm.tests.conformance.error_reporting import format_measure_error

    try:
        try:
            raise ValueError("inner bad token")
        except ValueError as inner:
            raise RuntimeError("outer translate failure") from inner
    except RuntimeError as outer:
        info = format_measure_error(outer)

    assert info["error_type"] == "RuntimeError"
    assert info["error"].startswith("RuntimeError: outer translate failure")
    assert "caused by ValueError: inner bad token" in info["error"]
    assert info["error_chain"] == [
        {"relation": "cause", "type": "ValueError", "message": "inner bad token"}
    ]
    assert "Traceback (most recent call last):" in info["traceback"]
    assert "ValueError: inner bad token" in info["traceback"]
    assert "RuntimeError: outer translate failure" in info["traceback"]


def test_format_measure_error_survives_broken_str_repr_and_traceback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A secondary failure while formatting MUST NOT replace the primary error."""
    import traceback as tb_mod

    from fhir4ds.dqm.tests.conformance.error_reporting import format_measure_error

    monkeypatch.setattr(
        tb_mod,
        "format_exception",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AttributeError("type object 'frame' has no attribute '_field_type'")
        ),
    )
    info = format_measure_error(_UnprintableError("primary"))
    assert info["error_type"] == "_UnprintableError"
    assert info["error"].startswith("_UnprintableError:")
    assert "traceback unavailable" in info["traceback"]
    assert "AttributeError" in info["traceback"]

    fully_broken = format_measure_error(_FullyUnprintableError("primary"))
    assert fully_broken["error_type"] == "_FullyUnprintableError"
    assert fully_broken["error"] == "_FullyUnprintableError: <unprintable _FullyUnprintableError>"


def test_format_measure_error_edge_cases_context_suppress_empty_and_cycles() -> None:
    from fhir4ds.dqm.tests.conformance.error_reporting import format_measure_error

    # Implicit __context__
    try:
        try:
            raise KeyError("missing_key")
        except KeyError:
            raise AttributeError("secondary attr")  # noqa: B904 - intentionally testing implicit __context__
    except AttributeError as exc:
        info = format_measure_error(exc)

    assert info["error_type"] == "AttributeError"
    assert "during handling of KeyError" in info["error"]
    assert info["error_chain"][0]["relation"] == "context"
    assert info["error_chain"][0]["type"] == "KeyError"

    # Suppressed context (`raise ... from None`) must not attach the suppressed error.
    try:
        try:
            raise KeyError("hidden")
        except KeyError:
            raise ValueError("clean message") from None
    except ValueError as exc:
        suppressed = format_measure_error(exc)
    assert suppressed["error"] == "ValueError: clean message"
    assert suppressed["error_chain"] == []

    # Empty message omits trailing ": "
    empty_info = format_measure_error(ValueError())
    assert empty_info["error"] == "ValueError"
    assert empty_info["error_type"] == "ValueError"

    # Guard against pathological self-referential __cause__ cycles.
    a = RuntimeError("loop-a")
    b = ValueError("loop-b")
    a.__cause__ = b
    b.__cause__ = a
    loop_info = format_measure_error(a)
    assert loop_info["error_type"] == "RuntimeError"
    assert len(loop_info["error_chain"]) == 1
    assert loop_info["error_chain"][0]["type"] == "ValueError"


def test_safe_unscope_resources_never_raises_over_primary_error() -> None:
    from fhir4ds.dqm.tests.conformance.error_reporting import safe_unscope_resources

    class _BrokenDB:
        def unscope_resources(self) -> None:
            raise RuntimeError("connection closed during cleanup")

    warning = safe_unscope_resources(_BrokenDB())
    assert warning == "RuntimeError: connection closed during cleanup"


def test_database_unscope_and_scope_do_not_swallow_closed_connection() -> None:
    """database.py must only ignore missing _resources_all, not broken connections."""
    from fhir4ds.dqm.tests.conformance.database import BenchmarkDatabase
    from fhir4ds.dqm.tests.conformance.error_reporting import safe_unscope_resources

    db = BenchmarkDatabase.__new__(BenchmarkDatabase)
    db.conn = duckdb.connect(":memory:")
    # Missing _resources_all is a benign no-op.
    assert safe_unscope_resources(db) is None
    db.scope_to_measure("CMS145")

    # Closed connection MUST surface through safe_unscope_resources and scope_to_measure.
    db.conn.close()
    warning = safe_unscope_resources(db)
    assert warning is not None
    assert "ConnectionException" in warning
    with pytest.raises(duckdb.ConnectionException):
        db.scope_to_measure("CMS145")


def test_run_dqm_preserves_original_exception_multiline_log_and_restores_process_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved_limit = sys.getrecursionlimit()
    saved_filters = list(warnings.filters)

    run_dqm = _load_run_dqm_module()
    report_path = tmp_path / "dqm_report.json"
    log_path = tmp_path / "conformance.log"
    monkeypatch.setenv("FHIR4DS_CONFORMANCE_LOG", str(log_path))

    class _FakeDB:
        is_cpp = True
        conn = _FakeConn()

        def engine_identity(self):
            return {"fhirpath_cpp": True, "cql_cpp": True, "duckdb": "0", "fhir4ds": "0"}

        def load_all_test_data(self, _configs):
            return {"total_patients": 1, "total_resources": 1, "load_time_s": 0.01}

        def load_all_valuesets(self, _paths):
            return {}

        def scope_to_measure(self, _mid):
            return None

        def unscope_resources(self):
            raise RuntimeError("secondary unscope failure")

    def _failing_run_measure(*_args, **_kwargs):
        try:
            raise KeyError("missing_def")
        except KeyError as inner:
            raise ValueError("primary translation boom\nLINE 2: bad token") from inner

    monkeypatch.setattr(run_dqm, "_discover_measures", lambda suite=None: [_fake_config("CMS145")])
    monkeypatch.setattr(run_dqm, "BenchmarkDatabase", _FakeDB)
    monkeypatch.setattr(run_dqm, "load_test_suite", lambda _cfg: SimpleNamespace())
    monkeypatch.setattr(run_dqm, "run_measure", _failing_run_measure)
    monkeypatch.setattr(
        sys, "argv", ["run_dqm.py", "--suite", "qi-core-2025", "--output", str(report_path)]
    )

    run_dqm.main()

    # Process state must not leak into subsequent tests.
    assert sys.getrecursionlimit() == saved_limit
    assert warnings.filters == saved_filters

    report = json.loads(report_path.read_text())
    result = report["CMS145"]["tests"][0]["result"]
    assert result["passed"] is False
    assert result["error_type"] == "ValueError"
    assert "ValueError: primary translation boom" in result["error"]
    assert "caused by KeyError" in result["error"]
    assert result["error_chain"] == [
        {"relation": "cause", "type": "KeyError", "message": "'missing_def'"}
    ]
    assert "Traceback (most recent call last):" in result["traceback"]
    assert "primary translation boom" in result["traceback"]
    assert "secondary unscope failure" not in result["error"]
    assert result.get("cleanup_warning") == "RuntimeError: secondary unscope failure"

    # Persistent conformance log carries exception class AND indents multiline errors cleanly.
    log_text = log_path.read_text()
    assert "      ValueError: primary translation boom\n" in log_text
    assert "      LINE 2: bad token" in log_text

    captured = capsys.readouterr()
    assert "ValueError: primary translation boom" in captured.out
    assert "Traceback (most recent call last):" in captured.err


def test_run_dqm_preserves_passing_result_when_unscope_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dqm = _load_run_dqm_module()
    report_path = tmp_path / "dqm_report.json"
    log_path = tmp_path / "conformance.log"
    monkeypatch.setenv("FHIR4DS_CONFORMANCE_LOG", str(log_path))

    class _FakeDB:
        is_cpp = True
        conn = _FakeConn()

        def engine_identity(self):
            return {"fhirpath_cpp": True, "cql_cpp": True, "duckdb": "0", "fhir4ds": "0"}

        def load_all_test_data(self, _configs):
            return {"total_patients": 1, "total_resources": 1, "load_time_s": 0.01}

        def load_all_valuesets(self, _paths):
            return {}

        def scope_to_measure(self, _mid):
            return None

        def unscope_resources(self):
            raise RuntimeError("cleanup hiccup")

    fake_result = SimpleNamespace(
        comparison=SimpleNamespace(accuracy_pct=100.0),
        patient_count=1,
        timings={"total_ms": 1.0},
        sql="SELECT 1",
        results=[{"patient_id": "p1", "Initial Population": True}],
    )
    monkeypatch.setattr(run_dqm, "_discover_measures", lambda suite=None: [_fake_config("CMS145")])
    monkeypatch.setattr(run_dqm, "BenchmarkDatabase", _FakeDB)
    monkeypatch.setattr(run_dqm, "load_test_suite", lambda _cfg: SimpleNamespace())
    monkeypatch.setattr(run_dqm, "run_measure", lambda *_a, **_kw: fake_result)
    monkeypatch.setattr(
        sys, "argv", ["run_dqm.py", "--suite", "qi-core-2025", "--output", str(report_path)]
    )

    run_dqm.main()

    report = json.loads(report_path.read_text())
    result = report["CMS145"]["tests"][0]["result"]
    assert result["passed"] is True
    assert result.get("cleanup_warning") == "RuntimeError: cleanup hiccup"


def test_cli_preserves_original_exception_and_survives_unscope_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from fhir4ds.dqm.tests.conformance import cli, database, loader, runner

    saved_limit = sys.getrecursionlimit()

    class _FakeDB:
        is_cpp = True
        conn = _FakeConn()

        def engine_identity(self):
            return {"fhirpath_cpp": True, "cql_cpp": True, "duckdb": "0", "fhir4ds": "0"}

        def load_all_test_data(self, _configs):
            return {"total_patients": 1, "total_resources": 1, "load_time_s": 0.01}

        def load_all_valuesets(self, _paths):
            return {"total_valuesets": 0, "total_codes": 0, "load_time_s": 0.01}

        def scope_to_measure(self, _mid):
            return None

        def unscope_resources(self):
            raise RuntimeError("secondary unscope boom")

    def _failing_run_measure(*_args, **_kwargs):
        try:
            raise ZeroDivisionError("inner zero")
        except ZeroDivisionError as inner:
            raise RuntimeError("primary measure failure") from inner

    monkeypatch.setattr(
        cli,
        "_discover_measures",
        lambda suite=None: [_fake_config("CMS145"), _fake_config("CMS165")],
    )
    monkeypatch.setattr(database, "BenchmarkDatabase", _FakeDB)
    monkeypatch.setattr(loader, "load_test_suite", lambda _cfg: SimpleNamespace(total_patients=1))
    monkeypatch.setattr(runner, "run_measure", _failing_run_measure)
    monkeypatch.setattr(
        sys,
        "argv",
        ["cli.py", "--suite", "qi-core-2025", "--skip-errors", "--output", str(tmp_path)],
    )

    # FHIR4-169: an errored measure is never an OK verdict, with or without --skip-errors.
    with pytest.raises(SystemExit) as excinfo:
        cli.main()

    assert excinfo.value.code == 1
    assert sys.getrecursionlimit() == saved_limit

    summary = json.loads((tmp_path / "all_measures_summary.json").read_text())
    assert summary["failed"] == 0
    # R169-001: CMS145 is in KNOWN_FAILURES and its error is still an error.
    assert summary["errored"] == 2
    assert summary["errored_ids"] == ["CMS145", "CMS165"]
    assert summary["verdict"] == "NOT OK"
    entry = summary["measures"][0]
    assert entry["id"] == "CMS145"
    assert entry["status"] == "error"
    assert entry["error_type"] == "RuntimeError"
    assert "RuntimeError: primary measure failure" in entry["error"]
    assert "caused by ZeroDivisionError: inner zero" in entry["error"]
    assert entry["error_chain"] == [
        {"relation": "cause", "type": "ZeroDivisionError", "message": "inner zero"}
    ]
    assert "Traceback (most recent call last):" in entry["traceback"]
    assert "secondary unscope boom" not in entry["error"]
    assert entry.get("cleanup_warning") == "RuntimeError: secondary unscope boom"

    # Traceback must reach stderr even under --skip-errors without --verbose.
    captured = capsys.readouterr()
    assert "Traceback (most recent call last):" in captured.err
    assert "primary measure failure" in captured.err


def test_cli_fail_fast_preserves_system_exit_and_primary_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from fhir4ds.dqm.tests.conformance import cli, database, loader, runner

    saved_limit = sys.getrecursionlimit()

    class _FakeDB:
        is_cpp = True
        conn = _FakeConn()

        def engine_identity(self):
            return {"fhirpath_cpp": True, "cql_cpp": True, "duckdb": "0", "fhir4ds": "0"}

        def load_all_test_data(self, _configs):
            return {"total_patients": 1, "total_resources": 1, "load_time_s": 0.01}

        def load_all_valuesets(self, _paths):
            return {"total_valuesets": 0, "total_codes": 0, "load_time_s": 0.01}

        def scope_to_measure(self, _mid):
            return None

        def unscope_resources(self):
            raise RuntimeError("cleanup boom on exit")

    monkeypatch.setattr(
        cli,
        "_discover_measures",
        lambda suite=None: [_fake_config("CMS145"), _fake_config("CMS165")],
    )
    monkeypatch.setattr(database, "BenchmarkDatabase", _FakeDB)
    monkeypatch.setattr(loader, "load_test_suite", lambda _cfg: SimpleNamespace(total_patients=1))
    monkeypatch.setattr(
        runner,
        "run_measure",
        lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("fail-fast primary")),
    )
    monkeypatch.setattr(
        sys, "argv", ["cli.py", "--suite", "qi-core-2025", "--output", str(tmp_path)]
    )

    with pytest.raises(SystemExit) as excinfo:
        cli.main()

    assert excinfo.value.code == 1
    assert sys.getrecursionlimit() == saved_limit

    captured = capsys.readouterr()
    assert "ValueError: fail-fast primary" in captured.out
    assert "Traceback (most recent call last):" in captured.err
    assert "cleanup boom on exit" in captured.err
    # Cleanup warning must NOT repeat SystemExit or primary error text.
    cleanup_lines = [line for line in captured.err.splitlines() if "cleanup (unscope_resources)" in line]
    assert len(cleanup_lines) == 1
    assert "SystemExit" not in cleanup_lines[0]
