# fhir4ds.dqm — architecture


Part of: [fhir4ds](../../AGENTS.md).

The dqm package is the Digital Quality Measure Orchestrator & Audit Engine: it
turns FHIR R4 Measure resources plus CQL libraries into executable SQL, runs
them against a DuckDB-backed source, and produces population counts, audit
evidence, narratives, and FHIR MeasureReports — either one-shot/batch (files)
or continuously materialized (HAPI/PostgreSQL and Mongo change queues).

## Purpose

- Parse a FHIR Measure (or Bundle) into a population map and refuse to drop
  declared populations (`fhir4ds/dqm/parser.py`).
- Resolve Measure/CQL/ValueSet artifacts from local files or a HAPI FHIR REST
  server (`fhir4ds/dqm/artifacts.py`).
- Compile and evaluate measures with optional audit evidence pruning,
  narratives, stratifiers, and MeasureReport export
  (`fhir4ds/dqm/evaluator.py`).
- Run a batch of measures from a config file and write results, summaries,
  MeasureReports, definition outputs and a run manifest (`fhir4ds/dqm/batch.py`,
  `fhir4ds/dqm/config.py`).
- Materialize results continuously from a durable per-patient change queue —
  PostgreSQL LISTEN/NOTIFY for HAPI (`fhir4ds/dqm/hapi_materialization.py`) and
  Mongo change streams (`fhir4ds/dqm/mongo_materialization.py`).
- Re-export a pandas-free public surface so parser/types/artifacts/audit can
  load in Pyodide browser workers (`fhir4ds/dqm/__init__.py`).

## Module map

| file | responsibility | key symbols |
|---|---|---|
| fhir4ds/dqm/__init__.py | Package init; eager pandas-free re-exports, lazy pandas-bound ones via PEP 562 `__getattr__` | `__getattr__`, `_LAZY_EXPORTS`, `__version__`, `MeasureEvaluator` (lazy), `MeasureParser`, `AuditEngine`, `DQMError` |
| fhir4ds/dqm/types.py | Pure data types: audit enums and Measure→CQL mapping dataclasses | `AuditPersona`, `AuditMode`, `AuditOrStrategy`, `PopulationEntry`, `GroupMap`, `PopulationMap`, `StratifierEntry`, `SupportingEvidenceDef` |
| fhir4ds/dqm/errors.py | The two package exceptions; dependency-free | `DQMError`, `MeasureParseError` |
| fhir4ds/dqm/parser.py | FHIR Measure JSON → PopulationMap; validation gate for population codes | `MeasureParser`, `MeasureParser.parse`, `MeasureParser.POPULATION_CODES` |
| fhir4ds/dqm/artifacts.py | Resolver boundary: Measure/CQL/ValueSet lookup from files or HAPI REST; factory | `ArtifactResolver`, `FileArtifactResolver`, `HapiArtifactResolver`, `ValueSetRef`, `MeasureArtifact`, `LibraryArtifact`, `create_artifact_resolver` |
| fhir4ds/dqm/audit.py | Evidence relevance-pruning per persona and flat→grouped compaction | `AuditEngine`, `AuditEngine.prune_evidence`, `RELEVANCE_STRATEGIES` |
| fhir4ds/dqm/narrative.py | Human-readable audit explanation fragments from grouped evidence | `NarrativeGenerator`, `NarrativeGenerator.generate`, `TEMPLATES`, `FAILURE_TEMPLATES` |
| fhir4ds/dqm/models.py | Result dataclass with safe per-patient slicing | `MeasureResult`, `MeasureResult.per_patient` |
| fhir4ds/dqm/config.py | Batch-run config dataclasses and JSON/YAML loaders | `DQMConfigError`, `MeasureSpec`, `SourceSpec`, `OutputSpec`, `DQMRunConfig`, `load_run_config`, `parse_run_config` |
| fhir4ds/dqm/batch.py | Reusable batch runner: validate, inspect, evaluate, write outputs | `run_batch`, `validate_config`, `inspect_config`, `MeasureRunRecord`, `BatchRunResult`, `_resolve_cql_path` |
| fhir4ds/dqm/evaluator.py | Core orchestrator (~2092 lines): compile/execute measures, evidence pruning, narratives, summaries, CSV/MeasureReport export | `MeasureEvaluator`, `CompiledMeasure`, `CompiledGroup`, `evaluate`, `compile_measure`, `execute_compiled_measure`, `summary_report`, `to_measure_report`, `_population_masks`, `_audit_cell_is_true`, `_cell_is_absent` |
| fhir4ds/dqm/reactive.py | Incremental re-evaluation against delta-tracking source adapters | `ReactiveEvaluator`, `ReactiveEvaluator.update`, `last_sync` |
| fhir4ds/dqm/hapi_materialization.py | HAPI/PostgreSQL change-queue materialization worker (~2062 lines) | `HapiMaterializationConfig`, `HapiMaterializationRuntime`, `process_queue_once`, `listen_and_process`, `claim_pending_patients`, `persist_patient_measure_result`, `install_materialization_schema`, `_publish_measure_report_to_hapi` |
| fhir4ds/dqm/mongo_materialization.py | Mongo change-stream materialization worker (~1951 lines) | `MongoMaterializationConfig`, `MongoMaterializationRuntime`, `load_mongo_materialization_config`, `install_mongo_materialization`, `process_queue_once`, `listen_and_process`, `publish_measure_report_to_mongo`, `claim_pending_patients` |
| fhir4ds/dqm/sql/__init__.py | Docstring-only initializer for packaged SQL assets (no re-exports) | (none) |

