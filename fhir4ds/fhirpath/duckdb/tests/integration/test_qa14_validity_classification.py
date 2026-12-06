"""QA it14 (Domains 1+2) — `fhirpath_is_valid` classification parity.

Two findings from the iteration-14 SKEPTIC pass lived on the validity surface
only (evaluation semantics were parity-clean):

* QA-14-001 — the fallback classifier excluded any error message containing the
  ``fhir4ds.fhirpath.engine.nodes.FP_`` class path. ``str()`` of an operand
  collection renders nodes through ``__repr__``, so every legal §6.6 arithmetic
  type error whose operand was a Quantity (or a temporal) was reported INVALID
  while the native classifier reports it valid.
* QA-14-002 — the fallback under-accepted ``conformsTo()`` on an unresolvable
  profile (official fixture ``testConformsTo3``, ``invalid="execution"``) and
  the temporal-conversion ``format`` argument on a non-String input.

``fhirpath_is_valid`` validates expression syntax: a type mismatch is an
execution error, so the expression stays valid on both engines.
"""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.fhirpath.duckdb import register_fhirpath
from fhir4ds.fhirpath.duckdb.udf import _is_valid_empty_result_error
from fhir4ds.fhirpath.engine.errors import FHIRPathError


def _cpp_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is True
    return con


def _python_fallback_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> duckdb.DuckDBPyConnection:
    monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is False
    return con


#: §6.6 arithmetic operand-type mismatches that mention a Quantity or a
#: temporal: valid on both engines (QA-14-001 family).
ARITHMETIC_QUANTITY_TYPE_ERRORS = [
    "'a' + 1 'mg'",
    "1 'mg' + 'a'",
    "'a' - 1 'mg'",
    "1 'mg' - 'a'",
    "1 'mg' + true",
    "'a' + 1 'cm'",
    "'a + b' + 1 'mg'",
    "'a' * 1 'mg'",
    # A timezone-bearing Time string is NOT a temporal operand (a Time literal
    # has no timezone), so native reports the plain type error as valid.
    "1 - '10:00+05:00'",
    "'10:00+05:00' + 1",
]

#: The same family without a Quantity operand — these were already accepted
#: and must stay accepted.
ARITHMETIC_PLAIN_TYPE_ERRORS = [
    "'a' + 1",
    "1 + 'a'",
    "'a' - 'b'",
    "true + 1",
    "'' * ''",
]

#: Genuinely malformed / cardinality-invalid expressions: still INVALID.
INVALID_CONTROLS = [
    "1 +",
    "true and",
    "not(1)",
    "1 2",
    "'a' & (1|2)",
    "(1|2) + 3",
    "('a'|'b') + 1",
    "@2012-01-01 + 25 hours",
    "@T12:00:00 + 1 day",
    "substring(1)",
    "'abc'.startsWith(1)",
    # Date/time arithmetic attempts whose operands cannot be combined: native
    # reports "Invalid operands for date/time arithmetic", which its validity
    # classifier does NOT accept (pinned temporal-arithmetic contract). The
    # fallback must classify these identically — a temporal operand is not the
    # §6.6 numeric-operand error family (QA-14-001).
    "'a' + @2024-01-01",
    "@2024-01-01 + 'a'",
    "'a' - @T10:00",
    "1 + @2024-01-01T10:00:00",
    "true + @2024-01-01",
    "'2024-01-01' + 1",
    "1 + '2024-01-01T10:00+05:00'",
]


