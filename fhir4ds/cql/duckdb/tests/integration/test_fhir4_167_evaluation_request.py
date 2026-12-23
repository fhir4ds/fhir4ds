"""The evaluation request is explicit; the default evaluation is UTC (FHIR4-167).

Since PR #117 the evaluation timezone was read three unrelated ways - the
Python process's local offset (``datetime.now().astimezone()``), the DuckDB
session ``TimeZone`` behind ``CURRENT_TIMESTAMP`` and the host clock in C++ -
so DQM answers depended on the host's ``TZ`` (qi-core 47/47 in UTC, 44/47 in
America/Chicago).

CQL 1.5.3, 2019May STU4, Appendix B (https://cql.hl7.org/2019May/09-b-cqlreference.html):

* 3.19 ToDateTime: "If no timezone offset is supplied, the timezone offset of
  the evaluation request timestamp is assumed."
* 8.5 DateTime: "If timezoneOffset is not specified, it is defaulted to the
  timezone offset of the evaluation request."
* 8.9 Now: "The Now operator returns the date and time of the start timestamp
  associated with the evaluation request." ... "The operation will always
  return the same value within any given evaluation" ... "allowing the
  evaluation to be performed with the same timezone offset information as the
  data delivered with the evaluation request."
* 8.18 Today: "the date of the start timestamp associated with the evaluation
  request"; 8.17 TimeOfDay: "the time of day of the start timestamp
  associated with the evaluation request".
* After / Before / Same As / Same Or After / Same Or Before and the interval
  forms 9.24-9.26: "As with all date and time calculations, comparisons are
  performed respecting the timezone offset."

EVALUATION POLICY (Joel, 2026-12-22): the default fhir4ds evaluation is UTC;
a caller-supplied evaluation timestamp with an offset is honoured; the
request is captured once and shared; nothing reads the host clock for the
offset.  This file pins the Python fallback engine and the translator (stage
1); the native engines follow in stage 2.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

import fhir4ds
from fhir4ds import evaluation as evaluation_module
from fhir4ds.evaluation import (
    EvaluationRequest,
    current_evaluation_request,
    evaluation_request_from,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
ZONES = ("UTC", "America/Chicago", "Asia/Tokyo")


@pytest.fixture
def fallback_connection(monkeypatch):
    """The Python fallback engine, forced the documented way."""
    monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
    con = duckdb.connect()
    status = fhir4ds.register(con)
    assert status == {"fhirpath_cpp": False, "cql_cpp": False}
    con.execute(
        "CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource VARCHAR, patient_ref VARCHAR)"
    )
    con.execute(
        "INSERT INTO resources VALUES ('p1', 'Patient', "
        "'{\"resourceType\":\"Patient\",\"id\":\"p1\"}', 'p1')"
    )
    yield con
    con.close()


@pytest.fixture(autouse=True)
def default_request():
    """Every test starts and ends on the default request: UTC, live clock."""
    previous = current_evaluation_request()
    evaluation_module.set_evaluation_request(None)
    yield EvaluationRequest()
    evaluation_module.set_evaluation_request(previous)


def _aware(year, month, day, hour, minute=0, offset_minutes=0):
    return datetime(
        year, month, day, hour, minute, tzinfo=timezone(timedelta(minutes=offset_minutes))
    )


def _population_sql(con, cql: str, columns: dict[str, str], **translator_kwargs) -> str:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator import CQLToSQLTranslator

    translator = CQLToSQLTranslator(connection=con, **translator_kwargs)
    return translator.translate_library_to_population_sql(
        library=parse_cql(cql), output_columns=columns, parameters={}, patient_ids=None
    )


def _rows(con, cql: str, columns: dict[str, str], **translator_kwargs):
    sql = _population_sql(con, cql, columns, **translator_kwargs)
    return con.execute(sql).fetchall()


# The CMS143 shape (patient 999429c0): the measurement period is written
# WITHOUT offsets, the Encounter period carries +00:00.  Under a UTC request
# the period ends after the measurement period; under -06:00 the period's
# offset-less bounds ARE -06:00 (ToDateTime rule above), i.e. the measurement
# period runs to 2027-01-01T05:59:59.999Z, and the same encounter is inside.
FLIP_CQL = """
library Flip version '1'
context Patient
define MP: Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]
define Period: Interval[@2026-12-31T23:45:00.000+00:00, @2027-01-01T00:00:00.000+00:00]
define Flip: Period during MP
define NotFlip: Interval[@2026-01-01T00:00:00.000+00:00, @2026-12-31T23:59:59.999+00:00]
  includes end of Period
