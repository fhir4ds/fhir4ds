"""Child process of test_fhir4_167_native_evaluation_request.py.

The host zone (``TZ``) and the evaluation-request state are PROCESS
properties, so every (surface, zone) pair runs in a fresh interpreter that
answers every request mode in turn.  Run as::

    python fhir4_167_native_child.py <surface> <cql-file>

``surface`` is ``fallback`` (Python engine only), ``native`` (the bundled C++
extensions, Python registered and preferred where the doctrine says so) or
``nopy`` (the staged bundles, no Python UDF).  Prints one JSON line:
``{mode: answer}``, ``mode`` being ``default`` (answered first, before any
setter is called), ``off:<minutes>`` or ``stamp:<iso8601>``.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

import duckdb

import fhir4ds
from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

CQL = """
library Flip version '1'
context Patient
define MP: Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]
define Period: Interval[@2026-12-31T23:45:00.000+00:00, @2027-01-01T00:00:00.000+00:00]
define Flip: Period during MP
define NotFlip: Interval[@2026-01-01T00:00:00.000+00:00, @2026-12-31T23:59:59.999+00:00]
  includes end of Period
define Day: @2026-12-31T23:45:00 same day as @2027-01-01T03:00:00+00:00
define Hour: @2026-12-31T23:45:00+00:00 = @2026-12-31T18:45:00-05:00
define Overlaps: Period overlaps MP
define Starts: Period starts MP
define Ends: Period ends MP
define SameOrBefore: end of Period same day or before end of MP
define N: Now()
define D: Today()
define T: TimeOfDay()
"""
COLUMNS = {"Flip": "Flip", "NotFlip": "NotFlip", "Day": "Day", "Hour": "Hour", "Overlaps": "Overlaps",
           "Starts": "Starts", "Ends": "Ends", "SameOrBefore": "SameOrBefore", "N": "N", "D": "D", "T": "T"}


def _iv(low, high, low_closed=True, high_closed=True):
    return json.dumps({"low": low, "high": high, "lowClosed": low_closed, "highClosed": high_closed})


# Interval operands of the CMS143 shape in the four spellings an author uses:
# offset-less (inherits the request offset), Z, +hh:mm, -hh:mm.
P_OFFSETLESS = _iv("2026-12-31T23:45:00.000", "2027-01-01T00:00:00.000")
P_Z = _iv("2026-12-31T23:45:00.000Z", "2027-01-01T00:00:00.000Z")
P_PLUS = _iv("2027-01-01T04:45:00.000+05:00", "2027-01-01T05:00:00.000+05:00")
P_MINUS = _iv("2026-12-31T18:45:00.000-05:00", "2026-12-31T19:00:00.000-05:00")
MP_OFFSETLESS = _iv("2026-01-01T00:00:00.000", "2026-12-31T23:59:59.999")
MP_Z = _iv("2026-01-01T00:00:00.000Z", "2026-12-31T23:59:59.999Z")
MP_DAY = _iv("2026-01-01", "2026-12-31")
MP_DAY_Z = _iv("2026-01-01", "2026-12-31T23:59:59.999Z")
MP_DAY_MINUS = _iv("2026-01-01", "2026-12-31T23:59:59.999-05:00")

# (label, SQL with ? placeholders).  Point comparisons and the interval
# helpers the translator lowers `during`/`overlaps`/`starts`/`ends`/
# `on or before`/`same or before` to.
BATTERY = [
    ("includedIn_offsetless", "intervalIncludedIn(?, ?)", (P_OFFSETLESS, MP_OFFSETLESS)),
    ("includedIn_Z", "intervalIncludedIn(?, ?)", (P_Z, MP_Z)),
    ("includedIn_Z_offsetless", "intervalIncludedIn(?, ?)", (P_Z, MP_OFFSETLESS)),
    ("includes_offsetless_Z", "intervalIncludes(?, ?)", (MP_OFFSETLESS, P_Z)),
    ("includedIn_plus", "intervalIncludedIn(?, ?)", (P_PLUS, MP_Z)),
    ("includedIn_minus", "intervalIncludedIn(?, ?)", (P_MINUS, MP_Z)),
    ("includedIn_day", "intervalIncludedIn(?, ?)", (P_Z, MP_DAY)),
    ("includes_offsetless", "intervalIncludes(?, ?)", (MP_OFFSETLESS, P_OFFSETLESS)),
    ("overlaps_offsetless", "intervalOverlaps(?, ?)", (P_OFFSETLESS, MP_OFFSETLESS)),
    ("overlaps_day", "intervalOverlaps(?, ?)", (P_Z, MP_DAY)),
    ("overlaps_day_minus", "intervalOverlaps(?, ?)", (P_MINUS, MP_DAY_MINUS)),
    ("starts_offsetless", "intervalStartsSame(?, ?)", (P_Z, MP_OFFSETLESS)),
    ("starts_Z", "intervalStartsSame(?, ?)", (P_Z, MP_Z)),
    ("ends_offsetless", "intervalEndsSame(?, ?)", (P_Z, MP_OFFSETLESS)),
    ("ends_Z", "intervalEndsSame(?, ?)", (P_Z, MP_Z)),
    ("onOrBefore_offsetless", "intervalOnOrBefore(?, ?)", (MP_OFFSETLESS, P_Z)),
    ("onOrAfter_offsetless", "intervalOnOrAfter(?, ?)", (P_Z, MP_OFFSETLESS)),
    ("meets_offsetless", "intervalMeets(?, ?)", (MP_OFFSETLESS, P_Z)),
    ("before_offsetless", "cqlBefore(?, ?)", ("2026-12-31T23:45:00", "2026-12-31T23:45:00+00:00")),
    ("before_Z", "cqlBefore(?, ?)", ("2026-12-31T23:45:00", "2026-12-31T23:45:00Z")),
    ("before_minus", "cqlBefore(?, ?)", ("2026-12-31T23:45:00", "2026-12-31T18:45:00-05:00")),
    ("before_hour_offsets", "cqlBefore(?, ?)", ("2026-12-31T23:45:00+00:00", "2026-12-31T18:45:00-05:00")),
    ("after_offsetless", "cqlAfter(?, ?)", ("2026-12-31T23:45:00", "2026-12-31T23:45:00+00:00")),
    ("sameDay_offsetless", "cqlSameAsP(?, ?, 'day')", ("2026-12-31T23:45:00", "2027-01-01T03:00:00+00:00")),
    ("sameHour_offsetless", "cqlSameAsP(?, ?, 'hour')", ("2026-12-31T23:45:00", "2026-12-31T23:45:00+00:00")),
    ("sameOrBeforeDay", "cqlSameOrBeforeP(?, ?, 'day')", ("2026-12-31T23:45:00", "2026-12-31T23:45:00+00:00")),
    ("timezoneOffset_offsetless", "cqlTimezoneOffset(?)", ("2024-01-01T10:00",)),
    ("timezoneOffset_Z", "cqlTimezoneOffset(?)", ("2024-01-01T10:00Z",)),
]

# CQL Now()/Today()/TimeOfDay(): the UDFs, the SQL macros and FHIRPath's
# now()/today()/timeOfDay().
PATIENT = '{"resourceType":"Patient","id":"p1"}'
BORN = '{"resourceType":"Patient","birthDate":"1990-01-01"}'
DIRECT_SQL = (
    "SELECT dateTimeNow(), dateTimeToday(), dateTimeTimeOfDay(), "
    "Now(), CAST(Today() AS VARCHAR), TimeOfDay(), "
    "cqlTimezoneOffset('2024-01-01T10:00'), ToString('2024-01-01T10:00'), "
    "fhirpath_text(?, 'now()'), fhirpath_text(?, 'today()'), fhirpath_text(?, 'timeOfDay()'), "
    "fhirpath_text(?, 'now() = now()'), AgeInYears(?)"
)


def _battery(con):
    rows = []
    for label, sql, params in BATTERY:
        value = con.execute(f"SELECT {sql}", list(params)).fetchone()[0]
        rows.append([label, value])
    return rows


def _translate(con, cql_path):
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator import CQLToSQLTranslator

    translator = CQLToSQLTranslator(connection=con)
    sql = translator.translate_library_to_population_sql(
        library=parse_cql(open(cql_path).read()), output_columns=COLUMNS, parameters={}, patient_ids=None
    )
    rows = con.execute(sql).fetchall()
    literals = sorted(line.strip().strip('"') for line in sql.splitlines()
                      if "AS value FROM _patients AS _pt" in line
                      and line.strip().strip('"').startswith("SELECT _pt.patient_id, '"))
    return rows, literals


def _answer(con, cql_path):
    rows, literals = _translate(con, cql_path)
    return {
        "rows": [[str(v) for v in row] for row in rows],
        "literals": literals,
        "direct": [str(v) for v in con.execute(DIRECT_SQL, [PATIENT] * 4 + [BORN]).fetchone()],
        "battery": [[label, None if v is None else str(v)] for label, v in _battery(con)],
    }


def _bracketed(con, cql_path):
    """The answer with two Python UTC clocks taken immediately around the engine call.

    The parent test checks the engine's live Now() lies between them; a clock read in
    the parent, at assertion time, would measure the child's remaining work instead.
    """
    clock_before = datetime.now(timezone.utc)
    answer = _answer(con, cql_path)
    clock_after = datetime.now(timezone.utc)
    return {**answer, "clock_before": clock_before.isoformat(), "clock_after": clock_after.isoformat()}


def main() -> int:
    surface, cql_path = sys.argv[1], sys.argv[2]
    answers = {}
    if surface == "nopy":
        context = no_python_connection()
    else:
        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        context = con
    with context as con:
        if surface == "fallback":
            duckdb.__version__ = "0.0.0-forced-python-fallback"
            assert fhir4ds.register(con) == {"fhirpath_cpp": False, "cql_cpp": False}
        elif surface == "native":
            assert fhir4ds.register(con) == {"fhirpath_cpp": True, "cql_cpp": True}
        con.execute(
            "CREATE OR REPLACE TABLE resources(id VARCHAR, resourceType VARCHAR, resource VARCHAR, "
            "patient_ref VARCHAR)"
        )
        con.execute("INSERT INTO resources VALUES ('p1', 'Patient', ?, 'p1')", [PATIENT])

        def request(offset_minutes=None, timestamp=None):
            if surface == "nopy":
                # No Python UDFs here, but the TRANSLATOR is Python and reads
                # the process-wide Python request: keep it in step with the
                # native state (what an evaluation harness does for a surface).
                from fhir4ds import evaluation as evaluation_module

                evaluation_module.set_evaluation_request(
                    None if (offset_minutes is None and timestamp is None)
                    else evaluation_module.evaluation_request_from(timestamp, offset_minutes=offset_minutes)
                )
                # A timestamp carries its own offset (fhir4ds.set_evaluation_request's rule).
                own = 0 if timestamp is None else int(timestamp.utcoffset().total_seconds() // 60)
                epoch_ms = 0 if timestamp is None else int(timestamp.timestamp() * 1000)
                names = {r[0].lower() for r in con.execute("SELECT function_name FROM duckdb_functions()").fetchall()}
                assert {"cql_set_evaluation_offset", "cql_set_evaluation_timestamp"} <= names, (
                    "the no-Python bundles do not register the evaluation request setters"
                )
                con.execute("SELECT cql_set_evaluation_offset(?), cql_set_evaluation_timestamp(?)",
                            [(own if offset_minutes is None else offset_minutes), epoch_ms])
            else:
                fhir4ds.set_evaluation_request(con, timestamp, offset_minutes=offset_minutes)

        # The default request first: nothing has called a setter in this process.
        answers["default"] = _bracketed(con, cql_path)
        for minutes in (0, -360, 330, 585, 840, -840):
            request(offset_minutes=minutes)
            answers[f"off:{minutes}"] = _bracketed(con, cql_path)
        stamp = datetime.fromisoformat("2026-12-31T23:30:00+05:30")
        request(timestamp=stamp)
        answers["stamp:2026-12-31T23:30:00+05:30"] = _answer(con, cql_path)
        # A fixed instant with the UTC request offset: the same instant, written +00:00.
        request(timestamp=datetime.fromisoformat("2027-01-01T00:00:00+00:00"))
        answers["stamp:2027-01-01T00:00:00+00:00"] = _answer(con, cql_path)
        # Clearing the fixed instant returns to the live clock.
        request()
        # The engine's Now() is bracketed by two Python clocks taken immediately around
        # the call: the parent test checks the value lies between them. Comparing it with
        # a clock read at ASSERTION time measured the child's remaining work and the
        # parent's scheduling delay instead (more than a minute on a loaded host).
        clock_before = datetime.now(timezone.utc)
        direct = [str(v) for v in con.execute(DIRECT_SQL, [PATIENT] * 4 + [BORN]).fetchone()]
        clock_after = datetime.now(timezone.utc)
        answers["after_clear"] = {
            "direct": direct,
            "clock_before": clock_before.isoformat(),
            "clock_after": clock_after.isoformat(),
        }
    print(json.dumps(answers))
    return 0


if __name__ == "__main__":
    sys.exit(main())
