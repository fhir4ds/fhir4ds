# fhir4ds/cql — architecture
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

`fhir4ds/cql` converts CQL (Clinical Quality Language) libraries into DuckDB SQL. It contains a CQL lexer/parser producing an AST, the CQL-to-SQL translator (retrieve CTEs, expression/query/operator lowerings, fluent-function inlining, retrieve optimization), the DuckDB runtime layer that registers the SQL macros and Python UDFs the generated SQL calls, terminology adapters that resolve value sets, a FHIR data loader, a FHIR-package artifact distribution subsystem, and an HTTP `$cql` facade (`fhir4ds/cql/fhir_server/app.py`, `fhir4ds/cql/fhir_server/operations.py`).

## Module map

### `fhir4ds/cql/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/__init__.py` | package facade; re-exports translator classes and convenience functions | `translate_cql`, `get_resource_path` |
| `fhir4ds/cql/errors.py` | typed exception hierarchy for the CQL pipeline (lexing, parsing, translation, includes, unsupported features) | `CQLError`, `TranslationError`, `CircularIncludeError` |
| `fhir4ds/cql/paths.py` | package-root and packaged-resource path resolution | `get_package_root`, `get_resource_path` |
| `fhir4ds/cql/valueset_codes.py` | turns a FHIR ValueSet resource into an enumerable `{system, code, display}` member list | `iter_expansion_codes`, `extract_codes_from_valueset_resource`, `ValueSetExpansionError` |

The root is a thin surface: `__init__` re-exports the translator entry points and the single resource-path resolver, `errors.py` carries the exception vocabulary used by every stage, and `valueset_codes.py` is the shared value-set enumeration used by the loader and the dependency resolver. One rule the notes pin: a present ValueSet `expansion` IS the membership — `compose` is never re-read on top of it (`fhir4ds/cql/valueset_codes.py:243-256`).

### `fhir4ds/cql/parser/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/parser/lexer.py` | CQL tokenizer: keywords, multi-word keywords, literals, datetime literals, comments | `Lexer`, `KEYWORDS`, `MULTI_WORD_KEYWORDS`, `tokenize_cql` |
| `fhir4ds/cql/parser/parser.py` | recursive-descent parser for CQL R1.5 into the AST (4116 lines) | `CQLParser`, `parse_library`, `parse_expression`, `parse_query`, `parse_primary_expression` |
| `fhir4ds/cql/parser/ast_nodes.py` | dataclass AST nodes for CQL 1.5/2.0 (plain data containers) | `Library`, `Query`, `FunctionRef`, `BinaryExpression`, `Retrieve` |
| `fhir4ds/cql/parser/annotations.py` | text-level scanner for CQL comment annotation tags and CQL 2.0 parameter constraints | `parse_library_tags`, `extract_parameter_constraints`, `AnnotationTag` |

Lexer and parser cooperate as a classic pair: the lexer skips comments, so annotation tags are recovered by a separate text scan (`fhir4ds/cql/parser/annotations.py`) and attached by `parse_cql` (`fhir4ds/cql/parser/parser.py:4063-4067`). `ast_nodes.py` is deliberately pure data; `Library.parameter_constraints` is typed `List[Any]` only to avoid an import cycle with the annotations scanner (`fhir4ds/cql/parser/ast_nodes.py:132-136`).

