"""PR124-R08: planning is inside the raw ``execute_ms`` figure. The stage section says so,
and the capture adds ``execute_prepared_ms`` (EXECUTE of its own prepared statement) so that
``plan_ms + execute_prepared_ms`` is the non-overlapping split."""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.profile import capture as capture_module
from fhir4ds.profile import report
from fhir4ds.profile.compare import EXIT_OK
from fhir4ds.profile.compare import render_markdown as render_compare
from fhir4ds.profile.report import render_html, render_markdown
from fhir4ds.profile.schema import (
    COMPLETE,
    INCOMPLETE,
    MEASURED,
    NOT_RUN,
    STAGE_OVERLAP_NOTE,
    UNAVAILABLE,
    Profile,
)

from .test_capture import _TINY_IDENTITY, _tiny
from .test_capture import TRIVIAL_CQL as _CQL
from .test_compare import _compare

#: What the note names, figure by figure.
NOTE_PHRASES = (
    "plan_ms: a separate PREPARE probe (binding + planning)",
    "execute_ms: the statement text submitted as is, end to end: binding, planning, execution and fetch",
    "latency_ms / profile_run_ms: the engine's own figures from EXPLAIN ANALYZE",
    "overlap and must not be added",
    "plan_ms + execute_prepared_ms is the non-overlapping split",
)


def test_the_stage_section_of_the_artifact_carries_the_overlap_note_beside_the_timing_note() -> None:
    from fhir4ds.profile import schema

    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    assert profile.operators.timing_note == schema.TIMING_NOTE
    assert profile.stages.overlap_note == STAGE_OVERLAP_NOTE
    assert all(phrase in profile.stages.overlap_note for phrase in NOTE_PHRASES)


def test_the_report_and_the_comparison_print_the_note_in_the_stage_section_only() -> None:
    """INV-4: wall time (and its note) stays in the stage section, before 'Input sizes'."""
    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    markdown, page = render_markdown(profile), render_html(profile)
    for phrase in NOTE_PHRASES:
        assert phrase in markdown[: markdown.index("## Input sizes")], phrase
        assert phrase not in markdown[markdown.index("## Input sizes"):], phrase
        assert report.html.escape(phrase) in page
    comparison = _compare(profile, profile)
    assert comparison.exit_code == EXIT_OK and comparison.costs is not None
    text = render_compare(comparison)
    assert STAGE_OVERLAP_NOTE in text and text.index("## Stages") < text.index(STAGE_OVERLAP_NOTE) < text.index("## Operator families")


def test_the_capture_times_execute_of_its_own_prepared_statement_with_the_same_sample_structure() -> None:
    repeats = 3
    profile, connection = _tiny(_TINY_IDENTITY, repeats=repeats)
    connection.close()
    run, prepared, execute = profile.identity.run, profile.stages.execute_prepared_ms, profile.stages.execute_ms
    assert profile.error is None and prepared.completion == COMPLETE
    assert len(prepared.samples) == repeats == len(execute.samples)
    assert run.execution_prefixes["execute_prepared"] == f"EXECUTE {capture_module.quote_identifier(run.prepared_statement)}"
    assert run.execution_prefixes["deallocate"] == f"DEALLOCATE {capture_module.quote_identifier(run.prepared_statement)}"
    assert run.prepared_statement_cleanup == "deallocated"
    for metric in (prepared.median, prepared.min, prepared.max, prepared.first_run_ms):
        assert metric.status == MEASURED and metric.value is not None and metric.unit == "ms", metric
        assert metric.reason is None, metric
    assert all(s.status == MEASURED and s.unit == "ms" for s in prepared.samples)
    assert prepared.samples_completed.value == repeats and prepared.samples_requested.value == repeats
    assert prepared.min.value <= prepared.median.value <= prepared.max.value
    # the deallocation comes AFTER the prepared execution: the statement still existed for it
    # (the prefix was sent, and the stage is complete), and it is gone afterwards
    assert "EXECUTE" in prepared.median.source or "prepared statement" in prepared.samples[0].source


