"""WP-34 — a conforming list cast of a define reference is CLASSIFIED as the reference.

`as` is a type ASSERTION, not a conversion (CQL 1.5 §"as").  ``"G" as
List<String>`` over a define that already declares ``List<String>`` is the
identity, so a query whose single source is that cast must be typed exactly like
the same query over the bare reference::

    define "G":    Patient.name.given                  -- a stored-list define
    define "Bare":  from "G" Y return Y                 -- PATIENT_MULTI_VALUE / List<String>
    define "Cast":  from ("G" as List<String>) Y return Y   -- was UNKNOWN / List<Any>

The classification is what every ``DefinitionMeta`` consumer reads, so the cast
spelling and the bare spelling behaved differently for `Count`, `First`,
`Length`, `in`, `union`, ...: the cast was filed `UNKNOWN` (which
``translator.py`` reads as "a resource type") with ``List<Any>``, the bare one as
one row per ELEMENT with the element type the FHIR schema already declares.

WHAT THIS CARD CHANGES (the CLASSIFICATION half): ``inference`` gets a
``_classification_view`` that unwraps a CONFORMING, non-strict list cast of a
define/parameter reference to the reference itself — mirroring
``expressions/_operators.py::_list_cast_source``, which takes the same view of
the same cast for CONSUMERS.  ``translator.py`` passes that view to
``_infer_row_shape`` and ``_infer_cql_type``, so the META is right while the cast
stays in ``definition.expression`` and therefore in the emitted SQL.

WHAT IS PENDING (the LOWERING half, another lane — WP-20): the cast spelling's
own SQL still evaluates the assertion around the define's list instead of
unnrolling it into element rows, so the cast define's value column holds ONE
LIST while the meta (correctly) says one row per element.  Consumers that
materialise the define then see a nested list: ``Count(<cast>)`` answers 1 and
``First(<cast>)`` the whole list.  Those VALUE assertions are deliberately NOT
written here — they become assertable only once ``_list_cast_source`` is wired
into the lowering; adding them now would mean a red test for behaviour this card
does not own, and ``pytest.skip`` would hide it.  See the card report.

Nothing here needs DuckDB: the subject is ``DefinitionMeta``.
"""

from __future__ import annotations

import pytest

_HEAD = """library W34 version '1.0.0'
using FHIR version '4.0.1'
context Patient
"""

#: Meta fields a consumer reads.  `value_column`/`has_resource` decide whether a
#: consumer reads rows or a value, `stores_list_value` decides whether a list
#: operator treats the define's value AS the element list.
_FIELDS = ("shape", "cql_type", "stores_list_value", "has_resource", "value_column")


def _meta(definitions: str, disable_view: bool = False):
    """``{define: (meta fields…)}`` plus the emitted SQL per define."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_HEAD + definitions)
    translator = CQLToSQLTranslator()
    if disable_view:
        # The pre-WP-34 classifier inputs: identity view.
        translator._classification_view = lambda node: node
    results = translator.translate_library(library)
    context = translator._context
    meta = {
        name: tuple(getattr(context.definition_meta[name], field) for field in _FIELDS)
        for name in context.definition_meta
    }
    sql = {
        name: value.to_sql() if hasattr(value, "to_sql") else str(value)
        for name, value in results.items()
    }
    return meta, sql


def _typed(definitions: str, names: tuple[str, ...], disable_view: bool = False):
    meta, sql = _meta(definitions, disable_view=disable_view)
    return {name: meta[name] for name in names}, {name: sql[name] for name in names}


_BOTH_SPELLINGS = """define "G": Patient.name.given
define "Bare": from "G" Y return Y
define "Cast": from ("G" as List<String>) Y return Y
"""


class TestTheCastSpellingIsClassifiedAsTheBareOne:
    """The card's repro: identical value, so identical META."""

    def test_a_conforming_list_cast_query_is_classified_as_the_bare_query(self):
        meta, _sql = _typed(_BOTH_SPELLINGS, ("G", "Bare", "Cast"))
        assert meta["Cast"] == meta["Bare"], (
            "a query over a CONFORMING list cast of a stored-list define must be "
            f"typed like the bare query; got Cast={meta['Cast']} Bare={meta['Bare']}"
        )
        # …and the shared answer is the one that says "one row per ELEMENT, typed
        # by the schema's element type", not the UNKNOWN/List<Any> placeholder.
        shape, cql_type, stores_list_value, has_resource, _column = meta["Cast"]
        assert shape.name == "PATIENT_MULTI_VALUE"
        assert cql_type == "List<String>"
        assert stores_list_value is False
        assert has_resource is False

    def test_redundant_parentheses_around_the_reference_do_not_change_the_answer(self):
        """`("G") as List<String>` is the same cast, so it must type the same."""
        definitions = _BOTH_SPELLINGS.replace(
            'from ("G" as List<String>) Y return Y',
            'from (("G") as List<String>) Y return Y',
        )
        meta, _sql = _typed(definitions, ("Bare", "Cast"))
        assert meta["Cast"] == meta["Bare"]

    def test_a_model_qualified_or_system_spelling_of_the_element_type_conforms(self):
        """`List<System.String>` / `List<FHIR.string>` name the same element as `List<String>`."""
        definitions = """define "G": Patient.name.given
define "Bare": from "G" Y return Y
define "CastSystem": from ("G" as List<System.String>) Y return Y
"""
        meta, _sql = _typed(definitions, ("Bare", "CastSystem"))
        assert meta["CastSystem"] == meta["Bare"]

    def test_a_complex_element_type_carries_the_declared_element(self):
        """`"Names" as List<FHIR.HumanName>` over a `List<HumanName>` define."""
        definitions = """define "Names": Patient.name
define "BareNames": from "Names" Y return Y
define "CastNames": from ("Names" as List<FHIR.HumanName>) Y return Y
"""
        meta, _sql = _typed(definitions, ("BareNames", "CastNames"))
        assert meta["CastNames"] == meta["BareNames"]
        assert meta["CastNames"][1] == "List<HumanName>"