define Day: @2026-12-31T23:45:00 same day as @2027-01-01T03:00:00+00:00
define Hour: @2026-12-31T23:45:00+00:00 = @2026-12-31T18:45:00-05:00
define N: Now()
define D: Today()
define T: TimeOfDay()
"""
FLIP_COLUMNS = {
    "Flip": "Flip",
    "NotFlip": "NotFlip",
    "Day": "Day",
    "Hour": "Hour",
    "N": "N",
    "D": "D",
    "T": "T",
}

# A child process: the host zone is a PROCESS property (TZ), so zone
# independence is proven in subprocesses, one per zone.
CHILD_PROGRAM = textwrap.dedent(
    """
    import json, sys
    import duckdb
    import fhir4ds

    duckdb.__version__ = "0.0.0-forced-python-fallback"
    con = duckdb.connect()
    assert fhir4ds.register(con) == {"fhirpath_cpp": False, "cql_cpp": False}
    con.execute(
        "CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource VARCHAR, patient_ref VARCHAR)"
    )
    con.execute(
        "INSERT INTO resources VALUES ('p1', 'Patient', "
        "'{\\"resourceType\\":\\"Patient\\",\\"id\\":\\"p1\\"}', 'p1')"
    )
    mode, stamp_text, cql_path = sys.argv[1], sys.argv[2], sys.argv[3]
    if mode != "default":
        # an explicit request offset (minutes); the default request IS UTC
        fhir4ds.set_evaluation_request(con, None, offset_minutes=int(mode))
    stamp = None
    if stamp_text != "-":
        from datetime import datetime
        stamp = datetime.fromisoformat(stamp_text)
        fhir4ds.set_evaluation_request(con, stamp)
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator import CQLToSQLTranslator

    kwargs = {} if stamp is None else {"evaluation_timestamp": stamp}
    translator = CQLToSQLTranslator(connection=con, **kwargs)
    sql = translator.translate_library_to_population_sql(
        library=parse_cql(open(cql_path).read()),
        output_columns={"Flip": "Flip", "NotFlip": "NotFlip", "Day": "Day", "Hour": "Hour",
                        "N": "N", "D": "D", "T": "T"},
        parameters={}, patient_ids=None,
    )
    rows = con.execute(sql).fetchall()
    direct = con.execute(
        "SELECT dateTimeNow(), dateTimeToday(), dateTimeTimeOfDay(), "
        "Now(), CAST(Today() AS VARCHAR), TimeOfDay(), "
        "cqlTimezoneOffset('2024-01-01T10:00'), ToString('2024-01-01T10:00')"
    ).fetchone()
    sql_now = chr(10).join(
        line for line in sql.splitlines()
        if "AS value FROM _patients AS _pt" in line and "strftime" in line
    )
    fixed_now = [line for line in sql.splitlines() if "AS value FROM _patients AS _pt" in line and "T23:30:00.000" in line]
    print(json.dumps({"rows": rows, "direct": direct, "sql_now": sql_now, "fixed_now": fixed_now}))
    """
)


def _run_child(tmp_path: Path, zone: str, mode: str = "default", stamp: str | None = None) -> dict:
    args = [mode, stamp or "-"]
    cql_file = tmp_path / "flip.cql"
    cql_file.write_text(FLIP_CQL)
    program = tmp_path / "child.py"
    program.write_text(CHILD_PROGRAM)
    env = dict(os.environ)
    env["TZ"] = zone
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    done = subprocess.run(
        [sys.executable, str(program), *args, str(cql_file)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def _without_clock(row: list) -> list:
    return list(row[:5])


# ---------------------------------------------------------------- test 1


@pytest.mark.parametrize("zone", ZONES)
def test_1_host_zone_does_not_change_the_default_evaluation(tmp_path, zone):
    """Default evaluation in any host zone == the UTC answer (CMS143: false)."""
    got = _run_child(tmp_path, zone, "default")
    assert _without_clock(got["rows"][0]) == ["p1", False, False, False, True], got
    # The translator's Now family is zone-independent SQL at offset +00:00.
    sql_now = got["sql_now"]
    assert "+00:00" in sql_now and "epoch_ms(CURRENT_TIMESTAMP) + 0 * 60000" in sql_now
    assert not re.search(r"\bCURRENT_DATE\b|\bCURRENT_TIME\b|CAST\(CURRENT_TIMESTAMP AS VARCHAR\)", sql_now)
    # The Python UDFs agree with the translator's instant and offset.
    _pid, _flip, _not_flip, _day, _hour, now_sql_value, today_sql_value, _tod = got["rows"][0]
    direct = got["direct"]
    assert direct[0].endswith("+00:00") and direct[6] == 0.0 and direct[7].endswith("+00:00")
    assert abs((datetime.fromisoformat(direct[0]) - datetime.fromisoformat(now_sql_value)).total_seconds()) < 5
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00", now_sql_value)
    assert direct[1] == today_sql_value == direct[4]
    assert direct[2] == direct[5] and len(direct[2]) == 9 and direct[2].startswith("T")


def test_1_three_zones_give_identical_answers(tmp_path):
    """Day- and hour-precision comparisons, offset-less and offset-bearing, agree in all zones."""
    answers = {zone: _without_clock(_run_child(tmp_path, zone, "default")["rows"][0]) for zone in ZONES}
    assert len({json.dumps(a) for a in answers.values()}) == 1, answers
    utc = answers["UTC"]
    assert utc[1:] == [False, False, False, True]


# ---------------------------------------------------------------- test 2


def test_2_caller_supplied_evaluation_timestamp_is_honoured(tmp_path):
    """set_evaluation_request(con, 2026-12-31T23:30+05:30): Now/Today/TimeOfDay are that instant."""
    utc = _run_child(tmp_path, "UTC", "default", "2026-12-31T23:30:00+05:30")
    chicago = _run_child(tmp_path, "America/Chicago", "default", "2026-12-31T23:30:00+05:30")
    tokyo = _run_child(tmp_path, "Asia/Tokyo", "default", "2026-12-31T23:30:00+05:30")
    assert utc == chicago == tokyo
    _pid, flip, not_flip, day, hour, now, today, timeofday = utc["rows"][0]
    assert (now, today, timeofday) == ("2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00")
    # The fixed timestamp renders as literals: repeatable, no clock in the SQL.
    assert utc["fixed_now"] == ["SELECT _pt.patient_id, '2026-12-31T23:30:00.000+05:30' AS value FROM _patients AS _pt"]
    # The Python UDFs of the Now family say the same.
    assert tuple(utc["direct"][:6]) == (
        "2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00",
        "2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00",
    )
    assert utc["direct"][6] == 5.5 and utc["direct"][7].endswith("+05:30")


def test_2_translator_keyword_and_public_setter_agree(fallback_connection):
    stamp = _aware(2026, 12, 31, 23, 30, offset_minutes=330)
    from_kw = _rows(
        fallback_connection, FLIP_CQL, {"N": "N", "D": "D", "T": "T"}, evaluation_timestamp=stamp
    )[0][1:]
    request = fhir4ds.set_evaluation_request(fallback_connection, stamp)
    assert request == EvaluationRequest(offset_minutes=330, timestamp=datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc))
    via_setter = _rows(fallback_connection, FLIP_CQL, {"N": "N", "D": "D", "T": "T"})[0][1:]
    assert list(from_kw) == list(via_setter) == ["2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00"]
    # The connection's macros follow the request too.
    assert fallback_connection.execute(
        "SELECT Now(), CAST(Today() AS VARCHAR), TimeOfDay()"
    ).fetchone() == ("2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00")


def test_2_a_naive_timestamp_is_an_error_naming_the_reason():
    con = duckdb.connect()
    with pytest.raises(ValueError, match="timezone-aware.*evaluation request offset"):
        fhir4ds.set_evaluation_request(con, datetime(2026, 12, 31, 23, 30))
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluation_request_from(datetime(2026, 12, 31))
    with pytest.raises(ValueError, match="contradicts"):
        evaluation_request_from(_aware(2026, 1, 1, 0, offset_minutes=330), offset_minutes=0)
    with pytest.raises(ValueError, match="14:00"):
        evaluation_request_from(None, offset_minutes=14 * 60 + 1)
    with pytest.raises(TypeError, match="must be a datetime"):
        evaluation_request_from("2026-12-31T23:30:00Z")


def test_2_included_library_shares_the_includers_request(fallback_connection):
    cql = (
        "library Outer version '1'\ninclude Helper version '1' called H\ncontext Patient\n"
        "define N: H.Stamp()\ndefine D: Today()\n"
    )
    loader_calls = []

    def loader(path):
        loader_calls.append(path)
        from fhir4ds.cql.parser import parse_cql

        return parse_cql(
            "library Helper version '1'\ncontext Patient\ndefine function Stamp(): Now()\n"
        )

    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator import CQLToSQLTranslator

    stamp = _aware(2026, 1, 2, 3, 4, offset_minutes=585)
    translator = CQLToSQLTranslator(connection=fallback_connection, library_loader=loader,
                                    evaluation_timestamp=stamp)
    sql = translator.translate_library_to_population_sql(
        library=parse_cql(cql), output_columns={"N": "N", "D": "D"}, parameters={}, patient_ids=None
    )
    assert "'2026-01-02T03:04:00.000+09:45'" in sql and "'2026-01-02'" in sql


# ---------------------------------------------------------------- test 3


@pytest.mark.parametrize("zone", ZONES)
def test_3_two_supplied_offsets_give_the_spec_correct_answers(tmp_path, zone):
    """Offset 0 -> the CMS143 period is outside the measurement period; -06:00 -> inside.

    ToDateTime (3.19): "If no timezone offset is supplied, the timezone offset
    of the evaluation request timestamp is assumed."  The measurement
    period's bounds carry no offset, so they are -06:00 under a -06:00
    request, and Interval Includes (9.12) then compares them as instants:
    "comparisons are performed respecting the timezone offset".  An
    hour-precision pair whose bounds ALL carry offsets does not move.
    """
    utc_request = _run_child(tmp_path, zone, "0")
    chicago_request = _run_child(tmp_path, zone, "-360")
    assert utc_request["rows"][0][1] is False
    assert chicago_request["rows"][0][1] is True
    assert utc_request["direct"][6] == 0.0 and chicago_request["direct"][6] == -6.0
    assert "+00:00" in utc_request["sql_now"] and "-06:00" in chicago_request["sql_now"]
    for got in (utc_request, chicago_request):
        _pid, _flip, not_flip, day, hour, *_ = got["rows"][0]
        assert (not_flip, day, hour) == (False, False, True)


# ---------------------------------------------------------------- test 4


@pytest.mark.parametrize(("minutes", "suffix", "today", "timeofday"), [
    (330, "+05:30", "2026-12-31", "T23:30:00"),
    (585, "+09:45", "2027-01-01", "T03:45:00"),
])
def test_4_fractional_hour_offsets_round_trip(fallback_connection, minutes, suffix, today, timeofday):
    request = fhir4ds.set_evaluation_request(fallback_connection, None, offset_minutes=minutes)
    assert request.offset_minutes == minutes and request.offset_suffix() == suffix
    assert request.now_text().endswith(suffix)
    # Translator: live clock at the offset, written suffix; fixed timestamp as a literal.
    live = _population_sql(fallback_connection, FLIP_CQL, {"N": "N", "D": "D", "T": "T"},
                           evaluation_offset_minutes=minutes)
    assert f"epoch_ms(CURRENT_TIMESTAMP) + {minutes} * 60000" in live and f"'{suffix}'" in live
    stamp = _aware(2026, 12, 31, 18, 0)  # 2026-12-31T18:00Z
    local = stamp.astimezone(timezone(timedelta(minutes=minutes)))
    fixed = _population_sql(fallback_connection, FLIP_CQL, {"N": "N", "D": "D", "T": "T"},
                            evaluation_timestamp=local)
    rows = fallback_connection.execute(fixed).fetchone()[1:]
    assert rows == (f"{local:%Y-%m-%dT%H:%M:%S}.000{suffix}", today, timeofday)
    # UDFs.
    got = fallback_connection.execute(
        "SELECT cqlTimezoneOffset('2024-01-01T10:00'), ToString('2024-01-01T10:00'), "
        "Now(), CAST(Today() AS VARCHAR), TimeOfDay()"
    ).fetchone()
    assert got[0] == minutes / 60 and got[1].endswith(suffix)
    assert got[2].endswith(suffix) and got[3] == datetime.now(timezone(timedelta(minutes=minutes))).date().isoformat()
    assert got[4] == "T" + datetime.now(timezone(timedelta(minutes=minutes))).strftime("%H:%M:%S")
    # The evaluation offset reaches the comparison engine too.
    with_offset = EvaluationRequest(offset_minutes=minutes)
    evaluation_module.set_evaluation_request(with_offset)
    assert current_evaluation_request().offset_minutes == minutes


# ---------------------------------------------------------------- test 5


def test_5_same_fixed_timestamp_is_repeatable_across_zones(tmp_path):
    stamp = "2026-12-31T23:30:00+05:30"
    answers = [json.dumps(_run_child(tmp_path, zone, "default", stamp), sort_keys=True) for zone in ZONES]
    assert len(set(answers)) == 1, answers
    assert json.loads(answers[0])["rows"] == [["p1", False, False, False, True,
                                               "2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00"]]


# ---------------------------------------------------------------- test 6


def test_6_no_host_clock_reader_is_left_in_the_cql_python():
    """No source of the host's zone: nothing may make an answer depend on TZ."""
    banned = {
        r"\.astimezone\(\)": "host local offset (FHIR4-167; use current_evaluation_request())",
        r"\bdate\.today\(\)": "host local date",
        r"\bdatetime\.now\(\)": "naive host local time",
        r"\bdatetime\.today\(\)": "naive host local time",
        r"\.today\(\)\s*\.isoformat": "host local date",
        r"\btime\.localtime\b": "host local time",
        r"\btime\.mktime\b": "host local time",
        r"\.utcoffset\(\)": "offset of a naive value is the host's (aware values use the request)",
    }
    roots = [REPO_ROOT / "fhir4ds" / "cql" / "duckdb" / "udf", REPO_ROOT / "fhir4ds" / "cql" / "translator",
             REPO_ROOT / "fhir4ds" / "cql" / "duckdb" / "macros"]
    hits = []
    for root in roots:
        assert root.is_dir(), root
        for path in sorted(root.rglob("*.py")):
            text = path.read_text()
            for pattern, why in banned.items():
                for match in re.finditer(pattern, text):
                    line = text.count("\n", 0, match.start()) + 1
                    hits.append(f"{path.relative_to(REPO_ROOT)}:{line}: {match.group(0)} ({why})")
    assert hits == [], "host-clock readers left in the CQL Python:\n" + "\n".join(hits)
    # And the current-time family never leans on the session TimeZone.
    for path in roots[-1].rglob("*.py"):
        text = path.read_text()
        for banned_sql in ("CAST(CURRENT_TIMESTAMP AS VARCHAR)", "CURRENT_DATE", "CURRENT_TIME"):
            assert banned_sql not in text, f"{path.name} still uses {banned_sql}"
    # The one request state lives in the NEUTRAL top-level module both engines
    # import (the FHIRPath core must not import CQL).
    assert (REPO_ROOT / "fhir4ds" / "evaluation.py").is_file()
    assert not (REPO_ROOT / "fhir4ds" / "cql" / "duckdb" / "evaluation.py").exists()


def test_6_captured_once_per_evaluation_request():
    """The request is immutable and the default is UTC on the live clock."""
    request = EvaluationRequest()
    assert request.offset_minutes == 0 and request.timestamp is None
    assert current_evaluation_request() == request
    assert EvaluationRequest(offset_minutes=330).offset_suffix() == "+05:30"
    assert EvaluationRequest(offset_minutes=-360).offset_suffix() == "-06:00"
    with pytest.raises(Exception):  # noqa: B017 - frozen dataclass
        request.offset_minutes = 60
    with pytest.raises(TypeError):
        EvaluationRequest(offset_minutes=True)
    with pytest.raises(TypeError):
        EvaluationRequest(timestamp="2026-01-01T00:00:00Z")
