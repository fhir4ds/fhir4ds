"""The NATIVE engines answer from the same explicit evaluation request (FHIR4-167, stage 2a).

Stage 1 (``test_fhir4_167_evaluation_request.py``) made the evaluation request
explicit for the Python engine and the translator.  The C++ engines still took
the request OFFSET from the host clock (``localtime_r`` in ``boundary.cpp``)
and Now/Today/TimeOfDay from the system clock, so on a host in America/Chicago
the bundled extensions disagreed with the Python engine and with UTC.

CQL 1.5.3 (2019May STU4) Appendix B, the rules stage 1 quoted:

* 3.19 ToDateTime: "If no timezone offset is supplied, the timezone offset of
  the evaluation request timestamp is assumed."
* 8.9 Now: "The Now operator returns the date and time of the start timestamp
  associated with the evaluation request." ... "The operation will always
  return the same value within any given evaluation".
* 8.18 Today / 8.17 TimeOfDay: "the date"/"the time of day" of that timestamp.

EVALUATION POLICY (Joel, 2026-12-22): the default fhir4ds evaluation is UTC;
a caller-supplied evaluation timestamp is honoured; nothing reads the host
clock for the offset; and the engines must agree - the Python fallback, the
native C++ (Python registered) and the no-Python C++ surface give IDENTICAL
answers for the same request, in every host zone.

The state lives ONCE per process (``extensions/common/evaluation_request.hpp``)
and both bundled extensions read it and register the two setters over it
(``cql_set_evaluation_offset``, ``cql_set_evaluation_timestamp``).

Every (surface, host zone) pair runs in a child interpreter (``TZ`` and the
request state are process properties); each child answers every request mode,
the DEFAULT first, before any setter is called.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import fhir4ds
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.extension_staging import staged_extension_path
from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import bundled_extension_paths

HERE = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[5]
CHILD = HERE / "fhir4_167_native_child.py"
SURFACES = ("fallback", "native", "nopy")
ZONES = ("UTC", "America/Chicago", "Asia/Tokyo")
OFFSETS = (0, -360, 330, 585, 840, -840)
STAMP = "2026-12-31T23:30:00+05:30"
STAMP_UTC = "2027-01-01T00:00:00+00:00"

# (mode, expected CQL answers Flip/NotFlip/Day/Hour/Overlaps/Starts/Ends/SameOrBefore)
EXPECTED_ROWS = {
    "default": [False, False, False, True, True, False, False, False],
    "off:0": [False, False, False, True, True, False, False, False],
    "off:-360": [True, False, False, True, True, False, False, False],
    "off:330": [False, False, False, True, True, False, False, False],
    "off:585": [False, False, False, True, True, False, False, False],
    "off:840": [False, False, False, True, True, False, False, False],
    "off:-840": [True, False, False, True, True, False, False, False],
    f"stamp:{STAMP}": [False, False, False, True, True, False, False, False],
    f"stamp:{STAMP_UTC}": [False, False, False, True, True, False, False, False],
}
# (battery label, expected by request offset in minutes; None = the clock-decided entries)
EXPECTED_BATTERY = {
    "timezoneOffset_offsetless": {0: "0.0", -360: "-6.0", 330: "5.5", 585: "9.75", 840: "14.0", -840: "-14.0"},
    "timezoneOffset_Z": {m: "0.0" for m in OFFSETS},
    # The CMS143 shape at UDF level: the period carries +00:00, the
    # measurement period inherits the request offset (ToDateTime rule).
    "includedIn_Z_offsetless": {0: "False", -360: "True", 330: "False", 585: "False", 840: "False", -840: "True"},
    "includes_offsetless_Z": {0: "False", -360: "True", 330: "False", 585: "False", 840: "False", -840: "True"},
    "includedIn_Z": {m: "False" for m in OFFSETS},
    "includedIn_day": {m: "False" for m in OFFSETS},
    "includedIn_plus": {m: "False" for m in OFFSETS},
    "includedIn_minus": {m: "False" for m in OFFSETS},
    "overlaps_offsetless": {m: "True" for m in OFFSETS},
    "overlaps_day": {m: "False" for m in OFFSETS},
    "overlaps_day_minus": {m: "True" for m in OFFSETS},
    "onOrBefore_offsetless": {0: "False", -360: "False", 330: "True", 585: "True", 840: "True", -840: "False"},
    "onOrAfter_offsetless": {0: "False", -360: "False", 330: "True", 585: "True", 840: "True", -840: "False"},
    "after_offsetless": {0: "False", -360: "True", 330: "False", 585: "False", 840: "False", -840: "True"},
    "before_offsetless": {0: "False", -360: "False", 330: "True", 585: "True", 840: "True", -840: "False"},
    "before_Z": {0: "False", -360: "False", 330: "True", 585: "True", 840: "True", -840: "False"},
    "before_minus": {0: "False", -360: "False", 330: "True", 585: "True", 840: "True", -840: "False"},
    # An hour-precision pair whose bounds ALL carry offsets never moves.
    "before_hour_offsets": {m: "False" for m in OFFSETS},
    "sameDay_offsetless": {m: "False" for m in OFFSETS},
    "sameOrBeforeDay": {m: "True" for m in OFFSETS},
}

_answers: dict[tuple[str, str], dict] = {}


def answers(surface: str, zone: str) -> dict:
    """The child's answers for (surface, zone), each child run once per session."""
    key = (surface, zone)
    if key in _answers:
        return _answers[key]
    program = CHILD.read_text()
    # The CQL under test travels in the child's own source (CQL = """...""").
    match = re.search(r'^CQL = """\n(.*?)^"""', program, re.S | re.M)
    assert match, "the child program must define CQL"
    cql_file = Path(os.environ.get("TMPDIR", "/tmp")) / f"f167-flip-{os.getpid()}.cql"
    cql_file.write_text(match.group(1))
    env = dict(os.environ)
    env["TZ"] = zone
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    done = subprocess.run(
        [sys.executable, str(CHILD), surface, str(cql_file)],
        capture_output=True, text=True, env=env, check=False,
    )
    assert done.returncode == 0, f"{surface} in {zone}:\n{done.stderr[-4000:]}"
    _answers[key] = json.loads(done.stdout.strip().splitlines()[-1])
    return _answers[key]