### `fhir4ds/cql/translator/` (core orchestration and SQL assembly)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/translator/__init__.py` | translator package facade; re-exports, aliases, lazy deprecated legacy classes | `CQLToSQLTranslator`, `translate_cql`, `translate_library_to_sql`, `_DEPRECATED_LEGACY` |
| `fhir4ds/cql/translator/translator.py` | the orchestrator (4984 lines): library setup, definition translation, population SQL, function-CTE promotion, cycle detection | `CQLToSQLTranslator`, `translate_library`, `translate_library_to_sql`, `translate_library_to_population_sql`, `translate_definition` |
| `fhir4ds/cql/translator/context.py` | per-translation mutable state: scopes, symbols, parameters, patient context, measurement period | `SQLTranslationContext`, `ExprUsage`, `RowShape`, `DefinitionMeta`, `SymbolInfo` |
| `fhir4ds/cql/translator/types.py` | SQL expression AST (3599 lines): node hierarchy, precedence, SQLFragment with CTE post-passes | `SQLExpression`, `SQLFragment`, `SQLRetrieveCTE`, `SQLUnion`, `SQLEvidenceItem`, `PRECEDENCE` |
| `fhir4ds/cql/translator/cte_builder.py` | builds retrieve CTEs with precomputed property columns and multi-filter string encodings | `build_patient_demographics_cte`, `extract_retrieve_resource_type`, `decode_retrieve_filters` |
| `fhir4ds/cql/translator/cte_manager.py` | shapes definition SQL into per-patient CTEs (scalar/rows/value forms), rewrites CTE references (2904 lines) | `CTEManagerMixin`, `_wrap_definition_cte`, `_rewrite_cte_references_impl`, `generate_function_cte_name` |
| `fhir4ds/cql/translator/placeholder.py` | retrieve-placeholder mechanism: phase 1 emits `RetrievePlaceholder`s, resolved later to CTEs | `RetrievePlaceholder`, `resolve_placeholders`, `find_all_placeholders` |
| `fhir4ds/cql/translator/retrieve_optimizer.py` | three-phase retrieve optimization: property scan, CTE build, resolve + FHIRPath-call rewrite (2100 lines) | `run_optimization_phases`, `scan_definition_for_properties`, `optimize_rendered_property_access`, `derived_alias_refs` |
| `fhir4ds/cql/translator/derived_alias_refs.py` | phase-3 post-pass rewriting optimizer column substitutions back for derived-table FROMs | `fix_derived_alias_column_refs` |
| `fhir4ds/cql/translator/column_generation.py` | maps FHIRPath paths to precomputed column names/types for translator CTEs | `property_to_column_name`, `resolve_component_column_name`, `is_choice_type_column` |
| `fhir4ds/cql/translator/column_registry.py` | per-CTE registry of precomputed columns for reuse | `ColumnRegistry`, `ColumnInfo` |
| `fhir4ds/cql/translator/property_scanner.py` | walks a SQL AST collecting `fhirpath_*` calls for precompute planning | property-collection walker |
| `fhir4ds/cql/translator/include_handler.py` | processes CQL `include` statements: loading, cycle detection, included-define CTEs, CQL 2.0 `bind` | `IncludeHandlerMixin`, `_process_includes`, `_prefix_intra_library_refs` |
| `fhir4ds/cql/translator/library_resolver.py` | registers libraries and computes function-inlining order | `get_inlining_order`, `_extract_function_dependencies` |
| `fhir4ds/cql/translator/inference.py` | definition type/cardinality inference for navigation defines | `InferenceMixin`, `FHIR_TYPE_TO_CQL_TYPE`, `_infer_cardinality` |
| `fhir4ds/cql/translator/type_map.py` | post-translation static type map (CQL AST → CQL types, 1720 lines) | `TypeMapBuilder`, `infer_cql_type_compat` |
| `fhir4ds/cql/translator/argument_types.py` | static typing of function-call arguments for overload resolution | `argument_type`, `argument_types` |
| `fhir4ds/cql/translator/overload.py` | overload resolution authority: CQL type parsing, conversion ranking, least-converting rule | `parse_cql_type`, `conversion_rank`, `choose_overload` |
| `fhir4ds/cql/translator/overload_call.py` | call-site overload selection when argument static types are known | conservative least-converting picker |
| `fhir4ds/cql/translator/function_inliner.py` | inlines CQL library function bodies into call sites (SQL and CQL-AST variants), cycle detection, promoted CTEs | `FunctionInliner`, `inline_function`, `ParameterPlaceholder`, `PromotedFunctionRef` |
| `fhir4ds/cql/translator/function_registry.py` | registry plumbing for function-translation strategies | `FunctionTranslationRegistry`, `SimpleRename`, `PreTranslateStrategy` |
| `fhir4ds/cql/translator/fluent_functions.py` | translates CQL fluent function calls (`Condition.verified()`) by inlining library definitions (2655 lines) | `FluentFunctionRegistry`, `FluentFunctionTranslator`, `DeferredTemplateSubstitution` |
| `fhir4ds/cql/translator/fluent_function_loader.py` | discovers and parses standard `.cql` libraries, registers fluent functions | `FluentFunctionLoader`, `load_default_libraries` |
| `fhir4ds/cql/translator/status_filter_extractor.py` | extracts status-filter configs from fluent function bodies | `extract_status_filter`, `extract_all_status_filters` |
| `fhir4ds/cql/translator/terminology.py` | CQL Code/ValueSet/Concept literals and references to SQL | `TerminologyTranslator`, `CodeLiteral` |
| `fhir4ds/cql/translator/code_resolver.py` | tiny shim resolving code refs | code-ref resolution helper |
| `fhir4ds/cql/translator/directives.py` | CQL 2.0 `#DefaultComparisonPrecision` directive interpretation | `parse_comparison_precision_directive`, `resolve_effective_comparison_precision` |
| `fhir4ds/cql/translator/cql_version.py` | CQL spec-version policy (successor/predecessor Decimal step changes at 2.0) | `DEFAULT_CQL_VERSION`, `uses_minimum_precision_ordinals` |
| `fhir4ds/cql/translator/ast_helpers.py` | ASTHelpersMixin: alias collection, JOIN generation, scalar-subquery conversion, audit evidence (1967 lines) | `ASTHelpersMixin`, `_collect_defined_aliases`, `_inject_audit_evidence` |
| `fhir4ds/cql/translator/ast_utils.py` | pure SQL-AST introspection: CTE-reference collection, qualified-alias replacement, evidence filters | `collect_cte_references`, `replace_qualified_alias`, `extract_population_evidence_filters` |
| `fhir4ds/cql/translator/query_builder.py` | join-tracking helpers rewriting correlated scalar subqueries as LEFT JOINs | `SQLQueryBuilder`, `CTEReference` |
| `fhir4ds/cql/translator/ordered_lookups.py` | shares identical ordered first-resource lookups across let CTEs; ranks repeated lookups | `share_ordered_let_lookups`, `rank_repeated_lookups` |
| `fhir4ds/cql/translator/resource_unions.py` | dedups identical resource-union population CTEs | `render_shared_resource_unions` |
| `fhir4ds/cql/translator/correlation.py` | correlates EXISTS/scalar subqueries to the patient | `_correlate_exists_ast`, `_correlate_scalar_subquery` |
| `fhir4ds/cql/translator/correlate_counts.py` | count-correlation pass | count-correlation lowering |
| `fhir4ds/cql/translator/retrieve_config.py` | import-time terminology retrieve defaults from packaged JSON | `CODESYSTEM_PREFIXES`, `TERMINOLOGY_PROPERTY_DEFAULTS`, `VALUESET_PREFIX_CONFIG` |
| `fhir4ds/cql/translator/model_config.py` | schema version config (FHIR R4 / US Core / QI Core directories) | `ModelConfig`, `DEFAULT_MODEL_CONFIG` |
| `fhir4ds/cql/translator/fhir_schema.py` | FHIR R4 schema registry from StructureDefinition JSON | `FHIRSchemaRegistry`, `FHIRElement`, `FHIRResource` |
| `fhir4ds/cql/translator/profile_registry.py` | FHIR profile resolution from JSON config (equivalences, extension paths) | `ProfileRegistry`, `ExtensionInfo` |
| `fhir4ds/cql/translator/datatype_cardinality.py` | first-level element cardinality for datatype elements | cardinality table loader |
| `fhir4ds/cql/translator/component_codes.py` | blood-pressure LOINC component code mappings (JSON-backed) | BP component loader |
| `fhir4ds/cql/translator/fhirpath_builder.py` | fluent FHIRPath string builder with escaping | `FHIRPathBuilder`, `escape_fhirpath_string_literal` |
| `fhir4ds/cql/translator/warnings.py` | translation warning model and collection | `TranslationWarnings`, `WarningCategory` |
| `fhir4ds/cql/translator/parser_shims.py` | (see `fhir4ds/cql/parser/`) | type-specifier renderer |
| `fhir4ds/cql/translator/operators.py` | LEGACY operator translator, re-exported only with DeprecationWarning (AMUX-123) | `OperatorTranslator`, `_ensure_audit_struct` |
| `fhir4ds/cql/translator/functions.py` | LEGACY function translator (string/math/conversion/clinical/age handlers) | `FunctionTranslator` |
| `fhir4ds/cql/translator/queries.py` | LEGACY query translator, superseded by `fhir4ds/cql/translator/expressions/` | `QueryTranslator` |

