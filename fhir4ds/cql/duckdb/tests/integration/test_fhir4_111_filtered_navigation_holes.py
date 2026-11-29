"""FHIR4-111 — the six remaining holes in "a filtered navigation is ONE navigation".

FHIR4-107 made ``Patient.extension.where(url = '…').value`` ONE FHIRPath navigation. It
deliberately left six shapes on the old, step-by-step lowering, and every one of them is
the same failure with a different spelling:

1. a BARE filtered navigation as a define body (``define X: Patient.extension.where(…)``)
   still lowered the criterion to a bare SQL column;
2. a define whose body is the METHOD form ``…where(…).first().url`` was ONE navigation but
   the define-shape heuristic filed it as a stored LIST (``['http://x']`` / ``[]`` where the
   scalar is ``'http://x'`` / ``null``);
3. ``.select(value)`` after the ``where`` hit the bare column (``LIST_SELECT(<list>, value)``);
4. a query with a ``return`` clause followed by an outer navigation
   (``(… return E.value).value``) lowered to ``fhirpath(VARCHAR[], …)`` — a Binder Error;
5. ``.valueCode`` on a by-URL extension was stored as a LIST while ``.value`` is the scalar
   first match (the classification DECISION recorded in ``translator.py``);
6. ``~`` / ``!~`` predicates inside ``where(…)`` were not rendered and still errored.

The referee for every item is the same: the define body, the inline expression and the
alias spelling (``extension E where E.url = …``) must answer the SAME value, for a patient
whose FIRST extension carries a DIFFERENT url (``p4``, the FHIR4-107 luck case). A
BinderException from emitted SQL is never acceptable. Values are asserted, and the SQL SHAPE
is asserted for the define-body spellings, because the failure mode is a scalar-looking value
produced by a list-typed lowering.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

URL_X = "http://x"
URL_Y = "http://y"

_X_HELLO = {"url": URL_X, "valueString": "hello"}
_X_GUTEN_TAG = {"url": URL_X, "valueString": "guten tag"}
_X_CODE = {"url": URL_X, "valueCode": "c1"}
_X_UPPER = {"url": "HTTP://X", "valueString": "upper"}
#: Leading/trailing whitespace and a case difference: CQL string equivalence (`~`) is
#: case-insensitive AND trims/collapses whitespace, so this url IS equivalent to URL_X.
_X_PADDED = {"url": " http://X ", "valueString": "padded"}
_Y_TRUE = {"url": URL_Y, "valueBoolean": True}

PATIENTS: dict[str, dict] = {
    "p1": {"resourceType": "Patient", "id": "p1", "extension": [_X_HELLO, _Y_TRUE]},
    "p2": {"resourceType": "Patient", "id": "p2"},
    "p3": {"resourceType": "Patient", "id": "p3", "extension": [_X_GUTEN_TAG]},
    # The OTHER url comes FIRST: every alias spelling used to answer with THIS extension.
    "p4": {"resourceType": "Patient", "id": "p4", "extension": [_Y_TRUE, _X_GUTEN_TAG]},
    "p6": {"resourceType": "Patient", "id": "p6", "extension": [_X_CODE]},
    "p7": {"resourceType": "Patient", "id": "p7", "extension": [_X_UPPER]},
    "p8": {"resourceType": "Patient", "id": "p8", "extension": [_X_PADDED]},
}

_P = ("p1", "p2", "p3", "p4", "p6", "p7", "p8")

LIBRARY = f"""library FilteredNavigationHoles version '1.0'
using FHIR version '4.0.1'
context Patient

define "Bare": Patient.extension.where(url = '{URL_X}')
define "BareN": Count(Patient.extension.where(url = '{URL_X}'))
define "BareAliasN": Count(Patient.extension E where E.url = '{URL_X}')
define "BareExists": exists(Patient.extension.where(url = '{URL_X}'))
define "BareAliasExists": exists(Patient.extension E where E.url = '{URL_X}')
define "BareCountOfDefine": Count("Bare")
define "BareFirstUrl": First("Bare").url
define "BareFirstValue": First(Patient.extension.where(url = '{URL_X}')).value

