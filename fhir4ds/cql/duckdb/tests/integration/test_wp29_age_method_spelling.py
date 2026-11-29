"""WP-29 — the METHOD spelling of the age operators takes the typed lowering.

CQL 1.5 §22.21 defines ``AgeInYearsAt(asOf)`` and ``AgeInYears()`` for the patient in
context, so ``Patient.ageInYearsAt(asOf)`` is that operator. The translator let the method
spelling fall through to a raw call of the DuckDB UDF, named as the author wrote it
(``ageInYearsAt(<patient>, asOf)``). That answers the right number as a VALUE, but it is a
VARCHAR that may hold a §22.21 uncertainty interval, and no comparison or arithmetic
recognised the name:

    Patient.ageInYearsAt(@2020-02-29) >= 40      Binder Error: Cannot compare VARCHAR
                                                   and INTEGER_LITERAL
    Patient.ageInYearsAt(@2020-02-29) + 1 >= 41  Binder Error: No function +(VARCHAR, …)

The one measure that uses the spelling (CMS125) only works because its library includes
``USCoreElements``, which declares a fluent function of the same name. A library's own
definition must keep winning over the built-in operator.

Three neighbouring spellings are not CQL operators at all and used to reach DuckDB as raw
binder errors or to answer silently: ``CalculateAgeInYearsAt(asOf)`` (one argument),
``CalculateAgeInYears()`` (none) and ``AgeInYears(birthDate)`` (one argument). They are
typed translation errors now.

Values are read on both engines.
"""

from __future__ import annotations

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
    "p2": {"resourceType": "Patient", "id": "p2"},  # no birth date: every age is null
    "p3": {"resourceType": "Patient", "id": "p3", "birthDate": "2015-06-15"},
    # A year-only birth date is uncertain below the year: §22.21 answers an interval.
    "p4": {"resourceType": "Patient", "id": "p4", "birthDate": "1980"},
}
_P = tuple(_PATIENTS)

#: (unit, comparison, bound). Every case is written in the METHOD spelling and in the
#: FUNCTION spelling; the two must agree for every patient.
_CASES = (
    ("Years", ">=", 40), ("Years", "<=", 65), ("Years", "=", 40),
    ("Months", ">=", 480), ("Days", ">=", 14610), ("Weeks", ">=", 2000),
    ("Hours", ">=", 350400), ("Minutes", ">=", 21024000), ("Seconds", ">=", 1261440000),
)

_HEAD = "library AgeMethodSpelling version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"

_DEFS = [f'define "{name}": {body}' for name, body in (
    *(
        (f"M {unit} {op}", f"Patient.ageIn{unit}At({_AS_OF}) {op} {bound}")
        for unit, op, bound in _CASES
    ),
    *(
        (f"F {unit} {op}", f"AgeIn{unit}At({_AS_OF}) {op} {bound}")
        for unit, op, bound in _CASES
    ),
    ("M Years In", f"Patient.ageInYearsAt({_AS_OF}) in Interval[40, 65]"),
    ("F Years In", f"AgeInYearsAt({_AS_OF}) in Interval[40, 65]"),
    ("M Years Value", f"Patient.ageInYearsAt({_AS_OF})"),
    ("F Years Value", f"AgeInYearsAt({_AS_OF})"),
    ("M Years Plus One", f"Patient.ageInYearsAt({_AS_OF}) + 1 >= 41"),
    ("F Years Plus One", f"AgeInYearsAt({_AS_OF}) + 1 >= 41"),
    ("M Today Plus One", "Patient.ageInYears() + 1 >= 1"),
    ("F Today Plus One", "AgeInYears() + 1 >= 1"),
    ("Alias Years At", f"exists([Patient] P where P.ageInYearsAt({_AS_OF}) >= 40)"),
    ("First Years At", f"First([Patient]).ageInYearsAt({_AS_OF}) >= 40"),
)]
LIBRARY = _HEAD + "\n".join(_DEFS) + "\n"

_COLUMNS = {name: name for name in (definition.split('"')[1] for definition in _DEFS)}

