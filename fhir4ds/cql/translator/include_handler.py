"""
Include/Library handling mixin for the CQL-to-SQL translator.

Extracts methods responsible for processing CQL include statements,
translating included library definitions, and managing prefixed names.
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Dict, List, Set, TYPE_CHECKING

_logger = logging.getLogger(__name__)

from ..errors import CircularIncludeError, TranslationError
from ..translator.cql_version import DEFAULT_CQL_VERSION
from ..parser.ast_nodes import (
    Definition,
    FunctionDefinition,
    Library,
)
from ..translator.ast_utils import collect_cte_references

if TYPE_CHECKING:
    from ..translator.context import SQLTranslationContext
    from ..translator.types import SQLExpression


class IncludeHandlerMixin:
    """Mixin providing include/library handling for CQLToSQLTranslator."""

    @staticmethod
    def _short_library_name(path: str) -> str:
        """Return the last path segment for dotted library identifiers."""
        return path.rsplit(".", 1)[-1]

    def _load_required_library(self, path: str, alias: str) -> Library:
        """Load an included library or raise a clear TranslationError."""
        loader = self._library_loader
        if loader is None:
            raise TranslationError(
                message=f"Cannot load included library '{path}' without a library loader",
            )

        candidates = [path]
        short_name = self._short_library_name(path)
        if short_name != path:
            candidates.append(short_name)

        errors: list[str] = []
        # Keep the last exception itself, not only its text: the raise below chains it
        # (`raise ... from`), so the loader's own traceback survives to the caller.
        last_error: Exception | None = None
        for candidate in candidates:
            cache_key = (candidate,)
            if cache_key in self._library_ast_cache:
                return self._library_ast_cache[cache_key]
            try:
                library = loader(candidate)
            except Exception as exc:
                errors.append(f"{candidate}: {exc}")
                last_error = exc
                continue
            if library is not None:
                self._library_ast_cache[cache_key] = library
                return library

        if errors:
            # FHIR4-185: the text alone could not name the frame that failed; chain the cause.
            assert last_error is not None  # a non-empty `errors` always follows a caught exception
            raise TranslationError(
                message=(
                    f"Failed to load included library '{path}'"
                    f" (alias '{alias}'). Loader errors: {'; '.join(errors)}"
                ),
            ) from last_error

        raise TranslationError(
            message=f"Included library '{path}' (alias '{alias}') could not be loaded",
        )

    def _build_included_definition_cte(
        self, name: str, expr: SQLExpression
    ) -> SQLExpression:
        """
        Build a CTE for an included library definition.

        These definitions come from included libraries and are referenced with
        prefixed names like "LibraryAlias.DefinitionName". They include patient_id
        so they can be joined with the main population query.

        This method uses metadata-based routing instead of string inspection.

        Args:
            name: The prefixed definition name (e.g., "AdultOutpatientEncounters.Qualifying Encounters").
            expr: The translated SQL expression.

        Returns:
            SQLExpression AST for the CTE body (without the CTE name and AS).
        """
        from ..translator.context import RowShape
        from ..translator.types import SQLSelect, SQLAlias, SQLIdentifier, SQLQualifiedIdentifier, SQLSubquery

        # Look up metadata for this definition
        meta = self._context.definition_meta.get(name)

        if meta is not None:
            # WP-59 Item 2c: mirror cte_manager._build_definition_cte's direct
            # quoted-SQLIdentifier passthrough. An included bare-retrieve define
            # (`Helper."Encs": [Observation]`) resolves to a bare quoted CTE
            # identifier `SQLIdentifier("Observation", quoted=True)`; falling into
            # `_wrap_definition_cte` emits `SELECT _pt.patient_id, "Observation" AS resource
            # FROM _patients AS _pt` (`Referenced column "Observation" not found`).
            direct_ref = expr
            if isinstance(direct_ref, SQLSubquery) and isinstance(direct_ref.query, SQLSelect):
                inner = direct_ref.query
                if inner.from_clause and not inner.where and len(inner.columns or []) <= 1:
                    direct_ref = inner.from_clause
            if isinstance(direct_ref, SQLIdentifier) and direct_ref.quoted:
                target_name = direct_ref.name
                is_known_cte = (
                    target_name in self._included_retrieve_ctes
                    or target_name in self._included_definitions
                    or any(c.name == target_name for c in self._retrieve_ctes)
                    or target_name in self._context.definition_meta
                )
                if is_known_cte:
                    return SQLSelect(
                        from_clause=SQLIdentifier(name=target_name, quoted=True),
                    )

            # CR-013: mirror cte_manager's SECOND identity passthrough. An included
            # alias of another included define (`define "Encs2": "Encs"`) resolves to
            # `j1.resource` with one tracked ref; wrapping it in a LEFT JOIN over
            # `_patients` fabricates a NULL row for a patient with NO rows.
            tracked = getattr(meta, "tracked_refs", None) or {}
            if tracked and len(tracked) == 1:
                from ..translator.context import RowShape as _RowShape

                _ref_key = next(iter(tracked))
                _target_name = _ref_key[0] if isinstance(_ref_key, tuple) else _ref_key
                if _target_name in self._included_definitions:
                    _target_meta = self._context.definition_meta.get(_target_name)
                    if _target_meta is not None and (
                        _target_meta.shape == meta.shape
                        or meta.shape == _RowShape.UNKNOWN
                    ):
                        _ce = expr
                        if isinstance(_ce, SQLSubquery) and isinstance(_ce.query, SQLSelect):
                            _inner = _ce.query
                            if _inner.from_clause and not _inner.where and len(_inner.columns or []) <= 1:
                                _ce = _inner.columns[0] if _inner.columns else _inner.from_clause
                        if isinstance(_ce, SQLQualifiedIdentifier) and len(_ce.parts) == 2 and _ce.parts[1] in ("value", "resource"):
                            return SQLSelect(
                                from_clause=SQLIdentifier(name=_target_name, quoted=True),
                            )

            # Use metadata-based wrapping (each section handles unwrapping itself)
            wrapped_ast = self._wrap_definition_cte(name, expr, meta)
            if self._context.audit_mode and not meta.is_predicate_boolean:
                # Same demotion pass cte_manager applies to local definitions
                # (FHIR4-104: a value-bearing Boolean CTE's `value` column must
                # be a plain value, not an audit struct).
                from ..translator.expressions._query import _deep_demote_audit_in_sql
                wrapped_ast = _deep_demote_audit_in_sql(
                    wrapped_ast, demote_projections=bool(meta.projects_value)
                )
            # Validate: check for unresolved aliases (single-letter identifiers in
            # FROM-less contexts indicate a failed query source translation)
            if self._has_unresolved_refs(wrapped_ast):
                # Never silently degrade: the fallback empties the definition
                # (NULL value + WHERE FALSE), which reads downstream as
                # "no patient qualifies". A false positive here silently
                # disabled Hospice."Has Hospice Services" and
                # PalliativeCare."Has Palliative Care in the Measurement
                # Period" for every patient (CMS347 denominator exceptions,
                # CMS136 hospice exclusion).
                _logger.warning(
                    "Included definition %r has unresolved single-letter "
                    "references; falling back to an always-empty CTE",
                    name,
                )
                return self._fallback_cte_sql(name, meta)
            return wrapped_ast

        # Unwrap SQLSubquery for the fallback path — CTE bodies need bare SQLSelect.
        if isinstance(expr, SQLSubquery) and isinstance(expr.query, SQLSelect):
            expr = expr.query

        # Fallback for definitions without metadata: check if it's a SQLSelect
        if isinstance(expr, SQLSelect):
            # Check if it already has patient_id using AST helpers
            if self._select_has_patient_id(expr):
                return expr
            # Wrap with patient_id from _patients
            wrapped = SQLSelect(
                columns=[
                    SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                ],
                from_clause=SQLAlias(
                    expr=SQLIdentifier(name="_patients"),
                    alias="_pt",
                ),
                where=SQLSubquery(query=expr) if not isinstance(expr, SQLSelect) else None,
            )
            return wrapped

        # For non-SELECT expressions, wrap with patient_id
        return SQLSelect(
            columns=[
                SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                SQLAlias(expr=SQLSubquery(query=expr) if isinstance(expr, SQLSelect) else expr, alias="value"),
            ],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name="_patients"),
                alias="_pt",
            ),
        )

    def _process_includes(
        self, library: Library, context: SQLTranslationContext
    ) -> None:
        """
        Handle include statements.

        If a library_loader is provided, this will also load and translate
        the included library's definitions, storing them with prefixed names
        like "LibraryAlias.DefinitionName".

        P1.2: External Library CTE Generation
        This method now also runs the three-phase optimization pipeline on included
        libraries and collects their retrieve CTEs so they can be emitted in the
        final SQL output.

        Circular include detection (QA8-002):
        Uses ``_resolving_stack`` to track library identifiers currently being
        resolved. A circular dependency raises ``CircularIncludeError``.

        Args:
            library: The parsed CQL library.
            context: The translation context.
        """
        import copy as _copy  # noqa: PLC0415

        if not library.includes:
            return

        # Ensure this library is in the resolving stack so children can
        # detect a cycle back to us.
        own_key = (library.identifier, getattr(library, "version", None) or "")
        self._resolving_stack = self._resolving_stack | {own_key}

        for inc in library.includes:
            alias = inc.alias or inc.path.rsplit(".", 1)[-1]
            lib_info = context.add_include(alias=alias, path=inc.path, version=inc.version)

            if self._library_loader is None:
                # Track as unresolved for downstream error reporting (QA8-001).
                context.mark_include_unresolved(alias)
                self._patient_only_retrieves = False
                continue

            # --- Circular include detection (QA8-002) ---
            # Track both the path AND the alias to prevent a library from including itself
            # or creating a loop (A -> B -> A). We track the raw path here.
            lib_key = (inc.path, inc.version or "")
            if lib_key in self._resolving_stack:
                chain = [f"{p} v{v}" if v else p for p, v in self._resolving_stack]
                chain.append(inc.path)
                raise CircularIncludeError(
                    message=(
                        f"Circular include detected: library '{inc.path}' is "
                        f"already being resolved in the current include chain"
                    ),
                    library_path=inc.path,
                    include_chain=chain,
                )

            parsed_library = self._load_required_library(inc.path, alias)
            included_library = self._qualify_library_local_codes(parsed_library, alias)

            # Check the shared cache first — avoid re-translating the same library
            # when it appears multiple times in the dependency graph (diamond pattern).
            # Cache key includes all parameter bindings (not just measurement period) so
            # that any CQL parameter changes are reflected in the cached output.
            def _binding_to_hashable(v):
                if isinstance(v, (list, tuple)):
                    return tuple(str(x) if x is not None else "" for x in v)
                return str(v) if v is not None else ""

            bindings_key = tuple(sorted(
                (k, _binding_to_hashable(v))
                for k, v in context._parameter_bindings.items()
            ))
            model_key = (
                self._model_config.fhir_r4_version,
                self._model_config.us_core_version,
                self._model_config.qicore_version,
                str(self._model_config.schema_root),
            )
            cache_key = (
                inc.path,
                inc.version or "",
                bindings_key,
                # CQL 2.0 include `bind` clause (FHIR-33126, AMUX-152 #6):
                # the include's OWN bind overrides produce a different
                # translation of the same library — a cache key without
                # them makes a differently-bound include reuse the first
                # include's bound expressions (repr of the dataclass AST
                # is deterministic per parse).
                tuple(sorted(
                    (name, repr(expr))
                    for name, expr in (inc.bindings or {}).items()
                )),
                self._use_fhirpath_udfs,
                context.audit_mode,
                context.audit_expressions,
                model_key,
                self._comparison_include_cache_component(inc),
                # A local code used by an inlined function can embed the
                # caller's alias in the translated library and function info.
                alias if included_library is not parsed_library else None,
            )
            if cache_key in self._library_cache:
                cached = self._library_cache[cache_key]
                lib_info.library_ast = cached["library_ast"]
                self._apply_included_library_results(
                    cached["translator"],
                    # Deep-copy resolved ASTs because _prefix_intra_library_refs
                    # mutates them in place; the cache must hold pristine originals.
                    _copy.deepcopy(cached["resolved_asts"]),
                    _copy.deepcopy(cached["phase2_ctes"]),
                    alias,
                    lib_info,
                )
                continue

            # CQL 2.0 (FHIR-57620): a versioned include references a specific
            # library version. Our loader resolves by identifier (the
            # implementation-environment choice), so surface a discrepancy
            # between the include's version specifier and the loaded
            # library's declared version as a WARNING rather than an error —
            # raise only for direct multiple-version references, which the
            # parser already rejects.
            if (
                inc.version is not None
                and getattr(included_library, "version", None) is not None
                and inc.version != included_library.version
            ):
                _logger.warning(
                    "Include version discrepancy: library '%s' included with "
                    "version '%s' but the loaded library declares version "
                    "'%s'",
                    inc.path,
                    inc.version,
                    included_library.version,
                )

            # Store the parsed AST on the library info for downstream analysis.
            lib_info.library_ast = included_library

            # CQL 2.0 include `bind` clause (FHIR-33126): translate the bind
            # expressions in the INCLUDING library's context. Bind
            # expressions only have access to parameter definitions in the
            # current library and may not contain retrieves.
            bound_expressions = self._translate_include_bindings(
                inc, included_library, library
            )

            # CQL 2.0 #DefaultComparisonPrecision propagation (FHIR-41326):
            # what this include receives = (this library's effective
            # precision, its own inclusion clause). None when this library
            # has no effective default.
            child_comparison_directive = getattr(
                self, "_own_comparison_directive", None
            )

            # Create a new translator instance, sharing the library cache and
            # resolving stack so that transitive dependencies are de-duplicated
            # and circular includes are detected.
            from ..translator.translator import CQLToSQLTranslator
            child_stack = self._resolving_stack | {lib_key}
            included_translator = CQLToSQLTranslator(
                connection=self._connection,
                use_fhirpath_udfs=self._use_fhirpath_udfs,
                library_loader=self._library_loader,
                _library_cache=self._library_cache,
                _library_ast_cache=self._library_ast_cache,
                _resolving_stack=child_stack,
                # S22f-promotion review fix 3: the child inherits
                # audit_mode so included defines (age family in SDE/
                # QICoreCommon-style libs) build their audit wrappers
                # in the CHILD pass where the property marker lives.
                audit_mode=context.audit_mode,
                audit_expressions=context.audit_expressions,
                # Inherit STRICT PROFILE MODE so a profiled retrieve inside an
                # included library behaves exactly like one in the caller.
                strict_profiles=getattr(
                    self, "_strict_profiles", getattr(context, "strict_profiles", True)
                ),
                # The CQL specification version is translation-wide policy: an
                # included library's successor/predecessor must honour the
                # including library's version.
                cql_version=getattr(
                    self, "_cql_version", getattr(context, "cql_version", DEFAULT_CQL_VERSION)
                ),
                # CQL 2.0 #DefaultComparisonPrecision propagation (CQL20-D).
                _inherited_comparison_precision=child_comparison_directive,
            )

            # The evaluation request is translation-wide (FHIR4-167): an
            # included library's Now/Today/TimeOfDay denote the includer's.
            included_translator._evaluation_request = self._evaluation_request
            try:
                # Set up context from included library declarations
                included_translator._setup_context(included_library)


                # Process parameters
                included_translator._process_parameters(included_library, included_translator._context)

                # Propagate ALL parameter bindings from parent to included library.
                # This ensures any CQL parameter (not just "Measurement Period") is available.
                for _name, _binding in context._parameter_bindings.items():
                    included_translator._context.set_parameter_binding(_name, _binding)

                # CQL 2.0 bind clause: the bound expressions OVERRIDE any
                # environment-supplied values for those parameters
                # (FHIR-33126: "a bind clause on an included library
                # overrides any parameter values provided by the
                # evaluation environment").
                included_translator._context._parameter_bound_expressions.update(
                    bound_expressions
                )

                # Process includes recursively (for nested includes)
                included_translator._process_includes(included_library, included_translator._context)

                # CQL 2.0 @constraint evaluation for the INCLUDED library
                # (FHIR-48682): constraints guard use of any expression of
                # the library, including via include.
                included_translator._evaluate_parameter_constraints(included_library)

                # First pass: collect function definitions
                for statement in included_library.statements:
                    if isinstance(statement, FunctionDefinition):
                        included_translator._register_function(statement)

                # Initialize function inliner for included translator
                included_translator._init_shared_function_inliner()

                # Pre-register all definition names for forward reference resolution
                included_translator._context._definition_names = {
                    stmt.name for stmt in included_library.statements if isinstance(stmt, Definition)
                }

                # Pre-register all definition ASTs for forward-reference shape inference.
                for stmt in included_library.statements:
                    if isinstance(stmt, Definition) and not isinstance(stmt, FunctionDefinition):
                        included_translator._context.expression_definitions[stmt.name] = getattr(stmt, 'expression', stmt)

                # P1.2: Run three-phase optimization pipeline on included library
                # This populates phase2_result.ctes with retrieve CTEs
                from .retrieve_optimizer import run_optimization_phases
                included_resolved_asts, included_phase1, included_phase2, included_stats = run_optimization_phases(
                    included_library, included_translator._context, included_translator
                )

                # Snapshot phase2 CTE data before any mutation.
                phase2_ctes: Dict[str, Any] = {
                    cte_name: (cte_ast, included_phase2.column_registry._columns.get(cte_name, {}))
                    for cte_name, cte_ast in included_phase2.ctes.items()
                }

                # Store in cache BEFORE applying results (resolved_asts are pristine here;
                # _prefix_intra_library_refs below will mutate them for the current caller).
                self._library_cache[cache_key] = {
                    "library_ast": included_library,
                    "translator": included_translator,
                    "resolved_asts": _copy.deepcopy(included_resolved_asts),
                    "phase2_ctes": phase2_ctes,
                }

                # Apply translated results to this translator's context.
                self._apply_included_library_results(
                    included_translator,
                    included_resolved_asts,
                    phase2_ctes,
                    alias,
                    lib_info,
                )

            except TranslationError:
                raise
            except Exception as e:
                raise TranslationError(
                    message=f"Failed to translate included library '{alias}': {e}",
                ) from e

    def _comparison_include_cache_component(self, inc) -> tuple:
        """Cache-key component for #DefaultComparisonPrecision propagation.

        Two includes of the same library under different effective
        comparison precisions must not share a cached translation.
        """
        own = getattr(self, "_own_comparison_directive", None)
        if own is None or own[0] is None:
            return ()
        return ("dcp", own[0], own[1] or "")

    def _translate_include_bindings(
        self, inc, included_library: Library, parent_library: Library
    ) -> Dict[str, Any]:
        """Translate a CQL 2.0 include ``bind`` clause (FHIR-33126).

        Bind expressions are evaluated in the INCLUDING library's context:
        they "only have access to parameter definitions in the current
        library and may not contain any retrieve expressions". The bound
        expression replaces every reference to the bound parameter inside
        the included library's translation.

        Returns:
            Map of included-library parameter name → translated SQL
            expression (empty when the include has no ``bind`` clause).

        Raises:
            TranslationError: On a bind key that is not a parameter of the
                included library, a retrieve inside a bind expression, or
                a reference to a non-parameter of the current library.
        """
        if not inc.bindings:
            return {}

        from ..parser.ast_nodes import (
            Identifier,
            QualifiedIdentifier,
            Retrieve,
            FunctionRef,
        )
        from .types import SQLExpression

        parent_param_names = {p.name for p in parent_library.parameters}

        included_param_names = {p.name for p in included_library.parameters}

        def _validate_expr(node, param_name: str, _depth=0) -> None:
            if node is None or _depth > 200:
                return
            if isinstance(node, Retrieve):
                raise TranslationError(
                    f"Include bind expression for parameter "
                    f"'{param_name}' contains a retrieve — bind "
                    f"expressions only have access to parameter definitions "
                    f"of the including library [CQL 2.0, FHIR-33126]"
                )
            if isinstance(node, Identifier) and not isinstance(node, QualifiedIdentifier):
                if node.name not in parent_param_names:
                    raise TranslationError(
                        f"Include bind expression for parameter "
                        f"'{param_name}' references '{node.name}', which "
                        f"is not a parameter of the including library — "
                        f"bind expressions only have access to parameter "
                        f"definitions of the including library "
                        f"[CQL 2.0, FHIR-33126]"
                    )
            if isinstance(node, (list, tuple)):
                for child in node:
                    _validate_expr(child, param_name, _depth + 1)
                return
            if not hasattr(node, "__dataclass_fields__"):
                return
            for field_name in node.__dataclass_fields__:
                _validate_expr(getattr(node, field_name, None), param_name, _depth + 1)

        bound: Dict[str, SQLExpression] = {}
        for name, bind_expr in inc.bindings.items():
            if name not in included_param_names:
                raise TranslationError(
                    f"Include bind clause binds '{name}', which is not a "
                    f"parameter of included library '{inc.path}' "
                    f"[CQL 2.0, FHIR-33126]"
                )

            _validate_expr(bind_expr, name)

            try:
                sql_expr = self.translate_expression(bind_expr, self._context)
            except TranslationError:
                raise
            except Exception as exc:
                raise TranslationError(
                    f"Failed to translate bind expression for parameter "
                    f"'{name}' of included library '{inc.path}': {exc}"
                ) from exc
            bound[name] = sql_expr

        return bound

    def _apply_included_library_results(
        self,
        included_translator: "CQLToSQLTranslator",
        included_resolved_asts: Dict[str, Any],
        phase2_ctes: Dict[str, Any],
        alias: str,
        lib_info: Any,
    ) -> None:
        """Apply the translation results of an included library to this translator's context.

        Called both for cache hits (with deep-copied resolved_asts) and cache misses.
        ``phase2_ctes`` is a dict mapping CTE name → (cte_ast, col_info).

        NOTE: ``included_resolved_asts`` is modified in place by
        ``_prefix_intra_library_refs``; callers must pass a deep copy when reading
        from the cache so the cached originals remain pristine.
        """
        import copy as _copy

        self._patient_only_retrieves &= included_translator._patient_only_retrieves

        # S22f-promotion review fix 3: propagate the context-patient
        # property markers from the child library's context under the
        # PREFIXED define name (<alias>.<define>) — the child translator
        # records them in its own context, which is otherwise discarded.
        _child_ppdefs = getattr(
            included_translator._context, "_patient_property_defs", None
        )
        if _child_ppdefs:
            _parent_ppdefs = getattr(self._context, "_patient_property_defs", None)
            if _parent_ppdefs is None:
                _parent_ppdefs = {}
                self._context._patient_property_defs = _parent_ppdefs
            for def_name, marker in _child_ppdefs.items():
                _parent_ppdefs.setdefault(f"{alias}.{def_name}", marker)

        # Copy codes, codesystems, and valuesets from included library to main
        # context. NON-CLOBBERING: the caller's own declarations (registered
        # by _setup_context, which runs before _process_includes) must always
        # win over an included library's same-named declaration, and when two
        # included libraries declare the same name (Status and FHIRCommon both
        # declare "confirmed"), the FIRST registration wins instead of
        # whichever include was processed last. Qualified references resolve
        # per-library through the owning library's AST (scoped-first), so this
        # bare-name table is only a fallback for unqualified lookups.
        for code_name, code_info in included_translator._context.codes.items():
            self._context.codes.setdefault(code_name, code_info)
        for cs_name, cs_url in included_translator._context.codesystems.items():
            self._context.codesystems.setdefault(cs_name, cs_url)
        for cs_name, version in included_translator._context.codesystem_versions.items():
            self._context.codesystem_versions.setdefault(cs_name, version)
        for vs_name, vs_url in included_translator._context.valuesets.items():
            self._context.valuesets.setdefault(vs_name, vs_url)
        for vs_name, cs_names in included_translator._context.valueset_codesystems.items():
            self._context.valueset_codesystems.setdefault(vs_name, list(cs_names))

        # Store retrieve CTEs from included library — including transitive
        # retrieve CTEs gathered from libraries that this included library
        # itself included (QA-D04-004: Main -> Mid -> Base).
        from .types import SQLSelect as _SQLSelect

        _child_retrieve_ctes = list(
            getattr(included_translator, "_included_retrieve_ctes", {}).items()
        ) + list(phase2_ctes.items())
        for cte_name, (cte_ast, col_info) in _child_retrieve_ctes:
            # When audit_mode is enabled in the parent but not the included
            # translator, included retrieve CTEs lack _audit_item.  Patch it
            # in so that definition-level evidence propagation can reach them.
            if (self._context.audit_mode
                    and isinstance(cte_ast, _SQLSelect)
                    and not self._cte_has_audit_item(cte_ast)):
                cte_ast = self._add_audit_item_to_retrieve(cte_ast, cte_name)
                if not hasattr(self._context, '_audit_retrieve_cte_names'):
                    self._context._audit_retrieve_cte_names = set()
                self._context._audit_retrieve_cte_names.add(cte_name)
            self._included_retrieve_ctes[cte_name] = (cte_ast, col_info)
            if col_info:
                self._context.column_registry.register_cte(cte_name, col_info)

        # Transitive included definitions from libraries included by this
        # child (QA-D04-004: Main -> Mid -> Base, and diamond Main -> MidA/MidB
        # -> Base). Deep-copy before prefixing so a cached child translator's
        # originals remain pristine, and include transitive names in
        # `_def_names_in_lib` so every reference inside Mid's definitions,
        # transitive definitions, let CTEs, and tracked_refs resolves cleanly
        # under `<alias>.<name>` without alias collisions across branches.
        _transitive_defs = {
            t_name: _copy.deepcopy(t_expr)
            for t_name, t_expr in (
                getattr(included_translator, "_included_definitions", {}) or {}
            ).items()
        }

        # Build rename map: bare def names (and transitive names) → prefixed names
        _def_names_in_lib = set(included_resolved_asts.keys()) | set(_transitive_defs.keys())

        # Store transitive definitions first, then this library's own definitions
        _all_defs_to_store = list(_transitive_defs.items()) + list(included_resolved_asts.items())
        for def_name, sql_expr in _all_defs_to_store:
            prefixed_name = f"{alias}.{def_name}"
            # Rewrite intra-library (and transitive) CTE refs to use prefixed names
            sql_expr = self._prefix_intra_library_refs(sql_expr, alias, _def_names_in_lib)
            self._included_definitions[prefixed_name] = sql_expr
            self._context.register_included_definition(prefixed_name)

            # Copy let-variable CTEs promoted while the child translated
            # this definition, keyed under the PREFIXED name so the CTE
            # emission injects them BEFORE this definition's CTE. Without
            # this, the let-lookup references inside the definition body
            # forward-reference CTEs that are only emitted much later
            # (CMS104 "Table _let_... does not exist"). Bodies get the
            # same intra-library prefix rewrite so child-local CTE refs
            # resolve in the parent's namespace.
            _child_lets = getattr(
                included_translator._context, "_let_variable_ctes", {}
            ).get(def_name)
            if _child_lets:
                _parent_lets = self._context._let_variable_ctes.setdefault(
                    prefixed_name, {}
                )
                for _let_cte_name, _let_body in _child_lets.items():
                    if _let_cte_name not in _parent_lets:
                        _parent_lets[_let_cte_name] = self._prefix_intra_library_refs(
                            _copy.deepcopy(_let_body), alias, _def_names_in_lib
                        )

            # Copy DefinitionMeta so _build_included_definition_cte uses proper
            # metadata-based wrapping instead of the fallback path.
            included_meta = included_translator._context.definition_meta.get(def_name)
            if included_meta is not None:
                # Shallow-copy the meta object so mutations to tracked_refs don't
                # corrupt the cached translator's context when re-used from the cache.
                included_meta = _copy.copy(included_meta)
                if included_meta.tracked_refs:
                    new_refs = {}
                    for key, ref in included_meta.tracked_refs.items():
                        if ref.cte_name in _def_names_in_lib:
                            new_ref = _copy.copy(ref)
                            new_ref.cte_name = f"{alias}.{ref.cte_name}"
                            new_key = (f"{alias}.{key[0]}", key[1]) if isinstance(key, tuple) and len(key) >= 1 else key
                            new_refs[new_key] = new_ref
                        else:
                            new_refs[key] = ref
                    included_meta.tracked_refs = new_refs
                self._context.definition_meta[prefixed_name] = included_meta

            # Also store function definitions with the prefix in the library info
            if def_name in included_resolved_asts:
                func = included_translator._context.get_function(def_name)
                if func:
                    from ..translator.translator import FunctionInfo
                    prefixed_func = FunctionInfo(
                        name=def_name,
                        parameters=func.parameters,
                        return_type=func.return_type,
                        expression=func.expression,
                        is_fluent=func.is_fluent,
                        library_alias=alias,
                    )
                    lib_info.functions[def_name] = prefixed_func
                    if def_name not in lib_info.function_overloads:
                        lib_info.function_overloads[def_name] = []
                    lib_info.function_overloads[def_name].append(prefixed_func)

        # Store definitions in library info for cross-reference resolution
        for def_name in included_resolved_asts.keys():
            lib_info.definitions[def_name] = included_resolved_asts[def_name]

        # Copy fluent functions from included library to lib_info
        for func_name, func_info in included_translator._context._functions.items():
            if func_name not in lib_info.functions:
                lib_info.functions[func_name] = func_info
        # Copy ALL overloads for overloaded fluent functions
        for func_name, overloads in included_translator._context._function_overloads.items():
            if func_name not in lib_info.function_overloads:
                lib_info.function_overloads[func_name] = []
            for ol in overloads:
                if ol not in lib_info.function_overloads[func_name]:
                    lib_info.function_overloads[func_name].append(ol)

    def _sort_included_definitions(
        self, included_defs: Dict[str, "SQLExpression"]
    ) -> List[str]:
        """Topologically sort included library definitions by inter-CTE dependencies.

        Scans each definition's SQL representation for references to other included
        definition CTE names, then returns names in dependency order.
        """
        names = list(included_defs.keys())
        name_set = set(names)

        # Build dependency graph by walking AST and checking for CTE references
        deps: Dict[str, Set[str]] = {n: set() for n in names}
        for name, expr in included_defs.items():
            try:
                # Collect all CTE references from the expression AST
                cte_refs = collect_cte_references(expr)
                # Add dependencies for each CTE reference found
                for cte_ref in cte_refs:
                    if cte_ref in name_set and cte_ref != name:
                        deps[name].add(cte_ref)
            except Exception as e:
                raise TranslationError(
                    message=f"Failed to collect CTE references for included definition '{name}': {e}",
                ) from e

        # Kahn's algorithm
        in_degree = {n: 0 for n in names}
        for n, d in deps.items():
            for dep in d:
                if dep in in_degree:
                    in_degree[n] += 1

        dependents: Dict[str, List[str]] = {n: [] for n in names}
        for n, d in deps.items():
            for dep in d:
                if dep in dependents:
                    dependents[dep].append(n)

        queue = sorted([n for n, deg in in_degree.items() if deg == 0])
        result = []
        while queue:
            current = queue.pop(0)
            result.append(current)
            for dependent in sorted(dependents[current]):
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    queue.append(dependent)

        # Fallback: append any remaining (cycle) in original order
        if len(result) != len(names):
            remaining = [n for n in names if n not in set(result)]
            result.extend(remaining)

        return result

    # ------------------------------------------------------------------
    # Audit helpers: inject _audit_item into included retrieve CTEs
    # ------------------------------------------------------------------

    @staticmethod
    def _cte_has_audit_item(cte_ast: "SQLExpression") -> bool:
        """Check whether a retrieve CTE already carries an ``_audit_item`` column."""
        from .types import SQLSelect, SQLAlias, SQLIdentifier, SQLQualifiedIdentifier
        if not isinstance(cte_ast, SQLSelect):
            return False
        for col in (cte_ast.columns or []):
            if isinstance(col, SQLAlias) and col.alias == "_audit_item":
                return True
            c = col.expr if isinstance(col, SQLAlias) else col
            if isinstance(c, SQLIdentifier) and c.name == "_audit_item":
                return True
            if isinstance(c, SQLQualifiedIdentifier) and c.parts[-1] == "_audit_item":
                return True
        return False

    @staticmethod
    def _add_audit_item_to_retrieve(cte_ast: "SQLExpression", cte_name: str) -> "SQLExpression":
        """Add ``_audit_item`` column to an included retrieve CTE.

        Mimics the logic in ``cte_builder.build_retrieve_cte`` but works on an
        already-built SQLSelect.  The evidence item is a struct_pack with the
        resource type + id as target and an ``exists`` operator.
        """
        from .types import (
            SQLSelect, SQLAlias, SQLQualifiedIdentifier, SQLFunctionCall,
            SQLLiteral, SQLBinaryOp, SQLCast, SQLNull, SQLEvidenceItem,
        )

        # Derive a human-friendly threshold label from CTE name
        threshold_label = f'[{cte_name}]'
        audit_item = SQLEvidenceItem(
            target=SQLBinaryOp(
                operator="||",
                left=SQLBinaryOp(
                    operator="||",
                    left=SQLQualifiedIdentifier(parts=["r", "resourceType"]),
                    right=SQLLiteral("/"),
                ),
                right=SQLFunctionCall(
                    name="fhirpath_text",
                    args=[
                        SQLQualifiedIdentifier(parts=["r", "resource"]),
                        SQLLiteral("id"),
                    ],
                ),
            ),
            attribute=SQLCast(expression=SQLNull(), target_type="VARCHAR"),
            value=SQLCast(expression=SQLNull(), target_type="VARCHAR"),
            operator_str="exists",
            threshold=SQLLiteral(threshold_label),
        )
        new_columns = list(cte_ast.columns or []) + [
            SQLAlias(expr=audit_item, alias="_audit_item")
        ]
        return SQLSelect(
            columns=new_columns,
            from_clause=cte_ast.from_clause,
            where=cte_ast.where,
            joins=cte_ast.joins,
            group_by=cte_ast.group_by,
            having=cte_ast.having,
            order_by=cte_ast.order_by,
            limit=cte_ast.limit,
            distinct=cte_ast.distinct,
        )

    def _qualify_library_local_codes(self, library: Library, alias: str) -> Library:
        """Qualify library-local code references used as EQUIVALENCE operands.

        A fluent function body may reference its library's own ``code``
        declarations by bare name (``S.verificationStatus ~ "confirmed"`` in
        ``Status.verified``). Function bodies are INLINED into the caller, whose
        context does not carry the included library's code declarations, so the
        equivalence degrades to a STRING comparison of the raw CodeableConcept
        JSON and is never true. Qualifying the reference (``Alias."name"``) makes
        it resolve as a Code and lower to ``coding_matches(...)``.

        SCOPE IS DELIBERATELY NARROW — only bare identifiers that are operands of
        ``~`` / ``!~`` / ``=`` / ``!=`` are rewritten:

        * Plain ``define`` bodies are excluded: the CHILD translator resolves the
          bare name against its own context and the parent copies the resulting
          SQL, so rewriting them only creates dangling references
          (``SDE."Male (finding)"`` → "Referenced table SDE not found", CMS124/138).
        * Code references passed as FUNCTION ARGUMENTS are excluded: qualifying
          them produced table/scalar lookups against a non-existent CTE
          (``AlaraCommon."Abdomen and Pelvis Low Dose"`` → Catalog Error,
          CMS1056/1074/1206). Argument references keep resolving in the child.
        * Retrieve terminology is excluded for the same reason
          (``[Observation: code ~ "FACIT-Pal"]`` — CMS347 palliative care).

        The parsed library is read-only. Copy only the nodes on paths to
        qualified references so other aliases can reuse the original tree.
        """
        from ..parser.ast_nodes import (
            BinaryExpression,
            FunctionDefinition,
            Identifier,
            QualifiedIdentifier,
        )

        names = {c.name for c in getattr(library, "codes", []) or []}
        if not names:
            return library

        _EQ_OPS = {"~", "!~", "=", "!=", "equivalent", "not equivalent"}

        def rewrite(expr, _depth=0):
            if expr is None or _depth > 200:
                return expr
            if isinstance(expr, (list, tuple)):
                items = [rewrite(e, _depth + 1) for e in expr]
                if all(new is old for new, old in zip(items, expr)):
                    return expr
                return tuple(items) if isinstance(expr, tuple) else items
            if isinstance(expr, BinaryExpression):
                changed = False
                left, right = expr.left, expr.right
                if (expr.operator or "").strip().lower() in _EQ_OPS:
                    if isinstance(left, Identifier) and left.name in names:
                        left = QualifiedIdentifier(parts=[alias, left.name])
                        changed = True
                    if isinstance(right, Identifier) and right.name in names:
                        right = QualifiedIdentifier(parts=[alias, right.name])
                        changed = True
                new_left = rewrite(left, _depth + 1)
                new_right = rewrite(right, _depth + 1)
                if new_left is not left or new_right is not right:
                    changed = True
                if not changed:
                    return expr
                rewritten = copy.copy(expr)
                rewritten.left, rewritten.right = new_left, new_right
                return rewritten
            if not hasattr(expr, "__dataclass_fields__"):
                return expr
            rewritten = expr
            for f in expr.__dataclass_fields__:
                val = getattr(expr, f, None)
                new_val = rewrite(val, _depth + 1)
                if new_val is not val:
                    if rewritten is expr:
                        rewritten = copy.copy(expr)
                    setattr(rewritten, f, new_val)
            return rewritten

        rewritten_library = library
        for index, stmt in enumerate(library.statements):
            if isinstance(stmt, FunctionDefinition):
                new_body = rewrite(stmt.expression)
                if new_body is not stmt.expression:
                    if rewritten_library is library:
                        rewritten_library = copy.copy(library)
                        rewritten_library.statements = library.statements.copy()
                    rewritten_statement = copy.copy(stmt)
                    rewritten_statement.expression = new_body
                    rewritten_library.statements[index] = rewritten_statement
        return rewritten_library

    def _prefix_intra_library_refs(
        self, node: "SQLExpression", alias: str, def_names: set
    ) -> "SQLExpression":
        """Recursively rewrite bare CTE references to use library-prefixed names.

        When an included library definition references a sibling definition by bare name
        (e.g. 'Has Criteria Indicating Frailty'), this rewrites it to the prefixed form
        (e.g. 'AIFrailLTCF.Has Criteria Indicating Frailty') so the CTE reference matches
        the actual CTE name in the final SQL.
        """
        from .types import (
            SQLIdentifier, SQLSelect, SQLSubquery, SQLExists, SQLBinaryOp,
            SQLUnaryOp, SQLCase, SQLAlias, SQLCast, SQLFunctionCall,
            SQLUnion, SQLIntersect, SQLExcept, SQLJoin, SQLInterval,
            SQLArray, SQLList, SQLNamedArg, SQLAuditStruct,
            SQLStructFieldAccess, SQLLambda, SQLLambda2, SQLWindowFunction,
        )
        if node is None:
            return None

        if isinstance(node, SQLIdentifier):
            if node.quoted and node.name in def_names:
                return SQLIdentifier(name=f"{alias}.{node.name}", quoted=True)
            return node

        if isinstance(node, SQLSelect):
            node.from_clause = self._prefix_intra_library_refs(node.from_clause, alias, def_names)
            node.columns = [
                (self._prefix_intra_library_refs(c[0], alias, def_names), *c[1:])
                if isinstance(c, tuple)
                else self._prefix_intra_library_refs(c, alias, def_names)
                for c in node.columns
            ]
            if node.where:
                node.where = self._prefix_intra_library_refs(node.where, alias, def_names)
            if node.joins:
                node.joins = [self._prefix_intra_library_refs(j, alias, def_names) for j in node.joins]
            if node.group_by:
                node.group_by = [self._prefix_intra_library_refs(g, alias, def_names) for g in node.group_by]
            if node.having:
                node.having = self._prefix_intra_library_refs(node.having, alias, def_names)
            if node.order_by:
                node.order_by = [
                    (self._prefix_intra_library_refs(o[0], alias, def_names), *o[1:])
                    if isinstance(o, tuple)
                    else self._prefix_intra_library_refs(o, alias, def_names)
                    for o in node.order_by
                ]
            return node

        if isinstance(node, SQLSubquery):
            node.query = self._prefix_intra_library_refs(node.query, alias, def_names)
            return node

        if isinstance(node, SQLExists):
            node.subquery = self._prefix_intra_library_refs(node.subquery, alias, def_names)
            return node

        if isinstance(node, SQLBinaryOp):
            node.left = self._prefix_intra_library_refs(node.left, alias, def_names)
            node.right = self._prefix_intra_library_refs(node.right, alias, def_names)
            return node

        if isinstance(node, SQLUnaryOp):
            node.operand = self._prefix_intra_library_refs(node.operand, alias, def_names)
            return node

        if isinstance(node, SQLCase):
            if node.operand:
                node.operand = self._prefix_intra_library_refs(node.operand, alias, def_names)
            node.when_clauses = [
                (self._prefix_intra_library_refs(w, alias, def_names),
                 self._prefix_intra_library_refs(t, alias, def_names))
                for w, t in node.when_clauses
            ]
            if node.else_clause:
                node.else_clause = self._prefix_intra_library_refs(node.else_clause, alias, def_names)
            return node

        if isinstance(node, SQLAlias):
            node.expr = self._prefix_intra_library_refs(node.expr, alias, def_names)
            return node

        if isinstance(node, SQLCast):
            node.expression = self._prefix_intra_library_refs(node.expression, alias, def_names)
            return node

        if isinstance(node, SQLFunctionCall):
            node.args = [self._prefix_intra_library_refs(a, alias, def_names) for a in node.args]
            if node.order_by:
                node.order_by = [
                    (self._prefix_intra_library_refs(o_expr, alias, def_names), o_dir)
                    for o_expr, o_dir in node.order_by
                ]
            return node

        if isinstance(node, (SQLUnion, SQLIntersect, SQLExcept)):
            node.operands = [self._prefix_intra_library_refs(q, alias, def_names) for q in node.operands]
            return node

        if isinstance(node, SQLAuditStruct):
            node.result_expr = self._prefix_intra_library_refs(node.result_expr, alias, def_names)
            node.evidence_expr = self._prefix_intra_library_refs(node.evidence_expr, alias, def_names)
            return node

        if isinstance(node, SQLStructFieldAccess):
            node.expr = self._prefix_intra_library_refs(node.expr, alias, def_names)
            return node

        if isinstance(node, (SQLLambda, SQLLambda2)):
            node.body = self._prefix_intra_library_refs(node.body, alias, def_names)
            return node

        if isinstance(node, SQLWindowFunction):
            node.function_args = [self._prefix_intra_library_refs(a, alias, def_names) for a in node.function_args]
            node.partition_by = [self._prefix_intra_library_refs(p, alias, def_names) for p in node.partition_by]
            node.order_by = [
                (self._prefix_intra_library_refs(o[0], alias, def_names), *o[1:])
                if isinstance(o, tuple)
                else self._prefix_intra_library_refs(o, alias, def_names)
                for o in node.order_by
            ]
            return node

        if isinstance(node, SQLJoin):
            node.table = self._prefix_intra_library_refs(node.table, alias, def_names)
            if node.on_condition:
                node.on_condition = self._prefix_intra_library_refs(node.on_condition, alias, def_names)
            return node

        if isinstance(node, SQLInterval):
            if node.low:
                node.low = self._prefix_intra_library_refs(node.low, alias, def_names)
            if node.high:
                node.high = self._prefix_intra_library_refs(node.high, alias, def_names)
            return node

        if isinstance(node, SQLArray):
            node.elements = [self._prefix_intra_library_refs(e, alias, def_names) for e in node.elements]
            return node

        if isinstance(node, SQLList):
            node.items = [self._prefix_intra_library_refs(e, alias, def_names) for e in node.items]
            return node

        if isinstance(node, SQLNamedArg):
            node.value = self._prefix_intra_library_refs(node.value, alias, def_names)
            return node

        return node

    def _register_included_functions_in_inliner(self, inliner) -> None:
        """Register functions from all included libraries (including transitive) in the inliner."""
        if self._library_loader is None:
            return
        visited = set()

        def _scan_library(library_ast, alias_prefix):
            """Recursively scan a library AST and register its functions."""
            if library_ast is None:
                return
            key = (id(library_ast), alias_prefix)
            if key in visited:
                return
            visited.add(key)

            # Register function definitions from this library
            func_count = 0
            for stmt in library_ast.statements:
                if isinstance(stmt, FunctionDefinition):
                    inliner.register_function_from_ast(stmt, library_name=alias_prefix)
                    func_count += 1

            # Recursively process includes
            for inc in library_ast.includes:
                inc_alias = inc.alias or inc.path.rsplit(".", 1)[-1]
                inc_lib = self._load_required_library(inc.path, inc_alias)
                _scan_library(inc_lib, inc_alias)

        # Start from first-level includes
        for alias, lib_info in self._context.includes.items():
            lib_ast = getattr(lib_info, 'library_ast', None)
            if lib_ast:
                _scan_library(lib_ast, alias)
            elif self._library_loader:
                # Try loading via library_loader
                lib_path = lib_info.path if hasattr(lib_info, 'path') else alias
                lib_ast = self._load_required_library(lib_path, alias)
                _scan_library(lib_ast, alias)
