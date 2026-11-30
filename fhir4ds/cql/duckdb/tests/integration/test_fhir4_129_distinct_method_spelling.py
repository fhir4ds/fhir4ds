"""FHIR4-129: `X.distinct()` and `distinct X` are ONE operator, in either spelling.

The method spelling never reached the `distinct` lowering. It was answered in isolation by
DuckDB's `ARRAY_DISTINCT(<receiver>)` in `_translate_method_invocation`
(``expressions/_lists.py``), which is not the CQL operator at all:

* a receiver that lowers to a SCALAR binder-fails - every element-rows define
  (``define "Ids": [Observation] O return O.id`` becomes a ``LIMIT 1`` VARCHAR) and every
  inline query: ``Binder Error: ... array_distinct(VARCHAR)``;
* a receiver that IS a list is de-duplicated by RAW value comparison instead of CQL
  equality, so ``{100 'cm', 1 'm'}`` stays two elements (FHIR4-118), and a rows-shaped
  receiver gets no patient correlation.

The same family as ``first`` / ``last`` (FHIR4-70) and the age operators (WP-29): a method
invocation is an INVOCATION, and dispatch must not depend on the spelling the author chose.
The method spelling now builds the prefix-operator node and hands it to
``_translate_distinct_expression`` - the one lowering that owns the define / parameter / null
cases, the CQL-equality mechanism choice by element type, and the patient correlation.

Referee, per source shape (an element-rows define, a stored-list define, a navigation define, a
literal list, a list parameter, an inline query, an inline navigation): the WHOLE answer per
patient, ``X.distinct()`` equal to ``distinct X`` down to the SQL expression, and another
patient's values ABSENT. Four patients with mutually disjoint values, one of them with no rows
at all - five silent cross-patient defects were found today and every one of them was invisible
to a one-patient fixture.

Both engines: Python supplements and C++-only.
"""

from __future__ import annotations

import pytest

from fhir4ds.cql.duckdb.tests.integration.test_wp31_distinct_over_an_inline_query_is_correlated_to_the_patient import (
    _GIVENS,
    _HEADER,
    _IDS,
    _PATIENTS,
    _P2,
    _P4,
    _assert_whole,
    _define_sql,
    _engines,
    _norm,
    _python_connection,
    _run,
    _translate,
)

#: the library every case adds its two defines to: `"Ids"` is an element-rows define,
#: `"Givens"` a navigation define, and `"DIds"` a STORED-list define (`distinct "Ids"`).
_PRELUDE = _HEADER + (
    'define "DIds": distinct "Ids"\n'
    'parameter "PList" List<String> default { \'a\', \'a\', \'b\' }\n'
)

#: source expression -> the whole answer per patient (``_PATIENTS`` order: p1, p2, p3, p4).
#: p3 has NO Observations and no name, so it is the no-rows patient for every id/name shape.
_FINAL_ONLY = (("o1", "o2"), _P2, (), _P4)
_SOURCES: dict[str, tuple[str, tuple[object, ...]]] = {
    "element-rows define": ('"Ids"', _IDS),
    "stored-list define": ('"DIds"', _IDS),
    "navigation define": ('"Givens"', _GIVENS),
    "inline query": ("([Observation] O return O.id)", _IDS),
    "inline query with a where": ("([Observation] O where O.status = 'final' return O.id)", _FINAL_ONLY),
    "inline navigation": ("Patient.name.given", _GIVENS),
    "literal list": ("({1, 1, 2})", ((1, 2),) * 4),
    "list parameter": ('"PList"', (("a", "b"),) * 4),
}
#: the cases whose answers are per-patient data, so "another patient's values are ABSENT" bites.
#: The literal list and the parameter are patient-INDEPENDENT (same value for everyone) and the
#: check is vacuous there — said out loud so nobody reads it as evidence.
_PER_PATIENT = frozenset(
    {"element-rows define", "stored-list define", "navigation define",
     "inline query", "inline query with a where", "inline navigation"}
)
#: the sources that reach the CQL-equality mechanism because their element type needs it
_BY_CQL_EQUALITY = frozenset({"element-rows define", "stored-list define", "inline query",
                             "inline query with a where"})
def _two_spellings(source: str) -> str:
    """One library holding the same source de-duplicated BOTH ways."""
    return _PRELUDE + f'define "M": {source}.distinct()\ndefine "F": distinct {source}\n'


def _leaves(value: object) -> set:
    if isinstance(value, (list, tuple)):
        return set().union(*(_leaves(item) for item in value)) if value else set()
    return {value}


def _assert_no_foreign_values(engine: str, label: str, column: dict[str, object],
                              expected: tuple[object, ...]) -> None:
    """No patient's answer carries a value that belongs to another patient."""
    own = {
        patient_id: _leaves(want)
        for patient_id, want in zip(_PATIENTS, expected, strict=True)
    }
    for patient_id in _PATIENTS:
        foreign = sorted(_leaves(column[patient_id]) - own[patient_id], key=repr)
        assert not foreign, (
            f"[{engine}] {label}: {patient_id} carries another patient's values {foreign!r} "
            f"in {column[patient_id]!r}"
        )