# At @2020-02-29: p1 is exactly 40 (1980-02-29 -> 2020-02-29), p3 is 4, and p4 was born on
# some day of 1980, so its age is the interval [39, 40] years, [470, 481] months and
# [14304, 14669] days. An interval that straddles the bound answers UNKNOWN, which a
# Boolean define reports as False: so p4 is False against 40 years, 480 months and 14610
# days alike.
_T, _F = True, False
_EXPECTED: dict[str, dict[str, object]] = {
    "M Years >=": {"p1": _T, "p2": _F, "p3": _F, "p4": _F},
    "M Years <=": {"p1": _T, "p2": _F, "p3": _T, "p4": _T},
    "M Years =": {"p1": _T, "p2": _F, "p3": _F, "p4": _F},
    "M Years In": {"p1": _T, "p2": _F, "p3": _F, "p4": _F},
    "M Months >=": {"p1": _T, "p2": _F, "p3": _F, "p4": _F},
    "M Days >=": {"p1": _T, "p2": _F, "p3": _F, "p4": _F},
    "M Years Value": {"p1": "40", "p2": None, "p3": "4",
                      "p4": {"start": 39, "end": 40, "lowClosed": True, "highClosed": True}},
    "M Years Plus One": {"p1": _T, "p2": _F, "p3": _F, "p4": _F},
    "M Today Plus One": {"p1": _T, "p2": _F, "p3": _T, "p4": _T},
    "Alias Years At": {"p1": _T, "p2": _F, "p3": _F, "p4": _F},
    "First Years At": {"p1": _T, "p2": _F, "p3": _F, "p4": _F},
}

_PERIOD = (
    'parameter "Measurement Period" Interval<DateTime>\n'
    "  default Interval[@2026-01-01T00:00:00.000Z, @2027-01-01T00:00:00.000Z)\n"
)
#: The one corpus use of the method spelling (CMS125 "Initial Population").
_CMS125_AGE = 'ageInYearsAt(date from end of "Measurement Period") in Interval[42, 74]'
_CMS125_LIBRARY = (
    _HEAD + _PERIOD
    + f'define "By Method": Patient.{_CMS125_AGE}\n'
    + f'define "By Function": {_CMS125_AGE[0].upper() + _CMS125_AGE[1:]}\n'
)

#: An included library that declares its own function of the same name, with a body that is
#: distinguishable from the built-in operator's answer (1000 years older).
_WITH_FUNCTION_LIBRARY = """library AgeLibrary version '1.0.0'
using FHIR version '4.0.1'
context Patient

define fluent function ageInYearsAt(patient Patient, asOf DateTime):
  CalculateAgeInYearsAt(Patient.birthDate, date from asOf) + 1000
"""
_OWN_FUNCTION_LIBRARY = (
    _HEAD + "include AgeLibrary version '1.0.0' called Lib\n"
    + f'define "Own Function Wins": Patient.ageInYearsAt({_AS_OF}) >= 1000\n'
)

#: (expression, fragments the message must contain) — none of these is a CQL operator.
_REJECTED = (
    (f"CalculateAgeInYearsAt({_AS_OF})", ("takes two arguments", "AgeInYearsAt(asOf)")),
    ("CalculateAgeInMonthsAt(Patient.birthDate)", ("takes two arguments", "AgeInMonthsAt(asOf)")),
    ("CalculateAgeInDays()", ("takes one argument", "AgeInDays()")),
    (f"CalculateAgeInDays(@2015-06-15, {_AS_OF})", ("takes one argument", "AgeInDays()")),
    (f"AgeInYears({_AS_OF})", ("takes no argument", "CalculateAgeInYears(birthDate)")),
    ("AgeInYears(Patient.birthDate)", ("takes no argument", "CalculateAgeInYears(birthDate)")),
    (f"AgeInMonths({_AS_OF})", ("takes no argument", "CalculateAgeInMonths(birthDate)")),
    ("Patient.ageInYearsAt()", ("takes one argument", "Patient.ageInYears()")),
    (f"Patient.ageInYearsAt({_AS_OF}, @2021-01-01)", ("takes one argument", "not a CQL operator")),
    (f"Patient.ageInYears({_AS_OF})", ("takes no argument", "ageInYearsAt(asOf)")),
)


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


def _translate(con, library_text: str, library_loader=None):
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(library_text)
    translator = CQLToSQLTranslator(connection=con, library_loader=library_loader or (lambda *args: None))
    translator.translate_library(library)
    return translator, library


def _population(con, library_text: str, columns: dict[str, str], library_loader=None):
    """(answers per column per patient, the population SQL)."""
    translator, library = _translate(con, library_text, library_loader)
    sql = translator.translate_library_to_population_sql(library=library, output_columns=columns)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    answers: dict[str, dict[str, object]] = {column: {} for column in columns}
    for row in cursor.fetchall():
        for column in columns:
            answers[column][str(row[0])] = _normalise(row[names.index(column)])
    return answers, sql


