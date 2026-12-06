"""WP-52 (FHIR4-133) — a cyclic define reference is a typed error, not a stack overflow.

``define "A": Max("B")`` / ``define "B": Max("A")`` is invalid CQL. CQL 1.5.3 (May 2019
STU4), §4 Logical Specification, ExpressionDef: "circular expression references are not
allowed, but that named expressions can be defined in any order, so long as the actual
references do not result in a cycle."

The translator must reject the library with a ``TranslationError`` naming the cycle.
Before this card the type inference followed ``A -> B -> A`` until the Python stack ran
out (``RecursionError``, unattributable on a measure corpus), or else emitted CTEs that
reference themselves and left DuckDB to fail at execution.
"""

from __future__ import annotations

import pytest

from ...errors import TranslationError
from ...translator import translate_cql

_HEADER = "library WP52 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"


def _translate(defines: str) -> dict:
    return translate_cql(_HEADER + defines)


@pytest.mark.parametrize(
    "label,defines,cycle",
    [
        ("self", 'define "A": "A" + 1', '"A" → "A"'),
        ("pair", 'define "A": Max("B")\ndefine "B": Max("A")', '"A" → "B" → "A"'),
        ("three", 'define "A": Max("B")\ndefine "B": Max("C")\ndefine "C": Max("A")', None),
        ("through a property", 'define "A": "B"\ndefine "B": First("A").active', '"A" → "B" → "A"'),
        ("inside a query source", 'define "A": ({1}) X return "A"', '"A" → "A"'),
        ("inside a where", 'define "A": exists({1} X where "A" = 1)', '"A" → "A"'),
        ("through a function call", 'define "A": Coalesce("B", 1)\ndefine "B": "A"', '"A" → "B" → "A"'),
    ],
)
def test_cycles_are_rejected_with_the_cycle_path(label, defines, cycle):
    with pytest.raises(TranslationError, match="Circular definition reference detected") as exc_info:
        _translate(defines)
    message = str(exc_info.value)
    if cycle is not None:
        assert cycle in message
    # the path starts and ends on the same definition
    path = message.split("detected:", 1)[1].strip().rstrip(".")
    first, last = path.split(" → ")[0], path.split(" → ")[-1]
    assert first == last


def test_every_definition_of_the_cycle_is_named():
    with pytest.raises(TranslationError) as exc_info:
        _translate('define "A": Max("B")\ndefine "B": Max("C")\ndefine "C": Max("A")')
    message = str(exc_info.value)
    assert '"A"' in message and '"B"' in message and '"C"' in message


# ---------------------------------------------------------------- legal shapes

def test_forward_reference_without_a_cycle_translates():
    out = _translate('define "A": Max("B")\ndefine "B": {1, 2, 3}')
    assert set(out) == {"A", "B"}


def test_diamond_dependencies_are_not_a_cycle():
    out = _translate(
        'define "D": 1\ndefine "B": "D" + 1\ndefine "C": "D" + 2\ndefine "A": "B" + "C"'
    )
    assert set(out) == {"A", "B", "C", "D"}


def test_a_query_alias_that_shadows_a_definition_name_is_not_a_reference():
    """Inside the query, ``X`` is the alias, not the definition."""
    out = _translate('define "X": 1\ndefine "A": ({1, 2}) X return X\ndefine "B": "A" + "X"')
    assert set(out) == {"X", "A", "B"}


def test_a_retrieve_alias_is_scoped_to_its_query():
    out = _translate(
        'define "E": 1\ndefine "A": [Encounter] E return E\ndefine "B": exists("A" E2 where E2.id = \'x\') + "E"'
    )
    assert set(out) == {"E", "A", "B"}


def test_a_valueset_named_like_a_definition_is_not_a_reference():
    """``[Condition: "Diabetes"]`` names the value set; the definition is not cyclic."""
    out = _translate(
        'valueset "Diabetes": \'http://example.org/vs/diabetes\'\n'
        'define "Diabetes": [Condition: "Diabetes"]\n'
        'define "HasDiabetes": exists "Diabetes"'
    )
    assert set(out) == {"Diabetes", "HasDiabetes"}


def test_a_with_alias_is_scoped_to_its_query():
    out = _translate(
        'define "A": [Encounter]\n'
        'define "B": "A" A2 with "A" A3 such that A3.id = A2.id return A2\n'
        'define "A3": 1'
    )
    assert set(out) == {"A", "B", "A3"}


def test_an_alias_shadowing_a_definition_in_a_cycle_is_still_found_elsewhere():
    """The shadowed reference is skipped; the real one outside the query still loops."""
    with pytest.raises(TranslationError, match="Circular definition reference detected"):
        _translate('define "X": 1\ndefine "A": ({1}) X return "B"\ndefine "B": ({1}) X return "A"')