The core directory is the orchestration hub: `translator.py` drives library setup (`_setup_context`, parameter processing, terminology registration) and per-definition translation; definitions lower through the expression mixins, emits `RetrievePlaceholder`s that `cte_builder.py`/`cte_manager.py` materialize into per-patient CTEs, and `retrieve_optimizer.py` precomputes FHIRPath property columns between phases. `types.py` is the SQL AST everything assembles into, with `SQLFragment` running the closing post-passes (CTE pruning, promotion-lookup join rewrite, lateral dedup). The three LEGACY modules (`operators.py`, `functions.py`, `queries.py`) are reachable only through the lazy `_DEPRECATED_LEGACY` map in `__init__.py` and are scheduled for removal (AMUX-123).

### `fhir4ds/cql/translator/expressions/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/translator/expressions/__init__.py` | defines `ExpressionTranslator` from mixins; function registry and definition-ref classification | `ExpressionTranslator`, `translate`, `_classify_definition_ref` |
| `fhir4ds/cql/translator/expressions/_core.py` | CoreMixin: literals, identifiers, parameter bindings, clinical literals (1771 lines) | `CoreMixin`, `_translate_literal`, `_translate_identifier`, `_parameter_binding_expression` |
| `fhir4ds/cql/translator/expressions/_operators.py` | OperatorsMixin: binary/unary operators, comparisons, membership, set ops, equivalence, closure-aware code ops (12801 lines) | `OperatorsMixin`, `_translate_binary_expression`, `_translate_in_op`, `_translate_equivalence_op` |
| `fhir4ds/cql/translator/expressions/_functions.py` | FunctionsMixin: FunctionRef dispatch, aggregates, arithmetic, conversions, ages (7182 lines) | `FunctionsMixin`, `_translate_function_ref`, `_translate_aggregate_pre`, `_wrap_list_aggregate` |
| `fhir4ds/cql/translator/expressions/_lists.py` | ListsMixin: list/collection/interval-literal/method lowering, First/Last windows, exists (4307 lines) | `ListsMixin`, `_translate_first_last_with_window`, `_translate_exists_expression` |
| `fhir4ds/cql/translator/expressions/_query.py` | QueryMixin: retrieve translation, query lowering, let-CTE promotion, aggregate fold, static inlining (10317 lines) | `QueryMixin`, `_translate_query`, `_promote_let_to_cte`, `resolve_additional_retrieve_filter` |
| `fhir4ds/cql/translator/expressions/_property.py` | PropertyMixin: FHIR property navigation, primitive `.value` stripping, choice-type COALESCE (2200 lines) | `PropertyMixin`, `_strip_primitive_value_segments`, `_flatten_fhirpath_source` |
| `fhir4ds/cql/translator/expressions/_temporal.py` | composition facade combining the five temporal sub-mixins | `TemporalMixin` |
| `fhir4ds/cql/translator/expressions/_temporal_comparisons.py` | temporal comparison operators (same/same-or-after/before/within, precision-aware) | `TemporalComparisonMixin`, `_translate_on_or_after_operator`, `_translate_within_operator` |
| `fhir4ds/cql/translator/expressions/_temporal_components.py` | temporal constructors and component extraction (Time/DateTime constructors, `year from X`) | `DateComponentMixin` |
| `fhir4ds/cql/translator/expressions/_temporal_duration.py` | duration/difference lowerings | duration helpers |
| `fhir4ds/cql/translator/expressions/_temporal_intervals.py` | interval operations: overlap decomposition, typed-list helpers, bound extraction (1260 lines) | `IntervalMixin`, `_try_decompose_interval_overlaps`, `_extract_interval_bounds` |
| `fhir4ds/cql/translator/expressions/_temporal_utils.py` | shared temporal utilities: precision truncation, operator-string parsing | `TemporalUtilsMixin`, `_truncate_to_precision`, `_parse_within_operator` |
| `fhir4ds/cql/translator/expressions/_utils.py` | shared private helpers: operator maps, fold accumulator typing, rows-to-list coercion (1742 lines) | `BINARY_OPERATOR_MAP`, `UNARY_OPERATOR_MAP`, `_coerce_query_rows_to_list` |
| `fhir4ds/cql/translator/expressions/_refstrategy.py` | shared definition-reference resolution strategy types (avoids import cycles) | `_RefKind`, `_RefStrategy` |

