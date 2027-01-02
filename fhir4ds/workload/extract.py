"""CQL sources -> WorkloadContract. Pure (plan §5.3, invariant INV-1).

No DuckDB import, no connection, no I/O of its own: the caller supplies the
main CQL text and a ``library_loader(alias, version) -> source text``
callable. ``parse_cql``, ``ProfileRegistry`` and ``FHIRSchemaRegistry`` are
used read-only (invariant INV-6); the translator's SQL layer is not imported.
"""

from __future__ import annotations

import dataclasses
import typing as _t
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple

from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.parser.ast_nodes import ASTNode
from fhir4ds.cql.translator.fhir_schema import FHIRSchemaRegistry
from fhir4ds.cql.translator.profile_registry import (
    ProfileRegistry,
    get_default_profile_registry,
)
from fhir4ds.cql.translator.retrieve_config import TERMINOLOGY_PROPERTY_DEFAULTS

from .contract import (
    DECIMAL_TEXT,
    SCHEMA_VERSION,
    CoverageGap,
    CoverageSummary,
    Dependency,
    GapReason,
    LibraryInfo,
    PredicateInfo,
    PredicateValue,
    ProfileInfo,
    Requirement,
    RequirementKind,
    RequirementStatus,
    Scalar,
    SourceRef,
    TerminologyInfo,
    TerminologyKind,
    WorkloadContract,
    WorkloadInfo,
    gap_id,
    predicate_is_evaluable,
    requirement_id,
)

__all__ = [
    "ConservationError",
    "LibraryLoader",
    "LibraryNotFound",
    "extract_workload",
    "iter_nodes",
]

#: ``(alias, declared version) -> CQL text``; ``None`` or ``LookupError`` means missing.
LibraryLoader = _t.Callable[[str, "str | None"], "str | None"]

DEFAULT_MAX_CALL_DEPTH = 8

#: ``Retrieve`` comparators that filter an element by a value set or a code.
_RETRIEVE_COMPARATORS = frozenset({"in", "~in", "=", "~", "contains", "~contains"})

#: Node classes the conservation check (INV-2) counts.
COUNTED_CLASSES = ("Retrieve", "BinaryExpression", "MethodInvocation", "FunctionRef")

#: Account entry for a counted node whose every operand is a definition
#: reference that itself needs no data (e.g. ``Coalesce("CONSTANT", 5)``).
NO_DATA_DEPENDENCY = "no-data-dependency"

#: CQL 1.5 §8.2/§8.3: in Patient context the age operators are computed
#: from the patient's birth date, which FHIR holds in ``Patient.birthDate``
#: (the one FHIR element name the CQL standard itself names).
_AGE_FUNCTIONS = frozenset({
    "AgeInYears", "AgeInMonths", "AgeInWeeks", "AgeInDays", "AgeInHours", "AgeInMinutes",
    "AgeInSeconds", "AgeInYearsAt", "AgeInMonthsAt", "AgeInWeeksAt", "AgeInDaysAt",
    "AgeInHoursAt", "AgeInMinutesAt", "AgeInSecondsAt",
})
_PATIENT_BIRTH_DATE = "birthDate"

#: operators that only combine their operands' values
_BOOLEAN_OPERATORS = frozenset({"and", "or", "xor", "implies"})
_ARITHMETIC_OPERATORS = frozenset({"+", "-", "*", "/", "^", "div", "mod", "&"})
_LIST_OPERATORS = frozenset({"union", "intersect", "except", "|"})
_TEMPORAL_OPERATORS = frozenset({
    "before", "after", "on or before", "on or after", "same or before", "same or after",
    "same as", "during", "included in", "includes", "properly included in",
    "properly includes", "overlaps", "overlaps before", "overlaps after", "meets",
    "meets before", "meets after", "starts", "starts before", "starts after", "ends",
    "ends before", "ends after",
})
#: first path segment -> predicate kind, for comparison operators.
_PREDICATE_KIND_BY_ELEMENT = {
    "status": "status", "verificationStatus": "status", "clinicalStatus": "status",
    "class": "category", "type": "category", "category": "category", "intent": "intent",
    "dischargeDisposition": "category",
}

def _predicate_kind(element_path: str) -> str:
    """``status`` / ``category`` / ``intent`` from the first path segment, else
    from the last (``hospitalization.dischargeDisposition``), else ``comparison``."""
    segments = element_path.split(".")
    return _PREDICATE_KIND_BY_ELEMENT.get(segments[0]) or _PREDICATE_KIND_BY_ELEMENT.get(segments[-1], "comparison")
_REFERENCE_METHODS = frozenset({"resolve", "references", "getReference"})
#: CQL 1.5 operators and FHIRPath-named methods the parser delivers as calls.
#: They are structure to walk through, not user functions to inline.
_BUILTIN_FUNCTIONS = frozenset({
    "Exists", "First", "Last", "Count", "Sum", "Min", "Max", "Avg", "Median", "Mode",
    "StdDev", "PopulationStdDev", "GeometricMean", "Product", "Spread", "Distinct",
    "Flatten", "IndexOf", "SingletonFrom", "All", "Any", "IsDistinct", "Not", "IsNull",
    "IsNotNull", "IsTrue", "IsFalse", "Coalesce",
    "ToBoolean", "ToInteger", "ToDecimal", "ToString", "ToDate", "ToDateTime", "ToTime",
    "ToQuantity", "ToRatio", "ToConcept", "ToLong", "ToCodes", "ToCode",
    "ConvertsToBoolean", "ConvertsToInteger", "ConvertsToDecimal", "ConvertsToString",
    "ConvertsToDate", "ConvertsToDateTime", "ConvertsToTime", "ConvertsToQuantity",
    "ConvertsToRatio", "ConvertsToLong", "CanConvertQuantity", "ConvertQuantity",
    "AgeInYears", "AgeInMonths", "AgeInWeeks", "AgeInDays", "AgeInHours", "AgeInMinutes",
    "AgeInSeconds", "AgeInYearsAt", "AgeInMonthsAt", "AgeInWeeksAt", "AgeInDaysAt",
    "AgeInHoursAt", "AgeInMinutesAt", "AgeInSecondsAt", "CalculateAgeInYears",
    "CalculateAgeInMonths", "CalculateAgeInWeeks", "CalculateAgeInDays",
    "CalculateAgeInHours", "CalculateAgeInMinutes", "CalculateAgeInSeconds",
    "CalculateAgeInYearsAt", "CalculateAgeInMonthsAt", "CalculateAgeInWeeksAt",
    "CalculateAgeInDaysAt", "CalculateAgeInHoursAt", "CalculateAgeInMinutesAt",
    "CalculateAgeInSecondsAt", "Now", "Today", "TimeOfDay", "DateTime", "Date", "Time",
    "Interval", "Start", "End", "Width", "Size", "Collapse", "Expand", "Predecessor",
    "Successor", "Children", "Descendants", "Message", "Length", "Upper", "Lower",
    "PositionOf", "LastPositionOf", "Substring", "Concatenate", "Combine", "Split",
    "SplitOnMatches", "StartsWith", "EndsWith", "Matches", "ReplaceMatches", "Replace",
    "Trim", "Abs", "Ceiling", "Floor", "Round", "Truncate", "Ln", "Exp", "Log", "Power",
    "Sqrt", "HighBoundary", "LowBoundary", "Mod", "TruncatedDivide",
    "not", "exists", "empty", "first", "last", "count", "distinct", "singleton",
    "trace", "toString", "toInteger", "toDecimal", "toBoolean", "toDate", "toDateTime",
    "toTime", "toQuantity",
    # date / time component extraction the parser delivers as a call
    "date", "time", "datetime", "year", "month", "day", "hour", "minute", "second",
    "millisecond", "timezoneOffset", "dateComponent",
})
#: Node classes that only group their children (or are plain values).
_TRANSPARENT_CLASSES = frozenset({
    "Query", "QuerySource", "WhereClause", "ReturnClause", "LetClause", "SortClause",
    "SortByItem", "AggregateClause", "ExistsExpression", "UnaryExpression",
    "FirstExpression", "LastExpression", "AnyExpression", "AllExpression",
    "SingletonExpression", "DistinctExpression", "IndexerExpression", "SkipExpression",
    "TakeExpression", "ListExpression", "DurationBetween", "DifferenceBetween",
    "DateComponent", "Interval", "AliasRef", "QualifiedIdentifier",
    "Literal", "Quantity", "CodeSelector", "DateTimeLiteral", "TimeLiteral",
    "NamedTypeSpecifier", "TupleElement", "CaseItem",
})

#: an alias bound to something that is a value, not a resource (a list
#: literal, a function result): its properties are not FHIR element paths.
_VALUE = "value"
_Env = dict[str, "_Binding | str | None"]

#: A parsed CQL node or library. ``ast_nodes`` types each dataclass's fields,
#: but the tree is walked by class name, so field access is necessarily
#: dynamic. This alias is the package's one deliberate ``Any``; every use is
#: a parameter that holds a node of the parser's AST.
CqlNode = _t.Any


class LibraryNotFound(LookupError):
    """Raised by a ``library_loader`` for an include it does not hold.

    The extractor treats it (and ``FileNotFoundError``) as "include not found".
    Any other exception from a loader is a failure of the loader and is
    reported, not mistaken for a missing library.
    """


class ConservationError(RuntimeError):
    """Raised when the conservation check (INV-2) fails."""


# ---------------------------------------------------------------------------
# Walk-time values
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Resource:
    """A retrieve's type as the profile registry resolves it."""

    type_name: str
    base_type: str | None
    model: str | None
    profile: ProfileInfo | None

    @property
    def resolved(self) -> bool:
        return self.base_type is not None


@dataclass(frozen=True)
class _Binding:
    """What a query alias, a let alias or a function parameter stands for."""

    resources: tuple[_Resource, ...]
    #: the element path the alias was reached through (``X.a.b Y``)
    prefix: tuple[str, ...] = ()
    #: other paths the alias may stand for (``Coalesce(a.x, a.y) Z``)
    alternatives: tuple[tuple[str, ...], ...] = ()

    def prefixes(self) -> tuple[tuple[str, ...], ...]:
        return (self.prefix,) + self.alternatives


class _TermRef(NamedTuple):
    """A terminology reference and the library that declares it (§2.5)."""

    name: str
    #: the declaring library; ``None`` when the qualifier names an include that did not load
    library: str | None
    alias: str | None


#: an alias the current library does not declare (not a library reference)
_UNDECLARED_ALIAS = object()


@dataclass
class _Loc:
    """The statement a visited node belongs to."""

    library: str
    statement: str


@dataclass
class _WalkContext:
    """State carried through one top-level definition's walk."""

    library: str
    root: Dependency
    loc: _Loc
    depth: int
    #: definitions referenced below the nearest boolean operator or built-in call
    collector: list[tuple[str, str]] | None = None
    #: ``(alias, sink)`` set by a ``with`` / ``without`` clause to receive the
    #: element paths that the condition roots at the primary alias
    #: ``(alias, sink)``; ``sink(element_path, is_reference)`` receives the
    #: element paths that the condition roots at the primary alias
    reference_sink: tuple[str, _t.Callable[[str, bool], None]] | None = None
    #: inside a ``not``: the comparison below is recorded with its operator
    #: under ``not``, which the assessment does not evaluate (PR119-R04)
    negated: bool = False


