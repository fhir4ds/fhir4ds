"""WP-34 / WP-36 — a list cast used as a QUERY SOURCE is the source it casts.

WP-36, the inline spelling: `from (Patient.name.given as List<String>) Y where Y = 'Jane'
return Y` dropped its `where` SILENTLY and answered every name. The query layer knows a list
source by the function it lowers to; the bare navigation lowers to one on that list, the cast
to `from_json(fhirpath(...))`, which is not. Unwrapped, the cast takes the navigation's own
per-element path, so the filter is applied.


`from ("G" as List<String>) Y return Y` is the same query as `from "G" Y return Y`: the cast
asserts a type the define already has, so it changes nothing. Before this fix the query layer
translated the cast to the list's VALUE and read that one-row value as a table of rows: the
plain rows form answered the whole list per row, `Count(...)` answered 1 for every patient, a
`where` was dropped, or the SQL did not bind.

Two halves make it right, and this file is the value-level referee for both: the lowering hook
in `_query.py` (the cast is unwrapped where the query takes its source) and the define's shape
classification (a query over the cast must get the SAME shape and type as over the bare
reference). With only the hook, `Count`, the fold and the mapped `return` are right while the
plain rows form is a runtime error and the filtered form answers for the wrong patient; with only
the classification, `Count` still answers 1 for everyone.

Every case is one define in its own library (a runtime error in one define would hide every
other answer) and is asserted by VALUE per patient, including the patient with no names, whose
answer is an empty list — not NULL and not an error. Every cast form has a bare control with the
same expectation. Where the bare spelling itself is still wrong, the test says so and asserts
only cast == bare. Both engines.

OUT OF SCOPE HERE: the LIST CONSUMERS of an inline multi-source query (`Count(<that query>)`,
`First(<that query>)`) read the wrong column / drop a join — a pre-existing defect of the
query-source projection, carded with WP-35 in the known-gap note there. The multi-source query
used as a DEFINE body IS correlated to the patient as of WP-35, and that case is asserted here
in its BARE spelling; the CAST spelling of that query is still RowShape.UNKNOWN and keeps its
own strict expected failure (WP-34, not WP-35).
"""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.test_wp20_define_reference_list_cast import (
    _PATIENTS,
    _engines,
    _expected_as_sets,
    _population,
    _run,
)

_P1, _P2, _P3 = "p1", "p2", "p3"

_NAMES = {_P1: ["Ann", "Jane"], _P2: [], _P3: ["Zoe"]}
_UPPER = {_P1: ["ANN", "JANE"], _P2: [], _P3: ["ZOE"]}
_ONLY_JANE = {_P1: ["Jane"], _P2: [], _P3: []}
_IDS = {_P1: ["o1", "o2"], _P2: [], _P3: ["o3"]}
_TWO_ONE = {_P1: 2, _P2: 0, _P3: 1}
#: a literal list is every patient's list; a plain `return` removes the duplicate result
_DEDUPED = {_P1: [1, 2], _P2: [1, 2], _P3: [1, 2]}

_NAMES_SOURCE = '"G"'
_IDS_SOURCE = '"Ids"'
_CAST_NAMES_SOURCE = '("G" as List<String>)'
_CAST_IDS_SOURCE = '("Ids" as List<String>)'

#: bare case -> cast case. Both answer the same, patient by patient.
_PAIRS: dict[str, tuple[str, dict[str, str], str, dict[str, object]]] = {
    "BareRows": (
        "CastRows", {}, f'from {_NAMES_SOURCE} Y return Y', _NAMES,
    ),
    "BareUpper": (
        "CastUpper", {}, f'from {_NAMES_SOURCE} Y return Upper(Y)', _UPPER,
    ),
    "BareWhere": (
        "CastWhere", {}, f'from {_NAMES_SOURCE} Y where Y = \'Jane\' return Y', _ONLY_JANE,
    ),
    "BareCount": (
        "CastCount", {}, f'Count(from {_NAMES_SOURCE} Y return Y)', _TWO_ONE,
    ),
    "BareFold": (
        "CastFold", {}, f'from {_NAMES_SOURCE} X aggregate T starting 0: T + 1', _TWO_ONE,
    ),
    "BareIdRows": (
        "CastIdRows", {}, f'from {_IDS_SOURCE} Y return Y', _IDS,
    ),
    "BareIdCount": (
        "CastIdCount", {}, f'Count(from {_IDS_SOURCE} Y return Y)', _TWO_ONE,
    ),
    "BareDuplicates": (
        "CastDuplicates", {"Dups": "{1, 2, 1}"}, 'from "Dups" Y return Y', _DEDUPED,
    ),
}


def _cast_expression(bare_expression: str) -> str:
    """The same query with every bare source replaced by its cast."""
    return bare_expression.replace(_NAMES_SOURCE, _CAST_NAMES_SOURCE).replace(
        _IDS_SOURCE, _CAST_IDS_SOURCE
    ).replace('"Dups"', '("Dups" as List<Integer>)')


