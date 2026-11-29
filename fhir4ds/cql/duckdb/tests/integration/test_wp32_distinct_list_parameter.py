"""WP-32 — `distinct` over a list PARAMETER.

`distinct "P List"` took the path that reads a DEFINE's CTE (`FROM "P List" AS _dq`). A
parameter is not a define, so the whole query failed with `CatalogException: Table with name P
List does not exist!`.

Two things were wrong, and the second only showed once the first was fixed:

- the CTE path was taken for ANY identifier, parameter or define;
- a SUPPLIED parameter value reaches the translator as raw SQL text (`[3]`, `[]`) that the
  list-shape recogniser cannot classify, so it was wrapped in a `LIST()` aggregate — a binder
  error next to the patient column for EVERY supplied value, empty or not.

A list parameter is a value: its declaration says `List<T>`, so its scalar translation IS the
list. Values on both engines.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection
from fhir4ds.cql.errors import TranslationError

_PATIENTS = ("p1", "p2")

_HEADER = """library DistinctListParameter version '1.0'
using FHIR version '4.0.1'
context Patient
"""

#: Parameters with defaults, and nothing supplied.
_DEFAULT_LIBRARY = _HEADER + """
parameter "P List" List<Integer> default {1, 2}
parameter "D List" List<Integer> default {1, 1, 2}
parameter "S List" List<String> default {'b', 'a', 'b'}
define "DistinctDefault": distinct "P List"
define "DistinctDuplicates": distinct "D List"
define "DistinctStrings": distinct "S List"
define "CountDistinct": Count(distinct "D List")
define "FirstDistinct": First(distinct "S List")
"""

#: A required parameter: every run supplies it.
_SUPPLIED_LIBRARY = _HEADER + """
parameter "Q List" List<Integer>
define "DistinctSupplied": distinct "Q List"
define "CountDistinctSupplied": Count(distinct "Q List")
"""

#: Control: no parameter at all.
_LITERAL_LIBRARY = _HEADER + """
define "DistinctLiteral": distinct {1, 1, 2}
"""

#: column -> the answer, identical for every patient.
_DEFAULT_EXPECTED: dict[str, object] = {
    "DistinctDefault": [1, 2],
    "DistinctDuplicates": [1, 2],
    # Distinct keeps the first occurrence of each element.
    "DistinctStrings": ["b", "a"],
    "CountDistinct": 2,
    "FirstDistinct": "b",
}

#: case -> the supplied value -> column -> the answer, identical for every patient.
_SUPPLIED: dict[str, tuple[list[int], dict[str, object]]] = {
    "a non-empty list": ([3], {"DistinctSupplied": [3], "CountDistinctSupplied": 1}),
    "an empty list": ([], {"DistinctSupplied": [], "CountDistinctSupplied": 0}),
}

_DEFAULT_CASES = sorted(_DEFAULT_EXPECTED)
_SUPPLIED_CASES = sorted(_SUPPLIED)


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
            for patient_id in _PATIENTS:
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [patient_id, "Patient",
                     json.dumps({"resourceType": "Patient", "id": patient_id}), patient_id],
                )
            yield label, con


def _population(
    con, text: str, columns: dict[str, str], parameters: dict[str, object] | None = None
) -> tuple[dict[str, dict[str, object]], str]:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(text)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns=columns, parameters=parameters or {}
    )
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    answers: dict[str, dict[str, object]] = {column: {} for column in columns}
    for row in cursor.fetchall():
        for column in columns:
            answers[column][str(row[0])] = row[names.index(column)]
    return answers, sql


def _assert_every_patient(
    answers: dict[str, dict[str, object]], column: str, expected: object, context: str
) -> None:
    got = answers[column]
    assert set(got) == set(_PATIENTS), f"{context}: {column}: patients {sorted(got)}"
    for patient_id in _PATIENTS:
        assert got[patient_id] == expected, (
            f"{context}: {column} for {patient_id}: {got[patient_id]!r}, expected {expected!r}"
        )


@pytest.mark.parametrize("column", _DEFAULT_CASES)
def test_distinct_over_a_parameter_with_a_default_answers_by_value(column: str) -> None:
    """Nothing is supplied: the parameter's default is the list."""
    columns = {name: name for name in _DEFAULT_CASES}
    for label, con in _engines():
        answers, sql = _population(con, _DEFAULT_LIBRARY, columns)
        _assert_every_patient(answers, column, _DEFAULT_EXPECTED[column], f"[{label}] default")
        # No parameter is read as a table.
        for name in ("P List", "D List", "S List"):
            assert f'FROM "{name}"' not in sql, f"[{label}] parameter {name} was read as a CTE"