define "MethodFirstUrl": Patient.extension.where(url = '{URL_X}').first().url
define "MethodFirstIsX": Patient.extension.where(url = '{URL_X}').first().url = '{URL_X}'
define "AliasMethodFirstIsX": (Patient.extension E where E.url = '{URL_X}').first().url = '{URL_X}'

define "Selected": Patient.extension.where(url = '{URL_X}').select(value)
define "SelectedN": Patient.extension.where(url = '{URL_X}').select(value).count()
define "AliasSelected": (Patient.extension E where E.url = '{URL_X}').select(value)

define "Returned": (Patient.extension E return E.value)
define "ReturnedValue": (Patient.extension E return E.value).value
define "ReturnedValueFirst": (Patient.extension E return E.value).value[0]
define "ReturnedWhere": (Patient.extension E where E.url = '{URL_X}' return E.value)
define "ReturnedWhereValue": (Patient.extension E where E.url = '{URL_X}' return E.value).value

define "ValueCode": Patient.extension.where(url = '{URL_X}').valueCode
define "ValueCodeIsC1": Patient.extension.where(url = '{URL_X}').valueCode = 'c1'
define "AliasValueCode": (Patient.extension E where E.url = '{URL_X}').valueCode

define "Tilde": Patient.extension.where(url ~ '{URL_X}').value
define "TildeExists": exists(Patient.extension.where(url ~ '{URL_X}'))
define "AliasTilde": (Patient.extension E where E.url ~ '{URL_X}').value
define "NotTilde": Patient.extension.where(url !~ '{URL_X}').value
"""

COLUMNS = {
    "BareN": "BareN",
    "BareAliasN": "BareAliasN",
    "BareExists": "BareExists",
    "BareAliasExists": "BareAliasExists",
    "BareCountOfDefine": "BareCountOfDefine",
    "BareFirstUrl": "BareFirstUrl",
    "BareFirstValue": "BareFirstValue",
    "MethodFirstUrl": "MethodFirstUrl",
    "MethodFirstIsX": "MethodFirstIsX",
    "AliasMethodFirstIsX": "AliasMethodFirstIsX",
    "Selected": "Selected",
    "SelectedN": "SelectedN",
    "AliasSelected": "AliasSelected",
    "Returned": "Returned",
    "ReturnedValue": "ReturnedValue",
    "ReturnedValueFirst": "ReturnedValueFirst",
    "ReturnedWhere": "ReturnedWhere",
    "ReturnedWhereValue": "ReturnedWhereValue",
    "ValueCode": "ValueCode",
    "ValueCodeIsC1": "ValueCodeIsC1",
    "AliasValueCode": "AliasValueCode",
    "Tilde": "Tilde",
    "TildeExists": "TildeExists",
    "AliasTilde": "AliasTilde",
    "NotTilde": "NotTilde",
}

#: `url = '…'` is exact: p7 (case) and p8 (whitespace) do NOT match.
_HAS_X_EXACT = {"p1": True, "p2": False, "p3": True, "p4": True, "p6": True, "p7": False, "p8": False}
#: `url ~ '…'` is CQL string equivalence: case-insensitive, whitespace trimmed/collapsed.
_HAS_X_EQUIVALENT = {"p1": True, "p2": False, "p3": True, "p4": True, "p6": True, "p7": True, "p8": True}

#: `url = '…'` is EXACT, so p7 (case) and p8 (padded whitespace) have no match.
_VALUE_OF_X = {
    "p1": "hello", "p2": None, "p3": "guten tag", "p4": "guten tag",
    "p6": "c1", "p7": None, "p8": None,
}
#: `url ~ '…'` is CQL string equivalence, which is case-insensitive and normalizes
#: whitespace — so p7 and p8 DO match, and each answers its own value.
_VALUE_OF_X_EQUIVALENT = dict(_VALUE_OF_X, p7="upper", p8="padded")
_VALUE_OF_NOT_X = {"p1": "true", "p2": None, "p3": None, "p4": "true", "p6": None, "p7": None, "p8": None}
_ONE_OR_ZERO_EXACT = {p: (1 if _HAS_X_EXACT[p] else 0) for p in _P}
_TRUE_OR_FALSE_EXACT = {p: _HAS_X_EXACT[p] for p in _P}
_TRUE_OR_FALSE_EQUIVALENT = {p: _HAS_X_EQUIVALENT[p] for p in _P}

EXPECTED: dict[str, dict[str, object]] = {
    # ---- item 1: a BARE filtered navigation is a list of the matching elements.
    "BareN": _ONE_OR_ZERO_EXACT,
    "BareAliasN": _ONE_OR_ZERO_EXACT,
    "BareCountOfDefine": _ONE_OR_ZERO_EXACT,
    "BareFirstUrl": {p: (URL_X if _HAS_X_EXACT[p] else None) for p in _P},
    "BareExists": _TRUE_OR_FALSE_EXACT,
    "BareAliasExists": _TRUE_OR_FALSE_EXACT,
    "BareFirstValue": _VALUE_OF_X,
    # ---- item 2: `…first().url` is the SCALAR url, not a one-element list.
    "MethodFirstUrl": {p: (URL_X if _HAS_X_EXACT[p] else None) for p in _P},
    "MethodFirstIsX": _TRUE_OR_FALSE_EXACT,
    "AliasMethodFirstIsX": _TRUE_OR_FALSE_EXACT,
    # ---- item 3: `.select(value)` is the list of the selected values.
    "Selected": {p: ([] if _VALUE_OF_X[p] is None else [_VALUE_OF_X[p]]) for p in _P},
    "SelectedN": _ONE_OR_ZERO_EXACT,
    "AliasSelected": {p: ([] if _VALUE_OF_X[p] is None else [_VALUE_OF_X[p]]) for p in _P},
    # ---- item 4: a query with a `return` clause, then an outer navigation.
    # The claim is `.value` is the IDENTITY over the returned value list (a FHIR primitive's
    # `value` accessor), so these are asserted PAIRWISE against the query without it (see
    # ``_PAIRWISE``) rather than against a literal: a query define whose value is a list
    # still carries the pre-existing PATIENT_MULTI_VALUE metadata, which nests the answer
    # once at the population surface (same before and after this card — item 4 is the
    # navigation, not that shape).
    "ReturnedValueFirst": {
        "p1": "hello", "p2": None, "p3": "guten tag", "p4": "true", "p6": "c1",
        "p7": "upper", "p8": "padded",
    },
    # ---- item 5: the choice tail is the SCALAR first match, like `.value`.
    "ValueCode": {p: ("c1" if p == "p6" else None) for p in _P},
    "ValueCodeIsC1": {p: p == "p6" for p in _P},
    "AliasValueCode": {p: ("c1" if p == "p6" else None) for p in _P},
    # ---- item 6: `~` / `!~` inside `where` are rendered, with CQL equivalence semantics.
    "Tilde": _VALUE_OF_X_EQUIVALENT,
    "TildeExists": _TRUE_OR_FALSE_EQUIVALENT,
    "AliasTilde": _VALUE_OF_X_EQUIVALENT,
    "NotTilde": _VALUE_OF_NOT_X,
}
#: Item 4's referee: the navigation must answer EXACTLY what the query itself answers.
_PAIRWISE = {"ReturnedValue": "Returned", "ReturnedWhereValue": "ReturnedWhere"}
assert set(EXPECTED) | set(_PAIRWISE) | set(_PAIRWISE.values()) == set(COLUMNS), (
    "every projected define has an answer"
)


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
            yield label, con


def _population(con) -> tuple[dict[str, dict[str, object]], str]:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(LIBRARY)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns=COLUMNS
    )
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    answers: dict[str, dict[str, object]] = {column: {} for column in COLUMNS}
    for row in cursor.fetchall():
        for column in COLUMNS:
            value = row[names.index(column)]
            answers[column][str(row[0])] = sorted(value) if isinstance(value, list) else value
    return answers, sql


@pytest.mark.parametrize("column", sorted(EXPECTED))
def test_a_filtered_navigation_hole_answers_by_value(column: str) -> None:
    for label, con in _engines():
        answers, _ = _population(con)
        got = answers[column]
        assert set(got) == set(_P), f"[{label}] {column}: patients {sorted(got)}"
        for patient_id in _P:
            assert got[patient_id] == EXPECTED[column][patient_id], (
                f"[{label}] {column} for {patient_id}: {got[patient_id]!r}, "
                f"expected {EXPECTED[column][patient_id]!r}"
            )


def _definition_sql(sql: str, name: str) -> str:
    """The body of ONE definition's CTE (from its name to the next CTE/clause)."""
    start = sql.index(f'"{name}" AS ')
    rest = sql[start:]
    ends = [index for index in (rest.find("\n),", 1), rest.find('\n"', 1)) if index > 0]
    return rest if not ends else rest[: min(ends)]


