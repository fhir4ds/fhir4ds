# fhir4ds.viewdef — architecture

Part of: [fhir4ds](../../AGENTS.md).

## Purpose

`fhir4ds/viewdef/` is the SQL-on-FHIR v2 ViewDefinition-to-DuckDB-SQL converter. It parses official ViewDefinition JSON into validated dataclasses (`fhir4ds/viewdef/parser.py`), generates executable DuckDB SQL from them via the `fhirpath()` UDF family (`fhir4ds/viewdef/generator.py`), and ships two manifest-driven ViewDefinition libraries — the OMOP CDM v5.5 mapping and the HL7 IPS 2.0.1 extraction — materialized as views over a staged FHIR resources table (`fhir4ds/viewdef/runner.py`, `fhir4ds/viewdef/omop_runner.py`, `fhir4ds/viewdef/ips_runner.py`, `fhir4ds/viewdef/ips_summary.py`).

One feature family is a deliberate fhir4ds extension not present in the SQL-on-FHIR v2 spec: the `joins` field, `Join`, `JoinType` and the join generators (`fhir4ds/viewdef/__init__.py:10-26`, `fhir4ds/viewdef/types.py:998-1000`). Portable ViewDefinition authors should use the SQLQuery profile in the fhir4ds/sqlquery package instead.

## Module map

