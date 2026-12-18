# fhir4ds.cql — architecture
> **DRAFT: awaiting Joel's review.** Not yet a source of truth.
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

`fhir4ds/cql` implements the CQL (Clinical Quality Language) engine: it parses CQL
libraries, resolves library includes and dependencies, translates CQL expressions into
DuckDB-flavored SQL, and executes that SQL against loaded FHIR data with full CQL
semantics (temporal operators, intervals, quantities, terminology, nullology) supplied
by DuckDB macros and Python UDFs. It also ships a `$cql` FHIR facade over HTTP, an
artifact packaging/distribution subpackage, and a notes-to-FHIR auto-coding loader pipeline.

The top-level surface (translate-and-run in one call) is re-exported from
`fhir4ds/cql/__init__.py`; the translator facade itself is
`fhir4ds/cql/translator/__init__.py`, which exports `CQLToSQLTranslator`,
`translate_cql`, `translate_library` and `translate_library_to_sql`, plus deprecated
legacy classes behind a lazy `__getattr__` (`fhir4ds/cql/translator/__init__.py:262-292`).

## Module map

### `fhir4ds/cql/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/__init__.py` | package facade re-exporting the translator entry points | (see translator facade below) |
| `fhir4ds/cql/errors.py` | typed exception hierarchy for the whole pipeline (lexer → parse → translate) | `CQLError`, `LexerError`, `ParseError`, `TranslationError`, `CircularIncludeError`, `unsupported_feature` |
| `fhir4ds/cql/paths.py` | tiny helpers resolving the installed package root and its packaged resources directory, WASM-safe | `get_package_root`, `get_resource_path` |
| `fhir4ds/cql/valueset_codes.py` | single source of truth for enumerating `{system, code, display}` members of a ValueSet resource | `iter_expansion_codes`, `extract_codes_from_valueset_resource`, `ValueSetExpansionError` |
| `fhir4ds/cql/resources/` | read-only packaged data: FHIR R4 schema JSON, US Core/QI-Core profiles, CQL libraries, terminology config | subdirectories `fhir4ds/cql/resources/fhir/r4`, `schema`, `terminology`, `profiles`, `cql`, `artifact` |
| `fhir4ds/cql/tests/` | package test suite | — |

The root keeps only shared plumbing; every stage lives in its own subpackage. The
`resources` directory is the data twin of the code: config loaders (see below) read JSON
from it once at import time.

### `fhir4ds/cql/parser/` — CQL text to AST

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/parser/lexer.py` | tokenizer for CQL R1.5; keyword tables, multi-word keywords, string/datetime/quoted-identifier readers | `TokenType`, `Lexer`, `KEYWORDS`, `MULTI_WORD_KEYWORDS`, `tokenize_cql` |
| `fhir4ds/cql/parser/parser.py` | recursive-descent parser building the AST from tokens (4116 lines) | `CQLParser`, `parse_library`, `parse_expression`, `parse_query`, `parse_retrieve` |
| `fhir4ds/cql/parser/ast_nodes.py` | dataclass AST node definitions for CQL R1.5/2.0 parse trees | `Library`, `Retrieve`, `Query`, `BinaryExpression`, `FunctionRef`, `ParameterDefinition` |
| `fhir4ds/cql/parser/annotations.py` | text-level scanner for CQL comment annotation tags and CQL 2.0 parameter constraints | `AnnotationTag`, `parse_annotation_tags`, `parse_library_tags`, `extract_parameter_constraints` |

The lexer feeds tokens to the parser, which constructs `ast_nodes` dataclasses;
`annotations.py` runs ahead of/alongside lexing because comment tags are skipped as
tokens (`fhir4ds/cql/parser/parser.py:215-216` in the notes' words: comment tokens are
advanced past, not consumed).

### `fhir4ds/cql/dependency/` and `fhir4ds/cql/library/` — include resolution

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/dependency/cache.py` | in-memory cache of parsed dependency-resolution results, re-validated by file hash on every get | `DependencyCache` |
| `fhir4ds/cql/dependency/resolver.py` | resolves libraries and ValueSets across a set of paths | `DependencyResolver`, `resolve_library`, `resolve_valueset` |
| `fhir4ds/cql/library/resolver.py` | placeholder stub — `LibraryResolver` is named in `__all__` but not defined, importing it raises ImportError | `LibraryResolver` (declared only) |

