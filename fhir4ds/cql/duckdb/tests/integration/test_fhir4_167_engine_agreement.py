"""ONE RULE for a caller-supplied evaluation request (FHIR4-167 stage 2b).

The evaluation timestamp is captured ONCE per evaluation and shared by the
translator, the native C++, the Python and the WASM implementations (Joel's
policy).  Two ways exist to supply it, and this file pins what each covers:

* ``evaluation_timestamp`` / ``evaluation_offset_minutes`` on a pure
  TRANSLATION entry point (``CQLToSQLTranslator``, ``translate_cql``,
  ``translate_library_to_sql``, ``translate_library_to_population_sql``)
  configures the translator only: the SQL carries literals of that instant.
  There is no engine to configure, so ``fhir4ds.set_evaluation_request(
  connection, ...)`` must be called with the same request before the SQL is
  executed - otherwise the engine's Now/Today/TimeOfDay UDFs and macros still
  answer from the request in force (the live clock at UTC by default).
* ``evaluate_measure(..., evaluation_timestamp=...)`` HAS a connection, so it
  applies the request to the engines through the same code path as
  ``set_evaluation_request``; nothing else is needed.

In every agreeing case: translator literal == native UDF == Python UDF ==
the ``Now()``/``Today()``/``TimeOfDay()`` macros.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import duckdb
import pytest

import fhir4ds
from fhir4ds import evaluation as evaluation_module
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator

pytestmark = [pytest.mark.integration]

CQL = """
library NowCheck version '1'
context Patient
define N: Now()
define D: Today()
define T: TimeOfDay()
"""
COLUMNS = {"N": "N", "D": "D", "T": "T"}

STAMP = datetime(2030, 1, 2, 3, 4, tzinfo=timezone(timedelta(minutes=330)))
# 2030-01-02T03:04+05:30
EXPECTED = ("2030-01-02T03:04:00.000+05:30", "2030-01-02", "T03:04:00")


@pytest.fixture(autouse=True)
def default_request():
    """Every test starts and ends on the default request: UTC, live clock —
    in BOTH engines.  The native request state is process-wide
    (extensions/common/evaluation_request.hpp, shared by every later
    connection in this process), so resetting only the Python request leaks
    the last offset into whatever test file runs next: the wasm cpp-surface
    intervalOverlaps assertion flipped None->True/False in CI exactly this
    way (sweep shard 6, PR #148, when xdist dealt both files to one worker)."""
    previous = evaluation_module.current_evaluation_request()
    evaluation_module.set_evaluation_request(None)
    yield
    evaluation_module.set_evaluation_request(previous)
    _apply_request_to_native(previous)


def _apply_request_to_native(request: evaluation_module.EvaluationRequest) -> None:
    """Restore the native engines' process-wide request to ``request``.

    The public setter performs the native reset when the loaded extensions
    provide it (core.set_evaluation_request); on a Python-fallback host there
    is nothing native to reset and the call is a documented no-op there.
    """
    con = fhir4ds.create_connection()
    try:
        fhir4ds.set_evaluation_request(con, request.timestamp, offset_minutes=request.offset_minutes)
    finally:
        con.close()


def _connection(native: bool):
    if not native:
        real_version = duckdb.__version__
        duckdb.__version__ = "0.0.0-forced-python-fallback"
        try:
            con = duckdb.connect()
            status = fhir4ds.register(con)
        finally:
            duckdb.__version__ = real_version
        assert status == {"fhirpath_cpp": False, "cql_cpp": False}, status
    else:
        con = fhir4ds.create_connection()
        status = fhir4ds.register(con)
        assert status == {"fhirpath_cpp": True, "cql_cpp": True}, status
    con.execute(
        "CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource VARCHAR, patient_ref VARCHAR)"
    )
    con.execute(
        "INSERT INTO resources VALUES ('p1', 'Patient', "
        "'{\"resourceType\":\"Patient\",\"id\":\"p1\"}', 'p1')"
    )
    return con


def _engine_now(con) -> tuple:
    """What the ENGINE answers: the UDFs and the SQL macros, on this connection."""
    return con.execute(
        "SELECT dateTimeNow(), dateTimeToday(), dateTimeTimeOfDay(), "
        "Now(), CAST(Today() AS VARCHAR), TimeOfDay()"
    ).fetchone()


def _live_clock_agrees(con, suffix: str) -> bool:
    """UDFs and macros answer from the live clock at the request offset.

    Compared at second precision: on a live clock the engine reads the clock
    per expression, so two calls in one SELECT may straddle a millisecond.
    """
    udfs, macros = _engine_now(con)[:3], _engine_now(con)[3:]
    assert udfs[0].endswith(suffix) and macros[0].endswith(suffix)
    assert [value[:19] for value in udfs] == [value[:19] for value in macros]
    assert udfs[1:] == macros[1:]
    return True


def _translated(con, **kwargs) -> tuple:
    translator = CQLToSQLTranslator(connection=con, **kwargs)
    sql = translator.translate_library_to_population_sql(
        library=parse_cql(CQL), output_columns=COLUMNS, parameters={}, patient_ids=None
    )
    return con.execute(sql).fetchone()[1:]


@pytest.mark.parametrize("native", [True, False], ids=["native", "python"])
def test_translate_keyword_covers_the_translator_only_until_the_engine_is_set(native):
    con = _connection(native)
    try:
        literal = _translated(con, evaluation_timestamp=STAMP)
        assert literal == EXPECTED
        # The documented gap: nothing has told the engine yet.
        before = _engine_now(con)
        assert before[:3] != EXPECTED and before[3:] != EXPECTED
        # The documented completion: the same request through the public setter.
        request = fhir4ds.set_evaluation_request(con, STAMP)
        assert request.timestamp == datetime(2030, 1, 1, 21, 34, tzinfo=timezone.utc)
        assert _translated(con, evaluation_timestamp=STAMP) == EXPECTED
        engine = _engine_now(con)
        assert engine[:3] == EXPECTED, "the UDFs must answer from the supplied timestamp"
        assert engine[3:] == EXPECTED, "the SQL macros must answer from the supplied timestamp"
        # An offset-only request moves the engine too, and the macros follow it.
        fhir4ds.set_evaluation_request(con, None, offset_minutes=-360)
        assert _live_clock_agrees(con, "-06:00")
    finally:
        con.close()


def test_translate_entry_point_docstrings_state_the_rule():
    """Each public translation entry point says the keyword covers the translator."""
    import fhir4ds.cql
    import fhir4ds.cql.translator as translator_package
    import fhir4ds.measure

    rule = "set_evaluation_request(connection, ...)"
    assert rule in CQLToSQLTranslator.__init__.__doc__
    for function in (
        translator_package.translate_cql,
        translator_package.translate_library_to_sql,
        CQLToSQLTranslator.translate_library_to_population_sql,
    ):
        assert rule in function.__doc__, function.__name__
    # The entry point that HAS a connection applies the request itself.
    assert "set_evaluation_request" in fhir4ds.cql.evaluate_measure.__doc__
    assert "set_evaluation_request" in fhir4ds.measure.evaluate_measure.__doc__


def test_evaluate_measure_applies_the_request_to_the_engines(tmp_path):
    con = _connection(native=True)
    library = tmp_path / "NowCheck.cql"
    try:
        library.write_text(CQL)
        frame = fhir4ds.evaluate_measure(
            str(library), con, output_columns={"n": "N", "d": "D", "t": "T"},
            evaluation_timestamp=STAMP,
        )
        rows = frame.to_dict("records")
        assert len(rows) == 1
        assert (rows[0]["n"], rows[0]["d"], rows[0]["t"]) == EXPECTED
        # The engine of that connection answers from the same request, without
        # any separate set_evaluation_request call.
        assert _engine_now(con) == EXPECTED + EXPECTED
        # Offset-only request: the offset reaches the engine too.
        fhir4ds.evaluate_measure(
            str(library), con, output_columns={"n": "N"}, evaluation_offset_minutes=585
        )
        assert _live_clock_agrees(con, "+09:45")
    finally:
        con.close()


def test_translated_sql_is_self_contained_for_the_now_family(tmp_path):
    """The literal is in the SQL text: a reader can see the request it carries."""
    con = _connection(native=True)
    try:
        translator = CQLToSQLTranslator(connection=con, evaluation_timestamp=STAMP)
        sql = translator.translate_library_to_population_sql(
            library=parse_cql(CQL), output_columns=COLUMNS, parameters={}, patient_ids=None
        )
    finally:
        con.close()
    assert "'2030-01-02T03:04:00.000+05:30'" in sql
    assert "CURRENT_TIMESTAMP" not in sql


def test_the_fixture_restores_the_native_request_state_too():
    """The leak this module used to cause: its teardown reset only the Python
    request, while the native engines keep ONE process-wide request
    (extensions/common/evaluation_request.hpp).  A later test file in the same
    process then compared offset-less DateTimes under this module's last
    offset: the wasm cpp-surface intervalOverlaps assertion flipped
    None->True/False in CI (sweep shard 6, PR #148, whenever xdist dealt both
    files to one worker).  The offset-sensitive probe below reads the native
    state through the same offset-less-versus-UTC shape."""
    # a NON-default request, applied to the native engine the public way
    con = _connection(native=True)
    try:
        fhir4ds.set_evaluation_request(con, None, offset_minutes=-360)
        assert _offset_sensitive_probe(con) is False, "the probe must flip under a shifted offset"
    finally:
        con.close()
    # the restore this module's fixture performs after every test
    _apply_request_to_native(evaluation_module.EvaluationRequest())
    # a FRESH connection reads the process-wide native state: default again
    con = fhir4ds.create_connection()
    try:
        assert _offset_sensitive_probe(con) is True
    finally:
        con.close()


def _offset_sensitive_probe(con) -> object:
    """A comparison whose answer depends on the assumed evaluation offset.

    The first interval's bounds carry no offset, so the engine assumes the
    evaluation request's; the second is pinned to UTC.  Under the UTC default
    @2026-01-01T00:30:00Z is inside the first interval (True); under a
    -06:00 request the first interval only starts at 06:30Z, so the instant
    is before it (False).  Both bounds use SECOND precision so the answer is
    determined on each side: a second-versus-millisecond probe is no longer
    offset-sensitive because CQL 1.4 combines the two precisions (the wasm
    cpp-surface AMUX-287 assertion is now True under every offset).
    """
    first_half = con.execute(
        "SELECT intervalFromBounds('2026-01-01T00:00:00', '2026-07-01T00:00:00', true, false)"
    ).fetchone()[0]
    half_past = con.execute(
        "SELECT intervalFromBounds("
        "'2026-01-01T00:30:00+00:00', '2026-01-01T00:30:00+00:00', true, true)"
    ).fetchone()[0]
    return con.execute("SELECT intervalOverlaps(?, ?)", [half_past, first_half]).fetchone()[0]
