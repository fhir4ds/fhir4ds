"""
Translation context for CQL to SQL translation.

This module provides the SQLTranslationContext class for managing
symbol tables, scope, parameters, and library resolution state.
"""

from __future__ import annotations

import re
from enum import Enum, auto
from dataclasses import dataclass, field
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Dict, Iterator, List, Optional, Set, Tuple

if TYPE_CHECKING:
    from ..translator.query_builder import SQLQueryBuilder
    from ..translator.profile_registry import ProfileRegistry

from ..translator.column_registry import ColumnRegistry
from ..translator.cql_version import DEFAULT_CQL_VERSION
from ..translator.warnings import TranslationWarnings
from .overload import (
    NO_MATCH,
    UNIQUE,
    TypeModel,
    conversion_rank,
    format_cql_type,
    format_type_specifier,
    parse_cql_type,
    resolve_least_converting,
    warn_once,
)

# Well-known CQL identifiers from the specification
CQL_PATIENT_CONTEXT = "Patient"
CQL_MEASUREMENT_PERIOD = "Measurement Period"


class ExprUsage(Enum):
    """
    How an expression's result will be used.

    This determines how Retrieve expressions are translated:
    - LIST: Return a collection (correlated subquery)
    - SCALAR: Return a single value (JOIN + column reference)
    - BOOLEAN: Truth test in WHERE/AND/OR (JOIN + IS NOT NULL)
    - EXISTS: Existence check (JOIN + IS NOT NULL, same as BOOLEAN)
    """
    LIST = auto()      # Default CQL semantics - return collection
    SCALAR = auto()    # Need single value (property access, comparison, FHIRPath arg)
    BOOLEAN = auto()   # Truth test (WHERE clause, AND/OR operands, NOT operand)
    EXISTS = auto()    # Existence test (exists() function) - treated same as BOOLEAN


class RowShape(Enum):
    """
    What a definition produces in terms of rows per patient.

    This determines the SQL pattern for joining/aggregating:
    - PATIENT_SCALAR: Exactly 1 row per patient (boolean, number, string)
    - PATIENT_MULTI_VALUE: 0..N scalar value rows per patient (no resource column)
    - RESOURCE_ROWS: 0..N resource rows per patient (has resource column)
    - UNKNOWN: Forward reference or complex expression
    """
    PATIENT_SCALAR = auto()       # Exactly 1 row per patient
    PATIENT_MULTI_VALUE = auto()  # 0..N scalar value rows per patient (no resource column)
    RESOURCE_ROWS = auto()        # 0..N resource rows per patient (has resource column)
    UNKNOWN = auto()              # Forward reference or complex expression


_UNSET = object()


@dataclass
class SymbolInfo:
    """
    Information about a symbol in the translation context.

    Attributes:
        name: The symbol name.
        symbol_type: The type of symbol ('parameter', 'let', 'definition', 'alias', 'valueset', 'codesystem', 'code', 'include').
        sql_expr: The SQL expression for this symbol - can be str or SQLExpression AST node during migration (A-1).
        cql_type: The CQL type of the symbol (if known).
        scope_level: The scope level where this symbol was defined.
        union_expr: For aliases that are SQLUnion, store the actual object to avoid scalar context issues.
        source_alias: The source alias for the symbol.
        sql_ref: Alternative SQL reference (for translator.py compatibility).
        source_ast: For query aliases, the authored CQL source AST that this alias
            ranges over (type-inference metadata only; never used as a SQL expression).
            Scoped to the symbol's lifetime so rebinding an alias name in another
            query or define never leaks stale source metadata (PR63-REV-005 / WP-59).
    """

    name: str
    symbol_type: str
    sql_expr: Optional[Any] = None  # str or SQLExpression during migration (A-1)
    cql_type: Optional[str] = "Any"
    scope_level: int = 0
    union_expr: Any = None  # SQLUnion object when sql_expr == "__UNION__"
    source_alias: Optional[str] = None
    sql_ref: Optional[str] = None  # Alternative to sql_expr for translator.py compatibility
    ast_expr: Any = None  # AST expression object (set during Phase 1, converted to sql_expr in Phase 3)
    source_ast: Any = None  # Authored CQL query-source AST (scoped to this SymbolInfo; WP-59)
    table_alias: Optional[str] = None  # Table alias for CTE references (e.g., "ESRDEncounter" -> table alias)
    cte_name: Optional[str] = None  # CTE name this alias points to (e.g., "Encounter: ValueSet")
    # True when the alias is bound to the VALUE a query source projects
    # (``( (...) C return C.id ) X`` -> ``X`` IS the projected value) rather
    # than to a resource ROW.  Value bindings must never be treated as FHIR
    # resources: extracting a property from a value (``X.performed`` ->
    # ``fhirpath_text(<value>, 'performedPeriod')``) answers NULL for every
    # patient, which is a silent under-inclusion rather than an error.
    is_value_projection: bool = False
    # WP-25: for an alias that names an ELEMENT, the alias whose rows carry the
    # ``patient_id`` to correlate to. In ``( (from [Observation] O ...) N ...)``
    # the alias ``N`` names the projected element while the row — and its
    # ``patient_id`` — belongs to ``O``: no table called ``N`` is in scope, so a
    # correlation written as ``N.patient_id`` cannot bind. ``"_pt"`` when no row
    # belongs to a patient at all. None when the alias names a row itself.
    patient_row_alias: Optional[str] = None


@dataclass
class Scope:
    """
    A single scope level in the translation context.

    Scopes are nested to handle let clauses, query sources, etc.
    A barrier scope blocks upward symbol lookup (used for function inlining
    to prevent caller aliases from leaking into the inlined function body).
    """

    level: int
    symbols: Dict[str, SymbolInfo] = field(default_factory=dict)
    aliases: Set[str] = field(default_factory=set)
    barrier: bool = False


@dataclass
class ParameterInfo:
    """
    Information about a CQL parameter.

    Attributes:
        name: The parameter name.
        cql_type: The CQL type of the parameter.
        default_value: Optional default value expression.
        sql_param_index: The 1-based index for prepared statement parameters.
        placeholder: The SQL placeholder for this parameter (e.g., ":Measurement Period").
    """

    name: str
    cql_type: Optional[str] = None
    default_value: Optional[Any] = None
    sql_param_index: Optional[int] = None
    placeholder: Optional[str] = None


_LIST_TYPE_TEXT = re.compile(r"List<(.+)>\Z")


def list_parameter_element_type(cql_type: Any) -> Optional[str]:
    """The element type named by a `List<T>` type text (`Integer`, `FHIR.Quantity`), else None.

    The ONE reading of a parameter's DECLARED list type, shared by the expression
    layer (which lowers the reference to the list) and the inference layer (which
    decides that a query over such a reference binds its alias per ELEMENT).
    """
    if not isinstance(cql_type, str):
        return None
    match = _LIST_TYPE_TEXT.fullmatch(cql_type.strip())
    return match.group(1).strip() if match else None


def _unwrap_type_specifier(spec: Any) -> Any:
    """Unwrap List<...>/Interval<...> wrappers to the element type specifier.

    Fluent parameters are almost always declared as ``List<FHIR.Condition>``;
    matching only on the wrapper's own ``name``/``choices`` attributes never
    matched anything, so a ``.verified()`` call on a Condition list fell back to
    the LAST registered overload — FHIRCommon's AllergyIntolerance overload —
    and every verification predicate became a comparison against the
    allergyintolerance-verification code system (CMS996's ED-STEMI population).
    """
    for _ in range(4):
        if spec is None:
            return None
        inner = getattr(spec, "element_type", None)
        if inner is None:
            break
        spec = inner
    return spec


