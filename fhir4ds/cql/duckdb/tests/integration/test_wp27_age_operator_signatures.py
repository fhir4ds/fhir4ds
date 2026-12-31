"""WP-27 — the age operators take their CQL signatures, not the UDF's calling convention.

CQL 1.5 §22.21 defines ``AgeInYearsAt(asOf DateTime)`` with ONE argument: the age of the
patient in context at that date. The DuckDB UDF behind it is called
``AgeInYearsAt(patient_resource, as_of_date)``, and the translator took that calling
convention for a CQL signature. So ``AgeInYearsAt(Patient.birthDate, @2020)`` — the spelling
an author copies from a language where the birth date is an argument — handed a DATE to a
parameter that expects the patient's resource: null for every patient on the C++ engine, a
crash inside the UDF on the Python one. ``AgeInYearsAt()`` answered null as well.

The method spelling of today's age had the mirror defect: ``Patient.ageInYears()`` passed
the receiver — the patient RESOURCE — as the birth date and answered null for everyone.

Every valid spelling keeps its answer; values are read on both engines.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection
from fhir4ds.cql.errors import TranslationError

_AS_OF = "@2020-02-29"

_PATIENTS: dict[str, dict] = {
    "p1": {"resourceType": "Patient", "id": "p1", "birthDate": "1980-02-29"},
    "2no": {"resourceType": "Patient", "id": "2no"},  # no birth date: every age is null
    "p3": {"resourceType": "Patient", "id": "p3", "birthDate": "2015-06-15"},
    # A year-only birth date is uncertain below the year: §22.21 answers an interval.
    "p4yr": {"resourceType": "Patient", "id": "p4yr", "birthDate": "1980"},
    "p5": {"resourceType": "Patient", "id": "p5", "birthDate": "2000-01-01"},
}
_P = tuple(_PATIENTS)
_BORN = {pid: datetime.date.fromisoformat(res["birthDate"]) for pid, res in _PATIENTS.items()
         if len(res.get("birthDate", "")) == 10}

LIBRARY = f"""library AgeSignatures version '1.0'
using FHIR version '4.0.1'
context Patient