def _request_offset(mode: str) -> int:
    if mode == "default":
        return 0
    if mode.startswith("off:"):
        return int(mode.split(":", 1)[1])
    return {"stamp:" + STAMP: 330, "stamp:" + STAMP_UTC: 0}[mode]


# Stage 2b: the SQL macros Now()/Today()/TimeOfDay()/ToString read the engine's
# request on every surface, the no-Python one included (its macro bundle comes
# from the shipped browser bundle, which stage 2b re-captured).  So the whole
# ``direct`` row is compared on all three surfaces; nothing is exempt any more.


def _boolean_answers(answer: dict) -> list:
    """Everything a fixed request decides (no clock in it)."""
    return [answer["rows"][0][1:9], answer["battery"]]


def _battery(answer: dict) -> dict:
    return dict(answer["battery"])


# ---------------------------------------------------------------- test 1: default


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("surface", SURFACES)
def test_1_default_evaluation_is_utc_in_every_host_zone(surface, zone):
    """Default request: the CMS143 shape is FALSE in UTC, Chicago and Tokyo alike."""
    answer = answers(surface, zone)["default"]
    got = [v == "True" for v in answer["rows"][0][1:9]]
    assert got == EXPECTED_ROWS["default"], (surface, zone, answer["rows"])
    battery = _battery(answer)
    assert battery["timezoneOffset_offsetless"] == "0.0", (surface, zone, battery)
    assert battery["includedIn_Z_offsetless"] == "False" and battery["onOrBefore_offsetless"] == "False"
    now, _today, _tod, macro_now, _macro_today, _macro_tod, offset, to_string, *_ = answer["direct"]
    assert now.endswith("+00:00") and macro_now.endswith("+00:00") and offset == "0.0"
    assert to_string == "2024-01-01T10:00+00:00", (surface, zone, to_string)


