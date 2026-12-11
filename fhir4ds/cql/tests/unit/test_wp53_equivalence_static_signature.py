"""WP-53 (FHIR4-134) — ill-typed ``~`` / ``!~`` calls are rejected, not evaluated.

CQL 1.5.3 (May 2019 STU4), Appendix B ``Equivalent<T>(left T, right T) Boolean`` and
§9.6 Equivalent: "two tuple values are equivalent if and only if the tuples are of the
same type, and the values for all elements by name are equivalent". Two tuples with
different element sets are not the same type, so the call is outside every declared
signature and does not resolve; the reference engine reports

    Could not resolve call to operator Equivalent with signature
        (tuple{Id:System.Integer,Name:System.String,Position:System.String},
         tuple{Id:System.Integer,Name:System.String})

and the official fixture marks the expression ``invalid="true"``.

FHIR4-135 NARROWED the guard: an authored untyped ``null ~ null`` is NOT rejected. §9.6
gives it a defined answer ("or if they are both null; and false otherwise") with no ``T``
to infer, and upstream cql-tests #189 replaced the ``invalid="semantic"`` marker with
those spec answers (``EquivUntypedNullNull`` -> true, ``NotEquivalentNullNull`` -> false).
Rejecting it kept two correct cells red forever. Only the tuple element-set case below -
which the corpus still marks ``invalid="true"`` - is a static-typing error.

The guard is deliberately narrow: it rejects only when BOTH operand types are
statically known and the call is definitely unresolvable. Unknown / ``Any`` / dynamic
operands keep evaluating exactly as before (negative controls below).
"""

from __future__ import annotations

import duckdb
import pytest

import fhir4ds
from ...errors import TranslationError
from ...translator import translate_cql

_HEADER = "library WP53 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"


def _translate(defines: str) -> dict:
    return translate_cql(_HEADER + defines)


# ---------------------------------------------------------------- tuple element sets

@pytest.mark.parametrize(
    "left,right",
    [
        # CqlComparisonOperatorsTest.xml::EquivTupleJohnJohnFalse (left has the extra element)
        (
            "Tuple { Id: 1, Name: 'John', Position: 'Shift Manager' }",
            "Tuple { Id: 1, Name: 'John' }",
        ),
        # CqlComparisonOperatorsTest.xml::EquivTupleJohnJohnFalse2 (right has it)
        (
            "Tuple { Id: 1, Name: 'John' }",
            "Tuple { Id: 1, Name: 'John', Position: 'Shift Manager' }",
        ),
        # different names on both sides, same arity
        ("Tuple { Id: 1 }", "Tuple { Key: 1 }"),
    ],
)
@pytest.mark.parametrize("operator", ["~", "!~"])
def test_tuples_with_different_element_sets_do_not_resolve(left, right, operator):
    with pytest.raises(TranslationError, match="Could not resolve call to operator"):
        _translate(f'define "R": {left} {operator} {right}')


def test_rejected_signature_names_the_operator_and_both_tuple_types():
    with pytest.raises(TranslationError) as exc_info:
        _translate(
            'define "R": Tuple { Id: 1, Name: \'John\' } !~ Tuple { Id: 1, Name: \'John\', Position: \'Shift Manager\' }'
        )
    message = str(exc_info.value)
    assert "NotEquivalent" in message
    assert "(tuple{Id:System.Integer,Name:System.String}," in message
    assert "tuple{Id:System.Integer,Name:System.String,Position:System.String})" in message


def test_alias_of_a_tuple_literal_is_typed_like_the_literal():
    """A define alias of a tuple literal carries the literal's type, so the call is as
    unresolvable as the literal form."""
    with pytest.raises(TranslationError, match="Could not resolve call to operator"):
        _translate(
            'define "A": Tuple { Id: 1 }\ndefine "B": Tuple { Id: 1, X: \'a\' }\ndefine "R": A ~ B'
        )


# ---------------------------------------------------------------- untyped null

@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("null ~ null", True),
        ("null !~ null", False),
        ("(null as Any) ~ (null as Any)", True),
        # §9.6: equivalent "if they are both null", false otherwise - a null
        # against a VALUE is false, never null.
        ("null ~ 5", False),
        ("5 !~ null", True),
    ],
)
def test_untyped_null_equivalence_evaluates_per_spec(expression, expected):
    """FHIR4-135 SUPERSEDED the WP-53 rejection of an authored ``null ~ null``.

    CQL 1.5.3 §9.6 Equivalent: "returns true if the arguments are equivalent in
    value, **or if they are both null**; and false otherwise" - the call has a
    defined answer with no ``T`` needed. Upstream cql-tests #189 replaced the
    ``invalid="semantic"`` assertion with exactly these answers
    (``EquivUntypedNullNull`` -> true, ``NotEquivalentNullNull`` -> false), so
    rejecting it made two correct cells permanently red. The tuple guard below
    is what WP-53 was really about and is unchanged.
    """
    sql = _translate(f'define "R": {expression}')["R"].to_sql()
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        fhir4ds.register(con)
        assert con.execute(f"SELECT {sql}").fetchone()[0] is expected
    finally:
        con.close()


# ---------------------------------------------------------------- negative controls

def test_same_shape_tuples_still_evaluate():
    out = _translate(
        'define "Same": Tuple { Id: 1, N: \'a\' } ~ Tuple { Id: 1, N: \'a\' }\n'
        'define "Diff": Tuple { Id: 1, N: \'a\' } ~ Tuple { Id: 1, N: \'b\' }\n'
        'define "Partial": Tuple { Id: 1, N: null } ~ Tuple { Id: 1, N: null }'
    )
    assert set(out) == {"Same", "Diff", "Partial"}


def test_typed_null_still_evaluates():
    out = _translate(
        'define "T": (null as Integer) ~ (null as Integer)\n'
        'define "Tn": (null as Integer) !~ (null as Integer)'
    )
    assert set(out) == {"T", "Tn"}


def test_null_against_a_typed_operand_still_evaluates():
    """``T`` is inferred from the other operand, so the call resolves."""
    out = _translate(
        'define "A": null ~ 5\ndefine "B": 5 !~ null\ndefine "C": null ~ null as Boolean'
    )
    assert set(out) == {"A", "B", "C"}


def test_code_against_concept_still_evaluates():
    out = _translate(
        "codesystem \"SNOMED\": 'http://snomed.info/sct'\n"
        'code "John": \'123\' from "SNOMED"\n'
        'code "Plain": \'123\' from "SNOMED"\n'
        'concept "C": { "John", "Plain" }\n'
        'define "R": "John" ~ "C"\ndefine "Rn": "John" !~ "C"'
    )
    assert set(out) == {"R", "Rn"}


def test_list_elements_take_their_type_from_the_enclosing_literal():
    """Official fixtures: the element comparison is not an authored ``null ~ null``."""
    out = _translate(
        'define "A": { 1, 3, 5, null } !~ { 1, 3, 5, null }\n'
        'define "B": { DateTime(2001, 9, 11), null } ~ { DateTime(2001, 9, 11), null }'
    )
    assert set(out) == {"A", "B"}


def test_dynamic_fhir_and_list_operands_still_evaluate():
    """Dynamic choice values and lists are not statically typed; nothing may reject them."""
    out = _translate(
        'define "O": [Observation]\n'
        'define "A": First("O".value) ~ First("O".value)\n'
        'define "B": {1, 2} !~ null\n'
        'define "C": Patient.name.given ~ Patient.name.given\n'
        'define "D": Patient.birthDate ~ @2020-01-01'
    )
    assert set(out) == {"O", "A", "B", "C", "D"}