@pytest.mark.parametrize(
    "expression", ARITHMETIC_QUANTITY_TYPE_ERRORS + ARITHMETIC_PLAIN_TYPE_ERRORS
)
def test_arithmetic_type_errors_are_valid_on_both_engines_qa14_001(
    expression: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cpp = _cpp_connection()
    py = _python_fallback_connection(monkeypatch)
    try:
        for con in (cpp, py):
            got = con.execute(
                "SELECT fhirpath_is_valid(?)", [expression]
            ).fetchone()[0]
            assert got is True, f"{expression!r}: is_valid={got}"
    finally:
        cpp.close()
        py.close()


@pytest.mark.parametrize("expression", INVALID_CONTROLS)
def test_invalid_expressions_stay_invalid_on_both_engines_qa14_001(
    expression: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cpp = _cpp_connection()
    py = _python_fallback_connection(monkeypatch)
    try:
        for con in (cpp, py):
            got = con.execute(
                "SELECT fhirpath_is_valid(?)", [expression]
            ).fetchone()[0]
            assert got is False, f"{expression!r}: is_valid={got}"
    finally:
        cpp.close()
        py.close()


@pytest.mark.parametrize(
    "expression",
    [
        # Official fixture testConformsTo3 marks this invalid="execution".
        "conformsTo('http://trash')",
        # A non-String format argument is only an error where it is USED: an
        # already-typed Integer input never consults it.
        "1.convertsToDate(1)",
        "1.toDate(1)",
        "1.toDateTime(1)",
        "1.convertsToDateTime(1)",
    ],
)
def test_conforms_to_and_unused_format_args_are_valid_qa14_002(
    expression: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cpp = _cpp_connection()
    py = _python_fallback_connection(monkeypatch)
    try:
        for con in (cpp, py):
            got = con.execute(
                "SELECT fhirpath_is_valid(?)", [expression]
            ).fetchone()[0]
            assert got is True, f"{expression!r}: is_valid={got}"
    finally:
        cpp.close()
        py.close()


@pytest.mark.parametrize(
    "expression",
    [
        # A String input DOES consult the format argument, and a non-String
        # format is then an error — native rejects these too.
        "'2015'.toDate(1)",
        "'2015'.toDateTime(1)",
        "'2015'.convertsToDate(1)",
        "'2015'.convertsToDateTime(1)",
        # Multi-item format argument to a String input.
        "'2015'.toDate(('yyyy'|'MM'))",
    ],
)
def test_used_format_argument_keeps_its_type_error_qa14_002(
    expression: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cpp = _cpp_connection()
    py = _python_fallback_connection(monkeypatch)
    try:
        for con in (cpp, py):
            got = con.execute(
                "SELECT fhirpath_is_valid(?)", [expression]
            ).fetchone()[0]
            assert got is False, f"{expression!r}: is_valid={got}"
    finally:
        cpp.close()
        py.close()


class TestClassifierIsStructural:
    """`_is_valid_empty_result_error` must classify by message SHAPE.

    The pre-fix guard accepted ``Cannot [`` messages unless they contained the
    node class path — a substring any legitimate Quantity/temporal operand
    rendering used to contain, which disqualified the whole family.
    """

    def test_arithmetic_family_is_accepted_whatever_the_operands_render(
        self,
    ) -> None:
        assert _is_valid_empty_result_error(FHIRPathError("Cannot [1] + ['x']"))
        assert _is_valid_empty_result_error(
            FHIRPathError(
                "Cannot ['a'] + [<class 'fhir4ds.fhirpath.engine.nodes.FP_Quantity'><1 'mg'>]"
            )
        )
        assert _is_valid_empty_result_error(
            FHIRPathError(
                "Cannot [1 'mg'] div [<fhir4ds.fhirpath.engine.nodes.FP_Date object at 0x7f>]"
            )
        )

    def test_non_arithmetic_messages_are_not_swept_in(self) -> None:
        # `&`'s cardinality violation is a singleton error, not a type error.
        assert not _is_valid_empty_result_error(
            FHIRPathError("Cannot concatenate a collection with more than one item")
        )
        # An internal repr without the arithmetic shape stays invalid.
        assert not _is_valid_empty_result_error(
            FHIRPathError(
                "<fhir4ds.fhirpath.engine.nodes.FP_Quantity object at 0x7f>"
            )
        )
        # Singleton violations keep their own messages.
        assert not _is_valid_empty_result_error(
            FHIRPathError("Expected list with integer, but got 1")
        )