### fhir4ds/viewdef/

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/viewdef/__init__.py` | Aggregates and re-exports the package's public API: error classes, dataclasses/enums, parser entry points and the SQL generator. | `parse_view_definition`, `validate_view_definition`, `SQLGenerator`, `ViewDefinition`, `__version__` |
| `fhir4ds/viewdef/errors.py` | Exception hierarchy: a common base inheriting `ValueError` plus five typed subclasses. | `SQLOnFHIRError`, `ParseError`, `ValidationError`, `GenerationError`, `ConstantResolutionError`, `UnsupportedFeatureError` |
| `fhir4ds/viewdef/types.py` | Shared field validators, FHIR primitive lexical checks, the `Constant` value[x] machinery, and the spec-owning dataclasses (`Column`, `Select`, `Constant`, `Join`, `ViewDefinition`) plus the Tabular profile registry and FHIR-to-DuckDB type map. | `ColumnType`, `JoinType`, `Column`, `Select`, `Constant`, `Join`, `ViewDefinition`, `validate_sql_name`, `fhir_type_to_duckdb`, `validate_root_metadata_fields`, `validate_supported_view_profiles` |
| `fhir4ds/viewdef/metadata.py` | Central allowlist module: profile canonical URLs, PublicationStatus/FHIR-version code sets, resource-type set, R4 type names. | `KNOWN_FHIR_RESOURCE_TYPES`, `FHIR_VERSION_CODES`, `SHAREABLE_VIEWDEFINITION_PROFILE_CANONICALS`, `is_known_fhir_type` |
| `fhir4ds/viewdef/parser.py` | Strict official-JSON parser boundary (all helpers raise typed `ParseError`), plus the permissive warning-returning validator and a file-loading convenience. | `parse_view_definition`, `validate_view_definition`, `load_view_definition`, `collect_column_names` |
| `fhir4ds/viewdef/constants.py` | Constant resolution: `Constant` values to FHIRPath literals and `%ConstantName` substitution with a lexically aware scanner. | `ConstantResolver`, `iter_constant_references`, `extract_constant_references`, `resolve_constant`, `FHIRPATH_BUILTIN_VARIABLES` |
| `fhir4ds/viewdef/generator.py` | The SQL generator (3164 lines): runtime type/cardinality guards, root joins, view-target joins, iterator lowering (forEach/forEachOrNull/repeat), unionAll expansion, validation preflight, and the public entry points. | `SQLGenerator`, `SQLGenerator.generate`, `SQLGenerator.generate_from_json`, `_process_selects`, `_build_single_query`, `_ChainState` |
| `fhir4ds/viewdef/unnest.py` | Lowers iterator directives to DuckDB `JOIN LATERAL ... UNNEST` fragments (legacy path, used only when the pipelined chain is unavailable). | `generate_foreach_unnest`, `generate_foreachornull_unnest`, `generate_repeat_unnest`, `UnnestGenerator` |
| `fhir4ds/viewdef/join.py` | SQL JOIN clause generation for `join` specs (legacy/public surface; the shipped OMOP library does not use it — the main generator has its own `_generate_join_on`). | `JoinGenerator`, `generate_join`, `generate_on_condition`, `resource_to_table_name` |
| `fhir4ds/viewdef/union.py` | Deprecated compatibility module preserving the legacy importable UNION ALL helper surface; the main generator implements unions inline. | `generate_union_all`, `UnionGenerator`, `flatten_union_all`, `UnionGeneratorError` |
| `fhir4ds/viewdef/utils.py` | Shared utilities: strict vs physical SQL identifier quoting, case-insensitive identifier folding, resource pluralization. | `quote_identifier`, `quote_sql_identifier`, `fold_sql_identifier`, `pluralize_resource` |
| `fhir4ds/viewdef/runner.py` | Generic manifest-driven composition runner: turns ViewDefinition families into a DuckDB schema of views, with dependency ordering, projections, unions and SQLQuery steps. | `run_composition`, `build_composition_plan`, `materialize_views`, `compose_union`, `composition_ddl`, `load_manifest` |
| `fhir4ds/viewdef/omop_runner.py` | Thin OMOP entry point: resolves the OMOP manifest path and delegates to the runner; no mapping logic itself. | `OMOP_DIR`, `MANIFEST`, `create_omop_views` |
| `fhir4ds/viewdef/ips_runner.py` | Thin IPS entry point: resolves the IPS manifest path and delegates to the runner. | `IPS_DIR`, `MANIFEST`, `create_ips_views` |
| `fhir4ds/viewdef/ips_summary.py` | Composes an IPS `$summary` document Bundle from a patient's resources: CQL grouping library, SQL period filter, composer SQLQuery Library. | `IPSSummary`, `prepare`, `load_ips_valuesets`, `ips_valueset_cache`, `SECTION_DEFINES`, `IPSSummaryError` |

How these cooperate: `parser.py` turns JSON into dataclasses defined in `types.py`, whose shared validators and `metadata.py` allowlists both parser and generator call. `generator.py` preflights the dataclass tree, resolves `%constant` references via `constants.py`, and lowers the select tree into nested-subquery SQL; `unnest.py`, `join.py` and `union.py` are legacy helper surfaces the generator calls or preserves for compatibility. `runner.py` drives `parser.py` + `generator.py` per manifest step and executes DDL on a caller-supplied DuckDB connection; `omop_runner.py` and `ips_runner.py` are two-line-thick wrappers over it, and `ips_summary.py` layers IPS document composition on top of the IPS views.

### fhir4ds/viewdef/resources/

Package data, not code — the only Python is the package marker. Paths are resolved relative to `fhir4ds/viewdef/ips_runner.py:26` and `fhir4ds/viewdef/omop_runner.py:20-21`, so the tree must ship as package data.

| directory | contents | loaded by |
|---|---|---|
| `fhir4ds/viewdef/resources/fhir_array_elements.json` | FHIR R4 element names with max cardinality `*` | `fhir4ds/viewdef/generator.py:199` |
| `fhir4ds/viewdef/resources/omop/` | 18 JSON files: 15 `*-source-view.json` / `*-view.json` ViewDefinitions plus `manifest.json`, `vocabulary.json`, `conceptmap-view.json`, `conceptmap-supplements.json` | OMOP tests via `OMOP_DIR`; sqlquery tests |
| `fhir4ds/viewdef/resources/omop/sqlqueries/` | 10 SQLQuery `Library` JSON files named after the OMOP table (`person-omop.json`, …, `condition-analysis.json`) | sqlquery library tests; runner via manifest |
| `fhir4ds/viewdef/resources/omop/demo/` | `resources.ndjson` (11 FHIR resources) and `expected-rows.json` (expected OMOP output per table) | `fhir4ds/viewdef/tests/omop/` fixtures |
| `fhir4ds/viewdef/resources/ips/` | 23 JSON files: 21 `*-view.json` ViewDefinitions plus `manifest.json` | `fhir4ds/viewdef/ips_runner.py:26` |
| `fhir4ds/viewdef/resources/ips/demo/` | `resources.ndjson` (official CC0 IPS 2.0.1 IG example Bundles), `resources-synthetic.ndjson`, `expected-rows.json`, `README.md` | IPS runner/tests |
| `fhir4ds/viewdef/resources/ips/summary/` | `composer.json` (document Bundle SQLQuery Library), `grouping.cql` (section-grouping CQL library) | `fhir4ds/viewdef/ips_summary.py:49` |
| `fhir4ds/viewdef/resources/ips/summary/valuesets/` | `enumerated-valuesets.json` (ValueSet Bundle) | `fhir4ds/viewdef/ips_summary.py:52` |
| `fhir4ds/viewdef/resources/ips/sqlqueries/` | 4 SQLQuery Libraries: `document-summary.json`, `missing-required.json`, `conformance.json`, `section-content.json` | IPS runner (via manifest) |

The two library families are distributable SQL-on-FHIR `Library` packages in their own right; `manifest.json` in each family dir is the entry point and declares the contract ("THE VIEWS EXTRACT AND THE QUERIES MAP" for OMOP; `omop_version: 5.5`, `spec: hl7.fhir.uv.ips#2.0.1`).

