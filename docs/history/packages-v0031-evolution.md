# v0.0.31 evolution — packages (R3) fix record (2026-12-28)

Scope: QA-D05, D06, D08, D11, D12, D13 and REV-B findings in `claims`, `workload`,
`enrichment`, `profile`, `testgen`, `dbt`, `serve`, `cql/terminology`, `cql/loader`,
`sources/filesystem.py`, `cli/workload.py`, `viewdef/runner.py`, `viewdef/ips_summary.py`.
Issue-by-issue status: `fhir4ds-private/docs/prompts/.ai_loop/engineer_status_r3_packages.json`.

## Behaviour changes

- **Loader replace is atomic** (`load_resources`): DELETE and INSERT run in one transaction;
  a caller that already opened a transaction keeps ownership (detected with
  `current_transaction_id()`, because a failed probing `BEGIN` aborts the open one).
- **Bundle.type** is validated on every ingestion mode (row path, NDJSON strict and
  non-strict); a null member of `Bundle.entry` is a `TypeError` naming its index.
- **`load_directory`**: extensions are normalised (with or without dot, any case),
  `.jsonl` is read as line-delimited, unsupported suffixes are counted in one INFO line,
  an unreadable selected file is "Cannot read file", not "non-FHIR".
- **Reference grammar**: the patient id segment is the R4 id grammar in the loader and
  in `FileSystemSource` (the adapter used `[^/]+`, which matched a line feed).
- **claims CLI**: invalid input exits 2 (was 1); a PreflightError keeps the engine's cause
  and class (Postgres reads stay redacted); `billablePeriod` end-without-start is a HIGH
  finding; one rule id `claims.period-reversed`; a quoted location cannot smuggle a quote.
- **Publication rollback** (enrichment and claims): every restore is attempted; on a
  failed restore the staging directory / lock directory with the backups is kept and named
  on stderr; the original error is re-raised.
- **enrichment**: `measure.py` renamed to `precision.py` (a submodule import rebinds the
  package attribute `measure`); `open_terminology_engine` raises `ValueError` naming the
  path (missing file, not a DuckDB file); the "not a terminology database" diagnosis
  branches on `duckdb.CatalogException`; exit 2 for these inputs.
- **terminology adapters**: an incomplete `$expand` (valueset-toocostly, `total` above
  `contains`, in-process depth cap or count limit) is logged WARNING and counted
  (`truncated_expansion_count`, `last_expansion_truncated`); the in-process intensional
  expansion is sliced to the count like the FHIR handler; a refused search text (blank,
  over-long, lone surrogate; HTTP 400/422) raises `TerminologyCapabilityError` and never
  counts toward the breaker on either transport; only a finite positive timeout is
  accepted; a non-database path (missing, directory, other format) is
  `TerminologyDatabaseUnavailable`; a blank `FHIR4DS_TERMINOLOGY_DB` reads as unset;
  malformed intensional items are skipped, not coerced.
- **workload**: `contract_from_dict` raises `ValueError` for a non-object; the CLI names
  the contract file for every problem and no longer prints a bare `KeyError`; a missing
  ValueSet file and a malformed ValueSet file name the file; an expected-requirements
  document without a `requirements` list is a `ValueError`; `table_exists` validates the
  relation name; `extract_workload` refuses an invalid `workload_id`; `LibraryNotFound`.
- **testgen**: a missing `--data` path exits 2; unreadable seeds are reported on stderr;
  the exclusion template is validated with the file named.
- **profile**: input tables are matched by three-part name over every catalog.
- **dbt**: `DbtProjectError` only; the staging-prefix guard compares with the current schema.
- **serve**: conditional update with a mismatched body id → 400; `NaN`/`Infinity` → 400;
  huge `_offset` → 400; non-ASCII-digit version id → 400/412; DELETE of a deleted
  resource → 204 with no new version; `Last-Modified` on resource responses; `HEAD` on
  resources and `/health`; rehydration restores one `_seq` once per part.
- **viewdef runner**: dollar-quoted strings and `""` inside quoted identifiers are
  handled by `sql_without_literals`; `reads_relation` accepts an unquoted schema at
  offset 0 and ignores `AS <alias>`.
- **IPS $summary**: `IPSSummary.dangling_references` lists references the document does
  not carry (beyond three hops, or to a missing target) with a WARNING; a period bound
  beyond the derived other bound is an error instead of a one-day window.

## Tests added

`cql/tests/unit/loader/test_qa_v0031_d06_loader_atomicity.py`,
`cql/tests/unit/terminology/test_qa_v0031_d12_parity.py`,
`claims/tests/test_qa_v0031_claims_engineer.py`,
`enrichment/tests/test_qa_v0031_enrichment.py`,
`testgen/tests/test_qa_v0031_testgen_inputs.py`,
`workload/tests/test_qa_v0031_workload_errors.py`,
`profile/tests/test_qa_v0031_input_catalogs.py`,
`serve/tests/test_qa_v0031_http_spec.py`,
`viewdef/tests/ips/test_ips_summary_dangling.py`, plus cases in
`viewdef/tests/runner/test_runner_dependencies.py`, `dbt/tests/test_dbt_plugin.py`,
`dbt/tests/test_dbt_project.py`.

Existing tests that pinned exit 1 for invalid input now expect 2 (claims and enrichment
CLI: 11 assertions).

## Not fixed here (see the handoff)

QA-D06-002, D12-005, D12-009 (environment), D13-007, D13-008, D11-004..007, D11-011
(docs outside this area), REV-B-008/012/013/014, QA-D08-008 (translator), and the IPS
`ips_conformance` view (composer.json), which should also report dangling references.
