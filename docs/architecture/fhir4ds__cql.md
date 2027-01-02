# fhir4ds.cql — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

`fhir4ds/cql` is the CQL (Clinical Quality Language) engine: it parses CQL R1.5/CQL 2.0 source, translates it to DuckDB SQL, and executes that SQL against loaded FHIR R4 data. Around that core it ships a DuckDB runtime layer (native SQL macros plus Python and Arrow UDFs, with an optional bundled C++ extension), a terminology adapter layer, the FHIR `$cql` HTTP facade, the FHIR data loader with the medterm4ds auto-coding / notes pipelines, and a package-artifact distribution subsystem (publish / resolve / pin).

## Module map

### package root (`fhir4ds/cql`)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/__init__.py` | Package facade: re-exports the translator class, convenience functions, SQL AST types; lazy deprecated legacy aliases. | `CQLToSQLTranslator`, `translate_cql`, `TranslationResult`, `_DEPRECATED_LEGACY` |
| `fhir4ds/cql/errors.py` | Typed exception hierarchy for the CQL pipeline, per pipeline stage. | `CQLError`, `ParseError`, `TranslationError`, `CircularIncludeError` |
| `fhir4ds/cql/paths.py` | Resolves the package root and packaged resource paths; deliberately avoids `Path.resolve()` for WASM. | `get_package_root`, `get_resource_path` |
| `fhir4ds/cql/valueset_codes.py` | FHIR R4 ValueSet expansion semantics: enumerate `{system, code, display}` members from a ValueSet resource. | `iter_expansion_codes`, `extract_codes_from_valueset_resource`, `ValueSetExpansionError` |

These four are the thin entry shell: everything else lives in the sub-packages below, and `paths.py` is the single resolver for the data in `fhir4ds/cql/resources`.

### `fhir4ds/cql/parser`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/parser/lexer.py` | CQL tokenizer: keywords (exact-then-lowercase lookup), strings, datetime literals, multi-word keywords. | `tokenize_cql`, `TokenType`, `KEYWORDS`, `MULTI_WORD_KEYWORDS` |
| `fhir4ds/cql/parser/parser.py` | Recursive-descent parser building the AST; library-level parsing plus CQL 2.0 `#` directives. | `CQLParser`, `parse_expression` |
| `fhir4ds/cql/parser/ast_nodes.py` | Dataclass AST nodes (plain data, no methods); preserves authored raw text for exact decimal/ratio round-trips. | `Library`, `Query`, `Literal`, `Quantity`, `IncludeDefinition` |
| `fhir4ds/cql/parser/annotations.py` | Pure text-level scanner for comment annotation tags and CQL 2.0 parameter constraints (the lexer skips comments). | `parse_library_tags`, `extract_parameter_constraints` |

Flow is strictly linear: lexer tokens feed the parser, which constructs `ast_nodes` dataclasses; annotations are recovered from raw source text separately.