def _expression_only(body: str) -> str:
    """A define CTE's SELECT, without its name and the optional ``MATERIALIZED`` hint."""
    return body[body.index("("):] if "(" in body else body


# --------------------------------------------------------------------------- the referee
@pytest.mark.parametrize("label", sorted(_SOURCES))
def test_the_method_spelling_gives_the_function_spellings_whole_answer(label: str) -> None:
    source, expected = _SOURCES[label]
    library = _two_spellings(source)
    for engine, con in _engines():
        table = _run(con, library, {"M": "M", "F": "F"})
        _assert_whole(engine, f"{label} / distinct X", table["F"], expected)
        _assert_whole(engine, f"{label} / X.distinct()", table["M"], expected)
        for patient_id, want in zip(_PATIENTS, expected, strict=True):
            assert _norm(table["M"][patient_id]) == _norm(table["F"][patient_id]), (
                f"[{engine}] {label}: {patient_id} answered {table['M'][patient_id]!r} for the "
                f"method spelling and {table['F'][patient_id]!r} for the function spelling"
            )
        if label in _PER_PATIENT:
            _assert_no_foreign_values(engine, label, table["M"], expected)


@pytest.mark.parametrize("label", sorted(_SOURCES))
def test_the_two_spellings_lower_to_the_same_distinct_expression(label: str) -> None:
    """The method spelling REACHES the distinct lowering — not `array_distinct` over the receiver."""
    source, _expected = _SOURCES[label]
    library = _two_spellings(source)
    for engine, con in _engines():
        sql = _translate(con, library, {"M": "M", "F": "F"})[1]
        method_body = _define_sql(sql, "M")
        function_body = _define_sql(sql, "F")
        assert "array_distinct(" not in method_body.lower(), (
            f"[{engine}] {label}: the method spelling still lowers to array_distinct: {method_body!r}"
        )
        assert _expression_only(method_body) == _expression_only(function_body), (
            f"[{engine}] {label}: the spellings disagree\n  X.distinct(): {method_body!r}\n"
            f"  distinct X:   {function_body!r}"
        )
        if label in _BY_CQL_EQUALITY:
            # the mechanism is chosen by ELEMENT type (FHIR4-118): a hash where raw comparison
            # already agrees with CQL equality, the CQL-aware macro where it does not - either
            # way it is the distinct lowering, over the patient's own rows.
            assert "list_distinct(" in method_body or '"Distinct"(' in method_body, (
                f"[{engine}] {label}: {method_body!r}"
            )
            assert "patient_id = _pt.patient_id" in method_body, (
                f"[{engine}] {label}: no patient correlation in {method_body!r}"
            )


def test_the_method_spelling_de_duplicates_by_cql_equality_not_by_value() -> None:
    """`{100 'cm', 1 'm', 100 'cm'}` is ONE element (§10.2 -> §12.1 equality), in either spelling."""
    quantities = "{100 'cm', 1 'm', 100 'cm'}"
    library = _two_spellings(quantities)
    for engine, con in _engines():
        sql = _translate(con, library, {"M": "M", "F": "F"})[1]
        method_body = _define_sql(sql, "M")
        assert '"Distinct"(' in method_body, (
            f"[{engine}] a Quantity list needs the CQL-aware mechanism: {method_body!r}"
        )
        table = _run(con, library, {"M": "M", "F": "F"})
        for spelling in ("M", "F"):
            for patient_id in _PATIENTS:
                answer = table[spelling][patient_id]
                assert isinstance(answer, list) and len(answer) == 1, (
                    f"[{engine}] {spelling}: {patient_id} answered {answer!r}, expected ONE "
                    "quantity (CQL equality, not raw value comparison)"
                )
                assert '"cm"' in answer[0], f"[{engine}] {spelling}: {patient_id} kept {answer!r}"


def test_a_method_spelled_distinct_define_stores_the_list_it_holds() -> None:
    """WP-31's shape rule holds for the method spelling: the column IS the list, flat."""
    library = _PRELUDE + (
        'define "M": "Ids".distinct()\n'
        'define "Count": Count("M")\n'
        'define "Contains": "M" contains \'o2\'\n'
    )
    columns = {"M": "M", "Count": "Count", "Contains": "Contains"}
    for engine, con in _engines():
        table = _run(con, library, columns)
        _assert_whole(engine, "M", table["M"], _IDS)
        _assert_whole(engine, "Count(M)", table["Count"], (3, 1, 0, 1))
        _assert_whole(engine, "M contains 'o2'", table["Contains"], (True, False, False, False))


def test_the_method_spelling_rejects_an_argument() -> None:
    """§10.2 has ONE signature, `Distinct(argument List<T>) List<T>`: the method takes none."""
    from fhir4ds.cql.errors import TranslationError

    with _python_connection() as con:
        with pytest.raises(TranslationError, match="'distinct' takes no argument"):
            _translate(con, _PRELUDE + 'define "M": ({1, 1}).distinct(2)\n', {"M": "M"})
