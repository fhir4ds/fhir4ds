"""FHIR4-169: the DQM conformance CLI verdict must not call an errored run OK.

``--skip-errors`` means "continue past an error so the rest of the suite is measured". It
never means "an error is acceptable". The verdict is ``OK`` only when every measure either
passed or is a declared RESULT difference (``KNOWN_FAILURES`` / ``SKIP_ON_FAILURE``); otherwise the
verdict names the failed and errored measures and the exit code is non-zero. A measure that
errored is never OK, whatever its id: a ``KNOWN_FAILURES`` entry qualifies a below-100 % result
only, never an error.

Every test runs the CLI in-process against a fake database and a fake per-measure runner, so
no fixture database is loaded. The injection is the one the card used to reproduce the defect:
one measure id raises inside ``runner.run_measure``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from .test_conformance_error_reporting import _fake_config, _FakeConn

SUITE_ARGS = ["--suite", "qi-core-2025"]


class _FakeDB:
    is_cpp = True
    conn = _FakeConn()

    def load_all_test_data(self, _configs):
        return {"total_patients": 1, "total_resources": 1, "load_time_s": 0.01}

    def load_all_valuesets(self, _paths):
        return {"total_valuesets": 0, "total_codes": 0, "load_time_s": 0.01}

    def scope_to_measure(self, _mid):
        return None

    def unscope_resources(self):
        return None

    def engine_identity(self):
        return {"fhirpath_cpp": True, "cql_cpp": True, "duckdb": "0", "fhir4ds": "0"}


def _ok_result(measure_id: str, accuracy_pct: float = 100.0):
    """The shape the CLI reads from a successful ``run_measure``."""
    comparison = SimpleNamespace(
        accuracy_pct=accuracy_pct,
        matching_patients=1 if accuracy_pct == 100.0 else 0,
        total_patients=1,
        mismatched_patients=[] if accuracy_pct == 100.0 else [{"patient_id": "p1", "mismatches": {}}],
    )
    return SimpleNamespace(
        measure_id=measure_id,
        results=[{"patient_id": "p1", "Initial Population": True}],
        patient_count=1,
        timings={"total_ms": 1.0},
        comparison=comparison,
    )


def _install(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    measures: list[str],
    errored: set[str],
    imperfect: dict[str, float] | None = None,
) -> None:
    from fhir4ds.dqm.tests.conformance import cli, database, loader, result_writer, runner

    monkeypatch.setattr(cli, "_discover_measures", lambda suite=None: [_fake_config(m) for m in measures])
    monkeypatch.setattr(database, "BenchmarkDatabase", _FakeDB)
    monkeypatch.setattr(loader, "load_test_suite", lambda _cfg: SimpleNamespace(total_patients=1))
    monkeypatch.setattr(result_writer, "write_results", lambda result, *_a, **_kw: {"results": Path(result.measure_id)})
    monkeypatch.setattr(result_writer, "write_cell_rows", lambda *_a, **_kw: None)
    imperfect = imperfect or {}

    def _run_measure(_conn, config, *_args, **_kwargs):
        if config.id in errored:
            raise RuntimeError(f"INJECTED failure for {config.id}")
        return _ok_result(config.id, imperfect.get(config.id, 100.0))

    monkeypatch.setattr(runner, "run_measure", _run_measure)


def _run(monkeypatch, tmp_path, argv) -> tuple[int, dict]:
    """Run the CLI in-process. Returns its exit code and the written summary JSON.

    ``pytest.raises(SystemExit)`` is deliberate: the CLI must ALWAYS exit through ``SystemExit``
    with an explicit code once a verdict exists (a run that merely returns leaves the caller's
    exit code at 0, which is the defect this file pins).
    """
    monkeypatch.setattr(sys, "argv", ["cli.py", *argv, "--output", str(tmp_path)])
    from fhir4ds.dqm.tests.conformance import cli

    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    summary = json.loads((tmp_path / "all_measures_summary.json").read_text())
    return excinfo.value.code, summary


def _verdict_lines(stdout: str) -> list[str]:
    return [line.strip() for line in stdout.splitlines() if "BASELINE" in line]


def test_skip_errors_with_an_errored_measure_is_not_ok_and_exits_non_zero(
    tmp_path, monkeypatch, capfd
) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored={"CMS506"})
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    out = capfd.readouterr().out

    assert code == 1
    verdicts = _verdict_lines(out)
    assert len(verdicts) == 1
    assert verdicts[0].startswith("BASELINE NOT OK")
    assert not any(v.startswith("BASELINE OK") for v in verdicts)
    assert "CMS506" in verdicts[0]
    assert "errored 1 [CMS506]" in verdicts[0]
    assert "failed 0 []" in verdicts[0]
    assert "passed 1" in verdicts[0]
    assert summary["errored"] == 1
    assert summary["verdict"] == "NOT OK"


def test_single_measure_run_with_an_error_also_gets_a_verdict(tmp_path, monkeypatch, capfd) -> None:
    """Before FHIR4-169 a one-measure run printed no summary block at all and exited 0."""
    _install(monkeypatch, tmp_path, measures=["CMS506"], errored={"CMS506"})
    code, _summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 1
    assert verdicts == [
        "BASELINE NOT OK: 1 measure(s) errored (CMS506); "
        "an error is never an OK verdict, whatever KNOWN_FAILURES declares — passed 0 (0 perfect + 0 known), failed 0 [], "
        "errored 1 [CMS506]"
    ]


def test_allow_errors_says_so_and_exits_zero(tmp_path, monkeypatch, capfd) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored={"CMS506"})
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors", "--allow-errors"])
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 0
    assert verdicts[0].startswith("BASELINE OK WITH ERRORS (allowed by --allow-errors): 1/2 perfect")
    assert "errored 1 [CMS506]" in verdicts[0]
    assert summary["verdict"] == "OK WITH ERRORS"


def test_allow_errors_does_not_hide_a_regression(tmp_path, monkeypatch, capfd) -> None:
    _install(
        monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored={"CMS506"},
        imperfect={"CMS124": 50.0},
    )
    code, _summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors", "--allow-errors"])
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 1
    assert len(verdicts) == 1
    assert verdicts[0].startswith("BASELINE REGRESSION: 1 measure(s) below 100%")
    assert "failed 1 [CMS124]" in verdicts[0]
    assert "errored 1 [CMS506]" in verdicts[0]


def test_clean_run_is_ok(tmp_path, monkeypatch, capfd) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored=set())
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    out = capfd.readouterr().out
    verdicts = _verdict_lines(out)

    assert code == 0
    assert verdicts == [
        "BASELINE OK: 2/2 perfect, 0 known failures (all upstream) — "
        "passed 2 (2 perfect + 0 known), failed 0 [], errored 0 []"
    ]
    assert summary["verdict"] == "OK"
    # QA-D09-003 (S116): the run names its engine once, and every digest artifact
    # records it, so a fallback-engine release digest is tellable from a native one.
    assert ">>> engine: {'fhirpath_cpp': True, 'cql_cpp': True," in out, out
    engine = {"fhirpath_cpp": True, "cql_cpp": True, "duckdb": "0", "fhir4ds": "0"}
    assert summary["engine"] == engine
    digest = json.loads((tmp_path / "content_digests.json").read_text())
    assert digest["engine"] == engine
    assert digest["not_run"] == []


def test_known_failure_only_is_ok(tmp_path, monkeypatch, capfd) -> None:
    """CMS145 is in KNOWN_FAILURES: an imperfect CMS145 is a declared difference."""
    from fhir4ds.dqm.tests.conformance.config import KNOWN_FAILURES

    assert "CMS145" in KNOWN_FAILURES
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS145"], errored=set(), imperfect={"CMS145": 96.1})
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 0
    assert verdicts[0].startswith("BASELINE OK: 1/2 perfect, 1 known failures (all upstream) — ")
    assert "passed 2 (1 perfect + 1 known)" in verdicts[0]
    assert "failed 0 []" in verdicts[0]
    assert "errored 0 []" in verdicts[0]
    assert summary["verdict"] == "OK"


def test_unexpected_failure_is_a_regression_and_exits_non_zero(tmp_path, monkeypatch, capfd) -> None:
    _install(
        monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored=set(), imperfect={"CMS124": 50.0},
    )
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 1
    assert verdicts[0].startswith("BASELINE REGRESSION: 1 measure(s) below 100% that are NOT in KNOWN_FAILURES")
    assert "CMS124" in verdicts[0]
    assert "failed 1 [CMS124]" in verdicts[0]
    assert "errored 0 []" in verdicts[0]
    assert summary["verdict"] == "REGRESSION"


def test_summary_line_states_the_three_counts_with_ids(tmp_path, monkeypatch, capfd) -> None:
    _install(
        monkeypatch, tmp_path,
        measures=["CMS506", "CMS124", "CMS117", "CMS145"],
        errored={"CMS506", "CMS117"}, imperfect={"CMS145": 96.1},
    )
    _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert len(verdicts) == 1
    line = verdicts[0]
    assert line.startswith("BASELINE NOT OK: 2 measure(s) errored "
                          "(CMS506, CMS117); an error is never an OK verdict, whatever "
                          "KNOWN_FAILURES declares — ")
    counts = line.split(" — ", 1)[1]
    assert re.fullmatch(
        r"passed 2 \(1 perfect \+ 1 known\), failed 0 \[\], errored 2 \[CMS506, CMS117\]",
        counts,
    )


def _option_help(help_text: str, option: str) -> str:
    match = re.search(rf"(?m)^  {re.escape(option)} .*?(?=^  --|\Z)", help_text, re.S)
    assert match is not None, f"{option} is not documented in --help"
    return " ".join(match.group(0).split())  # argparse wraps; compare the words


def test_help_text_states_the_contract(capsys) -> None:
    from fhir4ds.dqm.tests.conformance import cli

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(sys, "argv", ["cli.py", "--help"])
        with pytest.raises(SystemExit) as excinfo:
            cli.main()
        assert excinfo.value.code == 0
    finally:
        monkeypatch.undo()
    out = capsys.readouterr().out

    # One option's help block in the options section: from its own line to the next option.
    skip_help = _option_help(out, "--skip-errors")
    skip_words = skip_help.lower()
    assert "continue past an error so the rest of the suite is measured" in skip_words
    assert "never makes an error acceptable" in skip_words
    assert "exits 1" in skip_words
    allow_words = _option_help(out, "--allow-errors").lower()
    assert "not a gate verdict" in allow_words
    assert "ok with errors" in allow_words and "exits 0" in allow_words
    assert "still a regression and still exits 1" in allow_words


def test_repeat_compare_surfaces_a_non_ok_cli_verdict(tmp_path, monkeypatch, capsys) -> None:
    """repeat_compare runs the CLI with --skip-errors; a non-zero exit is the not-OK verdict."""
    from fhir4ds.dqm.tests.conformance import repeat_compare as rc
    from fhir4ds.dqm.tests.unit.test_content_digest_fhir4_110 import _fake_run_once, _rows

    original = _fake_run_once("clean", _rows())

    def run_once(tree, suite, measures, output_dir, *, cell_digests=False, timeout_s=3600):
        record = dict(original(tree, suite, measures, output_dir, cell_digests=cell_digests))
        record["returncode"] = 1
        return record

    monkeypatch.setattr(rc, "run_once", run_once)
    status = rc.main(["--measures", "CMSx", "--workdir", str(tmp_path / "w")])
    out = capsys.readouterr().out

    assert status == 0, "the digests decide movement; the verdict is reported beside them"
    assert out.count("notice: run") == 2
    assert "exited 1 — the CLI verdict was not OK" in out


# --- R169-001: an errored measure is never a known failure, whatever its id ---------------


def test_an_error_in_a_known_failure_measure_is_not_ok_under_skip_errors(
    tmp_path, monkeypatch, capfd
) -> None:
    """CMS145 is in KNOWN_FAILURES for a declared RESULT difference, not for permission to crash."""
    from fhir4ds.dqm.tests.conformance.config import KNOWN_FAILURES

    assert "CMS145" in KNOWN_FAILURES
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS145"], errored={"CMS145"})
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    out = capfd.readouterr().out
    verdicts = _verdict_lines(out)

    assert code == 1
    assert len(verdicts) == 1
    assert verdicts[0].startswith("BASELINE NOT OK")
    assert "CMS145" in verdicts[0]
    assert "errored 1 [CMS145]" in verdicts[0]
    assert "passed 1 (1 perfect + 0 known)" in verdicts[0]
    assert summary["errored_ids"] == ["CMS145"]
    assert summary["known_failures"] == 0
    assert summary["verdict"] == "NOT OK"


def test_an_error_in_a_known_failure_measure_is_ok_with_errors_only_when_allowed(
    tmp_path, monkeypatch, capfd
) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS145"], errored={"CMS145"})
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--allow-errors"])
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 0
    assert verdicts[0].startswith("BASELINE OK WITH ERRORS (allowed by --allow-errors)")
    assert "errored 1 [CMS145]" in verdicts[0]
    assert summary["errored_ids"] == ["CMS145"]
    assert summary["verdict"] == "OK WITH ERRORS"


# --- R169-002: one vocabulary on the verdict line, in the summary JSON and in the block ----


def test_failed_and_errored_mean_the_same_thing_on_the_line_and_in_the_json(
    tmp_path, monkeypatch, capfd
) -> None:
    """`failed` = ran, below 100%, not declared. `errored` = raised. The JSON used to count
    errors under `failed`, the opposite of the line."""
    _install(
        monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored={"CMS506"},
        imperfect={"CMS124": 0.0},
    )
    _code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    out = capfd.readouterr().out
    verdicts = _verdict_lines(out)

    assert "failed 1 [CMS124], errored 1 [CMS506]" in verdicts[0]
    assert summary["failed"] == 1
    assert summary["failed_ids"] == ["CMS124"]
    assert summary["errored"] == 1
    assert summary["errored_ids"] == ["CMS506"]
    assert summary["passed"] == 0
    assert summary["known_failures"] == 0
    assert summary["perfect"] == 0
    assert "Failed: 1" in out and "Errored: 1" in out
    # The pre-FHIR4-169 meaning of ``failed`` (it counted errors) stays readable for one release.
    assert summary["legacy_failed_errors"] == 1


# --- R169-003: an errored measure is recorded in the digests and refuses a comparison ------


def test_an_errored_measure_is_recorded_in_the_digest_file(tmp_path, monkeypatch) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS145"], errored={"CMS145"})
    _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    record = json.loads((tmp_path / "content_digests.json").read_text())

    assert sorted(record["measures"]) == ["CMS506"]
    assert record["errored"]["CMS145"]["error_type"] == "RuntimeError"
    assert "INJECTED failure for CMS145" in record["errored"]["CMS145"]["error"]
    assert "all_measures_summary.json" not in record["errored"]["CMS145"]


def _errored_run(directory: Path, *, errored: set[str]) -> Path:
    from fhir4ds.dqm.tests.conformance import content_digest as cd
    from fhir4ds.dqm.tests.unit.test_content_digest_fhir4_110 import _rows

    measures = {mid: cd.measure_content(_rows()) for mid in ("CMSx", "CMSy")} if not errored else {
        "CMSx": cd.measure_content(_rows())
    }
    cd.write_digest_file(
        directory / "content_digests.json", measures, suite="qi-core-2025",
        errored={mid: {"error": f"boom {mid}", "error_type": "RuntimeError"} for mid in errored},
    )
    return directory


def test_repeat_compare_refuses_a_run_with_an_errored_measure_unless_errors_are_allowed(
    tmp_path, capsys
) -> None:
    from fhir4ds.dqm.tests.conformance import repeat_compare as rc

    both = [_errored_run(tmp_path / name, errored={"CMSy"}) for name in ("a", "b")]
    one_sided = [_errored_run(tmp_path / "clean", errored=set()), both[0]]

    # Both runs errored the same measure: not "same" by default.
    report = rc.compare_runs(*both)
    assert report["failed"] and "CMSy" in report["problems"][0] and "--allow-errors" in report["problems"][0]
    assert rc.main(["--compare", str(both[0]), str(both[1])]) == 2
    assert rc.main(["--compare", *map(str, one_sided)]) == 2
    out = capsys.readouterr().out
    assert out.count("repeat-compare: a run errored a measure") == 2

    # Explicitly allowed: both-errored compares same; one-sided answers missing, never same.
    allowed = rc.compare_runs(*both, allow_errors=True)
    assert not allowed["failed"] and allowed["measures"]["CMSy"] == {
        "class": "same", "errored_in": ["run 1", "run 2"]
    }
    sided = rc.compare_runs(*one_sided, allow_errors=True)
    assert not sided["failed"]
    assert sided["measures"]["CMSy"] == {"class": "missing", "errored_in": ["run 2"]}
    assert sided["moved"] == 1
    assert rc.main(["--compare", *map(str, one_sided), "--allow-errors"]) == 1
    assert rc.main(["--compare", str(both[0]), str(both[1]), "--allow-errors"]) == 0


def test_repeat_compare_run_path_refuses_an_errored_measure(tmp_path, monkeypatch, capsys) -> None:
    from fhir4ds.dqm.tests.conformance import repeat_compare as rc
    from fhir4ds.dqm.tests.unit.test_content_digest_fhir4_110 import _fake_run_once, _rows

    clean = _fake_run_once("x", _rows())

    def run_once(tree, suite, measures, output_dir, *, cell_digests=False, timeout_s=3600):
        record = clean(tree, suite, measures, output_dir, cell_digests=cell_digests)
        if record["returncode"] == 0 and output_dir.name.endswith("run2"):
            from fhir4ds.dqm.tests.conformance import content_digest as cd

            path = output_dir / rc.DIGEST_FILE
            payload = json.loads(path.read_text())
            payload["errored"] = {"CMSx": {"error": "boom", "error_type": "RuntimeError"}}
            del payload["measures"]["CMSx"]
            path.write_text(json.dumps(payload))
            record["record"] = cd.load_record(path)
            record["returncode"] = 1
        return record

    monkeypatch.setattr(rc, "run_once", run_once)
    status = rc.main(["--measures", "CMSx", "--workdir", str(tmp_path / "w")])
    out = capsys.readouterr().out
    assert status == 2
    assert "repeat-compare: a run errored a measure" in out and "CMSx" in out


# --- R169-004: a subset run says so; a --measure id that matches nothing is an error --------


def test_a_subset_run_states_its_scope_in_the_verdict(tmp_path, monkeypatch, capfd) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124", "CMS145"], errored=set())
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--measure", "CMS506"])
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 0
    assert verdicts == [
        "BASELINE OK (subset: 1 of 3 measures in qi-core-2025): 1/1 perfect, 0 known failures "
        "(all upstream) — passed 1 (1 perfect + 0 known), failed 0 [], errored 0 []"
    ]
    assert summary["subset"] == {"run": 1, "in_suite": 3, "suite": "qi-core-2025"}


def test_a_whole_suite_verdict_carries_no_subset_mark(tmp_path, monkeypatch, capfd) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored=set())
    _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--limit", "2"])
    verdicts = _verdict_lines(capfd.readouterr().out)
    assert verdicts[0].startswith("BASELINE OK: 2/2 perfect")


def test_a_measure_id_that_matches_nothing_is_an_error(tmp_path, monkeypatch, capfd) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored=set())
    monkeypatch.setattr(sys, "argv", ["cli.py", *SUITE_ARGS, "--measure", "CMS506,CMS999",
                                      "--output", str(tmp_path)])
    from fhir4ds.dqm.tests.conformance import cli

    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    out = capfd.readouterr().out
    assert excinfo.value.code == 2
    assert "ERROR: Measures not found: ['CMS999']" in out
    assert "BASELINE" not in out
    assert not (tmp_path / "all_measures_summary.json").exists()


# --- R169-005: a run that stops on an error does not leave the previous OK on disk ---------


def test_a_stopped_run_replaces_the_previous_ok_summary(tmp_path, monkeypatch, capfd) -> None:
    out = tmp_path / "out"
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124", "CMS145"], errored=set())
    _code, first = _run(monkeypatch, out, [*SUITE_ARGS, "--skip-errors"])
    assert first["verdict"] == "OK"
    capfd.readouterr()  # the first run's output is not under test
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124", "CMS145"], errored={"CMS506"})

    code, second = _run(monkeypatch, out, [*SUITE_ARGS])  # no flag: stops at the first error
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 1
    assert second is not first
    assert second["verdict"] == "NOT OK"
    assert second["errored_ids"] == ["CMS506"]
    assert second["stopped_at"] == "CMS506"
    assert second["not_run_ids"] == ["CMS124", "CMS145"]
    assert first["not_run_ids"] == [] and first["stopped_at"] is None
    assert len(verdicts) == 1 and verdicts[0].startswith("BASELINE NOT OK")
    assert "; the run stopped at CMS506 and 2 measure(s) were not run (CMS124, CMS145)" in verdicts[0]
    digests = json.loads((out / "content_digests.json").read_text())
    assert digests["measures"] == {} and sorted(digests["errored"]) == ["CMS506"]


def test_without_a_flag_an_error_in_a_known_failure_measure_is_not_ok(tmp_path, monkeypatch, capfd) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS145"], errored={"CMS145"})
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS])
    verdicts = _verdict_lines(capfd.readouterr().out)
    assert code == 1
    assert verdicts[0].startswith("BASELINE NOT OK") and "errored 1 [CMS145]" in verdicts[0]
    assert summary["errored"] == 1


# --- the file alone says whether errors were allowed --------------------------------------


def test_the_summary_records_whether_errors_were_allowed(tmp_path, monkeypatch) -> None:
    _install(monkeypatch, tmp_path, measures=["CMS506", "CMS124"], errored={"CMS506"})
    _, allowed = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--allow-errors"])
    assert allowed["errors_allowed"] is True
    _, strict = _run(monkeypatch, tmp_path, [*SUITE_ARGS, "--skip-errors"])
    assert strict["errors_allowed"] is False


# --- R2-169-003: a stopped run says so on the REGRESSION line too --------------------------


def test_a_regression_in_a_stopped_run_names_the_measures_not_run(tmp_path, monkeypatch, capfd) -> None:
    """CMS124 falls below 100% undeclared; CMS145 then raises and the run stops (no flag)."""
    _install(
        monkeypatch, tmp_path, measures=["CMS506", "CMS124", "CMS145", "CMS2"],
        errored={"CMS145"}, imperfect={"CMS124": 50.0},
    )

    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS])  # no flag: stops at CMS145
    verdicts = _verdict_lines(capfd.readouterr().out)

    assert code == 1
    assert summary["verdict"] == "REGRESSION"
    assert summary["stopped_at"] == "CMS145" and summary["not_run_ids"] == ["CMS2"]
    assert len(verdicts) == 1
    assert verdicts[0].startswith("BASELINE REGRESSION")
    assert "; the run stopped at CMS145 and 1 measure(s) were not run (CMS2)" in verdicts[0]


# -- QA-D09-002: --measurement-period-start/--end belong to --bind-check ---------


def _exit_code_of(monkeypatch, argv: list[str], capsys) -> tuple[int, str]:
    monkeypatch.setattr(sys, "argv", ["cli.py", *argv])
    from fhir4ds.dqm.tests.conformance import cli

    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    return excinfo.value.code, capsys.readouterr().err


def test_measurement_period_flags_are_refused_on_the_scored_path(monkeypatch, tmp_path, capsys) -> None:
    """The scored path takes the period from the test cases; a period given there
    used to be accepted and silently ignored (default SQL, digest, BASELINE OK)."""
    code, err = _exit_code_of(
        monkeypatch,
        ["--measure", "CMS124", "--measurement-period-start", "2025-01-01",
         "--measurement-period-end", "2025-12-31", "--output", str(tmp_path)],
        capsys,
    )
    assert code == 2
    assert "--measurement-period-start/--end apply to --bind-check only" in err
    assert not (tmp_path / "all_measures_summary.json").exists()


def test_measurement_period_flags_are_checked_as_dates(monkeypatch, tmp_path, capsys) -> None:
    code, err = _exit_code_of(
        monkeypatch,
        ["--measure", "CMS124", "--bind-check", "--measurement-period-start", "not-a-date",
         "--output", str(tmp_path)],
        capsys,
    )
    assert code == 2
    assert "--measurement-period-start must be YYYY-MM-DD, got 'not-a-date'" in err


def test_summary_records_the_measurement_period_the_test_cases_define(monkeypatch, tmp_path, capfd) -> None:
    from fhir4ds.dqm.tests.conformance import loader

    _install(monkeypatch, tmp_path, measures=["CMS124"], errored=set())
    period = {"start": "2025-01-01", "end": "2025-12-31"}
    monkeypatch.setattr(
        loader, "load_test_suite",
        lambda _cfg: SimpleNamespace(total_patients=1, measurement_period=period),
    )
    code, summary = _run(monkeypatch, tmp_path, [*SUITE_ARGS])
    assert code == 0
    assert summary["measures"][0]["measurement_period"] == period