### `fhir4ds/cql/translator` (orchestration and shared state)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/translator/translator.py` | The main `CQLToSQLTranslator`: constructor, context/schema wiring, population SQL assembly. | `CQLToSQLTranslator`, `SQLTranslationContext`, `translate_definition` |
| `fhir4ds/cql/translator/context.py` | Translation-context data layer: symbols, scopes, definition metadata and scalar Boolean classification. | `SQLTranslationContext`, `DefinitionMeta`, `SymbolInfo`, `Scope`, `RowShape` |
| `fhir4ds/cql/translator/types.py` | The SQL fragment AST dataclasses (3599 lines) used by every lowering pass. | `SQLExpression`, `SQLSelect`, `SQLFunctionCall`, `SQLLiteral` |
| `fhir4ds/cql/translator/include_handler.py` | Processes CQL `include` statements: load, cycle detection, cross-library translation cache. | `IncludeHandlerMixin`, `_process_includes` |
| `fhir4ds/cql/translator/cte_manager.py` | CTE creation helpers: typed nullable scalar Boolean projections, full-audit pre-compute CTEs, promoted functions, audit-tree flattening and patient correlation. | `CTEManagerMixin`, `_wrap_definition_cte`, `generate_function_cte_name`, `_flatten_audit_tree` |
| `fhir4ds/cql/translator/cte_builder.py` | Builds retrieve CTEs with precomputed columns; encodes multi-filter/equivalent-terminology variants on the valueset string. | `build_retrieve_cte`, `encode_retrieve_filter`, `decode_retrieve_filters` |
| `fhir4ds/cql/translator/column_generation.py` | Maps FHIRPath paths to precomputed column names/types for translator-managed CTEs. | `property_to_column_name`, `build_column_definitions`, `is_component_where_pattern` |
| `fhir4ds/cql/translator/column_registry.py` | Tracks precomputed columns per CTE; answers which column answers a FHIRPath. | `ColumnRegistry`, `ColumnInfo` |
| `fhir4ds/cql/translator/retrieve_optimizer.py` | Orchestrates the three-phase retrieve optimization (scan, build CTEs, resolve+optimize). | `scan_definition_for_properties`, `optimize_property_access`, `run_optimization_phases` |
| `fhir4ds/cql/translator/placeholder.py` | Retrieve placeholders: Phase 1 emits `RetrievePlaceholder` nodes, Phase 3 resolves them. | `RetrievePlaceholder`, `resolve_placeholders`, `find_all_placeholders` |
| `fhir4ds/cql/translator/property_scanner.py` | Walks a SQL AST collecting every `fhirpath_*` property access for column planning. | `scan_ast_for_properties`, `PropertyAccess` |
| `fhir4ds/cql/translator/derived_alias_refs.py` | Phase-3 post-pass rewriting optimizer column substitutions for derived-table FROMs. | `fix_derived_alias_column_refs` |
| `fhir4ds/cql/translator/resource_unions.py` | Deduplicates identical resource-union CTE bodies by projecting from the first definition. | `render_shared_resource_unions` |
| `fhir4ds/cql/translator/correlate_counts.py` | Post-pass fixing cross-patient correlation of flattened Count subqueries. | `correlate_count_subqueries` |
| `fhir4ds/cql/translator/ordered_lookups.py` | Shares/hoists patient-correlated ordered "first resource" scalar lookups. | `share_ordered_let_lookups`, `rank_repeated_lookups` |
| `fhir4ds/cql/translator/query_builder.py` | Join-tracking: records CTE references so correlated scalars become LEFT JOINs. | `SQLQueryBuilder`, `CTEReference` |
| `fhir4ds/cql/translator/ast_helpers.py` | AST inspection/manipulation mixin: alias collection, join generation, fhirpath-source rewriting. | `ASTHelpersMixin`, `_collect_defined_aliases` |
| `fhir4ds/cql/translator/ast_utils.py` | Pure AST-introspection helpers answering structural questions about SQL nodes. | `select_has_column`, `ast_has_node_type`, `infer_sql_type_from_ast` |
| `fhir4ds/cql/translator/correlation.py` | Patient-id correlation mixin: wraps subqueries/unions/retrieves with patient_id. | `CorrelationMixin`, `_wrap_ast_with_patient_id` |
| `fhir4ds/cql/translator/fluent_functions.py` | Translates CQL fluent function calls (dot syntax) by resolving and inlining library functions. | `FluentFunctionTranslator`, `FluentFunctionRegistry` |
| `fhir4ds/cql/translator/fluent_function_loader.py` | Discovers CQL libraries and registers their fluent functions with the inliner. | `FluentFunctionLoader`, `load_default_libraries` |
| `fhir4ds/cql/translator/function_inliner.py` | Macro-style expansion of CQL function calls with cycle/depth protection. | `FunctionInliner`, `expand_function`, `detect_cycles` |
| `fhir4ds/cql/translator/status_filter_extractor.py` | Extracts status-filter configs from fluent function bodies, replacing a hardcoded table. | `extract_status_filter`, `extract_all_status_filters` |
| `fhir4ds/cql/translator/terminology.py` | Lowers terminology constructs (ValueSet/CodeSystem refs, membership, equivalence). | `TerminologyTranslator`, `translate_in_valueset` |
| `fhir4ds/cql/translator/inference.py` | Static CQL type inference mixin: topological sorting, dependency extraction, type inference. | `InferenceMixin`, `_infer_cql_type` |
| `fhir4ds/cql/translator/type_map.py` | Two-layer typing: `TypeMapBuilder` (facade authority, "never guesses") and the compat inferrer. | `TypeMapBuilder`, `infer_cql_type_compat` |
| `fhir4ds/cql/translator/overload.py` | Single authority for CQL 1.5 overload resolution (least-converting rule). | `resolve_least_converting`, `TypeModel`, `conversion_rank` |
| `fhir4ds/cql/translator/overload_call.py` | Call-site overload selection when argument static types are known. | `choose_call_overload`, `ResolvedOverload` |
| `fhir4ds/cql/translator/argument_types.py` | Static typing of call arguments from the CQL AST. | `argument_type`, `argument_types` |
| `fhir4ds/cql/translator/directives.py` | CQL 2.0 `#DefaultComparisonPrecision` directive parsing and inheritance. | `parse_comparison_precision_directive`, `resolve_effective_comparison_precision` |
| `fhir4ds/cql/translator/cql_version.py` | CQL spec-version policy (1.5.3 vs 2.0 ordinal semantics). | `DEFAULT_CQL_VERSION`, `uses_minimum_precision_ordinals` |
| `fhir4ds/cql/translator/function_registry.py` | Data-driven dispatch registry mapping CQL function calls to SQL strategies. | `FunctionTranslationRegistry`, `SimpleRename` |
| `fhir4ds/cql/translator/fhir_schema.py` | FHIR R4 schema registry loaded from StructureDefinition JSON. | `FHIRSchemaRegistry`, `get_element_type`, `is_multi_valued_element` |
| `fhir4ds/cql/translator/model_config.py` | Schema-version configuration (FHIR R4 / US Core / QI Core directories). | `ModelConfig`, `DEFAULT_MODEL_CONFIG` |
| `fhir4ds/cql/translator/profile_registry.py` | Profile resolution registry from JSON config, replacing hardcoded profile dicts. | `ProfileRegistry`, `ExtensionInfo` |
| `fhir4ds/cql/translator/datatype_cardinality.py` | First-level element cardinality for complex datatypes/primitives. | `datatype_element_cardinality` |
| `fhir4ds/cql/translator/component_codes.py` | Shared loader for blood-pressure LOINC component code mappings. | `_COMPONENT_CODES` |
| `fhir4ds/cql/translator/temporal_fields.py` | Module-level metadata: which FHIR elements/columns are temporal. | `TEMPORAL_FHIR_TYPES`, `TEMPORAL_BOUND_COLUMN_NAMES` |
| `fhir4ds/cql/translator/retrieve_config.py` | Config-backed defaults for terminology-bearing retrieves (loaded once at import). | `TERMINOLOGY_PROPERTY_DEFAULTS`, `MEDICATION_REFERENCE_ALTERNATIVES` |
| `fhir4ds/cql/translator/parser_shims.py` | Renders a type-specifier AST node to its CQL type string (dispatch by class name). | `type_specifier_to_cql_string` |
| `fhir4ds/cql/translator/fhirpath_builder.py` | Fluent builder for safe FHIRPath string construction. | `FHIRPathBuilder`, `escape_fhirpath_string_literal` |
| `fhir4ds/cql/translator/warnings.py` | Translation warning model (categories, collection, reporting). | `TranslationWarnings`, `WarningCategory` |
| `fhir4ds/cql/translator/code_resolver.py` | Deprecated lazy import shim for the terminology closure's code-ref resolver. | `resolve_code_ref_for_library` |