## How it fits together

1. A caller (CLI `fhir4ds/cli/dqm.py`, MCP, batch, or materialization worker)
   starts from a FHIR Measure resource + CQL library + optionally ValueSets.
2. `fhir4ds/dqm/artifacts.py` resolves those artifacts: `FileArtifactResolver`
   from local include/valueset paths, `HapiArtifactResolver` over FHIR REST,
   chosen via `create_artifact_resolver`.
3. `fhir4ds/dqm/parser.py` parses the Measure into a `PopulationMap` (groups,
   populations with CQL expression names and audit personas, stratifiers,
   population basis, supporting-evidence definitions). Unknown population
   codes are fatal; missing CQL expressions are warning-and-drop.
4. `fhir4ds/dqm/evaluator.py` (`MeasureEvaluator`) compiles each group's CQL to
   population SQL (translator from `fhir4ds/cql/__init__.py`, lazily imported), optionally
   in POPULATION or FULL audit mode, caching compiled SQL keyed on content,
   parameters, audit settings and patient scope.
5. Execution runs the SQL on the DuckDB connection (never via PREPARE/EXECUTE,
   QA-D09-001), applies `filter_to_ip`, prunes evidence per persona via
   `AuditEngine`, optionally adds narratives via `NarrativeGenerator`, and
   returns a `MeasureResult`.
6. Consumers derive outputs: `summary_report` and `to_measure_report` (both
   must go through `_population_masks`, the single attribution authority),
   `to_csv`, or batch-level file outputs from `fhir4ds/dqm/batch.py`.
7. For continuous materialization, `fhir4ds/dqm/hapi_materialization.py`
   (PostgreSQL queue + LISTEN/NOTIFY, schema from the packaged
   `fhir4ds/dqm/sql/__init__.py` template) and `fhir4ds/dqm/mongo_materialization.py`
   (Mongo change stream → queue collection) claim patients, evaluate each
   enabled measure via `MeasureEvaluator` with `patient_scope="target_table"`,
   and persist per-patient results, MeasureReports and audit docs.
8. `fhir4ds/dqm/reactive.py` offers a simpler in-process incremental path for
   adapters exposing `supports_incremental()` / `get_changed_patients(since)`.

## Dependencies

- Internal: `fhir4ds/cql/__init__.py` (translator, parser, loader, DuckDB UDFs — always
  imported lazily so dqm stays importable without the cql extra),
  `fhir4ds/sources/__init__.py` (FileSystemSource, HapiPostgresSchema/Source,
  MongoFhirServerSchema/Source, quote helpers), `fhir4ds/cli/dqm.py` (CLI
  consumer of batch and both materialization modules),
  `fhir4ds/operations/capabilities/measure.py`, `fhir4ds/mcp/server.py`.
- External, required at import: pandas/numpy only for `evaluator.py` (raises
  ImportError naming the `[measures]` extra) and reactive.py (lazy);
  `fhir4ds/dqm/__init__.py` eagerly imports only pandas-free modules.
- External, lazy/optional: duckdb, psycopg (HAPI worker, via `require_psycopg`),
  pymongo (Mongo worker, via `require_pymongo`), yaml, bson, urllib.