def test_the_prepared_statement_body_is_the_capture_s_own_statement_byte_for_byte(monkeypatch: pytest.MonkeyPatch) -> None:
    """The statement is unchanged (passive): PREPARE gets exactly the capture's SQL text, EXECUTE
    names the capture's own statement and carries no SQL of its own."""
    sent: list[str] = []
    original = capture_module._execute

    def spy(connection, sql, parameters=None):  # noqa: ANN001
        sent.append(sql)
        return original(connection, sql, parameters)

    monkeypatch.setattr(capture_module, "_execute", spy)
    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    run = profile.identity.run
    prepare = [s for s in sent if s.startswith(run.execution_prefixes["plan"])]
    assert prepare == [run.execution_prefixes["plan"] + profile.sql]
    executes = [s for s in sent if s.startswith("EXECUTE ")]
    assert executes == [f"EXECUTE {capture_module.quote_identifier(run.prepared_statement)}"] * (profile.identity.run.repeats + 1)
    assert profile.sql not in " ".join(executes)
    order = [i for i, s in enumerate(sent) if s.startswith(("EXECUTE ", "DEALLOCATE ", "PREPARE "))]
    kinds = [sent[i].split(" ", 1)[0] for i in order]
    assert kinds[0] == "PREPARE" and kinds[-1] == "DEALLOCATE" and set(kinds[1:-1]) == {"EXECUTE"}, kinds
    # the raw samples sit between PREPARE and the prepared executions; EXPLAIN ANALYZE follows
    # them; DEALLOCATE comes last, after the prepared execution (PR124-R08)
    raw = [i for i, s in enumerate(sent) if s == profile.sql]
    profiled = [i for i, s in enumerate(sent) if s.startswith("EXPLAIN ANALYZE ")]
    assert len(raw) == profile.identity.run.repeats + 1
    assert order[0] < min(raw) and max(raw) < order[1] < min(profiled) < order[-1]


def test_without_execution_the_prepared_stage_is_not_run_or_unavailable_with_the_reason() -> None:
    profile, connection = _tiny(_TINY_IDENTITY, repeats=0)
    connection.close()
    prepared = profile.stages.execute_prepared_ms
    assert prepared.completion == NOT_RUN and "repeats=0" in prepared.median.reason
    assert prepared.samples == [] and prepared.first_run_ms.status == UNAVAILABLE
    assert "execute_prepared" not in profile.identity.run.execution_prefixes
    assert profile.identity.run.prepared_statement_cleanup == "deallocated"  # the plan stage still ran
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        from fhir4ds.profile.capture import capture_profile

        translate_only = capture_profile(  # plan=False: the statement is not planned
            connection, identity=_TINY_IDENTITY, cql_text=_CQL, library_loader=None,
            populations={"IP": "IP"}, patient_ids=["p1"], repeats=0, plan=False,
        )
    finally:
        connection.close()
    stage = translate_only.stages.execute_prepared_ms
    assert stage.completion == NOT_RUN and "translate-only" in stage.median.reason


def test_a_failing_execute_of_the_prepared_statement_is_recorded_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """The raw execution stays the capture's answer; the prepared stage is incomplete with the
    error as its reason, and the capture's statement is still deallocated."""
    original = capture_module._execute

    def refuse(connection, text, parameters=None):  # noqa: ANN001
        if text.startswith("EXECUTE "):
            raise duckdb.Error("injected EXECUTE refusal")
        return original(connection, text, parameters)

    monkeypatch.setattr(capture_module, "_execute", refuse)
    profile, connection = _tiny(_TINY_IDENTITY, repeats=2)
    try:
        prepared = profile.stages.execute_prepared_ms
        assert profile.error is None and profile.stages.execute_ms.completion == COMPLETE
        assert prepared.completion == INCOMPLETE and "injected execute refusal" in prepared.median.reason.lower()
        assert prepared.samples == [] and prepared.median.status == UNAVAILABLE and prepared.first_run_ms.status == UNAVAILABLE
        assert profile.identity.run.prepared_statement_cleanup == "deallocated"
        from .test_prepared_statement import _prepared

        assert profile.identity.run.prepared_statement not in _prepared(connection)
        assert Profile.from_dict(profile.to_dict()) == profile
        for text in (render_markdown(profile), render_html(profile)):
            assert "incomplete" in text.lower() or "unavailable" in text.lower()
    finally:
        connection.close()


def test_a_failure_of_the_raw_execution_leaves_the_prepared_stage_unavailable() -> None:
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        from fhir4ds.profile.capture import capture_profile

        profile = capture_profile(  # no `resources` table: PREPARE fails
            connection, identity=_TINY_IDENTITY, cql_text=_CQL, library_loader=None,
            populations={"IP": "IP"}, patient_ids=["p1"], repeats=2,
        )
    finally:
        connection.close()
    assert profile.error is not None
    prepared = profile.stages.execute_prepared_ms
    assert prepared.completion == NOT_RUN and prepared.median.status == UNAVAILABLE
    assert "the statement failed at plan" in prepared.median.reason
    assert "execute_prepared" not in profile.identity.run.execution_prefixes


def test_the_limitations_and_the_note_never_call_plan_ms_a_part_of_execute_ms() -> None:
    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    assert not any("plan_ms + execute_ms" in text for text in (profile.stages.overlap_note, *profile.limitations))