@dataclass
class _Lib:
    library: CqlNode
    aliases: dict[str, str | None]


@dataclass
class _Accumulated:
    """A requirement while dependencies from several roots accumulate."""

    requirement: Requirement
    dependencies: set[tuple[str, str, tuple[str, ...]]]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _class_name(node: ASTNode) -> str:
    return type(node).__name__


def iter_children(node: CqlNode, path: str) -> list[tuple[CqlNode, str]]:
    """Every AST child of ``node`` with its structural path.

    The ONE place structural paths are built: the walker and the conservation
    recount both go through it, so their paths cannot diverge.
    """
    out: list[tuple[ASTNode, str]] = []
    for f in dataclasses.fields(node):
        value = getattr(node, f.name)
        if isinstance(value, ASTNode):
            out.append((value, f"{path}.{f.name}"))
        elif isinstance(value, (list, tuple)):
            for i, item in enumerate(value):
                if isinstance(item, ASTNode):
                    out.append((item, f"{path}.{f.name}[{i}]"))
    return out


def _iter_subtree(node: CqlNode, path: str) -> _t.Iterator[tuple[CqlNode, str]]:
    yield node, path
    for child, child_path in iter_children(node, path):
        yield from _iter_subtree(child, child_path)


def iter_nodes(root: CqlNode) -> _t.Iterator[ASTNode]:
    """Every AST node at and under ``root``, the node itself first.

    The public shape of ``_iter_subtree`` for callers outside the extractor."""
    for node, _path in _iter_subtree(root, "root"):
        yield node


def _is_chain(node: CqlNode) -> bool:
    return _class_name(node) == "Property"


def _chain_parts(node: CqlNode, path: str) -> tuple[list[str], CqlNode, str]:
    """``(segments outermost first, root expression, root structural path)``."""
    segments = [node.path]
    root: CqlNode = node.source
    root_path = f"{path}.source"
    while _class_name(root) == "Property":
        segments.append(root.path)
        root_path = f"{root_path}.source"
        root = root.source
    segments.reverse()
    return segments, root, root_path


def _split_function_name(name: str) -> tuple[str | None, str]:
    """``Alias."fn"`` -> (alias, fn); ``fn`` -> (None, fn)."""
    if "." in name:
        alias, _, rest = name.partition(".")
        return alias, rest.strip('"')
    return None, name.strip('"')


def _capitalize_type(type_name: str) -> str:
    """``value[x]`` spelling: the type's last name segment, capitalised."""
    last = type_name.rsplit(".", 1)[-1]
    return last[:1].upper() + last[1:]


def _declared_types(type_specifier: CqlNode) -> list[str]:
    """Local names in a parameter's declared type: ``List<T>``, ``Interval<T>``,
    ``Choice<A, B>`` and named types all contribute their element names."""
    if type_specifier is None:
        return []
    cname = _class_name(type_specifier)
    if cname == "NamedTypeSpecifier":
        return [type_specifier.name.rsplit(".", 1)[-1]]
    inner = getattr(type_specifier, "element_type", None) or getattr(type_specifier, "point_type", None)
    out = _declared_types(inner) if inner is not None else []
    for choice in getattr(type_specifier, "choices", None) or []:
        out.extend(_declared_types(choice))
    return out


#: ``(chain node, its structural path, narrowing type, wrappers)`` or None
_Head: _t.TypeAlias = "tuple[CqlNode, str, str | None, list[tuple[CqlNode, str]]] | None"


def _path_head(node: CqlNode, path: str) -> _Head:
    """The property chain a comparison operand talks about, if any.

    ``start of E.period``, ``E.period.toInterval()``, ``E.performed as
    FHIR.dateTime`` and ``day of X`` all name the path inside them. Returns
    ``(chain node, its path, narrowing type, wrappers on the way down)``.
    """
    cname = _class_name(node)
    inner: _Head
    if _is_chain(node):
        return node, path, None, []
    if cname == "UnaryExpression" and node.operator in ("start of", "end of"):
        inner = _path_head(node.operand, f"{path}.operand")
    elif (cname == "MethodInvocation" and _is_chain(node.source)
          and node.method not in _REFERENCE_METHODS):  # reference methods are visited themselves
        inner = (node.source, f"{path}.source", None, [])
    elif cname == "BinaryExpression" and node.operator == "precision of":
        inner = _path_head(node.right, f"{path}.right")
    elif (cname == "BinaryExpression" and node.operator == "as" and _is_chain(node.left)
          and _class_name(node.right) == "NamedTypeSpecifier"):
        inner = (node.left, f"{path}.left", node.right.name.rsplit(".", 1)[-1], [])
    elif (cname == "FunctionRef" and node.name.strip('"') in ("ToInterval", "Start", "End")
          and node.arguments and _is_chain(node.arguments[0])):
        inner = (node.arguments[0], f"{path}.arguments[0]", None, [])
    else:
        return None
    if inner is None:
        return None
    return (inner[0], inner[1], inner[2], [(node, path)] + inner[3])


def _decimal_scalar(text: str) -> Scalar:
    """A decimal literal as text; a form outside ``-?d+(.d+)?`` has no typed value."""
    return Scalar("decimal", text) if DECIMAL_TEXT.fullmatch(text) else Scalar("null", None)