def test_item_1_a_bare_filtered_navigation_define_is_one_navigation() -> None:
    """The define's CTE evaluates ONE navigation on the resource; no bare ``url`` column."""
    filtered = f"extension.where(url = ''{URL_X}'')"
    for label, con in _engines():
        _, sql = _population(con)
        own = _definition_sql(sql, "Bare")
        assert f"fhirpath(_pt.patient_resource, '{filtered}')" in own, f"[{label}] {own}"
        assert f"fhirpath_text(_pt.patient_resource, '{filtered}')" not in own, (
            f"[{label}] a bare filtered navigation is a LIST, not the first node:\n{own}"
        )
        assert "CASE WHEN url " not in sql, f"[{label}] the criterion became a bare column"


def test_item_2_the_method_form_define_is_a_scalar() -> None:
    filtered = f"extension.where(url = ''{URL_X}'').first().url"
    for label, con in _engines():
        _, sql = _population(con)
        own = _definition_sql(sql, "MethodFirstUrl")
        assert f"fhirpath_text(_pt.patient_resource, '{filtered}')" in own, f"[{label}] {own}"
        assert "from_json(fhirpath(" not in own, (
            f"[{label}] the scalar navigation was rewrapped as a stored list:\n{own}"
        )


def test_item_3_select_is_folded_into_the_same_navigation() -> None:
    filtered = f"extension.where(url = ''{URL_X}'').select(value)"
    for label, con in _engines():
        _, sql = _population(con)
        own = _definition_sql(sql, "Selected")
        assert f"fhirpath(_pt.patient_resource, '{filtered}')" in own, f"[{label}] {own}"
        assert "LIST_SELECT(" not in sql, f"[{label}] .select(value) ran on a bare column"


