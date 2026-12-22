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
from fhir4ds.cql.duckdb import evaluation as evaluation_module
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
    """Every test starts and ends on the default request: UTC, live clock."""
    previous = evaluation_module.current_evaluation_request()
    evaluation_module.set_evaluation_request(None)
    yield
    evaluation_module.set_evaluation_request(previous)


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