class TestWhatIsDeliberatelyNotUnwrapped:
    """Only the CONFORMING case is unwrapped; everything else keeps today's answer."""

    def test_a_mismatched_cast_does_not_inherit_the_reference_type(self):
        """`"G" as List<Integer>` is NULL at run time, never G's List<String>."""
        definitions = _BOTH_SPELLINGS + 'define "Mismatch": from ("G" as List<Integer>) Y return Y\n'
        meta, _sql = _typed(definitions, ("Mismatch",))
        before, _sql_before = _typed(definitions, ("Mismatch",), disable_view=True)
        assert meta["Mismatch"] == before["Mismatch"]
        assert meta["Mismatch"][1] != "List<String>"

    def test_a_strict_cast_is_not_unwrapped(self):
        """`cast` must still raise on a mismatch, so it is not the identity."""
        definitions = _BOTH_SPELLINGS + 'define "Strict": from (cast "G" as List<String>) Y return Y\n'
        meta, _sql = _typed(definitions, ("Strict",))
        before, _sql_before = _typed(definitions, ("Strict",), disable_view=True)
        assert meta["Strict"] == before["Strict"]

    def test_a_cast_of_a_reference_of_unknown_type_stays_untyped(self):
        """`List<Any>` says nothing about the elements, so nothing can conform."""
        definitions = """define "Unknown": Patient.extension.value
define "UnknownCast": from ("Unknown" as List<String>) Y return Y
"""
        meta, _sql = _typed(definitions, ("UnknownCast",))
        before, _sql_before = _typed(definitions, ("UnknownCast",), disable_view=True)
        assert meta["UnknownCast"] == before["UnknownCast"]
        assert meta["UnknownCast"][1] == "List<Any>"

    def test_a_parameter_reference_is_not_claimed_by_this_card(self):
        """A parameter source is the same anti-pattern but a DIFFERENT mechanism.

        ``from ("P" as List<String>) Y return Y`` over ``parameter "P"
        List<String>`` is WP-32/WP-33's (a parameter now standing where a define
        reference used to); this card's rule must not claim it. Asserted as
        "unchanged" rather than "wrong", because those cards may legitimately
        change it later.
        """
        definitions = """parameter "P" List<String>
define "CastParam": from ("P" as List<String>) Y return Y
"""
        meta, _sql = _typed(definitions, ("CastParam",))
        before, _sql_before = _typed(definitions, ("CastParam",), disable_view=True)
        assert meta["CastParam"] == before["CastParam"]

    def test_a_cast_of_an_inline_navigation_is_not_unwrapped(self):
        """An inline navigation has no DECLARED type; it keeps its schema answer.

        Its classification is already correct on its own path
        (`_navigation_list_element_type`, FHIR4-89) and the card's rule is about
        a define/parameter REFERENCE.
        """
        definitions = 'define "Nav": from (Patient.name.given as List<String>) Y return Y\n'
        meta, _sql = _typed(definitions, ("Nav",))
        before, _sql_before = _typed(definitions, ("Nav",), disable_view=True)
        assert meta["Nav"] == before["Nav"]


class TestTheClassificationViewChangesOnlyTheMeta:
    """The cast stays in the emitted SQL: this half changes what META says, never what runs."""

    def test_the_definitions_own_sql_is_unchanged(self):
        definitions = _BOTH_SPELLINGS + """define "Names": Patient.name
define "CastNames": from ("Names" as List<FHIR.HumanName>) Y return Y
"""
        _meta_now, sql = _typed(definitions, ("G", "Bare", "Cast", "CastNames"))
        _meta_before, sql_before = _typed(
            definitions, ("G", "Bare", "Cast", "CastNames"), disable_view=True
        )
        assert sql == sql_before

    def test_the_classification_view_does_not_rewrite_the_definition(self):
        """The view is a COPY for the classifier; the definition keeps the cast.

        This is the durable half of "the cast survives": it holds before AND after
        the lowering half lands, because the view never touches
        ``definition.expression``.
        """
        from fhir4ds.cql.parser import parse_cql
        from fhir4ds.cql.translator.translator import CQLToSQLTranslator

        library = parse_cql(_HEAD + _BOTH_SPELLINGS)
        translator = CQLToSQLTranslator()
        translator.translate_library(library)
        by_name = {statement.name: statement for statement in library.statements if hasattr(statement, "name")}
        body = by_name["Cast"].expression
        view = translator._classification_view(body)

        def cast_source(query):
            inner = query.source.expression
            return inner.source.expression

        assert view is not body, "the classifier must be handed a view, not the definition"
        assert cast_source(body).__class__.__name__ == "BinaryExpression", (
            "the definition's own expression must keep the cast: this half changes "
            "the META, never the AST that is lowered"
        )
        assert str(getattr(cast_source(body), "operator", "")) == "as"
        assert getattr(cast_source(body), "strict", False) is False
        assert cast_source(view).__class__.__name__ == "Identifier", (
            "the view unwraps the cast to the reference it does not change"
        )


# The VALUE-level acceptance for this card lives in the other lane's referee
# (`test_wp34_query_source_list_cast.py`, shipped with their LOWERING half): those cases need both
# halves, and importing a module that is not on dev would make this file uncollectable. The two
# halves are therefore tested where they live — the classification here, the values there — rather
# than one lane shipping a copy of the other lane's uncommitted test.

if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-v"])