### `fhir4ds/cql/translator/` — CQL AST to SQL (the core)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/translator/__init__.py` | facade: re-exports translator class, convenience functions, SQL types; lazy deprecated legacy re-exports | `CQLToSQLTranslator`, `translate_cql`, `translate_library`, `translate_library_to_sql`, `DEFAULT_CQL_VERSION` |
| `fhir4ds/cql/translator/translator.py` | the translator core (4984 lines): library entry points, population SQL assembly, function-CTE promotion pre-scan | `CQLToSQLTranslator`, `translate_library_to_population_sql`, `_select_promoted_functions`, `_setup_context` |
| `fhir4ds/cql/translator/context.py` | per-translation state: scopes, symbols, aliases, parameters, valuesets, definitions, CTE names | `SQLTranslationContext`, `Scope`, `SymbolInfo`, `LibraryInfo`, `push_scope`, `lookup_symbol` |
| `fhir4ds/cql/translator/types.py` | the SQL AST: dataclasses for every SQL construct plus rendering (`to_sql`), precedence, CTE materialization | `SQLExpression`, `SQLSelect`, `SQLCast`, `CTEDefinition`, `SQLFragment`, `PRECEDENCE`, `SQLUnion` |
| `fhir4ds/cql/translator/type_map.py` | static CQL type inference: structural `CQLTypeRef`s per define and a legacy-compatible inference facade | `TypeMapBuilder`, `attach`, `type_of`, `infer_cql_type_compat` |
| `fhir4ds/cql/translator/inference.py` | type/shape inference mixin used during lowering (row shapes, list element types, FHIR property types) | `InferenceMixin`, `_infer_row_shape`, `_navigation_list_element_type` |
| `fhir4ds/cql/translator/argument_types.py` | static typing of function-call arguments for overload resolution | `argument_type`, `argument_types` |
| `fhir4ds/cql/translator/overload.py` | single authority for choosing among declared function overloads (CQL 1.5 function resolution) | `choose_overload`, `resolve_least_converting`, `conversion_rank` |
| `fhir4ds/cql/translator/overload_call.py` | call-site overload selection when argument static types are known | `choose_call_overload`, `ResolvedOverload` |
| `fhir4ds/cql/translator/expressions/` (package) | the live expression translator: a facade class composed of mixins (see next table) | `ExpressionTranslator`, `BINARY_OPERATOR_MAP`, `UNARY_OPERATOR_MAP` |
| `fhir4ds/cql/translator/cte_builder.py` | builds retrieve CTEs from placeholders: filters, temporal bound columns, profile suffixes | `build_retrieve_cte`, `encode_retrieve_filter`, `build_patient_demographics_cte` |
| `fhir4ds/cql/translator/cte_manager.py` | wraps definition/function/let CTEs with `patient_id`, dedup, audit pre-compute CTEs (2904 lines) | `CTEManagerMixin`, `_wrap_definition_cte`, `generate_function_cte_name` |
| `fhir4ds/cql/translator/retrieve_optimizer.py` | three-phase retrieve optimization: scan property usage, build CTEs, resolve placeholders and rewrite fhirpath calls | `run_optimization_phases`, `scan_definition_for_properties`, `Phase1Result`, `Phase2Result` |
| `fhir4ds/cql/translator/placeholder.py` | retrieve-placeholder mechanism: Phase 1 emits placeholders in SQL, a later pass resolves them to CTEs | `RetrievePlaceholder`, `resolve_placeholders`, `find_all_placeholders` |
| `fhir4ds/cql/translator/derived_alias_refs.py` | optimizer post-pass rewriting column references after alias→CTE rebinding | `fix_derived_alias_column_refs` |
| `fhir4ds/cql/translator/correlate_counts.py` | post-pass fixing cross-patient correlation of flattened `Count` subqueries | `correlate_count_subqueries` |
| `fhir4ds/cql/translator/correlation.py` | patient-ID correlation mixin: wraps ASTs so every row set correlates on `patient_id` | `CorrelationMixin`, `_correlate_exists_ast`, `_correlate_scalar_subquery` |
| `fhir4ds/cql/translator/include_handler.py` | processes `include` statements: loads included libraries, prefixes refs, builds included-definition CTEs | `IncludeHandlerMixin`, `_process_includes`, `_prefix_intra_library_refs` |
| `fhir4ds/cql/translator/function_inliner.py` | macro-style inlining of CQL function bodies, with cycle detection and depth guard; both CQL-AST and SQL sides | `FunctionInliner`, `expand_function`, `detect_cycles`, `inline_function` |
| `fhir4ds/cql/translator/fluent_functions.py` | translates fluent function calls (`Condition.verified()`) via a registry and template substitution | `FluentFunctionRegistry`, `FluentFunctionTranslator`, `resolve_fluent_function` |
| `fhir4ds/cql/translator/fluent_function_loader.py` | discovers CQL library files and registers their fluent definitions with the inliner | `FluentFunctionLoader`, `load_default_libraries` |
| `fhir4ds/cql/translator/status_filter_extractor.py` | extracts status-filter configs from parsed fluent bodies (replaces a hardcoded table) | `extract_status_filter`, `extract_all_status_filters` |
| `fhir4ds/cql/translator/ast_helpers.py` | AST inspection/manipulation mixin: alias collection, scalar-subquery-to-join conversion, audit injection | `ASTHelpersMixin`, `_collect_defined_aliases`, `_convert_scalar_subqueries_to_joins_ast` |
| `fhir4ds/cql/translator/ast_utils.py` | pure SQL-AST introspection helpers (column/star checks, CTE reference collection, alias replacement) | `select_has_column`, `collect_cte_references`, `replace_qualified_alias`, `camel_to_snake` |
| `fhir4ds/cql/translator/column_generation.py` | maps FHIRPath property paths to precomputed CTE column names/types | `property_to_column_name`, `resolve_component_column_name` |
| `fhir4ds/cql/translator/column_registry.py` | tracks precomputed columns available per CTE for reuse | `ColumnRegistry`, `ColumnInfo` |
| `fhir4ds/cql/translator/component_codes.py` | loads blood-pressure LOINC component code mappings from packaged JSON once per process | `get_component_code_mapping` |
| `fhir4ds/cql/translator/query_builder.py` | join-tracking helpers: records CTE references so scalar subqueries can become joins | `SQLQueryBuilder`, `CTEReference`, `track_cte_reference` |
| `fhir4ds/cql/translator/ordered_lookups.py` | SQL-tree optimizations sharing/re-ranking repeated ordered lookups | `share_ordered_let_lookups`, `rank_repeated_lookups` |
| `fhir4ds/cql/translator/resource_unions.py` | deduplicates identical population-statement resource-union CTE bodies | `render_shared_resource_unions` |
| `fhir4ds/cql/translator/terminology.py` | terminology translator: valueset/codesystem/code refs and `in ValueSet` membership SQL | `TerminologyTranslator`, `CodeLiteral`, `translate_in_valueset` |
| `fhir4ds/cql/translator/cql_version.py` | CQL spec-version policy (2.0 default changes successor/predecessor Decimal steps) | `DEFAULT_CQL_VERSION`, `uses_minimum_precision_ordinals` |
| `fhir4ds/cql/translator/directives.py` | CQL 2.0 `#DefaultComparisonPrecision` directive interpretation | `parse_comparison_precision_directive`, `resolve_effective_comparison_precision` |
| `fhir4ds/cql/translator/warnings.py` | translation warning model (categories, collection, filtering) | `TranslationWarnings`, `WarningCategory` |
| `fhir4ds/cql/translator/fhir_schema.py` | FHIR R4 schema registry: element/column mappings, choice-type prefixes, UDF mapping per element | `FHIRSchemaRegistry`, `DEFAULT_RESOURCE_TYPES`, `is_valid_element` |
| `fhir4ds/cql/translator/model_config.py` | schema version configuration (FHIR R4 / US Core / QI-Core directories) | `ModelConfig`, `DEFAULT_MODEL_CONFIG` |
| `fhir4ds/cql/translator/profile_registry.py` | FHIR profile registry backing profile-qualified retrieves | `ProfileRegistry`, `ExtensionInfo` |
| `fhir4ds/cql/translator/datatype_cardinality.py` | first-level element cardinality for FHIR datatypes (None = unknown, keep list) | `datatype_element_cardinality` |
| `fhir4ds/cql/translator/fhirpath_builder.py` | immutable fluent FHIRPath string builder | `FHIRPathBuilder`, `escape_fhirpath_string_literal` |
| `fhir4ds/cql/translator/function_registry.py` | data-driven dispatch registry mapping function name+arity to SQL strategies | `FunctionTranslationRegistry`, `FunctionStrategy` |
| `fhir4ds/cql/translator/property_scanner.py` | walks a SQL AST collecting `fhirpath_*` property accesses for precompute | `scan_ast_for_properties`, `PropertyAccess` |
| `fhir4ds/cql/translator/parser_shims.py` | CQL 2.0 type-specifier shims kept off translator.py's hot import path | `type_specifier_to_cql_string` |
| `fhir4ds/cql/translator/code_resolver.py` | deprecated lazy import shim pointing at the terminology package | `resolve_code_ref_for_library` |
| `fhir4ds/cql/translator/retrieve_config.py` | import-time constants for terminology-bearing retrieves, loaded from packaged JSON | `TERMINOLOGY_PROPERTY_DEFAULTS`, `CODESYSTEM_PREFIXES` |