def _cte(sql: str, name: str) -> str:
    """The body of one definition's CTE, from its name to the matching bracket."""
    start = sql.index(f'"{name}" AS ')
    depth = 0
    for position in range(sql.index("(", start), len(sql)):
        character = sql[position]
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0:
                return " ".join(sql[start:position + 1].split())
    raise AssertionError(f'CTE "{name}" is not closed')


@pytest.mark.parametrize("column", sorted(_EXPECTED))
def test_the_method_spelling_answers_by_value(column: str) -> None:
    for label, con in _engines():
        answers, _ = _population(con, LIBRARY, _COLUMNS)
        got = answers[column]
        assert set(got) == set(_P), f"[{label}] {column}: patients {sorted(got)}"
        for patient_id in _P:
            assert got[patient_id] == _EXPECTED[column][patient_id], (
                f"[{label}] {column} for {patient_id}: {got[patient_id]!r}, "
                f"expected {_EXPECTED[column][patient_id]!r}"
            )


@pytest.mark.parametrize("unit, comparison, bound", _CASES)
def test_the_method_spelling_agrees_with_the_function_spelling(unit, comparison, bound) -> None:
    """Every unit and comparison: ``Patient.ageIn<Unit>At(d) <op> n`` is ``AgeIn<Unit>At(d) <op> n``."""
    method, function = f"M {unit} {comparison}", f"F {unit} {comparison}"
    for label, con in _engines():
        answers, _ = _population(con, LIBRARY, _COLUMNS)
        for patient_id in _P:
            assert answers[method][patient_id] == answers[function][patient_id], (
                f"[{label}] {unit} {comparison} {bound} for {patient_id}: the method spelling "
                f"answers {answers[method][patient_id]!r}, the function spelling "
                f"{answers[function][patient_id]!r}"
            )


def test_the_method_spelling_lowers_like_the_function_spelling() -> None:
    """For the patient in context the two spellings are ONE lowering, not two that happen to
    agree: both CTEs are the same uncertainty-aware comparison."""
    for label, con in _engines():
        _, sql = _population(con, LIBRARY, _COLUMNS)
        by_method = _cte(sql, "M Years >=").replace('"M Years >="', "<define>")
        by_function = _cte(sql, "F Years >=").replace('"F Years >="', "<define>")
        assert by_method == by_function, f"[{label}] the two spellings lower differently"
        assert "cqlUncertainCompare" in by_method and "ageInYearsAt(" not in by_method, (
            f"[{label}] the comparison does not know the age may be an interval: {by_method}"
        )


def test_the_cms125_spelling_answers_like_the_function_spelling() -> None:
    columns = {"By Method": "By Method", "By Function": "By Function"}
    # At the end of 2026: p1 is 46, p3 is 11 and p4 is 45 or 46.
    expected = {"p1": True, "p2": False, "p3": False, "p4": True}
    for label, con in _engines():
        answers, _ = _population(con, _CMS125_LIBRARY, columns)
        assert answers["By Method"] == expected, f"[{label}] {answers['By Method']!r}"
        assert answers["By Function"] == expected, f"[{label}] {answers['By Function']!r}"


def test_a_library_defined_function_wins_over_the_built_in_method() -> None:
    """CMS125 works only because its library declares ``ageInYearsAt`` itself. That
    definition keeps winning: the built-in operator would answer 40, not 1040."""
    from fhir4ds.cql.parser import parse_cql

    included = parse_cql(_WITH_FUNCTION_LIBRARY)
    columns = {"Own Function Wins": "Own Function Wins"}
    expected = {"p1": True, "p2": False, "p3": True, "p4": True}
    for label, con in _engines():
        answers, _ = _population(
            con, _OWN_FUNCTION_LIBRARY, columns,
            library_loader=lambda name, version=None: included if name == "AgeLibrary" else None,
        )
        assert answers["Own Function Wins"] == expected, f"[{label}] {answers['Own Function Wins']!r}"


@pytest.mark.parametrize("expression, fragments", _REJECTED,
                         ids=[expression for expression, _ in _REJECTED])
def test_a_form_that_is_not_a_cql_operator_is_a_typed_error(expression, fragments) -> None:
    with _python_connection() as con:
        with pytest.raises(TranslationError) as raised:
            _translate(con, _HEAD + f'define "Rejected": {expression}\n')
    message = str(raised.value)
    for fragment in fragments:
        assert fragment in message, f"{fragment!r} is not named in: {message}"