define "FnYearsAt": AgeInYearsAt({_AS_OF})
define "FnMonthsAt": AgeInMonthsAt({_AS_OF})
define "FnDaysAt": AgeInDaysAt({_AS_OF})
define "MethodYearsAt": Patient.ageInYearsAt({_AS_OF})
define "CalculateYearsAt": CalculateAgeInYearsAt(Patient.birthDate, {_AS_OF})
define "FnYears": AgeInYears()
define "MethodYears": Patient.ageInYears()
define "FnMonths": AgeInMonths()
define "MethodMonths": Patient.ageInMonths()
define "FnDays": AgeInDays()
define "MethodDays": Patient.ageInDays()
define "MethodAtAgreesWithFn": Patient.ageInYearsAt({_AS_OF}) = AgeInYearsAt({_AS_OF})
define "AliasMethodYears": exists([Patient] P where P.ageInYears() >= 0)
"""

COLUMNS = {
    "FnYearsAt": "FnYearsAt", "FnMonthsAt": "FnMonthsAt", "FnDaysAt": "FnDaysAt",
    "MethodYearsAt": "MethodYearsAt", "CalculateYearsAt": "CalculateYearsAt",
    "FnYears": "FnYears", "MethodYears": "MethodYears", "FnMonths": "FnMonths",
    "MethodMonths": "MethodMonths", "FnDays": "FnDays", "MethodDays": "MethodDays",
    "MethodAtAgreesWithFn": "MethodAtAgreesWithFn", "AliasMethodYears": "AliasMethodYears",
}


def _interval(low: int, high: int) -> dict:
    return {"start": low, "end": high, "lowClosed": True, "highClosed": True}


# At @2020-02-29. p4yr was born on some day of 1980: its age spans the whole year.
#   years  : 1980-02-29 -> 2020-02-29 is 40 complete years; 2015-06-15 -> 2020-02-29 is 4.
#   months : 40 * 12 = 480; 4 years 8 months = 56; 20 years 1 month = 241.
#   days   : 1980-02-29 -> 2020-02-29 = 307 + (39 * 365 + 9) + 59 = 14610; the others by
#            date arithmetic (1720 and 7364).
_YEARS_AT = {"p1": "40", "2no": None, "p3": "4", "p4yr": _interval(39, 40), "p5": "20"}
_MONTHS_AT = {"p1": "480", "2no": None, "p3": "56", "p4yr": _interval(470, 481), "p5": "241"}
_DAYS_AT = {"p1": "14610", "2no": None, "p3": "1720", "p4yr": _interval(14304, 14669), "p5": "7364"}

#: column -> patient -> answer at the as-of date.
EXPECTED: dict[str, dict[str, object]] = {
    "FnYearsAt": _YEARS_AT,
    "MethodYearsAt": _YEARS_AT,
    "CalculateYearsAt": _YEARS_AT,
    "FnMonthsAt": _MONTHS_AT,
    "FnDaysAt": _DAYS_AT,
}


def _age_in_years(born: datetime.date, today: datetime.date) -> int:
    """Today's age by the §22.21 calendar rule: complete years, and a Feb-29 birthday is a
    year older on Feb 28 of a non-leap year."""
    anniversary = (born.month, born.day)
    if anniversary == (2, 29) and not _is_leap(today.year):
        anniversary = (2, 28)
    age = today.year - born.year
    if (today.month, today.day) < anniversary:
        age -= 1
    return age


def _age_in_months(born: datetime.date, today: datetime.date) -> int:
    """Complete calendar months; `born` must be on a day every month has (see the test)."""
    months = (today.year - born.year) * 12 + today.month - born.month
    if today.day < born.day:
        months -= 1
    return months


def _is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


#: (expression, fragments the message must contain) — none of these is a CQL operator.
_REJECTED = [
    (f"AgeInYearsAt(Patient.birthDate, {_AS_OF})",
     ["CQL 'AgeInYearsAt' takes one argument", "AgeInYearsAt(asOf) is the age of the patient in "
      "context", "AgeInYearsAt(birthDate, asOf) is not a CQL operator",
      "use CalculateAgeInYearsAt(birthDate, asOf)"]),
    (f"AgeInMonthsAt(Patient.birthDate, {_AS_OF})", ["CalculateAgeInMonthsAt(birthDate, asOf)"]),
    (f"AgeInDaysAt(Patient.birthDate, {_AS_OF})", ["CalculateAgeInDaysAt(birthDate, asOf)"]),
    ("AgeInWeeksAt(@2019-01-01, @2020-01-01)", ["CQL 'AgeInWeeksAt' takes one argument",
                                              "CalculateAgeInWeeksAt(birthDate, asOf)"]),
    ("AgeInHoursAt(Today(), Now())", ["CQL 'AgeInHoursAt' takes one argument",
                                     "CalculateAgeInHoursAt(birthDate, asOf)"]),
    ("AgeInMinutesAt(Now(), Now())", ["CQL 'AgeInMinutesAt' takes one argument",
                                     "CalculateAgeInMinutesAt(birthDate, asOf)"]),
    ("AgeInSecondsAt(@2020-01-01, @2020-01-02)", ["CQL 'AgeInSecondsAt' takes one argument",
                                                 "CalculateAgeInSecondsAt(birthDate, asOf)"]),
    # the UDF's own calling convention, spelled in CQL
    (f"AgeInYearsAt(Patient, {_AS_OF})", ["CQL 'AgeInYearsAt' takes one argument"]),
    ("AgeInYearsAt()", ["CQL 'AgeInYearsAt' takes one argument", "It has no zero-argument form",
                        "the patient's age today is AgeInYears()"]),
    ("AgeInDaysAt()", ["CQL 'AgeInDaysAt' takes one argument", "the patient's age today is AgeInDays()"]),
    # inside a query, where the old lowering answered False for everyone on the C++ engine
    (f"exists([Patient] P where AgeInYearsAt(P.birthDate, {_AS_OF}) >= 40)",
     ["CQL 'AgeInYearsAt' takes one argument", "CalculateAgeInYearsAt(birthDate, asOf)"]),
    # today's age takes no as-of date either
    (f"Patient.ageInYears({_AS_OF})", ["CQL 'ageInYears' takes no argument",
                                       "ageInYears(asOf) is not a CQL operator",
                                       "the age at a given date is ageInYearsAt(asOf)"]),
    (f"Patient.ageInMonths({_AS_OF})", ["CQL 'ageInMonths' takes no argument",
                                        "the age at a given date is ageInMonthsAt(asOf)"]),
    (f"Patient.ageInDays({_AS_OF})", ["CQL 'ageInDays' takes no argument",
                                      "the age at a given date is ageInDaysAt(asOf)"]),
]


def _normalise(value: object) -> object:
    """A §22.21 uncertainty interval arrives as JSON text; compare it as data."""
    if isinstance(value, str) and value.startswith('{"start"'):
        return json.loads(value)
    return value


@contextmanager
def _python_connection():
    from fhir4ds.cql.duckdb.extension import _register_python_supplements

    con = duckdb.connect()
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    try:
        yield con
    finally:
        con.close()


def _engines() -> Iterator[tuple[str, object]]:
    """The Python-supplement engine and the C++-only engine: the answers must agree."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            con.execute(
                "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            for patient_id, resource in _PATIENTS.items():
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [patient_id, "Patient", json.dumps(resource), patient_id],
                )
            yield label, con