## How it fits together

1. A caller parses official ViewDefinition JSON (string or dict) with `parse_view_definition` (`fhir4ds/viewdef/parser.py`), which runs the strict per-field helpers, preserves unknown top-level keys in `extra_fields`, and produces a validated `ViewDefinition` dataclass (`fhir4ds/viewdef/types.py`). A permissive alternative, `validate_view_definition`, returns warnings instead of raising.
2. The caller passes the parsed dataclass to `SQLGenerator.generate` (`fhir4ds/viewdef/generator.py`); raw dict/JSON input is refused with a TypeError pointing at the `generate_view_sql` facade (`generator.py:3070-3084`).
3. `generate()` runs a fixed validation sequence (shapes, constants, FHIRPath syntax, collection cardinality heuristics, unique names, iterator mutual exclusion, unionAll branch schema equality, where boolean-ness, element-ID types, resource type; `generator.py:3124-3137`), resets per-query state, and builds a `ConstantResolver` from the ViewDefinition's constants.
4. `_generate_single_resource` expands unionAll alternatives, builds root joins (resource-target and view-target via `view_tables`), applies the resourceType restriction (FROM-side filtered subquery for right/full joins), and delegates per alternative to `_build_single_query`.
5. `_build_single_query` lowers the select tree through `_process_selects`, which builds the pipelined unnest subquery chain (`_ChainState`/`_assemble_chain`): columns are projected at their defining level, where filters emit `fhirpath_json(...) = '[true]'` with null-preservation wrapping, and `%rowIndex` is threaded via `COALESCE(<alias>__row_index, 0)`.
6. Column expressions route through `_resolve_environment_path_context` and `_route_join_path`, splice `%constant`/`%rowIndex` substitutions, pick the UDF (`fhirpath_json`/`fhirpath_text` per declared type), apply TRY_CAST targets, runtime type/cardinality guards, and `NULLIF(..., '')` empty-collection semantics.
7. The result is one DuckDB SQL string (or several UNION ALL-ed strings) relying on the `fhirpath()` UDF family registered elsewhere; the package itself never touches a database connection.
8. At the library level, `run_composition` (`fhir4ds/viewdef/runner.py`) loads a `manifest.json`, plans ordered DDL steps (view → projected view → union → sqlquery) via `build_composition_plan`, creates the schema, and `CREATE OR REPLACE VIEW`s each step on the caller's connection. `create_omop_views` and `create_ips_views` are the OMOP and IPS entry points; `ips_summary.py` then materializes a section-assignment table (CQL-translated, period-filtered) and composes the document Bundle.
9. `composition_ddl` records the CREATE statements during execution so they can be replayed on another engine (e.g. DuckDB-WASM in the browser).