def _match_overload(
    overloads: List[Any], resource_type: str
) -> Optional[Any]:
    """Match a fluent function overload by resource type.

    Checks the first parameter's name and type specifier against the
    provided resource_type.  Supports exact match, prefix match (for
    profile names like 'ConditionProblemsHealthConcerns' matching 'Condition'),
    and ChoiceTypeSpecifier matching.

    Returns the best-matching FunctionInfo or None.
    """
    if not overloads or not resource_type:
        return None
    rt_lower = resource_type.lower()

    # Pass 1: exact match on type specifier (most specific)
    for func in overloads:
        params = getattr(func, "parameters", None)
        if not params:
            continue
        first_param = params[0]
        ptype = getattr(first_param, "type", None)
        if ptype is None:
            continue
        # NamedTypeSpecifier (possibly wrapped in List<...>/Interval<...>):
        # exact name match. FHIR-qualified names ("FHIR.Condition") also match
        # their bare form.
        spec = _unwrap_type_specifier(ptype)
        type_name = getattr(spec, "name", None)
        if type_name:
            bare = type_name.split(".")[-1]
            if type_name.lower() == rt_lower or bare.lower() == rt_lower:
                return func
        # ChoiceTypeSpecifier: check each choice (unwrapping nested wrappers)
        choices = getattr(spec, "choices", None)
        if choices:
            for choice in choices:
                choice = _unwrap_type_specifier(choice)
                choice_name = getattr(choice, "name", None)
                if choice_name:
                    bare = choice_name.split(".")[-1]
                    if choice_name.lower() == rt_lower or bare.lower() == rt_lower:
                        return func

    # Pass 2: exact match on parameter name
    for func in overloads:
        params = getattr(func, "parameters", None)
        if not params:
            continue
        param_name = getattr(params[0], "name", "")
        if param_name and param_name.lower() == rt_lower:
            return func

    # Pass 3: prefix match on the PARAMETER TYPE — FHIR profiles are named
    # "<Base><Qualifier>", e.g. "ConditionProblemsHealthConcerns" and
    # "ConditionEncounterDiagnosis" both start with "Condition".  This is what
    # disambiguates overload families declared over different resource types
    # (FHIRCommon.verified has a Condition and an AllergyIntolerance overload);
    # without it the call fell through to whichever overload was registered
    # last, so `.verified()` on a Condition list used the AllergyIntolerance
    # code system and dropped every condition (CMS996).
    best = None
    best_len = 0
    for func in overloads:
        params = getattr(func, "parameters", None)
        if not params:
            continue
        ptype = getattr(params[0], "type", None)
        if ptype is None:
            continue
        spec = _unwrap_type_specifier(ptype)
        for candidate in [getattr(spec, "name", None)] + [
            getattr(_unwrap_type_specifier(c), "name", None)
            for c in (getattr(spec, "choices", None) or [])
        ]:
            if not candidate:
                continue
            bare = candidate.split(".")[-1].lower()
            if bare and rt_lower.startswith(bare) and len(bare) > best_len:
                best = func
                best_len = len(bare)
    if best is not None:
        return best

    # Pass 4: prefix match on the parameter NAME (legacy heuristic)
    for func in overloads:
        params = getattr(func, "parameters", None)
        if not params:
            continue
        param_name = getattr(params[0], "name", "")
        if param_name and rt_lower.startswith(param_name.lower()):
            return func

    return None


def _receiver_types(overloads: List[Any]) -> List[str]:
    """Each overload's declared receiver (first-parameter) type, as text."""
    rendered = []
    for func in overloads:
        params = getattr(func, "parameters", None)
        declared = parse_cql_type(
            format_type_specifier(getattr(params[0], "type", None) if params else None)
        )
        rendered.append(format_cql_type(declared))
    return rendered


def _match_overload_by_conversion(
    model: TypeModel, overloads: List[Any], resource_type: str
) -> Optional[Any]:
    """Rescue pass for a receiver type the name heuristic could not place.

    Ranks each overload's first parameter against the receiver with the CQL
    conversion precedence, so a profile of a declared type reaches its base
    type's overload as a subtype instead of falling through to whichever
    overload was declared last. Only the receiver's type is known here, not
    whether it is a list, so each overload is ranked for both shapes.

    Returns the unique least-converting overload, or None.
    """
    as_list = parse_cql_type(f'List<"{resource_type}">')
    as_single = parse_cql_type(f'"{resource_type}"')
    rows = []
    for func in overloads:
        params = getattr(func, "parameters", None)
        declared = parse_cql_type(format_type_specifier(getattr(params[0], "type", None) if params else None))
        if declared is None:
            # An overload whose receiver type cannot be read cannot be ranked
            # against the others.
            return None
        ranks = [
            rank for rank in (
                conversion_rank(model, as_list, declared),
                conversion_rank(model, as_single, declared),
            ) if rank is not NO_MATCH
        ]
        rows.append([min(ranks)] if ranks else [NO_MATCH])
    selection = resolve_least_converting(rows)
    return overloads[selection.index] if selection.outcome == UNIQUE else None


@dataclass
class LibraryInfo:
    """
    Information about an included library.

    Attributes:
        name: The library name/alias.
        path: The library path.
        version: The library version.
        alias: The local alias for the library.
        definitions: Dictionary of definition names to their expressions.
        functions: Dictionary of function names to FunctionInfo.
        function_overloads: Dictionary of function names to list of all overloads.
    """

    name: str
    path: str = ""
    version: Optional[str] = None
    alias: Optional[str] = None
    definitions: Dict[str, Any] = field(default_factory=dict)
    functions: Dict[str, Any] = field(default_factory=dict)
    function_overloads: Dict[str, List[Any]] = field(default_factory=dict)
    library_ast: Optional[Any] = None


@dataclass
class FunctionInfo:
    """
    Information about a CQL function definition.

    Attributes:
        name: The function name.
        parameters: List of parameter definitions.
        return_type: The return type of the function.
        expression: The function body expression.
        is_fluent: Whether this is a fluent function.
        library_alias: The alias of the library defining this function.
    """

    name: str
    parameters: List[Any] = field(default_factory=list)
    return_type: Optional[str] = None
    expression: Optional[Any] = None
    is_fluent: bool = False
    library_alias: Optional[str] = None


@dataclass
class PatientContext:
    """
    Patient context for single-patient evaluation.

    Attributes:
        patient_id: The current patient ID.
        patient_resource: The full patient resource.
    """

    patient_id: Optional[str] = None
    patient_resource: Optional[Dict[str, Any]] = None


@dataclass
class MeasurementPeriod:
    """
    Measurement period for quality measures.

    Attributes:
        start: The start date/time of the measurement period.
        end: The end date/time of the measurement period.
    """

    start: Optional[str] = None
    end: Optional[str] = None


@dataclass
class ParameterBinding:
    """
    Parameter binding with optional default value.

    Attributes:
        name: The parameter name.
        param_type: The parameter type.
        default_value: Optional default value.
        value: The current bound value.
    """

    name: str
    param_type: str = "Any"
    default_value: Optional[Any] = None
    value: Optional[Any] = None

    @property
    def placeholder(self) -> str:
        """Get the parameter placeholder for SQL."""
        return f":{self.name}"