def test_1_three_surfaces_agree_in_all_three_zones_under_the_default_request():
    for zone in ZONES:
        reference = _boolean_answers(answers("fallback", zone)["default"])
        for surface in SURFACES[1:]:
            assert _boolean_answers(answers(surface, zone)["default"]) == reference, (surface, zone)
    for zone in ZONES[1:]:
        assert _boolean_answers(answers("fallback", zone)["default"]) == _boolean_answers(
            answers("fallback", "UTC")["default"]
        ), zone


# ---------------------------------------------------------------- test 2: fixed timestamp


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("surface", SURFACES)
def test_2_supplied_timestamp_is_the_instant_of_now_today_timeofday(surface, zone):
    """2026-12-31T23:30+05:30: native UDFs, macros and FHIRPath now() are that instant."""
    answer = answers(surface, zone)[f"stamp:{STAMP}"]
    got = answer["direct"]
    assert got[:3] == ["2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00"], (surface, zone, got)
    assert got[6] == "5.5" and got[8:13] == [  # cqlTimezoneOffset; FHIRPath now/today/timeOfDay, now() = now()
        "2026-12-31T23:30:00+05:30", "2026-12-31", "23:30:00.000", "true", "36",
    ], (surface, zone, got)  # AgeInYears('1990-01-01') at 2026-12-31
    # The macros (3-5) and ToString (7) take the WRITTEN offset from the request
    # on all three surfaces.  CQL 1.5.3 8.5 DateTime: "If timezoneOffset is not
    # specified, it is defaulted to the timezone offset of the evaluation
    # request", and 8.9 Now returns "the start timestamp associated with the
    # evaluation request" "with the same timezone offset information as the
    # data delivered with the evaluation request": a supplied
    # 2026-12-31T23:30+05:30 is honoured, not rewritten to UTC.
    assert got[3:6] == ["2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00"], (surface, zone, got)
    assert got[7] == "2024-01-01T10:00+05:30", (surface, zone, got)
    # The translator renders the fixed instant as literals; the comparisons
    # answer as under a +05:30 request.
    assert "SELECT _pt.patient_id, '2026-12-31T23:30:00.000+05:30' AS value FROM _patients AS _pt" in (
        answer["literals"]
    )
    assert answer["rows"][0][9:12] == ["2026-12-31T23:30:00.000+05:30", "2026-12-31", "T23:30:00"]
    assert [v == "True" for v in answer["rows"][0][1:9]] == EXPECTED_ROWS[f"stamp:{STAMP}"]
    assert _battery(answer)["timezoneOffset_offsetless"] == "5.5"
    assert _battery(answer)["onOrBefore_offsetless"] == "True"


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("surface", SURFACES)
def test_2_fixed_instant_written_in_utc(surface, zone):
    got = answers(surface, zone)[f"stamp:{STAMP_UTC}"]["direct"]
    assert got == [
        "2027-01-01T00:00:00.000+00:00", "2027-01-01", "T00:00:00",  # UDFs
        "2027-01-01T00:00:00.000+00:00", "2027-01-01", "T00:00:00",  # macros
        "0.0",  # cqlTimezoneOffset
        "2024-01-01T10:00+00:00",  # ToString
        "2027-01-01T00:00:00+00:00", "2027-01-01", "00:00:00.000", "true",  # FHIRPath
        "37",  # AgeInYears('1990-01-01') at 2027-01-01
    ], (surface, zone, got)


@pytest.mark.parametrize("zone", ZONES)
def test_2_fixed_timestamp_three_surfaces_agree_and_zones_agree(zone):
    reference = answers("fallback", zone)[f"stamp:{STAMP}"]
    for surface in SURFACES[1:]:
        other = answers(surface, zone)[f"stamp:{STAMP}"]
        assert _boolean_answers(other) == _boolean_answers(reference), (surface, zone)
        assert other["direct"] == reference["direct"], (surface, zone)