`__init__.py` composes the mixins into `ExpressionTranslator` and owns the function-name dispatch registry (plain handlers plus pre-translate hooks). Each `_*.py` is a topical mixin over the same SQL AST; the temporal sub-mixins are combined by `_temporal.py`. Shared state flows through `SQLTranslationContext` (`fhir4ds/cql/translator/context.py`).

### `fhir4ds/cql/translator/patterns/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/translator/patterns/aggregation.py` | pattern generators for First/Last/exists/aggregates (live lowerings live in expressions/) | `AggregationTranslator`, `AGGREGATE_FUNCTIONS` |
| `fhir4ds/cql/translator/patterns/joins.py` | with/without relationship clauses → EXISTS/NOT EXISTS patterns | `JoinTranslator` |
| `fhir4ds/cql/translator/patterns/retrieve.py` | retrieve → SQL subquery over the shared resources table | `RetrieveTranslator` |
| `fhir4ds/cql/translator/patterns/temporal.py` | temporal operator pattern helpers | `TemporalTranslator`, `PRECISION_LEVELS` |
| `fhir4ds/cql/translator/patterns/interval.py` | interval pattern lowering + module-level convenience functions | `IntervalTranslator`, `translate_collapse`, `translate_expand` |
| `fhir4ds/cql/translator/patterns/quantity.py` | quantity arithmetic pattern helpers | `QuantityTranslator` |

The notes repeatedly could not find non-test callers for these pattern classes and flag them as possibly dead or legacy-facing (the live lowerings live in `fhir4ds/cql/translator/expressions/`); see Open questions.

### `fhir4ds/cql/duckdb/` (runtime layer)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/duckdb/extension.py` | registers the bundled C++ extension and Python supplements; C++/Python conflict policy (634 lines) | `_try_load_bundled_cpp_extension`, `_register_python_supplements`, `_PYTHON_PREFERRED_CPP_CONFLICTS` |
| `fhir4ds/cql/duckdb/macros/audit.py` | audit-mode SQL macros propagating `(result, evidence)` structs through boolean connectives | `register_audit_macros`, `AUDIT_MACROS_SQL` |
| `fhir4ds/cql/duckdb/macros/list.py` | Tier 1 SQL macros for CQL list operators (766 lines) | `registerListMacros`, `First`, `Last`, `Skip`, `Take` |
| `fhir4ds/cql/duckdb/macros/math.py` | Tier 1 math macros plus the `cqlDivide` Python UDF | `cqlDivide` |
| `fhir4ds/cql/duckdb/macros/conversion.py` | Tier 1 type-conversion macros (ToString/ToInteger/ToDate/…) | `registerConversionMacros` |
| `fhir4ds/cql/duckdb/macros/datetime.py` | Tier 1 datetime macros | datetime macro registration |
| `fhir4ds/cql/duckdb/macros/aggregate.py` | aggregate SQL macros | aggregate macro registration |
| `fhir4ds/cql/duckdb/macros/valueset.py` | no-Python `ExpandValueSet` macro + `valueset_codes` backing table | `registerValuesetMacros`, `ExpandValueSet` |
| `fhir4ds/cql/duckdb/udf/interval.py` | CQL interval operator UDFs: parsing, relationship predicates, except/collapse/expand (4530 lines) | `registerIntervalUdfs`, `intervalOverlaps`, `collapse_intervals`, `intervalExcept` |
| `fhir4ds/cql/duckdb/udf/datetime.py` | CQL date/time arithmetic, difference, uncertain arithmetic, comparison UDFs (2652 lines) | `registerDatetimeUdfs`, `differenceInYears`, `cqlSameAsP`, `dateAddQuantity` |
| `fhir4ds/cql/duckdb/udf/quantity.py` | Quantity semantics: UCUM/pint conversion, comparison, arithmetic, ToQuantity (1901 lines) | `registerQuantityUdfs`, `quantityCompare`, `quantityDivide`, `toQuantity` |
| `fhir4ds/cql/duckdb/udf/math.py` | DEPRECATED math UDF layer (string-in/string-out), retained for compatibility (1130 lines) | `successorOf`, `predecessorOf`, `highBoundary` |
| `fhir4ds/cql/duckdb/udf/string.py` | DEPRECATED string UDFs; the regex UDFs still back Tier 1 macros | `cqlRegexMatches`, `_compile_cql_regex` |
| `fhir4ds/cql/duckdb/udf/list.py` | SingletonFrom/ElementAt/jsonConcat/children/descendants UDFs | `registerListUdfs`, `singletonFrom_scalar` |
| `fhir4ds/cql/duckdb/udf/logical.py` | Coalesce/Implies/AllTrue/AnyTrue/AllFalse/AnyFalse UDFs | `registerLogicalUdfs`, `logicalCoalesce` |
| `fhir4ds/cql/duckdb/udf/clinical.py` | Latest/Earliest and Claim principal diagnosis/procedure UDFs | `latest_scalar`, `earliest_scalar` |
| `fhir4ds/cql/duckdb/udf/age.py` | CQL age operator family via the duration engine | `_age_with_uncertainty` |
| `fhir4ds/cql/duckdb/udf/ratio.py` | FHIR Ratio value extraction and comparison UDFs | `ratioCompare`, `RatioToString` |
| `fhir4ds/cql/duckdb/udf/valueset.py` | code-extraction and valueset-membership UDFs (Python mirrors of the C++ extension) | `extractAllCodes`, membership factories |
| `fhir4ds/cql/duckdb/udf/conversion.py` | ConvertsTo*/To* conversion-check UDFs | `registerConversionCheckUdfs` |
| `fhir4ds/cql/duckdb/udf/variable.py` | per-connection CQL variable store exposed as `setvariable`/`getvariable` macros | `registerVariableUdfs` |
| `fhir4ds/cql/duckdb/udf/system_resolver.py` | FHIR code-system identifier normalization (OID↔URL, SNOMED suffixes) | `SystemResolver` |