def _both_engines():
    yield from _engines()


@pytest.mark.parametrize("bare_case", sorted(_PAIRS))
def test_the_bare_reference_and_its_cast_answer_the_same_for_every_patient(bare_case: str) -> None:
    cast_case, extra_defines, bare_expression, expected = _PAIRS[bare_case]
    cast_expression = _cast_expression(bare_expression)
    expected = _expected_as_sets(expected)
    for engine, con in _both_engines():
        bare = _run(con, {**extra_defines, bare_case: bare_expression})[bare_case]
        cast = _run(con, {**extra_defines, cast_case: cast_expression})[cast_case]
        assert bare == expected, f"[{engine}] the bare reference {bare_case}: {bare}"
        assert cast == expected, f"[{engine}] the cast {cast_case}: {cast}"
        assert set(cast) == set(_PATIENTS), f"[{engine}] {cast_case}: patients {sorted(cast)}"


def test_a_multi_source_query_over_per_patient_list_defines_is_correlated() -> None:
    """The BARE spelling answers each patient's OWN names (WP-35).

    This was a STRICT expected failure until WP-35, which is why the marker is gone: `from "G" Y,
    "Ids" Z return Y` over two per-patient list sources crossed every patient's names into every
    patient's answer (`p1` and `p3` both answered `['Ann','Jane','Zoe']`).
    """
    expression = f'from {_NAMES_SOURCE} Y, {_IDS_SOURCE} Z return Y'
    expected = _expected_as_sets(_NAMES)
    for engine, con in _both_engines():
        got = _run(con, {"BareMulti": expression})["BareMulti"]
        assert got == expected, f"[{engine}] the bare multi-source query: {got}"
        assert set(got) == set(_PATIENTS), f"[{engine}] patients {sorted(got)}"


@pytest.mark.xfail(
    raises=duckdb.BinderException,
    strict=True,
    reason="WP-34 (the CAST-source half of this card), NOT WP-35: a multi-source query whose "
    "sources are list CASTS is classified RowShape.UNKNOWN, so the CTE wraps the two-column "
    "select in a scalar subquery ('Subquery returns 2 columns - expected 1'). Verified "
    "pre-existing on a7c8fc41463: the strict xfail that used to sit here reported this "
    "exception, not the missing patient correlation, which WP-35 fixed.",
)
def test_a_multi_source_query_over_casts_agrees_with_the_bare_spelling() -> None:
    """Cast == bare, patient by patient. The bare side is correct since WP-35; the cast side
    still does not translate (see the reason above)."""
    bare_expression = f'from {_NAMES_SOURCE} Y, {_IDS_SOURCE} Z return Y'
    cast_expression = f'from {_CAST_NAMES_SOURCE} Y, {_CAST_IDS_SOURCE} Z return Y'
    for engine, con in _both_engines():
        bare = _run(con, {"BareMulti": bare_expression})["BareMulti"]
        cast = _run(con, {"CastMulti": cast_expression})["CastMulti"]
        assert cast == bare, f"[{engine}] the cast source answers {cast}, the bare {bare}"


def test_a_strict_cast_used_as_a_query_source_still_raises() -> None:
    """A strict `cast` is not the transparent kind: it must not be unwrapped, and a type the
    define does not have is a run-time error wherever the cast sits."""
    text = (
        "library StrictCastSource version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        'define "G": Patient.name.given\n'
        'define "R": from (cast "G" as List<Integer>) Y return Y\n'
    )
    inline_text = (
        "library StrictInlineCastSource version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        'define "R": from (cast Patient.name.given as List<Integer>) Y return Y\n'
    )
    for _engine, con in _both_engines():
        with pytest.raises(duckdb.InvalidInputException, match="CQL strict cast failed"):
            _population(con, text, {"R": "R"})
        with pytest.raises(duckdb.InvalidInputException, match="CQL strict cast failed"):
            _population(con, inline_text, {"R": "R"})


def test_a_non_conforming_cast_as_a_query_source_is_a_null_source() -> None:
    """`"G" as List<Integer>` is null (the define is List<String>), and a query over it answers
    exactly what a query over a typed-null list answers — the engine's standing convention for a
    null source, unchanged by this card."""
    cast_text = (
        "library NonConformingCastSource version '1.0'\nusing FHIR version '4.0.1'\n"
        "context Patient\n"
        'define "G": Patient.name.given\n'
        'define "R": from ("G" as List<Integer>) Y return Y\n'
    )
    null_text = (
        "library NullCastSource version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        'define "G": Patient.name.given\n'
        'define "R": from (null as List<Integer>) Y return Y\n'
    )
    for engine, con in _both_engines():
        cast = _population(con, cast_text, {"R": "R"})[0]["R"]
        null = _population(con, null_text, {"R": "R"})[0]["R"]
        assert cast == null, f"[{engine}] the cast source answers {cast}, a null source {null}"
        assert set(cast) == set(_PATIENTS), f"[{engine}] patients {sorted(cast)}"