@pytest.mark.parametrize("case", _SUPPLIED_CASES)
def test_distinct_over_a_supplied_parameter_answers_by_value(case: str) -> None:
    """A supplied value — a non-empty list AND an empty one — is the list."""
    value, expected = _SUPPLIED[case]
    columns = {name: name for name in expected}
    for label, con in _engines():
        answers, sql = _population(
            con, _SUPPLIED_LIBRARY, columns, {"Q List": value}
        )
        for column in expected:
            _assert_every_patient(answers, column, expected[column], f"[{label}] {case}")
        # The value is the list itself: it is never wrapped in a LIST() aggregate.
        assert '"Distinct"(LIST(' not in sql, f"[{label}] {case}: the value was wrapped in LIST()"


def test_a_supplied_value_lowers_as_the_list_literal() -> None:
    """Shape: the SQL names the supplied list, not a table and not an aggregate.

    A supplied list lowers as the node an authored default produces (WP-33), so the empty
    list is the typed empty array that ``{} as List<Integer>`` lowers to — not a bare
    ``[]``, which no list consumer can tell from a scalar.
    """
    columns = {"DistinctSupplied": "DistinctSupplied"}
    spellings = {
        "a non-empty list": '"Distinct"([3])',
        "an empty list": '"Distinct"(CAST([] AS INTEGER[]))',
    }
    for label, con in _engines():
        for case, expected_sql in spellings.items():
            _, sql = _population(con, _SUPPLIED_LIBRARY, columns, {"Q List": _SUPPLIED[case][0]})
            assert expected_sql in sql, f"[{label}] {case}: {expected_sql} is not in the SQL"
            assert 'FROM "Q List"' not in sql, f"[{label}] {case}: the parameter was read as a CTE"


def test_a_literal_list_is_untouched() -> None:
    """Control, with no parameter in the library: the literal list is distincted as before."""
    columns = {"DistinctLiteral": "DistinctLiteral"}
    for label, con in _engines():
        answers, _ = _population(con, _LITERAL_LIBRARY, columns)
        _assert_every_patient(answers, "DistinctLiteral", [1, 2], f"[{label}] literal")


def test_distinct_over_a_non_list_parameter_is_a_typed_translation_error() -> None:
    """`distinct` takes a list; an Integer parameter is rejected when the library is translated."""
    text = _HEADER + """
parameter "N" Integer default 5
define "DistinctNumber": distinct "N"
"""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    for label, con in _engines():
        library = parse_cql(text)
        translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
        try:
            translator.translate_library(library)
        except TranslationError as error:
            assert 'parameter "N" is declared Integer' in str(error), f"[{label}] {error}"
        else:
            raise AssertionError(f"[{label}] distinct over an Integer parameter was not rejected")


@pytest.mark.xfail(
    strict=True,
    reason="exists over a function result lowers to `<result> IS NOT NULL`, which is true for an "
    "empty list (WP-37: `exists(distinct ({} as List<Integer>))` is True without any parameter). "
    "`distinct` itself answers [] for the empty supplied value — pinned above.",
)
def test_exists_over_an_empty_distinct_parameter_is_false() -> None:
    """A known gap OUTSIDE this card, kept visible: remove the marker when WP-37 lands."""
    text = _SUPPLIED_LIBRARY + 'define "ExistsDistinct": exists(distinct "Q List")\n'
    columns = {"ExistsDistinct": "ExistsDistinct"}
    for label, con in _engines():
        answers, _ = _population(con, text, columns, {"Q List": []})
        _assert_every_patient(answers, "ExistsDistinct", False, f"[{label}] an empty list")