### `fhir4ds/cql/translator/expressions` (live expression lowering)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/translator/expressions/__init__.py` | Package entry: assembles `ExpressionTranslator` from the mixins; lazy function registry. | `ExpressionTranslator`, `_classify_definition_ref` |
| `fhir4ds/cql/translator/expressions/_core.py` | Core mixin: literals, identifiers, parameter bindings, clinical literals. | `CoreMixin`, `_translate_literal`, `_parameter_binding_expression` |
| `fhir4ds/cql/translator/expressions/_functions.py` | CQL function-reference translation (largest module, 7264 lines). | `FunctionsMixin`, `_validate_coalesce_scalar_arity` |
| `fhir4ds/cql/translator/expressions/_lists.py` | List, collection, aggregate, method-invocation translation. | `ListsMixin`, `_translate_method_invocation` |
| `fhir4ds/cql/translator/expressions/_operators.py` | Binary/unary operator translation (12,801 lines), including audit macros and uncertain compare. | `_terminological_equivalence_key`, `_AUDIT_MACRO_NAMES` |
| `fhir4ds/cql/translator/expressions/_property.py` | FHIR property access and choice-type translation. | `PropertyMixin`, `_strip_primitive_value_segments` |
| `fhir4ds/cql/translator/expressions/_query.py` | Query lowering plus retrieve-terminology resolution and fold helpers. | `resolve_retrieve_terminology`, `_fold_let_levels` |
| `fhir4ds/cql/translator/expressions/_refstrategy.py` | Shared types for definition-reference resolution; breaks a circular import. | `_RefKind`, `_RefStrategy` |
| `fhir4ds/cql/translator/expressions/_temporal.py` | Facade mixin composing the five temporal sub-mixins. | `TemporalMixin` |
| `fhir4ds/cql/translator/expressions/_temporal_comparisons.py` | Temporal comparisons: same/during/on-or-before with precision. | `TemporalComparisonMixin`, `_translate_during_operator` |
| `fhir4ds/cql/translator/expressions/_temporal_components.py` | Temporal constructors (Time/DateTime) and component extraction typing. | `DateComponentMixin`, `_translate_datetime_constructor` |
| `fhir4ds/cql/translator/expressions/_temporal_duration.py` | Duration and difference operator lowering. | `DurationMixin`, `_translate_duration_between` |
| `fhir4ds/cql/translator/expressions/_temporal_intervals.py` | Interval operations: overlap decomposition, resource-to-interval coercion. | `IntervalMixin`, `_try_decompose_interval_overlaps` |
| `fhir4ds/cql/translator/expressions/_temporal_utils.py` | Shared temporal helpers: precision casting, operand detection, coercion. | `TemporalUtilsMixin`, `_ensure_date_cast` |
| `fhir4ds/cql/translator/expressions/_utils.py` | Shared SQL AST utilities: JSON-array serialisation, list classifiers, define-ref shapes. | `_json_array_text_from_fhirpath`, `_is_duckdb_list_sql` |

`__init__.py` composes all the mixins into `ExpressionTranslator`; the sub-mixins are split purely by operator family, and `_refstrategy` exists only to break a circular import.

### `fhir4ds/cql/translator` legacy and pattern modules (deprecated per notes)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/translator/operators.py` | Deprecated operator translator; live path is the expressions sub-package. Removal tracked as AMUX-123. | `OperatorTranslator`, `CQL_TYPE_TO_SQL` |
| `fhir4ds/cql/translator/queries.py` | Deprecated query translator; the live `_query.py` implements its own lowering. | `QueryTranslator` |
| `fhir4ds/cql/translator/functions.py` | Legacy built-in function translator; no non-test caller found in notes. | `FunctionTranslator` |
| `fhir4ds/cql/translator/library_resolver.py` | Deprecated cross-library resolver; re-exported with `DeprecationWarning` (AMUX-123). | `LibraryResolver`, `ResolvedFunction` |
| `fhir4ds/cql/translator/patterns/retrieve.py` | Deprecated retrieve lowering (resources-table SELECT with filters/negation). | `RetrieveTranslator`, `translate_retrieve` |
| `fhir4ds/cql/translator/patterns/temporal.py` | Interval/temporal SQL pattern generator; no non-test caller found. | `TemporalTranslator`, `translate_during` |
| `fhir4ds/cql/translator/patterns/aggregation.py` | Aggregation SQL pattern generator; live lowerings reference `_lists.py` instead. | `AggregationTranslator`, `translate_first` |
| `fhir4ds/cql/translator/patterns/joins.py` | With/Without → EXISTS translator; `queries.py` implements its own inline version. | `JoinTranslator`, `translate_with_clause` |

Notes consistently mark these as superseded by the translator expressions sub-package; changes here are dead-code risk, not behavior.

### `fhir4ds/cql/types` and `fhir4ds/cql/evaluator`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/types/typeref.py` | Canonical structural CQL type reference (`List<T>`, tuples) plus tiny parser. | `CQLTypeRef`, `ANY_TYPE` |
| `fhir4ds/cql/evaluator/context.py` | Skeletal evaluation-context hierarchy; both concrete `evaluate_expression` implementations raise `NotImplementedError`. | `EvaluationContext`, `PatientContext`, `PopulationContext` |

