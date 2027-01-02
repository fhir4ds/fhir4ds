"""
SQL Generator for SQL-on-FHIR v2 ViewDefinitions.

Generates DuckDB SQL queries from ViewDefinition objects using the fhirpath() UDF family.

Type mapping (FHIRPath lambda type: DuckDB UDF):
    - lambda string: fhirpath_text()
    - lambda integer: fhirpath_number()
    - lambda decimal: fhirpath_number()
    - lambda boolean: fhirpath_bool()
    - lambda date: fhirpath_text()
    - lambda dateTime: fhirpath_text()
    - lambda time: fhirpath_text()
    - lambda code: fhirpath_text()
    - lambda Coding: fhirpath_json()
    - lambda CodeableConcept: fhirpath_json()
"""

import json
import re
import copy
import logging
from pathlib import Path
from typing import List, Mapping, Optional, Set, Tuple

from .utils import pluralize_resource

_logger = logging.getLogger(__name__)

# Regex for safe SQL identifiers — now lives in utils.quote_identifier; kept
# here as a private alias for any internal call sites that still reference it
# directly during the transition. Prefer ``from .utils import quote_identifier``.
_SAFE_IDENTIFIER_RE = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')
_SIMPLE_FHIRPATH_NAV_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*$"
)
_CONTEXT_SWITCHING_BUILTINS = {"context", "resource", "rootResource"}


class _ViewColumnRef:
    """A routed join path that resolves to a plain SQL column reference.

    Produced by ``_route_join_path`` for view-target joins (rev 2,
    view-as-join-target): ``cm.concept_id`` becomes the quoted SQL column
    reference ``"cm"."concept_id"`` — the joined VIEW's rows are already
    flat, so no FHIRPath compilation applies.
    """

    __slots__ = ("sql",)

    def __init__(self, sql: str) -> None:
        self.sql = sql


