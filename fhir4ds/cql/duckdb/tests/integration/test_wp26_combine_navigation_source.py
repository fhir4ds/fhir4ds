"""WP-26 — ``Combine`` over a navigation reads the navigation's list.

``Combine(Patient.name.given, ' ')`` is the everyday way to join a multi-valued element, and it
failed in both spellings:

- inline: a typed translate-time error whose premise — "lowered to scalar element extraction" —
  was true before FHIR4-89 and is not any more (the list-returning projection exists);
- by reference to a define: a runtime ``CQL Combine requires List<String> source``, because the
  define's one-row lookup ALREADY is the element list and the lowering wrapped it into a list of
  one list.

A navigation that holds ONE element (``Patient.gender``) is a String, not a List<String>, and
stays a typed error.

The spellings live in SEPARATE libraries so that each fails on its own: one inline ``Combine``
used to stop the whole library from translating, which would have made the controls fail too.
Values only, both engines. An element list has no guaranteed order, so nothing asserts one.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

PATIENTS: dict[str, dict] = {
    "p1": {
        "resourceType": "Patient",
        "id": "p1",
        "name": [{"family": "Doe", "given": ["Jane", "Ann"], "prefix": ["Dr"]}],
        "telecom": [{"system": "phone", "value": "111"}, {"system": "email", "value": "a@b"}],
    },
    "p2": {"resourceType": "Patient", "id": "p2"},
    "p3": {"resourceType": "Patient", "id": "p3", "name": [{"family": "Roe", "given": ["Zoe"]}]},
}

OBSERVATIONS = (("o1", "p1"), ("o2", "p1"), ("o3", "p3"))

_HEADER = "version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"

#: sources that already worked: a literal list, an element-rows define, an inline query
CONTROL_LIBRARY = "library CombineControl " + _HEADER + """
define "Ids": ([Observation] O return O.id)

define "LiteralList": Combine({'a', 'b'}, '-')
define "ElementRows": Combine("Ids", ',')
define "QuerySource": Combine((from [Patient] P return P.id), '|')
"""

INLINE_LIBRARY = "library CombineInlineNavigation " + _HEADER + """
define "InlineGiven": Combine(Patient.name.given, ' ')
define "InlineOneArg": Combine(Patient.name.given)
define "Telecom": Combine(Patient.telecom.value, ',')
define "Prefix": Combine(Patient.name.prefix, ' ')
define "InlineNullSep": Combine(Patient.name.given, null as String)
"""

REFERENCE_LIBRARY = "library CombineReferencedNavigation " + _HEADER + """
define "Given": Patient.name.given
define "Alias": "Given"

define "RefGiven": Combine("Given", ' ')
define "AliasGiven": Combine("Alias", ' ')
define "RefOneArg": Combine("Given")
"""

BOTH_LIBRARY = "library CombineBothSpellings " + _HEADER + """
define "Given": Patient.name.given

define "InlineGiven": Combine(Patient.name.given, ' ')
define "InlineOneArg": Combine(Patient.name.given)
define "InlineNullSep": Combine(Patient.name.given, null as String)
define "RefGiven": Combine("Given", ' ')
define "RefOneArg": Combine("Given")
"""

#: the single-valued navigation is a String, not a List<String> — a translate-time type error
SINGLE_VALUED_LIBRARY = "library CombineSingleValued " + _HEADER + """
define "Gender": Combine(Patient.gender, ' ')
"""

#: column -> (library, separator, patient -> expected parts or value)
EXPECTED: dict[str, tuple[str, str, dict[str, object]]] = {
    "InlineGiven": ("inline", " ", {"p1": ("Ann", "Jane"), "p2": None, "p3": ("Zoe",)}),
    # Without a separator the two given names join in whichever order the list has.
    "InlineOneArg": ("inline", "", {"p1": {"JaneAnn", "AnnJane"}, "p2": None, "p3": "Zoe"}),
    "Telecom": ("inline", ",", {"p1": ("111", "a@b"), "p2": None, "p3": None}),
    "Prefix": ("inline", " ", {"p1": ("Dr",), "p2": None, "p3": None}),
    "InlineNullSep": ("inline", "", {"p1": {"JaneAnn", "AnnJane"}, "p2": None, "p3": "Zoe"}),
    "RefGiven": ("reference", " ", {"p1": ("Ann", "Jane"), "p2": None, "p3": ("Zoe",)}),
    "AliasGiven": ("reference", " ", {"p1": ("Ann", "Jane"), "p2": None, "p3": ("Zoe",)}),
    "RefOneArg": ("reference", "", {"p1": {"JaneAnn", "AnnJane"}, "p2": None, "p3": "Zoe"}),
    "LiteralList": ("control", "-", {"p1": ("a", "b"), "p2": ("a", "b"), "p3": ("a", "b")}),
    "ElementRows": ("control", ",", {"p1": ("o1", "o2"), "p2": None, "p3": ("o3",)}),
    "QuerySource": ("control", "|", {"p1": ("p1",), "p2": ("p2",), "p3": ("p3",)}),
}
_LIBRARIES = {
    "control": CONTROL_LIBRARY,
    "inline": INLINE_LIBRARY,
    "reference": REFERENCE_LIBRARY,
    "both": BOTH_LIBRARY,
}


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
    """The Python-supplement engine and the C++-only engine: the lowering must hold on both."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            con.execute(
                "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            for patient_id, resource in PATIENTS.items():
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [patient_id, "Patient", json.dumps(resource), patient_id],
                )
            for observation_id, patient_id in OBSERVATIONS:
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [observation_id, "Observation",
                     json.dumps({"resourceType": "Observation", "id": observation_id,
                                 "status": "final", "subject": {"reference": f"Patient/{patient_id}"}}),
                     patient_id],
                )
            yield label, con