# ----------------------------------------------------------------------------------------------
# WP-36: the INLINE spelling — a cast on a navigation as a query source
# ----------------------------------------------------------------------------------------------

_NAVIGATION = "Patient.name.given"
_CAST_NAVIGATION = "(Patient.name.given as List<String>)"


def test_an_inline_list_cast_as_a_query_source_applies_the_where() -> None:
    """WP-36: the `where` is applied, so the answer names the rows KEPT and excludes the rest.

    p1 has two given names and keeps exactly one (Ann is excluded); p3's only name is not Jane
    (Zoe is excluded); p2 has none. Before the fix every patient's whole list came back, which
    reads like a right answer for p2 and is wrong for p1 and p3 — so the assertion is exact
    equality on each patient, never "contains".
    """
    bare = f"from {_NAVIGATION} Y where Y = 'Jane' return Y"
    cast = f"from {_CAST_NAVIGATION} Y where Y = 'Jane' return Y"
    for engine, con in _both_engines():
        got_bare = _run(con, {"BareInlineWhere": bare})["BareInlineWhere"]
        got_cast = _run(con, {"CastInlineWhere": cast})["CastInlineWhere"]
        assert got_bare == _ONLY_JANE, f"[{engine}] the bare navigation: {got_bare}"
        assert got_cast == _ONLY_JANE, f"[{engine}] the where was dropped or misapplied: {got_cast}"
        assert got_cast[_P1] == ["Jane"], f"[{engine}] Ann must be excluded: {got_cast[_P1]}"
        assert got_cast[_P3] == [], f"[{engine}] Zoe must be excluded: {got_cast[_P3]}"
        assert set(got_cast) == set(_PATIENTS), f"[{engine}] patients {sorted(got_cast)}"


#: case -> (bare expression, cast expression, the settled value or None). The inline cast is the
#: navigation it casts, so the two must agree patient by patient.
_INLINE_PAIRS: dict[str, tuple[str, str, dict[str, object] | None]] = {
    "Rows": (f"from {_NAVIGATION} Y return Y", f"from {_CAST_NAVIGATION} Y return Y", _NAMES),
    "Count": (
        f"Count(from {_NAVIGATION} Y return Y)", f"Count(from {_CAST_NAVIGATION} Y return Y)",
        _TWO_ONE,
    ),
    # The BARE spelling answers one list per patient here (the define is filed as element rows
    # while its CTE stores the list — WP-31's family, not this card's), so only agreement is
    # asserted; the cast must not be worse than the spelling it stands for.
    "Upper": (
        f"from {_NAVIGATION} Y return Upper(Y)", f"from {_CAST_NAVIGATION} Y return Upper(Y)", None,
    ),
}


@pytest.mark.parametrize("case", sorted(_INLINE_PAIRS))
def test_an_inline_list_cast_as_a_query_source_agrees_with_the_bare_navigation(case: str) -> None:
    bare_expression, cast_expression, settled = _INLINE_PAIRS[case]
    for engine, con in _both_engines():
        bare = _run(con, {"BareInline": bare_expression})["BareInline"]
        cast = _run(con, {"CastInline": cast_expression})["CastInline"]
        assert cast == bare, f"[{engine}] {case}: the cast source answers {cast}, the bare {bare}"
        assert set(cast) == set(_PATIENTS), f"[{engine}] {case}: patients {sorted(cast)}"
        if settled is not None:
            assert cast == _expected_as_sets(settled), f"[{engine}] {case}: {cast}"


def test_a_non_conforming_inline_cast_as_a_query_source_is_a_null_source() -> None:
    """The navigation is a list of strings, so `as List<Integer>` is null; a query over it
    answers exactly what a query over a typed-null list answers (the engine's standing
    convention for a null source, unchanged by this card). Before the fix this was a parser
    error."""
    cast_text = (
        "library NonConformingInlineSource version '1.0'\nusing FHIR version '4.0.1'\n"
        "context Patient\n"
        'define "R": from (Patient.name.given as List<Integer>) Y return Y\n'
    )
    null_text = (
        "library NullInlineSource version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        'define "R": from (null as List<Integer>) Y return Y\n'
    )
    for engine, con in _both_engines():
        cast = _population(con, cast_text, {"R": "R"})[0]["R"]
        null = _population(con, null_text, {"R": "R"})[0]["R"]
        assert cast == null, f"[{engine}] the cast source answers {cast}, a null source {null}"
        assert set(cast) == set(_PATIENTS), f"[{engine}] patients {sorted(cast)}"