## Dependencies

Into the package:
- `fhir4ds/viewdef/generator.py` imports the `parse` function from the fhirpath parser package (`fhir4ds/fhirpath/parser/__init__.py`) as `parse_fhirpath`; generated SQL depends at runtime on the `fhirpath_json`/`fhirpath_text`/`fhirpath_repeat` UDFs.
- `fhir4ds/viewdef/metadata.py` reads `fhir4ds/fhirpath/models/r4/type2Parent.json` at import time.
- `fhir4ds/viewdef/ips_summary.py` lazily imports, always relative, the CQL loader class FHIRDataLoader, the parse_cql function, the CQLToSQLTranslator class and the ResolvedValueSet type from the fhir4ds.cql package — because viewdef must never import the cql package by its absolute name (enforced by `fhir4ds/operations/tests/test_api_surface_contract.py`).
- The viewdef and sqlquery modules are kept one-way: viewdef must not import sqlquery (`fhir4ds/viewdef/omop_runner.py` module docstring); the runner decodes Library SQL inline.

Out of the package (who consumes viewdef):
- `fhir4ds/__init__.py` exposes a `generate_view_sql` facade over `SQLGenerator.generate`.
- `fhir4ds/sqlquery/runner.py` and `fhir4ds/sqlquery/dispatch.py` call `generate()` and `run_composition`; `fhir4ds/sqlquery/errors.py` builds on `SQLOnFHIRError`.
- `fhir4ds/operations/capabilities/viewdefinition_run.py` and `measure.py`, `fhir4ds/piqi/terminology.py` and `scorecard.py`, and the conformance scripts (`conformance/scripts/run_viewdef.py`, `run_ips.py`, `run_omop.py`) all drive the parser/generator.
- `fhir4ds/serve/routes/summary.py` consumes `ips_summary.py`; the serve app module calls `load_ips_valuesets`.

## Resources

- `fhir4ds/viewdef/resources/fhir_array_elements.json` — read at class-definition time for `_FHIR_ARRAY_ELEMENTS` (`generator.py:1629`); the JSON is read on module import.
- `fhir4ds/fhirpath/models/r4/type2Parent.json` — read at import time by `fhir4ds/viewdef/metadata.py`; a missing/corrupt file raises RuntimeError at import.
- `fhir4ds/viewdef/resources/omop/` and `fhir4ds/viewdef/resources/ips/` — the two shipped ViewDefinition/SQLQuery libraries with manifests and demo corpora (see Module map).
- No network access, no filesystem writes; all SQL goes through the caller-supplied DuckDB connection.

## Invariants and traps