@dataclass
class DefinitionMeta:
    """
    Metadata about a translated definition.

    Attributes:
        name: The definition name.
        shape: The RowShape of the definition's output.
        cql_type: The CQL type (Boolean, Integer, String, Resource, List<T>).
        has_resource: Whether the CTE includes a resource column.
        value_column: The column containing the scalar result.
        patient_key_col: The patient key column name.
        tracked_refs: CTE references tracked during expression translation (for JOIN generation).
    """

    name: str
    shape: RowShape
    cql_type: str = "Any"
    has_resource: bool = False
    value_column: str = "value"
    patient_key_col: str = "patient_id"
    tracked_refs: Dict[Tuple[str, str], Any] = field(default_factory=dict)
    uses_demographics: bool = False
    projects_value: bool = False  # Value-shaped Boolean lowering (selectors/navigation); predicate wrappers also project value.
    is_tuple: bool = False  # True when CTE returns a tuple (to_json(struct_pack(...)))
    sql_result_type: Optional[str] = None  # Result type hint from translated SQL (e.g., "Quantity")
    quantity_fields: Optional[set] = None  # Tuple field names known to carry Quantity values
    stores_list_value: bool = False  # True when the CTE's value column holds a whole element LIST
    source_resource_ctes: list = field(default_factory=list)
    # Transitive list of RESOURCE_ROWS CTE names this PATIENT_SCALAR non-boolean
    # definition depends on (e.g. "Lowest Systolic Reading" → Observation retrieve CTE).
    # Populated by CTEManager for non-boolean PATIENT_SCALAR definitions.
    
    # Global Definition Promotion metadata
    eligible_for_promotion: bool = False
    is_context_polluted: bool = False

    # Consumed by _collect_audit_evidence_exprs (Strategy 3) to propagate evidence
    # through scalar intermediaries into comparison-based boolean definitions.
    audit_target_expr: Optional[Any] = None
    # QA-D9S-001 (v0.0.26 D9 SKEPTIC): per-retrieve-CTE WHERE filters extracted
    # from this definition's correlated EXISTS chain, so audit evidence cites
    # only resources that actually satisfy the definition's criteria (e.g.
    # `P.performed during day of "Measurement Period"`), not every
    # valueset-matching resource. Maps retrieve CTE name -> (exists_alias,
    # [condition ASTs referencing that alias]). Populated conservatively: only
    # single-EXISTS-per-CTE, AND-chain conjuncts whose qualified references are
    # all rooted at the retrieve alias (no outer-scope references).
    population_evidence_filters: dict = field(default_factory=dict)
    # QA-D9H-001 (v0.0.26 D9 HISTORIAN): definition names this define's CQL
    # expression references (collected from the CQL AST at translate time —
    # comparison-wrapped references to count defines render inside SQLRaw
    # nodes that the SQL AST CTE-name walker deliberately cannot see).
    # _resolve_source_resource_ctes seeds its walk with these names so a
    # boolean population referencing `CountDef >= N` inherits the count
    # define's source resource CTEs and evidence filters.
    referenced_definitions: list = field(default_factory=list)
    # Stored audit target SQL expression (SQLSubquery) from First/Last attribution.
    # When a definition like "Lowest Systolic Reading" uses First() on a RESOURCE_ROWS
    # source, the winning resource's ID subquery is stored here so that downstream
    # comparisons can populate the `target` field even after CTE serialization.

    # Authoritative structural CQL type from the post-translation TypeMapBuilder
    # (fhir4ds/cql/translator/type_map.py). Additive in v0.0.16: the legacy
    # cql_type string above remains the lowering-dispatch surface and is NEVER
    # back-filled by the builder; cql_type_ref is consumed by the $cql facade
    # serializer (metadata-first) and downstream tooling.
    cql_type_ref: Optional[Any] = None  # CQLTypeRef; Any-typed to avoid an import cycle

    @property
    def is_scalar(self) -> bool:
        """True if definition produces exactly one value per patient."""
        return self.shape == RowShape.PATIENT_SCALAR

    @property
    def is_scalar_boolean(self) -> bool:
        """Whether this define produces one nullable Boolean value per patient."""
        return (
            self.shape == RowShape.PATIENT_SCALAR
            and not self.has_resource
            and self.cql_type == "Boolean"
        )

    @property
    def is_predicate_boolean(self) -> bool:
        """Whether this Boolean uses predicate wrapping and full audit evidence."""
        return self.is_scalar_boolean and not self.projects_value

    @property
    def is_row_presence_boolean(self) -> bool:
        """Scalar Boolean definitions always carry their nullable value."""
        return False

    @property
    def is_multi_row(self) -> bool:
        """True if definition produces 0..N rows per patient."""
        return self.shape in (RowShape.RESOURCE_ROWS, RowShape.PATIENT_MULTI_VALUE)