`extension.py` is the composition point: it loads the bundled C++ extension when present and registers Python supplements around it, with Python shadowing C++ by SQL macro rather than re-registration. UDF modules implement the CQL semantic surface the generated SQL calls; several carry explicit Python/C++ lockstep requirements (see Invariants).

### `fhir4ds/cql/terminology/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/terminology/endpoint.py` | structural `TerminologyEndpoint` Protocol shared by all adapters | `TerminologyEndpoint` |
| `fhir4ds/cql/terminology/factory.py` | env-driven adapter factory (`FHIR4DS_TERMINOLOGY_*`) | `get_terminology_endpoint` |
| `fhir4ds/cql/terminology/http_adapter.py` | HTTP FHIR terminology adapter with circuit breaker (809 lines) | `HTTPTerminologyEndpoint` |
| `fhir4ds/cql/terminology/in_process_adapter.py` | in-process medterm4ds-backed adapter (1190 lines) | `InProcessTerminologyEndpoint`, `prefer_terminology_layout` |
| `fhir4ds/cql/terminology/vsac_adapter.py` | VSAC (NLM Value Set Authority Center) FHIR adapter | `VCACTerminologyEndpoint` |
| `fhir4ds/cql/terminology/umls_adapter.py` | UMLS UTS adapter for value-set building (search only) | `UMLSTerminologyEndpointError` |
| `fhir4ds/cql/terminology/closure.py` | populates the `terminology_closure` table for subsumption operators | `build_closure_table`, `ClosureReport` |
| `fhir4ds/cql/terminology/code_refs.py` | static code-reference resolution for the closure builder | code-info resolution helpers |
| `fhir4ds/cql/terminology/system_mappings.py` | UMLS/medterm4ds source mnemonic → FHIR canonical URL table | `_SOURCE_MNEMONIC_TO_URL` |

Adapters satisfy the Protocol structurally (no inheritance); `factory.py` is the single entry point and returns None in the default (no-terminology) configuration. Capability refusals escalate as `TerminologyCapabilityError`; only transient faults feed the circuit breaker (`fhir4ds/cql/terminology/in_process_adapter.py:535-547`).

### `fhir4ds/cql/loader/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/loader/fhir_loader.py` | FHIR data ingestion into DuckDB: bundles, NDJSON, files, directories, ValueSet ingestion (1551 lines) | `FHIRDataLoader`, `load_bundle`, `load_valuesets` |
| `fhir4ds/cql/loader/auto_coder.py` | auto-coding of text-only CodeableConcepts via terminology search with a DuckDB cache (941 lines) | `AutoCoder`, `AutoCoderConfig`, `augment_resource` |
| `fhir4ds/cql/loader/autocoding_extension.py` | the `autocoding` FHIR extension builder/parser carried by auto-coded Codings | `build_autocoding_extension`, `AUTOCODING_EXTENSION_URLS` |
| `fhir4ds/cql/loader/notes_pipeline.py` | free-text clinical notes → derived FHIR resources via medterm4ds (1070 lines) | `NotesPipeline`, `extract_resources` |
| `fhir4ds/cql/loader/notes_text_extractor.py` | zero-dependency text-fragment extraction from resource dicts | text-fragment walker |
| `fhir4ds/cql/loader/derived_resources.py` | medterm4ds `result_type` → FHIR resource type mapping | `resource_type_for`, `RESULT_TYPE_TO_RESOURCE` |
| `fhir4ds/cql/loader/derived_from_text_extension.py` | provenance extension linking derived resources to source text spans | `build_derived_from_text_extension` |
| `fhir4ds/cql/loader/category.py` | resource-type → discovery-category mapping (stdlib only) | `resolve_category`, `normalize_text` |

