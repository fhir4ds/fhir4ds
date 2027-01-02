"""Choosing an overload for a call whose argument types are statically known.

CQL 1.5 Developer's Guide, "Function Resolution": the least-converting
declared signature is chosen, and equally-converting signatures are an
ambiguous resolution error. :mod:`overload` is the authority for that
comparison; this module is the *call-site policy* on top of it (AMUX-167
Stage 1) and is deliberately conservative:

* the choice is used only when **every** argument's static type is known and
  exactly one candidate is the unique least-converting one — a unique exact
  match (rank 0) or a unique best rank above it;
* in every other case — an argument of unknown type, a tie, no callable
  candidate, a candidate whose parameters cannot be read — the answer is
  ``None``, which leaves the existing by-name resolution exactly as it was.

A conservative no-op is a correct outcome here: a changed answer on an
ambiguous call is not. Calls inside inlined library bodies typically have
arguments of unknown type (a parameter placeholder, a nested navigation the
model cannot type), and those keep today's declaration-order answer.

Only non-fluent calls are resolved here by default. A fluent call (``X.f(y)``)
has a receiver, which the fluent translator resolves from the receiver's
resource type (:meth:`SQLTranslationContext.get_function`). ``fluent=True``
covers the case that resolution cannot: a receiver whose static type names NO
declared receiver (a base type where every overload declares a profile). The
by-name fallback there is the LAST-DECLARED overload, so the arguments are
asked instead — under the same conservative policy.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, List, NamedTuple, Optional, Sequence

from .argument_types import argument_types
from .overload import (
    AMBIGUOUS,
    UNIQUE,
    CqlType,
    TypeModel,
    _is_provable_ambiguity,
    ambiguous_call_error,
    conversion_rank,
    format_type_specifier,
    parse_cql_type,
    resolve_least_converting,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .context import FunctionInfo, SQLTranslationContext


class ResolvedOverload(NamedTuple):
    """A call's chosen overload and the library it was declared in."""

    function: "FunctionInfo"
    library_name: Optional[str]


def declared_parameter_types(function: "FunctionInfo") -> List[Optional[CqlType]]:
    """A function's declared parameter types, ``None`` where unreadable."""
    return [
        parse_cql_type(format_type_specifier(getattr(parameter, "type", None)))
        for parameter in (getattr(function, "parameters", None) or [])
    ]


def _declared_overloads(
    context: "SQLTranslationContext", name: str
) -> tuple:
    """The overloads a call may resolve to, and the library they come from.

    ``Lib.f(...)`` names a function of an included library; an unqualified
    name is the library being translated.
    """
    library_name, _, bare_name = name.rpartition(".")
    if library_name:
        library = (getattr(context, "includes", None) or {}).get(library_name)
        if library is None:
            return [], library_name
        return list(getattr(library, "function_overloads", {}).get(bare_name, [])), library_name
    return list((getattr(context, "_function_overloads", None) or {}).get(name, [])), None


def choose_call_overload(
    context: "SQLTranslationContext",
    name: str,
    arguments: Sequence[Any],
    *,
    fluent: bool = False,
    strict: bool = False,
) -> Optional[ResolvedOverload]:
    """The one overload this call resolves to, or ``None`` to keep today's answer.

    ``arguments`` are the call's argument expressions, whose static types are
    read with :func:`argument_types.argument_types`.

    ``strict`` is for the site that LOWERS a non-fluent call: when every
    argument type is known, every candidate's declared types are readable, and
    the candidates that tie convert equally while declaring types the value
    model can tell apart, the tie is the spec's ambiguous resolution error and
    is raised (CQL Developer's Guide "Function Resolution"). Without
    ``strict`` such a tie answers ``None``. Observing callers (the dependency
    graph, the read-only type map) and fluent calls (whose receiver is not
    ranked, so a tie there says nothing about the whole signature) stay
    non-strict.

    ``fluent`` selects the fluent family (``X.f(y)``): the receiver is not part
    of ``arguments``, so a candidate's parameter list is one longer than the
    argument list and only the parameters AFTER the receiver are ranked. The
    receiver's own type is not consulted — a caller that had a usable receiver
    type would have resolved the call by it already, and a fluent family whose
    receivers differ only ranks a tie here (so the answer stays ``None``).
    """
    overloads, library_name = _declared_overloads(context, name)
    if len(overloads) < 2:
        # Nothing to choose: the by-name lookup already is the only candidate.
        return None
    _extra = 1 if fluent else 0
    candidates = [
        function
        for function in overloads
        if bool(getattr(function, "is_fluent", False)) == fluent
        and getattr(function, "expression", None) is not None
        and len(getattr(function, "parameters", None) or [])
        == len(arguments) + _extra
    ]
    if len(candidates) < 2:
        # Either one candidate is left (nothing to choose) or the call's arity
        # rules them all out (not ours to decide).
        return None

    types = argument_types(context, arguments)
    if any(cql_type is None for cql_type in types):
        # An unknown argument type never excludes a candidate and never
        # favours one (:func:`overload.conversion_rank`), so a tie here is an
        # artefact of what this translator knows, not a property of the call.
        return None

    declared = [declared_parameter_types(function)[_extra:] for function in candidates]
    if any(
        declared_type is None
        for parameter_types in declared
        for declared_type in parameter_types
    ):
        return None

    model = TypeModel(context)
    ranks = [
        [conversion_rank(model, argument, parameter) for argument, parameter in zip(types, parameter_types)]
        for parameter_types in declared
    ]
    selection = resolve_least_converting(ranks)
    if selection.outcome == AMBIGUOUS and strict and _is_provable_ambiguity(declared, types, selection.tied):
        raise ambiguous_call_error(name, declared, types, selection.tied)
    if selection.outcome != UNIQUE:
        return None
    return ResolvedOverload(candidates[selection.index], library_name)
