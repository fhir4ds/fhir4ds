"""
Main CQL to SQL Translator.

This module provides the main CQLToSQLTranslator class that orchestrates
the translation of CQL libraries to DuckDB SQL using FHIRPath UDFs.

Population-First Approach:
    All translations follow a population-first pattern where queries return
    one row per patient. This is optimized for quality measure evaluation
    where you need to evaluate many patients simultaneously.

    The generated SQL structure:
    1. patients CTE - distinct patient IDs from resources table
    2. Definition CTEs - one per CQL definition, filtered per patient
    3. Final SELECT - LEFT JOINs to produce one row per patient

Key Classes:
    - CQLToSQLTranslator: Main translator class
    - SQLTranslationContext: Context for tracking symbols, parameters, CTEs
    - ParameterBinding: Runtime parameter with optional default
    - PatientContext: Single-patient evaluation context

Reference: docs/PLAN-CQL-TO-SQL-TRANSLATOR.md
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Collection, Dict, List, Optional, Set, Tuple, TYPE_CHECKING

_logger = logging.getLogger(__name__)

# Well-known CQL definition name used as the default final definition
# when no explicit final_definition is provided to translate().
_DEFAULT_FINAL_DEFINITION = "Initial Population"

if TYPE_CHECKING:
    from datetime import datetime
    import duckdb
    from ..translator.query_builder import SQLQueryBuilder

from ..errors import TranslationError
from ..parser.ast_nodes import (
    ChoiceTypeSpecifier,
    CodeSystemDefinition,
    ContextDefinition,
    Definition,
    Expression,
    FunctionDefinition,
    FunctionRef,
    Identifier,
    IncludeDefinition,
    IntervalTypeSpecifier,
    Library,
    ListTypeSpecifier,
    MethodInvocation,
    NamedTypeSpecifier,
    ParameterDefinition,
    Property,
    QualifiedIdentifier,
    Query,
    QuerySource,
    Retrieve,
    TupleTypeSpecifier,
    ValueSetDefinition,
)

from ..translator.types import (
    CTEDefinition,
    PRECEDENCE,
    SQLAlias,
    SQLArray,
    SQLAuditStruct,
    SQLBinaryOp,
    SQLCase,
    SQLCast,
    SQLExists,
    SQLExpression,
    SQLExcept,
    SQLFragment,
    SQLFunctionCall,
    SQLIdentifier,
    SQLIntersect,
    SQLList,
    SQLLiteral,
    SQLNull,
    SQLQualifiedIdentifier,
    SQLRaw,
    SQLRetrieveCTE,
    SQLJoin,
    SQLSelect,
    SQLSubquery,
    SQLStructFieldAccess,
    SQLUnion,
    SQLWindowFunction,
    deduplicate_retrieve_ctes,
)
from ..translator.query_builder import SQLQueryBuilder, CTEReference
from ..translator.cql_version import DEFAULT_CQL_VERSION, validate_cql_version
from ..translator.context import (
    CQL_PATIENT_CONTEXT,
    MeasurementPeriod,
    RowShape as _ContextRowShape,
    SQLTranslationContext as ContextSQLTranslationContext,
)
from ..translator.retrieve_optimizer import run_optimization_phases
from ..translator.ast_utils import (
    ast_references_name,
    collect_cte_references,
    ast_has_correlated_ref,
    ast_has_patient_id_correlation,
    select_has_column,
    select_has_star,
)
from ..translator.cte_manager import CTEManagerMixin
from ..translator.correlation import CorrelationMixin
from ..translator.include_handler import IncludeHandlerMixin
from ..translator.inference import InferenceMixin
from ..translator.ast_helpers import ASTHelpersMixin

@dataclass
class SymbolInfo:
    """Information about a symbol in the translation context."""

    name: str
    symbol_type: str  # 'parameter', 'definition', 'alias', 'variable'
    cql_type: str = "Any"
    source_alias: Optional[str] = None
    sql_ref: Optional[str] = None
    union_expr: Any = None  # SQLUnion object when sql_ref == "__UNION__" or "__UNION_CASE__"

@dataclass
class FunctionInfo:
    """Information about a CQL function definition."""

    name: str
    parameters: List[Any]  # List of parameter definitions
    return_type: Optional[str] = None
    expression: Optional[Expression] = None
    is_fluent: bool = False
    library_alias: Optional[str] = None

@dataclass
class LibraryInfo:
    """Information about an included library."""

    name: str
    version: Optional[str] = None
    alias: Optional[str] = None
    path: Optional[str] = None
    definitions: Dict[str, Any] = field(default_factory=dict)
    functions: Dict[str, FunctionInfo] = field(default_factory=dict)

@dataclass
class PatientContext:
    """Patient context for single-patient evaluation."""

    patient_id: Optional[str] = None
    patient_resource: Optional[Dict[str, Any]] = None

@dataclass
class ParameterBinding:
    """Parameter binding with optional default value."""

    name: str
    param_type: str
    default_value: Optional[Any] = None
    value: Optional[Any] = None

    @property
    def placeholder(self) -> str:
        """Get the parameter placeholder for SQL."""
        return f":{self.name}"

# Use SQLTranslationContext from context.py - the canonical source
SQLTranslationContext = ContextSQLTranslationContext


def _is_pt_patient_id_correlation(where: Any, from_alias: str) -> bool:
    """Return True iff *where* is purely ``<from_alias>.patient_id = _pt.patient_id``."""
    if not isinstance(where, SQLBinaryOp) or where.operator != "=":
        return False
    expected_from = [from_alias, "patient_id"]
    expected_pt = ["_pt", "patient_id"]
    for side_a, side_b in ((where.left, where.right), (where.right, where.left)):
        if (
            isinstance(side_a, SQLQualifiedIdentifier)
            and side_a.parts == expected_from
            and isinstance(side_b, SQLQualifiedIdentifier)
            and side_b.parts == expected_pt
        ):
            return True
    return False


def _uncorrelated_set_operation(set_op):
    """A set operation whose operands no longer correlate to the patient row.

    ``intersect`` / ``except`` build each operand as a subquery correlated to the patient
    row::

        (SELECT sub.resource FROM "A" AS sub WHERE sub.patient_id = _pt.patient_id LIMIT 1)

    That is right where a consumer evaluates it per patient, and wrong as the body of a
    define CTE: a CTE cannot be correlated, and ``_patients`` is defined after it. It does
    not need to be. A define CTE yields every patient's rows and each consumer adds the
    correlation when it reads the CTE, exactly as it does for a retrieve CTE.

    Only a simple CTE-reference operand whose WHERE is PURELY ``<alias>.patient_id =
    _pt.patient_id`` — with no JOINs, no grouping/ordering/distinct, plain column refs,
    and no limit beyond scalar demotion's ``LIMIT 1`` — is uncorrelated. An operand with
    a JOIN (e.g. a multi-source query correlated by ``O.patient_id = A.patient_id``) or
    any extra predicate is left untouched so joins are never dropped and unsupported
    correlated operands still fail loudly.
    """
    from dataclasses import replace

    set_types = (SQLUnion, SQLIntersect, SQLExcept)

    def _is_plain_col_ref(col: Any) -> bool:
        if isinstance(col, SQLAlias):
            col = col.expr
        return isinstance(col, (SQLIdentifier, SQLQualifiedIdentifier))

    def _uncorrelate_select(inner: SQLSelect) -> Optional[SQLSelect]:
        from_clause = inner.from_clause
        if isinstance(from_clause, SQLAlias) and isinstance(from_clause.expr, SQLIdentifier):
            source = from_clause.expr
            from_alias = from_clause.alias
        elif isinstance(from_clause, SQLIdentifier):
            source = from_clause
            from_alias = from_clause.name
        else:
            return None
        cols = inner.columns or []
        if (
            source.quoted
            and inner.where is not None
            and _is_pt_patient_id_correlation(inner.where, from_alias)
            and not inner.joins
            and not inner.group_by
            and not inner.having
            and not inner.order_by
            and not inner.distinct
            and not inner.distinct_on
            and inner.limit in (None, 1)
            and 1 <= len(cols) <= 2
            and all(_is_plain_col_ref(c) for c in cols)
        ):
            return SQLSelect(columns=[SQLIdentifier(name="*")], from_clause=source)
        return None

    def _one(operand):
        if isinstance(operand, SQLSubquery) and isinstance(operand.query, SQLSelect):
            uncorr = _uncorrelate_select(operand.query)
            return SQLSubquery(query=uncorr) if uncorr is not None else operand
        if isinstance(operand, SQLSelect):
            # QA-D03-004: bare SQLSelect inside a nested set operation must be
            # uncorrelated just like its SQLSubquery-wrapped twin.
            uncorr = _uncorrelate_select(operand)
            return uncorr if uncorr is not None else operand
        if isinstance(operand, SQLSubquery) and isinstance(operand.query, set_types):
            return replace(operand, query=_one(operand.query))
        if isinstance(operand, set_types):
            return replace(operand, operands=[_one(nested) for nested in operand.operands])
        return operand

    return replace(set_op, operands=[_one(operand) for operand in set_op.operands])


class CQLToSQLTranslator(CTEManagerMixin, CorrelationMixin, IncludeHandlerMixin, InferenceMixin, ASTHelpersMixin):
    """
    Main translator for converting CQL to DuckDB SQL.

    This class coordinates the translation of CQL libraries, definitions,
    and expressions to SQL. It uses FHIRPath UDFs for property access
    and CQL UDFs/macros for operations.

    Example:
        from ..parser import CQLParser
        from ..translator import CQLToSQLTranslator

        parser = CQLParser()
        library = parser.parse(cql_text)

        translator = CQLToSQLTranslator()
        results = translator.translate_library(library)

        for name, sql_expr in results.items():
            print(f"{name}: {sql_expr.to_sql()}")
    """

    def __init__(
        self,
        connection: Optional[Any] = None,
        use_fhirpath_udfs: bool = True,
        library_loader: Optional[Callable[[str], Optional[Library]]] = None,
        model_config: Optional["ModelConfig"] = None,
        _library_cache: Optional[dict] = None,
        _library_ast_cache: Optional[dict] = None,
        _resolving_stack: Optional[Set[tuple]] = None,
        audit_mode: bool = False,
        audit_expressions: bool = True,
        closure_loaded: bool = False,
        terminology_endpoint: Optional[Any] = None,
        strict_profiles: bool = True,
        cql_version: str = DEFAULT_CQL_VERSION,
        evaluation_timestamp: Optional[datetime] = None,
        evaluation_offset_minutes: Optional[int] = None,
        _inherited_comparison_precision: Optional[tuple] = None,
    ) -> None:
        """
        Initialize the translator.

        Args:
            connection: Optional DuckDB connection for direct execution.
            use_fhirpath_udfs: Whether to use FHIRPath UDFs for property access.
            library_loader: Optional callable that takes a library alias/path and returns
                           the parsed Library AST, or None if not found.
            model_config: Optional ModelConfig for versioned schema resolution.
            _resolving_stack: Internal — set of (path, version) tuples for libraries
                currently being resolved, used for circular include detection.
            audit_mode: If True, emit audit structs wrapping boolean results.
            audit_expressions: If False with audit_mode=True, only add _audit_item
                to retrieve CTEs without wrapping expressions (population-only audit).
            closure_loaded: Phase 3 (medterm4ds). When True, the translator's
                ``SQLTranslationContext.closure_table_loaded`` flag is set so
                ``~``, ``is`` and ``Descendents`` route through the
                ``terminology_closure`` table. Default False preserves
                byte-identical SQL output (INV-1).
            terminology_endpoint: Phase 1.5 (medterm4ds) optional Phase 1
                ``TerminologyEndpoint`` Protocol implementation. When supplied,
                stored on the translator as ``self.terminology_endpoint`` for
                use by future retrieve-time ValueSet expansion hooks. ``None``
                (the default) preserves existing behavior byte-for-byte.
            strict_profiles: STRICT PROFILE MODE, default True. When True a
                profile-qualified retrieve (``[USCore.BodyWeightProfile: ...]``)
                requires the profile canonical in the resource's
                ``meta.profile`` (US Core / QI-Core membership). When False that
                conjunct is omitted and the retrieve matches the base resource
                type instead — use it for data that does not populate
                ``meta.profile``. The negation-profile exclusion is unaffected.
            cql_version: CQL specification version this library is
                translated for (default ``"2.0"``), selecting
                version-dependent operator semantics. Currently the
                ``successor of`` / ``predecessor of`` step for Decimal and
                Quantity values: CQL <= 1.5.3 uses the fixed minimum Decimal
                precision (10^-8) while CQL 2.0 uses the authored precision.
                Included libraries inherit it. CQL source text carries no
                specification-version marker, so this is engine configuration
                (see ``translator/cql_version.py`` for citations).
            _inherited_comparison_precision: Internal — CQL 2.0
                #DefaultComparisonPrecision (FHIR-41326) propagation.
                ``(effective_precision, parents_own_clause)`` passed to an
                INCLUDED library's translator by the includer, or None.
                Consumed in _setup_context together with the library's own
                directive; never set by external callers.
            evaluation_timestamp: The CQL evaluation request timestamp
                (CQL 1.5.3 Appendix B, Now/Today/TimeOfDay: "the evaluation
                request timestamp"). A timezone-AWARE ``datetime`` renders
                Now()/Today()/TimeOfDay() as literals of that instant and
                supplies the request offset; a naive one is rejected (the
                offset comes from the request timestamp, so it must name
                one). ``None`` keeps the live clock at offset 0 unless
                ``evaluation_offset_minutes`` is given. Included libraries
                inherit the request.
            evaluation_offset_minutes: The evaluation request offset in
                MINUTES from UTC (+05:30 is 330), when only the offset is
                configured. ``None`` = UTC (the fhir4ds evaluation policy).
                These arguments configure the TRANSLATOR only: before
                executing the SQL, call
                ``fhir4ds.set_evaluation_request(connection, ...)``
                with the same request so the engine's Now/Today/TimeOfDay
                and offset rule agree.

        Raises:
            TypeError: ``evaluation_timestamp`` is not a ``datetime``.
            ValueError: ``evaluation_timestamp`` is naive, or the two
                arguments contradict each other.
        """
        from .model_config import ModelConfig, DEFAULT_MODEL_CONFIG
        from fhir4ds.evaluation import current_evaluation_request, evaluation_request_from
        self._model_config = model_config or DEFAULT_MODEL_CONFIG

        errors = self._model_config.validate()
        if errors:
            import warnings
            for e in errors:
                warnings.warn(f"Schema config issue: {e}", stacklevel=2)

        self._connection = connection
        self._strict_profiles = strict_profiles
        # The evaluation request (FHIR4-167): explicit, default UTC, shared by
        # the translator's Now family and (through the process-wide request)
        # the Python engine. Nothing reads the host clock for the offset.
        self._evaluation_request = (
            current_evaluation_request()
            if evaluation_timestamp is None and evaluation_offset_minutes is None
            else evaluation_request_from(
                evaluation_timestamp, offset_minutes=evaluation_offset_minutes
            )
        )
        # CQL specification version policy for version-dependent operator
        # semantics (successor/predecessor Decimal step). Validated eagerly
        # so a typo surfaces at construction, not mid-translation.
        self._cql_version = validate_cql_version(cql_version)
        # CQL 2.0 #DefaultComparisonPrecision propagation (CQL20-D).
        self._inherited_comparison_precision = _inherited_comparison_precision
        # (precision, clause) this library's OWN directive declares, or None.
        self._own_comparison_directive: Optional[tuple] = None
        self._use_fhirpath_udfs = use_fhirpath_udfs
        self._library_loader = library_loader
        # Shared cache across all translator instances in the recursion.
        # Maps (library_path, version) -> cached translation results so that
        # diamond dependencies (e.g. FHIRHelpers included by many libraries)
        # are translated only once instead of once per include path.
        self._library_cache: dict = _library_cache if _library_cache is not None else {}
        # The library `prepare_population_metadata` last prepared (None = none).
        self._prepared_library: Library | None = None
        self._library_ast_cache: dict = _library_ast_cache if _library_ast_cache is not None else {}
        self._resolving_stack: Set[tuple] = _resolving_stack if _resolving_stack is not None else set()
        self._included_definitions: Dict[str, SQLExpression] = {}

        # CTE name tracking for subquery deduplication (to avoid duplicate CTE names)
        self._subquery_cte_counter: int = 0
        self._used_cte_names: Set[str] = set()

        # Storage for included library CTEs (P1.2: External Library CTE Generation)
        # Maps CTE name -> (cte_ast, column_info) for retrieve CTEs from included libraries
        self._included_retrieve_ctes: Dict[str, Tuple["SQLSelect", Dict]] = {}
        # CORE-014: retrieve CTE ASTs from the last translate_library()
        # optimization run (phase-2 output), consumed by
        # translate_library_to_sql so definition-only SQL carries the
        # retrieve CTEs definitions reference by name.
        self._phase2_retrieve_ctes: Dict[str, "SQLSelect"] = {}
        # Collision map for phase-2 profile-suffix prediction (promotion scan)
        self._profile_urls_by_type: Dict[str, Set[str]] = {}

        # SQLRetrieveCTE tracking for optimized CTE generation
        self._retrieve_ctes: List[SQLRetrieveCTE] = []

        # Buffer for pre-compute CTEs that must appear immediately before the
        # definition CTE that requested them. Populated by _wrap_definition_cte
        # (audit mode PATIENT_SCALAR), drained after each _build_definition_cte call.
        self._pending_precte: List["CTEDefinition"] = []

        self._context = SQLTranslationContext()
        self._context.set_use_fhirpath_udfs(use_fhirpath_udfs)
        if audit_mode:
            self._context.set_audit_mode(True)
            if not audit_expressions:
                self._context.set_audit_expressions(False)
        if connection:
            self._context.set_connection(connection)
        if closure_loaded:
            # Phase 3: opt-in flag for closure-table-aware SQL emission.
            self._context.set_closure_table_loaded(True)

        # Phase 1.5: optional terminology endpoint stored on the translator for
        # future retrieve-time ValueSet expansion. ``None`` preserves existing
        # behavior (INV-2). Typed as ``Any`` here to avoid importing the
        # TerminologyEndpoint Protocol at runtime (zero-dep default, INV-1).
        self.terminology_endpoint: Optional[Any] = terminology_endpoint
            
        # Initialize FHIR Schema Registry (Layer 1: base schema)
        from .fhir_schema import FHIRSchemaRegistry
        self._fhir_schema = FHIRSchemaRegistry(model_config=self._model_config)
        self._fhir_schema.load_default_resources()
        self._context.fhir_schema = self._fhir_schema

        # Initialize Profile Registry (Layer 2: profile/model knowledge)
        from .profile_registry import ProfileRegistry
        self._profile_registry = ProfileRegistry.from_model_config(self._model_config)
        self._context.profile_registry = self._profile_registry

        # Thread version-sensitive configs into context (Layer 3)
        self._context.column_mappings = self._fhir_schema.column_mappings
        self._context.choice_type_prefixes = self._fhir_schema.choice_type_prefixes
        self._context.extension_paths = self._profile_registry.extension_paths
        
        # Initialize dynamic library code registry (Tier 7: E1-E2)
        # Maps code names to their LOINC/code values for component code resolution
        self._component_code_to_column: Dict[str, str] = {}

    @property
    def context(self) -> SQLTranslationContext:
        """Get the current translation context."""
        return self._context

    def get_definition_meta(self, name: str):
        """Return a defensive copy of metadata for a translated definition.

        The CQL/FHIR server facade needs semantic result metadata after
        translation, but should not mutate the translator's live context.
        """
        return copy.deepcopy(self._context.definition_meta.get(name))

    @property
    def fhir_schema(self):
        """Get the FHIR schema registry."""
        return self._fhir_schema

    @fhir_schema.setter
    def fhir_schema(self, schema):
        """Set the FHIR schema registry and sync to translation context."""
        self._fhir_schema = schema
        self._context.fhir_schema = schema
        self._context.column_mappings = schema.column_mappings
        self._context.choice_type_prefixes = schema.choice_type_prefixes

    @property
    def profile_registry(self):
        """Get the profile registry."""
        return self._profile_registry

    @profile_registry.setter
    def profile_registry(self, registry):
        """Set the profile registry and sync to translation context."""
        self._profile_registry = registry
        self._context.profile_registry = registry
        self._context.extension_paths = registry.extension_paths

    def set_library_loader(
        self, loader: Optional[Callable[[str], Optional[Library]]]
    ) -> None:
        """
        Set the library loader function after construction.

        Args:
            loader: A callable that takes a library alias/path and returns
                   the parsed Library AST, or None if not found.
        """
        self._library_loader = loader
        self._library_ast_cache.clear()

    def register_retrieve_cte(
        self,
        resource_type: str,
        valueset_url: Optional[str] = None,
        valueset_alias: Optional[str] = None,
        profile_url: Optional[str] = None,
        name: Optional[str] = None,
    ) -> str:
        """
        Register a retrieve CTE for optimized SQL generation.

        This tracks retrieve operations so they can be deduplicated before
        generating the final SQL. Returns the CTE name that should be used
        to reference this retrieve.

        Args:
            resource_type: FHIR resource type (e.g., "Condition", "Observation").
            valueset_url: Optional ValueSet URL for code filtering.
            valueset_alias: Short alias from CQL (e.g., "Essential Hypertension").
            profile_url: Optional US-Core/QICore profile URL.
            name: Optional CTE name (auto-generated if not provided).

        Returns:
            The CTE name to use for referencing this retrieve.
        """
        cte = SQLRetrieveCTE.create_with_precomputed_columns(
            resource_type=resource_type,
            valueset_url=valueset_url,
            valueset_alias=valueset_alias,
            profile_url=profile_url,
            name=name,
            fhir_schema=self._fhir_schema,
            profile_registry=self._profile_registry,
            column_mappings=self._context.column_mappings,
            choice_type_prefixes=self._context.choice_type_prefixes,
        )
        self._retrieve_ctes.append(cte)

        # Register columns in column registry
        col_info = cte.get_column_info()
        if col_info:
            self._context.column_registry.register_cte(cte.name, col_info)

        return cte.name

    def _prepare_library_translation(self, library: Library) -> None:
        """Register declarations and initialize named-definition lowering."""
        # Reset context for new library
        self._context.clear()

        # Set up context from library declarations
        self._setup_context(library)

        # Process parameters before includes so that parameter bindings are
        # available even if include resolution fails.
        self._process_parameters(library, self._context)

        # Process includes
        self._process_includes(library, self._context)

        # CQL 2.0 @constraint evaluation (FHIR-48682): after parameters and
        # includes are processed so constraint expressions see the same
        # parameter bindings as the library body.
        self._evaluate_parameter_constraints(library)

        # Build dynamic component code registry (Tier 7: E2)
        # Extract component codes from library and included libraries
        self._build_component_code_registry(library)
        
        # Store in context for ExpressionTranslator access
        self._context.component_code_to_column = self._component_code_to_column

        # First pass: collect function definitions
        for statement in library.statements:
            if isinstance(statement, FunctionDefinition):
                self._register_function(statement)

        # Initialize shared FunctionInliner for expand-then-translate architecture
        self._init_shared_function_inliner()

        # Pre-register all definition names for forward reference resolution
        self._context._definition_names = {
            stmt.name for stmt in library.statements if isinstance(stmt, Definition)
        }

        # WP-52: reject a cycle in the definition graph BEFORE anything follows it.
        # Type inference, the promotion scans and the lowering all walk definition ->
        # referenced definition; on a cycle the inference exhausts the Python stack
        # (RecursionError) or the lowering emits a CTE that references itself.
        self._check_definition_cycles(library)

        # Perform global definition promotion scan to identify shared definitions
        self._scan_for_promoted_definitions(library)

        # Perform function-body CTE promotion pre-scan (Phase 1 + Phase 2)
        self._scan_for_promoted_functions(library)
        self._build_function_call_graph(library)
        self._propagate_transitive_counts()
        self._log_function_promotion_report()

        # Pre-register all definition ASTs for forward-reference shape inference.
        for stmt in library.statements:
            if isinstance(stmt, Definition) and not isinstance(stmt, FunctionDefinition):
                self._context.expression_definitions[stmt.name] = getattr(stmt, 'expression', stmt)

    def prepare_population_metadata(self, library: Library) -> None:
        """Populate definition metadata without optimizing disposable SQL.

        Optional before ``translate_library_to_population_sql``: that method calls
        this itself for a library the translator has not prepared, so every caller
        gets the same SQL. Call it yourself only to read definition metadata
        (``context.definition_meta``) before translating.
        """
        self._prepare_library_translation(library)
        run_optimization_phases(library, self._context, self, metadata_only=True)
        from .type_map import TypeMapBuilder
        TypeMapBuilder(self._context).attach()
        self._prepared_library = library

    def translate_library(self, library: Library) -> Dict[str, SQLExpression]:
        """
        Translate an entire CQL library to SQL.

        This method uses the three-phase retrieve optimization:
        1. Translate definitions with retrieve placeholders
        2. Build retrieve CTEs with precomputed columns
        3. Resolve placeholders in definition ASTs

        A reference to a definition that is defined later in the library is
        classified from definition metadata; call ``prepare_population_metadata``
        first to have it for every definition, as ``translate_library_to_population_sql``
        does for itself.

        Args:
            library: The parsed CQL library AST.

        Returns:
            Dictionary mapping definition names to their SQL expressions.

        Raises:
            TranslationError: If translation fails for any definition.
        """
        self._prepare_library_translation(library)

        # Use three-phase optimization to translate and resolve placeholders
        resolved_asts, phase1_result, phase2_result, opt_stats = run_optimization_phases(
            library, self._context, self
        )
        self._phase2_cte_name_map = phase2_result.cte_name_map
        # CORE-014: stash the phase-2 retrieve CTE ASTs so definition-only SQL
        # builders (translate_library_to_sql) can emit them. Definitions
        # reference these CTEs by name after placeholder resolution; without
        # them the emitted SQL contains dangling CTE references (e.g.
        # WITH "Obs" AS (SELECT "Observation")).
        self._phase2_retrieve_ctes = dict(phase2_result.ctes)
        # Final (phase-2) retrieve CTE names — the authoritative spelling for
        # promotion source resolution (profile suffixes are decided here).
        self._final_retrieve_cte_names = set(phase2_result.ctes.keys())

        # Copy column registry from phase2_result to context for property access optimization
        # This enables property access in expressions.py to use precomputed columns
        for cte_name, columns in phase2_result.column_registry._columns.items():
            self._context.column_registry.register_cte(cte_name, columns)

        # Store resolved definitions in context for reference
        results: Dict[str, SQLExpression] = {}
        for name, ast in resolved_asts.items():
            # Sub-task 4e: Wrap scalar booleans in audit_leaf when audit_mode=True
            # Only wrap PATIENT_SCALAR definitions (booleans), not RESOURCE_ROWS (queries)
            if self._context.audit_mode and self._context.audit_expressions and not isinstance(ast, SQLAuditStruct):
                meta = self._context.definition_meta.get(name)
                is_scalar = meta is None or meta.is_scalar if meta else True
                if meta is not None and meta.cql_type == "Boolean" and not meta.is_predicate_boolean:
                    # FHIR4-104: a value-bearing Boolean define's `value` column is
                    # a plain TRUE/FALSE/NULL, never an audit struct.
                    is_scalar = False
                if is_scalar:
                    ast = SQLFunctionCall(name="audit_leaf", args=[ast])
            results[name] = ast
            # Store for later reference (use add_definition so get_definition can find it)
            # Also store AST for structural analysis (fixes A11)
            self._context.add_definition(name, ast_expr=ast)

        # Post-translation type map (v0.0.16 CQL type system): attach the
        # additive cql_type_ref to every DefinitionMeta. Runs after ALL
        # definition metadata (stores_list_value, sql_result_type, ...)
        # has been recorded and before get_definition_meta() deep-copies.
        from .type_map import TypeMapBuilder
        TypeMapBuilder(self._context).attach()

        return results

    def translate_library_to_sql(
        self, library: Library, final_definition: Optional[str] = None
    ) -> str:
        """
        Translate an entire CQL library to a single SQL statement with CTEs.

        This method generates a complete SQL query where all definitions are
        expressed as Common Table Expressions (CTEs) in a WITH clause,
        and definition references become subqueries selecting from those CTEs.

        Args:
            library: The parsed CQL library AST.
            final_definition: Optional name of the final definition to SELECT from.
                            If None, looks for "Initial Population" or uses the last definition.

        Returns:
            Complete SQL string with WITH clause and CTEs.

        Raises:
            TranslationError: If translation fails for any definition.

        Example:
            Input CQL:
                define "Essential Hypertension Diagnosis":
                    [Condition: "Essential Hypertension"]
                define "Initial Population":
                    exists "Essential Hypertension Diagnosis"

            Output SQL:
                WITH
                  "Essential Hypertension Diagnosis" AS (
                    SELECT resource FROM resources WHERE resourceType = 'Condition'
                      AND in_valueset(resource, 'code', 'http://...')
                  ),
                  "Initial Population" AS (
                    SELECT array_length((SELECT * FROM "Essential Hypertension Diagnosis")) > 0
                  )
                SELECT * FROM "Initial Population"
        """
        # First, translate the library to get all definitions
        definitions = self.translate_library(library)

        if not definitions:
            return "SELECT NULL"

        # Get definition names in dependency order (topological sort)
        ordered_names = self._topological_sort_definitions(library, definitions)

        # Build CTE definitions as AST nodes.
        # CORE-014: definitions reference the phase-2 retrieve CTEs by name
        # after placeholder resolution, so those CTEs MUST be emitted here
        # too — previously only the definition CTEs were emitted, producing
        # dangling references such as WITH "Obs" AS (SELECT "Observation").
        cte_defs: List[CTEDefinition] = []
        seen_cte_names: set = set()

        # 1. Retrieve CTEs from optimization phase 2 (before definitions —
        #    definitions reference them). Included-library retrieve CTEs join
        #    the same block; on a name collision the first registration wins,
        #    mirroring translate_library_to_population_sql's ordering.
        retrieve_ctes: Dict[str, Any] = dict(getattr(self, "_phase2_retrieve_ctes", None) or {})
        for cte_name, (cte_ast, _col_info) in getattr(self, "_included_retrieve_ctes", {}).items():
            retrieve_ctes.setdefault(cte_name, cte_ast)
        for cte_name, cte_ast in retrieve_ctes.items():
            quoted = f'"{cte_name}"'
            if quoted not in seen_cte_names:
                cte_defs.append(CTEDefinition(name=quoted, query=cte_ast))
                seen_cte_names.add(quoted)

        # 2. Context-registered CTEs (let-variable CTEs and any other
        #    translation-time CTEs definitions reference by name)
        for cte in self._context.get_ctes():
            if cte.name not in seen_cte_names:
                cte_defs.append(cte)
                seen_cte_names.add(cte.name)

        # 3. Definition CTEs in dependency order
        seen_lower: dict[str, str] = {}  # lower(name) -> original name
        _patients_emitted = any(
            cte.name.lower() == "_patients" for cte in cte_defs
        )

        def _ensure_patients_cte() -> None:
            """Emit the `_patients` CTE once, before anything that reads it.

            Hoisted value CTEs (`_cse_…`) are per-patient and therefore read
            `_patients`; they are emitted during step 3, which is BEFORE the
            final-definition section that used to append `_patients`. Emitting
            them first without this produced a forward reference
            (`Catalog Error: Table with name _patients does not exist`).
            """
            nonlocal _patients_emitted
            if _patients_emitted:
                return
            cte_defs.append(CTEDefinition(
                name="_patients",
                query=self._build_patients_cte(
                    None,
                    patient_scope="literal",
                    include_patient_demographics=False,
                ),
            ))
            _patients_emitted = True

        for name in ordered_names:
            expr = definitions[name]
            # 3a. Hoisted per-patient VALUE CTEs registered under this
            # definition (FHIR4-72 correlated-list operands, FHIR4-109 shared
            # define lists) MUST be emitted immediately before the definition
            # that references them — the population builder has always done
            # this; without it this definition-only path emitted a dangling
            # `_cse_…` reference (Catalog Error: table does not exist).
            # Scoped to `_cse_` on purpose: the `_let_` promotion mechanism is
            # a separate concern of the population path and its emission here
            # would change unrelated SQL.
            for let_cte_name, let_cte_body in list(
                self._context._let_variable_ctes.get(name, {}).items()
            ):
                if not let_cte_name.startswith("_cse_"):
                    continue
                quoted_let = f'"{let_cte_name}"'
                if quoted_let.lower() not in seen_lower:
                    _ensure_patients_cte()
                    seen_lower[quoted_let.lower()] = quoted_let
                    cte_defs.append(CTEDefinition(
                        name=quoted_let, query=let_cte_body, materialized=True,
                    ))
            cte_name = self._unique_cte_name(name, seen_lower)
            # Wrap bare expressions in SELECT so they form valid CTE bodies
            if isinstance(expr, (SQLIdentifier, SQLQualifiedIdentifier)) and (
                expr.to_sql() in seen_cte_names
            ):
                # CORE-014: retrieve-alias defines resolve to a bare
                # reference to the retrieve CTE — as a table, not a column.
                # SELECT "Observation" binder-errors; the definition's value
                # is the CTE's rows: SELECT * FROM "Observation".
                expr = SQLSelect(from_clause=expr)
            elif isinstance(expr, (SQLUnion, SQLIntersect, SQLExcept)):
                # A set operation is a set of ROWS, not a value. It fell through to the
                # branch below and became a single column:
                #   SELECT (SELECT patient_id, resource FROM "A") UNION (SELECT ...)
                # The stray leading SELECT makes the first operand a scalar subquery, so
                # every consumer that read the define through its CTE - exists, is not null,
                # First, a query over it, distinct, in - failed with "Subquery returns 2
                # columns". Only Count worked, because it inlines the operands instead of
                # reading the CTE. It is the CTE's source table instead.
                # Operands of intersect / except are built correlated to the patient row, and a
                # define CTE covers every patient: it cannot be correlated and need not be.
                expr = _uncorrelated_set_operation(expr)
                expr = SQLSelect(
                    columns=[SQLIdentifier(name="*")],
                    from_clause=SQLAlias(expr=SQLSubquery(query=expr), alias="_set"),
                )
            elif not isinstance(expr, (SQLSelect, SQLSubquery)):
                expr = SQLSelect(columns=[expr])
            elif isinstance(expr, SQLSubquery):
                expr = expr.query
            cte_defs.append(CTEDefinition(name=f'"{cte_name}"', query=expr))

        # Determine the final definition to select from
        if final_definition:
            final_name = final_definition
        elif _DEFAULT_FINAL_DEFINITION in definitions:
            final_name = _DEFAULT_FINAL_DEFINITION
        else:
            # Use the last definition in order
            final_name = ordered_names[-1] if ordered_names else None

        if not final_name or final_name not in definitions:
            # Fallback: select from the last definition
            final_name = ordered_names[-1] if ordered_names else None

        if not final_name:
            return "SELECT NULL"

        # CORE-014: per-patient correlated lowering references `_pt.patient_id`.
        # SQL CTEs cannot be correlated, so when the FINAL definition's SQL
        # references _pt we bind it in the final SELECT (`FROM _patients AS
        # _pt`) and evaluate the final expression inline instead of through a
        # CTE. Non-final definitions referencing _pt are not supported by
        # this definition-only path (use translate_library_to_population_sql).
        final_expr = definitions[final_name]
        if isinstance(final_expr, (SQLUnion, SQLIntersect, SQLExcept)):
            # Set-operation definitions were uncorrelated into their CTE above;
            # wrapping a bare SQLUnion/SQLIntersect/SQLExcept in
            # `SELECT <expr> FROM _patients` is invalid SQL syntax. Select from
            # the CTE instead.
            final_inline = False
        else:
            final_inline = "_pt." in final_expr.to_sql()
        if final_inline:
            _ensure_patients_cte()
            final_select_ast = SQLSelect(
                from_clause=SQLAlias(
                    expr=SQLIdentifier(name="_patients"), alias="_pt"
                ),
                columns=[final_expr],
            )
        else:
            final_select_ast = SQLSelect(
                from_clause=SQLIdentifier(name=final_name, quoted=True),
            )
        fragment = SQLFragment(main_query=final_select_ast, ctes=cte_defs)
        return self._substitute_fold_placeholders(fragment.to_sql())


    def _substitute_fold_placeholders(self, sql_text: str) -> str:
        """Replace fold-marker identifiers with quoted retrieve CTE names.

        The aggregate fold lowering serializes source expressions to raw SQL
        strings; unresolved RetrievePlaceholder nodes inside them were swapped
        for ``__f4ds_ph_N__`` markers (see _translate_query). Phase 2 built the
        retrieve CTEs for those placeholders; swap the marker text for the
        quoted CTE reference here (CMS136).
        """
        markers = getattr(self._context, "_fold_marker_placeholders", None)
        if not markers:
            return sql_text
        cte_map = getattr(self, "_phase2_cte_name_map", None) or {}
        import re as _re
        unresolved: list = []

        def _sub(m):
            idx = int(m.group(1))
            if 0 <= idx < len(markers):
                cte_name = cte_map.get(markers[idx].key)
                if cte_name:
                    return f'"{cte_name}"'
                unresolved.append((idx, str(markers[idx].key)))
            else:
                unresolved.append((idx, "<index out of range>"))
            return m.group(0)

        substituted = _re.sub(r"__f4ds_ph_(\d+)__", _sub, sql_text)
        if unresolved:
            # Leaking a marker into the statement produces an opaque
            # `Referenced table "__f4ds_ph_0__" not found` much later. Fail at
            # the point of knowledge instead (review REV-011).
            from ..errors import TranslationError

            details = ", ".join(f"#{i} {key}" for i, key in unresolved[:5])
            raise TranslationError(
                "Unresolved aggregate-fold retrieve placeholder(s) "
                f"after Phase 2: {details}. The fold lowering serialized a "
                "retrieve that never got a CTE emitted for it."
            )
        return substituted

    def translate_library_to_population_sql(
        self,
        library: Library,
        output_columns: Optional[Dict[str, str]] = None,
        parameters: Optional[Dict[str, Any]] = None,
        patient_ids: Optional[List[str]] = None,
        patient_scope: str = "literal",
        resource_output: str = "reference",
        *,
        membership_columns: Optional[Collection[str]] = None,
    ) -> str:
        """
        Translate a CQL library to population-first SQL.

        Generates a single SQL query that returns one row per patient with
        the specified output columns. This is the main entry point for
        population-level measure evaluation.

        The generated SQL follows this pattern:
        1. A 'patients' CTE with all distinct patient IDs
        2. Retrieve CTEs from optimization phase 2
        3. CTEs for each definition that include patient_id
        4. A final SELECT with LEFT JOINs for boolean definitions

        This method uses the three-phase optimization pipeline:
        - Phase 1: Translate + scan for property usage
        - Phase 2: Build retrieve CTEs with precomputed columns
        - Phase 3: Resolve placeholders

        The method is self-sufficient: when the library's definitions have no
        metadata yet it runs ``prepare_population_metadata`` first, so the SQL does
        not depend on a preparation step by the caller.

        Args:
            library: The parsed CQL library AST.
            output_columns: Mapping of output column name to CQL definition name.
                           If None, includes all definitions.
                           If empty dict, returns patient_id only.
            parameters: Runtime parameter values. Interval parameters may be
                        supplied as ``{"start": ..., "end": ...}`` dicts,
                        ``(start, end)`` tuples, or ``[start, end]`` lists.
            patient_ids: Optional list of patient IDs to filter.
            patient_scope: Patient subject source. ``"literal"`` preserves the
                           existing SQL-literal patient_ids behavior.
                           ``"target_table"`` reads patient IDs from the
                           temporary ``_fhir4ds_target_patients`` table so the
                           generated SQL can be reused across batches.
            membership_columns: Output aliases that represent population membership.
                                None treats all Boolean outputs as membership.
                                Other Boolean outputs preserve CQL null values.

        Note:
            ``evaluation_timestamp`` / ``evaluation_offset_minutes`` (the
            translator's request) configure the TRANSLATOR only: before
            executing the SQL, call
            ``fhir4ds.set_evaluation_request(connection, ...)``
            with the same request so the engine's Now/Today/TimeOfDay and
            offset rule agree.
        Returns:
            Complete SQL query string for population evaluation.
        """
        if patient_scope not in {"literal", "target_table"}:
            raise ValueError(
                "patient_scope must be one of 'literal' or 'target_table', "
                f"got {patient_scope!r}"
            )
        if patient_scope == "target_table" and patient_ids is not None:
            raise ValueError(
                "patient_ids must be supplied at execution time when "
                "patient_scope='target_table'"
            )

        # AMUX-322: the population SQL classifies references to definitions from
        # their metadata (row shape, value column), and the lowering below goes in
        # library order. A forward reference therefore needs the metadata of EVERY
        # definition before this method lowers anything; without it
        # `_classify_definition_ref` falls back to a default shape. The method
        # prepares the metadata itself for a library it has not prepared, so no
        # caller depends on `prepare_population_metadata`.
        if self._prepared_library is not library:
            self.prepare_population_metadata(library)

        # Reset and initialize context from library declarations
        self._context.clear()
        self._setup_context(library)
        self._process_parameters(library, self._context)

        # Apply runtime parameters BEFORE processing includes so included libraries
        # can access the parameter values (e.g. Measurement Period dates).
        if parameters:
            for param_name, param_value in parameters.items():
                if isinstance(param_value, dict) and "start" in param_value:
                    # Interval parameter supplied as {"start": ..., "end": ...}
                    start = param_value.get("start")
                    end = param_value.get("end")
                    self._context.set_parameter_binding(param_name, (start, end))
                    # set_parameter_binding handles all interval parameters uniformly
                elif isinstance(param_value, tuple) and len(param_value) == 2:
                    # Interval parameter supplied as (start, end)
                    if self._supplied_pair_is_an_interval(param_name):
                        start, end = param_value
                        self._context.set_parameter_binding(param_name, (str(start), str(end)))
                        # set_parameter_binding handles all interval parameters uniformly
                    else:
                        # FHIR4-127: a two-element tuple for a parameter declared
                        # something other than an Interval is the SAME sequence a JSON
                        # array supplies, so keep it a list — a tuple left as a tuple is
                        # re-claimed as interval bounds downstream by
                        # `_interval_parameter_binding_parts` (any 2-element tuple), and
                        # the list resolver (`CoreMixin._parameter_list_reference_ast`)
                        # only recognises a list.
                        self._context.set_parameter_binding(param_name, list(param_value))
                elif isinstance(param_value, list) and len(param_value) == 2:
                    # QA-025 (iter 16): Interval parameter supplied as a JSON
                    # array [start, end] — the natural spelling arriving from
                    # browser/env callers through the operations
                    # evaluate_library envelope (JSON arrays decode to Python
                    # lists). Coerce to the (start, end) tuple shape the
                    # interval parameter lowering expects; without this the
                    # raw list flows into scalar positions such as
                    # intervalStart([...]) and binder-errors at execution.
                    # FHIR4-127: only for a parameter DECLARED an Interval (see
                    # `_supplied_pair_is_an_interval`); every other two-element
                    # list is the CQL list the caller supplied.
                    if self._supplied_pair_is_an_interval(param_name):
                        start, end = param_value
                        self._context.set_parameter_binding(param_name, (str(start), str(end)))
                    else:
                        self._context.set_parameter_binding(param_name, param_value)
                else:
                    self._context.set_parameter_binding(param_name, param_value)

        self._process_includes(library, self._context)

        # CQL 2.0 @constraint evaluation (FHIR-48682) — runtime parameters
        # are bound above, so constraints on bound/default parameters are
        # enforced here (compile time for static defaults, evaluation-
        # request time for supplied values).
        self._evaluate_parameter_constraints(library)

        # Validate that all declared parameters have bindings
        for param in library.parameters:
            binding_present = param.name in self._context._parameter_bindings
            binding = self._context._parameter_bindings.get(param.name)
            if not binding_present or (isinstance(binding, tuple) and all(v is None for v in binding)):
                if param.default is None:
                    raise TranslationError(
                        f"Required CQL parameter '{param.name}' has no supplied value and no default. "
                        f"Supply the parameter via evaluate_measure(parameters={{...}})."
                    )

        # Build dynamic component code registry (Tier 7: E2)
        self._build_component_code_registry(library)
        self._context.component_code_to_column = self._component_code_to_column

        # First pass: collect function definitions
        for statement in library.statements:
            if isinstance(statement, FunctionDefinition):
                self._register_function(statement)

        # Initialize shared FunctionInliner for expand-then-translate architecture
        self._init_shared_function_inliner()

        # Pre-register all definition names for forward reference resolution
        self._context._definition_names = {
            stmt.name for stmt in library.statements if isinstance(stmt, Definition)
        }

        # WP-52 / QA-D08-001 (v0.0.29): the cyclic-definition guard belongs on BOTH
        # translation entry points. It was wired into `translate_library` only, so the
        # POPULATION path — what `evaluate_measure` and the DQM pipeline use — let a
        # cycle through: DuckDB answered `Catalog Error: Table with name B does not
        # exist!` (no CQL names, no mention of a circular reference), and a two-line
        # cyclic library raised the misleading "exceeds maximum nesting depth".
        self._check_definition_cycles(library)

        # Pre-register all definition ASTs for forward-reference shape inference.
        for stmt in library.statements:
            if isinstance(stmt, Definition) and not isinstance(stmt, FunctionDefinition):
                self._context.expression_definitions[stmt.name] = getattr(stmt, 'expression', stmt)

        # Promoted function bodies can navigate tuples from named query
        # definitions before retrieve optimization populates the AST index.
        self._context._definition_cql_asts = self._context.expression_definitions.copy()
        self._check_definition_cycles(library)

        # Function promotion pre-scan
        self._scan_for_promoted_definitions(library)
        self._scan_for_promoted_functions(library)
        self._build_function_call_graph(library)
        self._propagate_transitive_counts()
        self._select_promoted_functions()
        if self._context.promoted_functions:
            _logger.info("Function CTE promotion enabled: %s", self._context.promoted_functions)
            assert all(isinstance(k, tuple) and len(k) == 2 for k in self._context.promoted_functions), \
                "promoted_functions keys must be (func_name, source_cte) tuples"
        self._log_function_promotion_report()

        # Build function promotion CTEs BEFORE optimization so
        # _promoted_cte_keys is populated for Phase 1 translation.
        # CTE bodies may contain retrieve placeholders that will be
        # resolved together with other placeholders during Phase 3.
        if self._context.promoted_functions:
            self._build_all_function_promotion_ctes(library)

        # ====================================================================
        # Three-Phase Optimization Pipeline
        # ====================================================================
        # Phase 1: Translate definitions with placeholders, scan for properties
        # Phase 2: Build retrieve CTEs with precomputed columns
        # Phase 3: Resolve placeholders in definition ASTs
        try:
            resolved_asts, phase1_result, phase2_result, opt_stats = run_optimization_phases(
                library, self._context, self
            )
            self._phase2_cte_name_map = phase2_result.cte_name_map
        except RecursionError:
            resolving = list(self._context._resolving_definitions)
            if resolving:
                raise TranslationError(
                    f"Circular definition reference detected (stack overflow). "
                    f"Definitions being resolved: {' → '.join(resolving)}"
                )
            else:
                raise TranslationError(
                    "CQL expression exceeds maximum nesting depth (stack overflow). "
                    "Simplify deeply nested expressions or break them into named definitions."
                )

        # Copy column registry from phase2_result to context for property access optimization.
        # Only overwrite if the new entry has at least as many columns — included-library
        # column registries may already contain richer column sets from their property scans.
        for cte_name, columns in phase2_result.column_registry._columns.items():
            existing = self._context.column_registry._columns.get(cte_name, {})
            if len(columns) >= len(existing):
                self._context.column_registry.register_cte(cte_name, columns)

        # Post-Phase-3: compute direct dependencies for each function promotion
        # CTE so the emission loop can place them after all their dependencies.
        if self._context._function_promotion_ctes:
            self._compute_function_cte_dependencies()

        needs_patient_demographics = (
            phase1_result.needs_patient_demographics
            or any(
                getattr(meta, "uses_demographics", False)
                for meta in self._context.definition_meta.values()
            )
        )

        # Check if any definitions were produced
        if not resolved_asts:
            # No definitions - return just patient IDs
            return self._build_patients_only_sql(
                patient_ids,
                patient_scope=patient_scope,
            )

        # Get definition names in dependency order (use resolved ASTs)
        ordered_names = self._topological_sort_definitions(library, resolved_asts)

        # Determine which definitions to include in output
        if output_columns is None:
            # Include all definitions
            column_mapping = {name: name for name in ordered_names}
            output_definition_names = ordered_names
        elif len(output_columns) == 0:
            # Empty dict - return patient_id only
            column_mapping = {}
            output_definition_names = []
        else:
            # Use specified mapping
            column_mapping = output_columns
            output_definition_names = list(output_columns.values())

        # Build CTE definitions as AST nodes
        cte_defs: List[CTEDefinition] = []
        seen_cte_names: set = set()

        # 1. Build patients CTE
        patients_query = self._build_patients_cte(
            patient_ids,
            patient_scope=patient_scope,
            include_patient_demographics=needs_patient_demographics,
        )
        cte_defs.append(CTEDefinition(name='_patients', query=patients_query))
        seen_cte_names.add('_patients')

        # 2. Preserve legacy hook if an optimization phase still supplies a
        # demographics CTE; current implicit Patient access is folded into _patients.
        if phase2_result.patient_demographics_cte is not None:
            cte_defs.append(CTEDefinition(
                name='_patient_demographics',
                query=phase2_result.patient_demographics_cte,
            ))
            seen_cte_names.add('_patient_demographics')

        # 3. Build retrieve CTEs from optimization phase 2
        # These must come BEFORE definition CTEs because definitions reference them.
        # PERF retrieve-cache: MATERIALIZED prevents DuckDB from inlining each
        # retrieve into consuming definitions and pushing the heavy definition
        # predicates (fhirpath_text/intervalEnd CASE chains) into table scans.
        for cte_name, cte_ast in phase2_result.ctes.items():
            quoted = f'"{cte_name}"'
            if quoted not in seen_cte_names:
                # PERF phase2 item 3: materialization is AUTO (None) — the
                # emission pass keeps MATERIALIZED only for multi-reference
                # CTEs. The Phase-1 pathology (predicate pushdown into base
                # scans) only re-appears when a multi-consumer CTE is inlined
                # at several sites; single-consumer CTEs inline safely.
                cte_defs.append(CTEDefinition(name=quoted, query=cte_ast))
                seen_cte_names.add(quoted)

        # 3.5. P1.2: Build retrieve CTEs from included libraries
        # These must come BEFORE included library definitions so those definitions
        # can reference their own retrieve CTEs.
        # When both the main and included library produce a CTE for the same
        # retrieve, prefer the version with more precomputed columns.
        for cte_name, (cte_ast, col_info) in self._included_retrieve_ctes.items():
            quoted = f'"{cte_name}"'
            if quoted not in seen_cte_names:
                cte_defs.append(CTEDefinition(name=quoted, query=cte_ast))
                seen_cte_names.add(quoted)
            elif col_info:
                # Included library has precomputed columns — check if main has fewer
                main_cols = phase2_result.column_registry._columns.get(cte_name, {})
                if len(col_info) > len(main_cols):
                    # Replace the main library's version with the richer one
                    for i, cdef in enumerate(cte_defs):
                        if cdef.name == quoted:
                            cte_defs[i] = CTEDefinition(name=quoted, query=cte_ast)
                            break

        # 3.6. PERF retrieve-cache candidate 1: share ONE table scan per
        # resource type. For every type with >= 2 retrieve CTEs, prepend a
        # MATERIALIZED "_rt_<Type>" base CTE and rewrite the retrieve CTEs
        # of that type to read from it (resourceType predicate dropped).
        # CMS130 rung5k evidence: 38 retrieve CTEs = 42 resource-table
        # scans reading 263M rows from a 6.2M-row table.
        _retrieve_names = set(phase2_result.ctes.keys())
        _retrieve_names.update(
            name for name in self._included_retrieve_ctes
        )
        shared_retrieve_bases: set[str] = set()
        if _retrieve_names:
            from .cte_builder import (
                build_resource_type_base_cte,
                extract_retrieve_resource_type,
                rewrite_retrieve_to_base,
            )
            _type_of: dict[int, str] = {}
            for _i, _cdef in enumerate(cte_defs):
                if _cdef.name.strip('"') in _retrieve_names:
                    _t = extract_retrieve_resource_type(_cdef.query)
                    if _t:
                        _type_of[_i] = _t
            _by_type: dict[str, list[int]] = {}
            for _i, _t in _type_of.items():
                _by_type.setdefault(_t, []).append(_i)
            _shared_types = {t for t, idxs in _by_type.items() if len(idxs) >= 2}
            if _shared_types:
                restrict_retrieves = self._patient_only_retrieves and (
                    patient_ids is not None or patient_scope == "target_table"
                )
                # Collision guard (second-opinion risk 5): a definition CTE
                # legitimately named e.g. "Encounter" would collide with the
                # _rt_ prefix only if a library defined exactly "_rt_X" —
                # refuse loudly instead of silently dropping the later CTE.
                for _t in _shared_types:
                    _quoted_base = f'"_rt_{_t}"'
                    if any(
                        cdef.name == _quoted_base and _i not in _type_of
                        for _i, cdef in enumerate(cte_defs)
                    ):
                        # NOTE: no local import here — a function-local
                        # `from ..errors import TranslationError` shadows the
                        # module-level import for the WHOLE function scope,
                        # turning the earlier required-parameter raise into
                        # UnboundLocalError.
                        raise TranslationError(
                            f"retrieve-cache base CTE name collision: "
                            f"{_quoted_base} already exists as a non-retrieve CTE"
                        )
                _base_defs = []
                for _i, _cdef in enumerate(cte_defs):
                    _t = _type_of.get(_i)
                    if _t in _shared_types:
                        _base_name = f"_rt_{_t}"
                        cte_defs[_i] = CTEDefinition(
                            name=_cdef.name,
                            query=rewrite_retrieve_to_base(_cdef.query, _base_name, _t),
                            columns=_cdef.columns,
                        )
                for _t in sorted(_shared_types):
                    shared_retrieve_bases.add(f"_rt_{_t}")
                    _base_defs.append(CTEDefinition(
                        name=f'"_rt_{_t}"',
                        query=build_resource_type_base_cte(
                            _t, restrict_to_patients=restrict_retrieves
                        ),
                        materialized=True,
                    ))
                    seen_cte_names.add(f'"_rt_{_t}"')
                # Base CTEs must precede every consumer: insert after the
                # last retrieve CTE but before any definition CTE (insert
                # right before the first rewritten child's position).
                _first_child = min(_by_type[t][0] for t in _shared_types)
                cte_defs[_first_child:_first_child] = _base_defs

        # 3.7. Build mapping from provisional CTE names (valueset URLs) to actual
        # CTE names (display names) for let-variable CTE resolution.
        _prov_to_actual: dict[str, str] = {}
        for (_rt, _vs, _prof), _actual in phase2_result.cte_name_map.items():
            _prov = f"{_rt}: {_vs}" if _vs else _rt
            _prov_to_actual[_prov] = _actual

        # 4. Build CTEs for included library definitions (prefixed names)
        # These must come before main definitions so they can be referenced
        # Topologically sort included definitions so dependencies come first
        included_ordered = self._sort_included_definitions(self._included_definitions)
        # Track CTE names case-insensitively (DuckDB CTE names are
        # case-insensitive) — initialized BEFORE section 4 so the included
        # let-CTE injection can dedupe against existing names.
        seen_lower: dict[str, str] = {}
        # Reset the pre-compute name map so it accumulates fresh for this SQL generation.
        # Compound boolean definitions reference constituent boolean CTEs by name; the map
        # lets the pre-compute body substitute audit-CTE names with pre-compute equivalents,
        # keeping the filter chain on the fast WHERE-EXISTS semi-join path.
        self._precte_name_map: Dict[str, str] = {}  # type: ignore[assignment]
        for prefixed_name in included_ordered:
            sql_expr = self._included_definitions[prefixed_name]
            if isinstance(sql_expr, (SQLUnion, SQLIntersect, SQLExcept)):
                sql_expr = _uncorrelated_set_operation(sql_expr)
            self._pending_precte.clear()
            cte_ast = self._build_included_definition_cte(prefixed_name, sql_expr)
            # Drain any pre-compute CTEs generated by the two-CTE audit approach
            for precte in self._pending_precte:
                cte_defs.append(precte)
            self._pending_precte.clear()
            # Inject let-variable CTEs registered under this included
            # definition BEFORE its CTE — without this, lets promoted while
            # translating the included define's body are only injected in the
            # main-definitions loop below, i.e. AFTER this consumer, and
            # DuckDB raises "Table _let_... does not exist" (forward
            # reference; CMS104).
            for let_cte_name, let_cte_body in list(
                self._context._let_variable_ctes.get(prefixed_name, {}).items()
            ):
                _fixed_body = self._resolve_let_cte_source(let_cte_body, _prov_to_actual)
                quoted = f'"{let_cte_name}"'
                if quoted.lower() not in seen_lower:
                    seen_lower[quoted.lower()] = quoted
                    cte_defs.append(CTEDefinition(name=quoted, query=_fixed_body))
            cte_defs.append(CTEDefinition(name=f'"{prefixed_name}"', query=cte_ast))

        # 5. Build CTEs for each definition (in dependency order)
        # definition_ctes maps name -> (quoted_name, has_resource)
        definition_ctes: Dict[str, tuple] = {}

        # Include retrieve CTEs so identity passthrough works for bare retrieves
        for cte_name in phase2_result.ctes:
            quoted_name = f'"{cte_name}"'
            definition_ctes[cte_name] = (quoted_name, True)

        # Include included library definitions in existing_ctes so identity passthrough works
        for prefixed_name in included_ordered:
            quoted_name = f'"{prefixed_name}"'
            inc_meta = self._context.definition_meta.get(prefixed_name)
            inc_has_resource = inc_meta.has_resource if inc_meta else False
            definition_ctes[prefixed_name] = (quoted_name, inc_has_resource)

        # Track CTE names case-insensitively (DuckDB CTE names are case-insensitive)
        for cte in cte_defs:
            seen_lower[cte.name.lower()] = cte.name

        def _emit_ready_function_promotion_ctes() -> None:
            for (fn_name, fn_src), fn_ctes in list(self._context._function_promotion_ctes.items()):
                deps = self._context._function_cte_deps.get((fn_name, fn_src), set())
                # All dependencies must be in definition_ctes (i.e., already emitted).
                # Profile-suffix tolerance: the pre-scan source name may lack
                # the emitted retrieve CTE's distinguishing suffix; accept the
                # unique suffixed spelling (mirrors _resolve_function_cte_source).
                _src_emitted = fn_src in definition_ctes or any(
                    k.startswith(fn_src + " (") for k in definition_ctes
                )
                if not _src_emitted:
                    continue  # source not yet emitted
                if not deps.issubset(definition_ctes.keys()):
                    continue  # some dependencies not yet emitted
                for fn_cte_name, fn_cte_body in fn_ctes.items():
                    _fixed_body = self._resolve_function_cte_source(fn_cte_body, definition_ctes)
                    quoted_fn = f'"{fn_cte_name}"'
                    if quoted_fn.lower() not in seen_lower:
                        seen_lower[quoted_fn.lower()] = quoted_fn
                        cte_defs.append(CTEDefinition(name=quoted_fn, query=_fixed_body))
                # Remove so we don't try to emit again
                self._context._function_promotion_ctes.pop((fn_name, fn_src), None)

        # Included-library and retrieve-backed sources are already emitted before
        # main definitions, so their promoted function CTEs must be available to
        # the first main definition that references them.
        if (
            output_columns is not None
            and not self._context.audit_mode
            and not getattr(self._context, "_fold_marker_placeholders", None)
        ):
            ordered_names = self._needed_population_definitions(
                ordered_names, resolved_asts, cte_defs, output_definition_names
            )
        _emit_ready_function_promotion_ctes()

        for name in ordered_names:
            expr = resolved_asts[name]
            if isinstance(expr, (SQLUnion, SQLIntersect, SQLExcept)):
                # QA-D03-004: nested set-operation defines (`((A intersect B) except C)
                # union C`) carry inner `_pt.patient_id` correlations that CTE-level
                # wrapping only rewrites at top level. Uncorrelate recursively before
                # building the CTE, matching translate_library_to_sql.
                expr = _uncorrelated_set_operation(expr)
            self._pending_precte.clear()
            cte_ast, has_resource = self._build_definition_cte_with_patient_id(
                name, expr, definition_ctes
            )
            # Inject let-variable CTEs for this definition right before its CTE.
            # They come BEFORE the definition's pre-compute CTE: in audit mode the
            # definition's expression lives in `__pre_<name>`, so a let-CTE emitted
            # after it is a forward reference (QA-D09-001:
            # `First(<stored list define>).value` -> `_cse_deflist_* does not exist`).
            # This ensures they come after any earlier definition CTEs they reference.
            if name in self._context._let_variable_ctes:
                for let_cte_name, let_cte_body in self._context._let_variable_ctes[name].items():
                    _fixed_body = self._resolve_let_cte_source(let_cte_body, _prov_to_actual)
                    quoted = f'"{let_cte_name}"'
                    if quoted.lower() not in seen_lower:
                        seen_lower[quoted.lower()] = quoted
                        # CSE union-chain CTEs MUST be MATERIALIZED: their
                        # bodies carry aggregate folds (WITH RECURSIVE) and
                        # are consumed via correlated lookups
                        # `(SELECT value FROM cte AS _lv WHERE ...)`.
                        # DuckDB inlines plain CTEs into those lookup
                        # subqueries, and an inlined recursive fold breaks
                        # the lookup's scope binding (Binder Error
                        # "Referenced table _lv not found, candidates: _pt";
                        # CMS136 — verified: stubbing the cse body OR
                        # forcing MATERIALIZED resolves it). AUTO counting
                        # also under-counts these refs (lookups live in
                        # sibling let-CTE bodies, not the final select).
                        cte_defs.append(CTEDefinition(
                            name=quoted,
                            query=_fixed_body,
                            materialized=True if let_cte_name.startswith("_cse_") else None,
                        ))
            # Drain any pre-compute CTEs generated by the two-CTE audit approach
            for precte in self._pending_precte:
                precte_lower = precte.name.lower()
                if precte_lower not in seen_lower:
                    seen_lower[precte_lower] = precte.name
                    cte_defs.append(precte)
            self._pending_precte.clear()
            cte_name = self._unique_cte_name(name, seen_lower)
            quoted_name = f'"{cte_name}"'
            cte_defs.append(CTEDefinition(name=quoted_name, query=cte_ast))
            definition_ctes[name] = (quoted_name, has_resource)
            # Sync metadata so downstream references use correct column
            meta = self._context.definition_meta.get(name)
            if meta is not None:
                meta.has_resource = has_resource
                if has_resource:
                    meta.value_column = "resource"
                elif meta.value_column == "resource":
                    meta.value_column = "value"

            # Inject function promotion CTEs whose dependencies are all satisfied.
            # A function CTE can be emitted once every definition it references
            # (directly) has been emitted above. The source definition is always
            # a dependency (it provides the FROM clause), so this naturally defers
            # the CTE until at least after the source.
            _emit_ready_function_promotion_ctes()

        # Safety: any remaining function promotion CTEs have unresolvable
        # dependencies (shouldn't happen in practice). Remove them from
        # _promoted_cte_keys so call sites fall back to inline expansion.
        if self._context._function_promotion_ctes:
            for key in list(self._context._function_promotion_ctes.keys()):
                _logger.warning(
                    "Function promotion CTE %s was never emitted (unresolvable "
                    "dependencies); falling back to inline expansion", key)
                self._context._promoted_cte_keys.discard(key)
            self._context._function_promotion_ctes.clear()

        # 6. Build final SELECT with LEFT JOINs
        final_select_ast = self._build_population_final_select(
            column_mapping, output_definition_names, resource_output=resource_output,
            membership_columns=membership_columns,
        )

        # Assemble the complete SQL using AST - call to_sql() only here at final assembly
        fragment = SQLFragment(main_query=final_select_ast, ctes=cte_defs)
        if (
            output_columns is not None
            and not self._context.audit_mode
            and not getattr(self._context, "_fold_marker_placeholders", None)
        ):
            # Fold markers name dependencies only after SQL serialization.
            fragment.prune_unreferenced_ctes()
        if shared_retrieve_bases:
            from .cte_builder import share_retrieve_valueset_filters
            fragment.ctes = share_retrieve_valueset_filters(
                fragment.ctes, _retrieve_names, shared_retrieve_bases
            )
        # A few high-level constructs synthesize FHIRPath calls after retrieve
        # optimization has resolved placeholders. Run the property-column pass
        # over the final AST as a last chance to reuse precomputed retrieve
        # columns for late-generated property expressions.
        from .retrieve_optimizer import (
            optimize_property_access,
            optimize_rendered_property_access,
            propagate_resource_column_lineage,
        )
        if self._context.column_registry:
            fragment.ctes = propagate_resource_column_lineage(
                fragment.ctes, self._context.column_registry
            )
            fragment.ctes = [
                CTEDefinition(
                    name=cte.name,
                    query=optimize_property_access(
                        cte.query, self._context.column_registry
                    ),
                    columns=cte.columns,
                    materialized=cte.materialized,
                )
                for cte in fragment.ctes
            ]
            fragment.main_query = optimize_property_access(
                fragment.main_query, self._context.column_registry
            )
        if not self._context.audit_mode:
            from .ordered_lookups import rank_repeated_lookups, share_ordered_let_lookups

            if output_columns is not None and not getattr(self._context, "_fold_marker_placeholders", None):
                share_ordered_let_lookups(
                    fragment,
                    {
                        f'"{name}"'
                        for group in self._context._let_variable_ctes.values()
                        for name in group
                    },
                    {name.casefold() for name in _retrieve_names},
                )
            fragment.ctes = rank_repeated_lookups(fragment.ctes)
        import os

        if os.environ.get("FHIR4DS_CQL_LATERAL_DEDUP", "1") != "0":
            min_occurrences = int(os.environ.get("FHIR4DS_CQL_LATERAL_DEDUP_MIN", "2"))
            fragment.deduplicate_lateral_aliases(min_occurrences=min_occurrences)
        # AMUX-126: rewrite promotion-lookup correlated scalar subqueries as
        # LEFT JOINs (structural planner immunity — duckdb/duckdb#28842).
        # Gated for A/B validation; defaults ON once validated.
        if os.environ.get("FHIR4DS_CQL_PROMOTION_JOINS", "0") == "1":
            fragment.rewrite_promotion_lookups_as_joins()
        sql_text = self._substitute_fold_placeholders(fragment.to_sql(
            retrieve_names=_retrieve_names if not self._context.audit_mode else None,
        ))
        if self._context.column_registry:
            sql_text = optimize_rendered_property_access(
                sql_text, self._context.column_registry
            )
        # Text-level fix for CASE WHEN audit_xxx(...) patterns that survived
        # AST-level demotion (subexpressions serialised to SQLRaw early).
        if self.context.audit_mode:
            from ..translator.expressions._query import demote_audit_in_text
            sql_text = demote_audit_in_text(sql_text)
        return sql_text

    def _build_patients_cte(
        self,
        patient_ids: Optional[List[str]] = None,
        *,
        patient_scope: str = "literal",
        include_patient_demographics: bool = False,
    ) -> SQLSelect:
        """
        Build the patients CTE query.

        Args:
            patient_ids: Optional list of patient IDs to filter.
            patient_scope: ``"literal"`` for the existing literal filter, or
                ``"target_table"`` to read IDs from
                ``_fhir4ds_target_patients``.
            include_patient_demographics: Include the current Patient resource
                and birth_date columns for implicit Patient-context CQL.

        Returns:
            SQLSelect AST node for the patients CTE body.

        Note:
            Uses "_patients" (with underscore prefix) to avoid collision with
            user-defined CTEs like "Patients". DuckDB treats "patients" and
            "Patients" as the same identifier, so we use "_patients" as the
            internal name for the base patient reference table.

        PERF phase2: this CTE previously enumerated ``patient_ref`` over EVERY
        resource row and, per row, executed two correlated scalar subqueries
        (the Patient resource fetch, duplicated for birth_date) plus an EXISTS
        probe into ``resources`` -- a full pass over the whole table with
        per-row correlated work (on the scaling cohort: 6.19M rows and ~27%
        of CMS68 exclusive time). Every conformant source (``FHIRDataLoader``
        and all built-in source adapters) sets ``patient_ref = id`` on
        Patient rows, so the Patient row itself always contributes its own
        id and membership reduces to "a Patient resource with this id
        exists". The rewrite therefore scans Patient rows once (single
        sequential scan / hash join); no per-row subqueries over resources.
        """
        if patient_scope not in ("literal", "target_table"):
            raise ValueError(
                "patient_scope must be one of 'literal' or 'target_table', "
                f"got {patient_scope!r}"
            )

        # Demographics columns come straight from the joined Patient row;
        # fhirpath_date normalize() wraps itself in CAST(... AS VARCHAR),
        # matching the historical CTE output shape.
        def _demographics_columns(
            resource_expr: SQLExpression,
        ) -> List[SQLExpression]:
            return [
                SQLAlias(expr=resource_expr, alias="patient_resource"),
                SQLAlias(
                    expr=SQLFunctionCall(
                        name="fhirpath_date",
                        args=[resource_expr, SQLLiteral(value="birthDate")],
                    ),
                    alias="birth_date",
                ),
            ]

        if patient_scope == "target_table":
            columns: List[SQLExpression] = [
                SQLAlias(
                    expr=SQLQualifiedIdentifier(parts=["_target", "patient_id"]),
                    alias="patient_id",
                ),
            ]
            if include_patient_demographics:
                columns.extend(_demographics_columns(
                    SQLQualifiedIdentifier(parts=["p", "resource"])
                ))
            # INNER JOIN replaces the old per-row EXISTS probe with a hash
            # join against the (small) Patient partition.
            patient_join = SQLJoin(
                join_type="INNER",
                table=SQLAlias(expr=SQLIdentifier(name="resources"), alias="p"),
                on_condition=SQLBinaryOp(
                    operator="AND",
                    left=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=["p", "resourceType"]),
                        right=SQLLiteral(value="Patient"),
                    ),
                    right=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=["p", "id"]),
                        right=SQLQualifiedIdentifier(parts=["_target", "patient_id"]),
                    ),
                ),
            )
            # DISTINCT ON (patient_id): one row per patient even when
            # duplicate Patient rows exist (same id, different resource
            # JSON). The old correlated-subquery LIMIT 1 guaranteed this;
            # a plain DISTINCT over (id, resource) would keep every
            # duplicate and fan out downstream joins (review finding 1.1).
            return SQLSelect(
                distinct_on=[SQLQualifiedIdentifier(parts=["_target", "patient_id"])]
                if include_patient_demographics else None,
                distinct=not include_patient_demographics,
                columns=columns,
                from_clause=SQLAlias(
                    expr=SQLIdentifier(name="_fhir4ds_target_patients"),
                    alias="_target",
                ),
                joins=[patient_join],
            )

        patient_id_expr = SQLQualifiedIdentifier(parts=["p", "id"])
        where_condition: SQLExpression = SQLBinaryOp(
            operator="AND",
            left=SQLBinaryOp(
                operator="IS NOT",
                left=patient_id_expr,
                right=SQLNull(),
            ),
            right=SQLBinaryOp(
                operator="=",
                left=SQLQualifiedIdentifier(parts=["p", "resourceType"]),
                right=SQLLiteral(value="Patient"),
            ),
        )
        if patient_ids is not None and len(patient_ids) == 0:
            where_condition = SQLBinaryOp(
                operator="AND",
                left=where_condition,
                right=SQLLiteral(value=False),
            )
        elif patient_ids is not None:
            id_literals = [
                SQLLiteral(value=pid) for pid in patient_ids
            ]
            where_condition = SQLBinaryOp(
                operator="AND",
                left=where_condition,
                right=SQLBinaryOp(
                    operator="IN",
                    left=patient_id_expr,
                    right=SQLList(items=id_literals),
                ),
            )
        columns = [
            SQLAlias(expr=patient_id_expr, alias="patient_id"),
        ]
        if include_patient_demographics:
            columns.extend(_demographics_columns(
                SQLQualifiedIdentifier(parts=["p", "resource"])
            ))
        # DISTINCT ON (p.id): one row per patient even when duplicate
        # Patient rows exist (same id, different resource JSON) — the old
        # correlated-subquery LIMIT 1 guaranteed this (review finding 1.1).
        return SQLSelect(
            distinct_on=[patient_id_expr] if include_patient_demographics else None,
            distinct=not include_patient_demographics,
            columns=columns,
            from_clause=SQLAlias(
                expr=SQLIdentifier(name="resources"),
                alias="p",
            ),
            where=where_condition,
        )

    def _build_patients_only_sql(
        self,
        patient_ids: Optional[List[str]] = None,
        *,
        patient_scope: str = "literal",
    ) -> str:
        """
        Build SQL that returns only patient IDs.

        Args:
            patient_ids: Optional list of patient IDs to filter.

        Returns:
            SQL string.
        """
        patients_query = self._build_patients_cte(
            patient_ids,
            patient_scope=patient_scope,
        )
        cte = CTEDefinition(name='_patients', query=patients_query)
        final = SQLSelect(
            columns=[SQLIdentifier(name="patient_id")],
            from_clause=SQLIdentifier(name="_patients"),
            order_by=[(SQLIdentifier(name="patient_id"), "ASC")],
        )
        fragment = SQLFragment(main_query=final, ctes=[cte])
        return self._substitute_fold_placeholders(fragment.to_sql())

    def _needed_population_definitions(
        self,
        ordered_names: list[str],
        resolved_asts: dict[str, SQLExpression],
        cte_defs: list[CTEDefinition],
        output_definitions: list[str],
    ) -> list[str]:
        """Find requested CTE dependencies after translation, before wrapping definitions."""
        let_ctes = self._context._let_variable_ctes
        function_ctes = self._context._function_promotion_ctes
        auxiliary = []
        for owner, group in let_ctes.items():
            for name, query in group.items():
                # Let CTEs are emitted with their owning definition.
                auxiliary.append(CTEDefinition(
                    name=f'"{name}"',
                    query=SQLArray(elements=[query, SQLIdentifier(owner, quoted=True)]),
                ))
        for key, group in function_ctes.items():
            dependencies = self._context._function_cte_deps.get(key, ())
            refs = [SQLIdentifier(name, quoted=True) for name in (key[1], *dependencies)]
            auxiliary.extend(
                CTEDefinition(name=f'"{name}"', query=SQLArray(elements=[query, *refs]))
                for name, query in group.items()
            )

        local_names = {f'"{name}"'.lower() for name in ordered_names}
        if len(local_names) != len(ordered_names) or any(
            cte.name.lower() in local_names for cte in (*cte_defs, *auxiliary)
        ):
            # Preserve name allocation when local definitions share a spelling.
            return ordered_names

        definitions = {}
        for name in ordered_names:
            meta = self._context.definition_meta.get(name)
            keys = (meta.tracked_refs or {}) if meta is not None else ()
            refs = [
                SQLIdentifier(key[0] if isinstance(key, tuple) else key, quoted=True)
                for key in keys
            ]
            definitions[name] = CTEDefinition(
                name=f'"{name}"',
                query=SQLArray(elements=[resolved_asts[name], *refs]),
            )
        # Use the same reachability walk as final pruning, including identifiers
        # embedded in raw SQL. The synthetic graph is never rendered.
        dependencies = SQLFragment(
            main_query=SQLSelect(columns=[SQLIdentifier(name, quoted=True) for name in output_definitions]),
            ctes=[*cte_defs, *auxiliary, *definitions.values()],
        )
        dependencies.prune_unreferenced_ctes()
        reachable = {id(cte) for cte in dependencies.ctes}
        return [name for name in ordered_names if id(definitions[name]) in reachable]

    def _has_unresolved_refs(self, expr: "SQLExpression") -> bool:
        """Check if AST has obvious unresolved references (single-letter identifiers).
        
        Checks for patterns like fhirpath_text(A, ...) where A is a single-letter
        identifier that should have been resolved to a proper table alias.
        Excludes known valid SQL aliases: p (_patients), r (resources), etc.,
        as well as any single-letter alias defined within the expression itself
        (e.g., FROM "SomeCTE" AS E creates a valid alias E).
        """
        # Known valid single-letter SQL aliases used in generated CTEs
        _VALID_ALIASES = {'p', 'r', 's'}
        # Also collect aliases defined within this expression so that
        # inlined function bodies with short aliases (E, C, D, etc.) that
        # appear in subquery FROM clauses are not flagged as unresolved.
        _VALID_ALIASES = _VALID_ALIASES | self._collect_defined_aliases(expr)
        # Check if expression contains any single-letter identifier (A-Z)
        # These indicate failed query source translation
        for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
            if letter.lower() in _VALID_ALIASES:
                continue
            if ast_references_name(expr, letter):
                return True
        return False

    def _fallback_cte_sql(self, name: str, meta) -> SQLExpression:
        """Generate a safe fallback CTE for definitions that couldn't be properly translated.
        
        Matches the expected column shape: RESOURCE_ROWS definitions get a
        ``resource`` column so downstream CTEs that reference it don't fail.
        """
        from ..translator.context import RowShape

        columns = [SQLQualifiedIdentifier(parts=["_pt", "patient_id"])]
        if meta is not None and meta.shape == RowShape.RESOURCE_ROWS:
            columns.append(SQLAlias(
                expr=SQLCast(expression=SQLNull(), target_type="JSON"),
                alias="resource",
            ))
        else:
            columns.append(SQLAlias(expr=SQLNull(), alias="value"))
        return SQLSelect(
            columns=columns,
            from_clause=SQLAlias(expr=SQLIdentifier(name="_patients"), alias="_pt"),
            where=SQLLiteral(value=False),
        )

    def _build_optimized_retrieve_cte(
        self,
        resource_type: str,
        valueset_url: Optional[str] = None,
        valueset_alias: Optional[str] = None,
        profile_url: Optional[str] = None,
        name: Optional[str] = None,
    ) -> SQLExpression:
        """
        Build an optimized CTE for a FHIR resource retrieve.

        Uses SQLRetrieveCTE to generate SQL with pre-computed columns for
        commonly accessed choice-type fields (e.g., effective_date, onset_date).

        Args:
            resource_type: FHIR resource type (e.g., "Condition", "Observation").
            valueset_url: Optional ValueSet URL for code filtering.
            valueset_alias: Short alias from CQL (e.g., "Essential Hypertension").
            profile_url: Optional US-Core/QICore profile URL.
            name: Optional CTE name (auto-generated if not provided).

        Returns:
            SQLExpression AST for the CTE body (without the CTE name and AS).

        Example output:
            SELECT
                r.patient_ref AS patient_id,
                r.resource,
                COALESCE(fhirpath_date(r.resource, 'onsetDateTime'),
                         fhirpath_date(r.resource, 'onsetPeriod.start')) AS onset_date
            FROM resources r
            WHERE r.resourceType = 'Condition'
              AND in_valueset(r.resource, 'code', 'http://...')
        """
        cte = SQLRetrieveCTE.create_with_precomputed_columns(
            resource_type=resource_type,
            valueset_url=valueset_url,
            valueset_alias=valueset_alias,
            profile_url=profile_url,
            name=name,
            fhir_schema=self._fhir_schema,
            profile_registry=self._profile_registry,
            column_mappings=self._context.column_mappings,
            choice_type_prefixes=self._context.choice_type_prefixes,
        )

        # Register columns in column registry
        col_info = cte.get_column_info()
        if col_info:
            self._context.column_registry.register_cte(cte.name, col_info)

        return cte

    def _build_population_final_select(
        self,
        column_mapping: Dict[str, str],
        output_definition_names: List[str],
        resource_output: str = "reference",
        *,
        membership_columns: Optional[Collection[str]] = None,
    ) -> SQLSelect:
        """
        Build the final SELECT statement for population evaluation.

        Uses LEFT JOINs for scalar defines and correlated subqueries for
        multi-value and resource defines, producing one row per patient
        with columns for each definition.

        Args:
            column_mapping: Mapping of output column name to definition name.
            output_definition_names: List of definition names to include.
            resource_output: "reference" for ResourceType/id strings, "json" for full JSON.
            membership_columns: Output aliases that interpret null Boolean as false.

        Returns:
            SQLSelect AST node for the final SELECT.
        """
        from ..translator.context import RowShape

        # Validate requested output definitions up front (BUGFIX-004/U3):
        # an unknown definition name would otherwise fall into the generic
        # UNKNOWN-shape branch below, emit broken SQL referencing a
        # nonexistent CTE, and surface as an opaque DuckDB
        # CatalogException at execution. Fail typed and actionable here.
        missing = [
            def_name
            for def_name in column_mapping.values()
            if def_name not in self._context.definition_meta
        ]
        if missing:
            available = sorted(self._context.definition_meta)
            raise ValueError(
                f"Unknown definition name(s) in output columns: {missing}. "
                f"Available definitions: {available}"
            )

        # Build SELECT columns
        columns: List[SQLExpression] = [
            SQLQualifiedIdentifier(parts=["_pt", "patient_id"])
        ]

        # Track which defines need LEFT JOINs
        join_def_names = set()

        for output_col, def_name in column_mapping.items():
            meta = self._context.definition_meta.get(def_name)
            shape = meta.shape if meta else RowShape.UNKNOWN
            cql_type = (meta.cql_type or "Any") if meta else "Any"
            quoted = f'"{def_name}"'

            if shape == RowShape.PATIENT_SCALAR:
                # Scalar defines: use LEFT JOIN
                join_def_names.add(def_name)
                if meta is not None and meta.is_scalar_boolean:
                    is_membership = membership_columns is None or output_col in membership_columns
                    bool_result: SQLExpression = SQLQualifiedIdentifier(
                        parts=[quoted, meta.value_column or "value"]
                    )
                    full_audit = (
                        self._context.audit_mode
                        and self._context.audit_expressions
                        and meta.is_predicate_boolean
                    )
                    if full_audit:
                        audit_result = SQLQualifiedIdentifier(parts=[quoted, "_audit_result"])
                        bool_result = SQLStructFieldAccess(expr=audit_result, field_name="result")
                    if is_membership:
                        # CQM IG 3.10 interprets null as false for population membership.
                        bool_result = SQLFunctionCall(name="COALESCE", args=[
                            bool_result, SQLLiteral(value=False),
                        ])
                    if full_audit:
                        expr = SQLAuditStruct(
                            result_expr=bool_result,
                            evidence_expr=SQLFunctionCall(name="COALESCE", args=[
                                SQLStructFieldAccess(expr=audit_result, field_name="evidence"),
                                SQLArray(),
                            ]),
                        )
                    elif self._context.audit_mode and meta.is_predicate_boolean:
                        evidence_parts = self._collect_population_evidence(def_name)
                        expr = SQLAuditStruct(
                            result_expr=bool_result,
                            evidence_expr=SQLRaw(" || ".join(evidence_parts)) if evidence_parts else SQLArray(),
                        )
                    else:
                        expr = bool_result
                else:
                    # Non-boolean scalar: return .value_column (NULL if no row)
                    col_name = meta.value_column if meta and meta.value_column else "value"
                    expr = SQLQualifiedIdentifier(parts=[quoted, col_name])

            elif shape == RowShape.PATIENT_MULTI_VALUE:
                # Multi-value: correlated subquery returning LIST
                value_col = meta.value_column if meta and meta.value_column else "value"
                inner_select = SQLSelect(
                    columns=[SQLFunctionCall(
                        name="COALESCE",
                        args=[
                            SQLFunctionCall(
                                name="LIST",
                                args=[SQLQualifiedIdentifier(parts=[quoted, value_col])],
                            ),
                            SQLArray(elements=[]),
                        ],
                    )],
                    from_clause=SQLIdentifier(name=def_name, quoted=True),
                    where=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=[quoted, "patient_id"]),
                        right=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                    ),
                )
                expr = SQLSubquery(query=inner_select)

            elif shape == RowShape.RESOURCE_ROWS:
                # Resource rows: correlated subquery returning LIST of refs or JSON
                # Filter out NULL resources to avoid [NULL] in LIST aggregation
                # (can occur when INTERSECT/EXCEPT produces empty sets but the
                # CTE still has a row per patient with NULL resource).
                correlated_where = SQLBinaryOp(
                    operator="AND",
                    left=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=[quoted, "patient_id"]),
                        right=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                    ),
                    right=SQLBinaryOp(
                        operator="IS NOT",
                        left=SQLQualifiedIdentifier(parts=[quoted, "resource"]),
                        right=SQLNull(),
                    ),
                )

                # Check if the CTE actually contains FHIR resources or scalar values.
                # Multi-source queries with scalar returns (e.g., Max({dates})) are
                # classified as RESOURCE_ROWS but their "resource" column holds a
                # primitive value (date string), not FHIR JSON.
                _RESOURCE_ROW_PRIMITIVE_TYPES = frozenset({
                    "Boolean", "Integer", "Decimal", "String", "DateTime", "Date",
                    "Time", "Quantity", "Code", "Concept", "Ratio",
                })

                def _unwrap_cql_type(t: str) -> str:
                    """Strip List<> or Interval<> wrapper to get inner type name."""
                    for prefix in ("List<", "Interval<"):
                        if t.startswith(prefix) and t.endswith(">"):
                            return t[len(prefix):-1]
                    return t

                _inner_type = _unwrap_cql_type(cql_type or "")
                _is_scalar_resource_rows = (
                    cql_type in _RESOURCE_ROW_PRIMITIVE_TYPES
                    or _inner_type in _RESOURCE_ROW_PRIMITIVE_TYPES
                    or cql_type == "Any"
                    # A Tuple row (`from "Names" N return Tuple { f: N.family }`) is
                    # stored as a JSON object in the resource column; projecting it as
                    # a resource listed `resourceType/id` and answered NULL (AMUX-271 #6).
                    or _inner_type.startswith("Tuple")
                )

                if _is_scalar_resource_rows:
                    # Scalar values in resource column: output directly (no JSON extraction)
                    inner_select = SQLSelect(
                        columns=[SQLFunctionCall(
                            name="COALESCE",
                            args=[
                                SQLFunctionCall(
                                    name="LIST",
                                    args=[SQLQualifiedIdentifier(parts=[quoted, "resource"])],
                                ),
                                SQLArray(elements=[]),
                            ],
                        )],
                        from_clause=SQLIdentifier(name=def_name, quoted=True),
                        where=correlated_where,
                    )
                    expr = SQLSubquery(query=inner_select)
                elif resource_output == "json":
                    # Return list of full JSON strings
                    inner_select = SQLSelect(
                        columns=[SQLFunctionCall(
                            name="COALESCE",
                            args=[
                                SQLFunctionCall(
                                    name="LIST",
                                    args=[SQLQualifiedIdentifier(parts=[quoted, "resource"])],
                                ),
                                SQLArray(elements=[]),
                            ],
                        )],
                        from_clause=SQLIdentifier(name=def_name, quoted=True),
                        where=correlated_where,
                    )
                    expr = SQLSubquery(query=inner_select)
                else:
                    # Return list of "ResourceType/id" strings
                    ref_expr = SQLBinaryOp(
                        operator="||",
                        left=SQLBinaryOp(
                            operator="||",
                            left=SQLFunctionCall(
                                name="json_extract_string",
                                args=[
                                    SQLQualifiedIdentifier(parts=[quoted, "resource"]),
                                    SQLLiteral(value="$.resourceType"),
                                ],
                            ),
                            right=SQLLiteral(value="/"),
                        ),
                        right=SQLFunctionCall(
                            name="json_extract_string",
                            args=[
                                SQLQualifiedIdentifier(parts=[quoted, "resource"]),
                                SQLLiteral(value="$.id"),
                            ],
                        ),
                    )
                    inner_select = SQLSelect(
                        columns=[SQLFunctionCall(
                            name="COALESCE",
                            args=[
                                SQLFunctionCall(name="LIST", args=[ref_expr]),
                                SQLArray(elements=[]),
                            ],
                        )],
                        from_clause=SQLIdentifier(name=def_name, quoted=True),
                        where=correlated_where,
                    )
                    expr = SQLSubquery(query=inner_select)

            else:  # RowShape.UNKNOWN
                # Unknown-shape CTEs are always generated with a `value` column
                # (they go through the non-boolean scalar path in cte_manager).
                # Return the actual value rather than a boolean presence check so that
                # simple definitions like `Patient.birthDate`, `Patient.gender`, and
                # `AgeInYears()` surface their real values instead of TRUE/FALSE.
                join_def_names.add(def_name)
                col_name = meta.value_column if meta and meta.value_column else "value"
                expr = SQLQualifiedIdentifier(parts=[quoted, col_name])

            columns.append(SQLAlias(expr=expr, alias=output_col))

        # Build LEFT JOINs only for defines that need them (scalars and unknowns).
        # QA-D9S-002: dedup — output_definition_names may list the same definition
        # twice (e.g. Initial Population and Denominator both referencing the same
        # boolean define); one JOIN per definition, or DuckDB raises
        # "Ambiguous reference to table X (duplicate alias X)".
        joins = []
        seen_join_defs: set = set()
        for def_name in output_definition_names:
            if def_name in join_def_names and def_name not in seen_join_defs:
                seen_join_defs.add(def_name)
                joins.append(SQLJoin(
                    join_type="LEFT",
                    table=SQLIdentifier(name=def_name, quoted=True),
                    on_condition=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                        right=SQLQualifiedIdentifier(parts=[f'"{def_name}"', "patient_id"]),
                    ),
                ))

        return SQLSelect(
            columns=columns,
            from_clause=SQLAlias(
                expr=SQLIdentifier(name="_patients"), alias="_pt", implicit_alias=True
            ),
            joins=joins,
            order_by=[(SQLQualifiedIdentifier(parts=["_pt", "patient_id"]), "ASC")],
        )

    def _collect_population_evidence(self, def_name: str) -> list:
        """Collect evidence SQL fragments for population-only audit.

        In population-only audit mode (audit_expressions=False), expression-level
        evidence is unavailable.  Instead, collect evidence from the retrieve CTEs
        that the definition transitively depends on.  Each evidence fragment is a
        SQL expression that produces a list of evidence structs.

        QA-D9S-001: when a boolean definition in the dependency chain carries
        ``population_evidence_filters`` for a retrieve CTE (extracted from its
        correlated EXISTS WHERE), those filters are re-applied to the evidence
        subquery so evidence cites only resources satisfying the criteria.
        Filters are gathered transitively through the definition chain; a CTE
        with filters from more than one definition is left unfiltered
        (ambiguous which arm's rows are the causal evidence).
        """
        from ..translator.context import RowShape
        from ..translator.ast_utils import replace_qualified_alias

        meta = self._context.definition_meta.get(def_name)
        if meta is None:
            return []

        # Gather all resource CTEs this definition depends on
        src_ctes = set(getattr(meta, 'source_resource_ctes', []))
        if not src_ctes:
            # Walk output definition → included definitions transitively
            self._resolve_transitive_resource_ctes(def_name, src_ctes, set())

        # QA-D9S-001: the definition's meta carries per-CTE evidence filters
        # merged transitively at translate time (context.definitions is cleared
        # before population-SQL generation, so the chain cannot be walked here).
        eff_filters: dict = dict(getattr(meta, 'population_evidence_filters', {}) or {})
        eff_filters = {k: v for k, v in eff_filters.items() if k in src_ctes}

        retrieve_cte_names = getattr(self._context, '_audit_retrieve_cte_names', set())
        definition_cte_names = getattr(self._context, '_audit_definition_cte_names', set())
        all_audit_cte_names = retrieve_cte_names | definition_cte_names

        parts = []
        for cte_name in sorted(src_ctes):
            if cte_name in all_audit_cte_names:
                # CTE has _audit_item: correlated subquery to collect evidence
                quoted = f'"{cte_name}"'
                flt = eff_filters.get(cte_name)
                if flt:
                    _alias, _conds = flt
                    if _conds:
                        # QA-D9S-001: re-apply the definition's EXISTS row
                        # filters so evidence cites only criteria-satisfying
                        # resources.
                        ev_alias = f"__ev_{len(parts)}"
                        cond_sql = " AND ".join(
                            f"({replace_qualified_alias(c, _alias, ev_alias).to_sql()})"
                            for c in _conds
                        )
                        parts.append(
                            f"COALESCE((SELECT LIST({ev_alias}._audit_item) "
                            f"FROM {quoted} AS {ev_alias} "
                            f"WHERE {ev_alias}.patient_id = _pt.patient_id "
                            f"AND {ev_alias}._audit_item IS NOT NULL "
                            f"AND {cond_sql}), [])"
                        )
                        continue
                parts.append(
                    f"COALESCE((SELECT LIST({quoted}._audit_item) "
                    f"FROM {quoted} WHERE {quoted}.patient_id = _pt.patient_id "
                    f"AND {quoted}._audit_item IS NOT NULL), [])"
                )
            else:
                # RESOURCE_ROWS CTE without _audit_item: build evidence from resource
                sub_meta = self._context.definition_meta.get(cte_name)
                if sub_meta and getattr(sub_meta, 'has_resource', False):
                    quoted = f'"{cte_name}"'
                    _threshold_lit = cte_name.replace("'", "''")
                    parts.append(
                        f"COALESCE((SELECT LIST(struct_pack("
                        f"target := json_extract_string({quoted}.resource, '$.resourceType') || '/' || "
                        f"json_extract_string({quoted}.resource, '$.id'), "
                        f"attribute := CAST(NULL AS VARCHAR), value := CAST(NULL AS VARCHAR), "
                        f"operator := 'exists', threshold := '{_threshold_lit}', "
                        f"trace := CAST([] AS VARCHAR[]))) "
                        f"FROM {quoted} WHERE {quoted}.patient_id = _pt.patient_id "
                        f"AND {quoted}.resource IS NOT NULL), [])"
                    )
        return parts

    def _resolve_transitive_resource_ctes(
        self, def_name: str, result: set, visited: set,
    ) -> None:
        """Walk definition dependencies to find all transitive resource CTEs."""
        if def_name in visited:
            return
        visited.add(def_name)
        meta = self._context.definition_meta.get(def_name)
        if meta is None:
            return
        src = getattr(meta, 'source_resource_ctes', [])
        if src:
            result.update(src)
            return
        # Check the AST for CTE references
        ast_expr = self._context.get_definition(def_name)
        if ast_expr is not None:
            from ..translator.ast_utils import collect_cte_references
            try:
                refs = collect_cte_references(ast_expr)
                for ref in refs:
                    sub_meta = self._context.definition_meta.get(ref)
                    if sub_meta:
                        self._resolve_transitive_resource_ctes(ref, result, visited)
            except (AttributeError, KeyError, TypeError) as e:
                _logger.warning(
                    "Failed to resolve transitive CTEs for '%s': %s (%s). "
                    "CTE dependencies may be incomplete.",
                    def_name, e, type(ast_expr).__name__,
                )

    def translate_definition(self, definition: Definition) -> SQLExpression:
        """
        Translate a single CQL definition to SQL.

        Args:
            definition: The definition to translate.

        Returns:
            SQLExpression containing the translated SQL.
        """
        from ..translator.context import DefinitionMeta

        # Set context if specified
        original_context = self._context.context_type
        if definition.context:
            self._context.set_context_type(definition.context)

        # Cycle detection: guard against circular definition references
        def_name = definition.name
        if def_name in self._context._resolving_definitions:
            cycle_path = " → ".join(self._context._resolving_definitions) + f" → {def_name}"
            raise TranslationError(
                f"Circular definition reference detected: {cycle_path}"
            )
        self._context._resolving_definitions.add(def_name)
        self._context._current_definition = def_name

        try:
            # Create a fresh query builder for this definition to track JOIN dependencies
            # This enables JOIN optimization during CTE building phase
            query_builder = SQLQueryBuilder(context=self._context)
            old_builder = self._context.query_builder
            self._context.query_builder = query_builder

            # Push a barrier scope to isolate this definition's aliases from other
            # definitions' translations (prevents alias leakage between definitions)
            self._context.push_scope()
            self._context.scopes[-1].barrier = True

            try:
                # Reset demographics flag before translating
                self._context._needs_demographics = False

                # Translate the expression with query_builder active
                result = self.translate_expression(definition.expression, self._context)

                # Wrap in audit_breadcrumb to preserve definition name in the trace
                if self._context.audit_mode:
                    from ..translator.types import SQLAuditStruct
                    if isinstance(result, SQLAuditStruct):
                        escaped_name = definition.name.replace("'", "''")
                        result = SQLFunctionCall(
                            name="audit_breadcrumb",
                            args=[result, SQLLiteral(escaped_name)]
                        )

                # Capture whether this definition used demographics
                needs_demographics = getattr(self._context, '_needs_demographics', False)

                # Save tracked CTE references from query_builder for later use
                tracked_refs = {}
                if query_builder.has_references():
                    tracked_refs = dict(query_builder.cte_references)
            finally:
                # Pop barrier scope and restore previous builder
                self._context.pop_scope()
                self._context.query_builder = old_builder

            # CQL-18 HISTORIAN QA-001: a bare dynamic multi-valued FHIR
            # property definition (`define G: Patient.name.given`) lowers to
            # scalar fhirpath_text (first node only), so the define truncates
            # to one element and downstream list operators over the alias get
            # the wrong shape (distinct G -> one element, Count(G) -> 1,
            # except/intersect/= /includes via alias -> Binder errors).
            # CQL 1.5 Appendix B Property returns ALL elements of a 0..*
            # element, so store the list-valued projection and mark the
            # definition List-typed (matching static list-literal defines,
            # which every list operator already handles correctly).
            # EXCEPTION: FHIRCommon ext(url).value chains (fused FHIRPath
            # `extension.where(url='...').value`) are by-URL 0..1 scalars —
            # keeping them scalar fhirpath_text yields NULL on a non-
            # matching URL (CQL null semantics) instead of an empty list.
            #
            # FHIR4-111 item 5: the CHOICE tails (`.valueCode`, `.valueString`,
            # `.valueQuantity`, …) are the SAME 0..1 element of the same matched
            # extension, so they take the same classification. Filed as lists they made
            # every predicate silently FALSE — `extension.where(url = '…').valueCode = 'c1'`
            # compared a List<Any> with a String while `.value = '…'` (scalar) worked.
            #
            # FHIR4-91: a navigation over a SINGLE element (`X[i].id`,
            # `First(X).id`, `(singleton from X).id`) is the same scalar case —
            # the property translator marks it `scalar_navigation`, and the
            # heuristic must not rewrap it as a multi-valued property.
            _definition_is_dynamic_list = False
            if (
                isinstance(result, SQLFunctionCall)
                and result.name == "fhirpath_text"
                and len(result.args) == 2
                and not getattr(result, "scalar_navigation", False)
            ):
                _dyn_path = (
                    result.args[1].value
                    if isinstance(result.args[1], SQLLiteral)
                    else None
                )
                import re as _re_mod
                if not (
                    isinstance(_dyn_path, str)
                    and _re_mod.search(
                        r"extension\.where\(.+\)\.value(?:[A-Z][A-Za-z0-9]*)?$", _dyn_path
                    )
                ):
                    _definition_is_dynamic_list = True
            # CQL-18 EXPLORER QA-001: deep multi-valued navigation over a
            # retrieve define (`define CC: Obs.component.code.coding.code`)
            # lowers to a correlated scalar subquery that yields the whole
            # per-patient element list (marked by _resource_rows_navigation).
            _definition_is_navigation_list = bool(
                getattr(result, "stores_patient_list", False)
                # FHIR4-111 item 1: a define whose body is a BARE filtered navigation
                # (`define X: Patient.extension.where(url = '…')`) holds the matching
                # elements as ONE value per patient — the same stored-list shape as
                # `Patient.name.given`, not a row query.
                or getattr(result, "filtered_navigation_list", False)
            )
            _definition_stores_list_value = False

            # CQL-19 SKEPTIC QA-003: a list-union define
            # (`G1 union G2`, `Patient.name.given union Patient.name.prefix`)
            # stores ONE row per patient whose value column holds the union
            # result list. Without this, AST-only shape inference sees
            # property operands and wraps the define in the
            # PATIENT_MULTI_VALUE LIST() aggregate, nesting list-in-list.
            from ..parser.ast_nodes import (
                BinaryExpression as _DefBinExpr,
                DistinctExpression as _DefDistinctExpr,
                Identifier as _DefIdentifier3,
                ListExpression as _DefListExpr,
                Literal as _DefLiteral,
                MethodInvocation as _DefMethodInvocation,
                Property as _DefProperty,
                Retrieve as _DefRetrieve,
            )

            def _result_is_a_list_value() -> bool:
                """The lowered body is ONE list value per patient — not a row query.

                WP-31: the single test shared by every operator that lowers to
                the element list (element-list union, `intersect` / `except`,
                `distinct`). It used to be written out per site with two
                different row-type lists; the row-level set operations
                (``SQLUnion``, ``SQLExcept``, ``SQLIntersect``) are rows too,
                so one wider list serves all three sites.
                """
                return self._definition_result_is_list_returning(result) and not isinstance(
                    result, (SQLSelect, SQLSubquery, SQLUnion, SQLExcept, SQLIntersect)
                )

            # CQL-19 HISTORIAN QA-003: `X union null` / `X union (null as
            # List<T>)` is still an element-list union — the null operand
            # lowers to SQLNull / an all-NULL CASE and the union returns the
            # other element list (§20.29 null-as-empty). A null literal or
            # `as`-cast can never be a resource CTE, so allowing them keeps
            # the DQM resource-union guard intact while letting the stored-
            # list marking fire (otherwise the PATIENT_MULTI_VALUE wrap
            # LIST()-nests the per-patient list into [[...]]).
            def _is_element_list_union_operand(_o) -> bool:
                if isinstance(_o, (_DefProperty, _DefListExpr)):
                    return True
                if isinstance(_o, _DefBinExpr):
                    if getattr(_o, "operator", None) in ("union", "|"):
                        return True
                    if getattr(_o, "operator", None) == "as":
                        return True
                    return False
                if isinstance(_o, _DefLiteral) and _o.value is None:
                    return True
                # FHIR4-67: an ELEMENT-VALUED define (`define Ids: ([Condition]
                # C return C.id) X`, RowShape.PATIENT_MULTI_VALUE) holds a list
                # VALUE, so `Ids union { 'zz' }` stores ONE row whose value
                # column is the whole union list — the same physical shape as
                # the property / list-literal unions above. Resource defines
                # (`has_resource`) stay excluded (the DQM CMS130/133 guard);
                # in any case the result check below already rejects a row-level
                # SQL UNION, so this can never re-shape a resource union.
                if isinstance(_o, _DefIdentifier3):
                    _om = self._context.definition_meta.get(_o.name)
                    if _om is not None and not getattr(_om, "has_resource", False):
                        if (
                            getattr(_om, "stores_list_value", False)
                            or _om.shape == _ContextRowShape.PATIENT_MULTI_VALUE
                        ):
                            return True
                        # WP-49: a reference to a SCALAR define (a single-valued
                        # navigation, `define "Gen": Patient.gender`) is promoted to a
                        # one-element list by `union` (CQL 1.5.3 Appendix B, Union: list
                        # promotion), so the result is an element list exactly as when the
                        # navigation is spelled inline.
                        _ot = str(getattr(_om, "cql_type", "") or "")
                        return not (
                            _ot.startswith("List<")
                            or _ot.startswith("Interval<")
                            or _ot in ("", "Any")
                        )
                return False
            _uexpr = definition.expression
            if isinstance(_uexpr, _DefBinExpr):
                _u_operands = (_uexpr.left, _uexpr.right)
            else:
                _u_operands = ()
            if (
                isinstance(_uexpr, _DefBinExpr)
                and getattr(_uexpr, "operator", None) in ("union", "|")
                # Restrict to element-list unions: property paths and list
                # literals only. Identifier operands (resource defines) and
                # retrieves keep their existing shape — DQM measures union
                # resource CTEs through this operator and MUST NOT become
                # stored-list scalars (CMS130/133 regression).
                and all(
                    _is_element_list_union_operand(_o)
                    for _o in _u_operands
                )
                and not isinstance(_uexpr.left, _DefRetrieve)
                and not isinstance(_uexpr.right, _DefRetrieve)
                and _result_is_a_list_value()
            ):
                # Reuse the navigation-list path below: sets cql_type
                # List<Any>, stores_list_value, and shape PATIENT_SCALAR.
                _definition_is_navigation_list = True

            # FHIR4-67: `intersect` / `except` over LIST operands lower to the
            # list macros (CQL 1.5 Appendix B, List Operators:
            # `intersect(left List<T>, right List<T>) List<T>`, and the same
            # for `except`), whose result is ONE value per patient — the whole
            # element list. The define therefore stores a list, exactly like
            # the element-list union above. Without this marker the
            # PATIENT_MULTI_VALUE projection aggregates the single row with
            # LIST() and nests the result ([[...]]), so a set operation over
            # element defines surfaced a one-element list-of-list instead of
            # the elements.
            #
            # A ROW-level `intersect`/`except` (resource rows: two retrieves,
            # two resource defines) lowers to SQLIntersect/SQLExcept and is
            # excluded here — those keep RESOURCE_ROWS / element rows.
            if (
                isinstance(_uexpr, _DefBinExpr)
                and getattr(_uexpr, "operator", None) in ("intersect", "except")
                and _result_is_a_list_value()
            ):
                _definition_is_navigation_list = True

            # WP-31: `distinct` over a LIST operand lowers to the Distinct
            # mechanism over the element list — ONE value per patient, the
            # whole list, exactly like `intersect` / `except` above (the
            # function form `distinct X` and the method form `X.distinct()`).
            # Without this the define was filed as element rows and the
            # population projection wrapped the stored list a second time
            # (`[[...]]`), so `"D" contains 'o2'` was false and
            # `Count(distinct "D")` was 1, with no error. The element type is
            # applied below, after the type inference has run.
            _definition_is_distinct_list = _result_is_a_list_value() and (
                isinstance(_uexpr, _DefDistinctExpr)
                or (
                    isinstance(_uexpr, _DefMethodInvocation)
                    and (getattr(_uexpr, "method", "") or "").lower() == "distinct"
                )
            )
            # Iteration 7 QA-011: expand/collapse defines
            # (`define X: expand Interval[...] per day`,
            # `define C: collapse {...} per 2`) hold ONE row per patient
            # whose value column is the whole element list (JSON array
            # text for the UDF forms, a DuckDB list for the
            # generate_series/list_transform integer form). Without the
            # stored-list marker, Count(X) aggregates CTE rows (1) and
            # First(X) character-slices the JSON text (CQL 1.5 §10.x
            # stored-list consumer doctrine; CQL-18 HISTORIAN family).
            from ..parser.ast_nodes import FunctionRef as _DefFunctionRef
            from ..parser.ast_nodes import Query as _DefQuery
            from ..parser.ast_nodes import QuerySource as _DefQuerySource
            from ..parser.ast_nodes import Identifier as _DefIdentifier2
            if isinstance(_uexpr, _DefFunctionRef) and (
                _uexpr.name or ""
            ).lower() in ("expand", "collapse"):
                _definition_is_navigation_list = True
            # FHIR4-135: `define C: ToChars('aab')` is the same shape — ONE row
            # per patient whose value column IS the character list. Without the
            # marker the define was filed as rows and every consumer referenced
            # a CTE that does not exist (`Catalog Error: Table with name "C"
            # does not exist` for Count/First/=, while the literal-list
            # spelling answered 3 / 'a' / true).
            if isinstance(_uexpr, _DefFunctionRef) and (
                _uexpr.name or ""
            ).lower() == "tochars":
                _definition_is_navigation_list = True

            # Engine-backlog (QA-107 debt): a QUERY define over a list
            # source (`({1,2,3,4,5}) N where N > 3`) lowers to a multi-row
            # subquery; as a define value it MUST be one row holding the
            # element LIST. Without this, the value column is a multi-row
            # scalar subquery (runtime 'More than one row returned').
            # Aggregate queries return scalars; retrieves keep rows.
            _definition_is_query_list = False
            if isinstance(_uexpr, _DefQuery) and _uexpr.aggregate is None:
                _qs = _uexpr.source
                _srcs = [_qs] if isinstance(_qs, _DefQuerySource) else list(_qs)
                if len(_srcs) == 1:
                    _se = getattr(_srcs[0], "expression", None)
                    if isinstance(_se, _DefListExpr):
                        _definition_is_query_list = True
                    elif isinstance(_se, _DefIdentifier2):
                        _sm = self._context.definition_meta.get(_se.name)
                        if _sm is not None and getattr(_sm, "stores_list_value", False):
                            _definition_is_query_list = True

            # Populate DefinitionMeta for this definition
            #
            # WP-34: classify the body through `_classification_view`, which
            # unwraps a CONFORMING list cast of a define reference
            # (`("G" as List<String>)` over a `List<String>` define) to the
            # reference itself. The view is for these two calls ONLY — the cast
            # stays in `definition.expression`, so the emitted SQL and therefore
            # the VALUE are unchanged; what changes is that the cast spelling is
            # now typed like the identical bare spelling (`from "G" Y return Y`).
            _classification_ast = self._classification_view(definition.expression)
            shape = self._infer_row_shape(_classification_ast)
            cql_type = self._infer_cql_type(_classification_ast)

            # FHIR4-91: a definition that selects ONE element — `X[i]`, `First(X)`,
            # `Last(X)`, `(singleton from X)`, or a navigation over one of them — holds
            # ONE value per patient, typed by that element (CQL 1.5 §17.6 Indexer
            # returns `T`). `_infer_cql_type` cannot answer for these (an indexer body
            # is `Any`), and `Any` is read as a RESOURCE type below, so the define was
            # filed `has_resource=True`: every META-consulting consumer then treated the
            # alias as a rows source and measured a list (`Length(<alias of X[0]>)` = 1
            # while `Length(<inline>)` = 2). Type it here, from the element's own type.
            _single_element_type = self._single_element_cql_type(definition.expression)
            # FHIR4-104: distinguish selectors and navigation from predicates.
            # Both now carry nullable Boolean values (FHIR4-143), but selectors
            # need value-specific lowering and predicates carry audit evidence.
            from .expressions._utils import (
                _navigation_source_is_single_element as _is_single_elem_ast,
            )
            _is_value_shaped_define = (
                _single_element_type is not None
                or _is_single_elem_ast(_classification_ast)
            )
            if _single_element_type is not None:
                from ..translator.context import RowShape as _ScalarNavRowShape
                cql_type = _single_element_type
                shape = _ScalarNavRowShape.PATIENT_SCALAR
            elif _is_value_shaped_define and cql_type == "Boolean":
                from ..translator.context import RowShape as _SingleElemBoolShape
                # A single-element Boolean define holds ONE value per patient
                # whatever `_infer_row_shape` answered for the selector node.
                shape = _SingleElemBoolShape.PATIENT_SCALAR

            # FHIR4-75: a define whose body is a list cast to a list type —
            # `({} as List<String>)`, `(null as List<String>)` — IS a stored
            # list; the cast only names the element type. The body alone
            # inferred as Any, so the define was filed as a resource (value
            # column `resource`): `exists(X)` answered TRUE and `Count(X)`
            # answered 1 for an EMPTY list.
            from .expressions._utils import _typed_list_cast_is_null, _typed_list_cast_type
            _typed_list_element = _typed_list_cast_type(definition.expression)
            if _typed_list_element is not None:
                cql_type = f"List<{_typed_list_element}>"
                _definition_stores_list_value = True
                from ..translator.context import RowShape as _CastRowShape
                shape = _CastRowShape.PATIENT_SCALAR
                if _typed_list_cast_is_null(definition.expression):
                    # Keep the stored null list-typed, like any other stored list — and give the
                    # column the ELEMENT type the cast declared (FHIR4-99). It used to be
                    # VARCHAR[] for every T, so `"L"[0] + 1` for `(null as List<Integer>)` was
                    # `+(VARCHAR, INTEGER_LITERAL)` and binder-failed even though the META said
                    # List<Integer>. Element types transported as JSON text keep VARCHAR[].
                    from .expressions._utils import _list_element_sql_type
                    result = SQLCast(
                        expression=SQLNull(),
                        target_type=_list_element_sql_type(_typed_list_element),
                    )

            # CQL-19 EXPLORER QA-001: an alias define (`define B: A`) whose
            # target is a stored-list define is itself a stored-list define —
            # its CTE value column holds the same whole element list. Without
            # propagating the marker, depth-2 alias operands are not
            # recognized by union/list-operator stored-list detection and the
            # rows-shaped `(SELECT * FROM "B")` scan leaks into scalar context
            # (BinderException 'Subquery returns 2 columns').
            from ..parser.ast_nodes import (
                Identifier as _DefIdentifier,
                QualifiedIdentifier as _DefQualifiedIdentifier,
                Property as _DefProperty,
            )
            from .expressions._utils import (
                is_value_shaped_boolean_ref as _is_val_bool_ref,
                resolve_definition_ref_name as _resolve_ref_name,
            )
            _alias_meta = None
            _ref_name = None
            if isinstance(definition.expression, (_DefIdentifier, _DefQualifiedIdentifier, _DefProperty)):
                # FHIR4-104: `define A: S`, `define A: Lib.S` and `H.S` (parsed as a
                # Property over the library alias) are all direct references.
                # Only an exact metadata match counts — never strip a library
                # prefix, which could pick up a same-named local definition.
                _ref_name = _resolve_ref_name(definition.expression, self._context)
                if _ref_name is not None and _ref_name != definition.name:
                    _alias_meta = self._context.get_definition_meta(_ref_name)
            if _alias_meta is not None:
                if getattr(_alias_meta, "stores_list_value", False):
                    _definition_stores_list_value = True
                    if not str(cql_type).startswith("List<"):
                        _alias_cql_type = str(_alias_meta.cql_type)
                        cql_type = (
                            _alias_cql_type
                            if _alias_cql_type.startswith("List<")
                            else "List<Any>"
                        )
                    from .context import RowShape as _AliasRowShape
                    shape = _AliasRowShape.PATIENT_SCALAR
                if (
                    getattr(_alias_meta, "projects_value", False)
                    and not _definition_stores_list_value
                ):
                    # FHIR4-104: an alias IS the value it names (CQL 1.5.3 §4), so
                    # it keeps the value-bearing encoding of its target.
                    _is_value_shaped_define = True
                    cql_type = _alias_meta.cql_type
                    from .context import RowShape as _AliasValShape
                    shape = _AliasValShape.PATIENT_SCALAR
            elif (
                _ref_name is not None
                and _ref_name != definition.name
                and _is_val_bool_ref(self._context, _ref_name)
            ):
                # Forward-referenced alias of a value-bearing Boolean define
                # (`define FwdAlias: SingOverlaps` declared before `SingOverlaps`).
                _is_value_shaped_define = True
                cql_type = "Boolean"
                from .context import RowShape as _FwdAliasValShape
                shape = _FwdAliasValShape.PATIENT_SCALAR
            # FHIR4-89: the schema already knows the element type of a
            # navigation path; DISCARDING it here is what forced every
            # consumer that asks "is this a List<String>?" to fall back to
            # its untyped path. `_infer_cql_type` cannot answer for a FHIR
            # navigation body (type_map.infer_cql_type_compat returns `Any`),
            # so both stored-list sites below used to hardcode `List<Any>` —
            # `define Given: Patient.name.given` was filed as
            # `List<Any>` and `Given[0]` answered the first CHARACTER of the
            # first name. `argument_types.argument_type` already steps the
            # FHIR schema (`get_element_type` + `is_multi_valued_element`,
            # the same helper ARGUMENT typing uses), so consult THAT instead
            # of adding a second typing layer. None means "not a navigation
            # body, or not statically multi-valued" and keeps `List<Any>`.
            _navigation_element_type = self._navigation_list_element_type(
                definition.expression
            )

            # WP-31: a `distinct` define stores the element list in ONE row —
            # the same physical shape as the navigation-list path — keeping the
            # element type the inference gave (`distinct "Ids"` stays
            # `List<String>`); a body the inference leaves untyped takes the
            # element type of its own source when the schema knows it.
            if _definition_is_distinct_list and not (
                _definition_is_dynamic_list or _definition_is_query_list
            ):
                if not str(cql_type).startswith("List<"):
                    _distinct_element = self._navigation_list_element_type(_uexpr.source)
                    cql_type = f"List<{_distinct_element}>" if _distinct_element else "List<Any>"
                _definition_stores_list_value = True
                from ..translator.context import RowShape as _DistinctRowShape
                shape = _DistinctRowShape.PATIENT_SCALAR

            if _definition_is_dynamic_list or _definition_is_query_list:
                if _definition_is_query_list and not _definition_is_dynamic_list:
                    from .expressions._utils import _coerce_query_rows_to_list
                    result = _coerce_query_rows_to_list(result)
                from .expressions._utils import _promote_fhirpath_text_list
                from ..translator.context import RowShape as _RowShape
                # WP-49: a SINGLE-VALUED navigation (`Patient.gender`) reaches this
                # branch too, although it holds a scalar in CQL (the path is 0..1 in the
                # FHIR schema). It keeps its scalar extraction (no list promotion, not a
                # stored list) and is typed with the element's CQL type, so it answers
                # exactly like the inline spelling at every operand position and a define
                # built on it (`if P.active then "Gen" else 'none'`) is not `Any` — which
                # the materialisation reads as a RESOURCE type.
                _scalar_nav_type = (
                    None
                    if (_definition_is_query_list or _navigation_element_type)
                    else self._navigation_scalar_cql_type(definition.expression)
                )
                if _scalar_nav_type is not None:
                    cql_type = _scalar_nav_type
                    shape = _RowShape.PATIENT_SCALAR
                    if _scalar_nav_type == "Boolean":
                        # FHIR4-104: a single-valued navigation leaf NAMES one
                        # value (WP-49/WP-24 route into the Boolean encoding).
                        _is_value_shaped_define = True
                else:
                    result = _promote_fhirpath_text_list(result)
                    cql_type = (
                        f"List<{_navigation_element_type}>"
                        if _navigation_element_type
                        else "List<Any>"
                    )
                    _definition_stores_list_value = True
                # The CTE stores ONE row per patient whose value column holds
                # the full element list — the same physical shape as a static
                # list-literal define. Marking it PATIENT_SCALAR is what makes
                # downstream consumers (distinct/contains/in/includes/=/~/
                # except/intersect/IndexOf/Count over the alias) recognize the
                # reference as a single list value instead of element rows
                # (CQL 1.5 Appendix B §10.x list-operator semantics).
                shape = _RowShape.PATIENT_SCALAR
            elif _definition_is_navigation_list:
                # Same stored-list physical shape as above: the subquery is
                # already list-valued (COALESCE(flatten(LIST(...))), [])), so
                # only the metadata needs to change. Wrapping happens in the
                # PATIENT_SCALAR path, which keeps the `_pt` correlation that
                # the PATIENT_MULTI_VALUE wrap would destroy.
                from ..translator.context import RowShape as _RowShape
                if _navigation_element_type:
                    cql_type = f"List<{_navigation_element_type}>"
                elif not (str(cql_type).startswith("List<") and cql_type != "List<Any>"):
                    cql_type = "List<Any>"
                _definition_stores_list_value = True
                shape = _RowShape.PATIENT_SCALAR
            elif (
                isinstance(result, SQLFunctionCall)
                and result.name == "fhirpath_bool"
                and len(result.args) == 2
                and not getattr(result, "scalar_navigation", False)
                and self._navigation_scalar_cql_type(definition.expression) == "Boolean"
            ):
                # FHIR4-104: a single-valued FHIR boolean navigation leaf
                # (`define A: Patient.active`) already emits `fhirpath_bool`
                # (skipping the `fhirpath_text` dynamic-list heuristic above);
                # classify it identically to every other WP-49 scalar leaf.
                from ..translator.context import RowShape as _RowShape
                cql_type = "Boolean"
                shape = _RowShape.PATIENT_SCALAR
                _is_value_shaped_define = True
            # has_resource should reflect whether the CTE OUTPUT has a resource column,
            # not whether the expression REFERENCES a resource column.
            # Only RESOURCE_ROWS shape produces CTEs with resource columns.
            # PATIENT_SCALAR produces CTEs with only patient_id (and optionally value).
            from ..translator.context import RowShape
            if shape == RowShape.UNKNOWN and cql_type == "Boolean":
                shape = RowShape.PATIENT_SCALAR
                _is_value_shaped_define = True
            if shape == RowShape.UNKNOWN:
                _logger.debug(
                    "Could not determine row shape for definition '%s' — "
                    "defaulting to non-resource",
                    definition.name,
                )
            has_resource = shape == RowShape.RESOURCE_ROWS

            # For PATIENT_SCALAR definitions that store a FHIR resource
            # (not a primitive type), use "resource" as the value column
            # so that property access (alias.resource) works correctly.
            # "Any" is treated as a resource type since the expression translator
            # always generates .resource references and unknown types are typically
            # FHIR resources (from First/Last/singleton of retrieve queries).
            _CQL_PRIMITIVE_TYPES = frozenset({
                "Boolean", "Integer", "Decimal", "String", "DateTime", "Date",
                "Time", "Quantity", "Code", "Concept", "Ratio", "Tuple",
                "Interval", "Period", "ValueSet", "CodeSystem", "Vocabulary",
            })
            value_column = "resource" if has_resource else "value"
            if shape in (RowShape.PATIENT_SCALAR, RowShape.UNKNOWN) and cql_type not in _CQL_PRIMITIVE_TYPES:
                if not cql_type.startswith(("List<", "Interval<", "Choice<")):
                    # `Choice<...>` (WP-24) is a scalar whose element type is a choice,
                    # not a resource.
                    value_column = "resource"
                    has_resource = True

            # Keep the selector/navigation lowering flag based on the final type.
            # Predicate Boolean defines also project a nullable value.
            _definition_projects_value = bool(_is_value_shaped_define and cql_type == "Boolean")
            if (
                _definition_projects_value
                and isinstance(result, SQLFunctionCall)
                and result.name == "fhirpath_text"
                and len(result.args) == 2
            ):
                result = SQLFunctionCall(name="fhirpath_bool", args=list(result.args))

            meta = DefinitionMeta(
                name=definition.name,
                shape=shape,
                cql_type=cql_type,
                has_resource=has_resource,
                value_column=value_column,
                tracked_refs=tracked_refs,
                uses_demographics=needs_demographics,
                projects_value=_definition_projects_value,
                stores_list_value=(
                    _definition_stores_list_value
                    or isinstance(result, SQLArray)
                    # CQL-18 EXPLORER QA-004: a PATIENT_SCALAR define whose
                    # value column holds a list-returning expression over
                    # other stored lists (`define A2: distinct A_Lit`) stores
                    # ONE row per patient with the whole element list — the
                    # physical shape is identical to a static list define,
                    # so the marker must be set for First/Last/Count/IndexOf
                    # consumers (CQL 1.5 App B §10.8 First).
                    or (
                        shape == RowShape.PATIENT_SCALAR
                        and cql_type.startswith("List<")
                        and self._definition_result_is_list_returning(result)
                    )
                ),
            )
            # Propagate SQL result type hint (e.g., "Quantity") from translated expression
            if hasattr(result, 'result_type') and result.result_type:
                meta.sql_result_type = result.result_type
            # Detect Quantity fields in Tuple return clauses so downstream
            # property accesses on this definition can be identified as Quantity.
            meta.quantity_fields = self._detect_quantity_fields(definition.expression)
            # QA-D9H-001: record referenced definition names from the CQL AST
            # (see DefinitionMeta.referenced_definitions).
            try:
                from ..parser.ast_nodes import Identifier as _AstIdentifier
                _refs: set = set()
                # QA-D9E-001 (v0.0.26 D9 EXPLORER): query-source aliases are
                # Identifier nodes too — a define named like a query alias
                # would otherwise be recorded as "referenced" and its
                # evidence filters/sources merged into THIS definition
                # (wrong attribution). Collect bound alias names first and
                # exclude them; over-exclusion only degrades evidence
                # conservatively.
                _bound_aliases: set = set()

                def _collect_aliases(node):
                    for cls_name in ("QuerySource", "AliasedQuerySource"):
                        if type(node).__name__ == cls_name:
                            alias = getattr(node, "alias", None)
                            if alias:
                                _bound_aliases.add(alias)
                    for f in getattr(node, "__dataclass_fields__", {}):
                        child = getattr(node, f, None)
                        if isinstance(child, (list, tuple)):
                            for c in child:
                                if c is not None:
                                    _collect_aliases(c)
                        elif child is not None:
                            _collect_aliases(child)

                def _walk_ast(node):
                    if isinstance(node, _AstIdentifier):
                        _refs.add(node.name)
                    for f in getattr(node, "__dataclass_fields__", {}):
                        child = getattr(node, f, None)
                        if isinstance(child, (list, tuple)):
                            for c in child:
                                if c is not None:
                                    _walk_ast(c)
                        elif child is not None:
                            _walk_ast(child)

                _collect_aliases(definition.expression)
                _walk_ast(definition.expression)
                meta.referenced_definitions = sorted(
                    r for r in _refs
                    if r in self._context.definition_meta
                    and r not in _bound_aliases
                )
            except Exception as exc:  # noqa: BLE001 — metadata is best-effort
                _logger.warning(
                    "referenced_definitions metadata could not be collected for "
                    "definition %r (%s: %s); count-attribution evidence for it "
                    "will be empty",
                    definition.name, type(exc).__name__, exc,
                )
                meta.referenced_definitions = []
            self._context.definition_meta[definition.name] = meta

            # In audit mode, preserve the _audit_target from First/Last so that
            # downstream comparisons referencing this CTE can populate `target`.
            # QA-D9H-001 (v0.0.26 D9 HISTORIAN): when the define's own SQL can
            # SYNTHESIZE a target twin (QA-021 count-unnest shape, Case 1/2
            # resource selects) but carries no explicit _audit_target, store
            # the synthesized twin — otherwise a population criterion
            # referencing the define BY ALIAS (`"NumCount" >= 1`) sees only
            # `(SELECT sub.value FROM "NumCount")`, whose FROM CTE is the
            # scalar count itself, and evidence loses resource attribution
            # entirely (target=null) even though the identical inline count
            # comparison names the winning resources.
            if self._context.audit_mode:
                stored_target = getattr(result, "_audit_target", None)
                if stored_target is None:
                    from .expressions._operators import _extract_audit_target
                    try:
                        stored_target = _extract_audit_target(result, self._context)
                    except Exception:  # noqa: BLE001 — synthesis is best-effort
                        stored_target = None
                if stored_target is not None:
                    meta.audit_target_expr = stored_target

            # Build final SQL with any accumulated CTEs
            if self._context.get_ctes():
                cte_sql = self._build_sql({definition.name: result})
                # CORE-014: the base SQLExpression dataclass has no sql /
                # sql_type / nullable / cte_refs fields — the previous
                # SQLExpression(sql=..., ...) construction raised TypeError
                # on every call. Return the fully-assembled SQL text as a
                # SQLRaw node (an SQLExpression subclass) so the method still
                # honors its "complete SQL with accumulated CTEs" contract.
                # Pipeline consumers (retrieve-optimizer phase 1) never reach
                # this branch — context CTEs are empty during phase-1
                # translation.
                raw = SQLRaw(raw_sql=cte_sql)
                raw.result_type = getattr(result, "result_type", None)
                return raw

            return result
        finally:
            # Clean up cycle detection state
            self._context._resolving_definitions.discard(def_name)
            self._context._current_definition = None
            # Restore original context
            self._context.set_context_type(original_context)

    def translate_expression(
        self, expr: Expression, context: SQLTranslationContext
    ) -> SQLExpression:
        """
        Translate a CQL expression to SQL.

        This is the main dispatch method for expression translation.
        It delegates to specialized handlers based on expression type.

        Args:
            expr: The expression to translate.
            context: The translation context.

        Returns:
            SQLExpression containing the translated SQL.

        Raises:
            TranslationError: If the expression type is not supported.
        """
        # Import here to avoid circular imports
        from ..translator.expressions import ExpressionTranslator

        expr_translator = ExpressionTranslator(context)
        return expr_translator.translate(expr)

    def _check_definition_cycles(self, library: Library) -> None:
        """Reject a definition or function cycle and report the dependency path.

        An edge is an ``Identifier`` that names a definition/parameter of this library,
        or a local ``FunctionRef`` / ``MethodInvocation`` that invokes a ``define function``
        of this library. Query aliases and function parameters shadow definitions of the
        same name inside their scope, so bound identifiers are not edges. Legal same-name
        same-arity overload delegation (when multiple overloads share ``(name, arity)``,
        e.g. ``QICoreCommon.references``) is not treated as a self-cycle (WP-59).
        """
        from dataclasses import fields, is_dataclass
        from ..parser.ast_nodes import (
            FunctionRef,
            Identifier,
            LetClause,
            MethodInvocation,
            Query,
            QuerySource,
            Retrieve,
        )

        definitions = [
            stmt
            for stmt in library.statements
            if isinstance(stmt, Definition) and not isinstance(stmt, FunctionDefinition)
        ]
        functions = [
            stmt for stmt in library.statements if isinstance(stmt, FunctionDefinition)
        ]
        include_aliases = {
            (inc.alias or inc.path.rsplit(".", 1)[-1])
            for inc in (getattr(library, "includes", None) or [])
            if getattr(inc, "alias", None) or getattr(inc, "path", None)
        }
        def_by_name = {stmt.name for stmt in definitions}
        # QA-D08-003 (v0.0.29): a parameter DEFAULT is an expression that is inlined at
        # every reference to the parameter, so a cycle closed through one is a real cycle
        # (`parameter P Integer default "A"` + `define "A": P + 1` emitted a CTE that
        # referenced itself and DuckDB answered `Circular reference to CTE "A"`). Parameter
        # names are graph nodes; a parameter with no default has no outgoing edge.
        parameter_defaults = {
            param.name: param.default
            for param in (getattr(library, "parameters", None) or [])
            if getattr(param, "name", None)
        }
        def_by_name |= set(parameter_defaults)

        func_overload_count: Dict[tuple, int] = {}
        func_display_name: Dict[tuple, str] = {}
        # WP-61 item 9: a function NODE is one overload, not the (name, arity) pair.
        # `F(Integer) -> G(Integer) -> F(String)` is legal cross-overload delegation;
        # keyed by (name, arity) both F overloads were one node and it read as a cycle.
        # Overloads that share (name, arity) get a distinct node each, in declaration
        # order; a call is routed to one of them by the call-site overload resolver.
        func_node_key: Dict[int, tuple] = {}
        func_group_members: Dict[tuple, list] = {}
        for fn in functions:
            base = ("func", fn.name.lower(), len(fn.parameters or []))
            func_overload_count[base] = func_overload_count.get(base, 0) + 1
            func_display_name.setdefault(base, fn.name)
            func_group_members.setdefault(base, []).append(fn)
        for base, members in func_group_members.items():
            for index, fn in enumerate(members):
                func_node_key[id(fn)] = base if len(members) == 1 else base + (index,)

        def _aliases(query: Query) -> set:
            sources = query.source if isinstance(query.source, list) else [query.source]
            names = {src.alias for src in sources if isinstance(src, QuerySource) and src.alias}
            for let in getattr(query, "let_clauses", None) or []:
                if isinstance(let, LetClause) and let.alias:
                    names.add(let.alias)
            for clause in list(getattr(query, "with_clauses", None) or []) + list(
                getattr(query, "relationships", None) or []
            ):
                if getattr(clause, "alias", None):
                    names.add(clause.alias)
            # QA-D08-002 (v0.0.29): the aggregate clause's ACCUMULATOR is a lexical
            # binding too — CQL 1.5.3 §Queries nests it inside the library's scope, so
            # `aggregate Result starting 0: Result + X` reads the accumulator, never a
            # define named `Result`. Without it the graph fabricated an edge from the
            # fold to that define and REJECTED the spec-valid
            # `define "Result": "S"` + `define "S": (…) X aggregate Result …`.
            aggregate = getattr(query, "aggregate", None)
            aggregate_name = getattr(aggregate, "identifier", None) if aggregate else None
            if aggregate_name:
                names.add(aggregate_name)
            return names

        def _references(node: object, src_node: tuple, bound: frozenset, out: list) -> None:
            if isinstance(node, Identifier):
                if node.name in def_by_name and node.name not in bound:
                    out.append(("def", node.name))
                return
            if isinstance(node, Retrieve):
                # `[Condition: "Diabetes"]`: the terminology operand names a value set or
                # code, never a definition, even when a definition has the same name.
                return
            def _call_targets(name: str, args: tuple, fluent: bool) -> list:
                """The function NODES a call may reach (WP-61 item 9).

                One overload, or a family that shares (name, arity): the call-site
                resolver names the overload when the argument types decide; when
                they do not, the call may reach any overload of the family — except
                from inside that same family, which is the legal same-name,
                same-arity delegation of WP-59 and is not a self-cycle.
                """
                base = ("func", name.lower(), len(args) + (1 if fluent else 0))
                if base not in func_overload_count:
                    return []
                members = func_group_members[base]
                same_family = len(src_node) >= 3 and src_node[:3] == base
                if len(members) == 1:
                    # A single overload calling itself IS recursion.
                    return [func_node_key[id(members[0])]]
                # `choose_call_overload` answers None for every legitimate miss;
                # an exception here is a translator defect and must surface, not
                # read as "no overload decided" (which hid bugs in the resolver).
                from ..translator.overload_call import choose_call_overload

                resolved = choose_call_overload(self._context, name, list(args), fluent=fluent)
                if resolved is not None:
                    body = getattr(resolved.function, "expression", None)
                    for fn in members:
                        if fn.expression is body:
                            return [func_node_key[id(fn)]]
                if same_family:
                    return []
                return [func_node_key[id(fn)] for fn in members]

            if isinstance(node, FunctionRef):
                if "." not in node.name:
                    out.extend(_call_targets(node.name, tuple(node.arguments or []), False))
                for arg in (node.arguments or []):
                    _references(arg, src_node, bound, out)
                return
            if isinstance(node, MethodInvocation):
                is_include_call = (
                    isinstance(node.source, Identifier)
                    and node.source.name in include_aliases
                    and node.source.name not in bound
                    and node.source.name not in def_by_name
                )
                if not is_include_call:
                    out.extend(_call_targets(node.method, tuple(node.arguments or []), True))
                _references(node.source, src_node, bound, out)
                for arg in (node.arguments or []):
                    _references(arg, src_node, bound, out)
                return
            if isinstance(node, Query):
                bound = bound | _aliases(node)
            if isinstance(node, (list, tuple)):
                for item in node:
                    _references(item, src_node, bound, out)
                return
            if not is_dataclass(node):
                return
            for field in fields(node):
                _references(getattr(node, field.name), src_node, bound, out)

        graph: Dict[tuple, list] = {}
        display_label: Dict[tuple, str] = {}
        for stmt in definitions:
            node_key = ("def", stmt.name)
            display_label[node_key] = stmt.name
            refs: list = []
            _references(stmt.expression, node_key, frozenset(), refs)
            graph[node_key] = refs
        for name, default_expr in parameter_defaults.items():
            node_key = ("def", name)
            display_label.setdefault(node_key, name)
            refs = []
            if default_expr is not None:
                _references(default_expr, node_key, frozenset(), refs)
            graph.setdefault(node_key, []).extend(refs)
        for fn in functions:
            node_key = func_node_key[id(fn)]
            display_label.setdefault(node_key, func_display_name[node_key[:3]])
            param_names = frozenset(
                p.name for p in (fn.parameters or []) if getattr(p, "name", None)
            )
            refs = []
            if getattr(fn, "expression", None) is not None:
                _references(fn.expression, node_key, param_names, refs)
            graph.setdefault(node_key, []).extend(refs)
        for name in def_by_name:
            node_key = ("def", name)
            display_label.setdefault(node_key, name)
            graph.setdefault(node_key, [])
        for fn in functions:
            graph.setdefault(func_node_key[id(fn)], [])

        state: Dict[tuple, int] = {}  # 1 = on the current path, 2 = done
        path: list = []

        def _visit(node_key: tuple) -> None:
            if state.get(node_key) == 1:
                cycle = path[path.index(node_key):] + [node_key]
                raise TranslationError(
                    "Circular definition reference detected: "
                    + " → ".join(f'"{display_label[n]}"' for n in cycle)
                )
            if state.get(node_key) == 2:
                return
            state[node_key] = 1
            path.append(node_key)
            for ref in graph[node_key]:
                _visit(ref)
            path.pop()
            state[node_key] = 2

        for node_key in graph:
            _visit(node_key)

    def _scan_for_promoted_definitions(self, library: Library) -> None:
        """
        Scan the library to identify definitions eligible for global CTE promotion.
        
        This builds a reference graph to find definitions used in multiple contexts.
        """
        # 1. Initialize reference counts
        ref_counts = {name: 0 for name in self._context._definition_names}
        
        # 2. Walk the AST of every definition
        for stmt in library.statements:
            if isinstance(stmt, Definition) and not isinstance(stmt, FunctionDefinition):
                # Count references to other definitions
                self._collect_ref_counts(stmt.expression, ref_counts)
        
        # 3. Store in context
        self._context.definition_ref_counts = ref_counts
        
        # 4. Identify promoted definitions
        for name, count in ref_counts.items():
            if count >= 1:
                self._context.promoted_definitions.add(name)
        
        if self._context.promoted_definitions:
            _logger.info("Promoting %d definitions to global CTEs for deduplication",
                         len(self._context.promoted_definitions))

    def _collect_ref_counts(self, node: Any, ref_counts: Dict[str, int]) -> None:
        """Recursively walk the AST and count definition references."""
        from ..parser.ast_nodes import Identifier
        
        if node is None:
            return
            
        if isinstance(node, Identifier):
            # Only count if it's not a retrieve identifier (e.g. [Condition])
            if not getattr(node, 'retrieve', None) and node.name in ref_counts:
                ref_counts[node.name] += 1
            return
            
        # Recursive traversal through dataclass fields
        if hasattr(node, '__dataclass_fields__'):
            for field_name in node.__dataclass_fields__:
                val = getattr(node, field_name)
                if isinstance(val, list):
                    for item in val:
                        self._collect_ref_counts(item, ref_counts)
                else:
                    self._collect_ref_counts(val, ref_counts)

    # -----------------------------------------------------------------
    # Function-body CTE promotion pre-scan (Phase 1 + Phase 2)
    # -----------------------------------------------------------------

    def _walk_ast(self, node: Any, visitor: Callable[[Any], None]) -> None:
        """Recursively walk the AST and call visitor on every node.

        Unlike _collect_ref_counts which only counts Identifier references,
        this is a general-purpose walker that visits every node in the tree
        so the visitor can inspect any node type (MethodInvocation, FunctionRef, etc.).
        """
        if node is None:
            return

        visitor(node)

        if hasattr(node, '__dataclass_fields__'):
            for field_name in node.__dataclass_fields__:
                val = getattr(node, field_name)
                if isinstance(val, list):
                    for item in val:
                        self._walk_ast(item, visitor)
                else:
                    self._walk_ast(val, visitor)

    def _scan_for_promoted_functions(self, library: Library) -> None:
        """Scan for functions called N+ times with params from same source CTE.

        Detects fluent-style method calls (source_alias.methodName(...)) and
        positional function calls where an argument is the source alias.
        Stores results in context.function_ref_counts.
        """
        func_calls: Dict[Tuple[str, str], int] = {}
        self._compute_profile_collisions(library)

        for stmt in library.statements:
            if not isinstance(stmt, Definition):
                continue
            expr = stmt.expression
            if expr is None:
                continue
            # Union-shaped defines (e.g. CMS2's "Follow Up Intervention..." arms:
            # (retrieve-query union retrieve-query union ...)) are BinaryExpression
            # trees, not a top-level Query — the pre-scan previously skipped the
            # ENTIRE define, leaving ~4,000 inlined fluent-period copies invisible
            # to promotion. Collect every nested Query node and scan each with the
            # same alias->source logic.
            queries: List[Any]
            if isinstance(expr, Query):
                queries = [expr]
            else:
                queries = []
                self._walk_ast(expr, lambda n: queries.append(n) if isinstance(n, Query) else None)
            for q in queries:
                self._scan_query_for_promotion(q, func_calls)

        self._context.function_ref_counts = func_calls

    def _scan_query_for_promotion(self, expr: Query, func_calls: Dict[Tuple[str, str], int]) -> None:
        """Count alias-bound function calls inside one Query node."""
        alias_to_source_def: Dict[str, str] = {}
        sources = expr.source if isinstance(expr.source, list) else [expr.source]

        for src in sources:
            if not isinstance(src, QuerySource):
                continue
            source_key = self._promotion_source_key(src.expression)
            if source_key:
                alias_to_source_def[src.alias] = source_key
                # Explosive-rule eligibility: phase-2 may append a
                # distinguishing profile suffix to this retrieve's CTE name
                # (registry/model driven). Skip sources whose FINAL CTE name
                # is not predictable at pre-scan time:
                # - collision-predicted suffixes (two profiles over the base
                #   type anywhere in the library or its includes), and
                # - PLAIN (unqualified) retrieve types under a profiled
                #   using-model (CMS156 `using USQualityCore`: phase-2 binds
                #   model profiles to plain [MedicationRequest] retrieves
                #   context-dependently and suffixes their CTE names).
                # Dotted, model-qualified types (CMS2
                # `USQualityCore.MedicationRequest`) resolve deterministically
                # in the pre-scan and are eligible.
                if self._source_gets_profile_suffix(src.expression):
                    self._context._promotion_suffixed_sources.add(source_key)

        # Track relationship aliases backed by CQL definitions. Repeated
        # function calls in with/without such-that clauses are a major
        # CMS1218 SQL growth source and were previously invisible here.
        for with_clause in getattr(expr, "with_clauses", []) or []:
            wc_expr = getattr(with_clause, "expression", None)
            wc_alias = getattr(with_clause, "alias", None)
            source_key = self._promotion_source_key(wc_expr)
            if wc_alias and source_key:
                alias_to_source_def[wc_alias] = source_key

        if not alias_to_source_def:
            return

        def _visitor(node: Any) -> None:
            if isinstance(node, MethodInvocation):
                # Case 1: receiver is a tracked source alias (alias.method())
                if isinstance(node.source, Identifier) and node.source.name in alias_to_source_def:
                    key = (node.method, alias_to_source_def[node.source.name])
                    func_calls[key] = func_calls.get(key, 0) + 1
                # Case 2: any argument is a tracked source alias (func(..., alias, ...))
                for arg in node.arguments:
                    if isinstance(arg, Identifier) and arg.name in alias_to_source_def:
                        key = (node.method, alias_to_source_def[arg.name])
                        func_calls[key] = func_calls.get(key, 0) + 1
            if isinstance(node, FunctionRef):
                # Non-fluent function call: FunctionName(alias, ...)
                for arg in node.arguments:
                    if isinstance(arg, Identifier) and arg.name in alias_to_source_def:
                        key = (node.name, alias_to_source_def[arg.name])
                        func_calls[key] = func_calls.get(key, 0) + 1

        self._walk_ast(expr, _visitor)

    def _source_gets_profile_suffix(self, expr: Any) -> bool:
        """True when the retrieve's final CTE name is not predictable pre-scan.

        Discriminator (CMS2 vs CMS156): a MODEL-QUALIFIED retrieve whose
        model binds a profile to its type (`[USQualityCore.MedicationRequest]`
        -> us-quality-core-medicationrequest) gets a distinguishing profile
        suffix on its emitted CTE name — the pre-scan key then never matches
        and the promotion's consumers miscorrelate (CMS156: 2/59 patients
        flipped). A plain retrieve under a model that does not profile the
        type (`using QICore` + `[MedicationRequest: VS]`) emits the
        unsuffixed name the pre-scan computed (CMS2) and is eligible.
        Collision-based suffixes (two profile URLs over one base type
        anywhere in the library or its includes) are excluded the same way.
        """
        if not isinstance(expr, Retrieve):
            return False
        resource_type = getattr(expr, "type", None)
        if not resource_type:
            return False
        registry = self._context.profile_registry
        model = getattr(expr, "model", None)
        if model and "." not in resource_type:
            resolved = registry.resolve_qualified_profile(model, resource_type)
            if resolved is not None and resolved[1]:
                return True
        resolved = registry.resolve_named_profile(resource_type)
        if resolved is not None and resolved[1]:
            base, url = resolved
            if len(self._profile_urls_by_type.get(base, set())) >= 2:
                return True
        return False

    def _resolve_retrieve_base_type(self, resource_type: str) -> Optional[str]:
        registry = self._context.profile_registry
        if "." in resource_type:
            qualifier, _, local_name = resource_type.partition(".")
            resolved = registry.resolve_qualified_profile(qualifier, local_name)
        else:
            resolved = registry.resolve_named_profile(resource_type)
        if resolved is not None:
            return resolved[0]
        return resource_type

    def _compute_profile_collisions(self, library: Library) -> None:
        """Map base resource type -> distinct profile URLs across the library.

        Drives the collision-based suffix prediction in
        _source_gets_profile_suffix. Plain (unprofiled) retrieves contribute
        no URL, so a library mixing profiled and plain retrieves of one type
        counts only the profiled ones.
        """
        urls_by_type: Dict[str, Set[str]] = {}
        retrieve_type = None
        from ..parser.ast_nodes import Retrieve as _ScanRetrieve
        # Walk BOTH the main library and every included library's statements:
        # the colliding profile often comes from a retrieve inside an
        # included function body (CMS156: us-core-medicationrequest from an
        # included library vs us-quality-core-medicationrequest from the
        # main measure — phase-2 suffixes BOTH CTE names).
        all_statements = list(library.statements)
        for lib_info in getattr(self._context, "includes", {}).values():
            lib_ast = getattr(lib_info, "library_ast", None)
            if lib_ast is not None:
                all_statements.extend(getattr(lib_ast, "statements", []) or [])
        for stmt in all_statements:
            expr = getattr(stmt, "expression", None)
            if expr is None:
                continue

            def _visit(node: Any) -> None:
                if isinstance(node, _ScanRetrieve):
                    rt = getattr(node, "type", None)
                    if not rt:
                        return
                    base = self._resolve_retrieve_base_type(rt)
                    registry = self._context.profile_registry
                    if "." in rt:
                        q, _, ln = rt.partition(".")
                        resolved = registry.resolve_qualified_profile(q, ln)
                    else:
                        resolved = registry.resolve_named_profile(rt)
                    url = resolved[1] if resolved else None
                    if url:
                        urls_by_type.setdefault(base, set()).add(url)

            self._walk_ast(expr, _visit)
        self._profile_urls_by_type = urls_by_type

    def _promotion_source_key(self, expr: Any) -> Optional[str]:
        """Return the CTE key for a query alias eligible for function promotion."""
        if isinstance(expr, Identifier):
            if expr.name in self._context._definition_names:
                return expr.name
            return None
        if isinstance(expr, Property) and isinstance(expr.source, Identifier):
            prefixed_name = f"{expr.source.name}.{expr.path}"
            if prefixed_name in self._context._included_definition_names:
                return prefixed_name
            if prefixed_name in self._context.definition_meta:
                return prefixed_name
        if isinstance(expr, Retrieve):
            result = self._retrieve_promotion_source(expr)
            return result[0] if result else None
        return None

    def _retrieve_promotion_source(self, node: Retrieve) -> Optional[Tuple[str, str]]:
        """Resolve a Retrieve AST node to its retrieve CTE name and resource type."""
        from ..translator.cte_builder import build_retrieve_cte
        from ..translator.expressions._query import (
            resolve_additional_retrieve_filter,
            resolve_retrieve_terminology,
        )

        resource_type = getattr(node, "type", None)
        if not resource_type:
            return None

        profile_url = None
        registry = self._context.profile_registry
        resolved = registry.resolve_named_profile(resource_type)
        if resolved is not None:
            resource_type, profile_url = resolved

        terminology = getattr(node, "terminology", None)
        valueset, code_property, equivalent_terminology = resolve_retrieve_terminology(
            terminology, self._context, resource_type=resource_type
        )

        if equivalent_terminology and valueset:
            # '~' marker distinguishes the equivalence CTE from the
            # exact-match retrieve on the same terminology (stripped in
            # build_retrieve_cte).
            valueset = f"~{valueset}"

        # CQL 2.0 multi-filter retrieves (FHIR-31397): encode the
        # additional filters onto the valueset key EXACTLY like the
        # retrieve translation (_query.py) does, so build_retrieve_cte
        # derives the same filtered CTE name — without this the
        # promotion pre-scan keys the function against the UNFILTERED
        # CTE and the promotion falls back to inline expansion
        # (AMUX-152 #7).
        for mf in getattr(node, "additional_filters", None) or []:
            from ..translator.cte_builder import encode_retrieve_filter

            kind, target = resolve_additional_retrieve_filter(
                mf, self._context, resource_type=resource_type
            )
            valueset = (valueset or "") + encode_retrieve_filter(
                mf.property, kind, target
            )

        cte_name, _cte_ast, _columns = build_retrieve_cte(
            resource_type=resource_type,
            valueset=valueset,
            properties=set(),
            context=self._context,
            profile_url=profile_url,
            code_property=code_property,
        )
        return cte_name, resource_type

    def _build_function_call_graph(self, library: Library) -> None:
        """Build an adjacency list of which functions each function/definition calls.

        Walks FunctionDefinition bodies and Definition bodies to find
        MethodInvocation and FunctionRef nodes, resolving them against the
        function registry.
        """
        call_graph: Dict[str, Set[str]] = {}

        # Collect all known function names for resolution
        known_funcs: Set[str] = set()
        for stmt in library.statements:
            if isinstance(stmt, FunctionDefinition):
                known_funcs.add(stmt.name)
        # Also include functions from included libraries
        for lib_info in self._context.includes.values():
            known_funcs.update(lib_info.functions.keys())

        def _extract_calls(node: Any, caller: str) -> None:
            """Walk a node and record function calls made by caller."""
            def _visitor(n: Any) -> None:
                callee = None
                if isinstance(n, MethodInvocation):
                    callee = n.method
                elif isinstance(n, FunctionRef):
                    callee = n.name
                if callee and callee in known_funcs:
                    if caller not in call_graph:
                        call_graph[caller] = set()
                    call_graph[caller].add(callee)
            self._walk_ast(node, _visitor)

        # Walk FunctionDefinition bodies
        for stmt in library.statements:
            if isinstance(stmt, FunctionDefinition) and stmt.expression is not None:
                _extract_calls(stmt.expression, stmt.name)

        # Walk first-level included library function bodies as well. Main measure
        # definitions often call included fluent functions whose own bodies call
        # other expensive helpers; without these edges, transitive promotion misses
        # nested helpers such as PCMaternal.lastTimeOfDelivery.
        for lib_info in self._context.includes.values():
            lib_ast = getattr(lib_info, "library_ast", None)
            if lib_ast is None:
                continue
            for stmt in getattr(lib_ast, "statements", []) or []:
                if isinstance(stmt, FunctionDefinition) and stmt.expression is not None:
                    _extract_calls(stmt.expression, stmt.name)

        # Walk Definition bodies
        for stmt in library.statements:
            if isinstance(stmt, Definition) and not isinstance(stmt, FunctionDefinition):
                if stmt.expression is not None:
                    _extract_calls(stmt.expression, stmt.name)

        self._context.function_call_graph = call_graph

    def _propagate_transitive_counts(self) -> None:
        """Propagate direct function call counts through the call graph.

        For each (func_name, source_cte) -> count in function_ref_counts,
        follow the call graph edges from func_name via BFS and add the count
        to every transitively reachable function.
        """
        transitive: Dict[Tuple[str, str], int] = dict(self._context.function_ref_counts)

        for (func_name, source_cte), count in self._context.function_ref_counts.items():
            visited: Set[str] = set()
            queue = [func_name]
            while queue:
                current = queue.pop(0)
                if current in visited:
                    continue
                visited.add(current)
                callees = self._context.function_call_graph.get(current, set())
                for callee in callees:
                    key = (callee, source_cte)
                    transitive[key] = transitive.get(key, 0) + count
                    queue.append(callee)

        self._context.function_transitive_counts = transitive

    def _log_function_promotion_report(self) -> None:
        """Log a diagnostic report of direct and transitive function call counts."""
        direct = self._context.function_ref_counts
        transitive = self._context.function_transitive_counts

        if not direct and not transitive:
            return

        # Gather all keys
        all_keys = set(direct.keys()) | set(transitive.keys())
        # Sort by transitive count descending
        sorted_keys = sorted(all_keys, key=lambda k: transitive.get(k, 0), reverse=True)

        _logger.info("Function promotion pre-scan report (%d unique calls):", len(sorted_keys))
        for (func_name, source_cte) in sorted_keys:
            d = direct.get((func_name, source_cte), 0)
            t = transitive.get((func_name, source_cte), 0)
            _logger.info("  %-55s  source=%-40s  direct=%d  transitive=%d",
                         func_name, source_cte, d, t)

    _FUNCTION_CTE_PROMOTION_THRESHOLD = 3
    _FUNCTION_CTE_SECONDARY_THRESHOLD = 2
    _FUNCTION_CTE_PROMOTION_DENYLIST = {
        # `lastEstimatedGestationalAge` is deliberately NOT denylisted: leaving it
        # inline re-expands `lastTimeOfDelivery`'s entire body at every use site.
        # CMS0334's gestational-age CTE then carries ~1,670 copies of one
        # TimeOfDelivery extraction and costs 624 s of the measure's 640 s. The
        # let-clause promotion bugs that motivated the denylist (per-occurrence
        # let CTE naming) are fixed, so promotion is re-enabled and validated
        # against the CMS0334 fixture.
        # "lastEstimatedGestationalAge",
        # Location/ICU helpers depend on nested collection/singleton semantics
        # that are not preserved by row-keyed scalar function CTE lookups.
        "GetLocation",
        "getLocation",
        "firstInpatientIntensiveCareUnit",
    }

    def _select_promoted_functions(self) -> None:
        """Select functions meeting the transitive count threshold for CTE promotion."""
        explosive = self._explosive_function_closure()
        for key, count in self._context.function_transitive_counts.items():
            if key[0] in self._FUNCTION_CTE_PROMOTION_DENYLIST:
                continue
            if (
                count >= self._FUNCTION_CTE_PROMOTION_THRESHOLD
                or (
                    count >= self._FUNCTION_CTE_SECONDARY_THRESHOLD
                    and self._is_expensive_scalar_function(key[0])
                )
                or (
                    count >= 1
                    and key[0] in explosive
                    and not self._is_collection_valued_function(key[0])
                    and key[1] not in self._context._promotion_suffixed_sources
                )
            ):
                self._context.promoted_functions[key] = count
        _logger.info("Selected %d functions for CTE promotion (threshold=%d)",
                     len(self._context.promoted_functions), self._FUNCTION_CTE_PROMOTION_THRESHOLD)

    def _is_collection_valued_function(self, func_name: str) -> bool:
        """True when the function operates on a LIST, not a single source row.

        The explosive-body promotion rule must not promote list-level fluent
        functions (CMS156 moreThanOneOrder: takes List<MedicationRequest> and
        self-joins it) — the promotion machinery is row-keyed scalar (lookup
        by _row_key = row id), so a list-level function promoted as per-row
        silently changes semantics (Numerator 1/3 flips on 2/59 patients).
        Same discriminator as _function_body_is_likely_collection, resolved
        from the inliner registry by (possibly qualified) name.
        """
        inliner = self._context.function_inliner
        if not inliner:
            return False
        for fkey, candidate in inliner._functions.items():
            if fkey == func_name or fkey.endswith(f".{func_name}"):
                if len(candidate.parameters) != 1 or candidate.body is None:
                    return False
                return self._function_body_is_likely_collection(candidate)
        return False


    _EXPLOSIVE_CASE_BRANCHES = 20

    def _explosive_function_closure(self) -> Set[str]:
        """Functions worth promoting at count >= 1 (expansive-code bodies).

        A function whose body contains a wide code-equivalence CASE (>= 20
        branches — the CumulativeMedicationDuration ``ToDaily`` shape with
        ~45 ``frequency ~ "X"`` arms) expands to ~50 coding_matches calls per
        inline site, and interval-bound arithmetic re-evaluates it ~10x —
        CMS2's "Follow Up Intervention" CTEs carried ~4,000 such calls because
        the union-shaped define was invisible to the promotion pre-scan and
        each (function, source) count was 1, below every threshold.

        The trigger is STRUCTURAL (case width), not library-name-pinned.
        Callers of an explosive function inherit the signal through the call
        graph (medicationRequestPeriod -> ToDaily), so a single call site of
        the wrapper still promotes and collapses the whole expansion.
        """
        call_graph = self._context.function_call_graph
        # callee -> callers (reverse edges) for upward propagation
        callers_of: Dict[str, Set[str]] = {}
        for caller, callees in call_graph.items():
            for callee in callees:
                callers_of.setdefault(callee, set()).add(caller)

        explosive: Set[str] = set()
        inliner = self._context.function_inliner
        if inliner:
            for key, func_def in inliner._functions.items():
                name = key.rsplit(".", 1)[-1] if "." in key else key
                body = getattr(func_def, "body", None)
                if body is not None and self._body_has_wide_case(body):
                    explosive.add(name)
                    explosive.add(key)

        # Upward closure: any function whose body (transitively) calls an
        # explosive function is itself expansion-explosive.
        frontier = list(explosive)
        while frontier:
            current = frontier.pop()
            for caller in callers_of.get(current, ()):  # plain names in graph
                if caller not in explosive:
                    explosive.add(caller)
                    frontier.append(caller)
        return explosive

    @classmethod
    def _body_has_wide_case(cls, node: Any) -> bool:
        """True if the AST contains a CaseExpression with many branches."""
        stack = [node]
        while stack:
            current = stack.pop()
            if current is None:
                continue
            if type(current).__name__ == "CaseExpression":
                items = getattr(current, "case_items", None) or []
                if len(items) >= cls._EXPLOSIVE_CASE_BRANCHES:
                    return True
            if isinstance(current, (list, tuple)):
                stack.extend(current)
                continue
            if not hasattr(current, "__dataclass_fields__"):
                continue
            for field_name in current.__dataclass_fields__:
                stack.append(getattr(current, field_name, None))
        return False

    def _is_expensive_scalar_function(self, func_name: str) -> bool:
        """Return true for single-argument fluent functions worth promoting at count 2."""
        inliner = self._context.function_inliner
        if not inliner:
            return False
        func_def = None
        for key, candidate in inliner._functions.items():
            if key == func_name or key.endswith(f".{func_name}"):
                func_def = candidate
                break
        if func_def is None or len(func_def.parameters) != 1 or func_def.body is None:
            return False
        # Count-2 promotion is deliberately narrow: the current performance
        # regression is caused by PCMaternal's scalar fluent helpers. Other
        # libraries have collection and unit-sensitive helpers where promoting
        # at lower counts can erase type context.
        if func_def.library_name != "PCMaternal":
            return False
        if self._function_body_is_likely_collection(func_def):
            return False
        return self._function_body_has_expensive_construct(func_def.body)

    @staticmethod
    def _function_body_is_likely_collection(func_def: Any) -> bool:
        """Avoid promoting collection-returning fluent helpers as scalar lookups."""
        body = getattr(func_def, "body", None)
        if not isinstance(body, Query):
            return False
        param_name = func_def.parameters[0][0] if func_def.parameters else None
        sources = body.source if isinstance(body.source, list) else [body.source]
        if len(sources) != 1:
            return True
        source = sources[0]
        if not isinstance(source, QuerySource):
            return True
        return not (
            isinstance(source.expression, Identifier)
            and source.expression.name == param_name
        )

    @staticmethod
    def _function_body_has_expensive_construct(node: Any) -> bool:
        stack = [node]
        while stack:
            current = stack.pop()
            if current is None:
                continue
            type_name = type(current).__name__
            if type_name in {
                "Retrieve",
                "Query",
                "FirstExpression",
                "LastExpression",
                "ExistsExpression",
                "SingletonFromExpression",
            }:
                return True
            if isinstance(current, (FunctionRef, MethodInvocation)):
                return True
            if isinstance(current, (list, tuple)):
                stack.extend(current)
                continue
            if not hasattr(current, "__dataclass_fields__"):
                continue
            for field_name in current.__dataclass_fields__:
                stack.append(getattr(current, field_name, None))
        return False

    # -----------------------------------------------------------------
    # Function-body CTE generation (Phase 3)
    # -----------------------------------------------------------------

    def _build_all_function_promotion_ctes(self, library: Library) -> None:
        """Build a CTE for each promoted (func_name, source_cte) pair."""
        def _call_depth(func_name: str, seen: Set[str] | None = None) -> int:
            if seen is None:
                seen = set()
            if func_name in seen:
                return 0
            seen.add(func_name)
            callees = self._context.function_call_graph.get(func_name, set())
            if not callees:
                return 0
            return 1 + max(_call_depth(callee, set(seen)) for callee in callees)

        ordered_keys = sorted(
            self._context.promoted_functions.keys(),
            key=lambda item: _call_depth(item[0]),
        )
        for (func_name, source_cte_name) in ordered_keys:
            self._build_function_promotion_cte(func_name, source_cte_name, library)

    def _build_function_promotion_cte(self, func_name: str, source_cte_name: str,
                                       library: Library) -> None:
        """Build a pre-computed CTE for one function + source pair.

        The CTE computes the function result for every row of the source CTE
        at once, so call sites can use lightweight correlated subquery lookups.
        """
        from ..translator.expressions import ExpressionTranslator

        inliner = self._context.function_inliner
        if not inliner:
            return

        # 1. Find the FunctionDef in the inliner's registry
        func_def = None
        for k, fd in inliner._functions.items():
            if k == func_name or k.endswith(f".{func_name}"):
                func_def = fd
                break
        if func_def is None or func_def.body is None:
            _logger.debug("Function %s not found in inliner registry, skipping", func_name)
            return

        # 2. Verify single-parameter (fluent) function
        if len(func_def.parameters) != 1:
            _logger.debug("Function %s has %d params, need 1 for promotion, skipping",
                          func_name, len(func_def.parameters))
            return

        # 3. Substitute parameter with synthetic alias
        param_name = func_def.parameters[0][0]
        synthetic_alias = "_fns"
        param_map = {param_name: Identifier(name=synthetic_alias)}
        substituted = inliner._substitute_parameters_cql(func_def.body, param_map)
        expanded = inliner._inline_nested_calls_cql(substituted, func_def.library_name)
        source_resource_type = self._get_source_definition_resource_type(
            library,
            source_cte_name,
        )
        fn_cte_name = self._generate_function_cte_name(func_name, source_cte_name)
        if not source_resource_type:
            source_meta = self._context.definition_meta.get(source_cte_name)
            if not (source_meta and source_meta.has_resource):
                _logger.debug(
                    "Skipping function promotion CTE %s: source %s is not resource-backed",
                    fn_cte_name,
                    source_cte_name,
                )
                return

        # 4. Set up isolated translation scope
        saved_scope_stack = list(self._context.scopes)
        saved_scope_level = self._context.current_scope_level
        saved_resource_alias = self._context.resource_alias
        saved_resource_type = self._context.resource_type
        saved_current_def = self._context._current_definition
        saved_alias_resource_types = dict(self._context._alias_resource_types)
        saved_building_function_promotion = getattr(
            self._context,
            "_building_function_promotion_cte",
            False,
        )

        try:
            # Push barrier scope — isolate from caller context
            self._context.push_scope()
            self._context.scopes[-1].barrier = True
            self._context._building_function_promotion_cte = True

            # Register synthetic alias pointing to source CTE
            self._context.add_alias(
                synthetic_alias,
                table_alias=synthetic_alias,
                cte_name=source_cte_name,
            )
            self._context.resource_alias = synthetic_alias
            self._context._alias_resource_types[synthetic_alias] = source_resource_type or ""
            self._context._current_definition = fn_cte_name

            # 5. Translate expanded body to SQL
            expr_translator = ExpressionTranslator(self._context)
            result_sql = expr_translator.translate(expanded)

            # 5.5 Rewrite outer-scope references (_pt -> _fns)
            from ..translator.expressions import ExpressionTranslator as _ET
            _et_temp = _ET(self._context)
            fixed_result, _resolved = _et_temp._rewrite_outer_aliases(result_sql, synthetic_alias)
            if fixed_result is not None:
                result_sql = fixed_result

        finally:
            # 6. Restore all state
            self._context.scopes.clear()
            self._context.scopes.extend(saved_scope_stack)
            self._context.current_scope_level = saved_scope_level
            self._context.resource_alias = saved_resource_alias
            self._context.resource_type = saved_resource_type
            self._context._current_definition = saved_current_def
            self._context._alias_resource_types = saved_alias_resource_types
            self._context._building_function_promotion_cte = saved_building_function_promotion

        # 7. Build CTE SELECT body
        # Use fhirpath_text(resource, 'id') as _row_key to avoid comparing large JSON blobs
        cte_body = SQLSelect(
            columns=[
                SQLQualifiedIdentifier(parts=[synthetic_alias, "patient_id"]),
                SQLAlias(
                    expr=SQLFunctionCall(
                        name="fhirpath_text",
                        args=[
                            SQLQualifiedIdentifier(parts=[synthetic_alias, "resource"]),
                            SQLLiteral(value="id"),
                        ],
                    ),
                    alias="_row_key",
                ),
                SQLAlias(expr=result_sql, alias="value"),
                SQLAlias(
                    expr=SQLCast(
                        expression=SQLQualifiedIdentifier(parts=[synthetic_alias, "resource"]),
                        target_type="VARCHAR",
                    ),
                    alias="_resource_key",
                ),
            ],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=source_cte_name, quoted=True),
                alias=synthetic_alias,
            ),
        )

        # 7.4 Resource-type-aware retrieve safety check.
        # When a function body contains retrieves for resources of a DIFFERENT
        # type than the source CTE (e.g., Encounter source but Location retrieve),
        # promoting to a pre-computed CTE breaks per-row correlation and produces
        # incorrect results (cf. CMS996/CMS1244 GetLocation).
        #
        # We check BOTH levels:
        # a) CQL-level Retrieve nodes (from explicit retrieves in the function body)
        # b) SQL-level RetrievePlaceholder nodes (from retrieves hidden in non-inlined
        #    function calls like getLocation which are resolved during translation)
        #
        # Only block promotion when retrieves are for a DIFFERENT type. Same-type
        # retrieves are safe — their placeholders resolve during Phase 3 and the
        # emission ordering fix ensures correct CTE placement.
        _source_type = source_resource_type
        _unsafe_types = set()
        if _source_type:
            # CQL-level check: explicit Retrieve nodes in expanded body
            from ..parser.ast_nodes import Retrieve as CQLRetrieve
            _cql_types = self._find_cql_retrieve_types(expanded, CQLRetrieve)
            _unsafe_types |= _cql_types - {_source_type}
            # SQL-level check: RetrievePlaceholder nodes (catches non-inlined calls)
            from ..translator.placeholder import find_all_placeholders
            _sql_ph_types = {p.resource_type for p in find_all_placeholders(result_sql)}
            _unsafe_types |= _sql_ph_types - {_source_type}
        if _unsafe_types and not self._sql_references_alias(result_sql, synthetic_alias):
            _logger.info(
                "Skipping function promotion CTE %s: body retrieves "
                "different resource types %s (source type: %s)",
                fn_cte_name, _unsafe_types, _source_type)
            self._context._let_variable_ctes.pop(fn_cte_name, None)
            return

        # 8. Store in context
        key = (func_name, source_cte_name)
        if key not in self._context._function_promotion_ctes:
            self._context._function_promotion_ctes[key] = {}
        let_ctes = self._context._let_variable_ctes.pop(fn_cte_name, {})
        for let_cte_name, let_cte_body in let_ctes.items():
            self._context._function_promotion_ctes[key][let_cte_name] = let_cte_body
        self._context._function_promotion_ctes[key][fn_cte_name] = cte_body
        self._context._promoted_cte_keys.add(key)
        _logger.info("Built function promotion CTE: %s for (%s, %s)",
                      fn_cte_name, func_name, source_cte_name)

    @staticmethod
    def _sql_references_alias(node: Any, alias: str) -> bool:
        """Return True when a SQL AST subtree references a table alias."""
        alias_lower = alias.lower()
        stack = [node]
        seen: Set[int] = set()
        while stack:
            current = stack.pop()
            if current is None:
                continue
            current_id = id(current)
            if current_id in seen:
                continue
            seen.add(current_id)
            if isinstance(current, SQLQualifiedIdentifier):
                if current.parts and current.parts[0].lower() == alias_lower:
                    return True
                continue
            if isinstance(current, (list, tuple)):
                stack.extend(current)
                continue
            if not hasattr(current, "__dataclass_fields__"):
                continue
            for field_name in current.__dataclass_fields__:
                stack.append(getattr(current, field_name, None))
        return False

    def _compute_function_cte_dependencies(self) -> None:
        """Compute direct definition dependencies for each function promotion CTE.

        After Phase 3 resolves placeholders, the CTE bodies may reference
        definition CTEs. Instead of removing those CTEs, record their
        dependencies so the emission loop can place them after all the
        definitions they reference.

        Dependencies are direct (shallow) references only — not transitive.
        The topological ordering of the main emission loop handles transitivity.
        """
        import re
        _all_def_names = self._context._definition_names or set()
        keys_to_remove = []
        for (func_name, source_cte_name), cte_dict in self._context._function_promotion_ctes.items():
            combined_refs = set()
            for fn_cte_name, cte_body in cte_dict.items():
                try:
                    sql_str = cte_body.to_sql()
                except Exception:
                    sql_str = None
                    combined_refs |= self._find_definition_references(cte_body, _all_def_names)
                if sql_str is not None:
                    # Both FROM and JOIN references impose an ordering
                    # constraint on the CTE chain — a JOIN-only dependency
                    # produced out-of-order CTEs and a Catalog Error.
                    from_refs = set(
                        re.findall(r'(?:FROM|JOIN)\s+"([^"]+)"', sql_str, re.IGNORECASE)
                    )
                    combined_refs |= (from_refs & _all_def_names)
            other_defs = combined_refs - {source_cte_name}
            if other_defs:
                self._context._function_cte_deps[(func_name, source_cte_name)] = other_defs
                _logger.info("Function CTE deps for (%s, %s): %s",
                             func_name, source_cte_name, other_defs)
        # Remove any CTEs whose dependencies include names not in _definition_names
        # (unresolvable forward references). This shouldn't happen in practice but
        # is a safe fallback — the CTE would reference a non-existent CTE.
        _all_def_names_set = self._context._definition_names or set()
        for key, deps in list(self._context._function_cte_deps.items()):
            unresolvable = deps - _all_def_names_set
            if unresolvable:
                _logger.warning(
                    "Removing function promotion CTE %s: unresolvable dependencies: %s",
                    key, unresolvable)
                keys_to_remove.append(key)
        for key in keys_to_remove:
            self._context._promoted_cte_keys.discard(key)
            self._context._function_promotion_ctes.pop(key, None)
            self._context._function_cte_deps.pop(key, None)

    def _find_definition_references(self, ast_node, definition_names: set) -> set:
        """Find all definition CTE names referenced in a SQL AST subtree.

        Scans for SQLIdentifier nodes whose name matches a definition name,
        indicating a CTE reference in the generated SQL.
        """
        if ast_node is None or not hasattr(ast_node, '__dataclass_fields__'):
            return set()
        from ..translator.types import SQLFragment
        refs = set()
        stack = [ast_node]
        while stack:
            n = stack.pop()
            if n is None or not hasattr(n, '__dataclass_fields__'):
                continue
            for f in n.__dataclass_fields__:
                v = getattr(n, f, None)
                if v is None:
                    continue
                if isinstance(v, SQLIdentifier) and v.name in definition_names:
                    refs.add(v.name)
                elif isinstance(v, SQLFragment):
                    # SQLFragment wraps raw SQL — definition references may be
                    # embedded as FROM "definition_name" patterns.  Scan the
                    # sql attribute (a dataclass field, not arbitrary text).
                    for dn in definition_names:
                        if f'FROM "{dn}"' in v.sql:
                            refs.add(dn)
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, SQLIdentifier) and item.name in definition_names:
                            refs.add(item.name)
                        elif isinstance(item, SQLFragment):
                            for dn in definition_names:
                                if f'FROM "{dn}"' in item.sql:
                                    refs.add(dn)
                        elif item is not None and hasattr(item, '__dataclass_fields__'):
                            stack.append(item)
                elif hasattr(v, '__dataclass_fields__'):
                    stack.append(v)
        return refs

    def _find_cql_definition_refs(self, cql_node, definition_names: set,
                                    exclude_names: set = None) -> set:
        """Find CQL definition names referenced in a CQL AST subtree.

        Scans for Identifier and FunctionRef nodes whose name matches
        a definition name, excluding parameter names and the synthetic alias.
        """
        if exclude_names is None:
            exclude_names = set()
        if cql_node is None:
            return set()
        refs = set()
        stack = [cql_node]
        while stack:
            n = stack.pop()
            if n is None or not hasattr(n, '__dataclass_fields__'):
                continue
            for f in n.__dataclass_fields__:
                v = getattr(n, f, None)
                if v is None:
                    continue
                if f in ('library_name',):
                    continue
                if isinstance(v, Identifier):
                    if v.name in definition_names and v.name not in exclude_names:
                        refs.add(v.name)
                elif isinstance(v, FunctionRef):
                    # FunctionRef.name may be qualified: "Library.func"
                    bare = v.name.rsplit(".", 1)[-1] if "." in v.name else v.name
                    if bare in definition_names and bare not in exclude_names:
                        refs.add(bare)
                elif isinstance(v, list):
                    for item in v:
                        if isinstance(item, Identifier):
                            if item.name in definition_names and item.name not in exclude_names:
                                refs.add(item.name)
                        elif isinstance(item, FunctionRef):
                            bare = item.name.rsplit(".", 1)[-1] if "." in item.name else item.name
                            if bare in definition_names and bare not in exclude_names:
                                refs.add(bare)
                        elif item is not None and hasattr(item, '__dataclass_fields__'):
                            stack.append(item)
                elif hasattr(v, '__dataclass_fields__'):
                    stack.append(v)
        return refs

    def _find_cql_retrieve_types(self, cql_node, retrieve_cls) -> set:
        """Find all resource types retrieved in a CQL AST subtree.

        Walks the CQL AST looking for Retrieve nodes and returns a set of
        their resource type strings (e.g., {"Encounter"}, {"Location"}).
        """
        if cql_node is None:
            return set()
        types = set()
        stack = [cql_node]
        while stack:
            n = stack.pop()
            if n is None or not hasattr(n, '__dataclass_fields__'):
                continue
            if isinstance(n, retrieve_cls):
                types.add(n.type)
            for f in n.__dataclass_fields__:
                if f in ('library_name',):
                    continue
                v = getattr(n, f, None)
                if v is None:
                    continue
                if isinstance(v, list):
                    for item in v:
                        if item is not None and hasattr(item, '__dataclass_fields__'):
                            stack.append(item)
                elif hasattr(v, '__dataclass_fields__'):
                    stack.append(v)
        return types

    def _get_source_definition_resource_type(self, library: Library, def_name: str) -> Optional[str]:
        """Get the primary FHIR resource type for a CQL definition.

        Infer the row resource type from the definition's result shape. This
        intentionally follows query sources and return aliases instead of
        scanning for any retrieve in the body; relationship retrieves in a
        ``with`` clause do not determine the row type.
        """
        from ..parser.ast_nodes import (
            BinaryExpression,
            Definition as CQLDefinition,
            FirstExpression,
            Identifier as CQLIdentifier,
            LastExpression,
            Query as CQLQuery,
            QuerySource as CQLQuerySource,
            Retrieve as CQLRetrieve,
            ReturnClause,
        )

        retrieve_source = self._retrieve_source_type_from_cte_name(def_name)
        if retrieve_source:
            return retrieve_source

        meta = self._context.definition_meta.get(def_name)
        if meta and meta.has_resource:
            cql_type = meta.cql_type or ""
            candidate = cql_type
            if candidate.startswith("List<") and candidate.endswith(">"):
                candidate = candidate[5:-1]
            candidate = candidate.rsplit(".", 1)[-1]
            if self._context.fhir_schema and candidate in self._context.fhir_schema.resources:
                return candidate

        definitions = {
            stmt.name: stmt
            for stmt in library.statements
            if isinstance(stmt, CQLDefinition)
        }

        def infer_expr(expr, visited: Set[str]) -> Optional[str]:
            if expr is None:
                return None

            if isinstance(expr, CQLRetrieve):
                return expr.type

            if isinstance(expr, CQLIdentifier):
                name = expr.name
                if name in visited:
                    return None
                if name in definitions:
                    return infer_expr(definitions[name].expression, visited | {name})
                if self._context.fhir_schema and name in self._context.fhir_schema.resources:
                    return name
                return None

            if isinstance(expr, CQLQuerySource):
                return infer_expr(expr.expression, visited)

            if isinstance(expr, (FirstExpression, LastExpression)):
                return infer_expr(expr.source, visited)

            if isinstance(expr, CQLQuery):
                sources = expr.source if isinstance(expr.source, list) else [expr.source]
                alias_types: Dict[str, Optional[str]] = {}
                for source in sources:
                    if isinstance(source, CQLQuerySource):
                        alias_types[source.alias] = infer_expr(source.expression, visited)

                if isinstance(expr.return_clause, ReturnClause):
                    ret = expr.return_clause.expression
                    if isinstance(ret, CQLIdentifier) and ret.name in alias_types:
                        return alias_types[ret.name]
                    inferred_return = infer_expr(ret, visited)
                    if inferred_return:
                        return inferred_return

                if sources:
                    first_source = sources[0]
                    if isinstance(first_source, CQLQuerySource):
                        return alias_types.get(first_source.alias)
                    return infer_expr(first_source, visited)
                return None

            if isinstance(expr, BinaryExpression) and expr.operator.lower() in {"union", "intersect", "except"}:
                left_type = infer_expr(expr.left, visited)
                right_type = infer_expr(expr.right, visited)
                if left_type and right_type and left_type == right_type:
                    return left_type
                return None

            return None

        if def_name not in definitions:
            return None
        return infer_expr(definitions[def_name].expression, {def_name})

    def _retrieve_source_type_from_cte_name(self, cte_name: str) -> Optional[str]:
        """Infer resource type from retrieve CTE names such as ``Observation: X``."""
        if not cte_name:
            return None
        resource_type = cte_name.split(":", 1)[0].split("(", 1)[0].strip()
        if self._context.fhir_schema and resource_type in self._context.fhir_schema.resources:
            return resource_type
        return None

    def _register_model_definitions(self, library: Library) -> None:
        """Register CQL 2.0 model-definition statements (trial-use) into the
        translation context.

        ``define type`` declarations register as named tuple-shaped class
        types (element name -> CQL type string) consultable by the type
        operators (``is``/``as``), parameter/operand typing, and property
        access. ``define context X of type T with key {...}`` registers the
        context for a following ``context X`` statement. ``define
        implicit|explicit conversion`` declarations are recorded for
        conversion-site consultation.

        Deferrals (documented in the chunk report): choice-type element
        composition, FHIR-base-type inheritance with resource shapes, and
        automatic implicit-conversion insertion are not implemented —
        registration covers the tuple-shaped use cases the spec's own
        examples exercise.
        """
        from .parser_shims import type_specifier_to_cql_string

        for stmt in getattr(library, "statements", []) or []:
            stmt_type = type(stmt).__name__
            if stmt_type == "TypeDefinition":
                self._context.declared_types[stmt.name] = {
                    "elements": [
                        (el.name, type_specifier_to_cql_string(el.type_specifier))
                        for el in stmt.elements
                    ],
                    "base": (
                        getattr(stmt.base_type, "name", None)
                        if stmt.base_type is not None else None
                    ),
                    "label": stmt.label,
                    "identifier": stmt.identifier,
                    "retrievable": stmt.retrievable,
                    "primary_code_path": stmt.primary_code_path,
                    "relationships": [
                        {
                            "context": rel.context,
                            "key_elements": list(rel.key_elements),
                        }
                        for rel in stmt.context_relationships
                    ],
                    "access_level": stmt.access_level,
                }
            elif stmt_type == "ContextInfoDefinition":
                self._context.declared_contexts[stmt.name] = {
                    "context_type": (
                        getattr(stmt.context_type, "name", None)
                        if stmt.context_type is not None else None
                    ),
                    "key_elements": list(stmt.key_elements),
                }
            elif stmt_type == "ConversionDefinition":
                self._context.declared_conversions.append({
                    "implicit": stmt.implicit_,
                    "from": type_specifier_to_cql_string(stmt.from_type),
                    "to": type_specifier_to_cql_string(stmt.to_type),
                    "function": stmt.function_name,
                    "access_level": stmt.access_level,
                })

    def _has_patient_only_retrieves(self, library: Library) -> bool:
        """Check whether shared retrieve scans may be restricted to the cohort."""
        default_context = library.context.name if library.context else None
        if any(
            isinstance(stmt, Definition)
            and (stmt.context or default_context) != CQL_PATIENT_CONTEXT
            for stmt in library.statements
        ):
            # An unfiltered definition can consume a Patient define across patients.
            return False

        safe = True

        def visit(node):
            nonlocal safe
            if isinstance(node, Retrieve) and (
                node.navigation_path is not None or default_context != CQL_PATIENT_CONTEXT
            ):
                safe = False

        self._walk_ast(library, visit)
        return safe

    def _setup_context(self, library: Library) -> None:
        """
        Initialize translation context from library declarations.

        Args:
            library: The parsed CQL library.
        """
        self._patient_only_retrieves = self._has_patient_only_retrieves(library)
        # STRICT PROFILE MODE: every context this translator creates (main
        # library and included libraries) inherits the flag; the retrieve
        # builder reads it to decide whether a profile-qualified retrieve
        # requires the canonical in `meta.profile`.
        self._context.strict_profiles = getattr(self, "_strict_profiles", True)

        # CQL specification version (successor/predecessor Decimal step):
        # every context this translator creates inherits the policy so
        # included libraries translate with the same semantics.
        self._context.cql_version = getattr(self, "_cql_version", DEFAULT_CQL_VERSION)
        # The evaluation request is translation-wide: an included library's
        # Now/Today/TimeOfDay denote the same instant as the includer's.
        from fhir4ds.evaluation import current_evaluation_request

        self._context.evaluation_request = getattr(
            self, "_evaluation_request", None
        ) or current_evaluation_request()

        # FHIR4-116: the data models THIS library declares, by local name (`using X`
        # declares X; `using a.b.X called Z` declares Z). A model-qualified retrieve
        # is resolved against its model only, and a model the library does not
        # declare is a translation error (CQL 1.5.3 Developer's Guide 3.2).
        self._context.declared_models = frozenset(
            using.alias or using.model.rsplit(".", 1)[-1] for using in library.using
        )

        # CQL 2.0 model definitions (trial-use, chunk CQL20-E): register
        # `define type` / `define context ... of type ...` /
        # `define implicit|explicit conversion` declarations into the
        # context so retrieves/properties/type-operators can consult them.
        self._register_model_definitions(library)

        # CQL 2.0 #DefaultComparisonPrecision (FHIR-41326): resolve this
        # library's effective default from its own directive plus what the
        # includer propagated. Precision-less temporal comparisons in this
        # library lower at this precision (CQL20-D).
        from .directives import (
            parse_comparison_precision_directive,
            resolve_effective_comparison_precision,
        )

        own_directive = parse_comparison_precision_directive(
            getattr(library, "directives", None) or []
        )
        effective_prec, own_clause = resolve_effective_comparison_precision(
            own_directive, self._inherited_comparison_precision
        )
        self._context.default_comparison_precision = effective_prec
        # (prec, clause) the includes of THIS library receive: its own
        # declaration when present (one-level clause semantics), else the
        # inherited pair only if the parent's clause explicitly reached
        # this library — which resolve_* already folded; propagate (prec,
        # own_clause).
        self._own_comparison_directive = (
            (effective_prec, own_clause) if effective_prec is not None else None
        )

        # Set up code systems before value sets so ValueSet codesystems
        # overrides can be resolved into structured CodeSystem references.
        for cs in library.codesystems:
            self._context.add_codesystem(cs.name, cs.id, cs.version)

        # Set up value sets
        for vs in library.valuesets:
            url = vs.id
            if vs.version:
                url = f"{url}|{vs.version}"
            codesystems = list(getattr(vs, "codesystems", []) or [])
            if not codesystems and getattr(vs, "codesystem", None):
                codesystems = [vs.codesystem]
            unresolved = [
                cs_name
                for cs_name in codesystems
                if cs_name not in self._context.codesystems
                and cs_name.split(".")[-1] not in self._context.codesystems
            ]
            if unresolved:
                raise TranslationError(
                    f"ValueSet '{vs.name}' references undefined CodeSystem(s): "
                    f"{', '.join(unresolved)}"
                )
            self._context.define_valueset(vs.name, url, codesystems)

        # Set up codes and concepts
        # Note: CodeDefinition and ConceptDefinition are stored in separate lists
        # (library.codes and library.concepts), NOT in library.statements
        from ..parser.ast_nodes import CodeDefinition, ConceptDefinition
        from ..translator.terminology import TerminologyTranslator
        terminology = TerminologyTranslator(self._context)

        # Register codes from library.codes list
        for code_def in library.codes:
            terminology.register_code(code_def)

        # Register concepts from library.concepts list
        for concept_def in library.concepts:
            terminology.register_concept(concept_def)

        # Set context from library
        if library.context:
            self._context.set_context_type(library.context.name)
            # CQL 2.0 `define context X of type T with key { ... }` (CQL20-E,
            # trial-use): when the library's context statement names a
            # declared context, bind its type/key metadata so downstream
            # surfaces (retrieve context correlation) can consult it.
            declared = self._context.declared_contexts.get(library.context.name)
            if declared is not None:
                self._context.active_context_info = {
                    "name": library.context.name, **declared,
                }

    def _build_component_code_registry(self, library: Library) -> None:
        """Build dynamic component code to column mapping from library codes.
        
        Scans the library for code definitions with LOINC codes (particularly
        systolic/diastolic blood pressure codes) and maps them to precomputed
        SQL column names.
        
        This replaces the hardcoded COMPONENT_CODE_TO_COLUMN dict (Tier 7: E2).
        
        Args:
            library: The parsed CQL library with code definitions.
        """
        # Load standard LOINC code mappings from config
        from ..translator.component_codes import get_code_to_column_mapping
        standard_code_mappings = get_code_to_column_mapping()
        
        # Extract code definitions from library
        for code_def in library.codes:
            # Look for LOINC codes that map to precomputed columns
            if code_def.code in standard_code_mappings:
                # Use both the code value and the code name as keys
                self._component_code_to_column[code_def.code] = standard_code_mappings[code_def.code]
                self._component_code_to_column[code_def.name] = standard_code_mappings[code_def.code]
        
        # Also check included libraries for component codes
        for inc_alias, lib_info in self._context.includes.items():
            if hasattr(lib_info, 'library_ast') and lib_info.library_ast:
                for code_def in lib_info.library_ast.codes:
                    if code_def.code in standard_code_mappings:
                        self._component_code_to_column[code_def.code] = standard_code_mappings[code_def.code]
                        self._component_code_to_column[code_def.name] = standard_code_mappings[code_def.code]

    def _process_parameters(
        self, library: Library, context: SQLTranslationContext
    ) -> None:
        """
        Register parameters from library.

        Args:
            library: The parsed CQL library.
            context: The translation context.
        """
        for param in library.parameters:
            param_type = self._parameter_type_name(param.type)
            default = None
            has_default = param.default is not None
            if has_default:
                # Try to extract default value
                try:
                    default = self._extract_default_value(param.default)
                except (AttributeError, TypeError, ValueError) as e:
                    _logger.warning("Failed to extract default value for parameter '%s': %s", param.name, e)
            context.add_parameter(param.name, param_type, default)

            # For interval-typed parameters with no explicit binding, register (None, None)
            # so the expression translator generates {mp_start}/{mp_end} template placeholders
            # (for "Measurement Period") or equivalent for other interval parameters.
            if "Interval" in param_type and param.name not in context._parameter_bindings:
                context.set_parameter_binding(param.name, (None, None))

            # Populate parameter bindings from default interval values
            if isinstance(default, dict) and ("low" in default or "high" in default):
                context.set_parameter_binding(
                    param.name,
                    {
                        "low": default.get("low"),
                        "high": default.get("high"),
                        "lowClosed": default.get("lowClosed", True),
                        "highClosed": default.get("highClosed", False),
                    },
                )
                # No special-case for "Measurement Period" — set_parameter_binding is sufficient
            elif has_default and param.name not in context._parameter_bindings:
                context.set_parameter_binding(param.name, param.default)

    def _evaluate_parameter_constraints(self, library: Library) -> None:
        """Evaluate CQL 2.0 ``@constraint``-tagged defines (FHIR-48682).

        A constraint define is an expression required to be true (or null
        — null counts as satisfied per the spec's SQL/XQuery convention)
        whenever any expression of the library is evaluated.

        Timing: constraints whose parameters are all statically known
        (CQL default values or concrete runtime bindings — the
        evaluate_measure case, where bindings are set before translation)
        are evaluated HERE, at translation time, on ``self._connection``.
        Constraints that still depend on unbound parameters (e.g. the
        ``(None, None)`` interval placeholders of a raw
        ``translate_library`` call without runtime parameters) cannot be
        evaluated at translate time and are skipped with a debug log —
        their evaluation belongs to the evaluation request.

        Severity handling: ``error`` → typed TranslationError carrying the
        ``@message`` text; ``warning`` → WARNING log only.
        """
        constraints = getattr(library, "parameter_constraints", None) or []
        if not constraints:
            return

        statements_by_name = {
            stmt.name: stmt
            for stmt in library.statements
            if isinstance(stmt, Definition) and not isinstance(stmt, FunctionDefinition)
        }
        connection = getattr(self._context, "_connection", None) or self._connection

        for constraint in constraints:
            name = constraint.definition_name
            stmt = statements_by_name.get(name)
            if stmt is None:
                raise TranslationError(
                    f"@constraint tag references define '{name}', which is "
                    f"not a top-level expression definition of library "
                    f"'{library.identifier}' [CQL 2.0, FHIR-48682]"
                )
            if connection is None:
                _logger.debug(
                    "Parameter constraint '%s' on library '%s' skipped: no "
                    "connection available for translate-time evaluation",
                    name,
                    library.identifier,
                )
                continue

            from .types import SQLParameterRef

            def _has_param_refs(node) -> bool:
                if node is None:
                    return False
                if isinstance(node, SQLParameterRef):
                    return True
                if isinstance(node, (list, tuple)):
                    return any(_has_param_refs(c) for c in node)
                if not hasattr(node, "__dataclass_fields__"):
                    return False
                return any(
                    _has_param_refs(getattr(node, f, None))
                    for f in node.__dataclass_fields__
                )

            try:
                sql_expr = self.translate_expression(stmt.expression, self._context)
            except TranslationError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
                raise TranslationError(
                    f"Failed to translate parameter constraint '{name}': {exc}"
                ) from exc

            sql_text = sql_expr.to_sql()
            # Template placeholders for unbound interval parameters look
            # like {mp_start}/{<param>_start}; JSON literals inside string
            # SQL values also contain braces, so match the placeholder
            # shape specifically.
            import re as _re

            _placeholder = _re.search(r"\{[A-Za-z_][A-Za-z0-9_]*\}", sql_text)
            if (
                _has_param_refs(sql_expr)
                or "getvariable" in sql_text
                or _placeholder is not None
            ):
                _logger.debug(
                    "Parameter constraint '%s' on library '%s' deferred to "
                    "evaluation-request time (depends on unbound parameters)",
                    name,
                    library.identifier,
                )
                continue

            from ..translator.types import SQLRaw  # noqa: F401  (shape guard)

            query = f"SELECT ({sql_text})"
            try:
                rows = connection.execute(query).fetchall()
            except Exception as exc:
                raise TranslationError(
                    f"Failed to evaluate parameter constraint '{name}': {exc}"
                ) from exc
            if not rows:
                continue
            value = rows[0][0]
            # null (SQL NULL) counts as SATISFIED per the spec convention.
            if value is False:
                message = constraint.message or f"Parameter constraint '{name}' violated"
                if constraint.severity == "error":
                    raise TranslationError(
                        f"Parameter constraint '{name}' violated: {message} "
                        f"[CQL 2.0, FHIR-48682]"
                    )
                _logger.warning(
                    "Parameter constraint '%s' violated (warning severity): %s",
                    name,
                    message,
                )
            elif value is None or value is True:
                continue
            else:
                _logger.debug(
                    "Parameter constraint '%s' evaluated to non-boolean %r; "
                    "treated as satisfied (null convention)",
                    name,
                    value,
                )

    def _supplied_pair_is_an_interval(self, param_name: str) -> bool:
        """True when a two-element SUPPLIED value is the interval for this parameter.

        A ``[low, high]`` (or ``(low, high)``) value is an Interval only when the
        DECLARATION says so. The declared type is the same source the interval lowering
        itself reads (``_interval_parameter_binding_parts`` → ``intervalFromBounds``, which
        keys DateTime precision off ``symbol.cql_type``), so the two cannot disagree.

        Without the gate every two-element value was coerced, whatever the declaration:
        ``List<Integer>`` supplied ``[3, 4]`` bound as the interval ``('3', '4')``, so
        ``Count``/``Sum`` were a GROUP BY binder error and ``First``/indexing answered the
        first CHARACTER of the interval JSON (``'{'``/``'"'``) — FHIR4-127.

        A parameter that is undeclared (not in ``context.parameters``), or declared ``Any``,
        has nothing to contradict the caller's two-element value: that is QA-025's caller,
        which supplies an ``Interval<Date>`` as a JSON array through the browser envelope.
        """
        from .expressions._temporal_utils import TemporalUtilsMixin

        param = self._context.parameters.get(param_name)
        declared = getattr(param, "cql_type", None)
        if declared is None:
            return True
        if str(declared).rsplit(".", 1)[-1].strip() == "Any":
            return True
        return TemporalUtilsMixin._cql_type_is_interval(declared)

    def _parameter_type_name(self, type_spec: Any) -> str:
        """Return canonical CQL text for a parameter type specifier."""
        if type_spec is None:
            return "Any"
        if isinstance(type_spec, NamedTypeSpecifier):
            return type_spec.name
        if isinstance(type_spec, IntervalTypeSpecifier):
            return f"Interval<{self._parameter_type_name(type_spec.point_type)}>"
        if isinstance(type_spec, ListTypeSpecifier):
            return f"List<{self._parameter_type_name(type_spec.element_type)}>"
        if isinstance(type_spec, ChoiceTypeSpecifier):
            return "Choice<" + ", ".join(
                self._parameter_type_name(choice) for choice in type_spec.choices
            ) + ">"
        if isinstance(type_spec, TupleTypeSpecifier):
            fields = ", ".join(
                f"{element.name}: {self._parameter_type_name(element.type)}"
                for element in type_spec.elements
            )
            return f"Tuple{{{fields}}}"
        return str(type_spec)

    def _extract_default_value(self, expr: Expression) -> Any:
        """
        Extract a default value from an expression.

        Args:
            expr: The default value expression.

        Returns:
            The extracted value.
        """
        from ..parser.ast_nodes import Literal, DateTimeLiteral, Interval

        if isinstance(expr, Literal):
            return expr.value
        elif isinstance(expr, DateTimeLiteral):
            return expr.value
        elif isinstance(expr, Interval):
            # Return interval as dict for later serialization
            low = self._extract_default_value(expr.low) if expr.low else None
            high = self._extract_default_value(expr.high) if expr.high else None
            return {
                "low": low,
                "high": high,
                "lowClosed": expr.low_closed,
                "highClosed": expr.high_closed,
            }
        return None

    def _init_shared_function_inliner(self) -> None:
        """
        Initialize a shared FunctionInliner on the context.

        This loads fluent function libraries once and stores the inliner
        on the context so all expression translations share the same
        inliner with proper cycle detection.
        """
        from ..translator.function_inliner import FunctionInliner
        from ..translator.fluent_function_loader import FluentFunctionLoader

        inliner = FunctionInliner(self._context)
        loader = FluentFunctionLoader()
        loader.load_default_libraries(inliner, self._context)

        # Register functions from the CURRENT library (main library being translated)
        for func_name, func_info in self._context.get_all_functions().items():
            if func_info.expression is not None:
                from ..translator.function_inliner import FunctionDef
                params = []
                for p in func_info.parameters:
                    p_name = getattr(p, 'name', str(p)) if not isinstance(p, tuple) else p[0]
                    p_type = getattr(p, 'type', None) if not isinstance(p, tuple) else (p[1] if len(p) > 1 else None)
                    if p_type is not None:
                        p_type = getattr(p_type, 'name', str(p_type))
                    params.append((p_name, p_type))
                fd = FunctionDef(
                    name=func_name,
                    library_name=None,
                    parameters=params,
                    return_type=func_info.return_type,
                    body=func_info.expression,
                    fluent=func_info.is_fluent,
                )
                inliner.register_function(fd)

        # Register functions from ALL included libraries (including transitive)
        self._register_included_functions_in_inliner(inliner)
        self._context.function_inliner = inliner

    def _register_function(self, func_def: FunctionDefinition) -> None:
        """
        Register a function definition for later inlining.

        Args:
            func_def: The function definition.
        """
        func_info = FunctionInfo(
            name=func_def.name,
            parameters=func_def.parameters,
            return_type=str(func_def.return_type) if func_def.return_type else None,
            expression=func_def.expression,
            is_fluent=func_def.fluent,
        )
        self._context.define_function(func_info)

    def _build_sql(self, definitions: Dict[str, SQLExpression]) -> str:
        """
        Assemble final SQL with CTEs.

        Args:
            definitions: Dictionary of definition names to SQL expressions.

        Returns:
            Complete SQL string with CTEs.
        """
        ctes = self._context.get_ctes()
        if not ctes:
            # No CTEs, just return the expression
            if len(definitions) == 1:
                return list(definitions.values())[0].to_sql()
            return "\n\n".join(
                f"-- {name}\n{expr.to_sql()}" for name, expr in definitions.items()
            )

        # Build WITH clause
        cte_parts = [cte.to_sql() for cte in ctes]
        with_clause = f"WITH {', '.join(cte_parts)}"

        # Build final SELECT
        if len(definitions) == 1:
            name, expr = list(definitions.items())[0]
            # Quote alias to handle reserved words like NULL, TRUE, FALSE
            quoted_name = f'"{name}"' if name.upper() in (
                "NULL", "TRUE", "FALSE", "SELECT", "FROM", "WHERE",
                "AND", "OR", "NOT", "IN", "IS", "LIKE", "BETWEEN",
                "EXISTS", "CASE", "WHEN", "THEN", "ELSE", "END",
                "JOIN", "LEFT", "RIGHT", "INNER", "OUTER", "ON",
                "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
                "LIMIT", "OFFSET", "UNION", "INTERSECT", "EXCEPT",
                "DISTINCT", "ALL", "AS", "WITH", "RECURSIVE"
            ) else name
            return f"{with_clause}\nSELECT {expr.to_sql()} AS {quoted_name}"
        else:
            selects = []
            for name, expr in definitions.items():
                # Quote alias to handle reserved words like NULL, TRUE, FALSE
                quoted_name = f'"{name}"' if name.upper() in (
                    "NULL", "TRUE", "FALSE", "SELECT", "FROM", "WHERE",
                    "AND", "OR", "NOT", "IN", "IS", "LIKE", "BETWEEN",
                    "EXISTS", "CASE", "WHEN", "THEN", "ELSE", "END",
                    "JOIN", "LEFT", "RIGHT", "INNER", "OUTER", "ON",
                    "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
                    "LIMIT", "OFFSET", "UNION", "INTERSECT", "EXCEPT",
                    "DISTINCT", "ALL", "AS", "WITH", "RECURSIVE"
                ) else name
                selects.append(f"{expr.to_sql()} AS {quoted_name}")
            return f"{with_clause}\nSELECT {', '.join(selects)}"

    # -------------------------------------------------------------------------
    # CTE Extraction for Common Retrieves
    # -------------------------------------------------------------------------

    # -------------------------------------------------------------------------
    # Type Inference Methods (Task 2.2)
    # -------------------------------------------------------------------------

__all__ = [
    "CQLToSQLTranslator",
    "SQLTranslationContext",
    "SymbolInfo",
    "FunctionInfo",
    "LibraryInfo",
    "PatientContext",
    "MeasurementPeriod",
    "ParameterBinding",
]