### `fhir4ds/cql/artifacts/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/artifacts/__init__.py` | subpackage facade | re-exports |
| `fhir4ds/cql/artifacts/registry.py` | registry/feed/tarball location and download for FHIR packages | `RegistryClient`, `PackageSource` |
| `fhir4ds/cql/artifacts/feed.py` | hardened parser for untrusted FHIR package-feed RSS bytes | `parse_feed`, `FeedParseError` |
| `fhir4ds/cql/artifacts/store.py` | content-addressed on-disk package store (sha256 blobs) | `Store`, `sha256_bytes` |
| `fhir4ds/cql/artifacts/closure.py` | pure include-closure walker over package artifacts | `ClosureGraph`, closure walker |
| `fhir4ds/cql/artifacts/resolve.py` | pipeline locate → download → store → extract → walk → materialise; lock build/verify | `resolve_closure`, `build_lock`, `verify_closure` |
| `fhir4ds/cql/artifacts/lock.py` | pure lock identity projection: serialize/parse/digest/compare | `read_lock`, `write_lock` siblings live in resolve |
| `fhir4ds/cql/artifacts/loader.py` | adapts a resolved closure to the translator's `library_loader` seam | `PackageLibraryLoader` |
| `fhir4ds/cql/artifacts/publisher.py` | builds FHIR packages and deterministic `.tgz` tarballs; compile verdicts | `build_package`, `write_tarball`, `build_feed` |
| `fhir4ds/cql/artifacts/readiness.py` | terminology readiness reporting (resolved/gated/missing/drifted) | readiness report serialisers |
| `fhir4ds/cql/artifacts/transport.py` | stdlib HTTP transport with injected-substitute protocol | `Transport`, `UrllibTransport` |
| `fhir4ds/cql/artifacts/resources.py` | lazy access to packaged artifact data files | `gated_terminology_patterns` |