### `fhir4ds/cql/duckdb` (execution engine)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/duckdb/extension.py` | Three-tier registration: native C++ extension load or Python UDF fallback, with conflict shadowing. `register(con, use_cpp=False)` registers the Python UDFs for CQL and FHIRPath and attempts no `LOAD`; `fhir4ds.cql.register_udfs(conn, use_cpp_extensions=False)` takes that branch. | `register`, `_try_load_bundled_cpp_extension`, `_PYTHON_PREFERRED_CPP_CONFLICTS` |
| `fhir4ds/cql/duckdb/macros/aggregate.py` | Statistical/boolean list aggregates as native SQL macros. | `registerAggregateMacros` |
| `fhir4ds/cql/duckdb/macros/audit.py` | Audit-mode macros propagating boolean results with evidence structs. | `register_audit_macros`, `AUDIT_MACROS_SQL` |
| `fhir4ds/cql/duckdb/macros/conversion.py` | Type-conversion macros (ToString, ToInteger, ...). | `registerConversionMacros` |
| `fhir4ds/cql/duckdb/macros/datetime.py` | DateTime macros (date parts, constructors); `system.` prefix is load-bearing. | `registerDateTimeMacros` |
| `fhir4ds/cql/duckdb/macros/evaluation.py` | `Now()` = `dateTimeNow()`, `Today()` = `CAST(dateTimeToday() AS DATE)`, `TimeOfDay()` = `dateTimeTimeOfDay()`; `ToString` takes its written offset from the tail of `dateTimeNow()`. The bodies carry no rendered request: they read the engine's one shared request state (native `DateTimeNowFunc`, the Python UDFs, the WASM bundle - so the browser macro bundle honours `cql_set_evaluation_offset`/`cql_set_evaluation_timestamp`; FHIR4-167 stage 2b). The translator renders its own SQL from the request (`fhir4ds/cql/translator/evaluation_sql.py`). Default UTC; `fhir4ds.set_evaluation_request(con, timestamp=..., offset_minutes=...)` sets the request for every engine. Nothing reads the host clock or the session `TimeZone`. | `register_current_time_macros`, `register_to_string_macro` |
| `fhir4ds/cql/duckdb/macros/list.py` | List-accessor and list-equality macros; 1-based slicing, single-evaluation rule. | `registerListMacros`, `CQLListDistinctEq` |
| `fhir4ds/cql/duckdb/macros/math.py` | Math macros plus one Python UDF (`cqlDivide`) for exact decimal division. | `registerMathMacros`, `RoundTo` |
| `fhir4ds/cql/duckdb/macros/valueset.py` | No-Python `ExpandValueSet` macro over the `valueset_codes` table. | `registerValuesetMacros` |
| `fhir4ds/cql/duckdb/udf/age.py` | CQL age operators, scalar + Arrow, returning VARCHAR (int string or interval JSON). | `registerAgeUdfs`, `_age_with_uncertainty` |
| `fhir4ds/cql/duckdb/udf/clinical.py` | `Latest`/`Earliest` and Claim principal-diagnosis/procedure UDFs. | `registerClinicalUdfs` |
| `fhir4ds/cql/duckdb/udf/conversion.py` | ConvertsTo*/To* conversion-check UDFs (Python fallback tier). | `registerConversionCheckUdfs` |
| `fhir4ds/cql/duckdb/udf/datetime.py` | The §22.21 duration/difference engine and datetime parsing helpers. | `_compute_duration`, `_parse_datetime` |
| `fhir4ds/cql/duckdb/udf/interval.py` | Python-fallback CQL interval UDFs (4530 lines): successor/predecessor, effective bounds. | `_successor`, `_effective_start` |
| `fhir4ds/cql/duckdb/udf/list.py` | SingletonFrom/ElementAt/jsonConcat/children UDFs. | `registerListUdfs`, `singletonFrom_scalar` |
| `fhir4ds/cql/duckdb/udf/logical.py` | Coalesce/Implies/boolean-list UDFs (most other logical ops are macros). | `registerLogicalUdfs`, `logicalCoalesce` |
| `fhir4ds/cql/duckdb/udf/math.py` | Deprecated string-in/string-out math UDF layer; superseded by macros. | `mathRound`, `_parse_math_number` |
| `fhir4ds/cql/duckdb/udf/quantity.py` | Quantity parsing, UCUM↔pint conversion, comparison/equivalence. | `quantityCompare`, `_get_ureg` |
| `fhir4ds/cql/duckdb/udf/ratio.py` | FHIR Ratio UDFs: extraction, RatioToString, ratioCompare. | `registerRatioUdfs`, `ratioCompare` |
| `fhir4ds/cql/duckdb/udf/string.py` | §17 string/regex operators (deprecated in favor of macro tier) with ReDoS guards. | `registerStringUdfs`, `CQLRegexPatternRejected` |
| `fhir4ds/cql/terminology/system_resolver.py` | Normalizes code-system identifiers (OIDs, SNOMED module URLs); no DuckDB dependency, re-exported by `fhir4ds/cql/duckdb/udf/system_resolver.py`. | `SystemResolver` |
| `fhir4ds/cql/duckdb/udf/valueset.py` | Code-extraction UDFs mirroring the C++ engine; duplicate `ExpandValueSet` definition. | `extractCodes`, `codingMatches` |
| `fhir4ds/cql/duckdb/udf/variable.py` | Per-connection variable store behind `setvariable`/`getvariable`. | `registerVariableUdfs`, `setvariable` |

`extension.py` decides the tier at registration time; macro modules and UDF modules register under the same CQL-facing SQL names, so a name conflict is resolved by explicit shadowing or registration order, not by chance.