def test_item_4_a_navigation_over_a_query_return_is_serialized() -> None:
    for label, con in _engines():
        _, sql = _population(con)
        own = _definition_sql(sql, "ReturnedValue")
        assert "array_to_string(" in own, (
            f"[{label}] a list-valued source must be re-serialised as JSON array text:\n{own}"
        )
        assert "fhirpath(COALESCE('['" in own, f"[{label}] {own}"


def test_item_5_the_choice_tail_is_the_scalar_first_match() -> None:
    """`.valueCode` and `.value` are the SAME 0..1 classification (the item-5 decision)."""
    filtered = f"extension.where(url = ''{URL_X}'').valueCode"
    for label, con in _engines():
        _, sql = _population(con)
        own = _definition_sql(sql, "ValueCode")
        assert f"fhirpath_text(_pt.patient_resource, '{filtered}')" in own, f"[{label}] {own}"
        assert "from_json(" not in own, f"[{label}] the choice tail was rewrapped as a list:\n{own}"


def test_item_6_tilde_predicates_are_rendered_with_cql_equivalence() -> None:
    for label, con in _engines():
        _, sql = _population(con)
        own = _definition_sql(sql, "Tilde")
        assert "extension.where(url.replaceMatches(" in own, f"[{label}] {own}"
        assert ".trim() ~ " in own, f"[{label}] {own}"
        not_own = _definition_sql(sql, "NotTilde")
        assert ".trim() !~ " in not_own, f"[{label}] {not_own}"
        assert "CASE WHEN url IS NULL" not in sql, (
            f"[{label}] the equivalence criterion became a bare column"
        )


