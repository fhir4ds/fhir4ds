"""FHIRPath §6.6 arithmetic type-error message contract (QA it14 / QA-14-001).

The engine reports a failed arithmetic operation as one of two execution-error
families, mirroring the native evaluator's own split:

* ``Cannot <left> <op> <right>`` — the §6.6 operand-type mismatch over
  non-temporal operands (the family ``fhirpath_is_valid`` accepts: the
  expression is valid and the mismatch signals at evaluation);
* ``Invalid operands for date/time arithmetic: <left> <op> <right>`` — the
  mismatched-TEMPORAL case, which the native validity classifier does NOT
  accept (the pinned temporal-arithmetic validity contract).

Operands must render as FHIRPath text. ``str()`` of a Python list renders every
element through ``__repr__``, and the node classes either embed the class path
(``<class 'fhir4ds.fhirpath.engine.nodes.FP_Quantity'><1 'mg'>``) or have no
``__repr__`` at all (``<...FP_Date object at 0x7f...>`` — a memory address).
That leak reached two surfaces:

* user-facing execution-error text read like a Python traceback fragment, and
* ``fhirpath_is_valid``'s fallback classifier excluded any message containing
  the class path, so every legal §6.6 type error whose operand happened to be a
  Quantity (`'a' + 1 'mg'`) was reported INVALID while the native engine reports
  it valid (QA-14-001).

These tests pin the message contract that makes the classification sound.
"""

from __future__ import annotations

import pytest

from ... import evaluate
from ...engine.errors import FHIRPathError


def _res() -> dict:
    return {"resourceType": "Patient", "id": "p1"}


#: §6.6 operand-type mismatches over non-temporal operands (`+`/`-` raise over
#: the operand collections, `*`, `/`, `div`, `mod` over the operand values).
CANNOT_FAMILY_EXPRESSIONS = [
    "'a' + 1 'mg'",
    "1 'mg' + 'a'",
    "'a' - 1 'mg'",
    "1 'mg' - 'a'",
    "1 'mg' + true",
    "'a' + 1 'cm'",
    "'a + b' + 1 'mg'",
    "'a' + 1",
    "'a' - 'b'",
]

#: `*`/`/`/`div`/`mod` fail the §6.6 numeric operand check before the operator
#: body runs.
EXPECTED_NUMBER_FAMILY_EXPRESSIONS = [
    "'a' * true",
    "'a' / true",
    "'a' div true",
    "'a' mod true",
]

#: Date/time arithmetic attempts whose operands cannot be combined. Native
#: reports "Invalid operands for date/time arithmetic" and classifies the
#: expression INVALID, so the fallback mirrors the split here.
TEMPORAL_FAMILY_EXPRESSIONS = [
    "'a' + @2024-01-01",
    "@2024-01-01 + 'a'",
    "'a' - @T10:00",
    "1 + @2024-01-01T10:00:00",
    "true + @2024-01-01",
    "'2024-01-01' + 1",
]


class TestArithmeticTypeErrorMessageContract:
    @pytest.mark.parametrize(
        "expression",
        CANNOT_FAMILY_EXPRESSIONS
        + EXPECTED_NUMBER_FAMILY_EXPRESSIONS
        + TEMPORAL_FAMILY_EXPRESSIONS,
    )
    def test_no_user_facing_message_leaks_python_internals(
        self, expression: str
    ) -> None:
        with pytest.raises(FHIRPathError) as exc_info:
            evaluate(_res(), expression)
        message = str(exc_info.value)
        assert "fhir4ds.fhirpath.engine.nodes" not in message, message
        assert "<class" not in message, message
        # A missing __repr__ on the temporal nodes used to leak the object's
        # memory address into a user-facing error.
        assert "object at 0x" not in message, message

    @pytest.mark.parametrize(
        "expression,operand_text",
        [
            ("'a' + 1 'mg'", "1 'mg'"),
            ("'a' - 1 'mg'", "1 'mg'"),
            ("1 'mg' + 'a'", "1 'mg'"),
            ("1 'mg' - 'a'", "1 'mg'"),
            ("'a' + @2024-01-01", "2024-01-01"),
        ],
    )
    def test_operand_renders_as_its_fhirpath_text(
        self, expression: str, operand_text: str
    ) -> None:
        with pytest.raises(FHIRPathError) as exc_info:
            evaluate(_res(), expression)
        assert operand_text in str(exc_info.value), str(exc_info.value)

    @pytest.mark.parametrize(
        "expression,operator_token",
        [
            ("'a' + 1", " + "),
            ("'a' - 1", " - "),
        ],
    )
    def test_cannot_family_names_the_operator(
        self, expression: str, operator_token: str
    ) -> None:
        with pytest.raises(FHIRPathError) as exc_info:
            evaluate(_res(), expression)
        message = str(exc_info.value)
        assert message.startswith("Cannot "), message
        # `Cannot <left><op><right>` — the operator token is space-delimited,
        # so the family is recognisable WITHOUT inspecting operand rendering
        # (QA-14-001 root cause: the old classifier sniffed the class path).
        assert operator_token in message, message

    @pytest.mark.parametrize("expression", TEMPORAL_FAMILY_EXPRESSIONS)
    def test_temporal_operands_use_the_date_time_arithmetic_family(
        self, expression: str
    ) -> None:
        # Mirrors the native evaluator's message family, which its validity
        # classifier rejects (temporal arithmetic operand errors are INVALID
        # on both engines).
        with pytest.raises(FHIRPathError) as exc_info:
            evaluate(_res(), expression)
        assert str(exc_info.value).startswith(
            "Invalid operands for date/time arithmetic: "
        ), str(exc_info.value)

    @pytest.mark.parametrize("expression", EXPECTED_NUMBER_FAMILY_EXPRESSIONS)
    def test_expected_number_family_keeps_its_prefix(self, expression: str) -> None:
        # These operands fail the §6.6 numeric operand check before the
        # operator body runs; the classifier accepts this family by prefix
        # (unchanged by QA-14-001).
        with pytest.raises(FHIRPathError) as exc_info:
            evaluate(_res(), expression)
        assert str(exc_info.value).startswith(
            "Expected number or quantity, got: "
        ), str(exc_info.value)