### `fhir4ds/cql/terminology`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/terminology/endpoint.py` | Structural `TerminologyEndpoint` Protocol plus argument guards and expansion-shape validation. | `TerminologyEndpoint`, `require_str_arg` |
| `fhir4ds/cql/terminology/factory.py` | Environment-driven factory turning config/env into a live endpoint (or None when disabled). | `get_terminology_endpoint` |
| `fhir4ds/cql/terminology/http_adapter.py` | HTTP adapter with circuit breaker and degradation reporting. | `HTTPTerminologyEndpoint` |
| `fhir4ds/cql/terminology/in_process_adapter.py` | In-process adapter calling the optional medterm4ds package directly. | `InProcessTerminologyEndpoint`, `prefer_terminology_layout` |
| `fhir4ds/cql/terminology/vsac_adapter.py` | VSAC adapter: authenticated `$expand` with a sha256-keyed disk cache. | `VCACTerminologyEndpoint` |
| `fhir4ds/cql/terminology/umls_adapter.py` | UMLS UTS adapter: text search; `expand` is a documented no-op. | `UMLSTerminologyEndpoint` |
| `fhir4ds/cql/terminology/types.py` | Shared data types for adapter results (per dependency notes). | `CodeRef`, `SearchResult` |
| `fhir4ds/cql/terminology/closure.py` | Populates the `terminology_closure` DuckDB table for subsumption operators. | `build_closure_table`, `ClosureReport` |
| `fhir4ds/cql/terminology/code_refs.py` | Static code-reference resolution mirroring the translator's `_resolve_code_ref`. | `resolve_code_ref_for_library` |
| `fhir4ds/cql/terminology/system_mappings.py` | UMLS/medterm4ds mnemonic → canonical URL tables and category mappings. | `SOURCE_MNEMONIC_TO_URL`, `CATEGORY_TO_SOURCES` |

Adapters do not inherit from the Protocol; `factory.py` lazily imports them so import stays side-effect free.

### `fhir4ds/cql/loader`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/loader/fhir_loader.py` | The FHIR data loader: JSON validation, resources table, valueset cache, patient-ref parsing. | `FHIRDataLoader`, `load_valuesets` |
| `fhir4ds/cql/loader/auto_coder.py` | AutoCoder: ranks terminology search results into Codings carrying the autocoding extension. | `AutoCoder`, `AutoCoderConfig` |
| `fhir4ds/cql/loader/autocoding_extension.py` | Builder/parser for the `autocoding` FHIR extension (zero-dependency). | `build_autocoding_extension`, `is_autocoded` |
| `fhir4ds/cql/loader/derived_from_text_extension.py` | Builder/parser for the derived-from-text extension linking derived resources to source text. | `build_derived_from_text_extension` |
| `fhir4ds/cql/loader/derived_resources.py` | Maps medterm4ds NER result types to FHIR resource types and element fields. | `resource_type_for`, `RESULT_TYPE_TO_RESOURCE` |
| `fhir4ds/cql/loader/notes_pipeline.py` | Notes pipeline orchestrator: free-text notes to derived FHIR resources (never raises). | `NotesPipeline`, `NotesPipelineConfig` |
| `fhir4ds/cql/loader/notes_text_extractor.py` | Zero-dependency walker extracting text fragments from resources by dotted paths. | `extract_note_texts`, `NoteText` |
| `fhir4ds/cql/loader/category.py` | Resource-type → discovery-category mapping and text normalizer (zero-dependency). | `resolve_category`, `normalize_text` |

### `fhir4ds/cql/fhir_server` (the `$cql` facade)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/fhir_server/types.py` | Frozen dataclasses for `$cql` requests/results/config and extension-URL constants. | `CQLRequest`, `CQLServerConfig`, `CQLErrorCategory` |
| `fhir4ds/cql/fhir_server/parameters.py` | Parses FHIR `Parameters` request bodies into a typed `CQLRequest`. | `parse_cql_request` |
| `fhir4ds/cql/fhir_server/expression_service.py` | Expression-only evaluation: synthetic library → parse → translate → execute. | `evaluate_cql_request` |
| `fhir4ds/cql/fhir_server/result_serializer.py` | Serializes typed results back into FHIR `Parameters`, including Boolean/null list text according to CQL result metadata. | `serialize_evaluation_result` |
| `fhir4ds/cql/fhir_server/operations.py` | Single entry turning an HTTP body into a status/body pair; shared by adapter and tests. | `handle_cql_operation` |
| `fhir4ds/cql/fhir_server/app.py` | Dependency-free stdlib HTTP server exposing the facade for local conformance testing. | `create_http_server`, `serve` |