def _translate(con, library_text: str):
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(library_text)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    return translator, library


def _population(con) -> dict[str, dict[str, object]]:
    translator, library = _translate(con, LIBRARY)
    sql = translator.translate_library_to_population_sql(library=library, output_columns=COLUMNS)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    answers: dict[str, dict[str, object]] = {column: {} for column in COLUMNS}
    for row in cursor.fetchall():
        for column in COLUMNS:
            answers[column][str(row[0])] = _normalise(row[names.index(column)])
    return answers


@pytest.mark.parametrize("column", sorted(EXPECTED))
def test_the_as_of_forms_answer_by_value(column: str) -> None:
    expected = EXPECTED[column]
    for label, con in _engines():
        got = _population(con)[column]
        assert set(got) == set(_P), f"[{label}] {column}: patients {sorted(got)}"
        for patient_id in _P:
            assert got[patient_id] == expected[patient_id], (
                f"[{label}] {column} for {patient_id}: {got[patient_id]!r}, "
                f"expected {expected[patient_id]!r}"
            )


#: The year-only patient was born on some day of 1980: its age spans the oldest it can be
#: (born Dec 31) to the youngest (born Jan 1).
_YEAR_ONLY_OLDEST = datetime.date(1980, 12, 31)
_YEAR_ONLY_YOUNGEST = datetime.date(1980, 1, 1)


def _check_year_only(interval: object, unit: str, days: tuple[datetime.date, ...], label: str) -> None:
    """``AgeIn<Unit>()`` of a year-only birth date is a closed interval with those bounds.

    One day a year the interval collapses to a point: on December 31 the oldest bound (a
    December 31 birthday) and the youngest bound (a January 1 birthday) are the same number
    of whole years, and an interval whose bounds coincide is that point.
    """
    if unit == "Years" and not isinstance(interval, dict):
        collapsed = {
            age
            for day in days
            for age in (_age_in_years(_YEAR_ONLY_OLDEST, day),)
            if _age_in_years(_YEAR_ONLY_OLDEST, day) == _age_in_years(_YEAR_ONLY_YOUNGEST, day)
        }
        point = int(interval) if isinstance(interval, str) and interval.isdigit() else interval
        assert point in collapsed, (
            f"[{label}] AgeInYears(): a year-only birth date must answer an interval, got "
            f"{interval!r} (a point is only right on the day both bounds coincide)"
        )
        return
    assert isinstance(interval, dict), (
        f"[{label}] AgeIn{unit}(): a year-only birth date must answer an interval, got {interval!r}"
    )
    assert (interval["lowClosed"], interval["highClosed"]) == (True, True), interval
    if unit == "Years":
        bounds = {
            (_age_in_years(_YEAR_ONLY_OLDEST, day), _age_in_years(_YEAR_ONLY_YOUNGEST, day))
            for day in days
        }
    elif unit == "Days":
        bounds = {
            ((day - _YEAR_ONLY_OLDEST).days, (day - _YEAR_ONLY_YOUNGEST).days) for day in days
        }
    else:
        # Born on the 1st, every month is complete on the 1st: the youngest bound is plain
        # arithmetic. The oldest bound belongs to a Dec-31 birthday, whose complete months
        # on a month-end day follow an engine convention this test does not pin.
        youngest = {_age_in_months(_YEAR_ONLY_YOUNGEST, day) for day in days}
        assert interval["end"] in youngest, (
            f"[{label}] AgeInMonths(): youngest bound {interval['end']}, expected one of {youngest}"
        )
        assert isinstance(interval["start"], int) and interval["start"] < interval["end"], interval
        return
    assert (interval["start"], interval["end"]) in bounds, (
        f"[{label}] AgeIn{unit}(): bounds {(interval['start'], interval['end'])}, "
        f"expected one of {sorted(bounds)}"
    )


