"""Parity regression tests for definition-reference resolution.

The translator has two parallel paths that resolve a CTE reference:

* ``_build_promoted_definition_lookup`` — for **promoted** definitions
  (referenced at least once anywhere in the library). Always emits a
  correlated subquery.
* The inline ``symbol_type == "definition"`` branch of
  ``_translate_identifier`` — for non-promoted definitions. Prefers JOIN
  tracking via the active ``query_builder``.

Both paths answer the same logical question — given a definition's metadata
and the caller's usage context, what shape of SQL reference is safe? The
historical bug pattern is that one path learns a definition's physical
shape while the other path uses stale information. Scalar Boolean definitions
now project a nullable value (FHIR4-143).
These tests pin the parity invariants that both paths must satisfy.
"""

from __future__ import annotations

from ...parser import parse_cql
from ...translator import CQLToSQLTranslator


def _translate(cql: str) -> tuple[str, CQLToSQLTranslator]:
    library = parse_cql(cql)
    translator = CQLToSQLTranslator()
    sql = translator.translate_library_to_population_sql(library)
    return sql, translator


def test_forward_ref_boolean_in_scalar_context_reads_value():
    """A promoted forward Boolean reference must read its nullable value.

    ScalarUser is declared before ForwardBool, and promotion ensures that
    the reference path is exercised before the target metadata is populated.
    """
    cql = """
    library ForwardRefScalar version '1.0'
    using FHIR version '4.0.1'

    context Patient

    define "ScalarUser":
        "ForwardBool" = true

    define "ForwardBool":
        exists ([Condition])
    """
    sql, translator = _translate(cql)

    # Sanity: ForwardBool really is promoted (otherwise this test isn't
    # exercising the path it claims to).
    assert "ForwardBool" in translator._context.promoted_definitions, (
        "Test setup is wrong: ForwardBool must be promoted to hit Path A. "
        f"Promoted: {translator._context.promoted_definitions}"
    )

    assert translator.get_definition_meta("ForwardBool").is_scalar_boolean
    assert 'sub.value FROM "ForwardBool"' in sql
    assert 'sub.patient_id = _pt.patient_id' in sql
    assert 'sub.resource FROM "ForwardBool"' not in sql


def test_logical_context_over_promoted_boolean_define_reads_value():
    """A backward reference to a promoted Boolean uses the same value encoding."""
    cql = """
    library ListRefBool version '1.0'
    using FHIR version '4.0.1'

    context Patient

    define "HasHIV":
        exists ([Condition])

    define "Wrapped":
        "HasHIV" and true
    """
    sql, translator = _translate(cql)

    assert "HasHIV" in translator._context.promoted_definitions, (
        "Test setup is wrong: HasHIV must be promoted. "
        f"Promoted: {translator._context.promoted_definitions}"
    )

    assert translator.get_definition_meta("HasHIV").is_scalar_boolean
    assert 'sub.value FROM "HasHIV"' in sql
    assert 'sub.resource FROM "HasHIV"' not in sql
