# conformance/architecture/translator — working notes

An architectural guide to the CQL-to-SQL translator, a population-first compiler for DuckDB with FHIR UDFs (one row per patient). The guide's prose lives next to this file (`DESIGN.md`, `TECHNICAL_SPECIFICATION.md`); the code it describes is `fhir4ds/cql/translator/`, which has its own rules in `fhir4ds/cql/AGENTS.md`.

## Where things are

- `conformance/architecture/translator/DESIGN.md` — three-phase pipeline, shape metadata, CTE organization, `ExprUsage` rules.
- `conformance/architecture/translator/TECHNICAL_SPECIFICATION.md` — translation patterns, SQL conventions, supported and unsupported features.
- `fhir4ds/cql/translator/translator.py` (`CQLToSQLTranslator`), `context.py` (`SQLTranslationContext`), `expressions/` (expression lowering), `cte_builder.py`, `fhir_schema.py`, `profile_registry.py`, `model_config.py`, `column_generation.py`, `patterns/retrieve.py`, `property_scanner.py`, `component_codes.py`, `status_filter_extractor.py` — the component map (CT004).
- Versioned data lives under `fhir4ds/cql/resources/` (`schema/`, `terminology/`, legacy `fhir/` and `profiles/`), not under `translator/resources/` as the guide says.

## Rules to keep

- CQL is the source of truth for all logic; logic defined in CQL is read from the AST, never duplicated in a JSON config file. What the translator cannot read from the AST is a translator bug (CT003).
- Pure AST pipeline: no SQL string manipulation between input and the final `to_sql()`; the retrieve optimizer, placeholder resolver and CTE deduplication need to inspect and rewrite the AST (CT003).
- `SQLTranslationContext` is the single runtime source of truth for versioned data (`fhir_schema`, `profile_registry`, `column_mappings`, `choice_type_prefixes`, `extension_paths`); no translator module loads its own resources at call time (CT003).
- Three-layer schema separation: `FHIRSchemaRegistry` (FHIR base schema), `ProfileRegistry` (profiles), `SQLTranslationContext` (runtime); `translator.py` is the only place the two registries are instantiated (CT003, CT004).
- Fail fast, never silently compensate: a missing registry or schema file raises (CT003).
- Terminology files may load as module-level constants; `resources/schema/` files load only through `ModelConfig`-aware registries (CT003).
- `cte_builder.py` raises `RuntimeError` when `context.fhir_schema` is `None`; `FHIRSchemaRegistry` is always built with `model_config=`; `ProfileRegistry` comes from `ProfileRegistry.from_model_config(config)` or `context.profile_registry` (CT004).
- The Do's and Don'ts code block (CT005-CT019) and the fixed antipatterns (CT020, CT021) are the canonical examples: use context, registries once at startup, AST nodes; never legacy paths, import-time loading or config fallbacks.

## Traps

- The guide predates the current tree: it names `resources/` and `tests/unit/test_v2_expressions.py` relative to a translator package, while the tree has `fhir4ds/cql/resources/` and `fhir4ds/cql/tests/unit/test_v2_expressions.py`. `_STATUS_FILTER_FALLBACKS` (antipattern 3) is no longer in `fhir4ds/cql/translator/*.py`; `fhir4ds/cql/resources/terminology/status_filters.json` still exists. Check the code before relying on a path.
- On the reference page the Do's and Don'ts code block appears as separate entries (CT006-CT019), because the splitter cut at every line starting with `#`; read them in order.

## Testing and procedures