def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# ---------------------------------------------------------------------------
# Extractor
# ---------------------------------------------------------------------------
class _Extractor:
    def __init__(
        self,
        source: str,
        library_loader: LibraryLoader,
        *,
        workload_id: str,
        workload_version: str,
        canonical: str | None,
        kind: str,
        library_path: str | None,
        populations: _t.Mapping[str, str],
        profile_registry: ProfileRegistry,
        schema_registry: FHIRSchemaRegistry,
        max_call_depth: int,
        code_paths: _t.Mapping[str | None, str] | None = None,
    ) -> None:
        self._source = source
        self._loader = library_loader
        self._workload_id = workload_id
        self._workload_version = workload_version
        self._canonical = canonical
        self._kind = kind
        self._library_path = library_path
        self._populations = dict(populations)  # label -> definition name(s)
        self._profiles = profile_registry
        self._schema = schema_registry
        self._max_depth = max_call_depth
        self._code_paths: dict[str | None, str] = dict(
            code_paths if code_paths is not None else TERMINOLOGY_PROPERTY_DEFAULTS
        )
        self._main_name = ""
        self._libs: dict[str, _Lib] = {}
        self._definitions: dict[tuple[str, str], CqlNode] = {}
        self._functions: dict[tuple[str, str], list[CqlNode]] = {}
        self._statement_order: dict[tuple[str, str], int] = {}
        self._reachable: set[tuple[str, str]] = set()
        #: function bodies the walk entered (overloads are distinct objects)
        self._walked_functions: list[CqlNode] = []
        self._missing_includes: dict[tuple[str, str], set[str]] = {}
        #: ``(including library, alias) -> declared version`` of an include whose
        #: loaded text declares another version (walked all the same: that is
        #: the text the engine evaluates)
        self._other_declared: dict[tuple[str, str], str] = {}
        self._accounted: dict[str, list[str | None]] = {}
        self._pending: dict[str, list[tuple[str, str]]] = {}
        self._requirements: dict[str, _Accumulated] = {}
        self._gaps: dict[str, CoverageGap] = {}
        self._def_refs: list[tuple[tuple[str, str], tuple[str, str]]] = []
        self._root_ids: dict[tuple[str, str], list[str]] = {}
        self._fn_library_cache: dict[int, str] = {}
        self._recounted: dict[str, str] = {}
        #: ids produced by the definition being walked (requirements and gaps)
        self._current: list[str] | None = None

    # -- top level -----------------------------------------------------------
    def run(self) -> WorkloadContract:
        self._load_libraries()
        self._index_statements()
        self._compute_reachability()
        for key in self._ordered_reachable():
            self._walk_definition(key)
        self._resolve_pending()
        self._check_conservation()
        return self._build()

    # -- loading -------------------------------------------------------------
    def _load_libraries(self) -> None:
        main = parse_cql(self._source)
        self._main_name = main.identifier
        self._libs[main.identifier] = _Lib(main, self._alias_map(main))
        queue = [main.identifier]
        while queue:
            name = queue.pop(0)
            for alias in sorted(self._libs[name].aliases):
                target = self._libs[name].aliases[alias]
                if target is None or target in self._libs:
                    continue
                declared = self._declared_version(name, alias)
                text = self._loader(target, declared)
                if text is None:
                    self._libs[name].aliases[alias] = None
                    continue
                lib = parse_cql(text)
                if lib.identifier != target:
                    # the loader was asked for one library and returned another
                    raise ValueError(
                        f"include {target!r} (alias {alias!r} of library {name!r}) resolved to a "
                        f"library named {lib.identifier!r}"
                    )
                if declared is not None and str(lib.version) != declared:
                    self._other_declared[(name, alias)] = declared
                self._libs[lib.identifier] = _Lib(lib, self._alias_map(lib))
                queue.append(lib.identifier)

    def _alias_map(self, library: CqlNode) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for inc in library.includes:
            out[inc.alias or inc.path] = inc.path if inc.path else None
        return out

    def _declared_version(self, lib_name: str, alias: str) -> str | None:
        for inc in self._libs[lib_name].library.includes:
            if (inc.alias or inc.path) == alias:
                return str(inc.version) if inc.version is not None else None
        return None

    def _index_statements(self) -> None:
        for name, loaded in self._libs.items():
            for index, stmt in enumerate(loaded.library.statements):
                key = (name, stmt.name)
                self._statement_order[key] = index
                if _class_name(stmt) == "FunctionDefinition":
                    self._functions.setdefault(key, []).append(stmt)
                else:
                    self._definitions[key] = stmt

    # -- reachability --------------------------------------------------------
    def _compute_reachability(self) -> None:
        """Definitions reachable from the main library's definitions (plan §5.3 step 4)."""
        main = self._libs[self._main_name].library
        work: list[tuple[str, str]] = [
            (self._main_name, s.name) for s in main.statements
            if _class_name(s) != "FunctionDefinition"
        ]
        seen: set[tuple[str, str]] = set()
        while work:
            key = work.pop()
            if key in seen:
                continue
            seen.add(key)
            work.extend(self._references_of(key))
        self._reachable = {k for k in seen if k in self._definitions}

    def _references_of(self, key: tuple[str, str]) -> list[tuple[str, str]]:
        """Definitions, functions and missing includes a statement mentions (generic scan)."""
        lib_name, _ = key
        loaded = self._libs[lib_name]
        stmt = self._statement(key)
        targets: list[tuple[str, str]] = []
        if stmt is None or getattr(stmt, "expression", None) is None:
            return targets
        for node, _path in _iter_subtree(stmt.expression, "expression"):
            cname = _class_name(node)
            if cname == "Identifier":
                if key != (lib_name, node.name) and (
                    (lib_name, node.name) in self._definitions
                    or (lib_name, node.name) in self._functions
                ):
                    targets.append((lib_name, node.name))
                elif node.name in loaded.aliases and loaded.aliases[node.name] is None:
                    self._missing_includes.setdefault(key, set()).add(node.name)
            elif cname == "Property" and _class_name(node.source) == "Identifier":
                self._qualified_reference(key, node.source.name, node.path, targets)
            elif cname == "FunctionRef":
                alias, fn = _split_function_name(node.name)
                if alias is not None:
                    self._qualified_reference(key, alias, fn, targets)
                elif key != (lib_name, fn) and (lib_name, fn) in self._functions:
                    targets.append((lib_name, fn))
            elif cname == "MethodInvocation" and _class_name(node.source) == "Identifier":
                self._qualified_reference(key, node.source.name, node.method, targets)
        return targets

    def _qualified_reference(
        self, key: tuple[str, str], alias: str, name: str, targets: list[tuple[str, str]],
    ) -> None:
        loaded = self._libs[key[0]]
        if alias not in loaded.aliases:
            return
        target_lib = loaded.aliases[alias]
        if target_lib is None:
            self._missing_includes.setdefault(key, set()).add(alias)
        elif (target_lib, name) in self._definitions or (target_lib, name) in self._functions:
            targets.append((target_lib, name))

    def _statement(self, key: tuple[str, str]) -> CqlNode:
        if key in self._definitions:
            return self._definitions[key]
        return self._functions[key][0] if key in self._functions else None

    def _library_order(self) -> list[str]:
        return list(self._libs)  # main first, then includes in load order

    def _ordered_reachable(self) -> list[tuple[str, str]]:
        order = self._library_order()
        return sorted(self._reachable, key=lambda k: (order.index(k[0]), self._statement_order[k]))

    # -- profile and schema lookups -----------------------------------------
    def _is_resource(self, type_name: str) -> bool:
        if type_name not in self._schema.resources:
            self._schema.load_resource(type_name)
        return type_name in self._schema.resources

    def _resolve_resource(self, type_name: str, model: str | None) -> _Resource:
        """Resolve a retrieve type through the profile registry (plan §5.3 step 3).

        Never fails: an unresolvable type comes back with ``resolved`` False.
        """
        if model in ("FHIR", "System"):
            model = None
        if model is not None:
            hit = self._profiles.resolve_qualified_profile(model, type_name)
            if hit is not None:
                return self._profiled(type_name, model, hit)
        else:
            hit = self._profiles.resolve_named_profile(type_name)
            if hit is not None:
                return self._profiled(type_name, self._profile_model(type_name), hit)
        # not a named profile: the base FHIR type when the schema registry knows it
        base = type_name if self._is_resource(type_name) else None
        return _Resource(type_name, base, model, None)

    def _profiled(self, name: str, model: str | None, hit: tuple[str, str | None]) -> _Resource:
        base_type, url = hit
        info = ProfileInfo(
            name=name, model=model, url=url, base_type=base_type,
            meta_profile_filter=bool(url and self._profiles.needs_profile_filter(base_type, url)),
        )
        return _Resource(name, base_type, model, info)

    def _profile_model(self, name: str) -> str | None:
        for model in self._declared_models():
            if self._profiles.resolve_qualified_profile(model, name) is not None:
                return model
        return None

    def _declared_models(self) -> list[str]:
        names = {
            using.model
            for loaded in self._libs.values()
            for using in loaded.library.using
            if using.model
        }
        return sorted(names)

    def _schema_paths(
        self, resource_type: str, segments: list[str], narrow: tuple[int, str] | None,
    ) -> tuple[list[tuple[str, bool]], list[str]]:
        """Concrete element paths for ``segments`` below ``resource_type``.

        Returns ``(path, verified)`` pairs plus the unknown elements. A choice
        element expands to one path per choice type (``get_choice_types``).
        ``verified`` is False when the path runs past what the registry can
        answer (inside a datatype): a partial requirement, not a gap.
        """
        if not self._is_resource(resource_type):
            return [(".".join(segments), False)], []
        # a state is (segments so far, type of its last segment, still verifiable)
        states: list[tuple[list[str], str | None, bool]] = [([], resource_type, True)]
        unknown: list[str] = []
        for i, seg in enumerate(segments):
            nxt: list[tuple[list[str], str | None, bool]] = []
            for path, current, verified in states:
                if current is None or not self._is_resource(current):
                    # inside a datatype: the registry holds no elements for it
                    is_accessor = (
                        seg == "value" and current is not None
                        and current[:1].islower() and i == len(segments) - 1
                    )
                    if is_accessor:  # the FHIRHelpers accessor on a primitive: dropped
                        nxt.append((path, current, verified))
                    else:
                        nxt.append((path + [seg], None, False))
                    continue
                types: list[str] | None = None
                if narrow is not None and narrow[0] == i:
                    types = [narrow[1]]
                elif (
                    self._schema.is_choice_element(current, seg)
                    and self._schema.get_element_type(current, seg) is None
                ):
                    types = list(self._schema.get_choice_types(current, seg))
                if types is not None:
                    if not types:
                        unknown.append(f"{resource_type}.{'.'.join(path + [seg])}")
                        continue
                    for t in types:
                        nxt.append((path + [seg + _capitalize_type(t)], t, verified))
                    continue
                element_type = self._schema.get_element_type(current, seg)
                if element_type is None:
                    unknown.append(f"{resource_type}.{'.'.join(path + [seg])}")
                    continue
                nxt.append((path + [seg], element_type, verified))
            if not nxt:
                return [], unknown
            states = nxt
        return [(".".join(p), v) for p, _c, v in states], unknown

    # -- accounting ----------------------------------------------------------
    def _key(self, loc: _Loc, path: str) -> str:
        return f"{loc.library}|{loc.statement}|{path}"

    def _account(self, loc: _Loc, path: str, ids: Sequence[str | None]) -> None:
        bucket = self._accounted.setdefault(self._key(loc, path), [])
        for i in ids:
            if i is not None and i not in bucket:
                bucket.append(i)

    def _composite(self, ctx: _WalkContext, path: str, ids: list[str], refs: list[tuple[str, str]]) -> None:
        """Account a counted node that only combines its operands.

        It maps to what its operands produced; when they produced nothing but
        definition references, the references' own requirements are resolved
        after every definition has been walked (``_resolve_pending``).
        """
        if ids:
            self._account(ctx.loc, path, ids)
        elif refs:
            self._account(ctx.loc, path, [None])
            self._pending.setdefault(self._key(ctx.loc, path), []).extend(refs)
        else:
            self._account(ctx.loc, path, [NO_DATA_DEPENDENCY])

    # -- requirements and gaps ----------------------------------------------
    def _requirement(
        self, kind: RequirementKind, ctx: _WalkContext, path: str,
        *,
        resource_type: str | None = None,
        profile: ProfileInfo | None = None,
        terminology: TerminologyInfo | None = None,
        element_path: str | None = None,
        predicate: PredicateInfo | None = None,
        status: RequirementStatus = RequirementStatus.SUPPORTED,
    ) -> str:
        req = Requirement(
            id="", kind=kind, resource_type=resource_type, profile=profile,
            terminology=terminology, element_path=element_path, predicate=predicate,
            dependency=(), source=SourceRef(ctx.loc.library, ctx.loc.statement, path),
            status=status,
        )
        # content address over WHAT is required (``identity``), never where or why
        rid = requirement_id(self._workload_id, self._workload_version, req.identity())
        dep = (ctx.root.library, ctx.root.definition, ctx.root.via)
        existing = self._requirements.get(rid)
        if existing is None:
            self._requirements[rid] = _Accumulated(dataclasses.replace(req, id=rid), {dep})
        else:
            existing.dependencies.add(dep)
            if status is RequirementStatus.PARTIAL:
                object.__setattr__(existing.requirement, "status", RequirementStatus.PARTIAL)
        self._account(ctx.loc, path, [rid])
        if self._current is not None and rid not in self._current:
            self._current.append(rid)
        return rid

    def _gap(self, ctx: _WalkContext, path: str, expression_kind: str, reason: GapReason) -> str:
        root = ctx.root
        in_function = ctx.loc.statement != root.definition or ctx.loc.library != root.library
        gid = gap_id(
            WorkloadInfo(self._workload_id, self._workload_version, self._canonical,
                         self._kind, self._main_name),
            (ctx.loc.library, ctx.loc.statement, path, expression_kind, reason.value),
        )
        self._gaps.setdefault(gid, CoverageGap(
            id=gid, library=root.library, definition=root.definition, population=None,
            path=f"{ctx.loc.statement}:{path}" if in_function else path,
            expression_kind=expression_kind, reason=reason,
            dependency=(Dependency(root.library, root.definition, None, root.via),),
        ))
        self._account(ctx.loc, path, [gid])
        if self._current is not None and gid not in self._current:
            self._current.append(gid)
        return gid

    # -- definitions ---------------------------------------------------------
    def _walk_definition(self, key: tuple[str, str]) -> None:
        ctx = _WalkContext(
            library=key[0], root=Dependency(key[0], key[1], None, ()),
            loc=_Loc(key[0], key[1]), depth=0,
        )
        self._current = []
        self._root_ids[key] = self._current
        self._emit_context(ctx)
        self._visit(self._definitions[key].expression, "expression", {}, ctx)
        self._current = None

    def _emit_context(self, ctx: _WalkContext) -> None:
        context = self._libs[ctx.library].library.context
        if context is None or not context.name:
            return
        resource_type = context.name if self._is_resource(context.name) else None
        self._requirement(RequirementKind.CONTEXT, ctx, "", resource_type=resource_type)

    # -- the walker ----------------------------------------------------------
    def _visit(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        cname = _class_name(node)
        handler = getattr(self, f"_visit_{cname}", None)
        if handler is not None:
            return _t.cast(list[str], handler(node, path, env, ctx))
        if cname in _TRANSPARENT_CLASSES:
            return self._descend(node, path, env, ctx)
        ids = self._descend(node, path, env, ctx)
        return _union(ids, [self._gap(ctx, path, cname, GapReason.UNSUPPORTED_EXPRESSION)])

    def _descend(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        ids: list[str] = []
        for child, child_path in iter_children(node, path):
            _union(ids, self._visit(child, child_path, env, ctx))
        return ids

    def _collect(
        self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext,
    ) -> tuple[list[str], list[tuple[str, str]]]:
        """Visit ``node`` and report the definitions referenced below it."""
        refs: list[tuple[str, str]] = []
        saved = ctx.collector
        ctx.collector = refs
        try:
            ids = self._visit(node, path, env, ctx)
        finally:
            ctx.collector = saved
            if saved is not None:
                saved.extend(refs)
        return ids, refs

    def _visit_Identifier(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        """A definition reference records the edge the dependency paths follow."""
        target = (ctx.library, node.name)
        if target in self._definitions and target != (ctx.root.library, ctx.root.definition):
            self._def_refs.append(((ctx.root.library, ctx.root.definition), target))
            if ctx.collector is not None:
                self._collector_add(ctx.collector, target)
        return []

    def _collector_add(self, collector: list[tuple[str, str]], target: tuple[str, str]) -> None:
        if target not in collector:
            collector.append(target)

    # property chains
    def _visit_Property(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        # only the top of a chain is ever visited: the chain is resolved whole
        return self._chain(node, path, env, ctx, None, None)[0]

    def _chain(
        self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext,
        narrow_type: str | None, narrow_index: int | None,
    ) -> tuple[list[str], bool]:
        """Requirements for a property chain; the bool says whether its root is a resource."""
        segments, root, root_path = _chain_parts(node, path)
        if _class_name(root) == "BinaryExpression" and root.operator == "as" and _is_chain(root.left):
            # ``(path as <type>).tail``: the cast narrows the last inner segment
            cast_type = str(root.right.name).rsplit(".", 1)[-1]
            casted = self._cast(root, root_path, env, ctx)
            inner_segments, inner_root, _inner_root_path = _chain_parts(root.left, f"{root_path}.left")
            binding, _kind = self._root_binding(inner_root, env, ctx)
            if binding is None:
                return _union(casted, [self._gap(ctx, path, "property over a cast value",
                                                 GapReason.UNSUPPORTED_EXPRESSION)]), False
            ids = self._elements_for(
                binding, list(inner_segments) + list(segments), path, env, ctx,
                cast_type if inner_segments else None,
                len(inner_segments) - 1 if inner_segments else None,
            )
            return _union(casted, ids), True
        binding, kind = self._root_binding(root, env, ctx)
        if binding is not None:
            ids = self._elements_for(binding, segments, path, env, ctx, narrow_type, narrow_index)
            if (
                ctx.reference_sink is not None
                and getattr(root, "name", None) == ctx.reference_sink[0]
            ):
                for rid in ids:
                    entry = self._requirements.get(rid)
                    if entry is not None and entry.requirement.element_path:
                        is_reference = entry.requirement.kind is RequirementKind.REFERENCE
                        ctx.reference_sink[1](entry.requirement.element_path, is_reference)
            return ids, True
        if kind == "unbound":  # a parameter whose argument and declared type say nothing
            return [self._gap(ctx, path, f"property over unbound '{root.name}'",
                              GapReason.ARGUMENT_UNBOUND)], False
        if kind == "value":  # navigation inside a typed value (Period, Quantity, ...): no element path
            return [], False
        if kind == "qualified":
            return self._qualified(ctx, root.name, segments[0], path), False
        if _class_name(root) != "Identifier":
            # the root is an expression that still names an element path
            # (``(convert R.x to days).value``)
            binding = self._binding_of_source(root, env, ctx)
            if binding is not None and binding.prefixes() != ((),):
                ids = self._elements_for(binding, segments, path, env, ctx, None, None)
                if _class_name(root) in COUNTED_CLASSES:  # e.g. the ``convert`` under the path
                    self._account(ctx.loc, root_path, ids or [NO_DATA_DEPENDENCY])
                return ids, True
        # the root is not a resource (a value, a definition, a call result):
        # its own requirements are still collected, the path itself is a gap
        root_ids = self._visit(root, root_path, env, ctx)
        return _union(root_ids, [self._gap(ctx, path, f"property over {self._text(root)}",
                                           GapReason.UNSUPPORTED_EXPRESSION)]), False

    def _include_gap(self, ctx: _WalkContext, path: str, alias: str) -> str:
        """The gap for a reference into an include that did not load."""
        return self._gap(ctx, path, f"include '{alias}'", GapReason.INCLUDE_MISSING)

    def _qualified(self, ctx: _WalkContext, alias: str, name: str, path: str) -> list[str]:
        """``Alias."name"``: a reference into an included library."""
        target = self._libs[ctx.library].aliases[alias]
        if target is None:
            return [self._include_gap(ctx, path, alias)]
        if (target, name) in self._definitions:
            self._def_refs.append(((ctx.root.library, ctx.root.definition), (target, name)))
            if ctx.collector is not None:
                self._collector_add(ctx.collector, (target, name))
        return []

    def _root_binding(self, root: CqlNode, env: _Env, ctx: _WalkContext) -> tuple[_Binding | None, str]:
        if _class_name(root) != "Identifier":
            return None, "expression"
        name = root.name
        if name in env:
            bound = env[name]
            if isinstance(bound, _Binding):
                return bound, "binding"
            return None, "value" if bound == _VALUE else "unbound"
        context = self._libs[ctx.library].library.context
        if context is not None and context.name == name:
            return self._context_binding(ctx), "binding"
        if name in self._libs[ctx.library].aliases:
            return None, "qualified"
        if (ctx.library, name) in self._definitions:
            return None, "definition"
        return None, "unknown"

    def _context_binding(self, ctx: _WalkContext) -> _Binding:
        name = self._libs[ctx.library].library.context.name
        resource = self._resolve_resource(name, None)
        if not resource.resolved:
            self._gap(ctx, "", f"context '{name}'", GapReason.UNKNOWN_PROFILE)
        return _Binding((resource,) if resource.resolved else (), ())

    def _elements_for(
        self, binding: _Binding, segments: list[str], path: str, env: _Env, ctx: _WalkContext,
        narrow_type: str | None, narrow_index: int | None,
    ) -> list[str]:
        if not segments:
            return []
        ids: list[str] = []
        if not binding.resources:
            return [self._gap(ctx, path, "property over a source that is not a resolved resource",
                              GapReason.UNSUPPORTED_EXPRESSION)]
        for full_prefix in binding.prefixes():
            full = list(full_prefix) + list(segments)
            narrow = None if narrow_type is None or narrow_index is None else (
                len(full_prefix) + narrow_index, narrow_type,
            )
            for resource in binding.resources:
                if not resource.resolved:
                    _union(ids, [self._gap(ctx, path, f"retrieve {resource.type_name}",
                                            GapReason.UNKNOWN_PROFILE)])
                    continue
                base_type = resource.base_type
                assert base_type is not None  # guarded by ``resolved``
                results, unknown = self._schema_paths(base_type, full, narrow)
                for element in unknown:
                    _union(ids, [self._gap(ctx, path, f"element {element}", GapReason.UNKNOWN_ELEMENT)])
                for element_path, verified in results:
                    kind = (RequirementKind.REFERENCE
                            if segments and segments[-1] == "reference" else RequirementKind.ELEMENT)
                    rid = self._requirement(
                        kind, ctx, path, resource_type=resource.base_type, profile=resource.profile,
                        element_path=element_path,
                        status=RequirementStatus.SUPPORTED if verified else RequirementStatus.PARTIAL,
                    )
                    ids.append(rid)
        return ids

    def _prefix_elements(
        self, binding: _Binding, path: str, env: _Env, ctx: _WalkContext,
    ) -> list[str]:
        """Element requirements for the path(s) an alias is bound to (``X.type T``,
        ``Coalesce(a.x, a.y) Z``)."""
        ids: list[str] = []
        for prefix in binding.prefixes():
            _union(ids, self._elements_for(
                _Binding(binding.resources, ()), list(prefix), path, env, ctx, None, None,
            ))
        return ids

    # binary expressions
    def _visit_BinaryExpression(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        op = node.operator
        if op in _BOOLEAN_OPERATORS or op in _ARITHMETIC_OPERATORS:
            left_ids, left_refs = self._collect(node.left, f"{path}.left", env, ctx)
            right_ids, right_refs = self._collect(node.right, f"{path}.right", env, ctx)
            ids = _union(left_ids, right_ids)
            self._composite(ctx, path, ids, left_refs + right_refs)
            return ids
        if op == "precision of":
            ids, refs = self._collect(node.right, f"{path}.right", env, ctx)
            self._composite(ctx, path, ids, refs)
            return ids
        if op in ("as", "is"):
            # ``X is T`` types a choice path exactly as ``X as T`` narrows it
            return self._cast(node, path, env, ctx)
        if op == "convert":
            # a unit conversion keeps the operand's data dependency, through a
            # definition reference as through an expression
            ids, refs = self._collect(node.left, f"{path}.left", env, ctx)
            self._composite(ctx, path, ids, refs)
            return ids
        if op in _LIST_OPERATORS:
            # a combining operator adds no requirement of its own; what its
            # operands read (directly or through a definition) is reached through it
            left_ids, left_refs = self._collect(node.left, f"{path}.left", env, ctx)
            right_ids, right_refs = self._collect(node.right, f"{path}.right", env, ctx)
            ids = _union(left_ids, right_ids)
            self._composite(ctx, path, ids, left_refs + right_refs)
            return ids
        return self._comparison(node, path, env, ctx)

    def _cast(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        """``<path> as <type>`` (or ``is``) narrows a choice path to one concrete type."""
        type_name = (getattr(node.right, "name", None)
                     if _class_name(node.right) == "NamedTypeSpecifier" else None)
        if type_name is not None and _is_chain(node.left):
            segments, root, root_path = _chain_parts(node.left, f"{path}.left")
            binding, _kind = self._root_binding(root, env, ctx)
            if binding is not None:
                ids = self._elements_for(
                    binding, segments, f"{path}.left", env, ctx,
                    type_name.rsplit(".", 1)[-1], len(segments) - 1,
                )
                self._account(ctx.loc, path, ids)
                return ids
        ids = self._visit(node.left, f"{path}.left", env, ctx)  # a type specifier holds no expressions
        ids = _union(ids, [self._gap(ctx, path, "cast", GapReason.UNSUPPORTED_EXPRESSION)])
        self._account(ctx.loc, path, ids)
        return ids

    def _operator_text(self, node: CqlNode, ctx: _WalkContext) -> str:
        """The operator as authored: ``ends during day of X`` arrives as ``ends``
        with a ``during`` unary on the right that wraps ``day of X``."""
        right = node.right
        text = node.operator
        if _class_name(right) == "UnaryExpression" and right.operator in _TEMPORAL_OPERATORS:
            text = f"{text} {right.operator}"
            right = right.operand
        if (_class_name(right) == "BinaryExpression" and right.operator == "precision of"
                and _path_head(right.right, "") is None):
            precision = (str(right.left.value) if _class_name(right.left) == "Literal"
                         else self._text(right.left))
            text = f"{text} {precision} of"
        if ctx.negated:
            text = f"not {text}"
        return text

    def _visit_UnaryExpression(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        """``not (comparison)``: the comparison's operator is recorded under
        ``not``. A positive count is never the answer to a negated predicate,
        and a negation of several operands, or of something other than one
        comparison on a path, is left to the plain descent."""
        if node.operator != "not":
            return self._descend(node, path, env, ctx)
        saved = ctx.negated
        ctx.negated = not saved
        try:
            return self._descend(node, path, env, ctx)
        finally:
            ctx.negated = saved

    def _age_head(self, expr: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        """Element requirements for the birth date an implicit age operator reads."""
        context = self._libs[ctx.library].library.context
        if context is None or not context.name or context.name != "Patient":
            return []
        binding = self._context_binding(ctx)
        if not binding.resources:
            return []
        return self._elements_for(binding, [_PATIENT_BIRTH_DATE], path, env, ctx, None, None)

    def _comparison(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        operator = self._operator_text(node, ctx)
        if _class_name(node.left) == "FunctionRef" and node.left.name.strip('"') in _AGE_FUNCTIONS:
            # ``AgeInYearsAt(x) in Interval[..]``: a predicate on the birth date
            side, other = node.left, node.right
            side_path, other_path = f"{path}.left", f"{path}.right"
            side_ids = self._age_head(side, side_path, env, ctx)
            if side_ids:
                value = self._value(other, ctx)
                for rid in list(side_ids):
                    req = self._requirements[rid].requirement
                    if req.element_path is None:
                        continue
                    side_ids.append(self._predicate_for(
                        ctx, side_path, req, str(req.element_path),
                        PredicateInfo("comparison", operator, value), req.status,
                    ))
                for i, argument in enumerate(side.arguments):  # e.g. ``date from end of ...``
                    arg_ids, _refs = self._collect(argument, f"{side_path}.arguments[{i}]", env, ctx)
                    _union(side_ids, arg_ids)
                self._account(ctx.loc, side_path, side_ids)
                _union(side_ids, self._visit(other, other_path, env, ctx))
                self._account(ctx.loc, path, side_ids)
                return side_ids
        for side in ("left", "right"):
            # an alias bound to an element list (``EncDRC.type T``): a
            # comparison on it is a predicate on that element
            expr = getattr(node, side)
            if _class_name(expr) != "Identifier":
                continue
            candidate = env.get(expr.name)
            if isinstance(candidate, _Binding) and candidate.prefix:
                binding = candidate
                other = getattr(node, "right" if side == "left" else "left")
                other_path = f"{path}." + ("right" if side == "left" else "left")
                side_ids = self._prefix_elements(binding, f"{path}.{side}", env, ctx)
                elements = [
                    self._requirements[rid].requirement for rid in side_ids
                    if rid in self._requirements
                    and self._requirements[rid].requirement.element_path is not None
                ]
                value = self._value(other, ctx)
                for req in elements:
                    ids = [
                        self._predicate_for(
                            ctx, f"{path}.{side}", req, str(req.element_path),
                            PredicateInfo(_predicate_kind(str(req.element_path)), operator, value),
                            req.status,
                        )
                    ]
                    _union(ids, self._terminology_requirement(
                        other, req, str(req.element_path), f"{path}.{side}", ctx))
                    _union(side_ids, ids)
                _union(side_ids, self._visit(other, other_path, env, ctx))
                self._account(ctx.loc, path, side_ids or [NO_DATA_DEPENDENCY])
                return side_ids
        sides = (("left", "right"), ("right", "left"))
        for side, other_side in sides:
            expr = getattr(node, side)
            other = getattr(node, other_side)
            expr_path = f"{path}.{side}"
            other_path = f"{path}.{other_side}"
            head = _path_head(expr, expr_path)
            if head is None:
                continue
            head_node, head_path, narrow, wrappers = head
            segments = _chain_parts(head_node, head_path)[0]
            side_ids, rooted = self._chain(
                head_node, head_path, env, ctx, narrow, len(segments) - 1 if narrow else None,
            )
            # QA-D16-001 (v0.0.33): a chain read THROUGH a call
            # (``E.subject.refId() = 'x'``) compares the function's result, not
            # the raw element. Such a predicate has kind ``call``, which
            # ``predicate_is_evaluable`` refuses, so the contract says
            # ``partial`` and the assessment ``predicate_not_evaluable`` — never
            # a measured zero on a row the CQL selects.
            called_through = any(
                _class_name(wrapper_node) == "MethodInvocation" for wrapper_node, _ in wrappers
            )
            for wrapper_node, wrapper_path in wrappers:  # counted wrappers map to the path's ids
                if _class_name(wrapper_node) in COUNTED_CLASSES:
                    self._account(ctx.loc, wrapper_path, side_ids or [NO_DATA_DEPENDENCY])
            if not rooted:
                _union(side_ids, self._visit(other, other_path, env, ctx))
                if not side_ids:  # a comparison on a typed value: visible, not silent
                    side_ids.append(self._gap(ctx, path, f"comparison {node.operator} over a value",
                                              GapReason.UNSUPPORTED_EXPRESSION))
                self._account(ctx.loc, path, side_ids)
                return side_ids
            elements = [
                (entry.requirement, str(entry.requirement.element_path))
                for rid in side_ids if (entry := self._requirements.get(rid)) is not None
                and entry.requirement.element_path is not None
            ]
            ids = list(side_ids)
            if elements:
                value = self._value(other, ctx)
                for req, element_path in elements:
                    if node.operator in _TEMPORAL_OPERATORS:
                        predicate_kind = "temporal"
                    elif called_through:
                        predicate_kind = "call"
                    else:
                        predicate_kind = _predicate_kind(element_path)
                    partial = (
                        req.status is RequirementStatus.PARTIAL
                        or self._value_is_partial(other, ctx)
                    )
                    ids.append(self._predicate_for(
                        ctx, expr_path, req, element_path,
                        PredicateInfo(predicate_kind, operator, value),
                        RequirementStatus.PARTIAL if partial else RequirementStatus.SUPPORTED,
                    ))
                _union(ids, self._terminology_requirement(
                    other, elements[0][0], elements[0][1], expr_path, ctx))
            _union(ids, self._visit(other, other_path, env, ctx))
            self._account(ctx.loc, path, ids)
            return ids
        ids = self._descend(node, path, env, ctx)
        ids = _union(ids, [self._gap(ctx, path, f"comparison {node.operator}",
                                      GapReason.UNSUPPORTED_EXPRESSION)])
        self._account(ctx.loc, path, ids)
        return ids

    def _predicate_for(
        self, ctx: _WalkContext, path: str, source: Requirement, element_path: str,
        predicate: PredicateInfo, status: RequirementStatus,
    ) -> str:
        """A predicate requirement on ``element_path`` of the resource, profile
        and status of the element requirement it is compared on.

        A value form the assessment cannot evaluate is ``partial`` whatever the
        element's status (CR-019): ``supported`` would claim a measurement the
        assessment answers ``predicate_not_evaluable``."""
        if not predicate_is_evaluable(predicate):
            status = RequirementStatus.PARTIAL
        return self._requirement(
            RequirementKind.PREDICATE, ctx, path, resource_type=source.resource_type,
            profile=source.profile, element_path=element_path, predicate=predicate, status=status,
        )

    def _terminology_requirement(
        self, other: CqlNode, req: Requirement, element_path: str, path: str, ctx: _WalkContext,
    ) -> list[str]:
        """A declared value set or code named as a comparison value is itself a requirement."""
        if _class_name(other) != "Identifier":
            return []
        info = self._terminology_info(other, ctx, allow_undeclared=False)
        if info is None or info.library is None:
            return []
        resource = _Resource(
            str(req.resource_type), req.resource_type, req.profile.model if req.profile else None,
            req.profile,
        )
        return self._terminology(other, element_path, resource, path, ctx)

    def _value_is_partial(self, other: CqlNode, ctx: _WalkContext) -> bool:
        if _class_name(other) != "Identifier":
            return False
        info = self._terminology_info(other, ctx, allow_undeclared=False)
        return info is not None and info.url is None and info.system is None

    # retrieves
    def _visit_Retrieve(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        ids: list[str] = []
        resource = self._resolve_resource(node.type, node.model)
        if resource.resolved:
            ids.append(self._requirement(RequirementKind.RESOURCE, ctx, path,
                                         resource_type=resource.base_type, profile=resource.profile))
            if resource.profile is not None:
                ids.append(self._requirement(
                    RequirementKind.PROFILE, ctx, path, resource_type=resource.base_type,
                    profile=resource.profile,
                    status=(RequirementStatus.SUPPORTED if resource.profile.url
                            else RequirementStatus.PARTIAL),
                ))
        else:
            ids.append(self._gap(ctx, path, f"retrieve {node.type}", GapReason.UNKNOWN_PROFILE))
        if node.navigation_path:
            ids.append(self._gap(ctx, f"{path}.navigation_path", "related context retrieve",
                                 GapReason.UNSUPPORTED_EXPRESSION))
        if node.terminology is not None:
            term_path = f"{path}.terminology"
            term_ids = self._retrieve_filter(
                node.terminology, node.terminology_property, resource, term_path, ctx,
            )
            for sub, sub_path in _iter_subtree(node.terminology, term_path):
                if _class_name(sub) in COUNTED_CLASSES:
                    self._account(ctx.loc, sub_path, term_ids)
            _union(ids, term_ids)
        for i, extra in enumerate(node.additional_filters):
            filter_path = f"{path}.additional_filters[{i}]"
            _union(ids, self._retrieve_filter(
                extra.terminology, extra.property, resource, f"{filter_path}.terminology", ctx,
                comparator=extra.comparator,
            ))
        self._account(ctx.loc, path, ids)
        return ids

    def _retrieve_filter(
        self, operand: CqlNode, property_path: str | None, resource: _Resource | None,
        path: str, ctx: _WalkContext, *, comparator: str | None = None,
    ) -> list[str]:
        """A retrieve's terminology filter: the terminology, the element it
        filters and the filter as a predicate (plan §5.3 step 3).

        The element is the authored property (``type in <value set>``) or,
        for the implicit form ``[Condition: "X"]``, the translator's default
        terminology property for the resource type.
        """
        ids = self._terminology(operand, property_path, resource, path, ctx)
        if resource is None or not resource.resolved:
            return ids
        base_type = resource.base_type
        assert base_type is not None
        element_path: str | None = None
        operator: str | None = None
        value: PredicateValue | None = None
        if _class_name(operand) == "BinaryExpression" and operand.operator in _RETRIEVE_COMPARATORS:
            element_path = getattr(operand.left, "name", None)
            operator = comparator = operand.operator
            value = self._value(operand.right, ctx)
        elif _class_name(operand) == "Identifier" and comparator is not None:
            element_path = property_path
            operator = comparator
            value = self._value(operand, ctx)
        else:
            # the implicit form: the translator's default code path, filtered
            # by membership (a value set) or equivalence (a code)
            element_path = self._code_paths.get(base_type, self._code_paths.get(None))
            comparator = None
            if _class_name(operand) == "Identifier":
                value = self._value(operand, ctx)
                named = _predicate_kind(str(element_path))
                if named in ("status", "category", "intent"):
                    operator = "~" if value.type == "code" else "in"
        if element_path is None:
            return ids
        element_ids = self._prefix_elements(_Binding((resource,), tuple(element_path.split("."))),
                                             path, {}, ctx)
        _union(ids, element_ids)
        # the node that names the compared value set / code (right of ``type in``)
        value_node = operand.right if _class_name(operand) == "BinaryExpression" else operand
        for rid in element_ids if operator is not None else ():
            entry = self._requirements.get(rid)
            if entry is None or entry.requirement.element_path is None:
                continue
            first_segment = entry.requirement.element_path.split(".")[0]
            predicate = PredicateInfo(_predicate_kind(first_segment), operator, value)
            partial = (
                entry.requirement.status is RequirementStatus.PARTIAL
                or self._value_is_partial(value_node, ctx)
                or not predicate_is_evaluable(predicate)  # the same rule as ``_predicate_for``
            )
            ids.append(self._requirement(
                RequirementKind.PREDICATE, ctx, path, resource_type=base_type,
                profile=resource.profile,
                element_path=entry.requirement.element_path,
                predicate=predicate,
                status=RequirementStatus.PARTIAL if partial else RequirementStatus.SUPPORTED,
            ))
        return ids

    def _terminology(
        self, operand: CqlNode, element_path: str | None, resource: _Resource | None,
        path: str, ctx: _WalkContext,
    ) -> list[str]:
        """One terminology requirement per terminology operand (plan §5.3 step 3)."""
        cname = _class_name(operand)
        if cname == "BinaryExpression" and operand.operator in ("in", "~in", "=", "~", "contains", "~contains"):
            right_ids = self._terminology(
                operand.right, getattr(operand.left, "name", element_path), resource, f"{path}.right", ctx,
            )
            self._account(ctx.loc, path, right_ids)
            return right_ids
        ref = self._terminology_name(operand, ctx)
        if ref is None:
            return [self._gap(ctx, path, f"terminology {self._text(operand)}",
                              GapReason.VALUESET_UNRESOLVED)]
        if ref.library is None:
            return [self._include_gap(ctx, path, str(ref.alias))]
        info = self._terminology_info(operand, ctx, allow_undeclared=True)
        if info is None:  # unreachable: allow_undeclared always answers for an identifier
            raise TypeError(f"no terminology info for {operand.name!r}")
        partial = info.url is None and info.system is None
        if resource is not None and resource.resolved and element_path is None:
            # the implicit form: name the element the translator filters by default
            base_type = resource.base_type
            assert base_type is not None
            element_path = self._code_paths.get(base_type, self._code_paths.get(None))
        return [self._requirement(
            RequirementKind.TERMINOLOGY, ctx, path,
            resource_type=resource.base_type if resource is not None and resource.resolved else None,
            terminology=info, element_path=element_path,
            profile=resource.profile if resource is not None else None,
            status=RequirementStatus.PARTIAL if partial else RequirementStatus.SUPPORTED,
        )]

    def _terminology_name(self, operand: CqlNode, ctx: _WalkContext) -> _TermRef | None:
        """Where a terminology reference is declared.

        ``"V"`` is declared in the library the expression is written in (the
        walk's current library); ``Alias."V"`` in the library the alias names
        (``library`` ``None`` when that include did not load). ``None`` for a
        node that is not a name, or a qualifier the current library does not
        declare. No other library is ever searched (CQL 1.5 §2.5: a name is
        resolved in the library it appears in, or the one the qualifier names).
        """
        cname = _class_name(operand)
        if cname == "Identifier":
            return _TermRef(operand.name, ctx.library, None)
        if cname == "Property" and _class_name(operand.source) == "Identifier":
            alias = operand.source.name
            target = self._libs[ctx.library].aliases.get(alias, _UNDECLARED_ALIAS)
            if target is _UNDECLARED_ALIAS:
                return None
            return _TermRef(operand.path, target, alias)
        return None

    def _terminology_info(
        self, operand: CqlNode, ctx: _WalkContext, *, allow_undeclared: bool,
    ) -> TerminologyInfo | None:
        """A named value set / code / code system, with the version from its
        declaration in the library that owns the reference (``_terminology_name``)."""
        ref = self._terminology_name(operand, ctx)
        if ref is None:
            return None
        name, lib_name = ref.name, ref.library
        if lib_name is not None:
            lib = self._libs[lib_name].library
            for vs in lib.valuesets:
                if vs.name == name:
                    return TerminologyInfo(TerminologyKind.VALUESET, name, vs.id, vs.version,
                                           library=lib_name)
            for code in lib.codes:
                if code.name == name:
                    system = next((cs.id for cs in lib.codesystems if cs.name == code.codesystem), None)
                    return TerminologyInfo(TerminologyKind.CODE, name, None, None, code.code,
                                           system, code.display, lib_name)
            for cs in lib.codesystems:
                if cs.name == name:
                    return TerminologyInfo(TerminologyKind.CODESYSTEM, name, cs.id, cs.version,
                                           library=lib_name)
        # no declaration in the owning library (plan §5.3: kept, url null, partial)
        if allow_undeclared:
            return TerminologyInfo(TerminologyKind.VALUESET, name, None, None, library=lib_name)
        return None

    # calls
    def _visit_FunctionRef(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        return self._call(node, path, env, ctx, node.arguments, None, _split_function_name(node.name), [])

    def _visit_MethodInvocation(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        receiver = node.source
        source_path = f"{path}.source"
        aliases = self._libs[ctx.library].aliases
        if (_class_name(receiver) == "Identifier" and receiver.name not in env
                and receiver.name in aliases):
            # ``Alias."fn"(x)``: the identifier names a library, not a receiver
            return self._call(node, path, env, ctx, node.arguments, None,
                              (receiver.name, node.method), [])
        pre: list[str] = []
        if _is_chain(receiver):
            pre, _rooted = self._chain(receiver, source_path, env, ctx, None, None)
        else:
            pre = self._visit(receiver, source_path, env, ctx)
        if node.method in _REFERENCE_METHODS:
            pre = _union(pre, self._reference_method_ids(pre, path, ctx))
        return self._call(node, path, env, ctx, node.arguments, receiver, (None, node.method), pre)

    def _reference_method_ids(self, pre: list[str], path: str, ctx: _WalkContext) -> list[str]:
        """``resolve()`` / ``references()`` on a path turn that path into a reference requirement."""
        ids: list[str] = []
        for rid in pre:
            entry = self._requirements.get(rid)
            if entry is None or entry.requirement.kind is not RequirementKind.ELEMENT:
                continue
            req = entry.requirement
            ids.append(self._requirement(
                RequirementKind.REFERENCE, ctx, path, resource_type=req.resource_type, profile=req.profile,
                element_path=req.element_path, status=req.status,
            ))
        return ids

    def _call(
        self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext, arguments: list[CqlNode],
        receiver: CqlNode | None, callee: tuple[str | None, str], pre: list[str],
    ) -> list[str]:
        """Resolve a call (plan §5.3 step 4): main library, then includes; the
        receiver of a method call is its first positional argument."""
        alias, name = callee
        candidates, status = self._callee_candidates(alias, name, arguments, receiver, env, ctx)
        if status == "builtin":
            ids, refs = self._collect_args_and_receiver(node, path, env, ctx)
            ids = _union(list(pre), ids)
            self._composite(ctx, path, ids, refs)
            return ids
        ids = list(pre)
        for i, arg in enumerate(arguments):
            arg_ids, _refs = self._collect(arg, f"{path}.arguments[{i}]", env, ctx)
            _union(ids, arg_ids)
        gid: str | None = None
        if status == "missing":
            gid = self._include_gap(ctx, path, alias)
        elif status == "unresolved":
            gid = self._gap(ctx, path, name, GapReason.FUNCTION_UNRESOLVED)
        elif status == "arity":
            expected = sorted({len(f.parameters) for f in self._functions_named(alias, name, ctx)})
            gid = self._gap(
                ctx, path,
                f"{name}: expected {expected} operands, got {len(arguments) + (1 if receiver is not None else 0)}",
                GapReason.ARGUMENT_UNBOUND,
            )
        else:
            _union(ids, self._inline(candidates[0], path, arguments, receiver, env, ctx))
        if gid is not None:
            ids.append(gid)
        # a resolved call whose body needs no data maps to the explicit marker
        self._account(ctx.loc, path, ids or [NO_DATA_DEPENDENCY])
        return ids

    def _collect_args_and_receiver(
        self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext,
    ) -> tuple[list[str], list[tuple[str, str]]]:
        ids: list[str] = []
        refs: list[tuple[str, str]] = []
        if hasattr(node, "source"):
            source_ids, source_refs = self._collect(node.source, f"{path}.source", env, ctx)
            _union(ids, source_ids)
            refs += source_refs
        for i, arg in enumerate(node.arguments):
            arg_ids, arg_refs = self._collect(arg, f"{path}.arguments[{i}]", env, ctx)
            _union(ids, arg_ids)
            refs += arg_refs
        return ids, refs

    def _functions_named(self, alias: str | None, name: str, ctx: _WalkContext) -> list[CqlNode]:
        if alias is not None:
            target = self._libs[ctx.library].aliases.get(alias)
            return list(self._functions.get((target, name), [])) if target else []
        found: list[CqlNode] = []
        others = [name for name in self._library_order() if name != ctx.library]
        for lib_name in [ctx.library] + others:
            for fn in self._functions.get((lib_name, name), []):
                if all(fn is not f for f in found):
                    found.append(fn)
        return found

    def _callee_candidates(
        self, alias: str | None, name: str, arguments: list[CqlNode], receiver: CqlNode | None,
        env: _Env, ctx: _WalkContext,
    ) -> tuple[list[CqlNode], str]:
        arity = len(arguments) + (1 if receiver is not None else 0)
        aliases = self._libs[ctx.library].aliases
        if alias is not None and alias not in aliases:
            return [], "unresolved"
        named = self._functions_named(alias, name, ctx)
        if not named:
            if alias is not None:
                return [], "missing" if aliases[alias] is None else "unresolved"
            return [], "builtin" if name in _BUILTIN_FUNCTIONS else "unresolved"
        matched = [f for f in named if len(f.parameters) == arity]
        if not matched:
            return [], "arity"
        if len(matched) > 1 and receiver is not None:
            binding = self._binding_of_source(receiver, env, ctx)
            types = {r.base_type for r in binding.resources} if binding else set()
            typed = [
                f for f in matched
                if f.parameters and getattr(f.parameters[0].type, "name", None)
                and f.parameters[0].type.name.rsplit(".", 1)[-1] in types
            ]
            if typed:
                matched = typed
        return matched, "resolved"

    def _inline(
        self, fn: CqlNode, path: str, arguments: list[CqlNode], receiver: CqlNode | None,
        env: _Env, ctx: _WalkContext,
    ) -> list[str]:
        """Walk a callee's body under the call site's dependency (plan §5.3 step 4)."""
        if ctx.depth + 1 > self._max_depth:
            return [self._gap(ctx, path, fn.name, GapReason.DEPTH_EXCEEDED)]
        if fn.expression is None:
            return [self._gap(ctx, path, f"{fn.name}: no body", GapReason.FUNCTION_UNRESOLVED)]
        callee_lib = self._function_library(fn, ctx)
        if all(walked is not fn for walked in self._walked_functions):
            self._walked_functions.append(fn)
        new_ctx = _WalkContext(
            library=callee_lib,
            root=dataclasses.replace(ctx.root, via=ctx.root.via + (fn.name,)),
            loc=_Loc(callee_lib, fn.name), depth=ctx.depth + 1,
        )
        env2: _Env = {}
        positional = ([receiver] if receiver is not None else []) + list(arguments)
        sink_alias: str | None = ctx.reference_sink[0] if ctx.reference_sink is not None else None
        for param, arg in zip(fn.parameters, positional, strict=False):
            binding: _Binding | str | None = self._binding_of_source(arg, env, ctx)
            declared = _declared_types(param.type)
            if binding is None and declared:
                # the callee's contract says what the parameter is
                resources = tuple(
                    r for r in (self._resolve_resource(t, None) for t in declared) if r.resolved
                )
                binding = _Binding(resources) if resources else _VALUE
            env2[param.name] = binding
            if (sink_alias is not None and ctx.reference_sink is not None
                    and _class_name(arg) == "Identifier" and arg.name == sink_alias):
                # the ``with`` condition passes the primary alias into the
                # callee: the paths it roots at the parameter are the same paths
                new_ctx.reference_sink = (param.name, ctx.reference_sink[1])
        return self._visit(fn.expression, "expression", env2, new_ctx)

    def _function_library(self, fn: CqlNode, ctx: _WalkContext | None) -> str:
        if id(fn) not in self._fn_library_cache:
            for lib_name, loaded in self._libs.items():
                if any(f is fn for f in loaded.library.statements):
                    self._fn_library_cache[id(fn)] = lib_name
                    break
            else:
                self._fn_library_cache[id(fn)] = ctx.library if ctx is not None else self._main_name
        return self._fn_library_cache[id(fn)]

    # queries
    def _visit_Query(self, node: CqlNode, path: str, env: _Env, ctx: _WalkContext) -> list[str]:
        many = isinstance(node.source, list)
        sources = node.source if many else [node.source]
        env2: _Env = dict(env)
        ids: list[str] = []
        for i, source in enumerate(sources):
            source_path = f"{path}.source[{i}]" if many else f"{path}.source"
            _union(ids, self._visit(source.expression, f"{source_path}.expression", env, ctx))
            env2[source.alias] = self._binding_of_source(source.expression, env, ctx) or _VALUE
        saved_sink = ctx.reference_sink
        if ctx.reference_sink is not None:
            # a source rooted at the ``with`` sink hands its path on to its
            # alias: ``task.basedOn T return ... T.reference``
            for source in sources:
                if (_is_chain(source.expression)
                        and getattr(_chain_parts(source.expression, "")[1], "name", None)
                        == ctx.reference_sink[0]):
                    ctx.reference_sink = (source.alias, ctx.reference_sink[1])
        try:
            for i, let in enumerate(node.let_clauses):
                    _union(ids, self._visit(let.expression, f"{path}.let_clauses[{i}].expression", env2, ctx))
                    env2[let.alias] = self._binding_of_source(let.expression, env2, ctx) or _VALUE
            for i, rel in enumerate(list(node.relationships) + list(node.with_clauses)):
                rel_path = (f"{path}.relationships[{i}]" if i < len(node.relationships)
                            else f"{path}.with_clauses[{i - len(node.relationships)}]")
                _union(ids, self._with_clause(rel, rel_path, env2, ctx, sources))
            if node.where is not None:
                _union(ids, self._visit(node.where.expression, f"{path}.where.expression", env2, ctx))
            if node.aggregate is not None:
                if node.aggregate.starting is not None:
                    _union(ids, self._visit(node.aggregate.starting, f"{path}.aggregate.starting", env2, ctx))
                _union(ids, self._visit(node.aggregate.expression, f"{path}.aggregate.expression", env2, ctx))
            if node.return_clause is not None:
                _union(ids, self._visit(node.return_clause.expression, f"{path}.return_clause.expression", env2, ctx))
            if node.sort is not None:
                for i, item in enumerate(node.sort.by):
                    if item.expression is not None:
                        _union(ids, self._visit(item.expression, f"{path}.sort.by[{i}].expression", env2, ctx))
        finally:
            ctx.reference_sink = saved_sink
        return ids

    def _with_clause(
        self, clause: CqlNode, path: str, env: _Env, ctx: _WalkContext, sources: list[CqlNode],
    ) -> list[str]:
        if _class_name(clause) != "WithClause":
            return self._visit(clause, path, env, ctx)
        ids, _refs = self._collect(clause.expression, f"{path}.expression", env, ctx)
        env3: _Env = dict(env)
        env3[clause.alias] = self._binding_of_source(clause.expression, env, ctx) or _VALUE
        collected: list[tuple[str, bool]] = []
        saved = ctx.reference_sink
        ctx.reference_sink = (sources[0].alias, lambda p, r: collected.append((p, r)))
        try:
            condition_ids, _ = self._collect(clause.such_that, f"{path}.such_that", env3, ctx)
        finally:
            ctx.reference_sink = saved
        _union(ids, condition_ids)
        # the join reads the primary rows' reference elements; when the
        # condition names none, every element it reads is what it could be
        paths = [p for p, is_reference in collected if is_reference] or [p for p, _ in collected]
        primary = env3.get(sources[0].alias)
        _union(ids, self._with_reference(primary if isinstance(primary, _Binding) else None, paths, path, ctx))
        return ids

    def _with_reference(
        self, binding: _Binding | None, paths: list[str], path: str, ctx: _WalkContext,
    ) -> list[str]:
        """``with`` / ``without`` is a reference from the primary source to the related one."""
        if binding is None or not binding.resources:
            return [self._gap(ctx, path, "with clause over an unbound source",
                              GapReason.UNSUPPORTED_EXPRESSION)]
        ids: list[str] = []
        distinct = sorted(set(paths))
        element_path = distinct[0] if len(distinct) == 1 else None
        for resource in binding.resources:
            if resource.resolved:
                ids.append(self._requirement(
                    RequirementKind.REFERENCE, ctx, path, resource_type=resource.base_type,
                    element_path=element_path,
                    status=RequirementStatus.SUPPORTED if element_path else RequirementStatus.PARTIAL,
                ))
        return ids

    # alias bindings
    def _binding_of_source(self, expr: CqlNode, env: _Env, ctx: _WalkContext) -> _Binding | None:
        """What a query source, a let alias or a function argument stands for."""
        cname = _class_name(expr)
        if cname == "Retrieve":
            resource = self._resolve_resource(expr.type, expr.model)
            return _Binding((resource,)) if resource.resolved else None
        if cname == "BinaryExpression" and expr.operator in _LIST_OPERATORS:
            left = self._binding_of_source(expr.left, env, ctx)
            right = self._binding_of_source(expr.right, env, ctx)
            resources = (left.resources if left else ()) + (right.resources if right else ())
            return _Binding(resources, ()) if resources else None
        if cname == "Identifier":
            bound = env.get(expr.name)
            if isinstance(bound, _Binding):
                return bound
            context = self._libs[ctx.library].library.context
            if context is not None and context.name == expr.name:
                return self._context_binding(ctx)
            if (ctx.library, expr.name) in self._definitions:
                return self._binding_of_definition((ctx.library, expr.name), ctx)
            return None
        if _is_chain(expr):
            segments, root, _root_path = _chain_parts(expr, "")
            binding, _kind = self._root_binding(root, env, ctx)
            if binding is None and _class_name(root) != "Identifier":
                binding = self._binding_of_source(root, env, ctx)  # e.g. ``(convert X to days).value``
            if binding is not None:
                return _Binding(
                    binding.resources, binding.prefix + tuple(segments),
                    tuple(p + tuple(segments) for p in binding.alternatives),
                )
            return None
        if cname == "UnaryExpression" and expr.operator in ("singleton from", "first", "last",
                                                             "start of", "end of"):
            return self._binding_of_source(expr.operand, env, ctx)
        if cname in ("FirstExpression", "LastExpression", "IndexerExpression"):
            inner = getattr(expr, "source", None)
            return self._binding_of_source(inner, env, ctx) if inner is not None else None
        if cname == "BinaryExpression" and expr.operator in ("convert", "as"):
            # ``X convert to days`` and ``X as Interval<DateTime>`` keep X's path
            return self._binding_of_source(expr.left, env, ctx)
        if cname == "FunctionRef" and expr.name.strip('"') == "Coalesce":
            return self._coalesce_binding(expr.arguments, env, ctx)
        if cname == "Query" and not isinstance(expr.source, list) and expr.return_clause is None:
            return self._binding_of_source(expr.source.expression, env, ctx)
        if cname == "ExistsExpression":
            return self._binding_of_source(expr.source, env, ctx)
        if cname == "MethodInvocation" and _class_name(expr.source) != "Identifier":
            # a method on a source: the rows it returns when the callee declares
            # no resource return type (the fluent filters of the included
            # libraries), else what the callee declares
            declared = _declared_types(getattr(self._callee(expr, env, ctx), "return_type", None))
            resources = tuple(
                r for r in (self._resolve_resource(t, None) for t in declared) if r.resolved
            )
            if resources:
                return _Binding(resources)
            return self._binding_of_source(expr.source, env, ctx)
        return None

    def _callee(self, call: CqlNode, env: _Env, ctx: _WalkContext) -> CqlNode | None:
        candidates, status = self._callee_candidates(
            None, call.method, call.arguments, call.source, env, ctx,
        )
        return candidates[0] if status == "resolved" else None

    def _coalesce_binding(
        self, arguments: list[CqlNode], env: _Env, ctx: _WalkContext,
    ) -> _Binding | None:
        """``Coalesce(a.x, a.y)`` stands for either path of the same resource."""
        bindings = [b for b in (self._binding_of_source(a, env, ctx) for a in arguments)
                    if b is not None]
        if not bindings:
            return None
        resources = tuple(r for b in bindings for r in b.resources)
        prefixes: list[tuple[str, ...]] = []
        for b in bindings:
            for p in b.prefixes():
                if p and p not in prefixes:
                    prefixes.append(p)
        return _Binding(resources, prefixes[0] if prefixes else (), tuple(prefixes[1:]))

    def _binding_of_definition(self, key: tuple[str, str], ctx: _WalkContext) -> _Binding | None:
        """A definition that returns the rows of a retrieve binds like that retrieve."""
        if key not in self._reachable:
            return None
        return self._binding_of_source(self._definitions[key].expression, {}, ctx)

    # value rendering
    def _value(self, node: CqlNode, ctx: _WalkContext) -> PredicateValue:
        """The right-hand side of a predicate: its CQL sort, its rendering for
        the listing and, typed, the values the assessment compares with."""
        cname = _class_name(node)
        if cname == "Literal":
            if node.value is None:
                return PredicateValue("null", "null", (Scalar("null", None),))
            if isinstance(node.value, bool):
                return PredicateValue("boolean", "true" if node.value else "false",
                                      (Scalar("boolean", bool(node.value)),))
            if isinstance(node.value, str):
                return PredicateValue("string", _quote(node.value), (Scalar("string", node.value),))
            if isinstance(node.value, float):
                text = node.raw_str or repr(node.value)
                return PredicateValue("decimal", text, (_decimal_scalar(text),))
            return PredicateValue("integer", str(node.value), (Scalar("integer", int(node.value)),))
        if cname == "ListExpression":
            elements = [self._value(e, ctx) for e in node.elements]
            return PredicateValue(
                "list", "{" + ", ".join(e.text for e in elements) + "}",
                tuple(item for e in elements for item in e.items),
            )
        if cname == "Quantity":
            return PredicateValue("quantity", f"{node.raw_text or node.value} '{node.unit}'")
        if cname == "DateTimeLiteral":
            return PredicateValue("datetime", f"@{node.value}", (Scalar("datetime", str(node.value)),))
        if cname == "TimeLiteral":
            return PredicateValue("time", f"@{node.value}", (Scalar("time", str(node.value)),))
        info = self._terminology_info(node, ctx, allow_undeclared=False)
        if info is not None:  # a declared value set / code / code system
            return PredicateValue(info.kind.value, self._text(node),
                                  (Scalar("symbol", str(info.id)),), info.library)
        if cname == "Identifier":
            return PredicateValue(self._symbol_type(node, ctx), self._text(node),
                                  (Scalar("symbol", str(node.name)),))
        if cname == "BinaryExpression" and node.operator == "precision of":
            left = node.left
            left_text = (
                str(left.value) if _class_name(left) == "Literal" else self._text(left)
            )
            inner = self._value(node.right, ctx)
            return PredicateValue(inner.type, f"{left_text} of {self._text(node.right)}", inner.items)
        return PredicateValue("call" if cname in ("FunctionRef", "MethodInvocation") else "other",
                              self._text(node))

    def _text(self, node: CqlNode) -> str:
        cname = _class_name(node)
        if cname == "Identifier":
            return f'"{node.name}"' if node.quoted else node.name
        if _is_chain(node):
            segments, root, _p = _chain_parts(node, "")
            return ".".join([getattr(root, "name", _class_name(root))] + segments)
        if cname == "Literal":
            value = node.value
            return "null" if value is None else (
                _quote(value) if isinstance(value, str)
                else ("true" if value else "false") if isinstance(value, bool) else str(value)
            )
        if cname == "ListExpression":
            return "{" + ", ".join(self._text(e) for e in node.elements) + "}"
        if cname == "UnaryExpression":
            return f"{node.operator} {self._text(node.operand)}"
        if cname == "BinaryExpression":
            return f"{self._text(node.left)} {node.operator} {self._text(node.right)}"
        if cname in ("FunctionRef", "MethodInvocation"):
            args = ", ".join(self._text(a) for a in node.arguments)
            if cname == "MethodInvocation":
                return f"{self._text(node.source)}.{node.method}({args})"
            return f"{node.name}({args})"
        if cname == "DateTimeLiteral":
            return f"@{node.value}"
        if cname == "Quantity":
            return f"{node.raw_text or node.value} '{node.unit}'"
        return cname

    def _symbol_type(self, node: CqlNode, ctx: _WalkContext) -> str:
        info = self._terminology_info(node, ctx, allow_undeclared=False)
        if info is not None:
            return info.kind.value
        if _class_name(node) != "Identifier":
            return "other"
        name = node.name
        if any(p.name == name for lib in self._libs.values() for p in lib.library.parameters):
            return "parameter"
        if any((lib, name) in self._definitions for lib in self._libs):
            return "definition"
        return "other"

    # -- post passes ---------------------------------------------------------
    def _resolve_pending(self) -> None:
        """Give combining nodes the requirements of the definitions they reference."""
        known = set(self._requirements) | set(self._gaps)
        for key, refs in self._pending.items():
            bucket = self._accounted.get(key)
            if bucket is None or any(i is not None for i in bucket):
                continue
            ids: list[str] = []
            for target in refs:
                _union(ids, [i for i in self._root_ids.get(target, []) if i in known])
            resolved: list[str | None] = list(ids) or [NO_DATA_DEPENDENCY]
            self._accounted[key] = resolved

    def _check_conservation(self) -> None:
        """INV-2: every counted node in a reachable definition is accounted, or raise."""
        expected: dict[str, str] = {}
        for key in self._ordered_reachable():
            expr = self._definitions[key].expression
            for node, path in _iter_subtree(expr, "expression"):
                if _class_name(node) in COUNTED_CLASSES:
                    expected[self._key(_Loc(*key), path)] = _class_name(node)
        for fn in self._walked_functions:
            if fn.expression is None:
                continue
            loc = _Loc(self._function_library(fn, None), fn.name)
            for node, path in _iter_subtree(fn.expression, "expression"):
                if _class_name(node) in COUNTED_CLASSES:
                    expected[self._key(loc, path)] = _class_name(node)
        known = set(self._requirements) | set(self._gaps) | {NO_DATA_DEPENDENCY}
        problems: list[str] = []
        for node_key, cname in sorted(expected.items()):
            bucket = self._accounted.get(node_key)
            if not bucket:
                problems.append(f"{cname} at {node_key} maps to nothing")
            elif any(i is None or i not in known for i in bucket):
                problems.append(f"{cname} at {node_key} maps to unresolved {bucket}")
        if problems:
            raise ConservationError(
                "conservation check failed: " + "; ".join(problems[:20])
            )
        self._recounted = expected

    def _population_labels(self) -> dict[tuple[str, str], list[str]]:
        """For every definition, the population labels whose definition reaches it."""
        successors: dict[tuple[str, str], set[tuple[str, str]]] = {}
        for from_key, to_key in self._def_refs:
            successors.setdefault(from_key, set()).add(to_key)
        labels: dict[tuple[str, str], set[str]] = {}
        for label, definitions in sorted(self._populations.items()):
            names = [definitions] if isinstance(definitions, str) else list(definitions)
            work: list[tuple[str, str]] = [(self._main_name, d) for d in names]
            seen: set[tuple[str, str]] = set()
            while work:
                key = work.pop()
                if key in seen:
                    continue
                seen.add(key)
                labels.setdefault(key, set()).add(label)
                work.extend(successors.get(key, ()))
        return {k: sorted(v) for k, v in labels.items()}

    def _build(self) -> WorkloadContract:
        labels = self._population_labels()

        def expand(lib: str, definition: str, via: tuple[str, ...]) -> tuple[Dependency, ...]:
            pops: list[str | None] = list(labels.get((lib, definition), [])) or [None]
            return tuple(sorted(
                (Dependency(lib, definition, pop, via) for pop in pops),
                key=lambda d: (d.library, d.definition, d.population or "", d.via),
            ))

        requirements: list[Requirement] = []
        for accumulated in self._requirements.values():
            deps: set[Dependency] = set()
            for lib, definition, via in accumulated.dependencies:
                deps.update(expand(lib, definition, via))
            requirements.append(dataclasses.replace(accumulated.requirement, dependency=tuple(sorted(
                deps, key=lambda d: (d.library, d.definition, d.population or "", d.via)))))
        requirements.sort(key=lambda r: r.id)

        gaps = []
        for gap in sorted(self._gaps.values(), key=lambda g: g.id):
            (dep,) = gap.dependency
            popped = labels.get((dep.library, dep.definition)) or []
            gaps.append(dataclasses.replace(
                gap, dependency=expand(dep.library, dep.definition, dep.via),
                population="; ".join(popped) or None,
            ))

        main = self._libs[self._main_name].library
        libraries = [LibraryInfo(main.identifier, main.version, None,
                                 self._library_path or main.identifier, None)]
        for lib_name in self._library_order()[1:]:
            lib = self._libs[lib_name].library
            alias = next(a for loaded in self._libs.values()
                         for a, t in loaded.aliases.items() if t == lib_name)
            # what the include statements asked for when that is not what loaded
            declared = sorted({v for (owner, a), v in self._other_declared.items()
                               if self._libs[owner].aliases.get(a) == lib_name})
            libraries.append(LibraryInfo(
                lib.identifier, lib.version, alias, alias, "; ".join(declared) or None))

        statuses = {"full": 0, "partial": 0, "unsupported": 0}
        for key in self._ordered_reachable():
            ids = self._root_ids.get(key, [])
            root_gaps = [g for g in gaps if (g.library, g.definition) == key]
            partial = any(
                i in self._requirements and self._requirements[i].requirement.status is RequirementStatus.PARTIAL
                for i in ids
            )
            if root_gaps:
                statuses["unsupported"] += 1
            elif partial:
                statuses["partial"] += 1
            else:
                statuses["full"] += 1
        unsupported_expressions = sum(
            1 for g in gaps if g.reason in (GapReason.UNSUPPORTED_EXPRESSION, GapReason.FUNCTION_UNRESOLVED)
        )
        coverage = CoverageSummary(
            definitions_total=len(self._reachable),
            fully_supported=statuses["full"],
            partial=statuses["partial"],
            unsupported=statuses["unsupported"],
            retrieves_total=sum(1 for c in self._recounted.values() if c == "Retrieve"),
            calls_total=sum(1 for c in self._recounted.values()
                            if c in ("MethodInvocation", "FunctionRef")),
            expressions_unsupported=unsupported_expressions,
        )
        return WorkloadContract(
            schema_version=SCHEMA_VERSION,
            workload=WorkloadInfo(self._workload_id, self._workload_version, self._canonical,
                                  self._kind, main.identifier),
            libraries=tuple(libraries),
            requirements=tuple(requirements),
            gaps=tuple(gaps),
            coverage=coverage,
        )


def _union(target: list[str], *others: list[str]) -> list[str]:
    """Append every id of ``others`` to ``target`` once, keeping first-seen order."""
    for other in others:
        for item in other:
            if item not in target:
                target.append(item)
    return target


def extract_workload(
    source: str,
    library_loader: LibraryLoader | None = None,
    *,
    workload_id: str,
    workload_version: str = "",
    canonical: str | None = None,
    kind: str = "library",
    populations: _t.Mapping[str, str] | None = None,
    library_path: str | None = None,
    profile_registry: ProfileRegistry | None = None,
    schema_registry: FHIRSchemaRegistry | None = None,
    max_call_depth: int = DEFAULT_MAX_CALL_DEPTH,
    code_paths: _t.Mapping[str | None, str] | None = None,
) -> WorkloadContract:
    """Derive the workload contract of a CQL library from its sources (plan §5.3).

    Args:
        source: the main library's CQL text.
        library_loader: resolves an include's alias and declared version to its
            CQL text. ``None``, or a ``LookupError`` / ``FileNotFoundError``,
            means the include is missing: an ``include_missing`` gap on every
            definition that names it; the run continues.
        workload_id / workload_version / canonical: the workload's identity;
            id and version salt the content-addressed requirement ids.
        kind: ``measure`` or ``library``.
        populations: optional ``{population label -> definition name or names}``
            from the Measure resource (several supplemental-data entries can
            share one label).
        library_path: where the main source came from; recorded in ``libraries``.
        profile_registry / schema_registry: injectable; default to the packaged registries.
        max_call_depth: function-call nesting the walk follows before it
            records a ``depth_exceeded`` gap.
        code_paths: ``resource type -> element`` a retrieve filters when it
            names no property (``[Condition: "X"]``); ``None`` keys the
            default. Defaults to the translator's own retrieve configuration.

    Returns:
        The deterministic :class:`WorkloadContract`: requirements and gaps
        sorted by id, so two extractions of the same inputs are byte-identical.

    Raises:
        ValueError: ``kind`` is not ``measure`` or ``library``, or an argument
            is out of range.
        ParseError: the main source or an include does not parse.
        ConservationError: the conservation check (INV-2) failed.
    """
    if kind not in ("measure", "library"):
        raise ValueError(f"kind must be 'measure' or 'library', got {kind!r}")
    # The same rule ``WorkloadIdentity.from_dict`` applies later: a value that
    # would be refused there is refused here, before it is stored.
    if not isinstance(workload_id, str) or not workload_id.strip():
        raise ValueError(
            f"workload_id must be a non-empty string, got {workload_id!r}"
        )
    if max_call_depth < 1:
        raise ValueError("max_call_depth must be at least 1")

    def loader(alias: str, version: str | None) -> str | None:
        if library_loader is None:
            return None
        try:
            return library_loader(alias, version)
        except (FileNotFoundError, LibraryNotFound):
            # "include not found". A loader that fails for any OTHER reason
            # (a KeyError of its own, a permission error) is reported, not
            # turned into a missing include.
            return None

    return _Extractor(
        source, loader,
        workload_id=workload_id, workload_version=workload_version, canonical=canonical,
        kind=kind, library_path=library_path, populations=populations or {},
        profile_registry=profile_registry if profile_registry is not None else get_default_profile_registry(),
        schema_registry=schema_registry if schema_registry is not None else FHIRSchemaRegistry(),
        max_call_depth=max_call_depth,
        code_paths=code_paths,
    ).run()