- `SQLOnFHIRError` deliberately inherits `ValueError` so callers catching bare `ValueError` still get typed errors; do not change the base without auditing `except ValueError` call sites (see `fhir4ds/viewdef/errors.py` lines 11 and 18-23).
- The strict parser and the permissive validator intentionally differ in severity (raise vs warn); do not collapse the two paths (`fhir4ds/viewdef/parser.py:196-206`, `700-750`).
- Where predicates accept only a singleton boolean true: `fhirpath_json(...) = '[true]'`; the permissive `fhirpath_bool` UDF must not be reintroduced (`fhir4ds/viewdef/generator.py:2057`, SOF-VD-09 doctrine).
- Built-in FHIRPath variables are checked BEFORE the user-constant map, so a user constant cannot shadow them (`fhir4ds/viewdef/constants.py:388`); `%name` substitution is lexical and skips string literals, backtick identifiers and comments (`constants.py:64-81`).
- Two different quoting regimes: caller-supplied `source_table` is split on dots and each part allowlisted, while engine-materialised relations are quoted as ONE physical identifier with dots included (`fhir4ds/viewdef/generator.py:102-105` vs `120-130`, ARCH-030). Likewise `fhir4ds/viewdef/utils.py` holds two doctrines: strict `quote_identifier` vs loose `quote_sql_identifier` (`utils.py:36-50`).
- `generate()` mutates the caller's `ViewDefinition` (`profile`, `fhirVersion`, `resource` reassigned in place) and `_validate_where_shapes` rewrites `where` lists in place (`generator.py:3113-3142`, `1612-1617`).
- Per-query generator state (`_pending_chain`, `_base_type_filter_in_from`, `_alias_counter`, `_constant_resolver`) is reset at the top of `generate()`; a reused `SQLGenerator` must never leak it across calls (`generator.py:3095-3139`).
- Columns are projected at their DEFINING chain level under carried aliases `__col_<name>`; evaluating raw expressions at the outer level re-parses parent iterator elements per child row (measured 12.6s → 0.19s) (`generator.py:2368-2381`).
- forEachOrNull null-row preservation is a pinned draft-spec extension: the null row survives filters via `(<var> IS NULL OR cond)` wrapping, and union-branch suppression keys on wrapper identity, not on path equality (`generator.py:2408-2413`, `3015-3032`).
- unionAll validation enforces full schema equality — names, FHIR types, collection flags, order — not just names, and only the FIRST branch contributes the effective schema for duplicate-name checks (`generator.py:1959-1973`, `parser.py:580-609`, `types.py:1228-1230`).
- `parse_view_definition` counts duplicate column names over the first-branch schema and rejects JSON `null` for `joins` while defaulting absence to `[]` (`parser.py:646-651`).
- `Column.__post_init__` mutates `self.type` (string → `ColumnType`, unknown URIs preserved as strings), so isinstance checks must tolerate `str` (`fhir4ds/viewdef/types.py:691-694`, `588-597`).
- `extra_fields` is excluded from dataclass `repr`/`compare`, so two ViewDefinitions differing only in unknown keys are equal (`types.py:1116`).
- Profile activation keys off `meta.profile`, not the root `profile` field, and accepts both legacy and official canonical spellings (`types.py:1136-1146`, `fhir4ds/viewdef/metadata.py:14-30`).
- Stem/table normalization in the runner is a global `.replace("-view","")`; distinct manifest keys can collide — the output-table uniqueness check turns this into a typed ValueError and must not be bypassed (see `fhir4ds/viewdef/runner.py` lines 204, 357 and 488-500).
- A SQLQuery table that also declares a projection is a hard error; shape the SQL body instead (`runner.py:573-580`).
- The OMOP views-vs-queries split is contractual: views extract, queries map; vocabulary priorities live in `fhir4ds/viewdef/resources/omop/vocabulary.json`, not in generated SQL (`fhir4ds/viewdef/tests/omop/test_no_vocabulary.py:3`, `fhir4ds/viewdef/resources/omop/manifest.json`).
- `fhir4ds/viewdef/resources/ips/demo/resources.ndjson` is externally authored (official IG examples, CC0) — corrections belong in the synthetic file (`fhir4ds/viewdef/resources/ips/demo/README.md`).
- Demo corpora double as test fixtures with exact row counts; changing an ndjson line silently breaks expected-row assertions (`fhir4ds/viewdef/resources/omop/demo/expected-rows.json`).
- `__version__` in `fhir4ds/viewdef/__init__.py` ("0.0.31") is a separate literal from the one in `fhir4ds/operations/__init__.py`; bump them in lockstep (`fhir4ds/viewdef/__init__.py:56`).
- Every public symbol must be listed in `__all__` or wildcard imports will not see it (`fhir4ds/viewdef/__init__.py:58-79`).
- The legacy lateral helpers in `fhir4ds/viewdef/unnest.py` are emitted only when `chain is None` (deprecated union.py compatibility); changes there must stay in lockstep with the chain path (`generator.py:2302-2312`).
- `fhir4ds/viewdef/join.py` uses only the FIRST TWO on-clause paths and ignores the rest silently; the module is a legacy public surface not driving current generation (`join.py:84-96`).
- `fhir_type_to_duckdb` raises on unknown types (no VARCHAR fallback); new FHIR primitives require editing `_FHIR_TYPE_TO_DUCKDB` (`types.py:1343-1347`).
- The `column.collection` branch runs first for every path, bare `` and `%context` included; for `` the type probe is the physical-JSON guard (`fhir4ds/viewdef/generator.py::generate_column_expr`). Cardinality has its own lazy `CASE` with its own message. `_next_alias` emits ASCII-only aliases that start with a letter.