Legacy, deprecated modules kept only behind lazy re-exports (AMUX-123, see
`fhir4ds/cql/translator/__init__.py:262-265`): `fhir4ds/cql/translator/operators.py`,
`fhir4ds/cql/translator/functions.py`, `fhir4ds/cql/translator/queries.py`,
`fhir4ds/cql/translator/library_resolver.py`, and the whole
`fhir4ds/cql/translator/patterns` package (`aggregation.py`, `joins.py`, `quantity.py`,
`retrieve.py`, `temporal.py`, `interval.py`). The notes repeatedly find no non-test
callers for these; the live lowerings are in `fhir4ds/cql/translator/expressions/` and
the modules above.

The `fhir4ds/cql/translator/expressions/` subpackage splits the live lowering across mixins composed into
`ExpressionTranslator`:

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/translator/expressions/__init__.py` | facade class; camel-to-snake dispatch to `_translate_*` methods; lazy function registry with pre-translate hooks | `ExpressionTranslator`, `_classify_definition_ref`, `_build_function_registry` |
| `fhir4ds/cql/translator/expressions/_core.py` | literals, identifier/definition-reference resolution, parameter binding | `CoreMixin`, `_translate_identifier`, `_translate_qualified_identifier` |
| `fhir4ds/cql/translator/expressions/_functions.py` | built-in function refs, aggregates, exists/empty, age operators (7182 lines) | `_translate_function_ref`, `_translate_aggregate_pre`, `_translate_coalesce` |
| `fhir4ds/cql/translator/expressions/_lists.py` | list expression lowering: first/last/skip/take/distinct, component filters, exists | `ListsMixin`, `_translate_first_last_with_window`, `_translate_exists_expression` |
| `fhir4ds/cql/translator/expressions/_operators.py` | binary/unary operator dispatch: arithmetic, comparison, equivalence, membership, intervals (12801 lines) | `OperatorsMixin`, `_translate_binary_expression`, `_translate_equivalence_op`, `_translate_contains_op` |
| `fhir4ds/cql/translator/expressions/_property.py` | property/navigation access: scalar navigation, choice types, tuple fields, filtered navigation | `PropertyMixin`, `_translate_property_core`, `_translate_choice_type_property` |
| `fhir4ds/cql/translator/expressions/_query.py` | CQL query lowering: sources, let/where/return/sort/with/aggregate clauses (10317 lines) | `QueryMixin`, `_translate_query`, `_translate_retrieve`, `_fold_sql` |
| `fhir4ds/cql/translator/expressions/_refstrategy.py` | shared types for definition-reference resolution strategies | `_RefKind`, `_RefStrategy` |
| `fhir4ds/cql/translator/expressions/_temporal.py` | composition facade for the temporal mixins (MRO order matters) | `TemporalMixin` |
| `fhir4ds/cql/translator/expressions/_temporal_comparisons.py` | temporal comparison operators (same/on-or-before/within, precision-aware UDF loops) | `TemporalComparisonMixin`, `_translate_within_operator` |
| `fhir4ds/cql/translator/expressions/_temporal_components.py` | temporal constructors and component extraction (date/time from X) | `DateComponentMixin`, `_translate_date_constructor` |
| `fhir4ds/cql/translator/expressions/_temporal_duration.py` | duration/difference operator lowerings | `DurationMixin`, `_translate_duration_between` |
| `fhir4ds/cql/translator/expressions/_temporal_intervals.py` | interval-vs-list operand classification and interval operator routing | `IntervalMixin`, `_extract_interval_bounds` |
| `fhir4ds/cql/translator/expressions/_temporal_utils.py` | shared temporal helpers (target types, casts, operator-string parsing) | `TemporalUtilsMixin`, `_ensure_date_cast`, `_truncate_to_precision` |
| `fhir4ds/cql/translator/expressions/_utils.py` | shared SQL-AST helpers: JSON-array re-serialization, fold typing, owner-type inference | `BINARY_OPERATOR_MAP`, `UNARY_OPERATOR_MAP`, `_json_array_text_from_fhirpath` |

### `fhir4ds/cql/duckdb/` — SQL execution semantics

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/duckdb/extension.py` | loads the bundled C++ extension and registers Python supplements; Python shadows C++ by SQL macro, not re-registration | `_try_load_bundled_cpp_extension`, `_register_python_supplements` |
| `fhir4ds/cql/duckdb/macros/` | Tier-1 CQL functions as native DuckDB SQL macros (zero Python overhead): `aggregate.py`, `audit.py`, `conversion.py`, `datetime.py`, `list.py`, `math.py`, `valueset.py` | `registerAggregateMacros`, `register_audit_macros`, `registerListMacros`, `registerDateTimeMacros`, `ExpandValueSet(vs)` |
| `fhir4ds/cql/duckdb/udf/interval.py` | Python fallback UDFs for CQL interval operators (4530 lines): parse, successor/predecessor, meets/overlaps, collapse/expand | `intervalFromBounds`, `intervalContains`, `collapse_intervals`, `expand`, `registerIntervalUdfs` |
| `fhir4ds/cql/duckdb/udf/datetime.py` | Date/Time difference, duration, comparison and arithmetic UDFs with uncertainty support (2652 lines) | `yearsBetween`, `cqlSameOrBefore`, `dateAddQuantity`, `cqlUncertainMax`, `registerDatetimeUdfs` |
| `fhir4ds/cql/duckdb/udf/quantity.py` | CQL Quantity semantics via pint: comparison, arithmetic, conversion (1901 lines) | `quantityCompare`, `quantityAdd`, `ConvertQuantity`, `registerQuantityUdfs` |
| `fhir4ds/cql/duckdb/udf/valueset.py` | code extraction from FHIR resources and valueset-membership UDFs (mirrored in the C++ extension) | `extractAllCodes`, `resolveProfileUrl`, `createValuesetMembershipUdf` |
| `fhir4ds/cql/duckdb/udf/age.py` | CQL age-calculation operator family, scalar and Arrow forms | `ageInYears_scalar`, `CalculateAgeAt` UDFs |
| `fhir4ds/cql/duckdb/udf/clinical.py` | `Latest`/`Earliest` plus Claim principal diagnosis/procedure helpers | `latest_scalar`, `claim_principal_diagnosis` UDFs |
| `fhir4ds/cql/duckdb/udf/conversion.py` | `ConvertsTo*` type-check UDFs and `ConvertQuantity` | `registerConversionCheckUdfs`, `ConvertsToDecimal` |
| `fhir4ds/cql/duckdb/udf/list.py` | `SingletonFrom`, `ElementAt` and JSON-concat list UDFs | `singletonFrom_scalar`, `registerListUdfs` |
| `fhir4ds/cql/duckdb/udf/logical.py` | `Coalesce`, `Implies`, all/any-true/false UDFs (5-scalar arity contract shared with the translator) | `logicalCoalesce`, `registerLogicalUdfs` |
| `fhir4ds/cql/duckdb/udf/math.py` | deprecated string-in/string-out arithmetic UDF layer (successor/predecessor/boundaries) | `successorOf`, `predecessorOf`, `highBoundary` |
| `fhir4ds/cql/duckdb/udf/ratio.py` | FHIR Ratio extraction/comparison UDFs | `ratioValue`, `ratioCompare`, `registerRatioUdfs` |
| `fhir4ds/cql/duckdb/udf/string.py` | CQL §17 string operators with ReDoS guard | `cqlRegexMatches`, `CQLRegexPatternRejected`, `stringLength` |
| `fhir4ds/cql/duckdb/udf/system_resolver.py` | stdlib-only code-system URL/OID normalizer (SNOMED module URLs reduce to base) | `SystemResolver`, `normalize`, `to_oid` |
| `fhir4ds/cql/duckdb/udf/variable.py` | per-connection named variable store behind `setvariable`/`getvariable` macros | `registerVariableUdfs`, `clear_variables` |