## Resources

- Files read: measure JSON, CQL `.cql` libraries, ValueSet JSON, JSON/YAML run
  and materialization configs; packaged SQL template
  `fhir4ds/dqm/sql/hapi_postgres_materialization.sql` via importlib.resources.
- Files written: batch output directory (`run.json`, per-measure results,
  summaries, definitions, MeasureReports, individual reports).
- PostgreSQL tables: `fhir4ds_patient_change_queue`, `fhir4ds_measure_config`,
  `fhir4ds_measure_run`, `fhir4ds_measure_result`, `fhir4ds_measure_report`,
  `fhir4ds_measure_audit`; LISTEN/NOTIFY channel `NOTIFICATION_CHANNEL`.
- Mongo collections: queue, measure_config, runs, results, reports, audits
  (`MongoMaterializationCollections`), plus the source FHIR store collection
  for published MeasureReports.

## Invariants and traps

- Patient-based Boolean criteria map null to false at the translator's population-membership
  projection. Internal CQL definitions and full-audit pre-compute values remain nullable.
  The DQM evaluator specifies the membership aliases explicitly so Boolean stratifiers and
  Measure-authored supporting evidence retain nullable values in every audit mode. See
  [ADR 0010](../adr/0010-nullable-scalar-boolean-definition-ctes.md).

- Eager imports in `fhir4ds/dqm/__init__.py` must stay pandas-free or the
  Pyodide browser import path breaks (fhir4ds/dqm/__init__.py:36-38);
  `_LAZY_EXPORTS` and `__all__` must stay in sync (fhir4ds/dqm/__init__.py:39-45).
- Unknown population codes are a fatal `MeasureParseError`, deliberately
  warn-and-drop was removed (QA-D04-001) (fhir4ds/dqm/parser.py:162-168);
  missing CQL expressions are still warning-and-drop (fhir4ds/dqm/parser.py:171-176).
- `_population_masks` is the single authority for population attribution; hand
  re-derivation silently dropped `measure_population` and published a
  placeholder exception count (fhir4ds/dqm/evaluator.py:553-563). Counts and
  filters must both use `_audit_cell_is_true` (fhir4ds/dqm/evaluator.py:1890-1904).
- Empty denominator yields `performance_rate=None`, never 0.0
  (fhir4ds/dqm/evaluator.py:583-588). Group population counts fail loud on a
  missing key, but stratum counts default missing to 0 — asymmetry is intended
  (fhir4ds/dqm/evaluator.py:1036-1041, fhir4ds/dqm/evaluator.py:1385).
- Compiled SQL is never PREPAREd: prepared statements bake stale statistics and
  drop resource types or NUL-corrupt long patient ids (QA-D09-001)
  (fhir4ds/dqm/evaluator.py:1701-1714). Every execution sets
  max_expression_depth=10000 on the shared connection and does not restore it
  (fhir4ds/dqm/evaluator.py:1681).
- Null/absent cells need `_cell_is_absent` (null TEST, not identity): missing
  cells arrive as NaN under pandas 3 / duckdb 2.0
  (fhir4ds/dqm/evaluator.py:2009-2014). Boolean strings must be decoded by
  `_audit_cell_is_true`; `bool('false')` counted non-members pre-v0.0.30
  (fhir4ds/dqm/evaluator.py:2031-2036).
- `MeasureResult.measure_url` is the Measure canonical, not the Library
  canonical (QA-D09-003); new fields must be added to `per_patient` or
  per-patient copies silently lose them (REV-010)
  (fhir4ds/dqm/models.py:21-39). A different unrelated class also named
  `MeasureResult` exists in `fhir4ds/operations/capabilities/measure.py`.
- `FileArtifactResolver` is stateful and not thread-safe: resolving a library
  mutates the default include paths, and caches are unbounded
  (fhir4ds/dqm/artifacts.py:270). `resolve_valuesets_for_cql` silently returns
  `[]` when valueset_paths is unset (fhir4ds/dqm/artifacts.py:215-223).
- HAPI resolution maps HTTP 404 to FileNotFoundError and bakes in the MADiE
  canonical fallback `https://madie.cms.gov/Library/{ref}`
  (fhir4ds/dqm/artifacts.py:572, 827). Fingerprint semantics differ between
  resolvers (files-on-disk vs cached-so-far) (fhir4ds/dqm/artifacts.py:244-263).
