"""PR124-R03: a capture that failed must never pass the performance comparison.

Every failure here is REAL: ``capture._execute`` is patched to raise a
``duckdb.IOException`` on the n-th execution of the exact workload statement, through
the real capture path (registration, translation, PREPARE, warm-up, timed samples,
``EXPLAIN ANALYZE``). The first result and the completed samples stay in the artifact
for diagnosis, labelled incomplete; ``compare`` claims nothing about them.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import typing as _t
from pathlib import Path

import duckdb
import pytest

from fhir4ds.cli.main import main
from fhir4ds.profile import bindings
from fhir4ds.profile import capture as capture_module
from fhir4ds.profile.capture import PROFILE_PREFIX, capture_profile
from fhir4ds.profile.compare import (
    EXIT_NOT_EQUIVALENT,
    EXIT_OK,
    NOT_COMPARABLE,
    compare_profiles,
    render_markdown,
)
from fhir4ds.profile.report import figure
from fhir4ds.profile.report import render_markdown as render_profile_markdown
from fhir4ds.profile.schema import MEASURED, UNAVAILABLE, Profile, ProfileSchemaError
from fhir4ds.workload.identity import WorkloadIdentity

from .test_capture import TRIVIAL_CQL
from .test_schema import assert_every_number_is_labelled

PATIENTS = [("p1", "female"), ("p2", "male"), ("p3", "female")]
IDENTITY = WorkloadIdentity("tiny", "1", "contract-hash", {"kind": "named", "name": "tiny"}, (), {"IP": ("IP",)}, None)
REPEATS = 2


@pytest.fixture(scope="module")
def connection() -> _t.Iterator[duckdb.DuckDBPyConnection]:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    con.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
    for pid, gender in PATIENTS:
        con.execute("INSERT INTO resources VALUES (?, 'Patient', ?, ?)", [pid, json.dumps({"resourceType": "Patient", "id": pid, "gender": gender}), pid])
    yield con
    con.close()


def _capture(connection, **overrides) -> Profile:
    arguments: dict[str, object] = {
        "identity": IDENTITY, "cql_text": TRIVIAL_CQL, "library_loader": None,
        "populations": {"IP": "IP"}, "patient_ids": [p for p, _ in PATIENTS], "repeats": REPEATS,
    }
    arguments.update(overrides)
    return functools.partial(capture_profile, connection, **arguments)()


def _read(profile: Profile) -> Profile:
    return Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True)))


@pytest.fixture(scope="module")
def good(connection) -> Profile:
    profile = _capture(connection)
    assert profile.error is None
    return _read(profile)


# -- the injection -------------------------------------------------------------------------


def _failing_execute(monkeypatch: pytest.MonkeyPatch, sql: str, *, nth: int | None, profile_run: bool) -> list[str]:
    """Patch ``capture._execute``: raise on the ``nth`` execution of exactly ``sql`` (1 is the
    warm-up) or, with ``profile_run``, on its ``EXPLAIN ANALYZE``. Returns what ran."""
    real = capture_module._execute
    ran: list[str] = []

    def injected(connection, text, parameters=None):
        if text == sql:
            ran.append("execute")
            if nth is not None and len(ran) == nth:
                raise duckdb.IOException("injected later sample failure")
        elif text == PROFILE_PREFIX + sql:
            ran.append("profile")
            if profile_run:
                raise duckdb.IOException("injected EXPLAIN ANALYZE failure")
        return real(connection, text) if parameters is None else real(connection, text, parameters)

    monkeypatch.setattr(capture_module, "_execute", injected)
    return ran


def _compare(before: Profile, after: Profile, after_name: str = "after.json"):
    return compare_profiles(
        before, after, classify=bindings.classify_results, verify_field=bindings.verify_identity_field,
        after_name=after_name,
    )


# -- a complete capture says so ----------------------------------------------------------------


def test_a_complete_capture_is_labelled_complete_and_stable(good: Profile) -> None:
    execute = good.stages.execute_ms
    assert execute.completion == "complete"
    assert execute.samples_requested.value == REPEATS and execute.samples_completed.value == REPEATS
    assert len(execute.samples) == REPEATS and execute.median.reason is None
    assert "incomplete" not in figure(execute.median)
    assert good.identity.run.mode == "execute"
    stability = good.results.stable_across_samples
    assert stability.status == MEASURED and stability.value is True
    assert "warm-up" in stability.source and "rows are stored once" in stability.source
    assert "stable" in render_profile_markdown(good)
    assert_profile_round_trips(good)


def test_stability_is_computed_over_the_warm_up_run_too(connection) -> None:
    """One timed sample still gives two executions to compare (warm-up and the sample)."""
    profile = _capture(connection, repeats=1)
    assert profile.results.stable_across_samples.status == MEASURED and profile.results.stable_across_samples.value is True


class _OtherRows:
    """What ``_execute`` returns when the second timed sample must answer differently."""

    def __init__(self, cursor, columns: list[str]) -> None:
        self.cursor, self.columns = cursor, columns

    def fetchall(self) -> list[tuple]:
        rows = [("p9",)] + [("false",)] * (len(self.columns) - 1)
        return [rows, *self.cursor.fetchall()]

    @property
    def description(self):
        return self.cursor.description


def test_a_result_that_changes_across_samples_is_unstable_and_refused(connection, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = _capture(connection)
    real = capture_module._execute
    calls = 0

    def changing(connection, text, parameters=None):
        nonlocal calls
        cursor = real(connection, text) if parameters is None else real(connection, text, parameters)
        if text == profile.sql:
            calls += 1
            if calls == 3:  # the second timed sample
                return _OtherRows(cursor, profile.results.columns)
        return cursor

    monkeypatch.setattr(capture_module, "_execute", changing)
    unstable = _read(_capture(connection))
    assert unstable.error is None and unstable.stages.execute_ms.completion == "complete"
    stability = unstable.results.stable_across_samples
    assert stability.status == MEASURED and stability.value is False
    assert "1 of 3 executions" in stability.reason and "digest" in stability.reason
    assert "UNSTABLE" in render_profile_markdown(unstable)
    comparison = _compare(profile, unstable)
    assert comparison.exit_code == EXIT_NOT_EQUIVALENT and comparison.costs is None
    assert comparison.not_comparable is not None and "unstable" in comparison.not_comparable
    assert "after.json" in comparison.not_comparable


def test_without_a_second_execution_stability_is_unavailable_with_the_reason(connection) -> None:
    profile = _capture(connection, repeats=0)
    stability = profile.results.stable_across_samples
    assert stability.status == UNAVAILABLE and stability.value is None
    assert "repeats=0" in stability.reason


# -- the injected failures ----------------------------------------------------------------------


@pytest.mark.parametrize("nth, completed", [(2, 0), (3, 1)], ids=["after-warm-up", "after-one-sample"])
def test_a_late_execution_failure_is_kept_but_incomplete(
    connection, monkeypatch: pytest.MonkeyPatch, good: Profile, nth: int, completed: int
) -> None:
    ran = _failing_execute(monkeypatch, good.sql, nth=nth, profile_run=False)
    failed = _read(_capture(connection))
    assert ran == ["execute"] * nth  # nothing ran after the failure
    assert failed.error is not None and failed.error.stage == "execute"
    assert failed.error.exception_type == "IOException" and "injected later sample failure" in failed.error.message
    execute = failed.stages.execute_ms
    assert execute.completion == "incomplete"
    assert execute.samples_requested.value == REPEATS and execute.samples_completed.value == completed
    assert len(execute.samples) == completed
    for metric in (execute.median, execute.min, execute.max):
        assert (metric.status == MEASURED) is (completed > 0)
        assert "incomplete" in metric.reason and f"{completed} of {REPEATS} samples" in metric.reason
        assert "incomplete" in figure(metric) and f"incomplete: {completed} of {REPEATS} samples" in figure(metric)
        # PR124-R2-011: one reason, one prefix - the failure text without its own "Not measured:"
        assert metric.reason is not None and metric.reason.startswith(f"incomplete: {completed} of {REPEATS} samples; the statement failed")
        assert "Not measured" not in metric.reason and "not measured" not in metric.reason
    assert "failed at execute" in failed.stages.profile_run_ms.reason
    if completed:
        assert failed.results.content is not None  # the first result stays for diagnosis
    else:
        assert failed.results.content is None and failed.results.status.status == UNAVAILABLE
    if completed:
        assert failed.results.stable_across_samples.value is True  # the two that ran agreed
    else:
        assert failed.results.stable_across_samples.status == UNAVAILABLE
    markdown = render_profile_markdown(failed)
    assert f"incomplete: {completed} of {REPEATS} samples" in markdown
    assert "injected later sample failure" in markdown
    assert_profile_round_trips(failed)


def test_a_failure_during_explain_analyze_keeps_the_samples_and_the_result(
    connection, monkeypatch: pytest.MonkeyPatch, good: Profile
) -> None:
    ran = _failing_execute(monkeypatch, good.sql, nth=None, profile_run=True)
    failed = _read(_capture(connection))
    assert ran == ["execute"] * 3 + ["profile"]
    assert failed.error is not None and failed.error.stage == "profile"
    assert failed.stages.execute_ms.completion == "complete"
    assert failed.results.content is not None
    assert failed.operators.node_count.status == UNAVAILABLE
    assert_profile_round_trips(failed)


# -- compare claims nothing about a failed profile --------------------------------------------


def _assert_no_cost_table(comparison) -> str:
    assert comparison.costs is None and comparison.equivalence is None
    assert comparison.not_comparable is not None
    markdown = render_markdown(comparison)
    assert "## Stages" not in markdown and "|---" not in markdown
    assert NOT_COMPARABLE in markdown and comparison.not_comparable in markdown
    return markdown


def test_compare_refuses_a_failed_capture_naming_the_profile_and_the_stage(
    connection, monkeypatch: pytest.MonkeyPatch, good: Profile
) -> None:
    _failing_execute(monkeypatch, good.sql, nth=3, profile_run=False)
    failed = _read(_capture(connection))
    for before, after, guilty in ((good, failed, "after.json"), (failed, good, "before.json")):
        comparison = compare_profiles(
            before, after, classify=bindings.classify_results, verify_field=bindings.verify_identity_field,
            before_name="before.json", after_name="after.json",
        )
        assert comparison.exit_code == EXIT_NOT_EQUIVALENT
        statement = comparison.not_comparable
        assert statement is not None and guilty in statement, statement
        assert "execute" in statement and "IOException" in statement and "injected later sample failure" in statement
        _assert_no_cost_table(comparison)
    document = json.loads(json.dumps(dataclasses.asdict(_compare(good, failed))))
    assert document["exit_code"] == 1 and "costs" in document and document["costs"] is None


def test_compare_refuses_a_capture_that_failed_during_explain_analyze(
    connection, monkeypatch: pytest.MonkeyPatch, good: Profile
) -> None:
    _failing_execute(monkeypatch, good.sql, nth=None, profile_run=True)
    failed = _read(_capture(connection))
    comparison = _compare(good, failed)
    assert comparison.exit_code == EXIT_NOT_EQUIVALENT
    assert "profile" in comparison.not_comparable and "EXPLAIN ANALYZE failure" in comparison.not_comparable
    _assert_no_cost_table(comparison)


def test_compare_refuses_a_translate_only_profile_against_an_executed_one_naming_the_mode(connection, good: Profile) -> None:
    translate_only = _read(_capture(connection, repeats=0, plan=False))
    assert translate_only.error is None and translate_only.identity.run.mode == "translate-only"
    assert translate_only.ctes  # its structural diagnostics stay in the report
    assert "CTE" in render_profile_markdown(translate_only)
    for before, after in ((good, translate_only), (translate_only, good)):
        comparison = _compare(before, after)
        assert comparison.exit_code == EXIT_NOT_EQUIVALENT
        assert "translate-only" in comparison.not_comparable and "mode" in comparison.not_comparable
        _assert_no_cost_table(comparison)


def test_compare_refuses_a_plan_only_profile_naming_the_mode(connection, good: Profile) -> None:
    plan_only = _read(_capture(connection, repeats=0))
    assert plan_only.identity.run.mode == "plan-only"
    comparison = _compare(good, plan_only)
    assert comparison.exit_code == EXIT_NOT_EQUIVALENT and "plan-only" in comparison.not_comparable
    _assert_no_cost_table(comparison)


def test_two_complete_profiles_still_compare(connection, good: Profile) -> None:
    other = _read(_capture(connection))
    comparison = _compare(good, other)
    assert comparison.exit_code == EXIT_OK and comparison.not_comparable is None
    assert comparison.costs is not None and comparison.equivalence.comparable


def test_a_capture_with_an_error_set_and_a_fabricated_complete_stage_is_still_refused(good: Profile) -> None:
    """``error`` alone refuses, whatever the stage figures say."""
    from fhir4ds.profile.schema import FailureInfo

    document = good.to_dict()
    document["error"] = dataclasses.asdict(FailureInfo("execute", "RuntimeException", "later execution failed"))
    # since PR124-R2-003 the loader refuses the contradiction by name ...
    with pytest.raises(ProfileSchemaError, match="error at execute"):
        Profile.from_dict(document)
    # ... so what reaches compare is a real failed capture: its stage says ``incomplete``
    document["stages"]["execute_ms"]["completion"] = "incomplete"
    document["stages"]["execute_prepared_ms"]["completion"] = "not run"
    comparison = _compare(good, Profile.from_dict(document))
    assert comparison.exit_code == EXIT_NOT_EQUIVALENT and "execute" in comparison.not_comparable
    _assert_no_cost_table(comparison)


# -- the command line ----------------------------------------------------------------------------


def _cli_inputs(tmp_path, monkeypatch) -> tuple[Path, Path]:
    monkeypatch.chdir(tmp_path)
    snapshot = tmp_path / "snap.duckdb"
    with duckdb.connect(str(snapshot)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource VARCHAR, patient_ref VARCHAR)")
        db.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", ["p1", "Patient", json.dumps(PATIENTS[0]), PATIENTS[0][0]])
    library = tmp_path / "T.cql"
    library.write_text(TRIVIAL_CQL)
    return snapshot, library


def _cli_run(snapshot: Path, library: Path, out: Path) -> int:
    return main(["profile", "run", "--snapshot", str(snapshot), str(library), "--workload-id", "tiny",
                 "--population", "IP=IP", "--repeats", "2", "--output", str(out)])


def test_cli_run_exits_1_and_the_artifact_says_incomplete(tmp_path, monkeypatch, capsys) -> None:
    snapshot, library = _cli_inputs(tmp_path, monkeypatch)
    out = tmp_path / "profile.json"
    assert _cli_run(snapshot, library, out) == 0
    sql = Profile.from_dict(json.loads(out.read_text())).sql

    real = capture_module._execute
    calls = 0

    def fail(connection, text, parameters=None):
        nonlocal calls
        if text == sql:
            calls += 1
            if calls == 3:
                raise duckdb.IOException("injected later sample failure")
        return real(connection, text) if parameters is None else real(connection, text, parameters)

    monkeypatch.setattr(capture_module, "_execute", fail)
    assert _cli_run(snapshot, library, out) == 1
    err = capsys.readouterr().err
    assert "failed at execute" in err and "injected later sample failure" in err
    failed = Profile.from_dict(json.loads(out.read_text()))
    assert failed.error is not None and failed.stages.execute_ms.completion == "incomplete"
    assert main(["profile", "report", str(out)]) == 0
    assert "incomplete: 1 of 2 samples" in (tmp_path / "profile.md").read_text()


def test_cli_compare_exits_1_without_a_cost_table(tmp_path, monkeypatch, capsys) -> None:
    snapshot, library = _cli_inputs(tmp_path, monkeypatch)
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    assert _cli_run(snapshot, library, before) == 0
    sql = Profile.from_dict(json.loads(before.read_text())).sql
    real = capture_module._execute
    calls = 0

    def fail(connection, text, parameters=None):
        nonlocal calls
        if text == sql:
            calls += 1
            if calls == 3:
                raise duckdb.IOException("injected later sample failure")
        return real(connection, text) if parameters is None else real(connection, text, parameters)

    monkeypatch.setattr(capture_module, "_execute", fail)
    assert _cli_run(snapshot, library, after) == 1
    target = tmp_path / "compare"
    assert main(["profile", "compare", str(before), str(after), "--out", str(target)]) == 1
    err = capsys.readouterr().err
    assert "not comparable" in err and "execute" in err and str(after) in err
    markdown = (target / "compare.md").read_text()
    document = json.loads((target / "compare.json").read_text())
    assert "## Stages" not in markdown and "|---" not in markdown
    assert document["costs"] is None and document["exit_code"] == 1
    # the same two artifacts, the healthy one first and the failed one second the other way round
    assert main(["profile", "compare", str(after), str(before), "--out", str(target)]) == 1


def test_cli_compare_refuses_a_translate_only_profile_naming_the_mode(tmp_path, monkeypatch, capsys) -> None:
    snapshot, library = _cli_inputs(tmp_path, monkeypatch)
    executed, translate_only = tmp_path / "executed.json", tmp_path / "translate.json"
    assert _cli_run(snapshot, library, executed) == 0
    assert main(["profile", "run", "--snapshot", str(snapshot), str(library), "--workload-id", "tiny",
                 "--population", "IP=IP", "--translate-only", "--output", str(translate_only)]) == 0
    target = tmp_path / "compare"
    assert main(["profile", "compare", str(executed), str(translate_only), "--out", str(target)]) == 1
    assert "translate-only" in capsys.readouterr().err
    assert "## Stages" not in (target / "compare.md").read_text()


# -- helpers ---------------------------------------------------------------------------------------


def assert_profile_round_trips(profile: Profile) -> None:
    assert Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True))) == profile
    assert_every_number_is_labelled(profile)


# -- PR124-R2-003 / R2-004: the completion label is recomputed on load -------------------------------


def _fabricated_complete(document: dict[str, object]) -> dict[str, object]:
    """``complete`` with 1 of 2 samples and no error: what a writer bug or a hand edit produces."""
    edited = json.loads(json.dumps(document))
    stages = edited["stages"]
    execute = stages["execute_ms"]
    execute["samples"] = execute["samples"][:1]
    execute["samples_completed"]["value"] = 1
    execute["completion"] = "complete"
    for name in ("median", "min", "max"):
        execute[name]["reason"] = None
    edited["error"] = None
    return edited


def test_the_loader_refuses_a_complete_label_on_an_incomplete_execute_stage_by_name(good: Profile) -> None:
    document = good.to_dict()
    assert document["stages"]["execute_ms"]["completion"] == "complete"
    edited = _fabricated_complete(document)
    with pytest.raises(ProfileSchemaError, match="execute_ms.completion"):
        Profile.from_dict(edited)
    # counts that agree still load
    assert Profile.from_dict(document) == good


def test_the_loader_refuses_a_complete_label_with_an_error_set_by_name(good: Profile) -> None:
    from fhir4ds.profile.schema import FailureInfo

    document = good.to_dict()
    document["error"] = dataclasses.asdict(FailureInfo("execute", "RuntimeException", "later execution failed"))
    with pytest.raises(ProfileSchemaError, match="execute_ms.completion"):
        Profile.from_dict(document)


def test_the_loader_refuses_a_complete_label_on_an_incomplete_prepared_stage_by_name(good: Profile) -> None:
    document = good.to_dict()
    prepared = document["stages"]["execute_prepared_ms"]
    assert prepared["completion"] == "complete"
    prepared["samples"] = prepared["samples"][:1]
    prepared["samples_completed"]["value"] = 1
    with pytest.raises(ProfileSchemaError, match="execute_prepared_ms.completion"):
        Profile.from_dict(document)


def test_compare_refuses_an_incomplete_prepared_stage_naming_it(connection, good: Profile) -> None:
    """PR124-R2-003: the prepared stage ``incomplete`` (its EXECUTE failed) used to compare with
    the stage 'not compared' and the cost table printed."""
    prepared = good.stages.execute_prepared_ms
    incomplete = dataclasses.replace(
        prepared, samples=prepared.samples[:1], samples_completed=dataclasses.replace(prepared.samples_completed, value=1),
        completion="incomplete",
    )
    stages = dataclasses.replace(good.stages, execute_prepared_ms=incomplete)
    edited = _read(dataclasses.replace(good, stages=stages))
    assert edited.stages.execute_ms.completion == "complete" and edited.error is None
    comparison = _compare(good, edited)
    assert comparison.exit_code == EXIT_NOT_EQUIVALENT
    assert comparison.not_comparable is not None and "execute_prepared_ms" in comparison.not_comparable
    _assert_no_cost_table(comparison)
    assert "execute_prepared_ms" in render_markdown(comparison)
    for label, one, two in (("after", good, edited), ("before", edited, good)):
        reversed_comparison = _compare(two, one)
        assert reversed_comparison.not_comparable is not None and "execute_prepared_ms" in reversed_comparison.not_comparable, label