### `fhir4ds/cql/loader/` — FHIR data ingestion and auto-coding

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/loader/fhir_loader.py` | FHIRDataLoader: batch/NDJSON/bundle/directory/URL ingestion into DuckDB, valueset table management | `FHIRDataLoader`, `load_resources`, `load_ndjson`, `load_valuesets` |
| `fhir4ds/cql/loader/auto_coder.py` | text-only CodeableConcepts sent through terminology search, results cached in DuckDB | `AutoCoder`, `augment_resource`, `AutoCoderConfig` |
| `fhir4ds/cql/loader/autocoding_extension.py` | builder/parser for the `autocoding` FHIR extension every AutoCoder Coding carries | `build_autocoding_extension`, `parse_autocoding_extension`, `AUTOCODING_EXTENSION_URLS` |
| `fhir4ds/cql/loader/notes_pipeline.py` | notes-to-FHIR derivation pipeline over the medterm4ds NER engine | `NotesPipeline`, `extract_resources`, `extract_conditions_batch` |
| `fhir4ds/cql/loader/notes_text_extractor.py` | zero-dependency text fragment extraction from FHIR resources | `extract_note_texts`, `NoteText` |
| `fhir4ds/cql/loader/derived_resources.py` | maps NER `result_type` values to FHIR resource types and field conventions | `RESULT_TYPE_TO_RESOURCE`, `resource_type_for` |
| `fhir4ds/cql/loader/derived_from_text_extension.py` | builder/parser for the derived-from-text provenance extension | `build_derived_from_text_extension`, `parse_derived_from_text_extension` |
| `fhir4ds/cql/loader/category.py` | stdlib-only resource-category mapping for auto-coding | `RESOURCE_TYPE_TO_CATEGORY`, `resolve_category` |

### `fhir4ds/cql/terminology/` — terminology services

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/terminology/endpoint.py` | structural Protocol every terminology adapter satisfies; methods return bounded lists | `TerminologyEndpoint`, `expand`, `search_text` |
| `fhir4ds/cql/terminology/factory.py` | environment-driven endpoint factory; import must not read env or import adapters | `get_terminology_endpoint` |
| `fhir4ds/cql/terminology/http_adapter.py` | HTTP adapter over a FHIR terminology sidecar | `HTTPTerminologyEndpoint`, `expand`, `search_batch` |
| `fhir4ds/cql/terminology/in_process_adapter.py` | in-process adapter over medterm4ds with circuit breaker and capability escalation | `InProcessTerminologyEndpoint`, `prefer_terminology_layout` |
| `fhir4ds/cql/terminology/vsac_adapter.py` | VSAC (NLM Value Set Authority Center) adapter | `VCACTerminologyEndpoint` |
| `fhir4ds/cql/terminology/umls_adapter.py` | UMLS API adapter (apiKey as query parameter; never in logs) | `UMLSTerminologyEndpoint` |
| `fhir4ds/cql/terminology/closure.py` | populates the `terminology_closure` DuckDB table for subsumption (`in`/`~` closure) | `build_closure_table`, `ClosureReport` |
| `fhir4ds/cql/terminology/code_refs.py` | static code-reference resolution shared with the closure builder | `resolve_code_ref_for_library` |
| `fhir4ds/cql/terminology/system_mappings.py` | UMLS/medterm4ds mnemonic → canonical URL translation tables | `SOURCE_MNEMONIC_TO_URL`, `category_to_system_param` |