def test_todays_age_is_the_same_in_the_method_and_the_function_spelling() -> None:
    """``Patient.ageInYears()`` is ``AgeInYears()``; it used to answer null for everyone.

    The absolute values are computed here from the calendar, for today and for yesterday
    (the run may cross midnight between this calendar and DuckDB's ``CURRENT_DATE``).
    """
    days = (datetime.date.today(), datetime.date.today() - datetime.timedelta(days=1))
    for label, con in _engines():
        answers = _population(con)
        for unit in ("Years", "Months", "Days"):
            method_form, function_form = answers[f"Method{unit}"], answers[f"Fn{unit}"]
            assert set(method_form) == set(_P), f"[{label}] Method{unit}: {sorted(method_form)}"
            for patient_id in _P:
                assert method_form[patient_id] == function_form[patient_id], (
                    f"[{label}] Patient.ageIn{unit}() vs AgeIn{unit}() for {patient_id}: "
                    f"{method_form[patient_id]!r} vs {function_form[patient_id]!r}"
                )
            assert function_form["2no"] is None, f"[{label}] AgeIn{unit}(): no birth date is null"
            _check_year_only(function_form["p4yr"], unit, days, label)
        for patient_id in ("p1", "p3", "p5"):
            expected_years = {_age_in_years(_BORN[patient_id], day) for day in days}
            assert answers["FnYears"][patient_id] in {str(age) for age in expected_years}, (
                f"[{label}] AgeInYears() for {patient_id}: {answers['FnYears'][patient_id]!r}, "
                f"expected one calendar age of {sorted(expected_years)}"
            )
            expected_days = {(day - _BORN[patient_id]).days for day in days}
            assert answers["FnDays"][patient_id] in {str(count) for count in expected_days}, (
                f"[{label}] AgeInDays() for {patient_id}: {answers['FnDays'][patient_id]!r}, "
                f"expected {sorted(expected_days)} days"
            )
        # Born on the 1st and on the 15th: every month has that day, so the month count
        # is plain calendar arithmetic. (p1 was born on the 29th: a month is complete only
        # on the 29th, and on a month-end day that rule needs the engine's own convention.)
        for patient_id in ("p3", "p5"):
            expected_months = {_age_in_months(_BORN[patient_id], day) for day in days}
            assert answers["FnMonths"][patient_id] in {str(count) for count in expected_months}, (
                f"[{label}] AgeInMonths() for {patient_id}: {answers['FnMonths'][patient_id]!r}, "
                f"expected one calendar age of {sorted(expected_months)} months"
            )
        # The receiver may also be a query alias over the patient's own rows: it reads
        # that row's birth date. (No birth date is null, so that patient has no row.)
        assert answers["AliasMethodYears"] == {
            "p1": True, "2no": False, "p3": True, "p4yr": True, "p5": True,
        }, f"[{label}] {answers['AliasMethodYears']!r}"


def test_the_method_as_of_spelling_still_answers_like_the_function() -> None:
    """A CONTROL, true before and after the fix: the corpus spelling (CMS125)
    ``Patient.ageInYearsAt(d)`` answers exactly what ``AgeInYearsAt(d)`` answers."""
    for label, con in _engines():
        answers = _population(con)
        # p4yr: both sides are the same uncertainty interval, and §22.21 leaves a comparison
        # with an uncertain operand undecided — null, which the Boolean surface reports as
        # False. p2 has no birth date: null.
        assert answers["MethodAtAgreesWithFn"] == {
            "p1": True, "2no": False, "p3": True, "p4yr": False, "p5": True,
        }, f"[{label}] {answers['MethodAtAgreesWithFn']!r}"


@pytest.mark.parametrize(("expression", "fragments"), _REJECTED,
                         ids=[expression for expression, _ in _REJECTED])
def test_a_spelling_cql_does_not_have_is_a_typed_translation_error(
    expression: str, fragments: list[str]
) -> None:
    library_text = (
        "library Rejected version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        f'define "R": {expression}\n'
    )
    with _python_connection() as con:
        with pytest.raises(TranslationError) as caught:
            _translate(con, library_text)
    message = str(caught.value)
    for fragment in fragments:
        assert fragment in message, f"{expression}: message lacks {fragment!r}:\n{message}"