- Narrative wordings are contractual (Iteration-14); unknown population codes
  degrade to a generic "Evidence:" header (fhir4ds/dqm/narrative.py:61).
  FALSE comparisons carry no evidence — only FALSE `exists()` has the
  "absent" sentinel (QA-20-005) (fhir4ds/dqm/narrative.py:92-95).
- ReactiveEvaluator is patient-level only: partial re-evaluation of
  population-dependent measures is silently wrong, and there is no merge API
  for the returned delta (fhir4ds/dqm/reactive.py:36-43, 31-32).
- Both materialization modules mark ALL claimed patients failed with one
  shared error string when a batch fails
  (fhir4ds/dqm/hapi_materialization.py:540-541,
  fhir4ds/dqm/mongo_materialization.py:520-528). Claiming bumps `attempts`
  even on success in HAPI (fhir4ds/dqm/hapi_materialization.py:636-642), while
  the Mongo `mark_patient_failed` backoff reads attempts before the set and
  never increments it (fhir4ds/dqm/mongo_materialization.py:1031).
- The duplicate-name hazard between the two workers is deliberate: `ClaimedPatient`,
  `QueueProcessResult`, `mark_patient_failed`, `persist_patient_measure_result`,
  `_compact_row`, `_jsonable`, `_expand_env_refs` etc. exist as independent
  same-named twins in each file and are not interchangeable
  (fhir4ds/dqm/hapi_materialization.py:114-122).
- `materialization_database` defaults to the SOURCE schema database: FHIR4DS
  collections land next to clinical data unless overridden
  (fhir4ds/dqm/mongo_materialization.py:123-124). Report publishing happens
  before persistence, so a publish can succeed without the result row recording
  it (fhir4ds/dqm/mongo_materialization.py:1333-1335).
- Config parsing has silent coercions: `bool("false")` is True for
  `filter_to_ip`/`continue_on_error` (fhir4ds/dqm/config.py:164-167);
  one-sided `period.start`/`period.end` is dropped without error in both
  workers (fhir4ds/dqm/config.py:147-148,
  fhir4ds/dqm/mongo_materialization.py:275-280,
  fhir4ds/dqm/hapi_materialization.py:329-334); cloud paths skip validation
  (fhir4ds/dqm/batch.py:66-73).
- `_is_cloud_path` is duplicated between `fhir4ds/dqm/batch.py` and
  `fhir4ds/dqm/config.py` (fhir4ds/dqm/config.py:346) — adding a scheme in one
  creates inconsistent handling.
- One output column per DECLARED population (`MeasureEvaluator._population_columns`: `measure_observation`, then `measure_observation__2`, ...); every reader of a population's column zips it with `group.populations`. A code declared twice in a group (CMS1017, CMS871) is evaluated, counted and published twice, and a stratum summary keys the repeats `<code>#2` (`_population_summary_key`).

## Open questions

- Whether `CompiledGroup`/`ReactiveEvaluator` have non-test external callers
  (raised by fhir4ds/dqm/__init__.py notes).
- Whether `_extract_population_code`/`_population_codes` in
  `fhir4ds/dqm/parser.py` are relied upon as effective API, and what
  downstream consumers expect from a default `measure_id` of "unknown"
  (fhir4ds/dqm/parser.py:70).
- Whether `_valueset_refs_for_cql`, `_valueset_resources_from_json`,
  `_path_from_file_source_id`, `_file_hash` (fhir4ds/dqm/artifacts.py) are
  dead code or used outside the `fhir4ds/` tree.
- What shape the untyped `code` dict on `SupportingEvidenceDef` should be
  (FHIR Coding?) and whether stratifiers are consumed downstream of the
  parser (fhir4ds/dqm/types.py:37).
- Whether anything outside the package depends on `__version__` matching a
  release pipeline (fhir4ds/dqm/__init__.py notes).
- What timezone convention `get_changed_patients` expects (naive UTC vs
  local) — defined in the adapter, not `fhir4ds/dqm/reactive.py`.
- Whether change streams with `updateLookup` guarantee full documents for
  delete events, and whether anything else increments the Mongo queue
  `attempts` field (fhir4ds/dqm/mongo_materialization.py:1655-1656, 1031).
- Whether callers rely on `persist_patient_measure_result` deactivating report
  rows when the new result has no MeasureReport JSON
  (fhir4ds/dqm/hapi_materialization.py notes, lines 1001-1500 chunk).