## Open questions

- Whether `resolve_constant` and `resolve_constants_in_path` (`fhir4ds/viewdef/constants.py`) are exercised on production paths: generator.py appears to substitute references itself via `iter_constant_references`, and no non-test caller of the two functions was found (`fhir4ds/viewdef/constants.py` notes).
- Behavior of `fhir4ds/viewdef/constants.py` lines 501-579 (`ConstantResolver.resolve_in_path`, `add_from_dict`) was not covered by the documented notes unit.
- Whether `UnsupportedFeatureError` is currently raised anywhere inside the viewdef package itself; importers found are in cql, operations and benchmarks only (`fhir4ds/viewdef/errors.py` notes).
- `_SAFE_IDENTIFIER_RE` in `fhir4ds/viewdef/generator.py` is described as a transition alias, but no non-test caller was found in the documented lines; possibly dead.
- Whether `_load_fhir_array_elements` is cached by later callers, or re-reads `fhir4ds/viewdef/resources/fhir_array_elements.json` on every call (`generator.py` lines 1-500 notes).
- The name of the generator method containing lines 2001-2049 (the where-boolean validator tail) was not established from the documented ranges.
- Whether `_generate_multi_resource_union` (`generator.py`) is fully dead: `resource` is validated to a single string, so no validated input reaches it (`generator.py` lines 2501-3000 notes).
- Whether `generate_from_json`, `collect_column_names`, `load_view_definition`, `ViewDefinition.from_dict`, `TABULAR_PRIMITIVE_TYPE_NAMES` or any `fhir4ds/viewdef/join.py` / `fhir4ds/viewdef/union.py` public symbol has production (non-test) callers: none were found in the documented greps.
- Which module (if any) loads `fhir4ds/viewdef/resources/omop/conceptmap-supplements.json` at runtime; grep only finds it in tests and the wheel cleanroom (`resources` notes).
- Whether the OMOP family is loaded at runtime by production code outside viewdef/sqlquery tests, or whether production only ever loads IPS (`resources` notes).
- Where `__version__` from `fhir4ds/viewdef/__init__.py` is consumed specifically versus the operations package's own version literal (`__init__` notes).
- Who is meant to call `render_view_sqls` / `render_composition_ddl` / `composition_ddl` (`fhir4ds/viewdef/runner.py`) in production: no caller found in this worktree; possibly external (browser/render path) or tests only (`runner.py` lines 501-721 notes).
- Whether the OMOP manifest comment's "3.0.0-ballot" IG citation vs the FHIR_VERSION_CODES "6.0.0-ballot4" verification implies codes beyond the shipped set (`fhir4ds/viewdef/metadata.py` notes).

