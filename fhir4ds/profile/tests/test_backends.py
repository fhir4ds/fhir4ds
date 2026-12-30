"""Backend classification (plan 5.5) and the guard on the private constant."""

from __future__ import annotations

import importlib

import pytest

from fhir4ds.profile.backends import (
    NATIVE_OR_BUILTIN,
    PREFERRED_ATTRIBUTE,
    PREFERRED_MODULE,
    PYTHON_ONLY,
    PYTHON_PREFERRED,
    UNAVAILABLE,
    classify,
    count_occurrences,
    plan_function_names,
)
from fhir4ds.profile.capture import python_preferred_functions

CATALOG = {
    "count": "aggregate",
    "fhirpath_text": "scalar",
    "todate": "macro|scalar",
    "coalesce": "macro",
    "cqllistcontainseq": "macro",
}


def test_three_classes_by_name() -> None:
    sql = "SELECT fhirpath_text(r, 'x'), ToDate(d), count(*), CQLListContainsEq(a, b), coalesce(a, b) FROM t"
    rows = {row.name: row for row in classify(sql, catalog=CATALOG, native_names={"fhirpath_text", "todate", "count"}, preferred={"ToDate"})}
    assert rows["fhirpath_text"].backend == NATIVE_OR_BUILTIN
    assert rows["todate"].backend == PYTHON_PREFERRED
    assert rows["count"].backend == NATIVE_OR_BUILTIN
    assert rows["coalesce"].backend == PYTHON_ONLY
    assert rows["cqllistcontainseq"].backend == PYTHON_ONLY and rows["cqllistcontainseq"].function_type == "macro"
    assert [row.name for row in classify(sql, catalog=CATALOG, native_names=set(), preferred=set())] == sorted(CATALOG)


def test_occurrences_are_textual_and_ignore_literals() -> None:
    sql = "SELECT fhirpath_text(a, 'fhirpath_text(x)'), FHIRPATH_TEXT (b), my_fhirpath_text(c), 'fhirpath_text(d)' FROM t"
    assert count_occurrences(sql, "fhirpath_text") == 2
    assert plan_function_names(sql) == ["fhirpath_text", "my_fhirpath_text"]


def test_names_the_catalog_lacks_are_dropped_and_keywords_are_not_functions() -> None:
    sql = "SELECT x IN (1), unknown_fn(2) FROM t"
    assert classify(sql, catalog=CATALOG, native_names=set(), preferred=set()) == []


def test_without_a_bundles_connection_nothing_is_guessed() -> None:
    rows = classify("SELECT count(*) FROM t", catalog=CATALOG, native_names=set(), preferred=set(), native_unavailable_reason="no bundle for 9.9.9")
    assert [(row.backend, row.occurrences_in_plan.value) for row in rows] == [(UNAVAILABLE, 1)]
    assert "no bundle for 9.9.9" in rows[0].source


def test_the_private_constant_is_still_there() -> None:
    """The ``python_preferred`` class reads a private constant of fhir4ds/cql
    (plan 5.5). Its removal must fail here, visibly, not silently empty the class."""
    import importlib

    from fhir4ds.profile.capture import python_preferred_functions

    module = importlib.import_module(PREFERRED_MODULE)
    names = getattr(module, PREFERRED_ATTRIBUTE)
    assert isinstance(names, (set, frozenset)) and len(names) == 54
    assert python_preferred_functions() == tuple(sorted(names))
    assert "collapse_intervals" in names


def test_a_missing_constant_raises_instead_of_classifying() -> None:
    with pytest.raises(ImportError, match=PREFERRED_ATTRIBUTE):
        extension = importlib.import_module(PREFERRED_MODULE)

        saved = getattr(extension, PREFERRED_ATTRIBUTE)
        try:
            delattr(extension, PREFERRED_ATTRIBUTE)
            python_preferred_functions()
        finally:
            setattr(extension, PREFERRED_ATTRIBUTE, saved)


def test_occurrences_are_counted_in_one_pass_and_match_the_regex_count() -> None:
    """AMUX-312: ``classify`` used to mask and scan the statement once PER
    FUNCTION (25 names on the 2 MB CMS0334 'before' statement: 9.3 s). The
    one-pass count is pinned to the textual rule it replaces."""
    import re

    from fhir4ds.profile._sqlscan import mask_literals

    sql = (
        'SELECT Fhirpath_Text(r, \'Fhirpath_Text(x)\') AS "Fhirpath_Text", fhirpath_text (r, \'a\'), '
        "q.fhirpath_text(r), fhirpath_textx(r), 'x' & fhirpath_text(r, 'b') FROM t -- fhirpath_text(no)\n"
    )
    rows = {row.name: row for row in classify(sql, catalog={"fhirpath_text": "scalar", "fhirpath_textx": "scalar"},
                                               native_names=set(), preferred=())}
    masked = mask_literals(sql)
    regex = len(re.findall(r'(?<![A-Za-z0-9_".])fhirpath_text\s*\(', masked, flags=re.IGNORECASE))
    assert regex == 3  # the quoted alias, the dotted call and the comment/literal do not count
    assert rows["fhirpath_text"].occurrences_in_plan.value == 3 == count_occurrences(sql, "fhirpath_text")
    assert rows["fhirpath_textx"].occurrences_in_plan.value == 1
    assert plan_function_names(sql) == ["fhirpath_text", "fhirpath_textx"]