### `fhir4ds/cql/fhir_server/` — the `$cql` HTTP facade

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/fhir_server/app.py` | dependency-free HTTP server exposing `$cql` | `CQLHTTPServer`, `create_http_server` |
| `fhir4ds/cql/fhir_server/operations.py` | orchestrates the `$cql` operation (60 lines) | `handle_cql_operation` |
| `fhir4ds/cql/fhir_server/parameters.py` | parses FHIR `Parameters` request bodies into a typed `CQLRequest` | `parse_cql_request`, `operation_outcome` |
| `fhir4ds/cql/fhir_server/expression_service.py` | expression-only facade: synthetic library → parse → translate → execute | `evaluate_cql_request` |
| `fhir4ds/cql/fhir_server/result_serializer.py` | serializes evaluation results into FHIR `Parameters` responses | `serialize_evaluation_result`, `serialize_value` |
| `fhir4ds/cql/fhir_server/types.py` | frozen dataclasses and URL constants for the facade | `CQLRequest`, `CQLResultMetadata`, `CQLServerConfig` |

### `fhir4ds/cql/artifacts/` — FHIR package distribution

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/artifacts/closure.py` | pure include-closure walker over `relatedArtifact[depends-on]` graphs | `walk_closure`, `Edge` |
| `fhir4ds/cql/artifacts/registry.py` | registry/feed/tarball fetching for package resolution | `RegistryClient`, `PackageSource` |
| `fhir4ds/cql/artifacts/resolve.py` | orchestration: resolve closure, build lock, verify | `resolve_closure`, `build_lock`, `verify_closure` |
| `fhir4ds/cql/artifacts/lock.py` | pure lock-file serialization/digest/compare (identity projection only) | `lock_to_text`, `lock_from_text`, `digest_of` |
| `fhir4ds/cql/artifacts/store.py` | content-addressed on-disk package store | `Store`, `Store.put`, `sha256_bytes` |
| `fhir4ds/cql/artifacts/transport.py` | stdlib-only bounded HTTP transport with injectable protocol | `UrllibTransport`, `Transport` |
| `fhir4ds/cql/artifacts/feed.py` | hardened RSS package-feed parser (size cap, DOCTYPE rejection) | `parse_feed`, `FeedParseError` |
| `fhir4ds/cql/artifacts/loader.py` | adapts a resolved closure to the translator's library-loader seam | `PackageLibraryLoader` |
| `fhir4ds/cql/artifacts/publisher.py` | builds FHIR packages (Library resources + manifest + tarball + feed) | `build_package`, `write_tarball`, `build_feed` |
| `fhir4ds/cql/artifacts/readiness.py` | terminology readiness reporting (resolved / access_gated / missing / drifted) | `build_readiness_report`, `status_for_reference` |
| `fhir4ds/cql/artifacts/resources.py` | lazy access to the artifact subsystem's data files | `gated_terminology_patterns`, `DATA_DIR` |

