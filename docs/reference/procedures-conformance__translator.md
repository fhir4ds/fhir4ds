# Rules — Translator conformance notes

Rules a maintainer must keep, moved VERBATIM from `conformance/architecture/translator/AGENTS.md`. Each entry keeps its id
(`CT###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| CT001 | CQL-to-SQL Translator: Architectural Guide | conformance/architecture/translator/AGENTS.md |
| CT022 | How to Add Common Things | conformance/architecture/translator/AGENTS.md |

<a id="CT001"></a>

# CQL-to-SQL Translator: Architectural Guide

**Start here.** This document covers principles, component responsibilities, antipatterns, and
rules for working in the translator. Read this before touching any translator code.

For deeper detail:
- `DESIGN.md` — three-phase pipeline, shape metadata, CTE organization, ExprUsage rules
- `TECHNICAL_SPECIFICATION.md` — translation patterns, SQL conventions, supported/unsupported features

---


<a id="CT022"></a>

## How to Add Common Things

### New CQL fluent function
1. Implement translation in `expressions.py` as an AST-based translation (not Strategy 2)
2. Add tests in `tests/unit/test_v2_expressions.py`
3. If it involves status filtering, implement extraction in `status_filter_extractor.py`
4. Do not add to `status_filters.json`

### New FHIR resource type
1. Add StructureDefinition JSON to `resources/schema/fhir-r4-4.0.1/`
2. Add to `load_default_resources()` list in `fhir_schema.py`
3. Add any precomputed column mappings to `resources/schema/fhir-r4-4.0.1/column_mappings.json`
4. No Python code changes needed for basic retrieves

### New QI Core profile
1. Add to `resources/schema/qicore-4.1.1/qicore-profiles.json` under the appropriate section
2. If it adds component columns (like blood pressure), add LOINC codes to
   `resources/terminology/component_codes.json` and keywords to `component_profile_keywords`
3. No Python code changes needed

### New FHIR version (e.g., R4B or R5)
1. Create `resources/schema/fhir-r4b-4.3.0/` with StructureDefinitions and config files
2. Copy and update `column_mappings.json`, `choice_type_prefixes.json`, `fhir_type_mappings.json`
3. Update `ModelConfig` with the new version option
4. `FHIRSchemaRegistry` and `ProfileRegistry` pick up new paths automatically

### New US Core or QI Core version
1. Create the versioned dir (`resources/schema/us-core-6.1.0/` etc.)
2. Populate `extension_paths.json` (US Core) or `qicore-profiles.json` (QI Core)
3. Update `ModelConfig` version strings
4. No translator Python code changes needed

---