def _population(con, library_text: str) -> tuple[dict[str, dict[str, object]], str]:
    """Every define of ``library_text`` as a column: patient -> value, plus the population SQL."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(library_text)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    columns = {
        statement.name: statement.name
        for statement in library.statements
        if type(statement).__name__ == "Definition" and "." not in statement.name
    }
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns=columns
    )
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    rows = cursor.fetchall()
    return {name: {str(row[0]): row[names.index(name)] for row in rows} for name in columns}, sql


def _parts(value: object, separator: str) -> object:
    """A joined string as its sorted parts; anything else unchanged."""
    if isinstance(value, str) and separator:
        return tuple(sorted(value.split(separator)))
    return value


@pytest.mark.parametrize("column", sorted(EXPECTED))
def test_combine_over_a_navigation_joins_the_elements_by_value(column: str) -> None:
    which, separator, expected = EXPECTED[column]
    for label, con in _engines():
        answers, _ = _population(con, _LIBRARIES[which])
        got = {patient: _parts(value, separator) for patient, value in answers[column].items()}
        for patient in ("p1", "p2", "p3"):
            if isinstance(expected[patient], set):
                assert got[patient] in expected[patient], (
                    f"[{label}] {column} for {patient}: {got.get(patient)!r}"
                )
            else:
                assert got.get(patient) == expected[patient], (
                    f"[{label}] {column} for {patient}: {got.get(patient)!r}, "
                    f"expected {expected[patient]!r}"
                )


def test_the_reference_spellings_agree_with_the_inline_spelling() -> None:
    for label, con in _engines():
        answers, _ = _population(con, BOTH_LIBRARY)
        for patient in ("p1", "p2", "p3"):
            assert answers["RefGiven"][patient] == answers["InlineGiven"][patient], (
                f"[{label}] RefGiven vs InlineGiven for {patient}"
            )
            assert answers["RefOneArg"][patient] == answers["InlineOneArg"][patient], (
                f"[{label}] RefOneArg vs InlineOneArg for {patient}"
            )
            assert answers["InlineNullSep"][patient] == answers["InlineOneArg"][patient], (
                f"[{label}] a null separator is ignored, like the one-argument form, for {patient}"
            )
        assert answers["InlineGiven"]["p1"] in ("Jane Ann", "Ann Jane"), f"[{label}]"


def test_the_define_lookup_is_the_list_and_the_inline_navigation_is_its_list() -> None:
    """No list of one list: the lookup is passed as it is; the inline call is the list UDF."""
    for label, con in _engines():
        _, sql = _population(con, BOTH_LIBRARY)
        start = sql.index('"RefGiven" AS')
        assert "FROM \"Given\" AS sub" in sql[start : start + 300], f"[{label}] {sql[start:start+300]}"
        assert "_cql_combine_source" not in sql, f"[{label}] a list was wrapped again"
        assert (
            "CombineSep(from_json(fhirpath(_pt.patient_resource, 'name.given'), '[\"VARCHAR\"]'), ' ')"
            in sql
        ), f"[{label}] the inline navigation did not lower to the list-returning fhirpath UDF"


def test_a_single_valued_navigation_is_a_typed_translate_time_error() -> None:
    """A String is not a List<String>: the type error the old guard already gave is kept."""
    from fhir4ds.cql.errors import TranslationError

    for label, con in _engines():
        with pytest.raises(TranslationError) as raised:
            _population(con, SINGLE_VALUED_LIBRARY)
        message = str(raised.value)
        assert "Combine" in message and "List<String>" in message, f"[{label}] {message}"


def test_the_type_error_says_the_argument_is_a_single_value() -> None:
    """The message names the real reason; it used to blame a scalar extraction of a list."""
    from fhir4ds.cql.errors import TranslationError

    for label, con in _engines():
        with pytest.raises(TranslationError) as raised:
            _population(con, SINGLE_VALUED_LIBRARY)
        message = str(raised.value)
        assert "single value" in message, f"[{label}] {message}"
        assert "scalar element extraction" not in message, f"[{label}] {message}"