### `fhir4ds/cql/artifacts` (package distribution, FHIR4-139)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/artifacts/__init__.py` | Façade re-exporting the public API; nothing runs on import (INV-1). | `resolve_closure`, `PackageLibraryLoader`, `Store` |
| `fhir4ds/cql/artifacts/types.py` | Pure domain dataclasses for packages, closures, locks, readiness. | `PackageRef`, `ClosureGraph`, `LockFile` |
| `fhir4ds/cql/artifacts/errors.py` | Typed artifact errors; per the façade notes, error types live here. | `ArtifactError` |
| `fhir4ds/cql/artifacts/closure.py` | Pure include-closure walker over declared and derived dependency edges. | `walk_closure`, `Edge` |
| `fhir4ds/cql/artifacts/feed.py` | Hardened parser for untrusted FHIR package-feed RSS bytes. | `parse_feed`, `MAX_FEED_BYTES` |
| `fhir4ds/cql/artifacts/registry.py` | Locates packages in feeds/registry and downloads tarballs via the transport seam. | `RegistryClient`, `PackageSource` |
| `fhir4ds/cql/artifacts/transport.py` | Stdlib-only HTTP transport with timeout, byte cap, and a fetch-call counter. | `Transport`, `UrllibTransport` |
| `fhir4ds/cql/artifacts/store.py` | Content-addressed on-disk tarball store (blobs are truth, index is optimisation). | `Store`, `sha256_bytes` |
| `fhir4ds/cql/artifacts/lock.py` | Pure lock serialisation/digest/identity-projection logic (no disk, network, clock). | `lock_from_text`, `identity_from_closure`, `verify_identity` |
| `fhir4ds/cql/artifacts/resolve.py` | Orchestrates locate → download → store → extract → walk → materialise. | `resolve_closure`, `build_lock`, `verify_closure` |
| `fhir4ds/cql/artifacts/loader.py` | Adapts a resolved closure to the translator's `library_loader` seam; raises on unknown includes. | `PackageLibraryLoader` |
| `fhir4ds/cql/artifacts/publisher.py` | Builds deterministic `.tgz` packages and an RSS feed; gates on compile verdicts. | `build_package`, `build_feed` |
| `fhir4ds/cql/artifacts/readiness.py` | Terminology readiness report over a closure (resolved/gated/missing/drifted). | `build_readiness_report`, `readiness_to_csv` |
| `fhir4ds/cql/artifacts/resources.py` | Lazy access to the gated-terminology data file. | `gated_terminology_patterns` |

The domain modules (types, errors, feed, closure, lock, readiness) stay pure — a test AST-scans them for forbidden imports and I/O.

### `fhir4ds/cql/dependency` and `fhir4ds/cql/library`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/dependency/resolver.py` | Scans local `.cql`/FHIR JSON directories, resolving ValueSet dependencies. | `DependencyResolver` |
| `fhir4ds/cql/dependency/cache.py` | In-memory cache of dependency-resolution results keyed by content hash. | `DependencyCache` |
| `fhir4ds/cql/library/resolver.py` | Placeholder stub: declares `LibraryResolver` in `__all__` but never defines it (import raises). | `LibraryResolver` |

## How it fits together

1. A caller imports the facade `fhir4ds/cql/__init__.py`, which exports `CQLToSQLTranslator`, `translate_cql`, `translate_library` and `TranslationResult`; deprecated legacy names load lazily via `__getattr__`.
2. `fhir4ds/cql/parser/lexer.py` tokenizes the CQL source; `fhir4ds/cql/parser/parser.py` builds the `fhir4ds/cql/parser/ast_nodes.py` tree, and `fhir4ds/cql/parser/annotations.py` recovers comment tags the lexer skipped.
3. `CQLToSQLTranslator` (in `fhir4ds/cql/translator/translator.py`) wires a `SQLTranslationContext` (`context.py`), the FHIR schema (`fhir_schema.py` + `model_config.py` + `profile_registry.py`), and the mixin stack.
4. Included libraries are loaded via the `library_loader` seam (possibly `fhir4ds/cql/artifacts/loader.py`) and translated by `include_handler.py`; fluent functions come through `fluent_function_loader.py` and `fluent_functions.py`, inlined by `function_inliner.py`.
5. Expression lowering happens in the translator expressions sub-package: `fhir4ds/cql/translator/expressions/__init__.py` dispatches through the function registry to the family mixins (core, functions, lists, operators, property, query, temporal).
6. Retrieves are emitted as placeholders (`placeholder.py`), then the three-phase retrieve optimizer (`retrieve_optimizer.py`, `property_scanner.py`, `cte_builder.py`, `column_generation.py`) materializes precomputed-column CTEs and resolves placeholders; post-passes (`derived_alias_refs.py`, `resource_unions.py`, `correlate_counts.py`, `ordered_lookups.py`) clean up the AST.
7. Static types for the facade come from `type_map.py` (`TypeMapBuilder`) with `overload.py`/`overload_call.py`/`argument_types.py` choosing overloads; CQL version semantics come from `cql_version.py` and `directives.py`.
8. The emitted SQL assumes a registered DuckDB connection: `fhir4ds/cql/duckdb/extension.py` loads the bundled C++ extension or registers the Python/Arrow UDFs and macros; `fhir4ds/cql/loader/fhir_loader.py` loads FHIR resources and value sets into the same connection.
9. Terminology membership comes from a `TerminologyEndpoint` adapter chosen by `factory.py` (HTTP, in-process medterm4ds, VSAC, or UMLS), and subsumption queries consult the closure table built by `fhir4ds/cql/terminology/closure.py`.
10. For the HTTP surface, `fhir4ds/cql/fhir_server/operations.py` parses the request (`parameters.py`), evaluates (`expression_service.py`), serializes (`result_serializer.py`), and `app.py` serves it.
11. Optionally, `fhir4ds/cql/artifacts/` publishes, resolves, verifies and pins CQL library packages so multi-library CQL can be distributed and loaded offline.

## Dependencies

**In (consumed by this package, per notes):** `fhir4ds/cli/package.py` (artifact CLI), `fhir4ds/operations/errors.py` (maps `TranslationError`/`CircularIncludeError` to diagnostics), `fhir4ds/piqi/terminology.py` and `fhir4ds/realism/piqi_autocoding.py` (terminology factory and category map consumers), plus `web/wasm-demo/scripts/prepare_cms_data.py` which regex-patches audit SQL. External runtimes: `duckdb`, `pyarrow`, `orjson`, `pint` (quantity UDFs), `httpx` (HTTP adapter), stdlib `urllib` (VSAC/artifact transport); `duckdb` is treated as optional in several modules (`fhir4ds/cql/loader/fhir_loader.py`, `fhir4ds/cql/evaluator/context.py`). medterm4ds is a lazy, optional dependency (`fhir4ds/cql/terminology/in_process_adapter.py`, `fhir4ds/cql/loader/notes_pipeline.py`).