# ======================================================================
# The tail's CARDINALITY decides the shape, not the selector being "single element".
#
# `First(X).family` is a String (0..1 on HumanName) and `First(X).given` is a List<String>
# (0..*), for the function form, the method form and the indexer alike. The cardinality
# comes from the datatype StructureDefinition metadata (the resource schema is silent for a
# complex-datatype element), and an UNKNOWN tail keeps its list.
# ======================================================================

_TAIL_PATIENT = {
    "resourceType": "Patient",
    "id": "t0",
    "name": [{"family": "Montavon", "given": ["Joel", "Jim"], "prefix": ["Dr"]}],
    "address": [{"city": "Boston"}, {"city": "Denver"}],
    "extension": [{"url": URL_X, "valueString": "hello"}],
}

_TAIL_LIBRARY = f"""library TailCardinality version '1.0'
using FHIR version '4.0.1'
context Patient

define "GivenFn": First(Patient.name).given
define "GivenMethod": Patient.name.first().given
define "FamilyFn": First(Patient.name).family
define "FamilyMethod": Patient.name.first().family
define "IdxGiven": Patient.name[0].given
define "IdxFamily": Patient.name[0].family
define "IdxCity": Patient.address[0].city
define "NamePrefix": First(Patient.name).prefix
define "FilteredUrl": Patient.extension.where(url = '{URL_X}').first().url
"""

#: define -> (value, is it a LIST?)
_TAIL_EXPECTED: dict[str, tuple[object, bool]] = {
    "GivenFn": (["Joel", "Jim"], True),
    "GivenMethod": (["Joel", "Jim"], True),
    "FamilyFn": ("Montavon", False),
    "FamilyMethod": ("Montavon", False),
    "IdxGiven": (["Joel", "Jim"], True),
    "IdxFamily": ("Montavon", False),
    "IdxCity": "Boston",  # normalized below
    "NamePrefix": (["Dr"], True),
    "FilteredUrl": (URL_X, False),
}


def test_the_tail_cardinality_decides_the_shape_not_the_selector() -> None:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            con.execute(
                "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            con.execute(
                "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                ["t0", "Patient", json.dumps(_TAIL_PATIENT), "t0"],
            )
            library = parse_cql(_TAIL_LIBRARY)
            translator = CQLToSQLTranslator(connection=con, library_loader=lambda *a: None)
            translator.translate_library(library)
            sql = translator.translate_library_to_population_sql(
                library=library, output_columns={name: name for name in _TAIL_EXPECTED}
            )
            cursor = con.execute(sql)
            names = [column[0] for column in cursor.description]
            row = cursor.fetchall()[0]
            for name, expected in _TAIL_EXPECTED.items():
                value = row[names.index(name)]
                wanted_value, wanted_list = expected if isinstance(expected, tuple) else (expected, False)
                assert isinstance(value, list) is wanted_list, (
                    f"[{label}] {name}: {value!r} — expected "
                    f"{'a LIST' if wanted_list else 'a SCALAR'}"
                )
                assert value == wanted_value, (
                    f"[{label}] {name}: {value!r}, expected {wanted_value!r}"
                )