def _quote_identifier(name: str) -> str:
    """Quote a SQL identifier (thin wrapper over the public utils helper).

    Raises ``ValidationError`` for backward compatibility with existing
    callers; the underlying utils helper raises ``ValueError``.
    """
    from .utils import quote_identifier

    try:
        return quote_identifier(name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _quote_column_identifier(name: str) -> str:
    """Quote a ViewDefinition output column name using SQL-on-FHIR sql-name."""
    if not isinstance(name, str) or not SQL_NAME_RE.fullmatch(name):
        raise ValidationError(
            f"Invalid SQL identifier: {name!r}. "
            "ViewDefinition column names must satisfy SQL-on-FHIR sql-name "
            "^[A-Za-z][A-Za-z0-9_]*$."
        )
    return f'"{name}"'


def _require_relation_reference(name: str) -> None:
    """The one shape check both table-reference quoters apply."""
    if not isinstance(name, str) or not name:
        raise ValidationError("Invalid SQL table reference: table name must be a non-empty string.")


def _quote_table_reference(name: str) -> str:
    """Quote a caller-supplied table reference, allowing schema qualification.

    Strict boundary: the ``source_table`` a caller hands the generator is
    trusted for CONTENT but not for IDENTIFIER SHAPE, so anything outside the
    ``^[A-Za-z_][A-Za-z0-9_]*$`` allowlist is rejected outright (see
    ``tests/unit/test_security.py``). A dotted reference is a SQL
    ``schema.table`` here — the caller writes it that way.

    Relation references the ENGINE materialises (a runner's view schema, a
    materialized view's name) are physical DDL identifiers instead and go
    through :func:`_quote_relation_reference`; the two differ in exactly that
    dotted split, which is why they are separate functions.
    """
    _require_relation_reference(name)

    parts = name.split(".")
    if any(part == "" for part in parts):
        raise ValidationError(f"Invalid SQL table reference: {name!r}.")
    return ".".join(_quote_identifier(part) for part in parts)


def _quote_relation_reference(name: str) -> str:
    """Quote ONE PHYSICAL relation identifier (a schema, view or table name).

    A relation the runner actually created is an identifier to QUOTE, not a
    logical name to validate: schemas and view names may be mixed-case, contain
    spaces, or collide with reserved words (``viewdef.utils.quote_sql_identifier``
    doctrine, pinned by the runner's
    ``test_run_composition_quoting_needing_schema``). Safety comes from escaping
    embedded double quotes, so a crafted name stays one identifier. Rejecting a
    quoting-needing schema here instead made every runner-supported schema
    (``"OMOP Schema"``) ungeneratable as soon as a join existed.

    The whole string is ONE identifier, dots included: a physical name may
    legitimately contain a dot (``"my.v"``), and splitting it on ``.`` turned
    one relation into a schema/name pair that need not exist (ARCH-030). A
    schema-qualified reference is composed by the CALLER, component by
    component (see :meth:`SQLGenerator._get_view_join_table_ref`).
    """
    _require_relation_reference(name)

    from .utils import quote_sql_identifier

    return quote_sql_identifier(name)


def _fold_view_tables(mapping: Mapping[str, str] | None) -> dict:
    """Index a caller's ``view_tables`` by the key the engine will resolve.

    ``joins[].view`` reads a dict key, but the relation it names is a SQL
    identifier the engine folds — so ``"Genders_Flat"`` and ``"genders_flat"``
    are one target. Keys are folded once, here, and the lookup folds the name it
    asks for (:meth:`SQLGenerator._get_view_join_table_ref`). Two entries that
    fold together with different relations are ambiguous and refused rather than
    resolved by declaration order.
    """
    from .utils import fold_sql_identifier

    folded: dict = {}
    spellings: dict = {}
    for key, value in (mapping or {}).items():
        folded_key = fold_sql_identifier(key)
        previous = folded.get(folded_key)
        if previous is not None and previous != value:
            raise ValidationError(
                f"view_tables has two entries for the view {folded_key!r}: "
                f"{spellings[folded_key]!r} -> {previous} and {key!r} -> {value}. "
                "SQL identifiers are folded case-insensitively, so a "
                "joins[].view reference could read either; give the views "
                "distinct names."
            )
        folded[folded_key] = value
        spellings[folded_key] = key
    return folded


def _sql_string_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"

from .types import (
    Column,
    ColumnType,
    ColumnTag,
    Constant,
    Select,
    ViewDefinition,
    SQL_NAME_RE,
    validate_canonical_array,
    validate_fhir_version_array,
    validate_optional_boolean,
    validate_optional_markdown,
    validate_optional_fhirpath_string,
    validate_optional_uri_string,
    validate_repeat_paths,
    validate_resource_type,
    validate_required_string,
    validate_root_metadata_fields,
    validate_sql_name,
    validate_constant_fields,
    validate_supported_view_profiles,
    validate_where_conditions,
)
from .errors import ValidationError
from .metadata import KNOWN_FHIR_RESOURCE_TYPES

from .constants import ConstantResolver, extract_constant_references, iter_constant_references
from .unnest import generate_foreach_unnest, generate_foreachornull_unnest, generate_repeat_unnest
from fhir4ds.fhirpath.parser import parse as parse_fhirpath


def _load_fhir_array_elements() -> set:
    """Load FHIR array element names from metadata config."""
    config_path = Path(__file__).parent / "resources" / "fhir_array_elements.json"
    with open(config_path) as f:
        data = json.load(f)
    return set(data.get("elements", []))


def _dollar_quote_literal(text: str) -> str:
    """Return a SQL dollar-quoted string literal for arbitrary text.

    Used for ``fhirpath_repeat`` path arrays whose JSON serialization may
    contain quotes; dollar-quoting avoids quadratic quote-doubling.
    """
    tag = "fp"
    while f"${tag}$" in text:
        tag += "p"
    return f"${tag}${text}${tag}$"


class _Level:
    """One pipelined subquery level of the unnest chain (internal).

    The chain replaces the former correlated LATERAL joins. Each iterator
    (forEach/forEachOrNull/repeat) appends levels to the innermost scope;
    ``columns`` are projected at their defining level (per-level projection
    keeps parent elements from being re-parsed per child row — the O(N x
    payload) pathology), and ``wheres`` apply at the level where their
    iterator alias is in scope.
    """

    __slots__ = ("columns", "wheres")

    def __init__(self) -> None:
        self.columns: List[str] = []
        self.wheres: List[str] = []


class _ChainState:
    """Builds the nested-FROM subquery chain for one (non-union) query.

    Attributes:
        levels: level stack; levels[0] is the base (root resource) scope.
            Each iterator pushes a fresh level binding its element alias.
        ordered_outputs: (name, sql) for every output column in authored
            order, shared across the recursive _process_selects walk.
        steps: iterator step descriptors consumed by _assemble_chain.
    """

    def __init__(self, table_alias: str) -> None:
        self.levels: List[_Level] = [_Level()]
        self.table_alias = table_alias
        self.root_res_alias = f"{table_alias}.resource"
        self.ordered_outputs: List[Tuple[str, str]] = []
        self.steps: list = []
        # forEachOrNull aliases whose null-preserved row must be suppressed
        # (non-first UNION ALL branches of the same wrapper select — Process
        # (S, N) step 3 emits one null row total). Applied at the
        # alias-defining expand level during assembly.
        self.suppress_aliases: Set[str] = set()

    def push_level(self) -> _Level:
        lvl = _Level()
        self.levels.append(lvl)
        return lvl

    def pop_level(self) -> None:
        self.levels.pop()


class SQLGenerator:
    """Generate DuckDB SQL from ViewDefinition.

    This class converts SQL-on-FHIR v2 ViewDefinitions into executable
    DuckDB SQL queries using the fhirpath() UDF family.

    Supported features:
    - Basic column generation with type-specific UDFs
    - forEach (CROSS JOIN LATERAL) and forEachOrNull (LEFT JOIN LATERAL)
    - where clauses (fhirpath_bool filtering)
    - unionAll (UNION ALL across branches)
    - Constant references (%name) in FHIRPath expressions
    """

    # Map column types to their UDF functions per spec
    TYPE_TO_UDF = {
        "string": "fhirpath_text",
        "integer": "fhirpath_number",
        "integer64": "fhirpath_text",
        "decimal": "fhirpath_number",
        "boolean": "fhirpath_bool",
        "date": "fhirpath_text",
        "dateTime": "fhirpath_text",
        "time": "fhirpath_text",
        "code": "fhirpath_text",
        "Coding": "fhirpath_json",
        "CodeableConcept": "fhirpath_json",
        "Quantity": "fhirpath_json",
        # FHIR string-like types
        "id": "fhirpath_text",
        "uri": "fhirpath_text",
        "url": "fhirpath_text",
        "canonical": "fhirpath_text",
        "oid": "fhirpath_text",
        "uuid": "fhirpath_text",
        "markdown": "fhirpath_text",
        "base64Binary": "fhirpath_text",
        "instant": "fhirpath_text",
        # FHIR numeric types
        "positiveInt": "fhirpath_number",
        "unsignedInt": "fhirpath_number",
    }

    # Post-UDF SQL type casts for proper SQL typing
    # Note: date/dateTime/instant are kept as VARCHAR (from fhirpath_text)
    # to preserve timezone offsets and precision that TIMESTAMP/DATE would lose.
    _TYPE_CAST = {
        "integer": "INTEGER",
        "positiveInt": "INTEGER",
        "unsignedInt": "INTEGER",
        "integer64": "BIGINT",
    }
    _ROW_INDEX_TYPE_CAST = {
        **_TYPE_CAST,
        "decimal": "DOUBLE",
    }

    _COLLECTION_ELEMENT_CAST = {
        "boolean": "BOOLEAN",
        "decimal": "DOUBLE",
        "integer": "INTEGER",
        "integer64": "BIGINT",
        "positiveInt": "INTEGER",
        "unsignedInt": "INTEGER",
    }

    _COMPLEX_TYPE_NAMES = {
        "Address", "Age", "Annotation", "Attachment", "BackboneElement",
        "CodeableConcept", "CodeableReference", "Coding", "ContactDetail",
        "ContactPoint", "Contributor", "Count", "DataRequirement", "Distance",
        "Dosage", "Duration", "Element", "Expression", "Extension",
        "HumanName", "Identifier", "Meta", "Money", "MoneyQuantity",
        "Narrative", "ParameterDefinition", "Period", "Quantity", "Range",
        "Ratio", "RatioRange", "Reference", "RelatedArtifact", "SampledData",
        "Signature", "Timing", "TriggerDefinition", "UsageContext",
    }

    _PRIMITIVE_TYPE_NAMES = {
        "base64Binary", "boolean", "canonical", "code", "date", "dateTime",
        "decimal", "id", "instant", "integer", "integer64", "markdown", "oid",
        "positiveInt", "string", "time", "unsignedInt", "uri", "url", "uuid",
    }
    _SYSTEM_PRIMITIVE_TYPE_NAMES = {
        "Boolean", "Date", "DateTime", "Decimal", "Integer", "String", "Time",
    }

    _STRING_COMPATIBLE_TYPE_NAMES = {
        "String", "base64Binary", "canonical", "code", "id", "markdown", "oid",
        "string", "uri", "url", "uuid",
    }

    _INTEGER_COMPATIBLE_TYPE_NAMES = {
        "Integer", "integer", "integer64", "positiveInt", "unsignedInt"
    }
    _DECIMAL_COMPATIBLE_TYPE_NAMES = _INTEGER_COMPATIBLE_TYPE_NAMES | {"Decimal", "decimal"}
    _ROW_INDEX_COMPATIBLE_TYPE_NAMES = {
        "integer", "integer64", "positiveInt", "unsignedInt", "decimal"
    }
    _JSON_INTEGER_TYPES = {"BIGINT", "UBIGINT"}
    _JSON_NUMBER_TYPES = _JSON_INTEGER_TYPES | {"DOUBLE"}
    _JSON_STRING_TYPES = {"VARCHAR"}
    _JSON_BOOLEAN_TYPES = {"BOOLEAN"}
    _JSON_COMPLEX_TYPES = {"OBJECT", "ARRAY"}
    _JSON_NULL_TYPES = {"NULL"}

    def _is_element_id_type(self, type_str: str | None) -> bool:
        """Return True for FHIR element ID notation such as Observation.referenceRange.

        Absolute URIs are never element-ID notation, even when they contain
        dots (e.g. ``HTTP://hl7.org/fhir/StructureDefinition/string`` or
        ``http://example.org/StructureDefinition/Foo.Bar``). Element-ID
        notation is a bare relative dotted path with no colon, so strings
        containing ``:`` (any URI scheme, including ``urn:``) fall through to
        the unsupported column type error instead of a misleading
        cross-resource element-ID diagnostic.
        """
        return bool(type_str and "." in type_str and ":" not in type_str)

    def _is_complex_declared_type(self, type_str: str | None) -> bool:
        """Return True when a column declaration expects a non-primitive JSON value."""
        return bool(
            type_str
            and (type_str in self._COMPLEX_TYPE_NAMES or self._is_element_id_type(type_str))
        )

    def _json_complex_condition(self, resource_var: str) -> str:
        """SQL predicate for values physically represented as JSON objects/arrays."""
        json_type_expr = f"json_type(TRY_CAST(CAST({resource_var} AS VARCHAR) AS JSON))"
        return f"COALESCE({json_type_expr} IN ('OBJECT', 'ARRAY'), false)"

    def __init__(self, dialect: str = "duckdb", *, strict_collection: bool = False,
                 source_table: str | None = None,
                 view_tables: Mapping[str, str] | None = None):
        """Initialize SQL generator.

        Args:
            dialect: SQL dialect (currently only 'duckdb' supported)
            strict_collection: If True, raise ValidationError when
                collection=false columns use likely multi-value paths. If
                False, log a warning and rely on runtime SQL guards (default).
            source_table: Override the source table name. When set, this table
                is used directly (with a ``resource_type = 'X'`` filter) instead
                of the default pluralized per-type table (e.g., ``patients``).
                Use ``"resources"`` to match the FHIRDataLoader default schema.
            view_tables: Resolution for ``joins[].view`` targets — keyed by the
                view NAME a reference uses (SQL-on-FHIR
                ``ViewDefinition.Joining.view``), mapped to the SQL reference of
                the relation the caller materialised
                (``{"omop_conceptmap": '"omop"."cm"'}``). Use it when the
                referenced view does not live at ``<view_schema>.<name>``. The
                SQLQuery planner supplies every dependency it created under BOTH
                spellings — the label it materialised as the relation name, and
                the resolved ViewDefinition's ``name`` — and keys are compared
                case-insensitively, the way the engine resolves identifiers.
        """
        if dialect != "duckdb":
            raise ValueError(f"Unsupported dialect: {dialect}. Only 'duckdb' is supported.")
        self.dialect = dialect
        self._source_table = source_table
        self.strict_collection = strict_collection
        self.table_alias = "t"  # Base table alias
        self._alias_counter = 0
        self._constant_resolver = None
        # Pipelined-chain handoff for union-branch null-row suppression
        # (set by _build_single_query, consumed by _generate_single_resource).
        self._pending_chain: Optional[_ChainState] = None
        self._pending_chain_filter: Optional[str] = None
        # Root-join routing (fhir4ds extension): join alias -> quoted table
        # reference SQL for the joined resource. Populated by generate() from
        # ViewDefinition.joins; column paths prefixed "<alias>." are routed
        # to the joined table's resource column.
        self._root_joins: dict = {}
        # View-target joins (rev 2): aliases whose routed paths become SQL
        # column references into the materialized view's flat output.
        self._view_join_aliases: set = set()
        # Caller/runner-provided view table resolution: view name -> table
        # reference SQL (overrides the <view_schema>.<name> convention).
        self._view_tables: dict = _fold_view_tables(view_tables)
        # Schema for view-target table references when not in _view_tables.
        self.view_schema: str = "omop"

    def _get_type_name(self, column_type) -> str | None:
        """Return the normalized FHIR type name for a column type declaration."""
        if column_type is None:
            return None
        if isinstance(column_type, ColumnType):
            return column_type.value
        if isinstance(column_type, str):
            try:
                normalized = ColumnType.from_string(column_type)
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
            if isinstance(normalized, ColumnType):
                return normalized.value
            return normalized
        raise ValidationError("Column.type must be a URI string")

    def _get_udf_for_type(self, column_type) -> str:
        """Get the appropriate UDF function name for a column type.

        Args:
            column_type: ColumnType enum or string type hint

        Returns:
            UDF function name to use
        """
        type_str = self._get_type_name(column_type)
        if type_str is None:
            return "fhirpath_text"
        if type_str in self.TYPE_TO_UDF:
            return self.TYPE_TO_UDF[type_str]
        if type_str in self._COMPLEX_TYPE_NAMES or self._is_element_id_type(type_str):
            return "fhirpath_json"
        supported = sorted(set(self.TYPE_TO_UDF) | self._COMPLEX_TYPE_NAMES)
        raise ValidationError(
            f"Unsupported ViewDefinition column type {type_str!r}. "
            "Supported core FHIR types are: "
            f"{', '.join(supported)}."
        )

    def _get_sql_cast(self, column_type) -> str | None:
        """Return the SQL type to TRY_CAST the UDF result to, or None."""
        type_str = self._get_type_name(column_type)
        if type_str is None:
            return None
        return self._TYPE_CAST.get(type_str)

    def _get_collection_element_cast(self, column_type) -> str | None:
        """Return the SQL type used to cast primitive collection elements."""
        type_str = self._get_type_name(column_type)
        if type_str is None:
            return None
        return self._COLLECTION_ELEMENT_CAST.get(type_str)

    def _get_row_index_sql_cast(self, column_type) -> str | None:
        """Return the SQL type used to cast the integer-valued %rowIndex."""
        type_str = self._get_type_name(column_type)
        if type_str is None:
            return None
        return self._ROW_INDEX_TYPE_CAST.get(type_str)

    def _allowed_actual_type_names(self, declared_type: str) -> set[str]:
        """Return runtime FHIRPath type().name values compatible with a declaration."""
        if declared_type == "string":
            return set(self._STRING_COMPATIBLE_TYPE_NAMES)
        if declared_type in ("integer", "integer64"):
            # FHIRPath type().name reports JSON numbers as "integer"/"Integer";
            # it can never return "integer64", so the integer-compatible set
            # must cover integer64 columns too or every present value falsely
            # trips the runtime type guard.
            return set(self._INTEGER_COMPATIBLE_TYPE_NAMES)
        if declared_type == "decimal":
            return set(self._DECIMAL_COMPATIBLE_TYPE_NAMES)
        if declared_type == "boolean":
            return {"Boolean", "boolean"}
        if declared_type == "date":
            # Date columns accept Date or DateTime runtime types: a DateTime
            # value with time precision can be silenced to date precision, and
            # boundary functions on date inputs return Date. See fn_boundary
            # spec tests.
            return {"Date", "DateTime", "String", "date", "dateTime", "string"}
        if declared_type == "dateTime":
            # DateTime columns accept Date runtime types because FHIRPath
            # boundary functions on date inputs (e.g. birthDate.lowBoundary())
            # legitimately return Date, and Date is a strict subtype of
            # DateTime. See fn_boundary spec tests.
            return {"DateTime", "Date", "String", "dateTime", "date", "string"}
        if declared_type == "time":
            return {"String", "Time", "string", "time"}
        if declared_type == "instant":
            return {"DateTime", "String", "dateTime", "instant", "string"}
        if declared_type in self._STRING_COMPATIBLE_TYPE_NAMES:
            # Python fallback cannot always distinguish FHIR string subtypes such
            # as id from plain string, so accept the physical string shape too.
            return {declared_type, "string"}
        return {declared_type}

    def _sql_string_list(self, values: set[str]) -> str:
        quoted_values = []
        for value in sorted(values):
            quoted_values.append(_sql_string_literal(value))
        return ", ".join(quoted_values)

    def _fhirpath_expression_sql(
        self,
        resolved_path: str,
        row_index_expr: str = "0",
    ) -> str:
        """Return the SQL expression used as the FHIRPath argument.

        SQL-on-FHIR exposes ``%rowIndex`` as a FHIRPath environment variable.
        The DuckDB UDF surface takes only a resource and expression string, so
        replace lexical ``%rowIndex`` references with the current row-index SQL
        value before handing the expression to the UDF.
        """
        parts: list[str] = []
        last = 0
        replaced = False

        for start, end, name in iter_constant_references(resolved_path):
            if name != "rowIndex":
                continue
            if start > last:
                parts.append(_sql_string_literal(resolved_path[last:start]))
            parts.append(f"CAST(({row_index_expr}) AS VARCHAR)")
            last = end
            replaced = True

        if not replaced:
            return _sql_string_literal(resolved_path)

        if last < len(resolved_path):
            parts.append(_sql_string_literal(resolved_path[last:]))
        if not parts:
            return f"CAST(({row_index_expr}) AS VARCHAR)"
        return "(" + " || ".join(parts) + ")"

    @staticmethod
    def _ast_uses_current_focus(node) -> bool:
        """Return True when a parsed FHIRPath AST node refers to the focus."""
        def _external_name(n: dict) -> str | None:
            for child in n.get("children", []):
                if isinstance(child, dict) and child.get("type") == "Identifier":
                    return child.get("text")
                if isinstance(child, dict):
                    nested = _external_name(child)
                    if nested is not None:
                        return nested
            return None

        if isinstance(node, list):
            return any(SQLGenerator._ast_uses_current_focus(c) for c in node)
        if not isinstance(node, dict):
            return False

        node_type = node.get("type")
        children = node.get("children", [])
        if node_type == "ExternalConstant":
            return _external_name(node) == "context"
        if node_type == "ThisInvocation":
            return True
        if node_type == "InvocationTerm" and children:
            first = children[0]
            if isinstance(first, dict) and first.get("type") == "MemberInvocation":
                return True
        return any(SQLGenerator._ast_uses_current_focus(c) for c in children)

    def _expression_uses_current_focus(self, resolved_path: str) -> bool:
        """Return True when a FHIRPath expression refers to the current focus."""
        try:
            ast = parse_fhirpath(resolved_path, strict_mode=True)
        except Exception:
            return True

        return self._ast_uses_current_focus(ast)

    def _prefix_tail_has_focus_operand(self, tail: str) -> bool:
        """Return True when a builtin-variable continuation tail mixes contexts.

        After stripping a leading ``%rootResource.``/``%resource.`` prefix, the
        remaining expression is routed to (and evaluated against) the root
        resource JSON input. The leading navigation chain is a legitimate
        continuation of the built-in variable, and function arguments bind to
        their own lambda ``$this`` — but any operand of a top-level binary
        operator (``=``, ``&``, ``and``, ``+``, ...) starts a NEW evaluation
        rooted at the CURRENT FOCUS. Such operands cannot be lowered to the
        single-input DuckDB FHIRPath UDF surface and must fail loud instead of
        being silently evaluated against the wrong JSON input.
        """
        try:
            ast = parse_fhirpath(tail, strict_mode=True)
        except Exception:
            return True

        def _spine(node) -> bool:
            if isinstance(node, list):
                return any(_spine(child) for child in node)
            if not isinstance(node, dict):
                return False
            node_type = node.get("type")
            children = node.get("children", [])
            if (
                isinstance(node_type, str)
                and node_type.endswith("Expression")
                and node_type != "InvocationExpression"
                and children
            ):
                # Multi-operand expression: the first child continues the
                # built-in variable spine; remaining operands are evaluated
                # from the current focus.
                if any(
                    self._ast_uses_current_focus(child)
                    for child in children[1:]
                ):
                    return True
                return _spine(children[0])
            return any(_spine(child) for child in children)

        return _spine(ast)

    def _path_supports_runtime_type_guard(self, resolved_path: str) -> bool:
        """Return True when ``type().name`` is reliable for this expression.

        Literal expressions, functions, operators, and unrolled element aliases
        can be valid SQL-on-FHIR column paths without retaining enough FHIR
        element metadata for a runtime type probe. Restrict type probes to
        simple root-resource navigation paths and let cardinality checks cover
        the broader expression surface.
        """
        # FHIRPath boolean literals lexically match the simple navigation
        # pattern, but they are literals, not resource element navigation:
        # their runtime type probe reports the System name "Boolean", which a
        # simple-path guard cannot accept. Route them through the expression
        # guard so bare boolean-constant columns (e.g. path "%Flag" resolving
        # to "true") are not falsely rejected as non-primitive output
        # (SQL-on-FHIR v2: column.type is only required for non-primitives).
        if resolved_path in ("true", "false"):
            return False
        return bool(_SIMPLE_FHIRPATH_NAV_RE.fullmatch(resolved_path))

    def _expression_runtime_complex_guard_condition(
        self,
        values_expr: str,
        type_names: str,
        column: Column,
    ) -> str | None:
        """Guard non-simple expressions that physically return complex JSON.

        Function-valued primitive expressions can report FHIRPath System type
        names or no type name, so do not apply the full simple-path type guard
        here. This catches the spec-critical case where a non-simple expression
        returns object/array JSON while ``column.type`` is unset or incompatible.
        """
        declared_type = self._get_type_name(column.type)
        if self._is_element_id_type(declared_type):
            return None
        if declared_type is None:
            allowed_names = self._PRIMITIVE_TYPE_NAMES | self._SYSTEM_PRIMITIVE_TYPE_NAMES
        else:
            allowed_names = self._allowed_actual_type_names(declared_type)
        allowed = self._sql_string_list(allowed_names)
        complex_values = (
            f"array_length(list_filter({values_expr}, lambda _v: "
            "COALESCE(json_type(TRY_CAST(CAST(_v AS VARCHAR) AS JSON)) "
            "IN ('OBJECT', 'ARRAY'), false))) > 0"
        )
        incompatible_types = (
            f"array_length(list_filter({type_names}, lambda _t: NOT (_t IN ({allowed})))) > 0"
        )
        if declared_type is not None:
            return (
                f"(array_length({type_names}) > 0 AND {incompatible_types}) OR "
                f"({complex_values} AND array_length({type_names}) = 0)"
            )
        return (
            f"({complex_values}) AND "
            f"(array_length({type_names}) = 0 OR {incompatible_types})"
        )

    def _json_values_for_path_expr(self, resource_var: str, path_expr: str) -> str:
        """Return a JSON[] expression for the FHIRPath JSON result array."""
        json_result = f"TRY_CAST(fhirpath_json({resource_var}, {path_expr}) AS JSON)"
        return (
            "COALESCE("
            f"CAST(json_extract({json_result}, '$[*]') AS JSON[]), "
            "[]::JSON[]"
            ")"
        )

    def _physical_json_type_guard_condition(
        self,
        resource_var: str,
        resolved_path: str,
        column: Column,
        *,
        row_index_expr: str = "0",
    ) -> str | None:
        """Guard iterator contexts where FHIRPath type metadata is unavailable.

        Unrolled iterator aliases are JSON fragments, not full resources. For
        those contexts, FHIRPath ``type().name`` can be backend-dependent, so
        enforce the portable physical JSON shape instead.
        """
        declared_type = self._get_type_name(column.type)
        path_expr = self._fhirpath_expression_sql(resolved_path, row_index_expr)
        json_values = self._json_values_for_path_expr(resource_var, path_expr)

        allowed_types: set[str]
        if declared_type is None:
            allowed_types = (
                self._JSON_INTEGER_TYPES
                | self._JSON_NUMBER_TYPES
                | self._JSON_STRING_TYPES
                | self._JSON_BOOLEAN_TYPES
                | self._JSON_NULL_TYPES
            )
        elif self._is_complex_declared_type(declared_type):
            allowed_types = self._JSON_COMPLEX_TYPES | self._JSON_NULL_TYPES
        elif declared_type == "integer64":
            return (
                f"array_length(list_filter({json_values}, lambda _j: NOT ("
                f"json_type(_j) IN ({self._sql_string_list(self._JSON_INTEGER_TYPES | self._JSON_NULL_TYPES)}) "
                "OR (json_type(_j) = 'VARCHAR' "
                "AND regexp_matches(json_extract_string(_j, '$'), '^-?[0-9]+$'))"
                "))) > 0"
            )
        elif declared_type in self._INTEGER_COMPATIBLE_TYPE_NAMES:
            allowed_types = self._JSON_INTEGER_TYPES | self._JSON_NULL_TYPES
        elif declared_type in self._DECIMAL_COMPATIBLE_TYPE_NAMES:
            allowed_types = self._JSON_NUMBER_TYPES | self._JSON_NULL_TYPES
        elif declared_type == "boolean":
            allowed_types = self._JSON_BOOLEAN_TYPES | self._JSON_NULL_TYPES
        elif declared_type in self._STRING_COMPATIBLE_TYPE_NAMES or declared_type in {
            "date", "dateTime", "time", "instant"
        }:
            allowed_types = self._JSON_STRING_TYPES | self._JSON_NULL_TYPES
        else:
            return None

        allowed = self._sql_string_list(allowed_types)
        return (
            f"array_length(list_filter({json_values}, "
            f"lambda _j: NOT (json_type(_j) IN ({allowed})))) > 0"
        )

    def _runtime_guard_condition(
        self,
        resource_var: str,
        resolved_path: str,
        column: Column,
        *,
        include_type_checks: bool = True,
        row_index_expr: str = "0",
        include_cardinality: bool = True,
    ) -> str | None:
        """Build SQL condition that detects runtime type/cardinality errors."""
        path_expr = self._fhirpath_expression_sql(resolved_path, row_index_expr)
        values_expr = f"fhirpath({resource_var}, {path_expr})"
        value_count = f"array_length({values_expr})"

        conditions: list[str] = []
        if include_cardinality and not column.collection:
            conditions.append(self._CARDINALITY_GUARD.format(value_count=value_count))

        if include_type_checks:
            type_path = f"({resolved_path}).type().name"
            type_path_expr = self._fhirpath_expression_sql(type_path, row_index_expr)
            type_names = f"fhirpath({resource_var}, {type_path_expr})"
            declared_type = self._get_type_name(column.type)
            if self._path_supports_runtime_type_guard(resolved_path):
                if self._is_element_id_type(declared_type):
                    # Element-ID declarations identify a specific FHIR element
                    # shape (e.g. Observation.referenceRange). Runtime
                    # type().name values are datatype-oriented and can differ
                    # between native and fallback paths, so cardinality remains
                    # the portable execution guard.
                    pass
                elif declared_type is None:
                    allowed = self._sql_string_list(self._PRIMITIVE_TYPE_NAMES)
                    conditions.append(
                        f"array_length(list_filter({type_names}, lambda _t: NOT (_t IN ({allowed})))) > 0"
                    )
                else:
                    allowed_names = self._allowed_actual_type_names(declared_type)
                    allowed = self._sql_string_list(allowed_names)
                    conditions.append(
                        f"array_length(list_filter({type_names}, lambda _t: NOT (_t IN ({allowed})))) > 0"
                    )
            else:
                complex_guard = self._expression_runtime_complex_guard_condition(
                    values_expr,
                    type_names,
                    column,
                )
                if complex_guard:
                    conditions.append(complex_guard)
        else:
            physical_guard = self._physical_json_type_guard_condition(
                resource_var,
                resolved_path,
                column,
                row_index_expr=row_index_expr,
            )
            if physical_guard:
                conditions.append(physical_guard)

        return " OR ".join(f"({condition})" for condition in conditions) if conditions else None

    def _cardinality_guard(
        self, resource_var: str, path_expr: str, column: Column
    ) -> str | None:
        """The multi-value guard of a non-collection column, and nothing else."""
        if column.collection:
            return None
        return self._CARDINALITY_GUARD.format(
            value_count=f"array_length(fhirpath({resource_var}, {path_expr}))"
        )

    def _runtime_error_message(self, column: Column) -> str:
        declared_type = self._get_type_name(column.type)
        if declared_type is None:
            type_fragment = "type unset; non-primitive outputs require column.type"
        else:
            type_fragment = f"declared type {declared_type}"
        cardinality = "collection=true" if column.collection else "collection=false"
        message = (
            f"ViewDefinition column {column.name!r} path {column.path!r} violates "
            f"{cardinality} / {type_fragment}"
        )
        return message.replace("'", "''")

    def _runtime_cardinality_message(self, column: Column) -> str:
        message = (
            f"ViewDefinition column {column.name!r} path {column.path!r} yields "
            "more than one value; a column without collection=true must yield a "
            "single value (set collection=true to return the list, or iterate "
            "with forEach/forEachOrNull)"
        )
        return message.replace("'", "''")

    def _guard_case(self, expr: str, guards: list[tuple[str | None, str]]) -> str:
        """Wrap ``expr`` in one lazy ``CASE`` per guard, in list order.

        Each item is ``(condition, message)``; a ``None`` condition adds
        nothing. Earlier guards are evaluated first, so a cardinality failure
        reports the cardinality, not the type message of a later guard.
        """
        for condition, message in reversed(guards):
            if condition:
                expr = f"CASE WHEN {condition} THEN error('{message}') ELSE {expr} END"
        return expr

    # Regex for validating FHIR resource type names (PascalCase alphanumeric)
    _VALID_RESOURCE_TYPE_RE = re.compile(r'^[A-Z][a-zA-Z0-9]*$')

    # The multi-value half of a non-collection column's guard, verbatim in
    # every place it is emitted (the type half never repeats it).
    _CARDINALITY_GUARD = "{value_count} > 1"

    def _get_table_name(self, resource: str) -> str:
        """Convert resource type to table name.

        When ``source_table`` was provided at construction, returns that table
        and stores the resource type for a WHERE filter.  Otherwise returns the
        pluralized, lowercase form (e.g., "patients").

        Args:
            resource: FHIR resource type (e.g., "Patient", "Observation")

        Returns:
            Table name

        Raises:
            ValidationError: If resource type contains invalid characters
        """
        if not isinstance(resource, str) or not resource or not self._VALID_RESOURCE_TYPE_RE.match(resource):
            raise ValidationError(
                f"Invalid FHIR resource type: {resource!r}. "
                "Resource types must be PascalCase alphanumeric (e.g., 'Patient', 'Observation')."
            )
        if resource not in KNOWN_FHIR_RESOURCE_TYPES:
            raise ValidationError(
                f"Invalid FHIR resource type: {resource!r}. "
                "Resource must be a code from the FHIR ResourceType binding."
            )
        if self._source_table is not None:
            self._current_resource_type = resource
            return _quote_table_reference(self._source_table)
        return pluralize_resource(resource)

    def _resolve_path(self, path: str) -> str:
        """Resolve constant references in a FHIRPath expression."""
        if self._constant_resolver is not None:
            return self._constant_resolver.resolve_in_path(path)
        return path

    def _get_join_table_ref(self, resource: str) -> str:
        """Return the FROM-side table reference for a root join.

        In ``source_table`` mode the joined resource reads from the SAME
        staged table through a derived subquery carrying its own
        resourceType filter (mirrors the base table's filter semantics).
        Otherwise the pluralized per-type table is used, matching the
        generator's default table naming.
        """
        from .utils import pluralize_resource as _pluralize
        if resource not in KNOWN_FHIR_RESOURCE_TYPES:
            raise ValidationError(
                f"Join.resource {resource!r} is not in the required ResourceType binding"
            )
        if self._source_table is not None:
            staged = _quote_table_reference(self._source_table)
            return (
                f"(SELECT resource FROM {staged} "
                f"WHERE json_extract_string(resource, '$.resourceType') = '{resource}')"
            )
        return _pluralize(resource)

    def _generate_join_on(self, on_clauses: List[dict], join_alias: str) -> str:
        """Generate the ON condition for a root join (bounded S0 surface).

        Each consecutive PATH PAIR forms one equality between scalar
        FHIRPath projections; a path prefixed with the join alias evaluates
        against the joined table's resource, otherwise against the base
        resource. Single unpaired trailing paths are rejected (equality
        pairs only per the S0 bound).
        """
        if not on_clauses:
            raise ValidationError("Join requires at least one ON clause")
        paths = []
        for clause in on_clauses:
            path = clause.get("path", "")
            if not path:
                raise ValidationError("Join ON clause requires a 'path' expression")
            paths.append(path)
        if len(paths) % 2 != 0:
            raise ValidationError(
                "Join ON clauses must be equality pairs: "
                "[{path: left}, {path: right}, ...] (S0 bound)"
            )
        conditions = []
        for i in range(0, len(paths), 2):
            left_sql, left_expr = self._join_side_expr(paths[i], join_alias)
            right_sql, right_expr = self._join_side_expr(paths[i + 1], join_alias)

            def side_expr(ref: str, expr) -> str:
                # View-target side: expr is None and ref IS the column ref.
                #
                # The `NULLIF(<text>, '')` idiom exists because `fhirpath_text`
                # returns '' for an empty FHIRPath collection, which must
                # surface as NULL (SQL-on-FHIR empty-collection semantics). It
                # is a FHIRPath-TEXT rule only. A joined view column is an
                # already-typed SQL column (a target ViewDefinition materialises
                # `column.type`): applying the idiom to it forces DuckDB to cast
                # the '' literal to that column's type, so every join on a
                # non-VARCHAR key failed at bind time ("Could not convert string
                # '' to INT32") even when the keys matched. Emitting the typed
                # side bare lets DuckDB pick the common type for the comparison
                # (VARCHAR base projection vs INTEGER/DATE/... column), which is
                # the same coercion the generator already relies on for typed
                # columns.
                if expr is None:
                    return ref
                return f"NULLIF(fhirpath_text({ref}, {expr}), '')"

            # A join key that cannot take part in the comparison is a
            # NON-MATCH, not an abort: the typed side is a real SQL column
            # (INTEGER/DATE/...), and DuckDB's implicit VARCHAR->that cast makes
            # any unparseable base value raise ConversionException, which kills
            # the whole query instead of joining nothing. `TRY(<comparison>)`
            # answers NULL for exactly that case (a NULL join key matches no
            # row), without the generator needing the target's column types —
            # which it cannot know for a hand-written view. This is the SQL
            # counterpart of the FHIRPath empty-collection join semantics.
            if left_expr is None or right_expr is None:
                conditions.append(
                    f"TRY({side_expr(left_sql, left_expr)} =\n"
                    f"    {side_expr(right_sql, right_expr)})"
                )
            else:
                conditions.append(
                    f"{self._scalar_join_key(join_alias, paths[i], left_sql, left_expr)} =\n"
                    f"    {self._scalar_join_key(join_alias, paths[i + 1], right_sql, right_expr)}"
                )
        return "\n  AND ".join(conditions)

    @staticmethod
    def _scalar_join_key(join_alias: str, path: str, ref: str, expr: str) -> str:
        """One FHIRPath-to-FHIRPath join key that aborts on several values.

        A root join is equality of SCALAR FHIRPath projections. `fhirpath_text`
        returns the FIRST value of a multi-valued path, which would silently
        join on it, so the key is a lazy CASE over the result cardinality.
        The CASE is the join KEY itself (not a separate filter): DuckDB
        computes keys for every row of both sides before the hash join,
        whereas a volatile `error()` inside a join filter is re-evaluated by
        the planner on rows outside the match.

        The projection runs ONCE per row: `fhirpath` returns the whole
        collection as a list, so the one-element list `[fhirpath(...)]`
        carries that single evaluation into the lambda, which reads both the
        cardinality and the first value off it. Spelling `fhirpath(...)` twice
        (cardinality, then `fhirpath_text(...)`) evaluates the FHIRPath
        projection twice per row; DuckDB does not share a volatile call.
        """
        message = (
            f"Join {join_alias!r} ON key {path!r} yields more than one value; "
            "a root join key must be a scalar FHIRPath projection "
            "(use .first(), [n] or .where())"
        ).replace("'", "''")
        return (
            f"list_transform([fhirpath({ref}, {expr})], lambda _key: "
            f"CASE WHEN array_length(_key) > 1 THEN error('{message}') "
            "ELSE NULLIF(_key[1], '') END)[1]"
        )

    def _join_side_expr(self, path: str, join_alias: str) -> tuple:
        """Return (resource_ref_sql, fhirpath_expr_sql) for one ON side.

        For a view-target join, an ``<alias>.<column>`` path returns the
        bare quoted column reference as the expression with the alias as
        the ref — the ON comparison then compares the base-side FHIRPath
        projection directly against the view column (rev 2). The column
        name is validated as a sql-name identifier so a crafted path can
        never interpolate raw SQL into the reference.
        """
        resolved = self._resolve_path(path)
        prefix = f"{join_alias}."
        if resolved.startswith(prefix):
            tail = resolved[len(prefix):]
            if join_alias in self._view_join_aliases:
                validate_sql_name(tail, "Join view column reference")
                return f'"{join_alias}"."{tail}"', None  # column ref: expr IS the ref
            expr = self._fhirpath_expression_sql(tail)
            return f'"{join_alias}".resource', expr
        expr = self._fhirpath_expression_sql(resolved)
        return f"{self.table_alias}.resource", expr

    @staticmethod
    def _single_json_value(udf_call: str) -> str:
        """Unwrap the ONE value of a non-collection ``fhirpath_json`` projection.

        ``fhirpath_json`` serializes its result as a JSON array. A column with
        ``collection`` false carries exactly one value (SQL-on-FHIR: "If the
        collection is not set to true, the returned data type must be a single
        value"; Process Columns: "Else if val has a single element e: e"), so
        the array level must be removed - otherwise the column ships one extra
        level of nesting and a consumer reads ``$[0].family`` where the model
        says ``$.family``. The reference implementation (FHIR/sql-on-fhir.js
        ``column()``) assigns the element itself.
        """
        return f"CAST(json_extract(CAST({udf_call} AS JSON), '$[0]') AS VARCHAR)"

    def _generate_view_column_expr(self, column: Column, column_sql: str) -> str:
        """Project one ``<join alias>.<column>`` value from a view-target join.

        The joined ViewDefinition has already applied its own column
        declarations, so this side is a plain SQL column reference and no
        FHIRPath compilation applies. The OUTER declaration still owns THIS
        view's output schema, so ``collection`` and ``type`` are honoured
        exactly as they are on a normal FHIRPath path:

        * ``collection=true`` materialises a LIST. Emitting the bare column made
          the declared schema (array) disagree with the materialised one
          (scalar), so a downstream consumer read one value where the model says
          list. An absent value (unmatched outer join) is ``[]`` - the same
          empty-collection shape the FHIRPath collection path produces.
        * a declared ``type`` is enforced instead of silently ``TRY_CAST``ing a
          mistyped target value to NULL: the generator's typed-column contract
          is a runtime ``error()`` guard, so a value that cannot carry the
          declared type raises instead of quietly disappearing.
        """
        quoted_name = _quote_column_identifier(column.name)

        if column.collection:
            # Same element typing the FHIRPath collection path uses: declared
            # numeric/boolean types cast their elements, everything else keeps
            # the text transport `fhirpath()` also returns. A declared type is
            # ENFORCED here exactly as the scalar branch enforces it: an element
            # that cannot carry it raises the same runtime error() instead of
            # silently becoming a NULL element (ARCH-029 — one doctrine for both
            # cardinalities, so a mistyped value never disappears quietly).
            element_cast = self._get_collection_element_cast(column.type) or "VARCHAR"
            array_type = f"{element_cast}[]"
            element_cast_expr = f"TRY_CAST({column_sql} AS {element_cast})"
            message = self._runtime_error_message(column)
            expr = (
                f"CASE WHEN {column_sql} IS NULL THEN CAST([] AS {array_type})\n"
                f"         WHEN {element_cast_expr} IS NULL THEN error('{message}')\n"
                f"         ELSE CAST(list_value({element_cast_expr}) AS {array_type}) END"
            )
            return f"{expr} as {quoted_name}"

        sql_cast = self._get_sql_cast(column.type)
        if sql_cast is None:
            return f"{column_sql} as {quoted_name}"

        cast_expr = f"TRY_CAST({column_sql} AS {sql_cast})"
        message = self._runtime_error_message(column)
        expr = (
            f"CASE WHEN {column_sql} IS NOT NULL AND {cast_expr} IS NULL\n"
            f"         THEN error('{message}') ELSE {cast_expr} END"
        )
        return f"{expr} as {quoted_name}"

    def _get_view_join_table_ref(self, view_name: str) -> str:
        """Return the FROM-side table reference for a view-target join.

        The runner materializes the target ViewDefinition's output as a
        named relation (spec: "The executing engine may materialise the
        view's result or inline it; either approach conforms"). Resolution
        order: the runner-provided ``view_tables`` map (view lambda name:         table reference SQL), then the ``<view_schema>.<view_name>``
        convention (view_schema defaults to ``omop``).

        Both components are PHYSICAL relation identifiers -- the runner created
        them -- so they are quoted with the lenient physical quoter rather than
        validated as ``sql-name`` logical names.
        """
        from .utils import fold_sql_identifier

        table = self._view_tables.get(fold_sql_identifier(view_name))
        if table is not None:
            return table
        schema = _quote_relation_reference(self.view_schema)
        return f"{schema}.{_quote_relation_reference(view_name)}"

    def _route_join_path(self, resolved_path: str, current_resource_var: str) -> tuple:
        """Route a column/where path through a root join when prefixed.

        Returns (path, resource_var) where resource_var targets the joined
        table's resource column for "<alias>."-prefixed paths. Paths under
        iteration contexts (any current focus other than the base table)
        are NOT routable — join paths only make sense from the base
        resource (S0 bound).

        Rev 2 (view targets): for a view-target join the returned path is
        a ``_ViewColumnRef`` carrying the quoted SQL column reference —
        the view's rows are already flat, so the caller emits it verbatim
        instead of compiling FHIRPath.
        """
        if not self._root_joins:
            return resolved_path, current_resource_var
        # Base scope has two spellings: the flat path binds the base table
        # alias (`t.resource`), while the pipelined-chain lowering carries the
        # root resource under `__root_res`. Both mean "the base resource", so
        # join-prefixed paths are routable from either.
        base_scope_vars = (f"{self.table_alias}.resource", "__root_res")
        for alias, resource_ref in self._root_joins.items():
            prefix = f"{alias}."
            if resolved_path.startswith(prefix):
                if current_resource_var not in base_scope_vars:
                    raise ValidationError(
                        f"Join-prefixed path '{resolved_path}' used inside an "
                        "iteration context; join paths are only valid from the "
                        "base resource (S0 bound)"
                    )
                tail = resolved_path[len(prefix):]
                if alias in self._view_join_aliases:
                    validate_sql_name(tail, "Join view column reference")
                    return _ViewColumnRef(f'"{alias}"."{tail}"'), current_resource_var
                return tail, resource_ref
        return resolved_path, current_resource_var

    def _resolve_environment_path_context(
        self,
        resolved_path: str,
        current_resource_var: str,
        root_resource_var: Optional[str],
    ) -> Tuple[str, str]:
        """Resolve leading built-in variables to the SQL value they target.

        ViewDefinition iteration changes the current focus for ordinary
        FHIRPath paths, but FHIRPath's resource variables still refer to the
        containing/root resource for that focus.  The public DuckDB FHIRPath
        UDFs accept one JSON input value, so simple built-in-variable paths are
        routed to the appropriate SQL input before evaluation.
        """
        root_var = root_resource_var or current_resource_var
        variable_targets = {
            "%context": current_resource_var,
            "%resource": root_var,
            "%rootResource": root_var,
        }
        referenced_builtins = {
            name for _, _, name in iter_constant_references(resolved_path)
            if name in _CONTEXT_SWITCHING_BUILTINS
        }

        for variable, target_var in variable_targets.items():
            if resolved_path == variable:
                return "$this", target_var

            prefix = f"{variable}."
            if resolved_path.startswith(prefix):
                tail = resolved_path[len(prefix):]
                mixed_context_refs = {
                    name for _, _, name in iter_constant_references(tail)
                    if name in _CONTEXT_SWITCHING_BUILTINS
                }
                # Do not silently run mixed-context expressions against the wrong
                # JSON input. The public DuckDB UDF accepts a single context value.
                # Beyond nested builtin refs, a binary-operator operand in the
                # tail starts a new evaluation at the CURRENT FOCUS; evaluating
                # it against the routed root input would silently produce wrong
                # data, so it must fail loud too (same doctrine, both orderings).
                if (
                    variable in ("%resource", "%rootResource")
                    and current_resource_var != root_var
                    and self._prefix_tail_has_focus_operand(tail)
                ):
                    raise ValidationError(
                        "FHIRPath expression mixes built-in ViewDefinition contexts "
                        f"inside an iterator ({variable} with the current focus); "
                        "this cannot be lowered to the single-input DuckDB "
                        "FHIRPath UDF surface"
                    )
                if mixed_context_refs and current_resource_var != root_var:
                    refs = ", ".join(f"%{name}" for name in sorted(mixed_context_refs))
                    raise ValidationError(
                        "FHIRPath expression mixes built-in ViewDefinition contexts "
                        f"inside an iterator ({variable} with {refs}); this cannot be "
                        "lowered to the single-input DuckDB FHIRPath UDF surface"
                    )
                return tail, target_var

        root_refs = referenced_builtins & {"resource", "rootResource"}
        if root_refs and current_resource_var != root_var:
            if self._expression_uses_current_focus(resolved_path):
                refs = ", ".join(f"%{name}" for name in sorted(root_refs))
                raise ValidationError(
                    "FHIRPath expression mixes built-in ViewDefinition contexts "
                    f"inside an iterator ({refs} with the current focus); this cannot be "
                    "lowered to the single-input DuckDB FHIRPath UDF surface"
                )
            return resolved_path, root_var

        return resolved_path, current_resource_var

    def _validate_column_shape(self, column: Column) -> None:
        """Validate a Column object before generating SQL from it."""
        try:
            validate_required_string(column.path, "Column.path")
            validate_optional_markdown(column.description, "Column.description")
            validate_optional_boolean(column.collection, "Column.collection")
            if column.type is not None and not isinstance(column.type, ColumnType):
                validate_optional_uri_string(column.type, "Column.type")
            if column.tag is None or not isinstance(column.tag, list):
                raise ValueError("Column.tag must be an array of tag objects")
            for tag in column.tag:
                if not isinstance(tag, ColumnTag):
                    raise ValueError("Column.tag items must be ColumnTag objects")
                tag.to_dict()
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def _validate_select_shape(self, selects: List[Select], path: str = "select") -> None:
        """Validate direct Select/Column dataclass input shape."""
        if not isinstance(selects, list):
            raise ValidationError(f"{path} must be an array of Select objects")

        for i, select in enumerate(selects):
            current_path = f"{path}[{i}]"
            if not isinstance(select, Select):
                raise ValidationError(f"{current_path} must be a Select object")
            if not isinstance(select.column, list):
                raise ValidationError(f"{current_path}.column must be an array of Column objects")
            if not isinstance(select.select, list):
                raise ValidationError(f"{current_path}.select must be an array of Select objects")
            if not isinstance(select.unionAll, list):
                raise ValidationError(f"{current_path}.unionAll must be an array of Select objects")

            try:
                validate_optional_fhirpath_string(
                    select.forEach,
                    f"{current_path}.forEach",
                )
                validate_optional_fhirpath_string(
                    select.forEachOrNull,
                    f"{current_path}.forEachOrNull",
                )
                if select.repeat is not None:
                    validate_repeat_paths(select.repeat, f"{current_path}.repeat")
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc

            for column in select.column:
                if not isinstance(column, Column):
                    raise ValidationError(f"{current_path}.column items must be Column objects")
                self._validate_column_shape(column)
            if select.select:
                self._validate_select_shape(select.select, f"{current_path}.select")
            if select.unionAll:
                self._validate_select_shape(select.unionAll, f"{current_path}.unionAll")

    def generate_column_expr(
        self,
        column: Column,
        resource_var: str = "resource",
        *,
        runtime_type_guard: bool = True,
        root_resource_var: Optional[str] = None,
        row_index_expr: str = "0",
    ) -> str:
        """Generate SQL expression for a single column.

        Args:
            column: Column definition with path, name, and optional type
            resource_var: Variable/alias holding the resource JSON

        Returns:
            SQL expression string (e.g., "fhirpath_text(resource, 'id') as patient_id")

        Example:
            >>> col = Column(path="id", name="patient_id")
            >>> gen.generate_column_expr(col, "t.resource")
            "fhirpath_text(t.resource, 'id') as patient_id"
        """
        self._validate_column_shape(column)

        # Resolve constants in path (%name_use -> 'official')
        resolved_path = self._resolve_path(column.path)

        # Root joins (fhir4ds extension): "<alias>."-prefixed paths route
        # FHIRPath evaluation to the joined table's resource column.
        resolved_path, resource_var = self._route_join_path(resolved_path, resource_var)
        if isinstance(resolved_path, _ViewColumnRef):
            return self._generate_view_column_expr(column, resolved_path.sql)

        # %rowIndex: 0-based row counter within the enclosing forEach context
        if resolved_path == "%rowIndex":
            quoted_name = _quote_column_identifier(column.name)
            declared_type = self._get_type_name(column.type)
            if (
                declared_type is not None
                and declared_type not in self._ROW_INDEX_COMPATIBLE_TYPE_NAMES
            ):
                raise ValidationError(
                    f"ViewDefinition column {column.name!r} path '%rowIndex' "
                    f"violates declared type {declared_type}; %rowIndex is an "
                    "integer-valued SQL-on-FHIR environment variable"
                )
            expr = row_index_expr
            sql_cast = self._get_row_index_sql_cast(column.type)
            if sql_cast:
                expr = f"TRY_CAST({expr} AS {sql_cast})"
            return f"{expr} as {quoted_name}"

        resolved_path, eval_resource_var = self._resolve_environment_path_context(
            resolved_path,
            resource_var,
            root_resource_var,
        )

        # A collection column is array-valued whatever the path
        # (SQL-on-FHIR v2 `column.collection`: "the column is a list of the
        # values"); the $this fast path below returns the focus itself, so a
        # collection $this is emitted by the shared collection branch.
        if column.collection:
            quoted_name = _quote_column_identifier(column.name)
            path_expr = self._fhirpath_expression_sql(resolved_path, row_index_expr)
            expr = f"fhirpath({eval_resource_var}, {path_expr})"
            sql_cast = self._get_collection_element_cast(column.type)
            if sql_cast:
                expr = f"list_transform({expr}, lambda _v: TRY_CAST(_v AS {sql_cast}))"
            guard = self._runtime_guard_condition(
                eval_resource_var,
                resolved_path,
                column,
                include_type_checks=runtime_type_guard and resolved_path != "$this",
                row_index_expr=row_index_expr,
            )
            expr = self._guard_case(expr, [(guard, self._runtime_error_message(column))])
            return f"{expr} as {quoted_name}"

        # When path is $this, the resource_var itself is the value.
        # This happens inside forEach where the unnested element IS the value
        # (e.g., forEach: "name.given" produces primitive strings).
        if resolved_path == "$this":
            udf_func = self._get_udf_for_type(column.type)
            quoted_name = _quote_column_identifier(column.name)
            udf_call = f"{udf_func}({eval_resource_var}, '$this')"
            expr = udf_call
            sql_cast = self._get_sql_cast(column.type)
            if sql_cast:
                expr = f"TRY_CAST({udf_call} AS {sql_cast})"
            elif udf_func == "fhirpath_json":
                # Non-collection JSON projection: the single element, not the
                # serialized collection (same rule as the path branch); the
                # focus itself is the fallback for an empty result and is
                # already a single JSON value.
                expr = (
                    f"COALESCE({self._single_json_value(udf_call)}, "
                    f"CAST({eval_resource_var} AS VARCHAR))"
                )
            elif udf_func == "fhirpath_text":
                expr = (
                    f"COALESCE({udf_call}, "
                    f"CAST({eval_resource_var} AS VARCHAR))"
                )
            guard = self._physical_json_type_guard_condition(
                eval_resource_var,
                "$this",
                column,
                row_index_expr=row_index_expr,
            )
            expr = self._guard_case(expr, [(guard, self._runtime_error_message(column))])
            return f"{expr} as {quoted_name}"

        udf_func = self._get_udf_for_type(column.type)
        sql_cast = self._get_sql_cast(column.type)

        path_expr = self._fhirpath_expression_sql(resolved_path, row_index_expr)
        quoted_name = _quote_column_identifier(column.name)

        udf_call = f"{udf_func}({eval_resource_var}, {path_expr})"
        # Cardinality is reported on its own (a multi-valued primitive path is
        # not a "non-primitive output"); the remaining guards share one message.
        # Each guard names ONE evaluation: the cardinality is the one
        # `fhirpath(...)` call the type guard does not make, so a passing row
        # costs cardinality + type + value (never a repeated type probe).
        cardinality_guard = self._cardinality_guard(
            eval_resource_var, path_expr, column
        )
        type_guard = self._runtime_guard_condition(
            eval_resource_var,
            resolved_path,
            column,
            include_type_checks=runtime_type_guard,
            include_cardinality=False,
            row_index_expr=row_index_expr,
        )
        expr = udf_call
        if sql_cast:
            expr = f"TRY_CAST({udf_call} AS {sql_cast})"
        elif udf_func == "fhirpath_text":
            # fhirpath_text returns '' for an empty FHIRPath collection. Per
            # SQL-on-FHIR v2, a non-collection column whose FHIRPath evaluates
            # to empty must surface as NULL, not empty string (see fn_join
            # spec tests: name.given.join(...) over a resource with no `name`
            # must produce NULL).
            expr = f"NULLIF({udf_call}, '')"
        elif udf_func == "fhirpath_json":
            expr = self._single_json_value(udf_call)
        expr = self._guard_case(expr, [
            (cardinality_guard, self._runtime_cardinality_message(column)),
            (type_guard, self._runtime_error_message(column)),
        ])
        return f"{expr} as {quoted_name}"

    def generate_columns(self, columns: List[Column], resource_var: str = "resource") -> str:
        """Generate comma-separated column expressions.

        Args:
            columns: List of column definitions
            resource_var: Variable/alias holding the resource JSON

        Returns:
            SQL column expressions, newline-separated with indentation

        Example:
            >>> cols = [Column(path="id", name="id"), Column(path="gender", name="gender")]
            >>> gen.generate_columns(cols, "t.resource")
            "fhirpath_text(t.resource, 'id') as id,\\n    fhirpath_text(t.resource, 'gender') as gender"
        """
        if not columns:
            return ""

        column_exprs = [
            self.generate_column_expr(col, resource_var)
            for col in columns
        ]
        return ",\n    ".join(column_exprs)

    def _collect_columns(self, selects: List[Select]) -> List[Column]:
        """Recursively collect all columns from select structures.

        Traverses nested select structures to find all column definitions.
        Sibling selects at the same level are all processed.

        Args:
            selects: List of Select structures to process

        Returns:
            List of all Column objects found
        """
        all_columns: List[Column] = []

        for select in selects:
            # Add direct columns from this select
            all_columns.extend(select.column)

            # Recursively collect from nested selects
            if select.select:
                all_columns.extend(self._collect_columns(select.select))

            # Recursively collect from unionAll branches
            if select.unionAll:
                all_columns.extend(self._collect_columns(select.unionAll))

        return all_columns

    # Built-in variables recognised by the SQL-on-FHIR v2 spec that do NOT
    # need to appear in the ViewDefinition's ``constants`` section.
    # Imported from the canonical definition in constants.py.
    from .constants import FHIRPATH_BUILTIN_VARIABLES as _BUILTIN_VARIABLES

    def _extract_constant_references(self, path: str) -> Set[str]:
        """Extract all constant references (%name) from a FHIRPath expression.

        Args:
            path: A FHIRPath expression that may contain constant references

        Returns:
            Set of constant names referenced in the path
        """
        return extract_constant_references(path)

    def _collect_all_paths(self, view_definition: ViewDefinition) -> List[str]:
        """Collect all FHIRPath expressions from a ViewDefinition.

        Gathers paths from:
        - Column definitions
        - forEach/forEachOrNull expressions
        - where clauses
        - Join conditions

        Args:
            view_definition: The ViewDefinition to extract paths from

        Returns:
            List of all FHIRPath expressions found
        """
        paths: List[str] = []

        # Collect from root-level where clauses
        for where in view_definition.where:
            if isinstance(where, dict) and isinstance(where.get("path"), str):
                paths.append(where["path"])

        # Recursively collect from selects
        def collect_from_selects(selects: List[Select]) -> None:
            for select in selects:
                # Column paths
                for column in select.column:
                    paths.append(column.path)

                # forEach and forEachOrNull
                if select.forEach:
                    paths.append(select.forEach)
                if select.forEachOrNull:
                    paths.append(select.forEachOrNull)

                # repeat paths
                if select.repeat:
                    paths.extend(select.repeat)

                # where clauses
                for where in select.where:
                    if isinstance(where, dict) and isinstance(where.get("path"), str):
                        paths.append(where["path"])

                # Nested selects
                if select.select:
                    collect_from_selects(select.select)

                # unionAll branches
                if select.unionAll:
                    collect_from_selects(select.unionAll)

        collect_from_selects(view_definition.select)

        # Collect from joins
        for join in view_definition.joins:
            for on_clause in join.on:
                if isinstance(on_clause, dict):
                    for key, value in on_clause.items():
                        if isinstance(value, str):
                            paths.append(value)

        return paths

    def _validate_constants(self, view_definition: ViewDefinition) -> None:
        """Validate that all constant references are defined.

        Checks all FHIRPath expressions in the ViewDefinition for constant
        references (%name) and verifies they are defined in vd.constants.

        Args:
            view_definition: The ViewDefinition to validate

        Raises:
            ValidationError: If any undefined constant is referenced
        """
        defined_constants: Set[str] = set()
        for const in view_definition.constants:
            if not isinstance(const, Constant):
                raise ValidationError("ViewDefinition.constant items must be Constant objects")
            try:
                validate_constant_fields(const.name, const.value, const.value_type)
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
            if const.name in defined_constants:
                raise ValidationError(
                    f"Duplicate constant name: {const.name}"
                )
            defined_constants.add(const.name)

        # Collect all paths and extract constant references
        all_paths = self._collect_all_paths(view_definition)

        undefined_refs: Set[str] = set()
        for path in all_paths:
            refs = self._extract_constant_references(path)
            # Find any references not in defined constants or built-ins
            undefined = refs - defined_constants - self._BUILTIN_VARIABLES
            undefined_refs.update(undefined)

        if undefined_refs:
            # Raise ValidationError with details about undefined constants
            undefined_list = sorted(undefined_refs)
            raise ValidationError(
                f"Undefined constant(s) referenced: {', '.join(undefined_list)}",
                details={"undefined_constants": undefined_list}
            )

    def _validate_fhirpath_syntax(self, view_definition: ViewDefinition) -> None:
        """Validate that ViewDefinition FHIRPath expressions parse."""
        for path in self._collect_all_paths(view_definition):
            if not path:
                continue
            try:
                parse_fhirpath(path, strict_mode=True)
            except Exception as exc:
                raise ValidationError(
                    f"Invalid FHIRPath expression: {path!r}",
                    details={"path": path, "error": str(exc)},
                ) from exc

    def _validate_where_shapes(self, view_definition: ViewDefinition) -> None:
        """Validate and normalize root/select where predicates."""
        def _normalize(where, path: str) -> List[dict]:
            try:
                return validate_where_conditions(where, path)
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc

        view_definition.where = _normalize(view_definition.where, "ViewDefinition.where")

        def _check_selects(selects: List[Select], path: str) -> None:
            for i, select in enumerate(selects):
                current_path = f"{path}[{i}]"
                select.where = _normalize(select.where, f"{current_path}.where")
                if select.select:
                    _check_selects(select.select, f"{current_path}.select")
                if select.unionAll:
                    _check_selects(select.unionAll, f"{current_path}.unionAll")

        _check_selects(view_definition.select, "ViewDefinition.select")

    # Known FHIR R4 array element names (max cardinality = *).
    # Loaded from resources/fhir_array_elements.json at module init.
    # Excludes ambiguous names that are predominantly scalar (code, type, location,
    # class, performerType, statusReason) to avoid false positives in heuristic checks.
    _FHIR_ARRAY_ELEMENTS = _load_fhir_array_elements()

    # Patterns that indicate singleton access (not returning multiple values)
    _SINGLETON_PATTERNS = [
        r'\.first\(\)',        # .first() - returns first element
        r'\[\d+\]',            # [0], [1] - numeric index access
        r'\[%[a-zA-Z_]',       # [%const] - constant-based index access
        r'\.single\(\)',       # .single() - returns single element
        r'\.last\(\)',         # .last() - returns last element
        r'\.where\(',          # .where() - filters to specific element
        r'\.ofType\(',         # .ofType() - filters by type
    ]

    # Patterns that indicate scalar result (even from array traversal)
    _SCALAR_RESULT_PATTERNS = [
        r'\.exists\(\)',       # .exists() - returns boolean
        r'\.empty\(\)',        # .empty() - returns boolean
        r'\.count\(\)',        # .count() - returns integer
        r'\.size\(\)',         # .size() - returns integer
        r'\.join\(',           # .join() - returns single string
        r'\.sum\(\)',          # .sum() - returns single number
        r'\.all\(',            # .all() - returns boolean
        r'\.any\(',            # .any() - returns boolean
        r'\.allTrue\(\)',      # .allTrue() - returns boolean
        r'\.allFalse\(\)',     # .allFalse() - returns boolean
        r'\.anyTrue\(\)',      # .anyTrue() - returns boolean
        r'\.anyFalse\(\)',     # .anyFalse() - returns boolean
    ]

    def _path_likely_returns_collection(self, path: str) -> bool:
        """Check if a FHIRPath expression likely returns multiple values.

        Uses heuristics to detect paths that traverse array elements
        without using singleton accessors like .first() or [n].

        Args:
            path: FHIRPath expression to check

        Returns:
            True if the path likely returns multiple values
        """
        # Check if path uses any singleton accessor pattern
        for pattern in self._SINGLETON_PATTERNS:
            if re.search(pattern, path):
                return False

        # Check if path ends with a scalar result function
        for pattern in self._SCALAR_RESULT_PATTERNS:
            if re.search(pattern, path):
                return False

        # Split path into segments
        segments = path.split('.')

        # Check if any segment matches a known array element
        for segment in segments:
            # Remove any function calls or qualifiers from the segment
            base_name = segment.split('(')[0].split('[')[0].strip()
            if base_name in self._FHIR_ARRAY_ELEMENTS:
                return True

        return False

    def _validate_collection_columns(self, view_definition: ViewDefinition) -> None:
        """Validate collection=false columns against multi-value paths.

        Per SQL-on-FHIR spec, collection=false columns cannot produce multiple
        values. This preflight uses heuristics to detect paths that traverse
        FHIR array elements without singleton accessors; runtime SQL guards
        enforce the rule for values that cannot be proven statically.

        In strict mode (strict_collection=True), raises ValidationError.
        In permissive mode (default), logs a warning and relies on runtime
        SQL guards.

        When columns are inside a forEach/forEachOrNull context, validation
        is skipped because paths are relative to unnested elements.

        Args:
            view_definition: The ViewDefinition to validate
        """
        def validate_select_columns(selects: List[Select], in_foreach: bool = False) -> None:
            for select in selects:
                current_in_foreach = in_foreach or bool(select.forEach) or bool(select.forEachOrNull) or bool(select.repeat)

                if not current_in_foreach:
                    for column in select.column:
                        if column.collection:
                            continue

                        if self._path_likely_returns_collection(column.path):
                            if self.strict_collection:
                                raise ValidationError(
                                    f"Column '{column.name}' has collection=false but path "
                                    f"'{column.path}' likely returns multiple values. "
                                    f"Either set collection=true or use a singleton accessor "
                                    f"(e.g., .first(), [0], .where())",
                                    details={
                                        "column_name": column.name,
                                        "path": column.path,
                                        "hint": "Set collection=true or use .first(), [n], or .where()"
                                    }
                                )
                            else:
                                _logger.warning(
                                    "Column '%s' has collection=false but path '%s' may "
                                    "return multiple values. Per the SQL-on-FHIR v2 "
                                    "spec, the runtime guard will raise an error if "
                                    "multiple values are actually produced. "
                                    "Set collection=true to return all values.",
                                    column.name, column.path,
                                )

                if select.select:
                    validate_select_columns(select.select, current_in_foreach)

                if select.unionAll:
                    validate_select_columns(select.unionAll, current_in_foreach)

        validate_select_columns(view_definition.select)

    def _validate_element_id_column_types(self, view_definition: ViewDefinition) -> None:
        """Reject element-ID column types naming a different resource.

        Per SQL-on-FHIR v2 ``column.type``, element-ID notation (e.g.
        ``Observation.referenceRange``) identifies a backbone element of the
        NAMED resource. A declaration whose leading resource segment differs
        from ``ViewDefinition.resource`` can never match the produced values,
        so the engine reports the type mismatch statically (spec: "Implementations
        should report an error if the returned type does not match the type set
        here"). Same-resource element-ID declarations keep the runtime
        cardinality-only guard because ``type().name`` cannot identify backbone
        element shapes portably.
        """

        def validate_select_columns(selects: List[Select]) -> None:
            for select in selects:
                for column in select.column:
                    declared = self._get_type_name(column.type)
                    if self._is_element_id_type(declared):
                        declared_resource = declared.split(".", 1)[0]
                        if declared_resource != view_definition.resource:
                            raise ValidationError(
                                f"Column '{column.name}' declares element-ID type "
                                f"'{declared}' but the view resource is "
                                f"'{view_definition.resource}'; the returned type "
                                "can never match this declaration."
                            )
                if select.select:
                    validate_select_columns(select.select)
                if select.unionAll:
                    validate_select_columns(select.unionAll)

        validate_select_columns(view_definition.select)

    def _validate_unique_column_names(self, view_definition: ViewDefinition) -> None:
        """Validate that column names are unique across the entire select tree.

        Per SQL-on-FHIR v2 spec, column names in a ViewDefinition's output
        must be unique across all selects — including siblings and parent-child
        relationships. Names within unionAll branches are expected to match
        (they contribute to the same UNION ALL output) and are not checked
        against siblings.

        Args:
            view_definition: The ViewDefinition to validate

        Raises:
            ValidationError: If duplicate column names are found
        """
        all_names: List[Tuple[str, str]] = []
        for i, sel in enumerate(view_definition.select):
            for j, (name, _, _) in enumerate(self._collect_select_output_schema(sel)):
                all_names.append((name, f"select[{i}].output[{j}]"))

        seen: dict[str, str] = {}
        duplicates: dict[str, List[str]] = {}
        for name, path in all_names:
            if name in seen:
                if name not in duplicates:
                    duplicates[name] = [seen[name]]
                duplicates[name].append(path)
            else:
                seen[name] = path

        if duplicates:
            dup_names = sorted(duplicates.keys())
            raise ValidationError(
                f"Duplicate column names across select tree: {dup_names}. "
                f"Column names must be unique per the SQL-on-FHIR v2 specification.",
                details={"duplicate_names": dup_names, "locations": duplicates}
            )

    def _validate_foreach_mutual_exclusion(self, selects: List[Select]) -> None:
        """Validate that no select uses both forEach and forEachOrNull.

        Per SQL-on-FHIR v2 spec, forEach, forEachOrNull, and repeat are
        mutually exclusive iteration mechanisms at the same select level.
        """
        def _check(sels: List[Select], path: str = "select") -> None:
            for i, sel in enumerate(sels):
                if sel.forEach and sel.forEachOrNull:
                    raise ValidationError(
                        f"{path}[{i}]: Both forEach and forEachOrNull specified "
                        "(they are mutually exclusive per the SQL-on-FHIR v2 specification)"
                    )
                if sel.repeat and sel.forEach:
                    raise ValidationError(
                        f"{path}[{i}]: Both repeat and forEach specified "
                        "(they are mutually exclusive per the SQL-on-FHIR v2 specification)"
                    )
                if sel.repeat and sel.forEachOrNull:
                    raise ValidationError(
                        f"{path}[{i}]: Both repeat and forEachOrNull specified "
                        "(they are mutually exclusive per the SQL-on-FHIR v2 specification)"
                    )
                if sel.select:
                    _check(sel.select, f"{path}[{i}].select")
                if sel.unionAll:
                    _check(sel.unionAll, f"{path}[{i}].unionAll")
        _check(selects)

    def _collect_branch_column_names(self, select: 'Select') -> List[str]:
        """Collect column names produced by a unionAll branch (non-recursive into unionAll).

        For branches that contain their own unionAll, take the columns from
        the first nested unionAll branch (they must all match per the spec).
        """
        return [name for name, _, _ in self._collect_branch_column_schema(select)]

    def _collect_select_non_union_schema(
        self,
        select: 'Select',
    ) -> List[Tuple[str, Optional[str], bool]]:
        """Collect columns produced outside a select's direct unionAll."""
        schema: List[Tuple[str, Optional[str], bool]] = []
        for col in select.column:
            schema.append((col.name, self._get_type_name(col.type), bool(col.collection)))
        for nested in select.select:
            schema.extend(self._collect_select_output_schema(nested))
        return schema

    def _collect_select_output_schema(
        self,
        select: 'Select',
    ) -> List[Tuple[str, Optional[str], bool]]:
        """Collect the effective output schema for a select rowset."""
        schema = self._collect_select_non_union_schema(select)
        if select.unionAll:
            schema.extend(self._collect_select_output_schema(select.unionAll[0]))
        return schema

    def _collect_branch_column_schema(
        self,
        select: 'Select',
    ) -> List[Tuple[str, Optional[str], bool]]:
        """Collect the branch output schema as name/type/collection triples."""
        return self._collect_select_output_schema(select)

    def _collect_non_union_column_names(self, selects: List['Select']) -> List[str]:
        """Collect names projected outside unionAll branch alternatives."""
        names: List[str] = []
        for select in selects:
            names.extend(name for name, _, _ in self._collect_select_non_union_schema(select))
        return names

    def _validate_union_branch_schema_names(
        self,
        branch_names: List[str],
        context_names: Set[str],
        path: str,
    ) -> None:
        """Validate a unionAll branch schema against its parent/sibling context."""
        seen: Set[str] = set()
        duplicate_branch_names: Set[str] = set()
        for name in branch_names:
            if name in seen:
                duplicate_branch_names.add(name)
            seen.add(name)

        context_collisions = set(branch_names) & context_names
        duplicates = sorted(duplicate_branch_names | context_collisions)
        if duplicates:
            raise ValidationError(
                f"{path}: Duplicate column names in unionAll output schema: "
                f"{duplicates}. Column names must be unique per the "
                f"SQL-on-FHIR v2 specification.",
                details={
                    "duplicate_names": duplicates,
                    "context_collisions": sorted(context_collisions),
                    "branch_duplicates": sorted(duplicate_branch_names),
                },
            )

    def _validate_union_all_columns(
        self,
        selects: List['Select'],
        path: str = "select",
        inherited_context: Optional[Set[str]] = None,
    ) -> None:
        """Validate that unionAll branches have identical column names in the same order.

        Per SQL-on-FHIR v2 spec, all branches of a unionAll must produce the
        same columns in the same order. The branch schema is also combined with
        sibling and parent columns that are projected into the same output row,
        so those names must not collide.
        """
        inherited_context = inherited_context or set()
        select_schemas = [self._collect_select_output_schema(sel) for sel in selects]
        select_name_sets = [
            {name for name, _, _ in schema}
            for schema in select_schemas
        ]

        for i, sel in enumerate(selects):
            sibling_context: Set[str] = set()
            for j, names in enumerate(select_name_sets):
                if j != i:
                    sibling_context.update(names)
            direct_context = {
                name for name, _, _ in self._collect_select_non_union_schema(sel)
            }
            branch_context = inherited_context | sibling_context | direct_context

            if sel.unionAll:
                reference_schema = self._collect_branch_column_schema(sel.unionAll[0])
                reference_names = [name for name, _, _ in reference_schema]
                for j, branch in enumerate(sel.unionAll):
                    branch_schema = self._collect_branch_column_schema(branch)
                    branch_names = [name for name, _, _ in branch_schema]
                    if j > 0 and branch_names != reference_names:
                        raise ValidationError(
                            f"{path}[{i}].unionAll: Branch {j} column names "
                            f"{branch_names} do not match branch 0 column names "
                            f"{reference_names}. All unionAll branches must produce "
                            f"identical columns in the same order."
                        )
                    if j > 0 and branch_schema != reference_schema:
                        raise ValidationError(
                            f"{path}[{i}].unionAll: Branch {j} column schema "
                            f"{branch_schema} does not match branch 0 column schema "
                            f"{reference_schema}. All unionAll branches must produce "
                            f"identical column names, FHIR types, and collection flags "
                            f"in the same order."
                        )
                    self._validate_union_branch_schema_names(
                        branch_names,
                        branch_context,
                        f"{path}[{i}].unionAll[{j}]",
                    )
                    self._validate_union_all_columns(
                        [branch],
                        f"{path}[{i}].unionAll[{j}]",
                        branch_context,
                    )
            if sel.select:
                child_context = inherited_context | sibling_context | {
                    col.name for col in sel.column
                }
                if sel.unionAll:
                    child_context.update(
                        name for name, _, _ in self._collect_branch_column_schema(sel.unionAll[0])
                    )
                self._validate_union_all_columns(
                    sel.select,
                    f"{path}[{i}].select",
                    child_context,
                )

    def _validate_where_paths(self, view_definition: 'ViewDefinition') -> None:
        """Validate that where clause paths can evaluate to boolean.

        Per SQL-on-FHIR v2 spec, where paths must resolve to boolean values.
        Compound property paths (e.g., name.family) without boolean operators
        are clearly non-boolean and should be rejected. Single-segment paths
        (e.g., active) may refer to boolean elements and are allowed through.
        """
        boolean_indicators = {'=', '!=', '<', '>', '<=', '>=', 'and', 'or', 'not',
                              'contains', 'in', 'exists', 'empty', 'is', 'as',
                              'matches', 'startsWith', 'endsWith', 'hasValue',
                              'true', 'false', '~', '!~'}

        def _is_clearly_non_boolean(path: str) -> bool:
            """Return True if the path clearly cannot resolve to boolean."""
            tokens = set(path.split())
            # Has boolean indicators or function calls → could be boolean
            if tokens & boolean_indicators or '(' in path:
                return False
            # Compound property path (contains dots) → likely non-boolean
            # e.g., "name.family" is a string path
            if '.' in path:
                return True
            # Single segment (e.g., "active") → might be a boolean element
            return False

        def _check_where(selects: List['Select'], path: str = "select") -> None:
            for i, sel in enumerate(selects):
                if sel.where:
                    for w in sel.where:
                        wp = w.get("path", "") if isinstance(w, dict) else ""
                        if wp and _is_clearly_non_boolean(wp):
                            raise ValidationError(
                                f"{path}[{i}].where: Path '{wp}' does not appear "
                                f"to resolve to a boolean value"
                            )
                if sel.select:
                    _check_where(sel.select, f"{path}[{i}].select")
                if sel.unionAll:
                    _check_where(sel.unionAll, f"{path}[{i}].unionAll")

        # Check root-level where
        if hasattr(view_definition, 'where') and view_definition.where:
            for w in view_definition.where:
                wp = w.get("path", "") if isinstance(w, dict) else ""
                if wp and _is_clearly_non_boolean(wp):
                    raise ValidationError(
                        f"Root where: Path '{wp}' does not appear "
                        f"to resolve to a boolean value"
                    )

        _check_where(view_definition.select)

    def _where_condition_sql(
        self,
        resource_var: str,
        path_expr: str,
    ) -> str:
        """Return SQL that only accepts a singleton FHIRPath Boolean true."""
        return f"fhirpath_json({resource_var}, {path_expr}) = '[true]'"

    def _next_alias(self, path: str) -> str:
        """Generate a unique SQL alias for a forEach/forEachOrNull unnested element."""
        base = path.replace("/", ".").split(".")[-1] if path else "elem"
        base = "".join(c if c.isascii() and (c.isalnum() or c == "_") else "_" for c in base)
        # The alias is emitted unquoted in many places, so it must start with
        # an ASCII letter: a path segment after the last "." can start with a
        # digit (`component.where(valueQuantity.value > 1.5)` -> "5)").
        if not re.match(r"[A-Za-z]", base):
            base = f"path{base}"
        alias = f"{base}_elem_{self._alias_counter}"
        self._alias_counter += 1
        return alias

    # ------------------------------------------------------------------
    # Pipelined unnest chain lowering (replaces correlated LATERAL joins).
    #
    # Each iterator appends two nested-FROM subqueries:
    #   step 1 (compute):  SELECT src.*, TRY_CAST(fhirpath_json(<bind>, path) AS JSON[]) AS <js>
    #   step 2 (expand):   SELECT src.*, unnest(<elems CASE>) AS <alias>,
    #                              unnest(<idx CASE>) AS <alias>__row_index
    # DuckDB plans this as a streaming SEQ_SCAN -> PROJECTION -> UNNEST
    # pipeline (no DELIM/HASH join, no per-row re-evaluation), preserving
    # document order with flat memory. See test_unnest_large_collections.py
    # and .temp/qa/unnest-fix/ for the measured matrix.
    # ------------------------------------------------------------------

    @staticmethod
    def _chain_src_expr(levels: int) -> str:
        """Source table reference for the level being built.

        Levels alternate compute/expand steps; both are plain nested
        subqueries so ``src`` is always the previous parenthesized SELECT.
        """
        return "src"  # alias of the previous level in the FROM clause

    def _chain_foreach(
        self,
        chain: _ChainState,
        bind_var: str,
        path_expr: str,
        alias: str,
        is_foreachornull: bool,
        null_preserve_var: Optional[str] = None,
    ) -> None:
        """Append the compute+expand levels for one forEach/forEachOrNull.

        The element array is computed ONCE per parent row at the compute
        level; the expand level zips ``unnest(elems)`` with
        ``unnest(range(len(js)))`` in lockstep.

        Null semantics (Process(S, N)):
        - forEach over an empty lambda collection: 0 rows (unnest of NULL/[]).
        - forEachOrNull over an empty lambda collection: exactly one NULL row:
          ``[NULL::JSON]`` / ``[0]::BIGINT[]`` singletons via CASE.
        - forEach nested under an enclosing forEachOrNull (null_preserve_var
          set): when the enclosing alias IS NULL, expand the same single
          NULL row so the parent's null row survives step 3.
        """
        js_col = f"__js_{self._alias_counter}"
        elems_expr: str
        idx_expr: str
        if is_foreachornull:
            elems_expr = (
                f"CASE WHEN len({js_col}) > 0 THEN {js_col} "
                f"ELSE [CAST(NULL AS JSON)] END"
            )
            idx_expr = (
                f"CASE WHEN len({js_col}) > 0 THEN range(len({js_col})) "
                f"ELSE [0]::BIGINT[] END"
            )
        elif null_preserve_var is not None:
            elems_expr = (
                f"CASE WHEN {null_preserve_var} IS NULL "
                f"THEN [CAST(NULL AS JSON)] ELSE {js_col} END"
            )
            idx_expr = (
                f"CASE WHEN {null_preserve_var} IS NULL "
                f"THEN [0]::BIGINT[] ELSE range(len({js_col})) END"
            )
        else:
            elems_expr = js_col
            idx_expr = f"range(len({js_col}))"

        steps = chain.steps
        steps.append({
            "kind": "foreach",
            "js_col": js_col,
            "compute_bind": bind_var,
            "compute_path": path_expr,
            "elems": elems_expr,
            "idx": idx_expr,
            "alias": alias,
        })
        # The iterator's element alias becomes the resource var carried into
        # subsequent levels via src.*.
        chain.push_level()

    def _chain_repeat(
        self,
        chain: _ChainState,
        resolved_paths: list,
        bind_var: str,
        alias: str,
        null_preserve_var: Optional[str] = None,
    ) -> None:
        """Append the expand level for one ``repeat`` traversal.

        ``fhirpath_repeat`` already returns the element list; a single
        unnest level zips elements with their ordinals. Null semantics
        mirror forEach (null_preserve_var keeps the parent NULL row).
        """
        import json as _json
        paths_literal = _json.dumps(resolved_paths).replace("'", "''")
        arr_expr = f"fhirpath_repeat({bind_var}, '{paths_literal}')"
        elems_expr: str
        idx_expr: str
        if null_preserve_var is not None:
            elems_expr = (
                f"CASE WHEN {null_preserve_var} IS NULL "
                f"THEN [CAST(NULL AS JSON)] ELSE {arr_expr} END"
            )
            idx_expr = (
                f"CASE WHEN {null_preserve_var} IS NULL "
                f"THEN [0]::BIGINT[] ELSE range(len({arr_expr})) END"
            )
        else:
            elems_expr = arr_expr
            idx_expr = f"range(len({arr_expr}))"

        steps = chain.steps
        steps.append({
            "kind": "repeat",
            "elems": elems_expr,
            "idx": idx_expr,
            "alias": alias,
            "null_preserve_var": null_preserve_var,
        })
        chain.push_level()

    def _process_selects(
        self,
        selects: List[Select],
        resource_var: str,
        null_preserve_var: Optional[str] = None,
        runtime_type_guard: bool = True,
        root_resource_var: Optional[str] = None,
        row_index_expr: str = "0",
        foreachornull_aliases: Optional[List[str]] = None,
        foreachornull_wrapper_ids: Optional[List[object]] = None,
        chain: Optional[_ChainState] = None,
    ) -> Tuple[List[str], List[str], List[str]]:
        """Recursively process a list of Select structures.

        Traverses nested selects, tracking the resource variable in scope for
        each forEach/forEachOrNull context and collecting WHERE conditions.
        unionAll branches are NOT processed here — they are handled in generate().

        When ``chain`` is provided (iterator-bearing queries), each iterator
        appends pipelined subquery levels to the chain instead of emitting
        correlated LATERAL join fragments (the O(N x payload) lowering — see
        test_unnest_large_collections.py). Columns/wheres are recorded at
        their defining level for per-level projection.

        Args:
            selects: List of Select structures to process
            resource_var: Current resource variable expression
            null_preserve_var: If set, all WHERE conditions are wrapped with
                ``({var} IS NULL OR ...)`` to preserve NULL rows from an
                enclosing forEachOrNull context.
            foreachornull_aliases: Optional list to receive the aliases of
                forEachOrNull unnests emitted anywhere in this select tree
                (recursed into nested selects), in emission order.
            foreachornull_wrapper_ids: Optional list to receive, in lockstep
                with ``foreachornull_aliases``, the ``_union_origin_id`` marker
                of each forEachOrNull select (None when it is not a union
                expansion wrapper copy).
                Callers building unionAll branches use these paired lists to
                suppress the null-preserved row in non-first branches per spec
                Process(S, N) step 3 (one null row total when the wrapper
                forEachOrNull is empty) — at ANY nesting depth.
            chain: Chain state for the pipelined lowering (None = legacy
                lateral path for iterator-free queries).

        Returns:
            Tuple of (column_exprs, join_clauses, where_conditions) — for the
            chain path, columns are returned in original authored order for
            the OUTER projection while joins stay empty (levels carry them).
        """
        column_exprs: List[str] = []
        join_clauses: List[str] = []
        where_conditions: List[str] = []
        root_resource_var = root_resource_var or resource_var

        for select in selects:
            current_var = resource_var
            in_foreach_or_null = False
            current_runtime_type_guard = runtime_type_guard
            current_row_index_expr = row_index_expr

            # Establish a repeat context (recursive UDF traversal). When
            # enclosed by a forEachOrNull so the parent's NULL row survives
            # per Process(S, N) step 3, thread null_preserve_var so the
            # repeat does not eliminate the preserved NULL row.
            if select.repeat:
                resolved_paths = [self._resolve_path(p) for p in select.repeat]
                alias = self._next_alias("repeat")
                if chain is not None:
                    self._chain_repeat(
                        chain, resolved_paths, current_var, alias,
                        null_preserve_var=null_preserve_var,
                    )
                else:
                    # Deprecated legacy lateral path (public union.py compat
                    # surface only; the main generator always uses the chain).
                    join_clauses.append(
                        generate_repeat_unnest(
                            resolved_paths,
                            current_var,
                            alias,
                            null_preserve_var=null_preserve_var,
                        )
                    )
                current_var = alias
                current_runtime_type_guard = False
                current_row_index_expr = f"COALESCE({alias}__row_index, 0)"

            # Establish a new forEach context (pipelined unnest level, or
            # null-preserving form when enclosed by a forEachOrNull so the
            # parent's NULL row survives per Process(S, N) step 3 — but only
            # when the enclosing forEachOrNull's foci is itself empty).
            if select.forEach:
                resolved_foreach = self._resolve_path(select.forEach)
                resolved_foreach, foreach_var = self._resolve_environment_path_context(
                    resolved_foreach,
                    current_var,
                    root_resource_var,
                )
                alias = self._next_alias(resolved_foreach)
                foreach_path_expr = self._fhirpath_expression_sql(
                    resolved_foreach,
                    current_row_index_expr,
                )
                if chain is not None:
                    self._chain_foreach(
                        chain, foreach_var, foreach_path_expr, alias,
                        is_foreachornull=False,
                        null_preserve_var=null_preserve_var,
                    )
                else:
                    # Deprecated legacy lateral path (union.py compat only).
                    join_clauses.append(
                        generate_foreach_unnest(
                            resolved_foreach,
                            foreach_var,
                            alias,
                            foreach_path_expr,
                            null_preserve_var=null_preserve_var,
                        )
                    )
                current_var = alias
                current_runtime_type_guard = False
                current_row_index_expr = f"COALESCE({alias}__row_index, 0)"
            elif select.forEachOrNull:
                resolved_foreach = self._resolve_path(select.forEachOrNull)
                resolved_foreach, foreach_var = self._resolve_environment_path_context(
                    resolved_foreach,
                    current_var,
                    root_resource_var,
                )
                alias = self._next_alias(resolved_foreach)
                foreach_path_expr = self._fhirpath_expression_sql(
                    resolved_foreach,
                    current_row_index_expr,
                )
                if chain is not None:
                    self._chain_foreach(
                        chain, foreach_var, foreach_path_expr, alias,
                        is_foreachornull=True,
                    )
                else:
                    # Deprecated legacy lateral path (union.py compat only).
                    join_clauses.append(
                        generate_foreachornull_unnest(
                            resolved_foreach,
                            foreach_var,
                            alias,
                            foreach_path_expr,
                        )
                    )
                current_var = alias
                in_foreach_or_null = True
                if foreachornull_aliases is not None:
                    foreachornull_aliases.append(alias)
                if foreachornull_wrapper_ids is not None:
                    foreachornull_wrapper_ids.append(
                        getattr(select, "_union_origin_id", None)
                    )
                current_runtime_type_guard = False
                current_row_index_expr = f"COALESCE({alias}__row_index, 0)"

            # Columns project at their defining level (parent scope before
            # deeper iterators expand) and are collected in authored order
            # for the outer projection. Iterator-free queries keep the flat
            # legacy assembly (chain is None there).
            level = chain.levels[-1] if chain is not None else None
            for col in select.column:
                col_expr = self.generate_column_expr(
                    col,
                    current_var,
                    runtime_type_guard=current_runtime_type_guard,
                    root_resource_var=root_resource_var,
                    row_index_expr=current_row_index_expr,
                )
                column_exprs.append(col_expr)
                if chain is not None:
                    # Per-level projection: evaluate the column ONCE at its
                    # defining level under a private carried alias; the outer
                    # projection references the carried value (evaluating the
                    # raw expression at the outer level would re-parse parent
                    # iterator elements per child row - the O(N x payload)
                    # pathology in projection form).
                    carried = f"__col_{col.name}"
                    chain.ordered_outputs.append((col.name, carried))
                    quoted_name = _quote_column_identifier(col.name)
                    suffix = f" as {quoted_name}"
                    if col_expr.endswith(suffix):
                        col_expr = col_expr[: -len(suffix)]
                    level.columns.append(f"{col_expr} AS {carried}")

            # WHERE conditions use the current context variable.
            # For forEachOrNull contexts, NULL rows (absent path) must be
            # preserved — wrap the condition so NULLs pass through.
            for w in select.where:
                path = w.get("path", "") if isinstance(w, dict) else ""
                if path:
                    resolved = self._resolve_path(path)
                    # Join-prefixed paths must route to the joined table's
                    # resource, exactly like root `where` and column paths do.
                    # Without this the alias is evaluated against the BASE
                    # resource, where it does not exist: the predicate silently
                    # evaluates to empty and drops every row.
                    resolved, where_var = self._route_join_path(
                        resolved, current_var
                    )
                    resolved, where_var = self._resolve_environment_path_context(
                        resolved,
                        where_var,
                        root_resource_var,
                    )
                    path_expr = self._fhirpath_expression_sql(
                        resolved,
                        current_row_index_expr,
                    )
                    cond = self._where_condition_sql(where_var, path_expr)
                    if in_foreach_or_null:
                        cond = f"({current_var} IS NULL OR {cond})"
                    elif null_preserve_var:
                        # Nested inside an enclosing forEachOrNull — preserve
                        # NULL rows by guarding against the null variable.
                        cond = f"({null_preserve_var} IS NULL OR {cond})"
                    where_conditions.append(cond)
                    if level is not None:
                        level.wheres.append(cond)

            # Recurse into nested selects passing the current forEach context down
            if select.select:
                # Propagate the null-preservation variable: if we're inside
                # a forEachOrNull, nested WHERE conditions must also be
                # wrapped to preserve NULL rows.
                nested_null_var = null_preserve_var
                if in_foreach_or_null:
                    nested_null_var = current_var
                sub_cols, sub_joins, sub_where = self._process_selects(
                    select.select,
                    current_var,
                    nested_null_var,
                    current_runtime_type_guard,
                    root_resource_var,
                    current_row_index_expr,
                    foreachornull_aliases=foreachornull_aliases,
                    foreachornull_wrapper_ids=foreachornull_wrapper_ids,
                    chain=chain,
                )
                column_exprs.extend(sub_cols)
                join_clauses.extend(sub_joins)
                where_conditions.extend(sub_where)

        return column_exprs, join_clauses, where_conditions

    def _has_union_all(self, selects: List[Select]) -> bool:
        """Check if any select in the list contains a unionAll."""
        return any(s.unionAll for s in selects)

    @staticmethod
    def _select_tree_has_iterator(selects: List[Select]) -> bool:
        """True when any select in the tree carries an iterator directive."""
        for s in selects:
            if s.forEach or s.forEachOrNull or s.repeat:
                return True
            if s.select and SQLGenerator._select_tree_has_iterator(s.select):
                return True
            if s.unionAll and SQLGenerator._select_tree_has_iterator(s.unionAll):
                return True
        return False

    def _assemble_chain(
        self,
        chain: "_ChainState",
        steps: list,
        table_name: str,
        root_join_clauses: Optional[List[str]],
        resource_type_filter: Optional[str],
    ) -> str:
        """Assemble the pipelined subquery chain into one nested SELECT.

        Layout (inside-out):

        ::

            (SELECT t.resource AS root_res, <base cols> FROM <table> t
             <root joins> WHERE <resourceType + root wheres>) lambda src: per iterator step k (compute + expand nested SELECTs)
            -> final outer SELECT <authored column order> FROM (...) q

        Levels carry every prior column via ``src.*`` so aliases stay
        referenceable at deeper levels (per-level projection keeps parent
        elements from being re-parsed per child row).
        """
        # Base subquery: the root resource plus any base-level columns.
        base_level = chain.levels[0]
        base_parts = [f"SELECT\n    {self.table_alias}.resource AS __root_res"]
        if base_level.columns:
            base_parts.append(",\n    " + ",\n    ".join(base_level.columns))
        base_parts.append(f"\nFROM {table_name} {self.table_alias}")
        if root_join_clauses:
            base_parts.extend(root_join_clauses)
        base_wheres = []
        if resource_type_filter:
            base_wheres.append(resource_type_filter)
        base_wheres.extend(base_level.wheres)
        if base_wheres:
            base_parts.append("WHERE " + "\n  AND ".join(base_wheres))
        base_sql = "(" + "\n".join(base_parts) + ")"

        # Each iterator appends a compute subquery (fhirpath_json evaluated
        # once per parent row) plus an expand subquery (zipped unnest).
        # DuckDB does not allow a WHERE to reference UNNEST aliases defined
        # in the same SELECT, so level wheres (which reference this level's
        # iterator alias) wrap the expand subquery in a filter step.
        current = base_sql
        for i, step in enumerate(steps):
            level = chain.levels[i + 1]
            lvl_wheres = list(level.wheres)
            alias = step["alias"]
            if alias in chain.suppress_aliases:
                lvl_wheres.append(f"{alias} IS NOT NULL")
            src_ref = f"{current} AS src"
            if step["kind"] == "foreach":
                js_col = step["js_col"]
                compute_sql = (
                    f"(SELECT src.*, TRY_CAST(fhirpath_json({step['compute_bind']}, "
                    f"{step['compute_path']}) AS JSON[]) AS {js_col}\nFROM {src_ref})"
                )
                src_ref2 = f"{compute_sql} AS src"
                expand_cols = ["src.*"]
                expand_cols.append(f"unnest({step['elems']}) AS {step['alias']}")
                expand_cols.append(f"unnest({step['idx']}) AS {step['alias']}__row_index")
                expand_sql = (
                    f"(SELECT {', '.join(expand_cols)}\nFROM {src_ref2})"
                )
                if level.columns:
                    # Settle step: level columns reference this level's
                    # unnest alias, which DuckDB forbids in the same SELECT
                    # as the unnest itself; project them one level up.
                    expand_sql = (
                        f"(SELECT src.*,\n    " + ",\n    ".join(level.columns)
                        + f"\nFROM {expand_sql} AS src)"
                    )
            else:  # repeat
                expand_cols = ["src.*"]
                expand_cols.append(f"unnest({step['elems']}) AS {step['alias']}")
                expand_cols.append(f"unnest({step['idx']}) AS {step['alias']}__row_index")
                expand_sql = (
                    f"(SELECT {', '.join(expand_cols)}\nFROM {src_ref})"
                )
                if level.columns:
                    expand_sql = (
                        f"(SELECT src.*,\n    " + ",\n    ".join(level.columns)
                        + f"\nFROM {expand_sql} AS src)"
                    )
            if lvl_wheres:
                expand_sql = (
                    f"(SELECT src.* FROM {expand_sql} AS src"
                    + "\nWHERE " + "\n  AND ".join(lvl_wheres)
                    + ")"
                )
            current = expand_sql

        # Outer projection in authored column order: reference the carried
        # per-level values (computed once at their defining level) and
        # re-alias them to their official output names.
        final_cols = [f'q."{carried}" AS "{name}"' for name, carried in chain.ordered_outputs]
        return f"SELECT\n    {', '.join(final_cols)}\nFROM {current} AS q"

    def _build_single_query(
        self,
        selects: List[Select],
        table_name: str,
        base_resource_var: str,
        root_where: List[dict],
        foreachornull_aliases: Optional[List[str]] = None,
        foreachornull_wrapper_ids: Optional[List[object]] = None,
        root_join_clauses: Optional[List[str]] = None,
        base_type_filter_in_from: bool = False,
    ) -> str:
        """Build a single SELECT query from a list of non-unionAll selects.

        ``base_type_filter_in_from`` means the caller already restricted the
        base relation to the ViewDefinition's resource type (the shared
        source_table is wrapped in a filtered subquery), so the resourceType
        predicate must NOT be re-applied as a WHERE row filter. That matters
        for ``right``/``full`` root joins: their unmatched joined rows have a
        NULL base resource, and a WHERE resourceType predicate would drop them,
        silently degrading the join to an inner one.
        """
        if not base_type_filter_in_from:
            base_type_filter_in_from = getattr(
                self, "_base_type_filter_in_from", False
            )
        use_chain = self._select_tree_has_iterator(selects)
        # Chain lowering carries the root resource through the subquery
        # chain under a fixed column name, so all generated fragments
        # (iterator compute steps, root-routed columns/wheres) must bind to
        # that name from the start.
        effective_base_var = "__root_res" if use_chain else base_resource_var
        chain = _ChainState(self.table_alias) if use_chain else None
        column_exprs, join_clauses, where_conditions = self._process_selects(
            selects,
            effective_base_var,
            root_resource_var=effective_base_var,
            foreachornull_aliases=foreachornull_aliases,
            foreachornull_wrapper_ids=foreachornull_wrapper_ids,
            chain=chain,
        )

        if not column_exprs:
            return "SELECT NULL WHERE FALSE"

        for w in root_where:
            path = w.get("path", "") if isinstance(w, dict) else ""
            if path:
                resolved = self._resolve_path(path)
                # View-target join columns inside a where clause: textual
                # substitution of '<alias>.<column>' tokens with quoted SQL
                # column references (S6a bound: view-column vs literal
                # comparisons; the base-side routing below handles pure
                # base-resource expressions).
                view_hit = False
                for alias in self._view_join_aliases:
                    if f"{alias}." in resolved:
                        def _col_sub(m, alias=alias):
                            validate_sql_name(m.group(1), "Join view column reference")
                            return f'"{alias}"."{m.group(1)}"'
                        resolved = re.sub(
                            rf"\b{re.escape(alias)}\.([A-Za-z_][A-Za-z0-9_]*)",
                            _col_sub,
                            resolved,
                        )
                        view_hit = True
                if view_hit:
                    # Mixed view+base expressions are rejected at generation
                    # (typed): the S6a bound supports view-column vs LITERAL
                    # comparisons. A bare base operand cannot be compiled as
                    # FHIRPath alongside raw SQL column refs, and emitting it
                    # verbatim would produce an opaque binder error (or worse,
                    # resolve against an unrelated flat column) at execution.
                    remainder = re.sub(
                        rf'"{re.escape(alias)}"\."[A-Za-z_][A-Za-z0-9_]*"', "", resolved
                    ).strip(" =<>!'\"")
                    if re.search(r"[A-Za-z_][A-Za-z0-9_.]*\.[A-Za-z_]", remainder) or re.match(
                        r"^[A-Za-z_][A-Za-z0-9_.]*$", remainder.strip()
                    ):
                        raise ValidationError(
                            f"Where expression '{path}' mixes view-join columns "
                            "with base-resource paths; the S6a bound supports "
                            "view-column vs literal comparisons only"
                        )
                    where_conditions.append(resolved)
                    continue
                resolved, where_var = self._route_join_path(resolved, effective_base_var)
                resolved, where_var = self._resolve_environment_path_context(
                    resolved,
                    where_var,
                    effective_base_var,
                )
                path_expr = self._fhirpath_expression_sql(resolved, "0")
                cond = self._where_condition_sql(where_var, path_expr)
                where_conditions.append(cond)
                if chain is not None:
                    chain.levels[0].wheres.append(cond)

        if use_chain:
            resource_type_filter = None
            if (
                self._source_table is not None
                and not base_type_filter_in_from
                and hasattr(self, '_current_resource_type')
            ):
                resource_type_filter = (
                    f"json_extract_string({self.table_alias}.resource, '$.resourceType') = "
                    f"'{self._current_resource_type}'"
                )
            # Stash the chain + filter so the union-branch caller can
            # re-assemble with null-row suppression applied at the defining
            # level (see _generate_single_resource).
            self._pending_chain = chain
            self._pending_chain_filter = resource_type_filter
            return self._assemble_chain(
                chain,
                chain.steps,
                table_name,
                root_join_clauses,
                resource_type_filter,
            )

        columns_sql = ",\n    ".join(column_exprs)
        from_sql = f"FROM {table_name} {self.table_alias}"

        # When using a shared source_table, filter by resourceType
        if (
            self._source_table is not None
            and not base_type_filter_in_from
            and hasattr(self, '_current_resource_type')
        ):
            where_conditions.insert(
                0,
                f"json_extract_string({self.table_alias}.resource, '$.resourceType') = "
                f"'{self._current_resource_type}'"
            )

        parts = [f"SELECT\n    {columns_sql}", from_sql]
        parts.extend(root_join_clauses or [])
        parts.extend(join_clauses)
        if where_conditions:
            parts.append("WHERE " + "\n  AND ".join(where_conditions))

        return "\n".join(parts)

    def _build_union_all_query(
        self,
        union_select: Select,
        sibling_selects: List[Select],
        table_name: str,
        base_resource_var: str,
        root_where: List[dict],
    ) -> str:
        """Build a UNION ALL query from a select containing unionAll branches.

        Each unionAll branch becomes a separate SELECT joined by UNION ALL.
        Sibling selects (columns at the same level) are included in each branch.

        If the union_select itself has forEach/forEachOrNull, that unnest context
        wraps each branch so branch paths resolve relative to the unnested element.
        """
        has_parent_context = bool(
            union_select.forEach or union_select.forEachOrNull
            or union_select.repeat
            or union_select.column or union_select.select
            or union_select.where
        )

        branch_sqls = []

        for branch in union_select.unionAll:
            if has_parent_context:
                # Wrap the branch inside the parent's forEach/repeat context so that
                # the branch's paths resolve relative to the unnested element.
                wrapper = Select(
                    forEach=union_select.forEach,
                    forEachOrNull=union_select.forEachOrNull,
                    repeat=union_select.repeat,
                    column=list(union_select.column),
                    select=list(union_select.select or []) + [branch],
                    where=list(union_select.where or []),
                )
                branch_selects = list(sibling_selects) + [wrapper]
            else:
                branch_selects = list(sibling_selects) + [branch]

            # Check for nested unionAll (recursive)
            if branch.unionAll:
                nested_siblings = list(sibling_selects)
                if has_parent_context:
                    # Push parent context as a sibling for nested union
                    parent_ctx = Select(
                        forEach=union_select.forEach,
                        forEachOrNull=union_select.forEachOrNull,
                        repeat=union_select.repeat,
                        column=list(union_select.column),
                        select=list(union_select.select or []),
                        where=list(union_select.where or []),
                    )
                    nested_siblings.append(parent_ctx)
                branch_sql = self._build_union_all_query(
                    branch, nested_siblings,
                    table_name, base_resource_var, root_where
                )
            else:
                branch_sql = self._build_single_query(
                    branch_selects, table_name, base_resource_var, root_where
                )
            branch_sqls.append(branch_sql)

        return "\nUNION ALL\n".join(branch_sqls)

    def _generate_multi_resource_union(self, view_definition: ViewDefinition) -> str:
        """Generate UNION ALL query across multiple resource types.

        When resource is a list (e.g., ["Patient", "Practitioner"]),
        generates a separate query for each type and combines with UNION ALL.

        Args:
            view_definition: ViewDefinition with list resource field

        Returns:
            UNION ALL SQL combining queries for each resource type
        """
        from dataclasses import replace
        queries = []
        for res_type in view_definition.resource:
            single_vd = replace(view_definition, resource=res_type)
            self._alias_counter = 0
            queries.append(self._generate_single_resource(single_vd))
        return "\nUNION ALL\n".join(queries)

    def _hoist_nested_unions(self, selects: List[Select]) -> List[Select]:
        """Hoist nested unionAll to the parent level.

        When a select has a nested select containing unionAll, the UNION ALL
        branches cannot be handled by ``_process_selects`` (which returns a
        flat tuple of cols/joins/wheres). This transformation lifts nested
        unionAll up by replicating the parent context for each branch, so
        ``_generate_single_resource`` can handle them at the top level via
        ``_build_union_all_query``.

        SQL-on-FHIR v2 models both ``select.select`` and ``select.unionAll`` as
        recursive references to ``ViewDefinition.select``. Nested unions inherit
        any parent context, including the default ``$this`` context when no
        forEach/forEachOrNull/repeat is present.
        """
        result: List[Select] = []
        for s in selects:
            # Recursively hoist in sub-selects first
            if s.select:
                s = copy.copy(s)
                s.select = self._hoist_nested_unions(list(s.select))
            # Recursively hoist inside unionAll branches too
            if s.unionAll:
                s = copy.copy(s)
                s.unionAll = self._hoist_nested_unions(list(s.unionAll))

            # Check if this select has a nested select child that contains
            # unionAll. The parent context may be an explicit iterator or the
            # implicit default $this context.
            if s.select:
                nested_unions = [sub for sub in s.select if sub.unionAll]
                if nested_unions:
                    nested_regular = [sub for sub in s.select if not sub.unionAll]
                    # For each nested unionAll, hoist its branches
                    for nu in nested_unions:
                        branches = []
                        for branch in nu.unionAll:
                            # Replicate parent context for each branch
                            hoisted = Select(
                                forEach=s.forEach,
                                forEachOrNull=s.forEachOrNull,
                                repeat=s.repeat,
                                column=list(s.column),
                                select=list(nested_regular) + [branch],
                                where=list(s.where),
                            )
                            branches.append(hoisted)
                        # Replace the original select with a unionAll wrapper
                        result.append(Select(unionAll=branches))
                    continue

            result.append(s)
        return result

    def _copy_select_for_union_expansion(
        self,
        select: Select,
        *,
        nested_selects: Optional[List[Select]] = None,
        union_all: Optional[List[Select]] = None,
    ) -> Select:
        copied = copy.copy(select)
        copied.column = list(select.column)
        copied.select = list(select.select if nested_selects is None else nested_selects)
        copied.unionAll = list(select.unionAll if union_all is None else union_all)
        copied.where = list(select.where)
        copied.repeat = list(select.repeat) if select.repeat is not None else None
        return copied

    def _expand_select_unions(self, select: Select) -> List[List[Select]]:
        """Expand unionAll nodes into branch alternatives that compose as selects."""
        if select.unionAll:
            has_parent_context = bool(
                select.forEach or select.forEachOrNull or select.repeat
                or select.column or select.select or select.where
            )
            alternatives: List[List[Select]] = []
            for branch in select.unionAll:
                if has_parent_context:
                    wrapper = Select(
                        forEach=select.forEach,
                        forEachOrNull=select.forEachOrNull,
                        repeat=list(select.repeat) if select.repeat is not None else None,
                        column=list(select.column),
                        select=list(select.select) + [branch],
                        where=list(select.where),
                    )
                    # Tag replicated wrappers with the identity of the
                    # union-owning select so that null-row suppression can
                    # distinguish union wrapper copies (which must emit the
                    # spec-mandated null row exactly once across all
                    # branches) from independent sibling selects that merely
                    # repeat the same forEachOrNull path (each emits its own
                    # null row per Process(S, N) step 3).
                    wrapper._union_origin_id = id(select)  # type: ignore[attr-defined]
                    alternatives.extend(self._expand_select_unions(wrapper))
                else:
                    alternatives.extend(self._expand_select_unions(branch))
            return alternatives or [[]]

        if not select.select:
            return [[self._copy_select_for_union_expansion(select, union_all=[])]]

        alternatives = []
        for nested_selects in self._expand_select_list_unions(list(select.select)):
            alternatives.append([
                self._copy_select_for_union_expansion(
                    select,
                    nested_selects=nested_selects,
                    union_all=[],
                )
            ])
        return alternatives

    def _expand_select_list_unions(self, selects: List[Select]) -> List[List[Select]]:
        """Return SELECT alternatives after applying unionAll/select composition."""
        alternatives: List[List[Select]] = [[]]
        for select in selects:
            select_alternatives = self._expand_select_unions(select)
            next_alternatives: List[List[Select]] = []
            for prefix in alternatives:
                for select_alternative in select_alternatives:
                    next_alternatives.append(prefix + select_alternative)
            alternatives = next_alternatives
        return alternatives or [[]]

    def _generate_single_resource(self, view_definition: ViewDefinition) -> str:
        """Generate SQL for a single-resource ViewDefinition (internal)."""
        base_resource_var = f"{self.table_alias}.resource"
        table_name = self._get_table_name(view_definition.resource)
        root_where = list(view_definition.where)

        # A ``right``/``full`` root join keeps joined rows that have no base
        # match, and those rows carry a NULL base resource. Applying the
        # shared-table resourceType restriction as a WHERE row filter drops
        # exactly those rows, silently degrading the join to an inner one.
        # Restrict the base RELATION instead: the join still only sees this
        # ViewDefinition's resource type, but the restriction belongs to the
        # FROM side, not to row filtering.
        base_type_filter_in_from = False
        if (
            self._source_table is not None
            and hasattr(self, '_current_resource_type')
            and any(j.type.value in ("right", "full") for j in view_definition.joins)
        ):
            table_name = (
                f"(SELECT * FROM {table_name} "
                f"WHERE json_extract_string(resource, '$.resourceType') = "
                f"'{self._current_resource_type}')"
            )
            base_type_filter_in_from = True
        # Nested/union-branch builds do not receive the flag as an argument;
        # they re-derive it from this per-query attribute so the resourceType
        # restriction is never re-applied as a row filter when the base
        # relation is already restricted.
        self._base_type_filter_in_from = base_type_filter_in_from

        # Root joins (fhir4ds extension): register routing targets and
        # build the JOIN clauses. Bounded S0 surface: equality of scalar
        # FHIRPath projections; left/inner/right/full keywords via the
        # existing JoinType. In source_table mode the joined side reads
        # from the SAME staged table via a derived subquery carrying its
        # own resourceType filter.
        self._root_joins = {}
        self._view_join_aliases = set()
        root_join_clauses: List[str] = []
        for join in view_definition.joins:
            join_alias = validate_sql_name(join.name, "Join.name")
            if join_alias == self.table_alias:
                raise ValidationError(
                    f"Join name '{join_alias}' conflicts with the base table alias"
                )
            if join_alias in self._root_joins:
                raise ValidationError(f"Duplicate join name '{join_alias}'")
            if join.view:
                # View-as-join-target (rev 2): the runner materialized the
                # target ViewDefinition's flat output; the join reads it as
                # a virtual table (spec composition semantics).
                join_table = self._get_view_join_table_ref(join.view)
                self._root_joins[join_alias] = None  # column-ref routing marker
                self._view_join_aliases.add(join_alias)
            else:
                join_table = self._get_join_table_ref(join.resource)
                self._root_joins[join_alias] = f'"{join_alias}".resource'
            on_sql = self._generate_join_on(join.on, join_alias)
            keyword = {
                "inner": "JOIN",
                "left": "LEFT JOIN",
                "right": "RIGHT JOIN",
                "full": "FULL JOIN",
            }[join.type.value]
            root_join_clauses.append(
                f"{keyword} {join_table} \"{join_alias}\" ON\n    {on_sql}"
            )

        expanded_selects = self._expand_select_list_unions(list(view_definition.select))
        queries: List[str] = []
        # Track forEachOrNull unnest aliases that have already emitted their
        # spec-mandated null row in a prior UNION ALL branch. Per spec
        # Process(S, N) step 3, when a wrapper forEachOrNull yields empty
        # foci, exactly ONE null row is emitted across the entire selection
        # structure — including any union branches. Because each union
        # branch becomes its own SELECT with its own copy of the wrapper
        # forEachOrNull LEFT JOIN, non-first branches must suppress the
        # null-preserved row to avoid duplicating it.
        seen_union_wrapper_ids: set = set()
        for selects in expanded_selects:
            collected_aliases: List[str] = []
            collected_wrapper_ids: List[object] = []
            sql = self._build_single_query(
                selects,
                table_name,
                base_resource_var,
                root_where,
                foreachornull_aliases=collected_aliases,
                foreachornull_wrapper_ids=collected_wrapper_ids,
                root_join_clauses=root_join_clauses,
                base_type_filter_in_from=base_type_filter_in_from,
            )
            # The paired lists collected above identify union-expansion
            # wrapper copies at ANY nesting depth. A wrapper tagged by
            # _expand_select_unions that already emitted its null-preserved
            # row in a prior alternative (i.e., this alternative is a
            # non-first branch of a unionAll expansion of the same owning
            # select) must suppress that row. Independent sibling selects —
            # even with the same forEachOrNull path — keep their own null
            # row (Process(S, N) step 3 applies per selection structure).
            suppress_aliases: List[str] = []
            for wrapper_id, alias in zip(collected_wrapper_ids, collected_aliases):
                if wrapper_id is not None and wrapper_id in seen_union_wrapper_ids:
                    suppress_aliases.append(alias)
                elif wrapper_id is not None:
                    seen_union_wrapper_ids.add(wrapper_id)
            if suppress_aliases and self._pending_chain is not None:
                # Re-assemble with the suppression applied at each alias's
                # defining expand level (the old text-patch strategy does not
                # survive the pipelined chain's nested scopes).
                self._pending_chain.suppress_aliases.update(suppress_aliases)
                sql = self._assemble_chain(
                    self._pending_chain,
                    self._pending_chain.steps,
                    table_name,
                    root_join_clauses,
                    self._pending_chain_filter,
                )
            queries.append(sql)
        return "\nUNION ALL\n".join(queries)

    def generate(self, view_definition: ViewDefinition) -> str:
        """Generate complete SQL query from a ViewDefinition.

        Handles basic columns, forEach/forEachOrNull (LATERAL JOINs),
        where clauses, and unionAll (UNION ALL).

        Args:
            view_definition: The ViewDefinition to convert to SQL

        Returns:
            Complete SQL query string

        Raises:
            ValidationError: If undefined constants are referenced

        Example:
            >>> vd = parse_view_definition('''
            ... {
            ...     "resource": "Patient",
            ...     "select": [{
            ...         "column": [
            ...             {"path": "id", "name": "patient_id"},
            ...             {"path": "gender", "name": "gender"}
            ...         ]
            ...     }]
            ... }
            ... ''')
            >>> sql = SQLGenerator().generate(vd)
            >>> print(sql)
            SELECT
                fhirpath_text(t.resource, 'id') as patient_id,
                fhirpath_text(t.resource, 'gender') as gender
            FROM patients t
        """
        if isinstance(view_definition, (dict, str)):
            # v0.0.29 QA-D11-006: the sibling public entry point
            # (``fhir4ds.generate_view_sql``) accepts all three shapes; reaching
            # the generator with raw JSON used to die on
            # ``AttributeError: 'dict' object has no attribute 'name'`` from deep
            # inside the generator, which names neither the argument nor a
            # remedy. Accept nothing here, but say what to do.
            raise TypeError(
                "SQLGenerator.generate() expects a parsed ViewDefinition for "
                f"'view_definition', got {type(view_definition).__name__}. "
                "Parse it first: "
                "SQLGenerator(...).generate(parse_view_definition(json_text | "
                "mapping)) — or use fhir4ds.generate_view_sql(), which accepts a "
                "dict, a JSON string, or a ViewDefinition."
            )
        if not isinstance(view_definition, ViewDefinition):
            raise TypeError(
                "SQLGenerator.generate() expects a ViewDefinition for "
                f"'view_definition', got {type(view_definition).__name__}"
            )
        if view_definition.name is not None:
            try:
                validate_sql_name(view_definition.name, "ViewDefinition.name")
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
        # Per-query state: a previous generate() call must never leak the
        # "base relation already resourceType-filtered" decision.
        self._base_type_filter_in_from = False
        try:
            validate_root_metadata_fields(
                resourceType=view_definition.resourceType,
                id=view_definition.id,
                meta=view_definition.meta,
                url=view_definition.url,
                version=view_definition.version,
                status=view_definition.status,
                title=view_definition.title,
                description=view_definition.description,
            )
            validate_supported_view_profiles(view_definition)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        try:
            view_definition.profile = validate_canonical_array(
                view_definition.profile,
                "ViewDefinition.profile",
            )
            view_definition.fhirVersion = validate_fhir_version_array(
                view_definition.fhirVersion,
                "ViewDefinition.fhirVersion",
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        self._validate_select_shape(view_definition.select)
        if not view_definition.select:
            raise ValidationError(
                "ViewDefinition.select must be a non-empty array of Select objects"
            )
        self._validate_where_shapes(view_definition)
        self._validate_fhirpath_syntax(view_definition)
        self._validate_constants(view_definition)
        self._validate_collection_columns(view_definition)
        self._validate_unique_column_names(view_definition)
        self._validate_foreach_mutual_exclusion(view_definition.select)
        self._validate_union_all_columns(view_definition.select)
        self._validate_where_paths(view_definition)
        self._validate_element_id_column_types(view_definition)
        self._alias_counter = 0
        self._constant_resolver = ConstantResolver.from_view_definition(view_definition)

        try:
            view_definition.resource = validate_resource_type(
                view_definition.resource,
                "ViewDefinition.resource",
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        return self._generate_single_resource(view_definition)

    def generate_from_json(self, json_str: str) -> str:
        """Generate SQL directly from a JSON ViewDefinition string.

        Convenience method that parses JSON and generates SQL.

        Args:
            json_str: JSON string containing a ViewDefinition

        Returns:
            Complete SQL query string
        """
        from .parser import parse_view_definition
        vd = parse_view_definition(json_str)
        return self.generate(vd)