### `fhir4ds/cql/evaluator/`, `fhir4ds/cql/types/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/cql/evaluator/context.py` | abstract evaluation-context hierarchy; `evaluate_expression` is `NotImplementedError` everywhere (planned fhirpath UDF integration) | `EvaluationContext`, `PatientContext`, `PopulationContext` |
| `fhir4ds/cql/types/typeref.py` | frozen `CQLTypeRef` — the canonical structural representation of a CQL type name | `CQLTypeRef`, `ANY_TYPE`, `CQLTypeRef.parse` |

## How it fits together

1. **Parse.** CQL text is tokenized by `fhir4ds/cql/parser/lexer.py` and parsed by
   `fhir4ds/cql/parser/parser.py` into the dataclass tree of
   `fhir4ds/cql/parser/ast_nodes.py`; annotation tags and parameter constraints are
   attached by `fhir4ds/cql/parser/annotations.py`.
2. **Resolve includes and dependencies.** `fhir4ds/cql/dependency/resolver.py` locates
   included libraries and ValueSet resources across configured paths (cached by
   `fhir4ds/cql/dependency/cache.py`); at translation time
   `fhir4ds/cql/translator/include_handler.py` loads included libraries, prefixes
   intra-library references, and builds included-definition CTEs. For packaged
   artifacts, `fhir4ds/cql/artifacts/` resolves a closure from registries and
   `fhir4ds/cql/artifacts/loader.py` adapts it to the translator's library-loader seam.
3. **Set up context.** `CQLToSQLTranslator` (`fhir4ds/cql/translator/translator.py`)
   builds a `SQLTranslationContext` (`fhir4ds/cql/translator/context.py`) with scopes,
   parameters (measurement period defaults, `fhir4ds/cql/translator/context.py:1560-1569`
   region), valuesets/codesystems/codes, and the schema/profile registries
   (`fhir4ds/cql/translator/fhir_schema.py`,
   `fhir4ds/cql/translator/profile_registry.py`). Code systems must be registered
   before value sets.
4. **Translate expressions.** Each definition body goes through
   `ExpressionTranslator` (`fhir4ds/cql/translator/expressions/__init__.py`), which
   dispatches by camel-to-snake method name to its mixins: queries (`_query.py`),
   operators (`_operators.py`), functions (`_functions.py`), lists (`_lists.py`),
   properties (`_property.py`), temporal mixins (`_temporal*.py`). Static types come
   from `fhir4ds/cql/translator/type_map.py`, `inference.py` and
   `argument_types.py`; overload choice from `overload.py`/`overload_call.py`.
5. **Emit SQL AST.** Lowering produces nodes from `fhir4ds/cql/translator/types.py`.
   Retrieves first appear as `RetrievePlaceholder` placeholders
   (`fhir4ds/cql/translator/placeholder.py`).
6. **Optimize retrieves.** `fhir4ds/cql/translator/retrieve_optimizer.py` runs its
   three phases: scan `fhirpath_*` property usage
   (`fhir4ds/cql/translator/property_scanner.py`), build retrieve CTEs via
   `fhir4ds/cql/translator/cte_builder.py`, resolve placeholders and rewrite property
   calls to precomputed columns (`fhir4ds/cql/translator/column_generation.py`,
   `column_registry.py`); `derived_alias_refs.py` and `correlate_counts.py` are
   post-passes.