**Out (depends on this package):** the C++ mirror in `extensions/cql` must stay in semantic lockstep with the Python UDFs (`fhir4ds/cql/duckdb/udf/datetime.py`, `fhir4ds/cql/duckdb/udf/valueset.py` parity notes), and `web/cql-cleanroom/src/lib/cql-macros.ts` carries a browser copy of the `ExpandValueSet` macro.

## Resources

Packaged read-only data under `fhir4ds/cql/resources`, always accessed via `fhir4ds/cql/paths.py` (`get_resource_path`): standard CQL libraries (`fhir4ds/cql/resources/cql`), FHIR R4 schema metadata (`fhir4ds/cql/resources/fhir/r4`, including `datatype_cardinality.json`), schema directories (`fhir4ds/cql/resources/schema`, e.g. fhir-r4-4.0.1, us-core-6.1.0, qicore-4.1.1), profile mappings (`fhir4ds/cql/resources/profiles`), and the gated-terminology data (`fhir4ds/cql/resources/artifact/gated_terminology_patterns.json`, loaded lazily). Notes flag that unversioned `.cql` copies are not always identical to their versioned twins, and that several JSON configs are read once at import time with silent empty fallbacks.

## Invariants and traps

- Dual authority: `SymbolInfo`, `FunctionInfo`, `LibraryInfo`, `PatientContext` and `ParameterBinding` are each defined in more than one module; only `SQLTranslationContext` is canonicalized via alias (`fhir4ds/cql/translator/translator.py:122`, `fhir4ds/cql/translator/translator.py:176`).
- Deprecated modules (`fhir4ds/cql/translator/operators.py`, `fhir4ds/cql/translator/queries.py`, `fhir4ds/cql/translator/functions.py`, `fhir4ds/cql/translator/library_resolver.py`, `fhir4ds/cql/translator/patterns/retrieve.py`) are re-exported with warnings (AMUX-123); the live lowering lives in the expressions sub-package — wiring new code to the legacy modules is dead-code risk.
- Scalar Boolean definition CTEs carry typed nullable values. Internal reads preserve three-valued
  logic and retain patient correlation. Full audit pre-compute CTEs carry the same values, and the
  population projection maps null membership aliases to false. Other output aliases preserve
  nullable values. Boolean builtin type inference follows declared overload dispatch. See [ADR 0010](../adr/0010-nullable-scalar-boolean-definition-ctes.md)
  and [FHIR4-143 invariants](../reference/invariants-fhir4ds__cql.md#FHIR4-143).
- Audit macros are flattened, never nested: textual macro substitution made a 7-level chain expand a leaf 4096 times and hang the DuckDB planner (`fhir4ds/cql/translator/cte_manager.py:49-63`).
- `_expr_contains_aggregate` must not descend into nested `SQLSelect`; counting a subquery aggregate broke every `Encounter.claimDiagnosis()` define (`fhir4ds/cql/translator/cte_manager.py:216-225`).
- `exists` over an empty list must be FALSE; list/selector semantics do not flatten (WP-54) (`fhir4ds/cql/translator/expressions/_lists.py`).
- `_is_duckdb_list_sql` deliberately excludes subqueries and the expand/collapse family; widening it changed CMS190's answer (`fhir4ds/cql/translator/expressions/_utils.py:184-194`).
- Never replace the generic alias-collection walk with a hand-maintained attribute list — that emptied Hospice/PalliativeCare defines (`fhir4ds/cql/translator/ast_helpers.py:70-77`).
- Included-define wrapping must keep the WP-59 bare-CTE passthrough and the CR-013 alias passthrough, or included defines fabricate NULL rows / fail to bind (`fhir4ds/cql/translator/include_handler.py:103-125`, `fhir4ds/cql/translator/include_handler.py:127-151`).
- The include-translation cache key must cover parameters, model config, UDF flag, audit mode, comparison-precision directive and CQL 2.0 bindings, or a differently-configured include reuses stale SQL (`fhir4ds/cql/translator/include_handler.py:286-318`).
- Macro names colliding with DuckDB built-ins must be called via the `system.` prefix inside macro bodies, or the macro recurses infinitely (`fhir4ds/cql/duckdb/macros/list.py:9-10`, `fhir4ds/cql/duckdb/macros/datetime.py`).
- Macros mentioning their argument more than once must bind it once (the `CQLListDistinctEq` derived-table rule); re-evaluating under parallel scans intermittently drops elements (`fhir4ds/cql/duckdb/macros/list.py:314-341`).
- Duration (whole periods) and difference (boundary crossings) are semantically distinct; the calendar engine truncates toward zero with int(x/divisor), not floor division (`fhir4ds/cql/duckdb/udf/datetime.py:417-429`, `fhir4ds/cql/duckdb/udf/datetime.py:462-484`).
- The FHIR4-71 second-precision carve-out (`treat_second_as_exact=True`) is age-family only; generic duration/difference operators keep the strict rule (`fhir4ds/cql/duckdb/udf/age.py:82-94`).
- Closed null interval bounds are the point-type extremum; open null bounds are unknown (FHIR4-38 / CQL §9.14) (`fhir4ds/cql/duckdb/udf/interval.py:235-236`).
- The C++ extension and Python UDFs must stay in parity; on conflict, names in `_PYTHON_PREFERRED_CPP_CONFLICTS` are shadowed by the Python conformance authority (`fhir4ds/cql/duckdb/extension.py:37-116`).
- `FHIR4DS_REQUIRE_CPP=1` is honoured at three failure points and must raise, not degrade silently (`fhir4ds/cql/duckdb/extension.py:223-277`).
- Adapter type guards must run before any circuit-breaker check, or live network calls happen with `url=None` (`fhir4ds/cql/terminology/endpoint.py:126-132`).
- Adapter system URIs must be normalized via `SystemResolver` so rows join with `valueset_codes` (`fhir4ds/cql/terminology/endpoint.py:11-15`).
- The offline/integrity guarantees of the artifact store are load-bearing: content-keyed blobs, digest recompute on lock parse, offline raises before any transport call (`fhir4ds/cql/artifacts/store.py:160-187`, `fhir4ds/cql/artifacts/lock.py:218-223`, `fhir4ds/cql/artifacts/registry.py:180-184`).
- Tarball bytes must stay deterministic (zeroed uid/gid/mtime, sorted members, `mtime=0` gzip) or the publish-then-pin digest flow breaks (`fhir4ds/cql/artifacts/publisher.py:250-263`).
- `AutoCoder.augment_resource` must never raise (INV-9): the blanket `except Exception` is load-bearing (`fhir4ds/cql/loader/auto_coder.py:430`).
- `NotesPipeline.extract_resources` never raises (INV-3) and medterm4ds is imported lazily only (INV-1) (`fhir4ds/cql/loader/notes_pipeline.py`).
- Facade errors carry `status_code=200` by design (typed result inside a 200 envelope) (`fhir4ds/cql/fhir_server/expression_service.py:32`).
- `type_map.py`'s builder must stay read-only: SQL must be byte-identical with/without it (`fhir4ds/cql/translator/type_map.py:10-13`).
- `Literal.raw_str` and `Quantity.raw_text` preserve authored token text so ratio literals re-serialize decimal-exactly (`fhir4ds/cql/parser/ast_nodes.py:385`, `fhir4ds/cql/parser/ast_nodes.py:409-412`).
- `library_loader` must be swapped via `set_library_loader`, which clears `_library_ast_cache`; assigning the attribute by hand leaves stale cached ASTs (`fhir4ds/cql/translator/translator.py:486-497`).
- Several config/JSON resources load once at import with silent-empty fallbacks (`fhir4ds/cql/translator/retrieve_config.py`, `fhir4ds/cql/translator/column_generation.py`, `fhir4ds/cql/translator/expressions/_property.py:137-138`).
- Terminology adapters share one reader per item (`fhir4ds/cql/terminology/endpoint.py::coderef_from_item`: non-string system, non-string or blank code dropped, system through `system_mappings.normalize_system_url`) and one truncation judgement (`expansion_truncation`: own and nested `valueString` under `valueset-toocostly`): the in-process adapter reports a truncated expansion with the same flag (`last_expansion_truncated`), count and INCOMPLETE warning as the HTTP adapter.
- `FHIRDataLoader.load_resource` is one atomic write like `load_resources` (`_atomic_write`: owns-transaction probe, ROLLBACK on failure, re-raise) (`fhir4ds/cql/loader/fhir_loader.py`).
- Units have dimensions in both engines: `_resolve_ucum_unit` / `_ucum_pair` / `_ucum_ratio` in `fhir4ds/cql/duckdb/udf/quantity.py` (dimension over m/g/s/mol/K and an exact factor; UCUM year 365.25 d), mirrored one for one in `extensions/cql/src/cql/quantity.cpp`; `~` converts to the least granular unit, `mod`/`div` answer in the divisor's unit, and `expand` is capped at `EXPAND_MAX_POINTS` (10,000; `ExpandLimitError` / `ThrowExpandLimit`) with a default `per` of the coarsest written bound precision (`udf/interval.py::_expand_time`, C++ `DefaultTimeExpandUnit`).
- `x in {literal list}` on plain primitive literals lowers to a constant `IN` list (`translator/expressions/_operators.py::_static_primitive_list_in`); other lists keep `CQLListContainsEq`. `as` binds tighter than the arithmetic operators (`fhir4ds/cql/parser/parser.py::parse_type_expression`).

## Open questions

- Whether the evaluator package (`fhir4ds/cql/evaluator/context.py`) has any intended consumer: both concrete `evaluate_expression` implementations raise `NotImplementedError` and nothing constructs these classes outside re-exports (raised in context.py.md).
- Whether `JoinTranslator` in `fhir4ds/cql/translator/patterns/joins.py` is intended to replace the inline `_translate_with_clause` in `fhir4ds/cql/translator/queries.py`, or is dead/parallel code (raised in joins.py.md).
- Which module ultimately flips `closure_table_loaded` in production, and whether the translator consults `closure_set` per library (closure.py.md).
- Whether the duplicate `ExpandValueSet` macro definitions in `fhir4ds/cql/duckdb/macros/valueset.py` and `fhir4ds/cql/duckdb/udf/valueset.py` are byte-identical in behavior; whichever registration runs last wins (valueset.py.md).
- `PackageLibraryLoader` and `default_store_root` show no non-test callers; whether they are wired anywhere outside the CLI/tests is unestablished (artifacts/__init__.py.md).
- The intended consumer of `LibraryResolver` in the `fhir4ds/cql/library/resolver.py` stub: importing it raises today, and its planned API is unknown (resolver.py.md).
- Whether Arrow UDFs actually outperform scalar paths, and whether the C++ extension mirrors the clinical UDFs, were not established (age.py.md, clinical.py.md).
- Several modules report public symbols with no non-test callers (for example `TemporalTranslator`, `AggregationTranslator`, and the DEPRECATED/COMPATIBILITY warning categories of `fhir4ds/cql/translator/warnings.py`); it is unknown from the notes whether they are reserved for external SQL consumers (temporal.py.md, warnings.py.md).