# ---------------------------------------------------------------- test 3: two offsets


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("surface", SURFACES)
def test_3_two_supplied_offsets_give_the_spec_correct_answers(surface, zone):
    """0 -> the CMS143 period is outside the measurement period; -06:00 -> inside.

    ToDateTime (3.19): the measurement period's bounds carry no offset, so
    they are -06:00 under a -06:00 request, and Interval Includes (9.12)
    compares them as instants.  An hour-precision pair whose bounds ALL carry
    offsets does not move.
    """
    utc = answers(surface, zone)["off:0"]
    chicago = answers(surface, zone)["off:-360"]
    assert utc["rows"][0][1] == "False" and chicago["rows"][0][1] == "True", (surface, zone)
    assert _battery(utc)["includedIn_Z_offsetless"] == "False"
    assert _battery(chicago)["includedIn_Z_offsetless"] == "True"
    assert _battery(utc)["before_hour_offsets"] == _battery(chicago)["before_hour_offsets"] == "False"
    for answer in (utc, chicago):
        assert answer["rows"][0][2:9] == ["False", "False", "True", "True", "False", "False", "False"]
    assert utc["direct"][0].endswith("+00:00") and chicago["direct"][0].endswith("-06:00")
    assert utc["direct"][6] == "0.0" and chicago["direct"][6] == "-6.0"
    assert utc["direct"][7] == "2024-01-01T10:00+00:00", (surface, zone)
    assert chicago["direct"][7] == "2024-01-01T10:00-06:00", (surface, zone)


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("mode", ["off:0", "off:-360", "off:330", "off:585", "off:840", "off:-840"])
def test_3_battery_agrees_on_the_three_surfaces(zone, mode):
    """day- and hour-precision comparisons, offset-less / Z / +hh:mm / -hh:mm operands."""
    reference = _boolean_answers(answers("fallback", zone)[mode])
    for surface in SURFACES[1:]:
        assert _boolean_answers(answers(surface, zone)[mode]) == reference, (surface, zone, mode)


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("surface", SURFACES)
def test_3_every_offset_answers_the_same_in_every_zone(surface, zone):
    reference = answers(surface, "UTC")
    for mode in ["default", "off:0", "off:-360", "off:330", "off:585", f"stamp:{STAMP}"]:
        assert _boolean_answers(answers(surface, zone)[mode]) == _boolean_answers(reference[mode]), (zone, mode)


# ---------------------------------------------------------------- test 4: fractional hours