- How to add a fluent function, a resource type, a profile or a FHIR version: CT022.
```
python3 -m pytest fhir4ds/cql/tests/unit/test_v2_expressions.py -q
```

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Rules a maintainer must keep (22 sections) | [docs/reference/rules-conformance__translator.md](../../../docs/reference/rules-conformance__translator.md) |
| Procedures and commands (2 sections) | [docs/reference/procedures-conformance__translator.md](../../../docs/reference/procedures-conformance__translator.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (CT001) | Intro of the CQL-to-SQL translator architectural guide: start here; points at DESIGN.md and TECHNICAL_SPECIFICATION.md. | [text](../../../docs/reference/procedures-conformance__translator.md#CT001) |
| (CT002) | What the translator is: a population-first CQL-to-SQL compiler producing one row per patient; not a general CQL interpreter, out-of-scope edge cases are excluded. | [text](../../../docs/reference/rules-conformance__translator.md#CT002) |
| (CT003) | Six guiding principles with rationale: CQL is the source of truth, pure AST pipeline (no SQL string manipulation), SQLTranslationContext is the single runtime source of truth, three-layer schema separation, fail fast, terminology … | [text](../../../docs/reference/rules-conformance__translator.md#CT003) |
| (CT004) | Component map: per-module owns / does not own / rule (translator.py, context.py, expressions.py, cte_builder.py, fhir_schema.py, profile_registry.py, model_config.py, column_generation.py, patterns/retrieve.py, … | [text](../../../docs/reference/rules-conformance__translator.md#CT004) |
| (CT005) | Do's and Don'ts heading and first DO (use context for all versioned data); the code block that follows is split into CT006-CT019 by lines starting with #. | [text](../../../docs/reference/rules-conformance__translator.md#CT005) |
| (CT006) | Code fragment of the Do's and Don'ts block (a '# Correct' comment and its lines), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT006) |
| (CT007) | Code fragment of the Do's and Don'ts block ('# Wrong - bypasses versioning, ignores custom ModelConfig'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT007) |
| (CT008) | Code fragment of the Do's and Don'ts block (a '# Correct' comment and its lines), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT008) |
| (CT009) | Code fragment of the Do's and Don'ts block ('# Wrong - uses legacy hardcoded path, ignores versioning'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT009) |
| (CT010) | Code fragment of the Do's and Don'ts block (a '# Correct' comment and its lines), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT010) |
| (CT011) | Code fragment of the Do's and Don'ts block ('# Wrong - silently creates a misconfigured registry'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT011) |
| (CT012) | Code fragment of the Do's and Don'ts block ('# Correct - extractor reads the actual CQL definition'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT012) |
| (CT013) | Code fragment of the Do's and Don'ts block ('# Wrong - duplicates CQL logic in a config file that will silently drift'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT013) |
| (CT014) | Code fragment of the Do's and Don'ts block ('# Correct - build AST nodes'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT014) |
| (CT015) | Code fragment of the Do's and Don'ts block ('# Wrong - string manipulation mid-pipeline'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT015) |
| (CT016) | Code fragment of the Do's and Don'ts block ('# Wrong - loads at import time, ignores ModelConfig'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT016) |
| (CT017) | Code fragment of the Do's and Don'ts block ('# Correct - loaded once at startup via FHIRSchemaRegistry, accessed via context'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT017) |
| (CT018) | Code fragment of the Do's and Don'ts block ('# Wrong - profile knowledge belongs in qicore-profiles.json'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT018) |
| (CT019) | Code fragment of the Do's and Don'ts block ('# Correct - ProfileRegistry resolves this from versioned config'), verbatim. | [text](../../../docs/reference/rules-conformance__translator.md#CT019) |
| (CT020) | Antipatterns found in this codebase and fixed - do not reintroduce (import-time resource loading, bare FHIRSchemaRegistry() fallback, CQL logic duplicated in status_filters.json which is still present and tracked for removal, … | [text](../../../docs/reference/rules-conformance__translator.md#CT020) |
| (CT021) | Code fragment closing antipattern 5 ('# then at use site:') and why the fallback was wrong; split off by its leading #. | [text](../../../docs/reference/rules-conformance__translator.md#CT021) |
| (CT022) | How to add common things: a CQL fluent function, a FHIR resource type, a QI Core profile, a new FHIR version, a new US Core / QI Core version. | [text](../../../docs/reference/procedures-conformance__translator.md#CT022) |
| (CT023) | Resources directory layout: which sub-directories are version-sensitive (schema/, via ModelConfig), legacy (fhir/, profiles/) or stable (terminology/). | [text](../../../docs/reference/rules-conformance__translator.md#CT023) |
| (CT024) | Key data structures (ModelConfig, FHIRSchemaRegistry, ProfileRegistry, SQLTranslationContext, ExprUsage, RowShape, DefinitionMeta, ColumnDefinition, SQLRetrieveCTE) and where their full detail lives. | [text](../../../docs/reference/rules-conformance__translator.md#CT024) |