@dataclass
class SQLTranslationContext:
    """
    Context for CQL to SQL translation.

    Manages symbol tables, scope management, parameter tracking,
    and library resolution state.

    Attributes:
        current_context: The current CQL context ('Patient', 'Population', etc.).
        library_name: The name of the current library being translated.
        library_version: The version of the current library.
        parameters: Dictionary of parameter name to ParameterInfo.
        definitions: Dictionary of definition name to SQL expression (string).
        definition_asts: Dictionary of definition name to SQLExpression AST nodes.
        includes: Dictionary of library alias to LibraryInfo.
        valuesets: Dictionary of valueset name to URL.
        valueset_codesystems: CodeSystem override names declared for each ValueSet.
        codesystems: Dictionary of codesystem name to URL.
        codes: Dictionary of code name to code info.
        scopes: Stack of scope levels.
        current_scope_level: The current scope nesting level.
        resource_alias: The current resource alias (for query context).
        cte_counter: Counter for generating unique CTE names.
        param_counter: Counter for assigning parameter indices.
    """

    # Default context is "Patient" per CQL specification §2.3:
    # "CQL is defined to run in the context of a single patient by default."
    # Override to "Population" for population-level measures.
    current_context: str = CQL_PATIENT_CONTEXT
    library_name: Optional[str] = None
    library_version: Optional[str] = None

    # Symbol tables
    parameters: Dict[str, ParameterInfo] = field(default_factory=dict)
    definitions: Dict[str, str] = field(default_factory=dict)
    definition_asts: Dict[str, Any] = field(default_factory=dict)  # Store AST nodes alongside SQL strings
    includes: Dict[str, LibraryInfo] = field(default_factory=dict)
    _unresolved_includes: Set[str] = field(default_factory=set)
    valuesets: Dict[str, str] = field(default_factory=dict)
    valueset_codesystems: Dict[str, List[str]] = field(default_factory=dict)
    codesystems: Dict[str, str] = field(default_factory=dict)
    codesystem_versions: Dict[str, str] = field(default_factory=dict)
    codes: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    # CQL 2.0 model definitions (trial-use, chunk CQL20-E):
    # `define type` named class types — name -> element list
    # [(element_name, cql_type_str), ...] plus model metadata.
    declared_types: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # `define context <X> of type T with key { ... }` — context name ->
    # {context_type, key_elements}.
    declared_contexts: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # `define implicit|explicit conversion from A to B using F` declarations.
    declared_conversions: List[Dict[str, Any]] = field(default_factory=list)
    # CQL 2.0 `define context` binding active for this library's
    # `context` statement (None when not declared): name/context_type/
    # key_elements of the declared context.
    active_context_info: Optional[Dict[str, Any]] = None

    # Function definitions in current library
    _functions: Dict[str, FunctionInfo] = field(default_factory=dict)
    # Overloaded function storage: name -> list of all overloads
    _function_overloads: Dict[str, List[FunctionInfo]] = field(default_factory=dict)

    # All definition names (for forward reference resolution)
    _definition_names: Set[str] = field(default_factory=set)

    # Scope management
    scopes: List[Scope] = field(default_factory=list)
    current_scope_level: int = 0

    # Cycle detection for definition resolution
    _resolving_definitions: Set[str] = field(default_factory=set)

    # Query context
    resource_alias: Optional[str] = None
    resource_type: Optional[str] = None
    # Maps query alias names to their FHIR resource types for overload resolution
    _alias_resource_types: Dict[str, str] = field(default_factory=dict)
    # While a function-promotion CTE is being built, the synthetic alias that
    # stands for the promoted function's parameter, mapped to that parameter's
    # declared type. It is also registered in ``_alias_resource_types`` with
    # the source's resource type, which is the type of the ROW, not of the
    # parameter; overload resolution must see the declared type.
    _promotion_parameter_types: Dict[str, str] = field(default_factory=dict)

    # Patient context tracking for correlated subqueries
    patient_alias: Optional[str] = None  # e.g., "_pt" when in "FROM patients _pt"
    current_patient_id: Optional[str] = None  # For single-patient evaluation

    # Single-patient evaluation context
    _patient_context: PatientContext = field(default_factory=PatientContext)

    # Dedicated field retained for backward API compatibility; always kept
    # in sync with _parameter_bindings["Measurement Period"] by set_measurement_period().
    _measurement_period: MeasurementPeriod = field(default_factory=MeasurementPeriod)

    # Generic parameter bindings: maps parameter name → (start, end) tuple for
    # interval parameters, or scalar value for non-interval parameters.
    # Populated from both runtime arguments and CQL default values.
    _parameter_bindings: Dict[str, Any] = field(default_factory=dict)

    # CQL 2.0 include `bind` clauses (FHIR-33126): parameter name in an
    # INCLUDED library → the SQL expression the bind expression translated
    # to in the INCLUDING library's context. Checked BEFORE bindings (a
    # bind clause "overrides any parameter values provided by the
    # evaluation environment"). Only ever populated on child (included
    # library) contexts.
    _parameter_bound_expressions: Dict[str, Any] = field(default_factory=dict)

    # CQL 2.0 #DefaultComparisonPrecision (FHIR-41326): the effective
    # precision precision-less Date/DateTime/Time comparisons in THIS
    # library are lowered at, or None for the spec default (millisecond).
    default_comparison_precision: Optional[str] = None

    # CQL specification version this library is translated for. Selects
    # version-dependent operator semantics (currently the successor/
    # predecessor Decimal step: CQL <= 1.5.3 = fixed 10^-8, CQL 2.0 =
    # authored precision). Set from the translator's `cql_version` option;
    # included libraries inherit the including library's value.
    cql_version: str = DEFAULT_CQL_VERSION
    # The CQL evaluation request (FHIR4-167): an ``EvaluationRequest`` from
    # ``fhir4ds.evaluation`` whose timestamp Now/Today/TimeOfDay
    # denote and whose offset offset-less DateTimes assume. Explicit; default
    # UTC. Typed loosely because context.py must not import the DuckDB layer.
    evaluation_request: Optional[object] = None

    # Execution context type
    _context_type: str = "Unfiltered"

    # Configuration
    _use_fhirpath_udfs: bool = True
    _connection: Optional[Any] = None
    # STRICT PROFILE MODE (default ON). When True, a profile-qualified retrieve
    # returns only resources whose `meta.profile` declares that canonical — the
    # US Core / QI-Core membership rule. When False the `meta.profile` conjunct
    # is omitted, so a profiled retrieve matches resources of the base type
    # (useful for data that does not populate meta.profile). The negation-profile
    # EXCLUSION stays active in both modes.
    strict_profiles: bool = True
    _audit_mode: bool = False
    _audit_expressions: bool = True  # False → population-only audit (no expression wrapping)
    _audit_or_strategy: str = "true_branch"

    # Counters
    cte_counter: int = 0
    param_counter: int = 0
    _subquery_cte_counter: int = 0

    # CTE name tracking
    _used_cte_names: Set[str] = field(default_factory=set)

    # Let variables (for query-scope bindings) - maps name to SQL AST expression
    let_variables: Dict[str, Any] = field(default_factory=dict)
    _let_clause_asts: Dict[str, Any] = field(default_factory=dict)

    # Let-variable CTEs: promoted from inline to CTE when referenced many times.
    # Maps definition_name -> {let_cte_name: SQLSelect body}.
    # Injected into the final SQLFragment right before each definition's CTE,
    # so they can reference earlier definition CTEs.
    _let_variable_ctes: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    _let_cte_promotion_counts: Dict[tuple, int] = field(default_factory=dict)

    # Tracks the definition currently being translated (for let-variable CTE grouping).
    _current_definition: Optional[str] = None

    # Expression definitions (named expressions in CQL)
    expression_definitions: Dict[str, Any] = field(default_factory=dict)

    # CTEs accumulated during translation
    _ctes: List[Any] = field(default_factory=list)

    # Query builder for tracking CTE references and generating JOINs
    query_builder: Optional["SQLQueryBuilder"] = None

    # Definition metadata
    definition_meta: Dict[str, DefinitionMeta] = field(default_factory=dict)

    # Global Definition Promotion: track which definitions should be emitted
    # as global CTEs and referenced via subquery lookups to prevent explosion.
    promoted_definitions: Set[str] = field(default_factory=set)
    definition_ref_counts: Dict[str, int] = field(default_factory=dict)

    # Function Promotion: detect functions called N+ times with params from same source CTE.
    # Key: (func_name, source_cte_name) -> call count
    function_ref_counts: Dict[Tuple[str, str], int] = field(default_factory=dict)
    function_transitive_counts: Dict[Tuple[str, str], int] = field(default_factory=dict)
    promoted_functions: Dict[Tuple[str, str], int] = field(default_factory=dict)
    # Function call graph: func_name -> set of func_names it calls
    function_call_graph: Dict[str, Set[str]] = field(default_factory=dict)

    # Function promotion CTEs: (func_name, source_cte_name) -> {cte_name: SQLSelect}
    _function_promotion_ctes: Dict[Tuple[str, str], Dict[str, Any]] = field(default_factory=dict)
    # Successfully promoted (func_name, source_cte) pairs (CTEs that were actually built)
    _promoted_cte_keys: Set[Tuple[str, str]] = field(default_factory=set)
    # Sources whose retrieve CTE name gains a distinguishing profile suffix
    # at phase-2 (explosive-rule promotion skips them; CMS156).
    _promotion_suffixed_sources: Set[str] = field(default_factory=set)
    # Post-Phase-3 dependencies: (func_name, source_cte) -> set of definition names
    # referenced by the resolved CTE body (direct references only, not transitive)
    _function_cte_deps: Dict[Tuple[str, str], Set[str]] = field(default_factory=dict)

    # Warnings
    warnings: TranslationWarnings = field(default_factory=TranslationWarnings)

    # Strict mode - treat warnings as errors
    strict_mode: bool = False

    # lower-cased names in the connection's `duckdb_functions()` once read (the
    # unknown-function check); None until then, reset by `clear()` so a UDF
    # registered since the previous translation is seen.
    sql_function_names: Optional[Set[str]] = None

    # Included definition tracking
    _included_definition_names: Set[str] = field(default_factory=set)

    # Alias scope stack for Any/All expressions
    _alias_scopes: List[str] = field(default_factory=list)

    # Column registry for precomputed columns
    column_registry: ColumnRegistry = field(default_factory=ColumnRegistry)

    # FHIR Schema registry for dynamic type queries (Task B1)
    fhir_schema: Optional["FHIRSchemaRegistry"] = None

    # Extension paths for profile virtual properties (versioned)
    extension_paths: Optional[Dict[str, Any]] = None

    # Profile registry for QI Core profile/model knowledge (Layer 2)
    profile_registry: Optional["ProfileRegistry"] = None
    # Data-model using declarations of the library being translated (e.g.
    # ['USQualityCore', 'USCore', 'FHIR']), by local name. FHIR4-116: a
    # model-QUALIFIED retrieve is resolved in its model only, and a model this
    # library does not declare is a translation error (CQL 1.5.3 Developer's
    # Guide 3.2). Set per library by the translator's `_setup_context`; read
    # through `models_in_scope()`, which answers for an INLINED body too.
    declared_models: "frozenset[str]" = frozenset()

    # Precomputed column name mappings (FHIRPath → SQL column), from versioned FHIR R4 dir
    column_mappings: Optional[Dict[str, str]] = None

    # Choice type column prefixes (e.g., {"value", "onset", "effective"}), from versioned FHIR R4 dir
    choice_type_prefixes: Optional[Set[str]] = None

    # Dynamic component code to column mapping (Tier 7: E2)
    # Maps LOINC codes or code names to precomputed column names
    # E.g., "8480-6" -> "systolic_value"
    component_code_to_column: Dict[str, str] = field(default_factory=dict)

    # Patient demographics CTE available for age calculations
    has_patient_demographics_cte: bool = False

    # Shared FunctionInliner for expand-then-translate architecture
    # Initialized once in translator.py, reused across all expression translations
    function_inliner: Optional[Any] = None

    # Cached FluentFunctionTranslator for the hardcoded registry path
    _fluent_translator: Optional[Any] = None

    # Phase 3 (medterm4ds subsumption): when True, the translator emits SQL
    # that consults the pre-populated ``terminology_closure`` table for
    # ``Code X ~ Code Y``, ``Code X is Code Y`` and ``Descendents(X)``.
    # When False (default), the translator emits the byte-identical SQL that
    # the conformance baseline expects — preserving INV-1 (zero regression).
    # Callers set this via ``set_closure_table_loaded(True)`` after running
    # ``fhir4ds.cql.terminology.closure.build_closure_table``.
    _closure_table_loaded: bool = False

    def __post_init__(self):
        """Initialize the root scope, default parameter bindings, and profile registry."""
        if not self.scopes:
            self.scopes.append(Scope(level=0))
        # Pre-register "Measurement Period" with (None, None) so that expression
        # translation emits {mp_start}/{mp_end} template placeholders even when no
        # concrete dates have been set.  This mirrors what _process_parameters does
        # for CQL-declared interval parameters.
        if CQL_MEASUREMENT_PERIOD not in self._parameter_bindings:
            self._parameter_bindings[CQL_MEASUREMENT_PERIOD] = (None, None)

        # Guarantee profile_registry is always available (Context SSOT invariant).
        # Downstream code must never fall back to get_default_profile_registry().
        if self.profile_registry is None:
            import logging
            _logger = logging.getLogger(__name__)
            _logger.debug(
                "SQLTranslationContext created without profile_registry; "
                "falling back to default. This should be fixed at the call site."
            )
            from ..translator.profile_registry import get_default_profile_registry
            self.profile_registry = get_default_profile_registry()

    def push_scope(self) -> int:
        """
        Push a new scope onto the scope stack.

        Returns:
            The new scope level.
        """
        self.current_scope_level += 1
        self.scopes.append(Scope(level=self.current_scope_level))
        return self.current_scope_level

    def pop_scope(self) -> Optional[Scope]:
        """
        Pop the current scope from the scope stack.

        Returns:
            The popped scope, or None if at root scope.
        """
        if len(self.scopes) <= 1:
            return None

        scope = self.scopes.pop()
        self.current_scope_level -= 1
        return scope

    def add_symbol(self, name: str, symbol_type: str, sql_expr: Optional[str] = None, cql_type: Optional[str] = None, union_expr: Any = None, ast_expr: Any = None, table_alias: Optional[str] = None, cte_name: Optional[str] = None, source_ast: Any = None) -> None:
        """
        Add a symbol to the current scope.

        Args:
            name: The symbol name.
            symbol_type: The type of symbol.
            sql_expr: The SQL expression for this symbol (string, used in Phase 3).
            cql_type: The CQL type of the symbol.
            union_expr: Optional SQLUnion object when the source is a union (to avoid scalar context issues).
            ast_expr: AST expression object (set during Phase 1, should not call to_sql() until Phase 3).
            table_alias: Table alias for CTE references (e.g., "ESRDEncounter" -> table alias in JOIN).
            cte_name: CTE name this alias points to (e.g., "Encounter: ValueSet").
            source_ast: Authored CQL query-source AST for alias symbols (WP-59).
        """
        symbol = SymbolInfo(
            name=name,
            symbol_type=symbol_type,
            sql_expr=sql_expr,
            cql_type=cql_type,
            scope_level=self.current_scope_level,
            union_expr=union_expr,
            ast_expr=ast_expr,
            source_ast=source_ast,
            table_alias=table_alias,
            cte_name=cte_name,
        )
        self.scopes[-1].symbols[name] = symbol

    def lookup_symbol(self, name: str) -> Optional[SymbolInfo]:
        """
        Look up a symbol in the scope chain.

        Searches from the current scope outward to the root scope.
        Stops at barrier scopes to prevent caller aliases from leaking
        into inlined function bodies.

        Args:
            name: The symbol name to look up.

        Returns:
            The symbol info, or None if not found.
        """
        # Search scopes from innermost to outermost
        for scope in reversed(self.scopes):
            if name in scope.symbols:
                return scope.symbols[name]
            # Stop at barrier scopes (function inlining boundary)
            if scope.barrier:
                break

        # Check parameters
        if name in self.parameters:
            param = self.parameters[name]
            return SymbolInfo(
                name=name,
                symbol_type="parameter",
                cql_type=param.cql_type,
            )

        # Check definitions
        if name in self.definitions:
            return SymbolInfo(
                name=name,
                symbol_type="definition",
                sql_expr=self.definitions[name],
            )

        return None

    def add_alias(self, alias: str, sql_expr: Optional[str] = None, union_expr: Any = None, ast_expr: Any = None, table_alias: Optional[str] = None, cte_name: Optional[str] = None, cql_type: Optional[str] = None, source_ast: Any = _UNSET) -> None:
        """
        Add a query alias to the current scope.

        Args:
            alias: The alias name.
            sql_expr: Optional SQL expression for the alias (for complex sources, string form).
            union_expr: Optional SQLUnion object when the source is a union (to avoid scalar context issues).
            ast_expr: AST expression object (set during Phase 1, should not call to_sql() until Phase 3).
            table_alias: Table alias for CTE references (e.g., "ESRDEncounter" -> table alias in JOIN).
            cte_name: CTE name this alias points to (e.g., "Encounter: ValueSet").
            cql_type: The CQL type of the alias' value when it is statically known
                (an aggregate accumulator takes its starting value's type, FHIR4-83).
            source_ast: Authored CQL query-source AST that this alias ranges over.
                When omitted, preserves any ``source_ast`` already set on the
                same-scope binding without inheriting from outer/popped scopes.
        """
        if source_ast is _UNSET:
            existing = self.scopes[-1].symbols.get(alias)
            resolved_source_ast = existing.source_ast if existing is not None else None
        else:
            resolved_source_ast = source_ast
        self.scopes[-1].aliases.add(alias)
        self.add_symbol(alias, "alias", sql_expr=sql_expr, cql_type=cql_type, union_expr=union_expr, ast_expr=ast_expr, table_alias=table_alias, cte_name=cte_name, source_ast=resolved_source_ast)

    def get_alias_source_ast(self, name: str) -> Any:
        """Return the authored CQL source AST for an in-scope query alias, else None."""
        symbol = self.lookup_symbol(name)
        if symbol is not None and getattr(symbol, "symbol_type", None) == "alias":
            return getattr(symbol, "source_ast", None)
        return None

    def is_alias(self, name: str) -> bool:
        """
        Check if a name is a query alias.

        Respects barrier scopes to prevent caller aliases from leaking
        into inlined function bodies.

        Args:
            name: The name to check.

        Returns:
            True if the name is an alias in any scope (up to the nearest barrier).
        """
        for scope in reversed(self.scopes):
            if name in scope.aliases:
                return True
            if scope.barrier:
                break
        return False

    def push_alias_scope(self, alias: str) -> None:
        """
        Push a new scope with an alias for lambda expression evaluation.

        This is used for Any/All expressions where an alias needs to be
        temporarily available during condition translation.

        Args:
            alias: The alias name to add to the new scope.
        """
        self.push_scope()
        self.add_alias(alias)

    def pop_alias_scope(self) -> None:
        """
        Pop the scope created by push_alias_scope.

        This removes the temporary alias scope after lambda condition evaluation.
        """
        self.pop_scope()

    def add_parameter(self, name: str, cql_type: Optional[str] = None, default_value: Optional[Any] = None) -> ParameterInfo:
        """
        Add a parameter definition.

        Args:
            name: The parameter name.
            cql_type: The CQL type of the parameter.
            default_value: Optional default value.

        Returns:
            The created ParameterInfo.
        """
        self.param_counter += 1
        param = ParameterInfo(
            name=name,
            cql_type=cql_type,
            default_value=default_value,
            sql_param_index=self.param_counter,
            placeholder=f":{name}",
        )
        self.parameters[name] = param
        return param

    def is_list_typed_parameter(self, name: str) -> bool:
        """True when *name* is a parameter declared `List<T>` — its value IS a list.

        CQL 1.5 §Query binds a query-source alias to each ELEMENT of the source
        collection, so a reference to such a parameter is a LIST VALUE wherever a
        define whose value is a list would be one (WP-33 doctrine: a list-parameter
        reference is its list). Decided from the DECLARED type, never from a value's
        shape — an unbound parameter and an empty list are both `List<T>`.
        """
        param = self.parameters.get(name)
        if param is None:
            return False
        return list_parameter_element_type(param.cql_type) is not None

    def add_include(self, alias: str, path: str, version: Optional[str] = None) -> LibraryInfo:
        """
        Add an included library.

        Args:
            alias: The local alias for the library.
            path: The library path.
            version: The library version.

        Returns:
            The created LibraryInfo.
        """
        lib = LibraryInfo(name=alias, path=path, version=version)
        self.includes[alias] = lib
        return lib

    def mark_include_unresolved(self, alias: str) -> None:
        """Mark an included library as unresolved (no library_loader available)."""
        self._unresolved_includes.add(alias)

    def is_include_unresolved(self, alias: str) -> bool:
        """Check if an included library was not resolved."""
        return alias in self._unresolved_includes

    def add_valueset(
        self, name: str, url: str, codesystems: Optional[List[str]] = None
    ) -> None:
        """
        Add a valueset definition.

        Args:
            name: The valueset name.
            url: The valueset URL.
            codesystems: Optional CQL CodeSystem override references.
        """
        self.valuesets[name] = url
        if codesystems is not None:
            self.valueset_codesystems[name] = list(codesystems)

    def define_valueset(
        self, name: str, url: str, codesystems: Optional[List[str]] = None
    ) -> None:
        """
        Define a valueset (alias for add_valueset for compatibility).

        Args:
            name: The valueset name.
            url: The valueset URL.
            codesystems: Optional CQL CodeSystem override references.
        """
        self.valuesets[name] = url
        if codesystems is not None:
            self.valueset_codesystems[name] = list(codesystems)

    def add_codesystem(self, name: str, url: str, version: Optional[str] = None) -> None:
        """
        Add a codesystem definition.

        Args:
            name: The codesystem name.
            url: The codesystem URL.
            version: Optional code system version.
        """
        self.codesystems[name] = url
        if version is not None:
            self.codesystem_versions[name] = version

    def add_code(
        self,
        name: str,
        codesystem: str,
        code: str,
        display: Optional[str] = None,
        version: Optional[str] = None,
    ) -> None:
        """
        Add a code definition.

        Args:
            name: The code name.
            codesystem: The codesystem name.
            code: The code value.
            display: Optional display string.
            version: Optional code system version.
        """
        code_info = {
            "codesystem": codesystem,
            "code": code,
            "display": display,
        }
        if version is not None:
            code_info["version"] = version
        self.codes[name] = code_info

    def add_definition(self, name: str, sql_expr: Optional[str] = None, ast_expr: Optional[Any] = None) -> None:
        """
        Add a named definition with optional AST node.

        Store AST nodes directly to preserve structure. Only render at final output.

        Args:
            name: The definition name.
            sql_expr: Optional SQL expression string (legacy - will be phased out).
            ast_expr: Optional SQLExpression AST node for structural analysis.
        """
        if ast_expr is not None:
            self.definition_asts[name] = ast_expr
        if sql_expr is not None:
            self.definitions[name] = sql_expr
        elif ast_expr is not None:
            # Store the AST node directly — render only at final output (A-1)
            self.definitions[name] = ast_expr

    def get_definition(self, name: str) -> Optional[Any]:
        """
        Get a named definition by name.

        Args:
            name: The definition name.

        Returns:
            The SQL expression (str or SQLExpression AST node), or None if not found.
            During migration, this may return either a string or an AST node.
            Callers should handle both types.
        """
        return self.definitions.get(name)

    def get_definition_ast(self, name: str) -> Optional[Any]:
        """
        Get a named definition's AST node by name.

        Args:
            name: The definition name.

        Returns:
            The SQLExpression AST node, or None if not found.
        """
        return self.definition_asts.get(name)

    def get_definition_meta(self, name: str) -> Optional["DefinitionMeta"]:
        """
        Get metadata for a named definition.

        Args:
            name: The definition name.

        Returns:
            The DefinitionMeta, or None if not found.
        """
        return self.definition_meta.get(name)

    def generate_cte_name(self, prefix: str = "cte") -> str:
        """
        Generate a unique CTE name.

        Args:
            prefix: The prefix for the CTE name.

        Returns:
            A unique CTE name.
        """
        self.cte_counter += 1
        return f"{prefix}_{self.cte_counter}"

    def add_cte(self, cte: Any) -> None:
        """
        Add a CTE definition.

        Args:
            cte: The CTEDefinition to add.
        """
        # Avoid duplicates by name
        existing_names = {c.name for c in self._ctes}
        if cte.name not in existing_names:
            self._ctes.append(cte)

    def get_ctes(self) -> List[Any]:
        """
        Get all accumulated CTEs.

        Returns:
            List of CTEDefinition objects.
        """
        return list(self._ctes)

    def clear_ctes(self) -> None:
        """Clear all accumulated CTEs."""
        self._ctes.clear()

    def set_resource_context(self, alias: str, resource_type: str) -> None:
        """
        Set the current resource context for a query.

        Args:
            alias: The resource alias.
            resource_type: The FHIR resource type.
        """
        self.resource_alias = alias
        self.resource_type = resource_type

    def models_in_scope(self) -> "frozenset[str]":
        """Local names of the data models declared by the library whose code is
        being translated right now.

        That is the CURRENT library, except while a definition or function from an
        INCLUDED library is being inlined: a model reference is resolved in the
        library that wrote it (CQL 1.5.3 Developer's Guide 3: "Data model references
        are not included from referenced libraries"), so an inlined body is checked
        against ITS library's `using` declarations. Without this, a measure that
        declares only `using FHIR` could not call an included function whose body
        uses a model that library declares.
        """
        inlining = getattr(self, "_current_inlining_library", None)
        if inlining is not None:
            for key, info in (getattr(self, "includes", None) or {}).items():
                if inlining not in (key, getattr(info, "alias", None), getattr(info, "name", None)):
                    continue
                usings = getattr(getattr(info, "library_ast", None), "using", None)
                if usings is not None:
                    return frozenset(
                        using.alias or using.model.rsplit(".", 1)[-1] for using in usings
                    )
        return self.declared_models

    @contextmanager
    def inlined_library(self, library: Optional[str]) -> Iterator[None]:
        """Scope within which translated code comes from the INCLUDED library `library`.

        Yields, then restores the previous library. Use it around the translation of a
        function body the inliner expanded: the inliner marks the library only while it
        EXPANDS the body, and the caller translates the result afterwards. `None` leaves
        the current library in place.

        WP-62 NOTE: a barrier scope here (hiding caller aliases from the expanded
        body) is the spec-exact lexical fix for UNQUOTED declarations captured by
        caller aliases, but it regressed FHIR4-56/FHIR4-60 (method-form receivers
        and substituted args ARE caller aliases resolved during body
        translation) and 12 DQM measures. The unquoted capture is therefore
        pinned xfail in test_wp62_named_code_alias_collision.py; the durable fix
        needs the inliner to distinguish body-authored identifiers from
        substituted receiver/arg references before any scope fence. The QUOTED
        spelling (how real content references codes — CMS146's own ``"C"``) is
        fixed without the barrier.
        """
        previous = getattr(self, "_current_inlining_library", None)
        if library is not None:
            self._current_inlining_library = library
        try:
            yield
        finally:
            self._current_inlining_library = previous

    def clear_resource_context(self) -> None:
        """Clear the current resource context."""
        self.resource_alias = None
        self.resource_type = None

    def get_resource_column(self, alias: Optional[str] = None) -> str:
        """
        Get the resource column reference for the given alias.

        Args:
            alias: The alias (uses current resource_alias if None).

        Returns:
            The column reference (e.g., "P.resource").
        """
        alias = alias or self.resource_alias
        if alias:
            return f"{alias}.resource"
        return "resource"

    def is_patient_context(self) -> bool:
        """Check if we're in Patient context."""
        return self.current_context == CQL_PATIENT_CONTEXT

    def is_population_context(self) -> bool:
        """Check if we're in Population context."""
        return self.current_context == "Population"

    def set_context(self, context_name: str) -> None:
        """
        Set the current CQL context.

        Args:
            context_name: The context name ('Patient', 'Population', etc.).
        """
        self.current_context = context_name

    # -------------------------------------------------------------------------
    # Additional methods for compatibility with translator.py version
    # -------------------------------------------------------------------------

    def clear(self) -> None:
        """Reset the context to initial state.

        Clears all per-translation state while preserving configuration that
        is expensive to rebuild (fhir_schema, profile_registry, column_mappings,
        choice_type_prefixes, extension_paths, connection, audit settings) and
        definition_meta which is populated during library processing and needed
        across translate_library → translate_library_to_population_sql calls.
        """
        self.definitions.clear()
        self.parameters.clear()
        self.includes.clear()
        self._functions.clear()
        self._function_overloads.clear()
        self.valuesets.clear()
        self.valueset_codesystems.clear()
        self.codesystems.clear()
        self.codesystem_versions.clear()
        # S22f-promotion review fix 1: stale context-patient property
        # markers poison later translations on a REUSED context (the
        # per-define cleanup in translator.py handles the intra-library
        # case; this handles context reuse across libraries).
        if getattr(self, "_patient_property_defs", None):
            self._patient_property_defs.clear()
        self.codes.clear()
        self.declared_types.clear()
        self.declared_contexts.clear()
        self.declared_conversions.clear()
        self._ctes.clear()
        self._patient_context = PatientContext()
        self._measurement_period = MeasurementPeriod()
        self._parameter_bindings = {}
        self._parameter_bound_expressions = {}
        # CQL 2.0 declared-context binding (CQL20-E, AMUX-152 #16): reset
        # so a REUSED context never leaks the previous library's declared
        # context into the next translation.
        self.active_context_info = None
        self.default_comparison_precision = None
        # CQL specification version is translation-wide policy; the owning
        # translator re-applies its configured value in _setup_context, so a
        # reset must not leave a previous library's version in place.
        self.cql_version = DEFAULT_CQL_VERSION
        self.declared_models = frozenset()
        self._context_type = "Unfiltered"
        self._definition_names.clear()
        self._included_definition_names.clear()
        # The connection's function-name snapshot (unknown-function check) is
        # per translation: a UDF registered since the last one must be seen.
        self.sql_function_names = None
        self._alias_scopes.clear()
        self._alias_resource_types.clear()
        self._used_cte_names.clear()
        self._subquery_cte_counter = 0
        self.scopes.clear()
        self.scopes.append(Scope(level=0))
        self.current_scope_level = 0
        self.function_inliner = None
        self._fluent_translator = None
        # Per-translation state that was previously missed
        self.definition_asts.clear()
        self.let_variables.clear()
        self._let_clause_asts.clear()
        self.expression_definitions.clear()
        # NOTE: definition_meta is intentionally NOT cleared here — it is
        # populated during translate_library() for included libraries and
        # read during translate_library_to_population_sql().
        self.warnings = TranslationWarnings()
        self.column_registry = ColumnRegistry()
        self.component_code_to_column.clear()
        self.cte_counter = 0
        self.param_counter = 0
        self.query_builder = None
        self.resource_alias = None
        self.resource_type = None
        self.patient_alias = None
        self.current_patient_id = None
        self.current_context = CQL_PATIENT_CONTEXT
        self.library_name = None
        self.library_version = None
        self.has_patient_demographics_cte = False
        # Reset function promotion state
        self.function_ref_counts.clear()
        self.function_transitive_counts.clear()
        self.promoted_functions.clear()
        self.function_call_graph.clear()
        self._function_promotion_ctes.clear()
        self._promoted_cte_keys.clear()
        self._promotion_suffixed_sources.clear()
        self._function_cte_deps.clear()
        # Reset audit retrieve CTE names so stale names don't persist across calls
        if hasattr(self, '_audit_retrieve_cte_names'):
            self._audit_retrieve_cte_names = set()
        # Reset audit definition CTE names (definition CTEs with _audit_item passthrough)
        if hasattr(self, '_audit_definition_cte_names'):
            self._audit_definition_cte_names = set()

    # -------------------------------------------------------------------------
    # Configuration methods
    # -------------------------------------------------------------------------

    @property
    def fluent_translator(self):
        """Lazily create and cache a FluentFunctionTranslator for registry functions."""
        if self._fluent_translator is None:
            from ..translator.fluent_functions import FluentFunctionTranslator
            self._fluent_translator = FluentFunctionTranslator(self, lightweight=True)
        return self._fluent_translator

    @property
    def use_fhirpath_udfs(self) -> bool:
        """Whether to use FHIRPath UDFs for property access."""
        return self._use_fhirpath_udfs

    def set_use_fhirpath_udfs(self, value: bool) -> None:
        """Set whether to use FHIRPath UDFs."""
        self._use_fhirpath_udfs = value

    @property
    def audit_mode(self) -> bool:
        """Whether to emit audit structs wrapping boolean results."""
        return self._audit_mode

    def set_audit_mode(self, value: bool) -> None:
        """Set whether to use audit mode."""
        self._audit_mode = value

    @property
    def audit_expressions(self) -> bool:
        """Whether to wrap individual boolean expressions in audit macros.

        When True (default), AND/OR/NOT/comparisons are wrapped in audit_and,
        audit_or, etc.  When False (population-only audit), only retrieve CTEs
        carry _audit_item and the final population SELECT collects evidence —
        no expression-depth explosion.
        """
        return self._audit_expressions

    def set_audit_expressions(self, value: bool) -> None:
        """Set whether to wrap expressions in audit macros."""
        self._audit_expressions = value

    @property
    def audit_or_strategy(self) -> str:
        """The audit OR strategy: 'true_branch' or 'all'."""
        return self._audit_or_strategy

    def set_audit_or_strategy(self, value: str) -> None:
        """Set the audit OR strategy."""
        self._audit_or_strategy = value

    @property
    def connection(self) -> Optional[Any]:
        """Get the DuckDB connection if set."""
        return self._connection

    def set_connection(self, connection: Any) -> None:
        """Set the DuckDB connection."""
        self._connection = connection

    @property
    def closure_table_loaded(self) -> bool:
        """Phase 3: True when ``terminology_closure`` is populated for this build.

        When True, the translator emits SQL that consults the closure table
        for code equivalence / ``is`` / ``Descendents``. When False (the
        default), the translator emits byte-identical SQL to the pre-Phase-3
        baseline (INV-1 — zero regression).
        """
        return self._closure_table_loaded

    def set_closure_table_loaded(self, value: bool) -> None:
        """Phase 3: signal that the closure table is populated.

        Set to True only after ``build_closure_table`` has loaded rows for
        the library being translated. Set back to False before translating
        a library without a populated closure table on the same connection.
        """
        self._closure_table_loaded = bool(value)

    @property
    def context_type(self) -> str:
        """Get the current execution context type."""
        return self._context_type

    def set_context_type(self, context_type: str) -> None:
        """Set the execution context type."""
        self._context_type = context_type

    def set_resource_type(self, resource_type: Optional[str]) -> None:
        """Set the current resource type for fluent function context."""
        self.resource_type = resource_type

    # -------------------------------------------------------------------------
    # Backward compatibility properties
    # -------------------------------------------------------------------------

    @property
    def _definitions(self) -> Dict[str, Any]:
        """Alias for definitions for backward compatibility with translator.py."""
        return self.definitions

    @_definitions.setter
    def _definitions(self, value: Dict[str, Any]) -> None:
        """Setter for backward compatibility."""
        self.definitions = value

    # -------------------------------------------------------------------------
    # Patient context methods
    # -------------------------------------------------------------------------

    @property
    def patient_context(self) -> PatientContext:
        """Get the current patient context."""
        return self._patient_context

    def set_patient_id(self, patient_id: str) -> None:
        """Set the current patient ID."""
        self._patient_context.patient_id = patient_id

    def set_patient_resource(self, resource: Dict[str, Any]) -> None:
        """Set the full patient resource."""
        self._patient_context.patient_resource = resource

    # -------------------------------------------------------------------------
    # Measurement period methods (synced with generic _parameter_bindings)
    # -------------------------------------------------------------------------

    @property
    def measurement_period(self) -> MeasurementPeriod:
        """Get the measurement period."""
        return self._measurement_period

    def set_measurement_period(
        self, start: Optional[str] = None, end: Optional[str] = None
    ) -> None:
        """Set the measurement period and mirror it into generic parameter bindings."""
        if start:
            self._measurement_period.start = start
        if end:
            self._measurement_period.end = end
        # Always keep generic bindings in sync for "Measurement Period".
        # Registers (None, None) even when no dates are set so that template
        # placeholders ({mp_start}/{mp_end}) are emitted by the expression translator.
        self._parameter_bindings[CQL_MEASUREMENT_PERIOD] = (
            self._measurement_period.start,
            self._measurement_period.end,
        )

    def set_parameter_binding(self, name: str, value: Any) -> None:
        """Store a generic parameter binding (e.g. interval tuple, scalar).

        For interval parameters, ``value`` should be a ``(start, end)`` tuple of
        strings.  For scalar parameters, any JSON-serialisable value is accepted.
        """
        self._parameter_bindings[name] = value

    def get_parameter_binding(self, name: str) -> Optional[Any]:
        """Return the binding for a parameter, or None if not set.

        Checks the generic bindings dict.  Interval parameters are pre-registered
        with ``(None, None)`` by ``_process_parameters`` so that template
        placeholders ({mp_start}/{mp_end} for "Measurement Period", or equivalent
        for other interval params) are emitted when no concrete dates have been set.
        """
        if name in self._parameter_bindings:
            return self._parameter_bindings[name]
        return None
        # No fallback needed: interval parameters are pre-registered with (None, None)
        # by _process_parameters when the CQL parameter declaration is processed.

    # -------------------------------------------------------------------------
    # Function management methods
    # -------------------------------------------------------------------------

    def define_function(self, func: FunctionInfo) -> None:
        """Define a function in the current library.
        
        Overloaded fluent functions are stored in _function_overloads
        to support type-aware resolution.
        """
        self._functions[func.name] = func
        # Track all overloads for type-aware dispatch
        if func.name not in self._function_overloads:
            self._function_overloads[func.name] = []
        self._function_overloads[func.name].append(func)

    def get_function(
        self,
        name: str,
        resource_type: Optional[str] = None,
        argument_nodes: Optional[List[Any]] = None,
    ) -> Optional[FunctionInfo]:
        """Get a function from the current library.

        If resource_type is provided, attempts to find the correct overload
        by matching the first parameter's name or type against the resource type.

        ``argument_nodes`` are the call's argument ASTs, EXCLUDING a fluent
        receiver. They are consulted only when the receiver heuristics above
        cannot choose (see :meth:`_match_overload_by_arguments`); passing them
        keeps the blind last-declared answer from winning a family whose
        shapes are discriminated by their arguments.
        """
        overloads = self._function_overloads.get(name, [])
        if resource_type:
            match = _match_overload(overloads, resource_type)
            if match:
                return match
            match = self._rescue_overload(overloads, resource_type, name)
            if match:
                return match
            match = self._match_overload_by_arguments(name, argument_nodes)
            if match:
                return match
            if len(overloads) > 1:
                # Nothing could place this call: not one declared receiver type
                # name, not the subtype rescue, not the arguments. The by-name
                # answer below is the last-declared overload, so say so.
                warn_once(
                    (name, resource_type),
                    f"No overload of function '{name}' takes a receiver of type "
                    f"'{resource_type}' (declared receiver types: "
                    f"{', '.join(_receiver_types(overloads))}) and the arguments do "
                    "not pick one either; using the last-declared overload.",
                )
        elif len(overloads) > 1 and argument_nodes is not None:
            match = self._match_overload_by_arguments(name, argument_nodes)
            if match:
                return match
        return self._functions.get(name)

    def _match_overload_by_arguments(
        self, name: str, argument_nodes: Optional[List[Any]]
    ) -> Optional[FunctionInfo]:
        """Ask the call's arguments which overload the receiver could not name.

        A fluent call resolves by its RECEIVER. When that type names no
        declared receiver the by-name answer is the LAST-DECLARED overload — a
        blind guess that CMS145 turned into a lowering defect:
        ``HypotensionDiagnosis`` is a union of two US-QUALITY-CORE Condition
        profiles, whose shared base type is plain ``Condition``, while both
        ``overlapsDayOfEncounter`` overloads declare
        ``ConditionProblemsHealthConcerns``. The guess took the
        single-Encounter shape, so a ``List<Encounter>`` argument was inlined
        into ``TheEncounter Visit where … return …`` — the whole list became the
        iteration source, one row per element, rejected as a multi-row scalar
        subquery by every strict connection.

        The arguments discriminate here (``List<Encounter>`` vs ``Encounter``),
        so this delegates to the same policy non-fluent calls already use
        (``overload_call.choose_call_overload``, AMUX-167): only a UNIQUE
        least-converting candidate wins; a tie, an unknown argument type or an
        unreadable parameter returns ``None`` and today's answer stands.
        """
        if not argument_nodes:
            return None
        from .overload_call import choose_call_overload

        chosen = choose_call_overload(self, name, list(argument_nodes), fluent=True)
        return chosen.function if chosen is not None else None

    def _rescue_overload(
        self, overloads: List[Any], resource_type: str, label: str
    ) -> Optional[FunctionInfo]:
        """Second chance for a receiver type the name heuristic could not place.

        Only a family of several overloads needs it: with one candidate the
        last-declared fallback already is that candidate. A receiver that is a
        subtype of exactly one declared receiver type selects that overload;
        otherwise the caller falls through to the argument-based tie-break and
        only then to the last-declared overload, which it logs because nothing
        shows that it is the right one.
        """
        if len(overloads) < 2:
            return None
        match = _match_overload_by_conversion(TypeModel(self), overloads, resource_type)
        if match is not None:
            return match
        return None

    def get_all_functions(self) -> Dict[str, FunctionInfo]:
        """Get all functions in the current library."""
        return dict(self._functions)

    def resolve_library_function(
        self, library_alias: str, function_name: str,
        resource_type: Optional[str] = None,
    ) -> Optional[FunctionInfo]:
        """Resolve a function from an included library.
        
        If resource_type is provided and the function has overloads,
        attempts to find the correct overload by matching parameter types.
        """
        library = self.includes.get(library_alias)
        if not library:
            return None
        # Try overload-aware resolution first
        if resource_type:
            overloads = library.function_overloads.get(function_name, [])
            match = _match_overload(overloads, resource_type)
            if match:
                return match
            match = self._rescue_overload(
                overloads, resource_type, f"{library_alias}.{function_name}"
            )
            if match:
                return match
        return library.functions.get(function_name)

    # -------------------------------------------------------------------------
    # Definition management methods
    # -------------------------------------------------------------------------

    def define_expression(self, name: str, expr: Any) -> None:
        """Register a named expression/definition."""
        self._definition_names.add(name)
        self.expression_definitions[name] = expr

    def get_all_definitions(self) -> Dict[str, Any]:
        """Get all definitions in the current library."""
        return dict(self.expression_definitions)

    def get_all_parameters(self) -> Dict[str, ParameterInfo]:
        """Get all parameters in the current library."""
        return dict(self.parameters)

    def get_all_libraries(self) -> Dict[str, "LibraryInfo"]:
        """Get all included libraries."""
        return dict(self.includes)

    def register_included_definition(self, prefixed_name: str) -> None:
        """Register that an included definition was successfully loaded."""
        self._included_definition_names.add(prefixed_name)

    def has_included_definition(self, prefixed_name: str) -> bool:
        """Check if an included definition was successfully loaded."""
        return prefixed_name in self._included_definition_names

    # -------------------------------------------------------------------------
    # Terminology getter methods
    # -------------------------------------------------------------------------

    def get_valueset(self, name: str) -> Optional[str]:
        """Get a valueset URL by name."""
        return self.valuesets.get(name)

    def get_codesystem(self, name: str) -> Optional[str]:
        """Get a codesystem URL by name."""
        return self.codesystems.get(name)

    def get_code(self, name: str) -> Optional[Dict[str, Any]]:
        """Get a code definition by name."""
        return self.codes.get(name)

    # -------------------------------------------------------------------------
    # Symbol management methods (additional for translator.py compatibility)
    # -------------------------------------------------------------------------

    def define_symbol(self, name: str, symbol_info: SymbolInfo) -> None:
        """Define a symbol in the current scope."""
        self.scopes[-1].symbols[name] = symbol_info

    def resolve_symbol(self, name: str) -> Optional[SymbolInfo]:
        """Resolve a symbol by name (alias for lookup_symbol)."""
        return self.lookup_symbol(name)

    def get_all_symbols(self) -> Dict[str, SymbolInfo]:
        """Get all defined symbols in current scope."""
        return dict(self.scopes[-1].symbols) if self.scopes else {}

    # -------------------------------------------------------------------------
    # CTE name tracking methods
    # -------------------------------------------------------------------------

    def generate_subquery_cte_name(self, prefix: str = "subq") -> str:
        """Generate a unique subquery CTE name."""
        self._subquery_cte_counter += 1
        name = f"{prefix}_{self._subquery_cte_counter}"
        while name in self._used_cte_names:
            self._subquery_cte_counter += 1
            name = f"{prefix}_{self._subquery_cte_counter}"
        self._used_cte_names.add(name)
        return name


__all__ = [
    "SymbolInfo",
    "Scope",
    "ParameterInfo",
    "LibraryInfo",
    "FunctionInfo",
    "PatientContext",
    "MeasurementPeriod",
    "ParameterBinding",
    "SQLTranslationContext",
    "ExprUsage",
    "RowShape",
    "DefinitionMeta",
    "TranslationWarnings",
]