def _engine_precision(moment: datetime) -> datetime:
    """The clock at the engine's precision: a CQL DateTime is truncated to the millisecond,
    so the engine's Now() can be up to 999 microseconds EARLIER than a Python clock taken
    just before the call."""
    return moment.replace(microsecond=(moment.microsecond // 1000) * 1000)


@pytest.mark.parametrize("surface", SURFACES)
def test_4_fractional_hour_offsets_through_the_setter(surface):
    """+05:30 (330) and +09:45 (585): the offset reaches cqlTimezoneOffset, a
    comparison and the Now family."""
    for minutes, suffix in ((330, "+05:30"), (585, "+09:45")):
        answer = answers(surface, "UTC")[f"off:{minutes}"]
        direct = answer["direct"]
        now, today, timeofday = direct[0], direct[1], direct[2]
        zone = timezone(timedelta(minutes=minutes))
        # The live clock: the child took two Python clocks immediately around the engine
        # call; the engine's Now() lies between them (the lower clock floored to the engine's
        # millisecond precision, 1 s of slack above for rendering), in the request's offset.
        before = _engine_precision(datetime.fromisoformat(answer["clock_before"]).astimezone(zone))
        after = datetime.fromisoformat(answer["clock_after"]).astimezone(zone)
        engine_now = datetime.fromisoformat(now)
        assert before <= engine_now <= after + timedelta(seconds=1), (surface, minutes, now, before, after)
        assert today in {before.date().isoformat(), after.date().isoformat()}, (surface, minutes, today)
        # The live clock: the values are read a few seconds apart, so compare instants.
        clock = datetime.fromisoformat(now).replace(tzinfo=None)
        hour, minute, second = (int(part) for part in timeofday[1:].split(":"))
        clock_of_timeofday = clock.replace(hour=hour, minute=minute, second=second)
        assert abs((clock - clock_of_timeofday).total_seconds()) < 5, (surface, now, timeofday)
        assert abs((datetime.fromisoformat(now) - datetime.fromisoformat(direct[8])).total_seconds()) < 5
        assert direct[9] == today and direct[10] == timeofday[1:] + ".000"
        battery = _battery(answer)
        assert battery["onOrBefore_offsetless"] == "True" and battery["after_offsetless"] == "False"
    boundary = answers(surface, "UTC")
    assert _battery(boundary["off:840"])["timezoneOffset_offsetless"] == "14.0"
    assert _battery(boundary["off:-840"])["timezoneOffset_offsetless"] == "-14.0"


@pytest.mark.parametrize("surface", SURFACES)
def test_4_the_spec_values_by_offset(surface):
    answer = answers(surface, "UTC")
    for label, by_offset in EXPECTED_BATTERY.items():
        for minutes, expected in by_offset.items():
            assert _battery(answer[f"off:{minutes}"])[label] == expected, (surface, label, minutes)
    for mode, expected in EXPECTED_ROWS.items():
        assert [v == "True" for v in answer[mode]["rows"][0][1:9]] == expected, (surface, mode)


# ---------------------------------------------------------------- test 5: the native state


def _fresh_native_connection():
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert fhir4ds.register(con) == {"fhirpath_cpp": True, "cql_cpp": True}
    return con


@pytest.fixture
def native():
    con = _fresh_native_connection()
    yield con
    con.execute("SELECT cql_set_evaluation_offset(0), cql_set_evaluation_timestamp(0)")
    con.close()


def test_5_both_extensions_read_one_state_whichever_loads_first():
    """ONE definition: load fhirpath first, then cql, and the reverse."""
    fhirpath_bundle, cql_bundle = [staged_extension_path(p) for p in bundled_extension_paths()]
    assert fhirpath_bundle.name == "fhirpath.duckdb_extension"
    assert cql_bundle.name == "cql.duckdb_extension"
    epoch_ms = int(datetime.fromisoformat(STAMP).timestamp() * 1000)
    for order in ((fhirpath_bundle, cql_bundle), (cql_bundle, fhirpath_bundle)):
        con = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
        try:
            for path in order:
                con.execute(f"LOAD '{path}'")
            con.execute("SELECT cql_set_evaluation_offset(330), cql_set_evaluation_timestamp(?)", [epoch_ms])
            got = con.execute(
                "SELECT dateTimeNow(), fhirpath_text('{\"resourceType\":\"Patient\"}', 'now()'), "
                "fhirpath_text('{\"resourceType\":\"Patient\"}', 'today()'), cqlTimezoneOffset('2024-01-01T10:00')"
            ).fetchone()
            # Each element is served by a DIFFERENT extension: all see the one request.
            assert got == ("2026-12-31T23:30:00.000+05:30", "2026-12-31T23:30:00+05:30", "2026-12-31", 5.5), (
                [p.name for p in order], got
            )
        finally:
            con.close()


def test_5_setters_validate_the_offset_range_and_return_the_value(native):
    assert native.execute("SELECT cql_set_evaluation_offset(330)").fetchone() == (330,)
    assert native.execute("SELECT cql_set_evaluation_offset(NULL) IS NULL").fetchone() == (True,)
    assert native.execute("SELECT cql_set_evaluation_timestamp(123456789), cql_set_evaluation_timestamp(0)").fetchone() == (
        123456789, 0
    )
    for bad in (841, -841, 100000):
        with pytest.raises(duckdb.InvalidInputException, match=r"cql_set_evaluation_offset: -?%d" % bad):
            native.execute("SELECT cql_set_evaluation_offset(?)", [bad])
    # A rejected value changes nothing.
    assert native.execute("SELECT cqlTimezoneOffset('2024-01-01T10:00')").fetchone() == (5.5,)


def test_5_one_instant_within_an_evaluation(native):
    """CQL 8.9: "The operation will always return the same value within any given evaluation"."""
    native.execute("SELECT cql_set_evaluation_offset(0), cql_set_evaluation_timestamp(0)")
    seconds = native.execute(
        "SELECT CAST(substr(dateTimeNow(), 1, 19) AS TIMESTAMP) = CAST(substr(dateTimeNow(), 1, 19) AS TIMESTAMP), "
        "       fhirpath_bool('{\"resourceType\":\"Patient\"}', 'now() = now()')"
    ).fetchone()
    assert seconds == (True, True)


def test_5_clearing_the_fixed_instant_returns_to_the_live_clock():
    """Recorded by the child (it is the last request it makes)."""
    for surface in ("native", "nopy"):
        live = answers(surface, "UTC")["after_clear"]["direct"]
        now = datetime.fromisoformat(live[0])
        assert now.utcoffset() == timezone.utc.utcoffset(None), (surface, live[0])
        # Live clock: the engine's Now() lies between the two Python clocks the child took
        # immediately around the call (the lower clock floored to the engine's millisecond precision; 1 s of slack
        # above for rendering), not within a
        # tolerance of a clock read later, at assertion time.
        before = _engine_precision(
            datetime.fromisoformat(answers(surface, "UTC")["after_clear"]["clock_before"])
        )
        after = datetime.fromisoformat(answers(surface, "UTC")["after_clear"]["clock_after"])
        assert before <= now <= after + timedelta(seconds=1), (surface, live[0], before, after)
        assert live[6] == "0.0" and live[8].endswith("+00:00"), (surface, live)


# ---------------------------------------------------------------- test 6: source guard


def test_6_no_host_clock_local_time_reader_is_left_in_the_extensions():
    """No source of the host's zone: the offset is the explicit request only."""
    banned = re.compile(r"\blocaltime\b|\blocaltime_r\b|\btzset\b|getenv\(\s*\"TZ\"|\btimegm\b|strftime\(%c")
    roots = [REPO_ROOT / "extensions" / "cql" / "src", REPO_ROOT / "extensions" / "fhirpath" / "src"]
    hits = []
    for root in roots:
        assert root.is_dir(), root
        for path in sorted(root.rglob("*")):
            if path.suffix not in (".cpp", ".hpp", ".h", ".c"):
                continue
            text = path.read_bytes().replace(b"\x00", b"").decode("utf-8", "replace")
            for match in banned.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                hits.append(f"{path.relative_to(REPO_ROOT)}:{line}: {match.group(0)}")
    assert hits == [], "host local-time readers left in the extensions:\n" + "\n".join(hits)


def test_6_the_live_clock_is_read_in_one_place_only():
    """``system_clock::now()`` / ``time(nullptr)``: the LIVE INSTANT, only in the shared state."""
    clock = re.compile(r"system_clock::now\(\)|time\(nullptr\)")
    allowed = {"extensions/common/evaluation_request.hpp"}
    found = set()
    for root in (REPO_ROOT / "extensions" / "cql" / "src", REPO_ROOT / "extensions" / "fhirpath" / "src",
                 REPO_ROOT / "extensions" / "common"):
        for path in sorted(root.rglob("*")):
            if path.suffix not in (".cpp", ".hpp", ".h", ".c"):
                continue
            text = path.read_bytes().replace(b"\x00", b"").decode("utf-8", "replace")
            if clock.search(text):
                found.add(str(path.relative_to(REPO_ROOT)))
    assert found == allowed, found
    # ... and the header's CODE has no local-time conversion (its comment names the old defect).
    header_code = "\n".join(
        line for line in (REPO_ROOT / "extensions/common/evaluation_request.hpp").read_text().splitlines()
        if not line.lstrip().startswith("//")
    )
    assert not re.search(r"\blocaltime|\btzset|getenv", header_code)


def test_6_shared_state_is_default_visible_so_two_extensions_bind_to_one_object():
    header = (REPO_ROOT / "extensions" / "common" / "evaluation_request.hpp").read_text()
    assert "__attribute__((visibility(\"default\")))" in header
    assert 'static EvaluationRequestState state;' in header
    for source in ("extensions/cql/src/cql_extension.cpp", "extensions/fhirpath/src/fhirpath_extension.cpp"):
        assert "RegisterEvaluationRequestSetters(loader)" in (REPO_ROOT / source).read_text(), source


def test_6b_every_native_scalar_is_marked_fallible_for_duckdb_2():
    """DuckDB 2.0 rethrows an execution error from a non-fallible scalar as an
    INTERNAL error and invalidates the database (ThrowNonFallibleFunctionError),
    so the setters' range check and SingletonFrom's multi-element error must come
    from functions that call SetFallible(). Source-level guard: the bundled
    binaries are rebuilt apart from this tree."""
    cql = (REPO_ROOT / "extensions/cql/src/cql_extension.cpp").read_text()
    helper = cql[cql.index("static void RegisterSpecialScalar(") :]
    helper = helper[: helper.index("\n}\n")]
    assert "sf.SetFallible();" in helper
    setters = (REPO_ROOT / "extensions/common/evaluation_request_setters.hpp").read_text()
    assert "set_offset.SetFallible();" in setters and "set_timestamp.SetFallible();" in setters
    fhirpath = (REPO_ROOT / "extensions/fhirpath/src/fhirpath_extension.cpp").read_text()
    registered = re.findall(r"loader\.RegisterFunction\((\w+)\);", fhirpath)
    assert len(registered) > 5
    for name in registered:
        assert f"{name}.SetFallible();" in fhirpath, name


def test_6_python_setter_sets_the_python_state_in_step():
    from fhir4ds.evaluation import EvaluationRequest, current_evaluation_request, set_evaluation_request

    previous = current_evaluation_request()
    con = _fresh_native_connection()
    try:
        request = fhir4ds.set_evaluation_request(con, datetime.fromisoformat(STAMP))
        assert request == EvaluationRequest(offset_minutes=330, timestamp=datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc))
        assert current_evaluation_request() is request
        assert con.execute("SELECT dateTimeNow(), cqlTimezoneOffset('2024-01-01T10:00')").fetchone() == (
            "2026-12-31T23:30:00.000+05:30", 5.5
        )
        fhir4ds.set_evaluation_request(con, None, offset_minutes=-360)
        assert current_evaluation_request().offset_minutes == -360
        assert con.execute("SELECT dateTimeToday() = CAST(Today() AS VARCHAR), cqlTimezoneOffset('2024-01-01T10:00')").fetchone() == (
            True, -6.0
        )
    finally:
        set_evaluation_request(previous)
        fhir4ds.set_evaluation_request(con, None)
        con.close()


def test_7_setters_are_volatile_a_folded_call_does_not_move_the_request():
    """The setters change process-wide state, so DuckDB must not fold them.

    `SELECT cql_set_evaluation_offset(60) WHERE false` produces no row; a
    constant-folded setter still moved the offset of the process (REV-A-001).
    The function is declared volatile in the source (first assertion) and the
    shipped bundle behaves that way (second part; needs a bundle built from
    this source).
    """
    setters = (REPO_ROOT / "extensions/common/evaluation_request_setters.hpp").read_text()
    assert setters.count("SetVolatile()") == 2, "both setters must be registered volatile"
    con = _fresh_native_connection()
    try:
        fhir4ds.set_evaluation_request(con, None)
        con.execute("SELECT cql_set_evaluation_offset(60) WHERE false")
        con.execute("SELECT CASE WHEN 1 = 2 THEN cql_set_evaluation_offset(75) END")
        con.execute("SELECT cql_set_evaluation_timestamp(1) FROM range(0)")
        assert con.execute("SELECT cqlTimezoneOffset('2024-01-01T10:00')").fetchone()[0] == 0.0
        assert con.execute("SELECT abs(date_diff('second', dateTimeNow()::TIMESTAMP, now()::TIMESTAMP)) < 60").fetchone()[0]
        con.execute("SELECT cql_set_evaluation_offset(60) WHERE true")
        assert con.execute("SELECT cqlTimezoneOffset('2024-01-01T10:00')").fetchone()[0] == 1.0
    finally:
        fhir4ds.set_evaluation_request(con, None)
        con.close()