7. **Wrap definitions and promote hot functions.** `fhir4ds/cql/translator/cte_manager.py`
   wraps definition/let/function CTEs with `patient_id`; the promotion pre-scan in
   `fhir4ds/cql/translator/translator.py` (transitive call counts,
   `translator.py:3653-3734` region) pre-computes hot function CTEs; fluent functions
   are inlined by `fhir4ds/cql/translator/function_inliner.py` /
   `fluent_functions.py`.
8. **Render.** `SQLFragment.to_sql` (`fhir4ds/cql/translator/types.py:1501-2000`
   region) materializes AUTO CTEs, prunes unreferenced CTEs, deduplicates
   resource unions (`fhir4ds/cql/translator/resource_unions.py`) and renders the final
   statement.
9. **Execute.** The connection is prepared by `fhir4ds/cql/duckdb/extension.py`
   (C++ extension + Python supplements), Tier-1 macros from
   `fhir4ds/cql/duckdb/macros/`, and Python UDFs from `fhir4ds/cql/duckdb/udf/` give
   every CQL operator DuckDB semantics; terminology closure is loaded by
   `fhir4ds/cql/terminology/closure.py`.
10. **Serve.** `fhir4ds/cql/fhir_server/` wraps all of the above behind the FHIR
    `$cql` operation: request parsing (`parameters.py`), evaluation
    (`expression_service.py`), and response serialization (`result_serializer.py`).

## Dependencies