### Other subpackages

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/dependency/resolver.py` | scans local `.cql`/JSON directories to resolve libraries and value sets | `DependencyResolver`, `resolve_valueset` |
| `fhir4ds/cql/dependency/cache.py` | content-hash-validated in-memory cache of dependency-resolution results | `DependencyCache` |
| `fhir4ds/cql/library/resolver.py` | placeholder module — declares `LibraryResolver`, body not implemented | `LibraryResolver` |
| `fhir4ds/cql/evaluator/context.py` | skeletal evaluation-context hierarchy; `evaluate_expression` raises `NotImplementedError` | `EvaluationContext`, `PatientContext`, `PopulationContext` |
| `fhir4ds/cql/types/typeref.py` | canonical structural CQL type-name representation | `CQLTypeRef`, `ANY_TYPE` |
| `fhir4ds/cql/fhir_server/app.py` | dependency-free threaded HTTP server exposing `$cql` | `CQLHTTPServer`, `create_http_server` |
| `fhir4ds/cql/fhir_server/operations.py` | orchestrates the `$cql` operation: request body → (status, response) | `handle_cql_operation` |
| `fhir4ds/cql/fhir_server/parameters.py` | parses FHIR `Parameters` request bodies into `CQLRequest` (534 lines) | `parse_cql_request`, `operation_outcome` |
| `fhir4ds/cql/fhir_server/result_serializer.py` | serializes evaluation results into FHIR Parameters (679 lines) | `serialize_evaluation_result`, `serialize_value` |
| `fhir4ds/cql/fhir_server/types.py` | frozen contract dataclasses and extension URL constants for the facade | `CQLRequest`, `CQLErrorCategory`, `DATA_ABSENT_REASON_URL` |
| `fhir4ds/cql/resources/` | packaged read-only data: FHIR R4 StructureDefinitions, versioned schema dirs, terminology defaults, profiles, standard `.cql` libraries | loaded via `fhir4ds/cql/paths.py:10` |

## How it fits together

1. A caller invokes `translate_cql` / `translate_library_to_sql` (exported from `fhir4ds/cql/__init__.py` and `fhir4ds/cql/translator/__init__.py`), optionally through `CQLToSQLTranslator.translate_library_to_population_sql` for population shape.
2. `parse_cql` (`fhir4ds/cql/parser/`) tokenizes and parses the library text into a `Library` AST; annotation tags and parameter constraints are recovered from block comments by `fhir4ds/cql/parser/annotations.py` because the lexer skips comments.
3. Includes and dependencies resolve: `fhir4ds/cql/translator/include_handler.py` loads included libraries (via a loader seam, possibly `fhir4ds/cql/artifacts/loader.py` for package-resolved content or `fhir4ds/cql/dependency/resolver.py` for local directories), detects cycles, and translates included libraries; `fhir4ds/cql/translator/library_resolver.py` computes function-inlining order.
4. `CQLToSQLTranslator` (`fhir4ds/cql/translator/translator.py`) prepares the library: `_setup_context` builds the `SQLTranslationContext`, processes parameters (before includes, per `fhir4ds/cql/translator/translator.py:501-1000` notes), registers code systems then value sets, resolves the comparison-precision directive, and runs cycle detection over the definition graph (parameter defaults included, `fhir4ds/cql/translator/translator.py:3105-3115`).
5. A function-CTE promotion pre-scan (`fhir4ds/cql/translator/translator.py:3501-4500`) selects hot library functions to materialize as CTEs; retrieval retrieves are emitted as `RetrievePlaceholder`s (`fhir4ds/cql/translator/placeholder.py`).
6. Each definition body lowers through `ExpressionTranslator` (`fhir4ds/cql/translator/expressions/`): literals/identifiers/parameters (`_core.py`), operators and membership (`_operators.py`), functions and aggregates (`_functions.py`), lists and First/Last (`_lists.py`), queries/lets/folds (`_query.py`), property navigation (`_property.py`), and temporal operators (the `_temporal_*.py` mixins). Overloads are chosen by `fhir4ds/cql/translator/overload.py` using argument types from `fhir4ds/cql/translator/argument_types.py`.
7. `fhir4ds/cql/translator/retrieve_optimizer.py` runs its three phases to build retrieve CTEs with precomputed FHIRPath columns (`fhir4ds/cql/translator/cte_builder.py`, `fhir4ds/cql/translator/column_generation.py`), then `fhir4ds/cql/translator/cte_manager.py` shapes every definition into a per-patient CTE and rewrites CTE references; `fhir4ds/cql/translator/types.py`' `SQLFragment` runs the closing post-passes (CTE dedup/pruning, lateral dedup, promotion-lookup joins).
8. The generated SQL is executed on DuckDB, where `fhir4ds/cql/duckdb/extension.py` has registered the bundled C++ extension plus the Python UDF/macro supplements in `fhir4ds/cql/duckdb/macros/` and `fhir4ds/cql/duckdb/udf/`. Value-set membership and subsumption are backed by terminology adapters (`fhir4ds/cql/terminology/`) and the `terminology_closure` table built by `fhir4ds/cql/terminology/closure.py`.
9. Data reaches DuckDB through `fhir4ds/cql/loader/fhir_loader.py` (optionally auto-coded by `fhir4ds/cql/loader/auto_coder.py` and augmented by the notes pipeline). External HTTP consumers use the `$cql` facade: `fhir4ds/cql/fhir_server/app.py` → `operations.py` → `parameters.py` → translation/evaluation → `result_serializer.py`.

## Dependencies

Inward (who uses this package, per the notes' caller columns):
- `fhir4ds/operations/capabilities/` (`evaluate.py`, `translate.py`, `schema.py`, `schema_tree.py`) call `translate_cql`, `translate_library_to_sql`, `get_resource_path`.
- `conformance/scripts/run_cql.py`, `benchmarks/scaling/run_measures.py`, `web/cql-clinic/scripts/verify_lessons.py`, `web/wasm-demo/scripts/prepare_cms_data.py` (regex-patches audit SQL).
- `fhir4ds/dqm/artifacts.py` calls `DependencyResolver.resolve_valueset`; `fhir4ds/piqi/terminology.py` builds terminology endpoints.
- medterm4ds (external repo) backs the in-process terminology adapter and the notes pipeline.

Outward (what this package uses, per the notes' Dependencies sections):
- `duckdb` (connection, UDF registration, macros), stdlib (`http.server` in the facade, `urllib` in `transport.py`, `xml.etree` in `feed.py`), `httpx` (`fhir4ds/cql/terminology/http_adapter.py`), `pint` (quantity units in `fhir4ds/cql/duckdb/udf/quantity.py`), orjson/json for resource parsing, `rx`/regex machinery in the UDF string layer.
- The optional bundled C++ extension (`extensions/cql`) that Python UDFs must mirror (see Invariants).
- medterm4ds is imported lazily by `fhir4ds/cql/loader/notes_pipeline.py` and must NOT be imported by `prefer_terminology_layout` (`fhir4ds/cql/terminology/in_process_adapter.py:73-76`).

## Resources

- `fhir4ds/cql/resources/` — packaged read-only data resolved by `get_resource_path` (`fhir4ds/cql/paths.py:10`); it must stay inside the installed wheel. Contents: `fhir4ds/cql/resources/fhir/r4` (16 StructureDefinitions + 4 config JSON), `fhir4ds/cql/resources/schema/` (5 versioned model dirs incl. `fhir4ds/cql/resources/schema/fhir-r4-4.0.1`), `fhir4ds/cql/resources/terminology/` (7 config JSON), `fhir4ds/cql/resources/profiles/` (4 JSON), `fhir4ds/cql/resources/cql/` (standard libraries: FHIRHelpers, QICoreCommon, Status, …), `fhir4ds/cql/resources/artifact/` (`gated_terminology_patterns.json`).
- DuckDB tables created at runtime: `terminology_closure` (`fhir4ds/cql/terminology/closure.py:79-81`), `valueset_codes` (`fhir4ds/cql/duckdb/macros/valueset.py`), the AutoCoder cache table (`AutoCoder.CACHE_TABLE`).
- Artifact store layout: `<root>/blobs/<sha256>/` plus `<root>/index.json` (`fhir4ds/cql/artifacts/store.py`).

## Invariants and traps

- `fhir4ds/cql/translator/__init__.py:262-265` — legacy classes are deliberately excluded from `__all__`; a star-import must neither load legacy modules nor warn.
- `fhir4ds/cql/translator/cql_version.py:60-67` — `DEFAULT_CQL_VERSION` is `2.0` by policy (conformance fixtures are gated on 2.0 successor/predecessor semantics); changing it shifts the conformance baseline.
- `fhir4ds/cql/parser/lexer.py:727-734` — there is deliberately NO `properly contains` keyword entry (FHIR-43): pre-tokenizing it once let a non-existent operator reach DuckDB as raw SQL. Do not re-add it.
- `fhir4ds/cql/translator/cte_manager.py:1528-1534` — already-aliased columns must be unwrapped, not re-aliased, when renaming to `value`; re-aliasing emits `x AS "C" AS "value"` (FHIR4-62, DuckDB parser error).
- `fhir4ds/cql/translator/cte_manager.py:49-63` — audit macros use TEXTUAL substitution, so nested audit chains must stay flattened (`_flatten_audit_tree`); a 7-level chain expanded each leaf 4096× and hung the planner.
- `fhir4ds/cql/translator/expressions/_query.py:3566-3589` — let-CTE names must include an occurrence counter; without it a fluent function inlined twice overwrote the first CTE body and silently dropped rows (CMS156).
- `fhir4ds/cql/translator/expressions/_query.py:120-133` — retrieve CTE names are a data channel (`"<ResourceType>: <terminology>"`); changing the naming convention breaks resource-type recovery.
- `fhir4ds/cql/translator/expressions/_lists.py:2060-2072` — `Last` must mirror every sort key (direction AND null ordering); DuckDB's `default_null_order` makes `ORDER BY X DESC` alone misread the CQL tail for nullable keys.
- `fhir4ds/cql/translator/ast_helpers.py:70-77` — alias collection must walk every child node generically; a static attribute list previously emptied Hospice/PalliativeCare defines (CMS347, CMS136).
- `fhir4ds/cql/translator/function_inliner.py:68` vs `fhir4ds/cql/errors.py:67` — two DIFFERENT `TranslationError` classes exist; catching one does not catch the other.
- `fhir4ds/cql/duckdb/udf/datetime.py:1616-1617` — the above-seconds truncation in `dateAddQuantity` keys off the quantity unit and must stay before any Time/Date branching; the C++ mirror must stay in lockstep.
- `fhir4ds/cql/duckdb/udf/valueset.py:184`, `fhir4ds/cql/duckdb/udf/valueset.py:396`, `fhir4ds/cql/duckdb/udf/valueset.py:434` — the Python code-extraction helpers have direct C++ mirrors in `extensions/cql/src/cql/valueset.cpp`; diverging one side silently breaks cross-engine parity.
- `fhir4ds/cql/duckdb/macros/list.py:9-10` — macro names colliding with DuckDB built-ins must be referenced via the `system.` prefix inside macro bodies, or the macro shadows itself and recurses infinitely.
- `fhir4ds/cql/translator/argument_types.py:70-75` — if `path2Type.json` fails to load, `_PATH2TYPE` silently becomes empty (WARNING only) and all FHIR navigation stays untyped for overload resolution.
- `fhir4ds/cql/loader/auto_coder.py:430` — INV-9: `augment_resource` must never raise; the blanket `except Exception` is load-bearing for the load pipeline.
- `fhir4ds/cql/artifacts/feed.py:73-78` — the feed size cap is checked BEFORE any XML work, and DOCTYPE/ENTITY declarations are rejected on raw bytes because `xml.etree` expands internal entities.
- `fhir4ds/cql/artifacts/registry.py:10-12` — per-version registry metadata omits dependencies, so closure resolution requires the tarball; a lock is load-bearing, not decorative.

## Open questions

- The `fhir4ds/cql/translator/patterns/` classes (`AggregationTranslator`, `TemporalTranslator`, `JoinTranslator`, `RetrieveTranslator`, `IntervalTranslator`, `QuantityTranslator`) had no non-test callers found in the notes; whether they are a retained public pattern API or dead code is unresolved (raised across `fhir4ds/cql/translator/patterns/aggregation.py`, `temporal.py`, `joins.py` notes).
- Removal plan and current importability of the LEGACY translator modules behind `_DEPRECATED_LEGACY` (`operators.py`, `functions.py`, `queries.py`, `library_resolver` legacy names) — removal tracked as AMUX-123, modules not inspected (`fhir4ds/cql/translator/__init__.py` notes).
- `fhir4ds/cql/evaluator/context.py` is skeletal: both `PatientContext.evaluate_expression` and `PopulationContext.evaluate_expression` raise `NotImplementedError` and no code constructs these classes; the intended consumer does not yet exist.
- `fhir4ds/cql/library/resolver.py` is an unimplemented placeholder (declares `LibraryResolver`, body is a comment).
- Which of the unversioned vs versioned `.cql` copies under `fhir4ds/cql/resources/cql/` `FluentFunctionLoader` prefers, and whether the unversioned copies differ semantically from their versioned twins (per the packaged-resources notes file).
- Whether `audit_or` vs `audit_or_all` selection (audit strategy) is configured purely through the translator (`fhir4ds/cql/duckdb/macros/audit.py` notes could not see the configuration site).
- Whether `fhir4ds/cql/translator/types.py`' promotion-rewrite debug globals (`_PJ_DEBUG` etc.) and `SQLFragment.to_sql` single-call assumption interact safely with union-rendered bodies (`fhir4ds/cql/translator/types.py` notes).
- Several symbols had "no non-test caller found" in the notes (e.g. `fhir4ds/cql/translator/inference.py` `_infer_cardinality`, `fhir4ds/cql/translator/overload.py` `choose_overload`, `fhir4ds/cql/translator/query_builder.py` `CTEReference` fields); whether they are dead, test-only, or reached dynamically was not established.
- No notes file in this set was flagged as a BLOCKED unit by the parent; if any unit was skipped upstream, it was not documented here.