**Into the package (from the rest of fhir4ds):**
- `fhir4ds/operations/capabilities/evaluate.py` and `translate.py` call
  `translate_library_to_sql` / the translator (per the notes' caller tables).
- The web dev-server and benchmark scripts construct translators directly.
- DuckDB itself is an optional dependency at the loader boundary
  (`fhir4ds/cql/loader/fhir_loader.py:13-15` region); the medterm4ds integration is
  optional and filesystem-manifest based (`fhir4ds/cql/terminology/in_process_adapter.py`
  `prefer_terminology_layout`).

**Out of the package:**
- stdlib only for the artifact subsystem and several loaders (deliberate purity
  invariant, `fhir4ds/cql/artifacts/closure.py:8-13`);
- `duckdb` (execution), `pint` (quantities), `httpx` (terminology HTTP adapters);
- packaged data files under `fhir4ds/cql/resources/` read at import time by
  `component_codes.py`, `retrieve_config.py`, `column_generation.py`,
  `datatype_cardinality.py`, and lazily by `fhir4ds/cql/artifacts/resources.py`;
- the C++ DuckDB extension bundled under `fhir4ds/cql/duckdb/extensions/` (unsigned,
  requires `allow_unsigned_extensions`, see `fhir4ds/cql/fhir_server/expression_service.py:47-54`
  region).

## Resources

- `fhir4ds/cql/resources/` — FHIR R4 StructureDefinitions, US Core/QI-Core profiles,
  FHIRCommon CQL libraries, terminology prefix/component-code JSON config, artifact
  data. Loaded once per process by import-time caches.
- `fhir4ds/cql/resources/schema/us-core-6.1.0` and the unversioned `.cql` twins are not
  always byte-identical to their versioned counterparts (notes,
  `fhir4ds/cql/resources` unit).
- The `terminology_closure` and `valueset_codes` DuckDB tables are populated by
  `fhir4ds/cql/terminology/closure.py` and `FHIRDataLoader.load_valuesets`
  (`fhir4ds/cql/loader/fhir_loader.py:1095-1098` region) and read live by UDFs.
- The AutoCoder result cache table (`fhir4ds/cql/loader/auto_coder.py`, `AutoCoder.CACHE_TABLE`)
  stores full pre-filter results so threshold changes don't invalidate entries.

## Invariants and traps

- The valueset string on a retrieve CTE is a multi-purpose carrier: a leading `~`
  marks the equivalence CTE vs the exact-match CTE for the same terminology; the
  promotion pre-scan in the translator must encode multi-filter retrieves onto that key
  exactly like retrieve translation, or promotion silently falls back
  (`fhir4ds/cql/translator/translator.py:3583-3604`,
  `fhir4ds/cql/translator/expressions/_query.py:525-527` region).
- `exists` on a stored-list define must test the list CONTENT
  (`COALESCE(list_count(...),0) > 0`), never row presence — a stored-list define is one row
  per patient even when the list is empty (FHIR4-75,
  `fhir4ds/cql/translator/expressions/_lists.py:4091-4095` region).
- DuckDB is 1-based, CQL 0-based: every list index emitted in `_lists.py` shifts by one
  (`fhir4ds/cql/translator/expressions/_lists.py` indexer lowerings).
- CQL list equivalence is order-sensitive by doctrine; `CQLListEquivalentEq` joins on
  `generate_subscripts` position (`fhir4ds/cql/duckdb/macros/list.py:560-570`).
- De-duplication of aggregate results goes on the LIST, never on the query's inner
  select (`fhir4ds/cql/translator/expressions/_functions.py:4501-5000` notes).
- The element-list union path deliberately excludes retrieve operands and resource
  defines; relaxing `_is_element_list_union_operand` re-shapes resource unions and
  regressed DQM CMS130/133 (`fhir4ds/cql/translator/translator.py:2501-3000` notes).
- `_FUNCTION_CTE_PROMOTION_DENYLIST` must keep `lastEstimatedGestationalAge` OUT:
  re-adding it re-expanded `lastTimeOfDelivery` at every use and cost CMS0334 ~624 s of 640 s
  (`fhir4ds/cql/translator/translator.py:3720-3734`).
- `First(from Q sort by ...)` arrives as the parser's transparent wrapper; failing to unwrap
  drops the sort silently and orders by resource id (FHIR4-115,
  `fhir4ds/cql/translator/expressions/_lists.py` first/last window notes).
- CQL temporals travel as VARCHAR ISO-8601 strings; the SQL `DATE` "cast" is really
  `LEFT(CAST(x AS VARCHAR), 10)` (`fhir4ds/cql/translator/types.py:1092-1098`), and
  `_ensure_date_cast` silently converts requested DATE targets to VARCHAR
  (`fhir4ds/cql/translator/expressions/_temporal_utils.py:347-368`).- OPEN vs CLOSED null interval bounds are semantically different (UNKNOWN vs
  point-type extremum); collapsing the distinction breaks FHIR4-42
  (`fhir4ds/cql/duckdb/udf/interval.py:2105-2119` region). `_parse_interval` normalizes
  OPEN discrete bounds to CLOSED, so post-parse `low_closed` lies
  (`fhir4ds/cql/duckdb/udf/interval.py:553-667`).
- `Coalesce` scalar arity is capped at 5 and checked on the AUTHORED CQL argument
  count before list expansion — a contract shared between the translator and the UDF
  (FHIR4-44, `fhir4ds/cql/translator/expressions/_functions.py:5001-5500` notes and
  `fhir4ds/cql/duckdb/udf/logical.py`).
- Macro names colliding with DuckDB built-ins must be called via the `system.` prefix
  inside macro bodies, or the macro recurses infinitely
  (`fhir4ds/cql/duckdb/macros/datetime.py`, `fhir4ds/cql/duckdb/macros/math.py`).
- Import-time config caches (`component_codes.py:14`, `retrieve_config.py:54-55`,
  `column_generation.py:77`, `_PATH2TYPE` in `argument_types.py`) never invalidate:
  editing the JSON after import is invisible to a running process.
- `Loader` layer contract: `augment_resources` and `extract_conditions_batch` must
  NEVER raise (INV-9 / INV-3); the blanket `except Exception` at
  `fhir4ds/cql/loader/auto_coder.py:430` is load-bearing.
- Legacy modules (`fhir4ds/cql/translator/operators.py`, `functions.py`, `queries.py`,
  `library_resolver.py`, `fhir4ds/cql/translator/patterns`) are deprecated (AMUX-123) and excluded from
  `__all__`; several notes found no non-test callers — do not route new behavior
  through them, and note that `_AUDIT_MACRO_NAMES`/`_ensure_audit_struct` drift between
  `operators.py` and `fhir4ds/cql/translator/expressions/_operators.py`.
- `fhir4ds/cql/library/resolver.py` exports a name it never defines: importing
  `LibraryResolver` from it raises ImportError today (stub, notes for that file).
- The deprecated lazy re-export machinery warns only on first access per process
  (`fhir4ds/cql/translator/__init__.py:277-292`).

## Open questions

- `fhir4ds/cql/__init__.py` (the package root facade) has no notes file in this
  documentation run — it was not documented; only the translator facade
  (`fhir4ds/cql/translator/__init__.py`) was.
- Several files the notes reference had no dedicated notes either:
  `fhir4ds/cql/dependency/types.py` (mentioned via a name-collision comment at line 81
  of the translator facade notes),
  `fhir4ds/cql/duckdb/macros/clinical.py`, `fhir4ds/cql/duckdb/macros/logical.py`,
  `fhir4ds/cql/duckdb/macros/string.py`, and `fhir4ds/cql/duckdb/udf/aggregate.py`.
  These were not documented.
- The notes repeatedly mark translator helpers with "no non-test caller found"
  (`_replace_retrieves_with_cte_refs`, `_try_method_invocation_list_source`,
  `_promotions_rewrite_select`, `JoinTranslator`, the whole
  `fhir4ds/cql/translator/patterns` package). The
  notes cannot settle whether these are dead, `getattr`-dispatched, or exported public
  API for external consumers.
- Which module ultimately flips `closure_table_loaded` in production was not
  established by the `fhir4ds/cql/terminology/closure.py` notes.
- Whether the intended `LibraryResolver` in `fhir4ds/cql/library/resolver.py` was meant
  to supersede `fhir4ds/operations/library_sources.py` or the deprecated
  `fhir4ds/cql/translator/library_resolver.py` is unanswered by the notes.
- The lifetime/clearing policy of `_FHIRPATH_OPT_MEMO` in
  `fhir4ds/cql/translator/retrieve_optimizer.py` (who clears it between translations)
  is not established.
- Whether the second `import duckdb` under `TYPE_CHECKING` in
  `fhir4ds/cql/duckdb/macros/math.py` has a purpose could not be established.
- The notes disagree on nothing major, but several units end mid-method (chunked reads); e.g. the population-SQL assembly
  method in `fhir4ds/cql/translator/translator.py` (lines 1001-1500 unit) has no confirmed
  entry-point name — treat method-boundary claims in the notes as provisional.
