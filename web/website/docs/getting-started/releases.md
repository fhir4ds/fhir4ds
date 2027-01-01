---
id: releases
title: What's New
description: "Release notes for every FHIR4DS version: highlights, breaking changes, new capabilities and conformance results, newest first."
---

# What's New

This page summarizes the major changes in each release of FHIR4DS. Every
entry follows the same format: **highlights**, **breaking changes** (always
listed, even when there are none), topic sections, **conformance** (where
recorded), **known issues**, and **upgrade** notes.

## Version 0.0.33
*January 2027*

Version 0.0.33 is the **CQL conformance and correctness** release. The official
CQL test corpus is pinned to the newest upstream commit and every one of its
2,591 cells passes on both supported DuckDB versions. Getting there changed how
the engine handles units, time zones and list membership, and a full
quality sweep across the whole package fixed wrong answers in patient matching
and resource deduplication, a crash and a security hole. The page lists what
changed for a user; the dated record of each fix is in `docs/history/`.

### Highlights

- **CQL conformance: 2,591 of 2,591 cells.** The official cql-tests corpus grew
  by 361 cells across five refreshes of the pinned corpus. Each gap they exposed is fixed at the
  root in both the native engine and the Python engine: mixed-unit `mod` and
  `div` (operands in the divisor's unit), `Power`, `expand`, `Size` and `Width`
  at the numeric limits, fractional seconds, and date/time membership across
  precisions. A native engine and a Python engine now answer the same on every
  one of those cells.
- **Units have dimensions.** Quantity arithmetic and comparison in both engines
  resolve a UCUM unit to its dimension and an exact factor. `1 'g' / 1 'ng'` is
  now `1000000000 '1'`; `10 'mm' ~ 2 'cm'` is now `false`; `1 'g' + 1 'ng'` now
  adds. Units such as `g/L`, `mg/L`, `kcal` and `degC` resolve in the native
  engine, and the UCUM year (365.25 days) is used everywhere.
- **One time-zone rule.** DateTime values with different offsets are normalised
  to the evaluation request's offset when compared at hours or finer. Before,
  `includes` and `included in` could disagree on the same connection.
- **Membership in a literal list is fast.** `x in {'a', 'b', …}` inside a
  retrieve is lowered to `IN`. A query that took 26 minutes over 2,000 rows and
  1,000 values now takes 0.01 seconds.
- **Patient matching no longer merges twins on a weak name match.** Two people
  with the same birth date and address but different given names (distinct
  initials, unrelated short names, mixed-script look-alikes, or "Babyboy" versus
  "Babygirl") are a contradiction, not a match; a known nickname of the other
  name (Leo/Leon, Eve/Evelyn) still links. Precision on the official corpus
  stays 1.0; recall is 0.9373 against 0.9394 before, because placeholder-name
  twins such as "Babyboy"/"Babygirl" are now refused.
- **Resource deduplication keys resources on what they are.** A Quantity is
  compared at full precision with its comparator, a CodeableConcept on its
  (system, code) set, and a survivor id on (resource type, id). An imprecise
  date no longer bridges two precise dates that contradict each other.
- **A safer `fhir4ds dev`.** Every path a route reads, writes or deletes is
  contained inside the workspace roots, writes land atomically, mutating requests are checked for a loopback `Host` and a
  same-origin `Origin`, and value-set files are written atomically.
- **A correct FHIR HTTP surface.** `identifier=a,b` is OR'ed as the
  specification requires, so a conditional create no longer duplicates a
  resource that already matches; `Accept` and `_format` are honoured with a
  proper 406 for XML; `405` carries `Allow`, `401` carries `WWW-Authenticate`.
- **Terminology expansions say when they are incomplete.** The in-process
  adapter reports a truncated expansion the same way the HTTP adapter does.

### Breaking changes

- Quantity results change where the old answer was wrong: equivalence between
  units is now computed in the less granular unit, and arithmetic between
  convertible units of the same dimension now succeeds instead of returning
  `null`.
- `2L ^ -1L` is `0.5` (a Decimal) instead of `1`.
- `expand` over more than 10,000 points raises a typed error instead of
  building the list.
- `as` binds tighter than the arithmetic operators, per the CQL 1.5 grammar:
  `1 + 2 as Integer` is `1 + (2 as Integer)`, where it used to parse as
  `(1 + 2) as Integer`. Write parentheses to cast a whole sum.
- `fhir4ds dev` answers `403` to a request whose `Host` is not loopback or
  whose `Origin` is foreign; a scripted client must send a loopback `Host`.
- In the DQM conformance runner (`conformance/scripts/run_dqm.py`),
  `--measurement-period-start/--end` is accepted only with `--bind-check`; on
  the scored path it is refused with exit `2`.
- `fhir4ds verify --timeout-seconds` (never enforced) is removed;
  `fhir4ds --version` is added.
- FHIRHelpers 4.4 builds its `ToQuantity` result as a `System.Quantity { … }`
  instance. The translator now lowers that namespaced instance like `Quantity`,
  so a quantity it produces compares instead of answering `null`.
- A CQL parse error, a bad path or a bad dataset argument exits `2` with a
  message naming the input; an engine failure during the run exits `1`. The
  JSON envelope on stdout is unchanged.
- `--data <directory>` contributes the directory's `.ndjson` files; its
  `.json` files are read only when it holds no `.ndjson`. Explicitly named
  files of different kinds (Bundle, resource, NDJSON) in one `--data` are
  refused.
- `expand` over a list answers `null`, not an empty list, when one of its
  intervals has no expansion inside the DateTime range.
- `expand` without `per` steps by one unit of the coarsest precision written
  on the bounds (CQL 1.5 §9.10): a `Time` interval no longer always steps by
  an hour.
- `X is T as U` is a parse error (CQL 1.5 grammar); the second `as` arm is
  gone.
- The FHIR server parses a JSON body once, from the raw bytes: a repeated key
  is a `400 structure` naming the key (it was last-wins), and the encoding is
  detected from the BOM or the first four bytes per RFC 8259 §8.1. An `Accept`
  weight that is not a qvalue weighs nothing, so it can no longer outrank a
  valid range.
- `FileSystemSource` sniffs an NDJSON file once at `register()` and freezes
  the column spec; a file added later is read under that spec, so register
  again when a file gains a key the spec does not know. Registration of a
  210 MB file drops from 3.2 s to 1.1 s and its queries from 1.27 s to 0.17 s.
- `fhir4ds dev` replaces a line of an NDJSON dataset without truncating the
  lines after it (it did).
- The FHIR server's OpenAPI document no longer lists a framework-decoded
  request body on the thirteen body-taking routes; it never described a
  schema. The CapabilityStatement is unchanged.
- Every dedup survivor id changes: it is now computed from the resource
  type and the id together, so `Patient/1` and `Observation/1` no longer
  share one id. A `dedup_linkage` table written by 0.0.32 or earlier cannot
  be reused: rerun dedup from the source resources after clearing that
  table (`fhir4ds.dedup.linkage.delete_linkage(conn)`), or drop it. The run
  refuses with `LegacyLinkageError` until you do.
- The MCP server reports every tool failure as a JSON envelope
  `{"schema": …, "ok": false, "diagnostics": […]}` instead of raising, and
  rejects unknown argument keys; `libraries: []`, a `load_dataset` with no
  dataset and an unknown optional key are errors, not silent successes.

### Conformance

ViewDefinition 144/144, FHIRPath R4 1038/1038, CQL 2,591/2,591, DQM QI-Core
47/47, US-Core 74/74, OMOP 39/39, IPS Patient Summary 48/48: **3,981 of 3,981**,
on DuckDB 1.5.6 and 2.0.1.

### Known issues

- `x in {…}` with a very large *non-literal* list (a parameter or a column)
  still evaluates per element.
- `start of Interval[null, 5] + 1` raises; it needs interval arithmetic on
  uncertainty and is tracked as a feature.
- Mixed `--data` kinds in one `fhir4ds cql evaluate` are refused.
- Patient matching's calibrated weights for same-first-letter names predate
  the name-variant veto; the veto covers the known false-merge shapes.
- Adding two quantities written in different affine temperature units
  (`'Cel'` with `K` or `degF'`) answers `null` on the Python engine and raw
  magnitudes on the native engine; write both in one unit.

### Upgrade

```bash
pip install --upgrade fhir4ds-v2==0.0.33
```

## Version 0.0.32
*December 2026*

Version 0.0.32 is a corrective release. **Do not use 0.0.31: it has been
yanked.** The 0.0.31 wheel on PyPI was built from a stale tree, before the last
fixes were committed. 0.0.32 is the intended release of that code, with the
version number changed and nothing else.

### Highlights

- **Same content as 0.0.31.** Everything in the 0.0.31 notes below applies to
  0.0.32.
- **Fallible scalars on DuckDB 2.x.** An error raised inside a CQL or FHIRPath
  scalar function now surfaces as that error. In the stale 0.0.31 wheel it
  became an `INTERNAL error`, which also invalidated the database connection.
- **DuckDB 2.0.1 fixes.** PIQI queries use the lambda syntax DuckDB 2.x
  requires; an Arrow bulk load rolls back after a failed insert; a unit that is
  only digits is refused.

### Breaking changes

None beyond those of 0.0.31.

### Conformance

The release gate is the 0.0.31 result, run on this same source: 3,616 of 3,616.

### Known issues

Those of 0.0.31.

### Upgrade

```bash
pip install --upgrade fhir4ds-v2==0.0.32
```

## Version 0.0.31
*December 2026*

Version 0.0.31 is the **supported-DuckDB-versions** release, with six new
tools around the engine and a set of CQL translator fixes. fhir4ds supports the
latest patch of each DuckDB minor series it builds for and says so loudly when
it meets any other version. Around the engine it adds claims-to-FHIR
conversion, coverage-guided clinical test generation, a workload contract with
workload-aware quality reporting, terminology enrichment, a workload profiler,
a dbt pilot and five reference tutorials.

### Highlights

- **Two supported DuckDB versions: 1.5.6 and 2.0.1.** The 1.5.5 and 2.0.0 native
  engines are no longer shipped, so the wheel is smaller. Patches are compatible
  within a minor series; move with one command: `pip install --upgrade duckdb`.
- **An unsupported DuckDB version is an explicit error.** It used to fall back
  silently to the much slower Python engine. `register()` now raises
  `RuntimeError` naming the supported versions.
- **An explicit override.** `FHIR4DS_ALLOW_PYTHON_FALLBACK=1` runs on the Python
  engine anyway, with a warning on every registration that the override is
  active and the engine is slower.
- **Quality findings reports.** Measure-independent PIQI quality findings can be
  reported.
- **Claims-to-FHIR mapping and ingestion.** `fhir4ds claims preflight`, `convert`
  and `status` take a tabular claims feed (CSV, Parquet, DuckDB or Postgres
  tables, or any `TableProvider`) through a JSON or YAML mapping to FHIR R4
  `ExplanationOfBenefit`, `Patient`, `Coverage`, `Organization` and
  `Practitioner` resources, targeting the CARIN Blue Button profiles. `convert`
  always writes NDJSON first and loads with `--load --db`; each delivery keeps
  its claim versions and a `claims_active_state` table for latest-version review. The CARIN BB profile canonicals and the contract-column to
  code-system table ship as packaged data (`fhir4ds/claims/resources/cbb_registry.json`)
  that a mapping can override.
- **Coverage-guided clinical test generation.** `fhir4ds testgen coverage`
  reports which decisions of a CQL measure the authored test cases exercise,
  `generate` proposes small deterministic fixture edits for the unexercised ones,
  and `replay` re-applies the recorded edits and re-checks the result. The
  engine's result on a generated fixture is recorded as observed; every
  candidate is `needs_review` and nothing is written to `tests.json` without a
  person.
- **Workload-aware data-quality reporting.** `fhir4ds workload extract` derives a
  versioned workload contract from a CQL library and its includes, `assess`
  answers it on a snapshot table, `baseline` and `replay` record and re-check
  per-patient population flags, and `candidates` proposes values for missing
  required fields. A quality findings report given `--workload` adds a
  `workloads` projection to each finding and a `workload_coverage` table.
- **Terminology enrichment.** `fhir4ds enrich run` validates the codings of FHIR
  resources through medterm4ds and, only where the mapping relationship allows
  it, appends a normalized coding with provenance; the source coding is never
  modified and anything not automatic becomes a reviewable finding. `enrich
  compare` reports two runs, `enrich measure` scores a run against expectations,
  and `fhir4ds claims convert --enrich` runs the same step inside a claims
  conversion. A catalogue entry can name further matching strategies (`search`,
  `umls_hierarchy`) beyond the identifier path.
- **Workload profiler.** `fhir4ds profile run` records one evaluation of a CQL
  library on a dataset (stage timings, operator shares, which CQL definition
  each CTE belongs to, and what ran on which engine) as a versioned JSON
  profile; `profile compare` checks two profiles for equal results before
  comparing cost, and `profile report` renders Markdown and HTML. The profiler
  executes the statement as the translator wrote it and changes nothing in it.
- **dbt pilot (opt-in).** `pip install 'fhir4ds-v2[dbt]'` and `fhir4ds dbt init
  --manifest <composition>/manifest.json --out <dir>` render a composition
  manifest as a dbt project for DuckDB with the SQL exactly as fhir4ds
  generates it. It is a feasibility pilot, not a supported adapter.
- **Faster row writes on DuckDB 2.x.** A bulk insert of three or more rows goes
  through DuckDB 2.x's native appender instead of one prepared statement per
  row; smaller writes and DuckDB 1.x are unchanged.
- **Reference workflows.** `examples/reference-workflows/` in the
  repository holds six workflows that call only the public CLI and Python API:
  reference datasets and one repeatable runner, data ingestion and patient
  identity, quality assessment and terminology, clinical authoring and
  verification, analytical delivery (direct views against the dbt route) and
  the tutorials. Nothing in the directory ships in the wheel.
- **The runner and its data.** `python run_reference_workflows.py --tier
  tutorial --out <dir>` (from `examples/reference-workflows`) runs ingest,
  identity, quality, measures, workload and enrichment stages against the
  manifest in `datasets/manifest.json`. The tutorial tier (3 Synthea v4
  patients) is committed under `fixtures/`; its variants (corrupted, repaired,
  deliveries, enrichment policies) are committed as deltas, and the 100- and
  1,000-patient tiers are generated into `FHIR4DS_REFERENCE_DATA`.
- **Five tutorials.** `docs/notebooks/reference/` holds `claims-to-fhir`,
  `clinical-test-generation`, `data-quality-workloads`,
  `terminology-enrichment` and `reference-aco`; each carries an assertion per
  section against a value stated independently of the engine. They run on
  both supported DuckDB lines and are executed in CI on each. They need a
  clone and the two eCQM submodules; `claims-to-fhir` also reads
  `examples/reference-workflows/`. The enrichment tutorial's install cell adds
  the `terminology` extra and its last section runs the real `enrich run`
  against a synthetic database.
- **A walkthrough on the website.** The site's "Claims-to-Measure Walkthrough"
  page takes the five in order, with what each needs installed and what it
  does not show, and links each notebook.

### Breaking changes

- **DuckDB 1.5.5 and 2.0.0 are no longer supported.** The package requirement is
  now `duckdb>=1.5.6,<2` on Python 3.10 and `duckdb>=2.0.1,<2.0.2` on Python
  3.11+. The `[duckdb1]` extra pins `duckdb>=1.5.6,<2`; the `[duckdb2]` extra
  pins `>=2.0.1,<2.0.2` on Python 3.11+ and adds nothing on 3.10. An
  install pinned to 1.5.5 or 2.0.0 no longer resolves.
- **A DuckDB version without a bundled engine raises at `register()`** instead
  of silently running on Python.
- **The `terminology` and `ner` extras now install on Python 3.11+, with one
  rule: install every extra you want in a single `pip install`.** They require
  `medterm4ds>=0.0.18,<0.0.19`; medterm4ds 0.0.18 allows DuckDB 2.0.1, so
  `pip install "fhir4ds-v2[terminology]"` resolves on both supported Python
  lines. On Python below 3.12 the `ner` extra also pins `pyarrow<26`, because
  medterm4ds's extraction stack needs NumPy 1 while pyarrow 26 needs NumPy 2.
  A later, separate `pip install` of `[measures]`, `[hapi]`, `[mongo]` or
  plain pandas can pull a NumPy 2 package and break the NER runtime; one
  command lets the resolver keep the set consistent.
- **CQL evaluates in UTC unless told otherwise.** `Now()`, `Today()`,
  `TimeOfDay()` and a DateTime literal without an offset used to follow the
  host's `TZ`; the DQM QI-Core gate read 47/47 in UTC and 44/47 in
  `America/Chicago`. The default evaluation request is now UTC on every host.
  To evaluate in another zone call `fhir4ds.set_evaluation_request(connection,
  offset_minutes=...)` before building the translator, or pass
  `offset_minutes=` (a fixed aware `timestamp=` also works); on the Python
  engine it must be set per connection for the evaluation.
- **An enrichment batch whose release verification is `manifest_mismatch` is
  refused before anything is written.** The state travels with the answer, the
  run record and the ConceptMap (`terminology-release-verification` extension
  next to `version`). To apply such a batch where policy requires it, pass
  `refused_verifications=()` to `apply_enrichment` or `enrich_resources`; the
  default refuses `manifest_mismatch` and nothing else.
- **`outcome_agreement` counts distinct gold keys.** In `enrich measure` it is
  now the share of distinct expectation keys (system, code, version) whose
  expected outcome was returned by at least one occurrence; the per-occurrence
  ratio is reported separately as `outcome_agreement_occurrences`.
- **A missing required field is reported as a candidate, not a finding with a
  replacement.** In the workload tool an absent required field is OBSERVED per
  record and requirement, a value derived from the requirement's expected value
  is a CANDIDATE (`basis: added_value`, labelled proposed), and only a replay
  that moves the population flags records CONFIRMED; the three are never
  summed. `fhir4ds workload replay` accepts a new edit op, `add_field`, which
  adds one absent field, validates the value against its FHIR type and never
  creates a parent.
- **Named-code equivalence folds the code system on both sides.** A `~`, `~in`
  or `!~` comparison on a Code now compares the system case-insensitively with
  whitespace collapsed, for the record's system and for every declared
  spelling of the literal (URL, OID, SNOMED module URL). An assessment that
  read no match for a system URL whose letter case differed, which every
  `terminology.hl7.org/CodeSystem/...` URL has, now reads a match.
- **Enrichment no longer emits a `terminology.version-mismatch` finding.**
  The finding rested on an engine comparison that medterm4ds 0.0.18 removed:
  it set a declared code-system version against the terminology release id,
  two different kinds of identifier, so it fired on nearly every coding that
  declared a version. The declared version is still carried on each answer;
  a findings file simply no longer contains that rule.
- **Enrichment appends one coding per target per CodeableConcept.** Two source
  codings in one concept that resolve to the same target no longer add it
  twice.

### Fixes you may notice

- Precision-qualified interval inclusion (`includes [precision]`) compares the
  effective bounds on both sides, so an interval with an open bound includes
  itself.
- The Python and native engines agree on precision-qualified containment:
  timezone offsets are honoured, a Quantity bound includes itself, and Integer
  and Decimal bounds compare numerically.
- CQL translator fixes: list-source,
  alias and overload defects; a navigation or query argument that must stay
  inside the patient now does; `IndexOf` over an authored retrieve query is
  correlated to the patient; a fluent overload of a navigation resolves by the
  receiver's resource type. The in-process `fhirpath(NULL)` receiver family is
  correlated per patient  and pinned by regression tests.
- A library-level named code or parameter referenced inside the body of a
  fluent function is the literal, not the caller's query alias of the same
  name; the alias used to hide it and the comparison silently used the aliased
  row.
- Interval operators (`start of`, `end of`, `before`, `same as`, `meets`,
  `overlaps`, `included in` and their mirrors) follow the reference engine on
  the Python and native engines: an open low bound starts at the successor of
  its value, a comparison reaches only the coarser operand's precision, and
  the logical operators are three-valued. DateTime bounds that carry
  a timezone offset compare as instants; a trailing `Z` is an offset.
- The SQL of a population definition prepares the definition metadata it needs
  itself; calling it without the preparation step no longer fails.
- A failure to load an included library raises a `TranslationError` that keeps
  the loader's exception as its cause, so the traceback names the frame that
  failed.
- CMS832 raises `TypeError: unhashable type: 'dict'` on the Python fallback
  engine no more: a JSON object that merely contains `value` and `unit`, and a
  Quantity whose `code` is an object, are handled as the native engine handles
  them.
- The DQM conformance CLI never prints `BASELINE OK` for a run in which a
  measure errored; the summary JSON reports `errored` and `errored_ids`
  separately from `failed`, which no longer counts errors (the old figure is
  kept for this release as `legacy_failed_errors`).
- `fhir4ds testgen` resolves an include named by its qualified identifier
  (`hl7.fhir.uv.cql.FHIRHelpers`) like the unqualified one, and reads no file
  in an include directory that the library does not name.
- `fhir4ds workload assess` gives the same answer on a connection where
  `fhir4ds.register()` registered the CQL macros as on plain DuckDB: its SQL
  qualifies `trim` and `lower` as `system.trim` and `system.lower`.
- The profiler reads the DuckDB version text through the shared
  `fhir4ds.duckdb_version.version_text()` helper, the one reader of that string.
- A claims conversion keeps the evidence of a re-delivered claim version and
  the integrity of a multi-table delivery: the loader refuses overlapping
  versions that omit tables and would discard previously supplied evidence.
- In the reference notebooks' data helper, a file placed beside a pinned
  dataset (the reference workflow's `variants/` trees) is no longer an error.

### Release engineering and CI

- The website deploys on every push to `main`, and a check reads the deployed
  page's version after the build.
- CI stability: every devserver API test binds a free port, the CQL tests no
  longer leak the native evaluation request into later tests, and the
  ViewDefinition runner's `jsonschema` import is declared.
- The scheduled conformance run initialises the US-Core content submodule, and
  a stale desktop/browser parity-ledger entry was removed.
- The external review of the reference workflows (ingestion and authoring) is closed.

### Release-candidate hardening

A thirteen-domain quality sweep of the release candidate was closed before
publishing. The user-visible results, all pinned by tests in the collected
set:

**Engine (FHIRPath and CQL, Python and native together)**

- `lowBoundary` and `highBoundary` on a Time render without the `T`
  (`10:30:59.999`; it was `T10:30:59.999`). An explicit-precision boundary
  returns a typed Date, DateTime or Time; several input items, a non-Integer
  precision or a Boolean input give an empty result.
- A root-less `ofType(X)[...]` is accepted.
- `~` on several items is order-independent (a perfect matching of the two
  lists, as CQL defines set equivalence); a Quantity `~` across units compares
  in exact Decimal; `now()` handles instants before 1970.
- The CQL evaluation-request setters (`cql_set_evaluation_offset` and
  friends) are volatile: a `SELECT … WHERE false` that the planner folds away
  no longer moves the request.
- The point-in-interval `during` compares written components; see the known
  issues.

**Loader and sources**

- `FHIRDataLoader.load_resources` replaces versions in one transaction. A
  caller that has already opened a transaction keeps ownership of it.
- `Bundle.type` is validated in every ingestion mode (an unknown type raises
  `ValueError`); a null `entry` member raises instead of being skipped.
- `load_directory` accepts extensions with or without a dot, reads `.jsonl`
  as NDJSON and logs unsupported suffixes.
- The id segment of a patient reference follows the R4 id grammar
  (`[A-Za-z0-9.-]{1,64}`) in the loader and in `FileSystemSource`.

**Python API**

- `fhir4ds.enrichment.measure` the **function** keeps its name; the module
  behind it is now `fhir4ds.enrichment.precision` (`measure.py` →
  `precision.py`, because a submodule of the same name shadowed the export).
  `from fhir4ds.enrichment.measure import …` no longer works.
- `fhir4ds.register_udfs(conn, use_cpp_extensions=False)` now really
  registers the Python UDFs only and loads no bundle (the flag used to be
  ignored on the CQL/FHIRPath fallback path). An extension already loaded on
  the connection stays active.
- `fhir4ds.register_fhirpath(con)` applies the DuckDB 2.x planner tuning
  (a no-op on 1.5.x).
- Terminology: a truncated expansion is logged and counted on both transports
  and still returns its codes; refused search text raises
  `TerminologyCapabilityError`; a path that is not a terminology database
  raises `TerminologyDatabaseUnavailable`; a blank `FHIR4DS_TERMINOLOGY_*`
  variable reads as unset.
- DQM: a continuous-variable measure is no longer gated on an undeclared
  initial population; `content_digests.json` and `all_measures_summary.json`
  record `engine` and `not_run`; `repeat_compare` refuses a not-run measure or
  two runs on different engines.
- IPS `$summary`: a period bound beyond the derived one is an error (it was
  silently narrowed to a day); `IPSSummary.dangling_references` lists, and a
  WARNING names, references the document does not carry.
- `fhir4ds.workload` exports `LibraryNotFound`; an invalid contract or
  expected file raises `ValueError` naming the file.
- `fhir4ds.dbt.build_dbt_project` raises only `DbtProjectError`; the
  staging-prefix guard compares with `current_schema()`.

**CLI exit codes**

- One table for every command: `0` success, `1` a failed run, findings or
  stale state, `2` invalid command-line or config input. `fhir4ds claims`
  (`preflight`, `convert`, `status`) and `fhir4ds enrich` now exit **2** on
  invalid input (they exited 1); an I/O failure while writing still exits 1.
  `fhir4ds workload` exits 2 for a contract or expected file that cannot be
  read (no traceback), and `fhir4ds testgen` exits 2 when `--data` is missing.

**Serve**

- A conditional update whose body `id` differs from the URL → `400`.
- `NaN`/`Infinity` in a body → `400`; `_offset` above 2^63−1 → `400`; a
  non-ASCII version id → `400` or `412`.
- `DELETE` of an already-deleted resource → `204` (a resource that never
  existed still answers `404`).
- `HEAD` on `/{type}/{id}` and on `/health`; `Last-Modified` on resource
  responses. Rehydration de-duplicates a version within a part.

**Packaging**

- The wheel carries only the committed extension bundles ([ADR
  0018](https://github.com/fhir4ds/fhir4ds/blob/dev/docs/adr/0018-the-wheel-carries-only-the-committed-extension-bundles.md)).
  `hatch_build.py` no longer reads a `DUCKDB_*_EXT` override and no longer
  discovers a build-tree binary.
- A dev or pre-release build of a supported release (`2.0.1-dev…`,
  `2.0.1rc1`) gets the explicit no-native-engine error instead of a failed
  `LOAD` and a warning; only the exact release of a slot matches.
- A new CI workflow (`.github/workflows/ci-duckdb2.yml`) runs the full
  testpath sweep on DuckDB 2.0.1. It had not run on GitHub when these notes
  were written.
- All four desktop bundles (cql and fhirpath, DuckDB 1.5.6 and 2.0.1) and the
  wasm bundles are rebuilt from the 0.0.31 sources.

### Conformance

- Official conformance, 3,616 of 3,616, counting each DQM measure as one entry
  (run 2026-12-29 UTC on the four rebuilt bundles, at `9a453b05117`):
- ViewDefinition v2: 144 of 144.
- FHIRPath R4: 1038 of 1038.
- Official CQL: 2226 of 2226 cells the engine owes.
- DQM QI-Core 2025: 47 of 47 measures, 11,762 cells.
- DQM US-Core 2025: 74 of 74 measures, 22,145 cells.
- OMOP CDM v5.5 mapping: 39 of 39.
- IPS Patient Summary: 48 of 48.
- Both DQM suites reproduce the release reference digests
  (`6c67fb5cc626f2bff8eeafe9569a8b2b` and `e6769ae4292ada8f2e250fb1c0255d4a`).
- The Python fallback engine (`FHIR4DS_ALLOW_PYTHON_FALLBACK=1`) reproduces
  the same two DQM digests.
- The full testpaths sweep (the sharded CI jobs `Sweep shard N of 10`) was green
  on `bfbf0987d5e`, merged to `dev` as `aa0059afa67` on 2026-12-28. One later
  commit changes files under `fhir4ds/operations/tests` only.
- The release-candidate hardening (`46a33076eac` to `fef76171ee7` on the
  release branch) is covered by its own tests and by the conformance run
  above; the full sharded sweep had not been rerun on those commits when
  these notes were written.

### Known issues

- The in-process terminology tests (they need a UMLS-built medterm4ds
  database) never run on CI; they are skipped there and pass only on a machine
  that has the database.
- CQL leaves the order of a query result without `sort by` undefined; results
  that look reordered between runs are not a changed answer.
- Nine entries in the desktop/browser parity ledger are registered and do
  not fail the parity gate (among them a browser-only `coalesce`
  macro, and CMS1017, whose lists come back in a different order). Each entry states why it is open, who owns it and when it expires;
  none is recorded as correct (see
  `fhir4ds/operations/tests/wasm_parity/known_gaps.json`).
- CMS1218 needs more time than the other Tier C measures on duckdb-wasm; the
  parity job gives it its own budget and reports a hard timeout as such.
- The reference notebooks pin `fhir4ds-v2==0.0.31` in their install cells
  (four with the `measures` extra, the enrichment tutorial with
  `measures,terminology`); change the pin in the cell to run them against
  another version.
- The reference workflows, and the two tutorials that read them, need a
  repository clone; they are not in the wheel.
- The dbt route and the direct views are compared only against each other;
  parity between them is not correctness, and incremental materialization is
  not supported by the generated project.
- **Point-in-interval `during` ignores the evaluation-request offset.** A
  point `during` an interval compares the written components of the point and
  of the interval bounds; a Z-bound interval against a request offset is not
  shifted. Pre-existing; a DQM corpus run is required before any fix.
- **`repeat()` grows without bound on string doubling.** `repeat` on an
  expression that doubles a string builds the whole list in memory. A
  long-lived process that evaluates user-supplied FHIRPath can be driven out
  of memory this way; keep such input behind a bound until this is fixed.
- **Four measures fall back to population-only audit.** In `--audit-mode
  full`, CMS2 and CMS871 (both DQM suites), CMS832 and CMS153 (US-Core) are
  scored population-only because their full-audit SQL does not bind; CMS117,
  CMS136 and CMS156 audit is skipped for SQL size and expression depth. The
  scores are unaffected. Three more (CMS0334, CMS144, CMS159) stopped
  falling back in this release.
- Integer primitives outside the FHIR 32-bit model, U+0000 in strings and
  exact-decimal native arithmetic remain open (low).

### Upgrade

- `pip install --upgrade duckdb` if you are on 1.5.5 (stay below 2.0 on
  Python 3.10) or 2.0.0.
- If you cannot move DuckDB yet, set `FHIR4DS_ALLOW_PYTHON_FALLBACK=1` and
  expect slower execution.
- If a measure's result depends on the day or hour at evaluation time and you
  relied on the host timezone, set the evaluation request explicitly with
  `fhir4ds.set_evaluation_request(connection, offset_minutes=...)`; otherwise
  it now evaluates in UTC.
- An `enrich measure` report that compared `outcome_agreement` across versions
  should read `outcome_agreement_occurrences` for the old meaning.
- To use terminology enrichment or NER, install in one command:
  `pip install "fhir4ds-v2[terminology]"` (add `ner` if you want it).
- A script that branches on the exit code of `fhir4ds claims` or `fhir4ds
  enrich`: invalid input is now `2`, not `1`.
- Code that imported `fhir4ds.enrichment.measure` as a module: import
  `fhir4ds.enrichment.precision` instead; `from fhir4ds.enrichment import
  measure` (the function) is unchanged.
- A build pipeline that set `DUCKDB_FHIRPATH_EXT` or `DUCKDB_CQL_EXT` for
  the wheel build: the override is ignored; commit the bundle at its slot
  path instead.

```bash
pip install --upgrade fhir4ds-v2==0.0.31
```

## Version 0.0.30
*December 2026*

Version 0.0.30 is the **IPS patient summary, CQL performance and durability**
release. It adds an International Patient Summary composer and its `$summary`
operation, a CMS BCDA claims connector, Bundle inputs for `run_sql`, and CQL
artifact distribution; it makes measure translation and native execution
substantially faster; and it closes the findings of a thirteen-domain quality
sweep of the engine.

### Highlights

- **IPS Patient Summary.** A library of 21 Views and 3 Queries builds an IPS
  document from a FHIR store, and `POST /Patient/{id}/$summary` returns it over
  the HTTP surface. Section grouping follows the IPS 2.0.1 profiles, a
  structural conformance report flags missing or empty required sections, and
  composing one patient's summary is about nine times faster at 2,000 patients.
- **CMS BCDA v3 connector.** `BCDASource` and `fhir4ds bcda` pull Medicare claims
  exports into DuckDB. Mounting a source never touches the network, an export
  lands atomically, and kept files are written with owner-only permissions.
- **`run_sql` accepts Bundles.** An exported `SQLQuery` or `ViewDefinition`
  Bundle runs directly, with dependency resolution and cycle detection.
- **CQL artifact distribution.** Resolve a package's dependency closure and its
  `include` graph, pin it content-addressed, and report terminology readiness.
- **Faster measures.** The QI-Core suite's total execution time is 44% lower
  than at v0.0.26 (79.0 s to 44.0 s); the largest measures generate up to 94%
  less SQL. Native CQL interval and terminology hot paths serve desktop
  connections directly.

### Breaking changes

- **`evaluate_measure(..., parameters=...)` rejects `True`/`False` for Integer
  and Decimal parameters** and now raises `TypeError`. A Boolean was accepted
  for an Integer parameter before; CQL makes that an explicit-only conversion.
  A `decimal.Decimal` is now accepted for a Decimal parameter (it was rejected
  before), and a non-dict `parameters` argument raises `TypeError` instead of
  being silently treated as empty.
- **NaN and `'false'` population cells no longer count as members.** A NaN in a
  Boolean population column read as `True`; so did the string `'false'`. Both
  are now not-true.
- **Reactive evaluation no longer reuses a prepared statement.** It executes
  the compiled SQL directly, so `prepared_count` now always reads `0`. This
  fixes a defect where a prepared plan reused across table changes dropped
  newly inserted resources and corrupted longer patient ids.
- **`register()` and `register_cql()` return the engine-status dict**
  (`{'fhirpath_cpp': ..., 'cql_cpp': ...}`). They returned `None` in 0.0.29.
- **`medterm4ds` is pinned to `>=0.0.17,<0.0.18`** for the `terminology` and
  `ner` extras; 0.0.16 was withdrawn. medterm4ds 0.0.17 still requires
  `duckdb<2.0.1`, so on Python 3.11+ installing either extra resolves DuckDB
  2.0.0 rather than 2.0.1. That is a supported slot.

### Fixes you may notice

- `POST /Patient/{id}/$summary` runs under the query timeout and answers `408`
  instead of holding the server lock without bound.
- `$bulk-publish` no longer advertises a resource type whose every resource was
  deleted, and that type's file answers `404`.
- A write-tier key can no longer write `Library` or `ViewDefinition` through a
  transaction bundle.
- A failed final or forced flush no longer reports clean while data is
  unpublished.
- BCDA downloads never leave claims files in the temporary directory, and
  credentials are stripped from redacted URLs.
- Quantity arithmetic in the native engine is exact at the CQL Decimal scale
  and rounds ties away from zero, matching the Python path. A sum that is not
  exactly representable as a double comes back as the nearest double.
- The native FHIRPath engine renders JSON decimals as clean fixed-point text,
  validates dates and timestamps as real calendar values, and no longer
  evaluates an `iif()` criterion eagerly.
- The Python fallback loads the complete R4 choice-type paths, so IPS views
  return the same medication and device data on both engines.

### Conformance

Official conformance **3,616/3,616** — ViewDefinition 144/144, FHIRPath
1,038/1,038, CQL 2,226/2,226, DQM QI-Core 2025 **47/47** measures, DQM US-Core
2025 **74/74** measures, OMOP **39/39**, IPS Patient Summary **48/48**. Every
DQM run used the shipped native extensions. Each measure's result content is
identical to the previous release for all 123 measures in both DQM suites.

The CQL row reads 2,226/2,226 where 0.0.29 read 2,039/2,043. The official
corpus was refreshed to 2,230 cells, and the four fixtures that disagreed with
the engine are now recorded in an upstream-pending ledger rather than counted
against either total. All eight native extension slots are stamped and verify.

### Known issues

- A definition referenced **directly** through a transitive include
  (`Main → Mid → Base`, written `Mid.Alias."Define"`) fails with a catalog
  error. Reference it through an intermediate define, which is the pattern the
  conformance corpora use.
- `GET /Patient/{id}/$summary` answers `405`; the IPS IG declares GET as well
  as POST.
- Calling `register()` on a read-only file database leaves the connection
  without its CQL macros, because the macros are created as persistent objects.
- An audit narrative for an `or` can cite evidence from the branch that was not
  taken.
- The IPS Views take the first of repeating elements (`Composition.event`,
  `Immunization.protocolApplied`, `ImmunizationRecommendation.recommendation`);
  further elements are not shown.
- The Auto-Coding demo writes no codings while the public terminology service
  grades every hybrid match as `possible`, which is below the demo's threshold.
  This is a change on the service side and affects 0.0.29 equally.

### Upgrade

```bash
pip install --upgrade fhir4ds-v2==0.0.30
```

Reload any browser app you already have open: a page loaded before an upgrade
keeps running the build it loaded with.

## Version 0.0.29
*December 2026*

Version 0.0.29 is the **OMOP library + analytics feed** release: the FHIR → OMOP
v5.5 mapping becomes a library of Views that extract and Queries that map, a
coding resolves to exactly one concept in a deterministic reduction, and
`$bulk-publish` serves a feed a scheduling client can actually consume.

### Highlights

- **The OMOP library stops being a mapping and becomes a library.** A View now
  reshapes a FHIR resource and nothing else: it names no vocabulary, carries no
  OMOP constant, and classifies no row. Everything that is a fact about the
  *mapping* — the concept-map joins, the integer keys, the OMOP type concepts,
  the vocabulary priority — moved into the SQLQueries under
  `sqlqueries/<table>-omop`. A clinical event's codings are staged as visible
  columns (`source_code`, `source_system`, `coding_index`) and the Query owns
  the join. The manifest says this is the design and a contract test keeps the
  two halves in step, so a View and a Query can no longer disagree about which
  vocabulary wins.
- **Codings explode, then reduce.** A resource with several codings now yields
  one row per coding and then reduces back to exactly one row per event: the
  highest-priority vocabulary **that actually resolves in the concept map**,
  then the vocabulary priority table, then a stable tie-break (source system,
  then the coding's own index). Because the answer never depends on row order,
  the same input in any coding order produces the same concept id — and
  `0` ("no matching concept") can never outrank a real target for the same
  code. Counts, aggregates and de-duplication see events, not codings.
- **A `medicationReference` resolves.** A drug exposure that points at a
  Medication instead of carrying a code gets its code through the new
  `medication` View, on the same path as an inline coding — so
  `drug_exposure` covers both spellings of `medication[x]`.
- **`$bulk-publish` serves per-type NDJSON, per the SMART Scheduling Links
  spec.** The manifest carries one `output` entry **per resource type**, each
  file at `/bulk-publish/<Type>.ndjson` serves only that type, the feed is
  public and `Accept`-independent, responses carry `Cache-Control: max-age`,
  tombstones are skipped and each id appears at its latest version. The
  manifest is derived from the dataset on every request instead of being
  stored, so a restart cannot serve a stale feed.
- **Nine CQL translator cards and two review rounds land as one release**:
  query-source shapes (an alias bound per element, a point promoted to a
  degenerate interval only on positive evidence), list selectors and the
  aggregate family, typed cyclic-define errors, ill-typed equivalence,
  model-qualified retrieves (a qualified type resolves in its own model or
  fails). The conformance row moves with them: **CQL 2036 → 2039** of 2,043 —
  three cells that used to be attributed to the engine now pass.

### Breaking changes

- **`fhir4ds/serve`: `ServeConfig.publisher` is gone**, along with its
  validation. `ServeConfig(..., publisher="x")` now raises `TypeError`.
- **`fhir4ds/serve`: `publishers/<publisher>/$bulk-publish` is no longer
  written into the dataset.** The feed is per-type NDJSON at the root path;
  there is no per-publisher partition. A client that walked the old path gets
  the manifest's `output[].url` instead.
- **`fhir4ds/dqm`: `MeasureResult.measure_url` kept its name and CHANGED ITS
  MEANING.** It is now the **Measure** canonical; the CQL Library canonical
  moved to a new field, `cql_library_url`. A consumer that read `measure_url`
  expecting the Library must switch to `cql_library_url`.
- **`MeasureReport.measure` is the Measure canonical and is OMITTED when the
  Measure declares no `url`.** It is a `0..1 canonical(Measure)`; publishing
  the Library canonical there was a spec violation for every one of the 50
  shipped measures.
- **`MeasureReport` no longer fabricates `performanceRate: 0.0` for an empty
  denominator.** An absent rate distinguishes "no eligible patients" from
  "0 % performed"; a consumer that summed the rate must treat absence as
  "not applicable" rather than zero.
- **`fhir4ds/serve`: a `_history` vread of a DELETE version answers `410`**
  (was `200` carrying the previous version's body, which told a client
  following the delete's own ETag that the resource was alive). FHIR R4
  §3.1.0.3.
- **The OMOP views changed shape where the mapping left them.**
  `concept_map`, `athena_concept_map` and `vocabulary` are no longer read by
  event views: read them in the Queries. `omop.person` gained the NOT NULL
  `race_concept_id` and `ethnicity_concept_id` (both `0`, "no matching
  concept"), and its `birth_datetime` parts are integers (`year_of_birth`,
  `month_of_birth`, `day_of_birth`); `drug_exposure_id` is keyed on the
  resource type as well as the id, so **every drug-exposure surrogate id
  changes value**. Regenerate derived tables after upgrading.
- **`fhir4ds.cql.duckdb.register()` now returns `{'fhirpath_cpp', 'cql_cpp'}`
  and logs a WARNING when it falls back to the Python UDFs.** Callers that
  treated a `None` return as success can now read the flags; a fallback is no
  longer silent.

### Notable behaviour changes

- **The `aggregate` accumulator is lexically bound.** With `define "Result":
  99` in scope, `aggregate Result starting 0: Result + X` used to answer 102
  (or bind-fail); it answers 6. A **quoted** identifier still names the define
  — only unquoted names take the lexical binding.
- **A cyclic define raises the typed cycle error from `evaluate_measure` and
  the DQM runner too**, not only from `translate_library`; it used to surface
  as `CatalogException: Table B does not exist`.
- **`fhirpath_text` no longer returns the literal string `'null'`** for a
  JSON-null array element (it skipped to the next element, while `fhirpath()`
  and `fhirpath_json` were already correct).
- **Same-unit quantity equivalence (`~`) rounds to the least precise
  operand**, per CQL §6.1.2: `1 'cm' ~ 1.5 'cm'` is now false on both engines
  (it was true natively).
- **`ofType(String)` (= `System.String`) no longer re-types ordinary FHIR
  string fields**: `identifier.value.ofType(String)` is empty, as
  `ofType(System.String)` and `is(String)` already were.
- **Ingestion attributes only R4-valid references**, identically in both
  modes: `Patient/p1/` (trailing slash), `Group/g7` and a versioned
  `…/_history/2` no longer produce a patient attribution.
- **The OMOP reduction keeps every event that has a resolvable coding**, and
  its date columns read the Period arm as well as the dateTime arm.

### Conformance

Official conformance **3,381/3,385** — ViewDefinition 144/144, FHIRPath
1,038/1,038, CQL **2,039/2,043**, DQM QI-Core 2025 **47/47** measures
(11,762 cells), DQM US-Core 2025 **74/74** measures (22,145 cells), OMOP
**39/39**. The four remaining CQL cells are fixtures written against earlier
CQL versions and run against a CQL 2.0 engine: this engine implements the
current rules, and none of the four appears in any measure. Three FHIRPath
defects were fixed in the C++ engine itself this release — `fhirpath_text`
returning the literal string `'null'` for a JSON-null array element, the
`extension()` accessor rejecting a repeating element encoded as a single
object (which made an official R4 fixture fail natively only), and same-unit
quantity equivalence not rounding to the least precise operand. All three
DuckDB ABI slots for `fhirpath` and the browser bundle were rebuilt from that
source; all six bundled extensions — cql and fhirpath for DuckDB 1.5.5, 1.5.6
and 2.0.0 — are stamped and verify, and the wasm bundle is the one Tier B
loads.

### Website / demos

- The Viewing Room, CQL Cleanroom, CQL Clinic, WASM playground, bulk publisher
  and auto-coding demo all run on the 0.0.29 wheel, and both OMOP sample sets
  are generated from this release's library (the committed copies were a
  release behind).

### Known issues

- **The OMOP reduction's event key excludes the coding columns by
  construction**, which is what groups one event's codings together. The
  boundary that follows: two resources *without an `id`* that differ only in
  their codings are indistinguishable to that key and reduce to one row
  (the priority winner's concept survives). FHIR requires `id` (`1..1`), so
  valid data cannot reach it; it is documented in the library manifest and
  pinned by a test. This is accepted, not hidden.
- `POST /{type}` honours a client-supplied `id` instead of ignoring it, so a
  create with an `id` that already exists is a `400` rather than a
  server-assigned duplicate. Documented server choice; `PUT` is the update
  path.

### Upgrade

```bash
pip install --upgrade fhir4ds-v2==0.0.29
```

**Regenerate OMOP-derived tables**, because `drug_exposure_id` is now keyed on
the resource type as well as the id. **Reload any browser app you already have
open** — a page loaded before an upgrade keeps running the build it loaded
with.

## Version 0.0.28
*December 2026*

### Highlights

- **Views and Queries on one canvas.** The two browser apps now work the same
  way. A **View** is a FHIR view of the loaded records, defined by its
  ViewDefinition; a **Query** is SQL over Views and other Queries. The Viewing
  Room keeps them as tabs you open and edit in place; the CQL Cleanroom keeps
  them as two flat lists in its left pane. Both share one console for the
  results, the SQL that ran, the generated CQL and the parse tree, with paging
  and run statistics in the footer.
- **The concept map is translated for the data you load.** Instead of shipping
  or downloading a vocabulary snapshot, the app asks the terminology server
  which OMOP concept each `(system, code)` in the loaded records maps to
  (`ConceptMap/$translate`, batched) and inserts the answer as a FHIR
  **`ConceptMap` resource** (`athena-crosswalk`) beside the loaded data — one
  `group` per source system, `element` per code — so it is data a View can
  select, not a hidden table. Nothing large is in the app or the repository, a
  changed dataset resolves its own codes, and a failed answer fails the run
  rather than filling in zeros. The OMOP and Analytics-on-FHIR examples read it
  through `athena_concept_map`.
- **One SQL statement per View or Query, and it is the SQL that ran.** The
  executed/authored toggle is gone, and so is the line above the results that
  described where data came from. An exported Query keeps its table names and
  carries a `source` declaration naming the endpoint, the operation, the map
  and its target system, so the map can be derived again.
- **Three examples that show the whole thing.** A CMS125 measure workspace, an
  OMOP workspace (13 Views and 10 Queries over a 25-patient cohort, opening on
  `drug_exposure`), and the Analytics-on-FHIR demo that runs a measure and its
  Views on the same canvas.

### Breaking changes

- **Labels are unique across the whole plan, and the comparison ignores case.**
  A Library whose `relatedArtifact` entries repeat a `label` is rejected with
  `SQLQueryValidationError` naming the label and both indexes; so is a label
  that two different Libraries claim for different resources, naming both
  Libraries and their canonicals. Earlier versions accepted them and let the
  last view silently replace the first. SQL resolves identifiers
  case-insensitively, so `Pats` and `pats` are one table: give each View and
  Query its own spelling. A nested SQLView may reuse an outer label only when it
  names the same canonical.
- **Views are edited as JSON.** The old ViewDefinition form editor is gone; a
  View shows its definition and its generated SQL, and you edit the JSON.
- **A saved CQL Cleanroom workspace now holds one document.** Opening an older
  workspace folds its saved ViewDefinitions into Views of that one set (an
  existing View is reused, not duplicated) and combines saved documents whose
  names allow it. Documents that cannot be combined are kept aside — dropped
  from the canvas but not deleted, shown once with a *Dismiss* button and their
  JSON available to paste back. The workspace format version is 9.

### Conformance

Official conformance **3377/3384** — ViewDefinition 144/144, FHIRPath
1038/1038, CQL 2036/2043 (the seven documented pre-existing cells, described
under 0.0.27), DQM QI-Core 2025 **47/47** measures (11,762 cells), DQM US-Core
2025 **74/74** measures (22,145 cells), OMOP 38/38. All six bundled C++
extensions — cql and fhirpath for DuckDB 1.5.5, 1.5.6 and 2.0.0 — are stamped
and verify.

### Known issues

- Parameters are not accepted in the browser apps' Views and Queries (a typed
  rejection); desktop `SQLQueryRunner` parameter binding is unchanged.
- An exported Bundle is not accepted directly by `fhir4ds.run_sql(conn,
  bundle)`: load the entry Library and pass it with a resolver for its
  dependencies, which works today.
- When the pasted text is neither a View nor a document, the notice above the
  table names the previous run's View or Query in its heading; the message
  itself is correct.
- In the Viewing Room the tab strip does not move with the arrow keys (use
  Tab); after *Add Query…* focus returns to the `+` button rather than the new
  item.
- At a window height of about 720 px the CQL Cleanroom's code-and-results area
  is tight until you drag the console or make the window taller.

### Upgrade

```bash
pip install --upgrade fhir4ds-v2==0.0.28
```

**Reload any browser app you already have open.** A page loaded before an
upgrade keeps running the build it was loaded with; if the Views and Queries
list is missing after an upgrade, reload the page.

## Version 0.0.27
*November 2026*

### Highlights

- **Cross-patient isolation and query-source correctness.** A two-day sweep of
  silent cross-patient defects closed the whole family: a query alias bound to a
  nested query's value now names the element rather than the row (so an outer
  `where` that reads the context resource resolves correctly); every per-patient
  source of a multi-source query is tied to ONE patient; a list operator's
  inline query source is correlated to the patient instead of every patient's
  rows; a list-typed parameter used as a query source binds its alias per
  ELEMENT; and a define whose body is a single-valued navigation is now
  translated *as that navigation* at every reference site rather than as the
  stored one-row list. Each fix ships with a multi-patient fixture that asserts
  the EXCLUDED values as well as the included ones — the referee the DQM
  fixtures structurally cannot be (they use one patient per case).
- **List, de-duplication and order determinism.** A define denotes one value, so
  its materialized list is now evaluated ONCE and shared by every consumer
  (positional consumers used to disagree in up to 80 of 120 executions at the
  default thread count); the dedup macro binds its argument once instead of
  re-evaluating it inside its own subqueries (that copy could be a permutation
  of itself); and an implicit `return` de-duplicates for every query-form
  definition, per CQL 1.5 §Query.
- **Aggregate correctness.** An aggregate over an element-rows define reads its
  numbers rather than its text (`Min`/`Max` used to answer `'120'` and `'80'`,
  lexicographically, on BOTH engines); a Quantity aggregate compared to a
  Quantity literal is unit-aware in both spellings (inline and through a define
  alias, which used to answer FALSE silently); and a supplied `List<Integer>`
  is no longer coerced into an interval pair.
- **A harness that cannot lie.** `LOAD` of an extension bundle is permanent per
  resolved path, so the per-call bundle copies in the test harness leaked
  ~11 mappings and ~40 MB per connection until a sweep stalled at 85 % and read
  as a timeout. Bundles are now staged once per process, a stalled run NAMES the
  test it is stuck in (banner after 120 s, abort with exit 66 after an hour), and
  the CQL conformance runner hard-fails on a missing/empty/short corpus instead
  of printing an error and passing on a stale report.

### Breaking changes

None. There are no API breaks in this release.

### Conformance

Official conformance **3377/3384** — ViewDefinition 144/144, FHIRPath
1038/1038, CQL 2036/2043 (the seven documented pre-existing cells), DQM
qi-core-2025 **47/47**, DQM us-core-2025 **74/74**, OMOP 38/38. Integration tree
runs in ONE process per half: `test_[a-l]*` and `test_[m-z]*`, 0 failures.

### Known issues

- **`medterm4ds` bumped to `>=0.0.15,<0.0.16`** (both the `terminology` and
  `ner` extras). 0.0.15 adds the opt-in `MEDTERM4DS_NATIVE_THREADS` pin, allows
  transformers 5.x, and fixes an env-var class that lands on this boundary: a
  blank `MEDTERM4DS_*`/`HF_TOKEN` value now reads as unset, and an interrupted
  refresh or a failed cache/schema build no longer leaves a half-built state
  reported as current. Re-verified on the bump: the five symbols the in-process
  adapter binds, and live `expand` (748 SNOMED codes), `expand_intensional`
  (with `compose.exclude` honoured), `search_text` lexical/hybrid and
  `search_batch`. `medterm4ds 0.0.15` is published on PyPI and both extras
  install from the index: `[terminology]` brings the service client and the
  in-process engine, `[ner]` additionally brings the ML runtime. Expansion and
  **lexical** search work on `[terminology]` alone; **hybrid/semantic** search
  needs the `[ner]` stack, which the endpoint names when it is missing.
- Cyclic define references (`define A: Max(B)` / `define B: Max(A)`) raise
  `RecursionError` instead of a typed translation error (pre-existing).
- **Seven CQL conformance cells remain open, and none of them is a value the
  engine computes incorrectly.** The conformance run now reports what the rate is
  made of instead of leaving a bare number, and the seven split cleanly:

  - **Four** are fixtures written against **earlier CQL versions** (pinned at
    `version="1.0"`/`"1.4"`) whose expected values the language itself later
    changed — the uncertain-duration lower bound and the rule that seconds and
    milliseconds are compared as a single decimal precision. This engine
    implements the current rules; the fixtures in the vendored test corpus
    predate their correction upstream.

  - **Three** request that the translator **reject** an ill-typed call at
    compile time (`~` between two tuples of different types, and `!~` on an
    untyped `null`). This engine evaluates them instead — the permissive reading
    — and answers `false`.

  Neither group affects a measure result. The four are conformance expressions
  that appear in no measure at all, and across the 415 CQL libraries of the two
  gated measure suites there is not one `~` between tuples and not one
  `null ~ null`, so the permissive reading never fires on real measure logic.

### Upgrade

```
pip install --upgrade fhir4ds-v2==0.0.27
```

## Version 0.0.26
*November 2026*

### Highlights

- **CQL 2.0 translation campaign.** The translator now accepts the CQL 2.0
  grammar surface: new directives and parameter/code-system declaration
  clauses, `Head(list, n)` / `Tail(list, n)` / `Slice` list operators
  (correctly typed as stored lists through alias consumers), and the
  `repeatAll()` FHIRPath projection. The WASM translate-execute gate is
  fully green for the first time, and native DOUBLE-overload
  predecessor/successor now implement the CQL 2.0 precision-based decimal
  step on every engine.
- **PIQI data-quality framework** (`fhir4ds.piqi`). The published PIQI
  standard — HDQT taxonomy, SAM checks, weighted rubrics, PIQI-Index
  scorecards — implemented on ViewDefinition + SQLQuery: 10 data-class
  views, 64 SAM instances with prerequisite chains, a packaged sample
  rubric, parameterized SAMs (regex / allowed-list) bound through prepared
  statements, and terminology SAMs that resolve against the local ValueSet
  cache or a terminology endpoint and return an explicit
  *could not assess* when neither is available. See the new
  [PIQI guide](/docs/user-guide/quality/piqi/).
- **Realism harness** (`fhir4ds.realism`). Deterministic corpus generation
  for testing identity pipelines at scale: realisticized synthetic
  populations, seeded corruption profiles (name typos, transliterations,
  DOB shifts, duplicate injection) and a MIMIC-IV demo fetch script — the
  same machinery that calibrated the matching benchmarks.
- **Name-embedding matching rules adopted.** A purpose-trained char-level
  name embedding (~85k params, pure-NumPy inference, hash-pinned artifact)
  closes the transliteration gap the fuzzy comparators cannot see
  (Mohammed → Muhummad, DL ≥ 2): on a transliteration-heavy held-out set,
  **recall rises 0.05 → 0.71** while the ONC real-corpus gate holds
  **precision at 1.0000 with zero new false positives** (recall
  0.9380 → 0.9394). Rules are additive and degrade to exact Category-1
  behavior when the artifact is absent. See the new
  [Patient Matching guide](/docs/user-guide/matching/patient-matching/).
- **Matching & deduplication hardened**: enforced approval thresholds with
  independent-field corroboration for identity entities (CR-002),
  veto-constrained single-encounter merging (CR-003), the three-tier
  code-fallback cascade with a deterministic curation queue, duplicate-id
  corpus collapse, and falsy-master cross-patient merge guards. See the new
  Resource Dedup module ([guide](/docs/user-guide/matching/resource-dedup/)).
- **~75 QA fixes across the stack** from the 15-domain × 3-personality
  evolution campaign (1 CRITICAL: an exponential scan in
  `fhirpath_is_valid` that could hang DuckDB on ≥20-operator arithmetic
  chains; 12 HIGH including silent wrong-True measure populations, corpus
  cross-patient count leaks, and an ingest crash class; ~45 MEDIUM), plus
  exact-decimal serialization parity (py + native) and a 1-ulp
  duration-quantity compare fix from the focused code review.
- **All six native extension bundles** (fhirpath + cql × DuckDB 1.5.5 /
  1.5.6 / 2.0.0) rebuilt where C++ changed and stamp-verified; DuckDB 2.0
  remains the default on Python ≥ 3.11 installs.

### Breaking changes

- None at the public API level. New packages (`fhir4ds.piqi`,
  `fhir4ds.realism`) and the matching embedding rules are additive; the
  embedding rules are on by default and can be pinned off per call with
  `match_patient(..., use_embedding=False)`.

### Conformance

ViewDefinition 144/144 · FHIRPath 1038/1038 · CQL 2029/2037 · DQM QI-Core
2025 **47/47 PERFECT** · DQM US-Core 2025 **73/73 PERFECT** · OMOP 38/38 —
**3369/3377** overall (the 8 CQL gaps are the documented upstream fixture
ceiling).

### Known issues

- **medterm4ds publish sequencing**: the `[terminology]` and `[ner]` extras
  pin `medterm4ds>=0.0.14,<0.0.15`, which is not yet on PyPI at release
  time — those extras become installable the moment medterm4ds 0.0.14
  publishes (planned immediately after this release). Core
  `pip install fhir4ds-v2` is unaffected.
- The upstream FHIRPath fixture exclusions documented under 0.0.24 remain.

### Upgrade

`pip install fhir4ds-v2==0.0.26`. Python ≥ 3.11 installs continue to get
DuckDB 2.0.x by default; Python 3.10 keeps the 1.5.x line, and
`[duckdb1]` / `[duckdb2]` remain the explicit pins.

## Version 0.0.25
*November 2026*

### Highlights

- **Packaging improvements**: the optional `[duckdb2]` extra now installs
  cleanly, and — new installs on **Python ≥ 3.11 now default to DuckDB
  2.0.x**, the engine our benchmarks recommend (~10× faster at population
  scale, with the automatic `delim_join_as_cte=false` planner tuning).
  Python 3.10 installs keep the 1.5.x line (2.x wheels are cp311+ only),
  and `[duckdb1]` remains the explicit way back to 1.5.x. The `fhir4ds`
  console script now loads DQM backends lazily so it starts quickly on
  every install. Covered by new resolver, metadata and CLI smoke tests.
- **Typed errors at public boundaries + a frozen API contract.** The
  matching, operations, dedup and serve public surfaces raise documented
  typed exceptions (no raw `AttributeError`/`KeyError` leaks), and the
  exported API is pinned by contract tests so accidental surface changes
  fail CI.
- **FHIRPath engine fixes**: choice-stem navigation (`extension.value`,
  `Observation.value`) keeps runtime element typing from the model (so
  `is`/`ofType` work over choice stems), exported math helpers accept
  `decimal.Decimal` inputs, and the native raw-JSON fast paths shadow the
  full evaluator correctly (no more divergent fast-path results).
- **CQL interval parity re-landed**: `Interval[null, null] contains 5`,
  unbounded-interval equality, and `intervalEquals` now agree between the
  Python fallback and the native extension; list operators over `collapse`
  sources no longer binder-error (JSON-list coercion at the list-operator
  boundary).
- **ViewDefinition `integer64` columns work**: a declared `integer64` column
  with a present value no longer raises a spurious type-guard violation
  (the runtime guard now accepts integer-valued JSON numbers for the
  `integer64` declaration).
- **Patient matching & deduplication hardening**: the matching normalizer
  no longer crashes on non-dict records or non-string phone values; the
  dedup patient-reference anchor no longer substring-matches, malformed
  sentinel values no longer merge distinct patients, and mixed-precision
  FHIR Periods are no longer dropped from escalation windows.
- **Terminology docs corrected**: `terminology-service.md` now describes the
  real medterm4ds bound and the in-process intensional-expansion support.
- **All six native extension bundles** (fhirpath + cql × DuckDB 1.5.5 /
  1.5.6 / 2.0.0) rebuilt from one verified source tree and stamp-verified.

### Breaking changes

- **DuckDB default flip on Python ≥ 3.11**: upgrading on Python 3.11+
  moves installs to the DuckDB 2.0.x line (the benchmark-recommended
  engine; the correct native extension loads automatically). To stay on
  1.5.x, install with the `[duckdb1]` extra. Python 3.10 installs are
  unaffected.

### Conformance

ViewDefinition 144/144 · FHIRPath 1038/1038 · CQL 2029/2037 · DQM QI-Core
2025 **47/47 PERFECT** · DQM US-Core 2025 **73/73 PERFECT** · OMOP 38/38 —
**3369/3377** overall.

### Known issues

- The upstream FHIRPath `isSemanticChecks`/`documentFunctions` fixture
  exclusions documented under 0.0.24 remain.

### Upgrade

`pip install fhir4ds-v2==0.0.25`. On Python ≥ 3.11 this now installs
DuckDB 2.0.x by default (~10× faster at population scale, with the
automatic planner tuning); Python 3.10 keeps DuckDB 1.5.x. All of
DuckDB 1.5.5 → 2.0.0 are supported and the correct native extension
loads automatically. To pin 1.5.x on Python 3.11+:
`pip install 'fhir4ds-v2[duckdb1]'`.

## Version 0.0.24
*November 2026*

### Highlights

- **Upstream FHIRPath R4 corpus refresh — 935 → 1,191 official tests.** The
  bundled conformance corpus was synced with the upstream `tests-fhir-r4.xml`
  (+256 tests) and **49 core semantic gaps** were closed **in both engines**
  (native C++ and Python fallback) in the same pass. The new FHIRPath
  conformance baseline is **1038/1038**, and the master gate rises to
  **3046/3046**.
- **Dual-engine semantics aligned with the refreshed corpus**: complex-vs-
  primitive equality, `~` on incomparable quantities, calendar-year ordering,
  `hasValue()` on complex objects, `join()` strictness, strict `\u` string
  escapes, and exact E-notation Decimal boundaries (half-unit
  `0.5 × 10^exponent`) all now match the official fixtures on both engines.
- **Model-typed temporal FHIR fields** (`valueTime`, `valueDate`,
  `effectiveDateTime`, …) now compare as their FHIR type on both engines —
  previously the native engine treated them as plain strings for ordering
  and some equality dispatch sites.
- **CQL translation fixes**: stored-list defines used as query sources now
  unnest per element (a `where` clause no longer compares the whole list),
  and interval/quantity operators over query-alias elements route by element
  type (unit-aware `2000 'mg' = 2 'g'` inside `where`).
- **All three fhirpath native ABI slots** (DuckDB 1.5.5 / 1.5.6 / 2.0.0) are
  rebuilt from one verified source tree; the wheel ships six stamped
  binaries.

### Breaking changes

- None at the public API level. Behavior changes are conformance-driven:
  strict `\uXXXX` escape validation now raises on malformed escapes
  (previously the backslash was silently dropped), and `join()` rejects
  non-String items per the spec ("takes a collection of strings").

### Conformance

ViewDefinition 144/144 · FHIRPath **1038/1038** (new baseline) · CQL
1706/1706 · DQM QI-Core 2025 47/47 · DQM US-Core 2025 73/73 · OMOP 38/38 —
**3046/3046** overall.

### Known issues

- The upstream `isSemanticChecks` fixture group (38 tests) is excluded as a
  named deferred gap — it requires static-typing engine features that are
  not yet implemented; `documentFunctions` (115 tests) is excluded as a
  non-FHIRPath custom upstream group. Both are documented in the corpus
  runner.
- `distinct()`/`subsetOf()` over model-typed temporal fields still compare
  lexically on the native engine (fixture-unpinned; same-family follow-up).

### Upgrade

`pip install fhir4ds-v2==0.0.24`. DuckDB 1.5.5 → 2.0.0 are supported; the
correct native extension for your DuckDB version loads automatically.

## Version 0.0.23
*November 2026*

### Highlights

- **Both DQM suites are now part of the release gate.** QI-Core 2025 passes
  **47/47** and US-Core 2025 passes **73/73**, alongside ViewDefinition
  144/144, FHIRPath 935/935, CQL 1706/1706 and OMOP 38/38 — **2943/2943**
  overall. A single DQM suite per release could not catch a regression that
  affected only one measure corpus.
- **ValueSet expansion follows FHIR R4 shape**: nested
  `expansion.contains.contains` is walked recursively, `compose.exclude` is
  honored, and a ValueSet that ships an `expansion` no longer has its
  `compose` re-resolved against the terminology service. Code extraction
  moved into one shared module (`fhir4ds.cql.valueset_codes`) that the
  loader, the dependency resolver, and both terminology adapters all call,
  so the four surfaces can no longer disagree about which codes a ValueSet
  contains.
- **ValueSet membership works on the Python fallback engine.** The membership
  UDF captured the cache when its factory ran, but the UDF is registered once
  per connection — so every ValueSet loaded *after* registration was
  invisible and membership answered `NULL` instead of `true`. It now reads
  the cache live.
- **`FHIR4DS_REQUIRE_CPP=1` is strict.** On a DuckDB line with no matching
  extension build, asking for native engines was silently downgraded to the
  Python fallback; both extensions now fail loudly instead. The documented
  environment switches gained a user-facing section in the engine guide.
- **`fhir4ds serve` rejects unknown resource types.** `POST /NotAResourceType`
  answered `201` and persisted the row (inside bundles too); resource types
  are a closed set and now answer `400 not-supported`.
- **ViewDefinition root joins**: `right` and `full` joins preserve their
  unmatched rows again — the root resource-type restriction had been applied
  as a row predicate, which is always false for a join-preserved `NULL` side,
  so both degraded to inner joins. Select-level `where` also routes
  join-prefixed paths now, matching root `where`.
- **Loading robustness**: `FileSystemSource` accepts legal id-less raw
  documents (FHIR `Resource.id` is `0..1`), and malformed documents raise a
  typed error naming the accepted shapes instead of leaking a DuckDB binder
  message. ValueSet extraction errors carry `valuesets[i] (url=...)`
  attribution, and one malformed ValueSet file no longer aborts corpus
  indexing unattributed.

### Scale

- The ValueSet expansion walk is iterative: deeply nested expansions no
  longer raise a raw `RecursionError` around 1000 levels of nesting.
- `load_valuesets` refreshes only the URLs it just loaded instead of
  rebuilding the whole cache on every call (273 ms → 8 ms at 200k cached
  codes).

### Website / demos

- wasm-demo, cql-clinic, cql-cleanroom, viewing-room, bulk-publisher and the
  auto-coding demo all run on the 0.0.23 wheel.

### Breaking changes

- None to the Python or SQL API.
- **Dependency note**: `[terminology]` and `[ner]` both pin
  `medterm4ds>=0.0.12,<0.0.13`. The extras previously pinned *disjoint* bounds
  (`<0.0.11` and `<0.0.10`), so requesting both together could never resolve —
  they are now composable, and both resolve against PyPI since medterm4ds
  0.0.12 published on 2026-11-13.

### Conformance

- Full conformance suite: **2943/2943** (ViewDefinition 144, FHIRPath 935,
  CQL 1706, DQM QI-Core 2025 47, DQM US-Core 2025 73, OMOP 38).

### Known issues

- Carried from 0.0.22: audit evidence findings for where-filtered retrieves
  are retrieve-level — they list every candidate resource examined, including
  ones that did not satisfy the filter. Result values remain correct.
- Pre-existing, unrelated to this release: one unit test in
  `fhir4ds/cql/tests/unit/test_sql_optimization.py` asserts an unwrapped
  interval low bound while the generator deliberately emits
  `COALESCE(bound, sentinel)` (a 0.0.7 correctness fix).

### Upgrade

- `pip install fhir4ds-v2==0.0.23` — no migration steps.

## Version 0.0.22
*November 2026*

### Highlights

- **Auto-Coding that actually codes** (`fhir4ds.cql.loader.AutoCoder`): the
  shipped in-process terminology adapter now routes to medterm4ds's scored
  search engine (`services.search`) with `searchMode` honored — results carry
  real `score`/`match_grade` values the AutoCoder threshold can act on
  (previously every in-process result graded `ambiguous` at 0.0 and the
  default threshold silently dropped everything). The HTTP search-mode
  contract is regression-tested against the sidecar.
- **One analytics entry point** (`fhir4ds.run_sql`): a single dispatcher for
  the SQL-on-FHIR Analytics Layer — pass a SQLQuery/SQLView Library, a
  ViewDefinition, or a composition manifest path and it routes to the right
  runner. Ships with a static SQL dialect linter
  (`fhir4ds.sqlquery.lint_sql_body`) that flags common non-DuckDB syntax
  (T-SQL `TOP`/`ISNULL`, MySQL backticks/`LIMIT o,c`, Oracle `NVL`/`ROWNUM`,
  Postgres `DISTINCT ON`, ...) before execution.
- **Notes pipeline family-history support**: `NotesPipelineConfig.
  include_family` forwards to both extraction paths (local `medterm4ds.
  extract` and sidecar `$extract?includeFamily=`), so family-history
  concepts are reachable at all — medterm4ds excludes them by default, and
  client-side filtering alone could never surface them.
- **CQL translator**: static scalar-literal defines referenced by alias
  (`define S: 'hello'; define T: S`) no longer Binder-error — library
  constants inline at reference sites, mirroring the clinical/temporal
  inlining doctrines. Message severities written as define references
  correctly reach `CQLMessage` (runtime Error severity stops evaluation).
- **AutoCoder config validation**: `search_mode` and `min_match_grade` are
  enum-validated at construction (a typo now fails fast instead of silently
  returning empty results).
- **Build integrity**: the wheel build hook now pins the default extension
  slots to the pyproject duckdb version floor — a stray newer-ABI build in
  the tree can no longer silently ship an unloadable default binary.

### Website / demos

- The NLP example's Auto-Coding demo runs on the 0.0.22 wheel with the
  workaround-free worker; the demo's wheel discovery handles HTML-escaped
  directory listings.
- Bulk-publisher, wasm-demo, cql-clinic, cql-cleanroom, and viewing-room
  apps all carry the 0.0.22 wheel.

### Breaking changes

- None.

### Conformance

- Full conformance suite: **2870/2870** (ViewDefinition 144, FHIRPath 935,
  CQL 1706, DQM 47, OMOP 38).

### Known issues

- Audit evidence findings for where-filtered retrieves are retrieve-level:
  they list every candidate resource examined, including ones that did not
  satisfy the filter (result values remain correct). Per-finding
  qualification metadata is planned.

### Upgrade

- `pip install fhir4ds-v2==0.0.22` — no migration steps.

## Version 0.0.21
*November 2026*

### Highlights

- **FHIR R4 REST write surface, hardened**: boot-time dataset rehydration
  (original version ids, tombstones, served definitions, and write keys all
  come back after a restart), two-tier API keys with runtime rotation
  persisted to the dataset, request caps (10 MB body / 413, 30 s query
  timeout / 408 with watchdog interrupt, bounded wait queue / 503, row caps),
  query-string operation parameters, and configurable CORS.
- **Self-hosted API docs**: every `fhir4ds serve` instance now ships
  executable same-origin documentation at `/api-docs`.
- **Durability fixes** (QA campaign): one corrupt parquet part no longer
  discards the whole dataset on restart (per-part restore, surfaced on
  `/health`); overlapping parts can never double-restore a version; a lying
  `Content-Length` can no longer bypass the body cap; dataset-provided keys
  are validated like runtime-added keys.
- **FHIR conformance**: `Location` headers now carry the
  `/{type}/{id}/_history/{vid}` form on create/update and in transaction
  bundle responses; unknown operation parameters in the query string are a
  400 naming the supported set (matching the body path), not silently ignored.
- **Packaging**: `fhir4ds.serve` and `fhir4ds.sqlquery` version constants
  join the release-consistency set; importing the serve app without the
  `[serve]` extra raises an actionable error naming the install command.

### Breaking changes

- None. (Unknown query-string operation parameters that were previously
  ignored now return 400 — see highlights; anything relying on the old
  silent-ignore behavior should drop the extra parameters.)

### Conformance

- 2870/2870 (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47/47,
  OMOP Mapping 38).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.21
```

## Version 0.0.20
*November 2026*

The performance + serve release: compile-to-SQL measure execution
optimized end to end, a native FHIR serve layer, and DuckDB 1.5.6
support.

### Highlights

- **Measure-execution optimizations (Phase 1 + 2)**: shared
  per-resourceType retrieve CTEs (`AS MATERIALIZED`, one base scan per
  type instead of one per CQL define — CMS130 scans 43→10), the
  `_patients` CTE rebuilt as a single Patient scan, `in_valueset`
  global-mutex serialization fixed in the C++ extension (8.3x on that
  hot path), and conditional CTE materialization by reference count.
  Measured on the 5,000-patient Synthea rung (dual-version retest,
  `benchmarks/scaling/`): CMS130 −79% (DuckDB 1.5.5) / −98% (2.0.0),
  CMS68 −91%/−95%, CMS2 −71% on 1.5.5; scan amplification 42x→9x;
  peak RSS 43.9 GB → 16–20 GB. All 27 measure/rung cells
  population-identical to baseline.
- **DuckDB 1.5.6 support**: 1.5.6 breaks the 1.5.5 extension ABI, so
  the wheel now bundles THREE binaries per extension — v1.5.5, v1.5.6
  (`.duckdb156_extension`), and v2.0 (`.duckdb2_extension`). The
  loader picks by runtime version (patch-aware on the 1.5 line), so a
  plain `pip install fhir4ds` resolving duckdb 1.5.6 loads the native
  C++ engine instead of silently falling back to Python UDFs. Base pin
  stays `>=1.5.5,<2`; **experimental** DuckDB 2.0.0 support is
  available via the `[duckdb2]` opt-in extra.
- **FHIR serve layer** (`fhir4ds.serve`, phases 1–3): a native FHIR R4
  HTTP surface — search, $cql facade, library/viewdefinition
  endpoints, typed search, conditional create/update, FHIR-native
  writes with an append-only publish store, and a container image
  (`deploy/docker/fhir4ds-serve`). 227+ serve tests; seven independent
  review findings landed with failing-first tests.
- **VD form editor** (cleanroom): guarded Form ⇄ Raw editing for
  ViewDefinitions — unsupported fields flagged, never dropped.
- **Terminology provenance**: medterm4ds pin 0.0.7→0.0.8 (licensing/
  canonical release; integration surfaces unchanged, re-verified). New
  provenance rule: in-process terminology search pins
  `MEDTERM4DS_LAYOUT=terminology` so serving always binds the
  HuggingFace `fhir4ds/terminology` release when cached — no silent
  fallback to stale legacy caches.
- **QA**: full 12-domain × 3-personality evolution pass (zero engine
  defects; all findings traced to probe-authoring vs pinned doctrine),
  plus a structural-cost benchmark suite (`benchmarks/scaling/`) with
  EXPLAIN ANALYZE attribution and ranked optimization candidates.

### Breaking changes

None.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.20
```

For experimental DuckDB 2.0.0 support: `pip install
'fhir4ds-v2[duckdb2]'`. The base DuckDB pin stays `>=1.5.5,<2`
(*correction, 0.0.25 QA: with that base pin the one-line
`[duckdb2]` install only resolves from 0.0.25 onward, which scopes
the base pin with `; extra != 'duckdb2'`; on 0.0.20–0.0.24 use
`pip install fhir4ds-v2 && pip install --upgrade 'duckdb>=2.0.0,<2.1'`.
See the installation guide's "DuckDB 2.0" section.*).

---

## Version 0.0.19
*October 2026*

The OMOP release: FHIR R4 → OMOP CDM v5.5 through standard SQL-on-FHIR
artifacts only.

### Highlights

- **OMOP CDM v5.5 mapping library** (`fhir4ds.viewdef.resources.omop`):
  9 CDM tables (person, visit_occurrence, condition_occurrence,
  procedure_occurrence, drug_exposure, device_exposure,
  measurement/observation value-type split, death). Each table is two
  standard artifacts — a `<table>-source-view.json` reshape (source
  columns only, no joins) and a `sqlqueries/<table>-omop.json` SQLQuery
  that joins the flattened ConceptMap, applies concept-0 defaults,
  assigns stable positive 63-bit integer keys, and (for drug_exposure)
  unions the five FHIR medication resource types. Coding precedence
  (SNOMED > ICD-10, LOINC > SNOMED, RxNorm > first coding) lives in the
  reshape; the query joins on the staged `source_code`/`source_system`.
- **SQLQuery composition steps**: `manifest.sql_queries` maps a table to
  a FHIR Library of type `sql-query`; the composition runner materializes
  its decoded SQL after the views it reads (dependencies inferred from
  `<schema>.<view>` references in the SQL text). `projections`/`unions`
  manifest blocks are retired — a table owns its own shaping. The
  ViewDefinition `joins` extension remains supported but the library no
  longer uses it.
- **One ConceptMap, 108,683 mappings** on the demo dataset
  ([fhir4ds/omop-demo](https://huggingface.co/datasets/fhir4ds/omop-demo),
  25-patient Synthea cohort): RxNorm (all product-level classes), CVX,
  and gender/encounter-class supplements — 1,143/1,143 RxCUIs and
  318/318 immunizations resolve, zero NULL concept ids.
- **Reference normalization**: bundle-local `urn:uuid:` references (the
  only form in Synthea's NDJSON) normalize to the target resource id
  alongside `Patient/{id}` and absolute URLs, so event-table foreign keys
  actually join person (was 0/1,461). Also fixed: the old key projection
  hashed NULL into a fabricated key (`hash(NULL)` is a constant);
  optional foreign keys now stay NULL. Referential integrity is now
  checked for every event table in conformance.
- **Pipelined unnest lowering**: `forEach` computes each array once per
  parent row and expands it in a pipelined subquery chain (no more
  correlated LATERAL joins) — a 5,000 × 100-element ConceptMap-shaped
  payload went 3.94 s / 4.9 GB → 0.05 s / 220 MB; previously-OOM'ing
  50,000-row and nested cases complete in under half a second.
  Monolithic 100k-element maps are the recommended shape (chunking
  retired).
- **Viewing Room**: five OMOP samples mirroring the library — Person
  (ViewDef), Person (SQLQuery), Encounters (SQLQuery), Medications
  (ViewDef), and Medications (SQLQuery: 5 arms unioned, mapped, keyed —
  1,461 rows over live Hugging Face data). The Browse tab renders
  100k+-element resources smoothly (paged JSON trees, lazy groups), and
  BIGINT-safe serialization keeps 63-bit keys exact in the browser.
- **Docs**: new **FHIR → OMOP** step-by-step walkthrough
  ([/docs/examples/fhir-to-omop/](/docs/examples/fhir-to-omop/)) —
  reshape → translate → compose, with real cohort data and the demo
  embedded; OMOP notebook in the Examples gallery (Colab); user-guide
  mapping page updated to the SQLQuery architecture.
- **medterm4ds 0.0.7** dependency (core and `[extraction]` extras, the
  Athena-complete pin): the terminology integration was re-verified
  deliberately — in-process adapter suite, notes pipeline + autocoding
  units, and the expansion/search contracts against the published 0.0.7.

### Breaking changes

None.

### Conformance

**2,870/2,870** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47),
with the sectioned OMOP suite grown to 38 checks (schema, required,
grain incl. per-table referential integrity, mapping, vd-conformance).

### Benchmarks (demo scale)

VD generation ~200 ms; composition ~450 ms flat from 10 to 2,000 staged
resources; the unnest fix above is the headline perf change. Browser:
1,461-row drug_exposure over the full ConceptMap executes in ~2.5 s in
DuckDB-WASM.

### Sources & attribution

Field mappings mined from the OMOP-on-FHIR v5.4-R4 project with
per-file attribution; the v5.5 delta (optional fields only) and the
v5.4 variant are documented in the library manifest. Vocabulary data
from OHDSI Athena (pinned snapshot).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.19
```

---

## Version 0.0.18
*October 2026*

Version 0.0.18 is the **engine + platform** release that grew out of the
CQL Cleanroom campaign. The translator gains deterministic definition
ordering and patient-property evidence leaves; the operations layer and
dev server become thread-safe and warm-starting; the connected workbench
runs every evaluation path server-side; and the terminology integration
moves to **medterm4ds 0.0.5**.

### Highlights

#### CQL translator

- Definitions are **topologically sorted** (Kahn's algorithm) before
  translation, so forward references and out-of-order dependents no longer
  break translation.
- **Context-patient audit leaves**: patient-property lineage is exported
  from the translator (`patient_property_defs`) and consumed by
  `explain_patient`, so evidence for age-derived defines
  (`AgeInYearsAt`/`CalculateAge*`, including `age in Interval[...]`
  membership comparisons) names the patient's `birthDate`, the derived
  value, and the threshold instead of reporting "no contributing
  resources".
- Numeric/embedded evidence leaves ride the same audit machinery through
  `audit_comparison`; the review-round merge blockers around the
  non-boolean leaf projection are fixed.

#### Cell editor definitions

- Cell markers accept quoted CQL define names with spaces
  (`[name: Initial Population]`), matching the engine's define grammar —
  cell labels, dependency graphs, and `// # %%` round-trips agree.

#### Operations layer

- A bounded **translation LRU cache** (keyed on library texts, audit mode,
  output columns, parameters, patient ids) makes repeat evaluations
  execute-only: ~3–6 s cold vs ~1 s warm on the CMS125 workspace.
- The dev server **warm-starts the primary library** at boot (translation
  and first execution) and after workspace switches / kernel restarts, so
  the first heartbeat is warm.

#### Dev server

- Kernel operations are serialized behind a re-entrant lock (DuckDB
  connections are not thread-safe), and superseded kernels are **retired
  rather than closed**, eliminating a use-after-close race on workspace
  switches.
- New/extended routes for the connected workbench: server-side parse
  (`/api/parse`), MeasureReport materialization from evaluation rows
  (`/api/measure/report-from-rows`), ViewDefinition flatten with explicit
  resources, and workspace folder browsing/saving for the File menu.
- Workspace discovery now ships library versions, ValueSet canonical URLs
  and versions, and ViewDefinition metadata; workspace `Parameters`
  defaults surface as bound values in the UI.
- Expected MeasureReports follow the `MeasureReport/<measure>/<case>.json`
  convention; the CMS125/CMS69 example workspaces use the official 2025
  eCQM test cases (66/66 matching expected results for CMS125), and the
  MADiE closure export was reworked for the canonical type-folder layout.

#### Terminology

- **medterm4ds 0.0.5** dependency (core and `[extraction]` extras). The
  in-process adapter and notes pipeline were re-verified against the new
  engine stack (LocalDuckDB hybrid serving); the fail-loud embedding-space
  / directory pin machinery is exercised by medterm4ds' own configuration.

#### WASM runtime parity

- `ToDate` is now a spec-aware **C++ extension scalar** with the same
  semantics as the desktop Python UDF: ISO date shapes are validated
  (month/day ranges, leap years) and datetime-shaped strings have their
  time portion dropped, always returning `VARCHAR` (NULL for invalid
  input). The browser previously used a `CAST(x AS DATE)` SQL macro,
  which returned `DATE` and broke generated population SQL with
  `Cannot mix values of type DATE and VARCHAR in CASE expression`
  (CMS125 dementia-medications CTE). The macro is removed; the C++
  scalar serves both the native and WebAssembly runtimes.
- The remaining conversion surface now has C++ mirrors for the no-Python
  runtime: `ToDateTime`, `ToTime`, `ToLong`, `ToRatio`, `ConvertsTo*`, and
  `CanConvertQuantity` (VARCHAR transport, null-resilient, spec-shaped).
  Pure-SQL macros `ToString`/`ToInteger`/`ToDecimal`/`ToBoolean`/
  `ConvertsToString` now carry the desktop bodies verbatim in the browser
  surface, and a three-way harness asserts **spec-expected vs desktop vs
  browser** (value + DuckDB type).

#### Cleanroom surfaces (web)

- Persistent footer status bar (workspace location, engine, save state,
  latest status/error, version) replaces header chips and top-of-page
  flashes; consistent spinner loading states.
- Nav restructure: Libraries · Value Sets · Config (Measure + Parameters) ·
  Test Cases · Expected · Views, with the primary library as the default
  section; version pills replace on-disk provenance chips.
- File menu redesign: Open File (MADiE package / test cases), Open
  Workspace (server folder picker), Recent Workspaces (pinned examples +
  last 10), Reset, Save Workspace (server folder in connected / download in
  standalone), Share — with a "Switching workspace…" overlay.
- Cells: one batch evaluation for Run All (composed library sliced per
  cell) and a Declarations card styled like the cell cards; console tabs
  use one "Results" vocabulary per surface; the measure funnel is limited
  to the measure's own populations.
- Standalone (WASM) parity with the connected workbench: cell runs carry
  `patient_id` so per-patient cell tables and the evidence drill-in work
  without a server; the in-browser evaluator, hover evaluation, and cell
  evidence receive the full include closure (no more "Could not resolve
  included library" on Run/hover/explain); view output shows real
  progress/diagnostics instead of a static hint; Reset Workspace is
  atomic (persists the clean demo snapshot immediately, reload-safe) and
  auto-cellify fires on buffer arrival only — typing no longer swaps the
  editor into cells mid-keystroke.
- All shipped WASM examples now run the same 0.0.18 build: cql-clinic
  (was 0.0.15, including a stale CQL extension binary) and viewing-room
  (was 0.0.17) upgraded alongside the cleanroom and playground.

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Known issues

- 21 deep-comparator SQL macros remain browser-gap allowlisted.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.18
```

---

## Version 0.0.17
*September 2026*

Version 0.0.17 ships the **CQL Cleanroom** — a fully browser-native CQL
workbench built on the operations layer. Every capability runs client-side:
Pyodide hosts the fhir4ds wheel for stateless operations (parse, translate,
validate), DuckDB-WASM executes the translated SQL, and the TS executor
emits schema:1 envelopes that are **field-for-field identical** to the CLI
and MCP adapters.

### Highlights

#### Operations layer (shared core)

- New capabilities: `validate_resource` (loader-identity validation —
  a resource that passes validation always loads cleanly) and
  `resource_schema` (FHIR R4 StructureDefinition-driven field metadata).
- `translate_cql` gains an audit-mode enum (`none` / `population` / `full`),
  `output_columns` aliasing, and `patient_ids` pushdown; results carry
  `column_types` CQL metadata.
- `parse_cql(include_ast=True)` exposes statement-level AST trees.
- New `compare_evidence` capability: strict evidence-payload diff with
  moved/added/removed/flipped classifications per patient and population.
- CLI `verify --evidence` / `--baseline` writes and compares evidence
  artifacts; MCP gains `compare_evidence_tool`.

#### CQL Cleanroom (web/cql-cleanroom)

- Monaco CQL editor with live diagnostics (markers from structured
  `Diagnostics.location`), parameter panel, and multi-library tabs with
  IndexedDB workspace persistence + zip export/import.
- Evaluation, test, and evidence panes over DuckDB-WASM: typed result
  tables, SQL viewer, test harness with failure reasons, patient
  drill-in with audit evidence, and population Sankey flows.
- Evidence compare mode (baseline paste vs. current explain) and share
  links (LZ-compressed URL fragments, ≤100 KB, never contain datasets).
- Resource Builder: schema-driven FHIR resource forms (8 types + raw JSON
  fallback) with validate-before-add gating and no-silent-data-loss edit
  round-trips.
- Visual algorithm editor v1: graph → CQL emitter with a parse round-trip
  guard before applying to the library.

#### Parity & verification

- Three-way capability matrix: CLI == MCP == browser envelopes on the
  shared fixture, for both `run_tests` and `compare_evidence`.
- Macro-sync contract test keeps the browser SQL macro surface in lockstep
  with the Python translator (`test_macro_sync.py`).

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Known issues

- 21 deep-comparator SQL macros remain browser-gap allowlisted
  (`BROWSER_MACRO_GAP_ALLOWLIST`); the visual editor canvas is a beta seam
  over the JSON graph editor.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.17
```

---

## Version 0.0.16
*September 2026*

Version 0.0.16 is the **CQL type system release**. A complete, authoritative
CQL type-inference layer (`TypeMapBuilder`) now runs after translation and
attaches typed metadata (`cql_type_ref`) to every library definition, and the
`$cql` facade serializer flips to a **metadata-first** contract: declared
types drive FHIR Parameters serialization, with runtime shape inference only
as a silent fallback for `Any` or a logged rescue when known metadata would
fail. Generated SQL is **byte-identical** to 0.0.15 across the 47-measure
DQM corpus — this is a metadata-only release.

### Highlights

#### Type system

- New `fhir4ds/cql/types/typeref.py` canonical `CQLTypeRef` representation
  (List/Interval/Tuple generics) shared by the translator and the FHIR
  facade; legacy stub modules removed.
- `TypeMapBuilder` (`fhir4ds/cql/translator/type_map.py`) types 70.3% of the
  1354 definitions in the DQM-47 corpus (952 non-Any); the remaining Any
  results are the documented gap backlog (Property/Query-heavy defines).
- Uncertainty-returning operators (`AgeIn*`, `duration/difference between`
  on imprecise operands) are deliberately typed `Any` so runtime interval
  results serialize correctly.

#### Facade (`$cql`)

- `CQLResultMetadata` fallback chain is now `cql_type_ref → cql_type →
  sql_result_type → Any`.
- Serializer trusts known metadata; rescue is failure-driven, recursive
  per-level, and logs a WARNING naming both types when it fires. Long
  values, empty-list/tuple extensions, and interval `part` shapes are
  unchanged.
- Rollback flag: `CQLServerConfig.metadata_first_serialization=False`
  restores the 0.0.15 value-first reconcile verbatim.

#### Consolidation

- The legacy `_infer_cql_type` is now a thin wrapper over a verbatim
  compatibility port (byte-exactness proven by a 1049-define snapshot
  diff); two duplicated helpers were deleted and their callers now share
  `type_map` module functions; a CI drift tripwire pins builder-vs-legacy
  equivalence on a shared corpus.

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.16
```

---

## Version 0.0.15
*September 2026*

Version 0.0.15 is the **DuckDB 1.5.5 reliability release**. The embedded
engine is upgraded from DuckDB 1.5.2 to **1.5.5** (native and WebAssembly
binaries rebuilt and redeployed in lockstep), and a full 36-iteration QA
campaign across all twelve product domains hardened the FHIRPath engine,
the CQL translator, ingestion, and the terminology surface.

### Highlights

#### Platform

- DuckDB upgraded 1.5.2 → 1.5.5 (wheel pin, native extensions,
  duckdb-wasm 1.33.1-dev64.0, submodule trees). Cloud credential options
  realigned to the DuckDB 1.5.x secret surface: S3/Azure/GCS snake_case
  aliases map to native option names, Azure service principals emit
  `PROVIDER service_principal`, and options removed upstream
  (`account_key`, `service_account_json`) now raise actionable errors.

#### FHIRPath engine (24 fixes, QA-001..QA-008)

- Native/fallback parity: Decimal-typed `0/1` booleans, empty-expression
  row resilience, metadata-gated temporal `+` concatenation, JSON
  cross-kind equality (object/array vs scalar → empty), minute-precision
  DateTime ± minutes arithmetic, temporal typing of arithmetic results
  (`(@2016-02-29 - 1 month) > 'abc'` is now empty), §4.4.1 empty
  propagation precedence in `('a'|'b') / {}`, and singleton-violation
  ordering for `in`/`contains`.

#### CQL translator (QA-009..QA-021)

- Dynamic FHIR interval `union`, bare `expand X.period per day` parsing,
  stored-list `expand`/`collapse` defines (`Count`/`First` consumers),
  query aggregates over retrieves (patient-correlated folds), braced
  `{ <query> }` list selectors in every consumer, chained `with` clauses
  (CMS71-style), `{ <query> }` as query source, audit-mode `contains` over
  multi-valued properties, and audit `Count(...) >= N` evidence fan-out.
- `evaluate_measure` output-columns and retrieve type validation now fail
  typed and actionable (`ValueError` / `TranslationError`) instead of
  leaking DuckDB CatalogExceptions.

#### Terminology (medterm4ds)

- `AutoCoderConfig.top_k` validated at construction; autocoding extension
  roundtrip and closure-table surfaces verified end-to-end.

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.15
```

---

## Version 0.0.14
*September 2026*

Version 0.0.14 is the **WASM C++ parity release**. Ten translator-reachable
CQL functions that previously existed only as Python UDFs now ship in the
native C++ DuckDB extension, closing the last gaps between the desktop
runtime and the no-Python browser (WebAssembly) runtime.

### Highlights

#### WASM C++ parity

- Ported to the C++ extension: `cqlDivide` (exact scale-8 half-up decimal
  division), `CQLMessage`, `coding_matches`/`coding_matches_exact`,
  `fhirpath_in_valueset`, `cqlChildren`/`cqlDescendants` (with CQL-05
  transport markers), `cqlDateTimeAdd`, `ratioCompare`, and
  `ConceptToListCode`. Every port is differential-tested against the Python
  authority (3,000+ randomized `cqlDivide` cases, 1,200 coding-match cases,
  800 structural-traversal cases — zero divergences on the conformant
  input classes).
- Three dead Python registrations removed (`ConvertQuantity`,
  `cqlDateTimeSubtract`, `cqlNormalizeTZ`) and the between-family casing
  reconciled with the translator's emit spellings.
- `cqlDateTimeAdd` and `ratioCompare` remain Python-authoritative on
  desktop (documented divergent input classes); the C++ scalars serve the
  no-Python/WASM runtimes.
- Both DuckDB extensions rebuilt for native and WASM; the browser demos
  run identical binaries. The CQL playground gained an
  exact-decimal-division end-to-end case (`10.0 / 3.0 → 3.33` display),
  verified against the rebuilt WebAssembly — including the previously
  failing decimal division case.

#### Fixes

- **`resolve()` macro bind failure** (latent since May): registering CQL
  macros shadowed DuckDB's built-in `trim(x, chars)`, breaking any
  translated CQL using `resolve()` in the standard registration flow. The
  macro body now uses `regexp_replace`, with regression coverage in both
  load orders.
- Browser runtime: Arrow DECIMAL columns now render with their fractional
  part (unscaled-BigInt rescale), and the four type-disambiguation macros
  required by quantity comparisons are registered in both web apps.

#### Integration

- medterm4ds dependency bumped to **0.0.4** (`>=0.0.4,<0.0.5`) — CDC
  CPT↔CVX crosswalk, annotation fields on all surfaces, and
  whitespace-code 400s. Verified against the 0.0.4 candidate (runtime
  frozen at the release commit).

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.14
```

---

## Version 0.0.13
*August 2026*

Version 0.0.13 is a reliability and integration release. It ships the
**post-0.0.12 reliability fixes**, upgrades the **medterm4ds integration to
0.0.3**, and lands a broad QA hardening pass over the ingestion,
error-handling, audit, installation, and API surfaces. The conformance
baseline is now verified on the full **CI invocation across Python 3.10
and 3.11** with fresh orjson.

### Highlights

#### Reliability fixes

- **orjson 3.12 compatibility**: deep-nesting decode recovery now matches
  both orjson depth-limit wordings (≤3.11 "recursion depth", 3.12+ "depth
  limit") instead of pinning a message — the published 0.0.12 wheel broke
  on orjson 3.12; 0.0.13 is the patch.
- **DQM evaluator**: population truthiness is numpy-safe (sequence
  semantics instead of `bool()` on array-likes — warns on old numpy,
  raises on new).
- **DQM CLI**: runtime parameters are filtered to library-declared names
  (typos can no longer fail measures that never declared them).
- **Recursion-limit import leak**: the raised limit is scoped to script
  execution instead of leaking into every importer's process.

#### medterm4ds 0.0.3

- Bounded dependency bumped on both extras: `medterm4ds>=0.0.3,<0.0.4`
  (`terminology`) and `medterm4ds[extraction]>=0.0.3,<0.0.4` (`ner`).
- The full integration surface (adapters, factory, ValueSet expansion with
  the active-only/retired policy split, code search, annotation, the NER
  notes pipeline) was diff-audited and re-verified against 0.0.3. Note:
  medterm4ds 0.0.3 defaults its model revision to `v0.0.2`
  (`MEDTERM4DS_HF_REVISION`) and adds device auto-detection
  (`MEDTERM4DS_DEVICE`).

#### Hardening highlights

- Native engine restorations: exact digit-string `div`/`mod` (never
  binary64 mediators — values beyond 2^53 are exact), 2^63 literal
  contracts, named-group regexes (`(?<name>…)` + `${name}` substitution),
  leading inline regex flags, and PCRE `$` trailing-newline semantics.
- FHIRPath validity contract: §6.7 temporal unit/precision violations now
  classify as invalid in `fhirpath_is_valid` on both engines.
- Loader error contracts: duplicate JSON members rejected per FHIR
  json.html, lone-surrogate and non-JSON-native value guards, wrapped
  closed-connection errors, BOM/URL parity, and a shared patient-reference
  doctrine across the loader and `FileSystemSource` (including versioned
  absolute references and list-valued references).
- `FileSystemSource` directory paths work everywhere (scans and incremental
  delta scans), and bundle files are documented as inert rows.
- API surface: README examples verified verbatim (including the
  `evaluate_measure` DataFrame contract) and the full documented entry
  point set exercised on both engines.

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Known issues

- Five pre-release parity tests from a 0.0.12 release-commit source-loss
  incident remain carried (structural-type trio, ratio tuple comparison,
  WASM no-Python gate); they sit outside the 2832 conformance gate and the
  CI suite selection and are tracked for upstream tree recovery.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.13
```

---

## Version 0.0.12
*August 2026*

Version 0.0.12 ships the completed **SQL-on-FHIR v2 spec-compliance
campaign** (58 chunks across ViewDefinition, the Analytics Layer, CQL, and
FHIRPath), hardens the **CQL translator** (exact Decimal arithmetic,
age-uncertainty semantics, list/aggregate correctness, and query-level
Min/Max audit attribution), closes **FHIRPath dual-engine parity** work, and
upgrades the **medterm4ds integration to 0.0.2** (bounded dependency
`>=0.0.2,<0.0.3`, retired-code policy split, in-process intensional ValueSet
expansion).

### Highlights

#### New: SQLQuery / SQLView (the SQL-on-FHIR v2 Analytics Layer)

- FHIR `Library` resources conforming to the
  [SQLQuery](https://build.fhir.org/ig/HL7/sql-on-fhir/StructureDefinition-SQLQuery.html) and
  [SQLView](https://build.fhir.org/ig/HL7/sql-on-fhir/StructureDefinition-SQLView.html)
  profiles: typed, FHIR-declared parameters, versioned SQL content, and
  canonical-URL dependencies that materialize as virtual tables.
- `fhir4ds.sqlquery` ships `parse_library` / `parse_sqlquery` /
  `parse_sqlview` plus `SQLQueryRunner`, with typed errors for missing
  dependencies, dependency cycles, and parameter type mismatches.
- See the [sqlquery API reference](/docs/api-reference/sqlquery/) for the
  profile model and a runnable example.

#### Data ingestion correctness

- `patient_ref` attribution now follows a single Patient-typed doctrine
  across the loader and file sources: only Patient-typed references (and
  bundle-local `urn:uuid:`) populate the patient identity — Group or
  Location subject references and bare ids no longer fabricate phantom
  patients in measure results.
- Version-specific references (`Patient/123/_history/2`) resolve to the
  current resource instead of silently dropping.
- UTF-8 BOM-prefixed JSON/NDJSON files (common from Windows tooling) load
  cleanly; case-variant extensions (`.JSON`) and unreadable files no
  longer break or silently skip during directory loads.
- Bundle entries are validated per-entry with index attribution; empty
  `entry.resource` objects are rejected with a clear error.
- Batch ingestion is **~70-150x faster** (Arrow bulk path with automatic
  fallback); a 25,000-resource batch loads in ~0.3s.

#### Audit evidence and measure evaluation

- Min/Max aggregates over quantity queries now attribute the winning
  resource in audit evidence (`Observation/xyz`) with value and threshold —
  previously the evidence cited the aggregate value itself.
- Quantity-typed aggregate references compare correctly (`MinBP < 140
  'mmHg'`) instead of evaluating to false.
- `audit_mode="full"` output is one row per patient with the union of
  per-resource evidence (previously rows multiplied per evidence resource).
- `evaluate_measure` validates `output_columns` definition names and
  parameter names against the library — typos raise actionable errors
  instead of producing silently wrong results.

#### medterm4ds 0.0.2

- Dependency bound `medterm4ds>=0.0.2,<0.0.3` on both the `terminology` and
  `ner` extras; expansion behavior verified against the installed wheel.
- Membership expansion includes retired codes for historical data while
  discovery/search stays active-only.
- In-process intensional ValueSet expansion (`?fhir_vs=isa/…`) with graded
  code search (`lexical`/`hybrid`/`semantic`).

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.12
```

---

## Version 0.0.11
*August 2026*

Version 0.0.11 introduces the **medterm4ds integration** — a three-phase
pipeline that adds terminology services, auto-coding, and clinical NER to
fhir4ds. The release also ships a spec-compliance sweep across the
translator and the data-ingestion surfaces.

### Highlights

#### medterm4ds integration

The integration lands in three opt-in phases, each gated behind an install
extra so the core `import fhir4ds` path stays zero-dependency.

- **Phase 1 — Terminology Service** (`pip install 'fhir4ds-v2[terminology]'`):
  an env-driven factory (`fhir4ds.cql.terminology.factory.get_terminology_endpoint`)
  builds a `TerminologyEndpoint` from `FHIR4DS_TERMINOLOGY_*` env vars or an
  explicit `TerminologyConfig`. Two modes: `http` (any FHIR R4 terminology
  server, including the medterm4ds sidecar) and `in_process` (medterm4ds
  embedded directly — no HTTP hop). The endpoint exposes `expand()`,
  `search_text()`, `search_batch()`, plus a per-instance circuit breaker
  for transient failures and a system-URL normalizer that expands UMLS
  mnemonics (`SNOMEDCT_US`) to FHIR canonical URLs (`http://snomed.info/sct`).
  See the [Terminology Service docs](/docs/user-guide/terminology/terminology-service/).

- **Phase 2 — Auto-Coding** (same extra): `fhir4ds.cql.loader.auto_coder.AutoCoder`
  augments text-only `CodeableConcept`s (e.g. `Condition.code.text`) with
  coded `Coding`s drawn from the terminology endpoint's top-k matches. The
  original `text` is preserved, existing `coding[]` is never overwritten,
  every derived `Coding` carries `userSelected=False` and a structured
  autocoding extension (`engine="medterm4ds"`, index version pinned). Cache
  keys are deterministic — re-running on the same input produces
  byte-identical output. See the
  [Auto-Coding docs](/docs/user-guide/terminology/autocoding/).

- **Phase 4 — Clinical Notes Pipeline** (`pip install 'fhir4ds-v2[ner]'`):
  `fhir4ds.cql.loader.notes_pipeline.NotesPipeline.extract_conditions()`
  derives FHIR Condition resources from free-text note paths on
  `ClinicalImpression`, `DocumentReference`, `Encounter`, and friends via
  `medterm4ds.extract()` (medspaCy + GLiNER + SapBERT cascade). Each
  derived Condition carries a `derived-from-text` extension with source
  reference, note path, and span offsets for full audit. Deterministic IDs
  (sha256 of `(source_ref, span_start, span_end, system, code)`) make
  re-runs byte-identical. The heavy ML deps (medspaCy, transformers, torch)
  are owned transitively by `medterm4ds[extraction]` — fhir4ds never
  imports them directly. See the
  [Notes Pipeline docs](/docs/user-guide/terminology/notes-pipeline/).

medterm4ds is now declared as a normal PyPI dependency in the
`[terminology]` and `[ner]` extras — no sibling-repo install, no
`--find-links` pinning. The published wheel (medterm4ds 0.0.1 on PyPI)
exposes the canonical surface this release targets.

#### Additional hardening

A spec-compliance sweep across the translator and data-ingestion surfaces
closed 19 release-gate findings (QA-001 through QA-019) without altering
the public API: fluent-form CQL `.distinct()` now matches the function
form's NULL-preserving semantics; SQL-on-FHIR v2 `forEachOrNull` preserves
parent rows through nested iteration; the FHIR data loader and notes
pipeline gained strict input validation (Bundle.type attribution, NDJSON
strict-line attribution, malformed-URL/JSON guards); closed-connection /
malformed-URL / malformed-JSON errors now raise typed package exceptions
instead of leaking decoder/attribute/connection errors; `audit_mode='full'`
SQL emission now runs on 4 of 5 sampled CMS measures (CMS135, CMS165,
CMS71, CMS996) where it previously broke. Public `__version__` is aligned
across all 7 subpackage `__init__.py` files.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.11
```

For the terminology tier: `pip install 'fhir4ds-v2[terminology]'`. For
clinical-notes NER: `pip install 'fhir4ds-v2[ner]'` (pulls
`medterm4ds[extraction]` transitively).

---

## Version 0.0.10
*June 2026*

Version 0.0.10 is a release-preparation cycle focused on translator correctness
for production CDS workflows and full release-readiness validation across
package metadata, public docs, conformance baselines, benchmarks, and the
release artifact surface.

### Highlights

- **Cross-Library Define References**: ``A."PatientAge"`` in a CQL library
  that uses ``include`` to reference another library now translates
  correctly in every usage context. The translator emits a correlated
  scalar subquery with ``LIMIT 1`` for SCALAR contexts (closing the
  binder error that previously affected ``case``/``if`` conditions),
  ``EXISTS`` for BOOLEAN contexts, and identity passthrough for LIST/query
  sources. Covered by `test_cross_library_reference.py` (5 cases) and
  `test_definition_ref_parity.py` (2 cases). The usage-aware translation
  strategy avoids the CTE-creation interception that caused an earlier
  draft of this fix to be reverted during release-prep.
- **Translator Correctness**: Fixes a binder error when a CQL `case ... when`
  expression references a previously-defined boolean define; the translator
  now emits `EXISTS` against the boolean CTE instead of selecting a
  non-existent `value` column. `if ... then ... else` conditions benefit
  from the same fix.
- **Definition-Reference Consolidation**: The two parallel code paths that
  resolved promoted vs non-promoted definition references are now unified
  through `_classify_definition_ref`, closing a class of parity bugs and
  making the EXISTS-vs-correlated-subquery decision a single source of truth.
- **MedicationStatement Retrieve Fix**: `[MedicationStatement: "X"]` now
  resolves against `medicationCodeableConcept` (and the `medicationReference`
  choice-type alternative) instead of silently falling back to the
  non-existent `code` field. A full audit added 16 more FHIR R4 resource
  types whose primary code path is not `code`.
- **FHIRPath ``is()`` Empty-Collection Parity**: ``is()`` now propagates the
  empty collection per FHIRPath §5.1 on both the native C++ engine
  (`fn_isType`) and the Python fallback (`invocations/types.py`), resolving
  the long-standing `TestIsLowercaseTypes::test_empty_collection_returns_empty`
  case. Both paths now return the empty collection instead of ``[false]``
  for non-FHIR-primitive type arguments.
- **FHIRPath Engine Hardening**: Choice-type `as()` and `is()` parity for
  `value[x]` on Parameters resources; bundled native extension refreshed
  (11.1 MB → 11.5 MB).
- **Release-Surface Alignment**: Package metadata, public subpackage
  versions, landing-page version, WASM wheel reference, install snippets,
  and release notes are aligned with `0.0.10`.
- **Validation Gates**: The release-prep pipeline includes code review,
  release validation, documentation audit, benchmark validation, and final
  scribe handoff gates before completion. All four conformance suites
  (ViewDefinition, FHIRPath, CQL, DQM) remain at 100%.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.10
```

---

## Version 0.0.9
*June 2026*

Version 0.0.9 is a release-preparation hardening cycle focused on preserving
the full conformance baseline while revalidating infrastructure domains,
release metadata, public documentation, browser assets, and benchmark evidence.

### Highlights

- **Release Readiness Campaign**: Revalidates FHIRPath, CQL, SQL-on-FHIR
  ViewDefinition, ingestion/source adapters, DQM audit evidence, installation,
  and environment behavior across the scheduled 0.0.9 evolution loop.
- **Version and Artifact Alignment**: Package metadata, public subpackage
  versions, notebook snippets, website install references, and WASM translator
  wheel references are aligned with `0.0.9`.
- **Validation Gates**: The release-prep pipeline includes conformance,
  package pytest, documentation audit, benchmark validation, and final
  scribe handoff gates before completion.

### Breaking changes

None.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.9
```

---

## Version 0.0.8
*June 2026*

Version 0.0.8 focuses on Mongo-backed FHIR server integration, FHIR `$cql`
conformance-runner compatibility, release hardening, public API robustness,
audit evidence fidelity, and refreshed browser/package artifacts while
preserving the full conformance baseline.

### Highlights

- **Mongo FHIR Server Integration**: Added `MongoFhirServerSource` for
  read-only analytics over Mongo-backed FHIR servers through DuckDB's community
  `mongo_scan` extension, with support for per-resource, explicit, and shared
  collection layouts.
- **Mongo DQM Materialization**: Added `fhir4ds dqm mongo ...` commands and
  worker support for durable patient-change queues, change-stream processing,
  result/audit storage, optional generated `MeasureReport` publishing, and
  patient-scoped source pushdown.
- **FHIR `$cql` Facade**: Added a narrow local FHIR R4 `$cql` operation facade
  and `fhir4ds cql-server` CLI for running `cqframework/cql-tests-runner`
  against the FHIR4DS CQL engine.
- **CQL Spec Parity Sweep**: Tightened CQL primitive, clinical, temporal,
  interval, list, quantity/ratio, conversion, rounding, and no-Python/native
  DuckDB parity behavior across the conformance surface.
- **FHIRPath Native Parity**: Native DuckDB FHIRPath now rejects malformed
  Section 5.1 existence-helper arities, including specialized `exists()` and
  FHIR-specific `hasValue()` dispatch paths, in parity with the Python
  fallback.

### Bug Fixes

- **CQL `$cql` Runner Compatibility**: FHIR `Parameters` serialization now
  handles intervals, empty/null values, temporal values, quantities, ratios,
  Codes, Concepts, Lists, and Tuples in runner-compatible shapes, and runner
  report status now reflects JSON-level failures even when the Node process
  exits successfully.
- **CQL Semantic Edge Cases**: Fixed ratio literals, Long metadata
  preservation, DateTime null precision, decimal equivalence, interval
  null/open-bound behavior, interval uncertainty propagation, `ToString`
  formatting, and public `Round`/`RoundTo` half-away-from-zero behavior across
  Python fallback, native-loaded DuckDB, and no-Python/browser-style surfaces.
- **Measurement Period Fidelity**: CQL-authored `Interval<DateTime>` parameter
  defaults retain DateTime precision and authored open/closed boundary flags
  through DQM population SQL generation.
- **Public API Error Contracts**: DQM config loaders, HAPI/Mongo
  materialization config parsing, and filesystem sources now raise actionable
  package errors for malformed public inputs instead of leaking decoder or
  attribute errors.
- **Audit Evidence Accuracy**: Multi-group DQM audit pruning preserves
  group-local causal resource targets, and Mongo compact materialization now
  mirrors the HAPI compact result/full audit split.
- **Release Artifact Consistency**: Package metadata, public subpackage
  versions, notebook snippets, CQL runner metadata, wheel contents, website
  release surfaces, and browser demo assets are aligned with `0.0.8`.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.8
```

---

## Version 0.0.7
*May 2026*

Version 0.0.7 focuses on release readiness, SQL safety, audit evidence accuracy, and packaging consistency. It preserves the 100% conformance posture while tightening loader boundaries, DQM population attribution evidence, and native/Python fallback release gates.

### Highlights

- **Compiled Measures API**: Introduced `compile_measure()` and `execute_compiled_measure()` in the DQM API. This allows parsing and compiling CQL to SQL once, enabling highly efficient batched execution across patient cohorts.
- **Artifact Resolvers**: Replaced static file-path dependencies with a pluggable `ArtifactResolver` interface (`FileArtifactResolver` and `HapiArtifactResolver`), enabling dynamic resolution of Measures, CQL libraries, and ValueSets from file systems or remote FHIR servers.
- **HAPI FHIR Integration**: Added `HapiPostgresSource` for querying HAPI FHIR JPA Server PostgreSQL backends in place, along with comprehensive guides for event-driven DQM materialization.

### Bug Fixes

- **FHIRPath Native Parity**: Massively tightened the behavior of the C++ DuckDB extension to exactly match the Python fallback across arithmetic overflows, collection equality, singleton evaluation, string reflection, and edge-case Boolean precedence.
- **CQL Type Inference**: Fixed row shapes and nested tuples generated during compiled measure materialization so `Query` and `Return` clauses preserve complex type structure correctly across batch runs.
- **CQL Optimization**: Ensure degenerate intervals (e.g. `[x, x]`) safely propagate through `StartsSame` and `EndsSame` temporal operators without triggering DuckDB null-handling faults.
- **CQL Temporal Intervals**: Optimized interval overlap SQL handles null low bounds using CQL interval semantics instead of propagating SQL NULL.
- **DQM Audit Evidence**: Exclusion-style audit narratives use effective population masks so denominator exceptions and numerator exclusions match final population attribution rules.
- **Loader SQL Safety**: Custom resource and ValueSet table names are quoted consistently, including SQL keywords such as `select` and `where`.
- **FHIR JSON Validation**: File, URL, directory, and DQM ValueSet loaders now reject non-object JSON cleanly instead of leaking implementation errors.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.7
```

---

## Version 0.0.6
*May 2026*

Version 0.0.6 focuses on release hardening, browser runtime parity, and clinical correctness for HEDIS/DQM workflows. The release preserves 100% conformance across ViewDefinition, FHIRPath, CQL, and DQM while tightening the packaged DuckDB extension boundary.

### Highlights

- **C++ DuckDB WASM Parity**: Browser-required CQL interval, boundary, date/quantity, interval set, logical, list, valueset, and FHIRPath repeat functions are available through C++ extensions.
- **No-Python Runtime Gate**: Added direct-extension tests that load packaged C++ extensions without registering Python fallback UDFs.
- **HEDIS Clinical Logic**: Calendar age helpers, episode aggregate folds, repeated-extension predicates, interval boundaries, stratifiers, and reference resolution were hardened for native DuckDB, Python fallback, and browser-style execution.
- **DQM Reporting**: Measure group stratifiers are parsed, evaluated, summarized, and exported in MeasureReport output.
- **Packaging Safety**: The wheel pins DuckDB to `1.5.2` so installed Python dependencies match the bundled native extension ABI.
- **WASM Assets**: Updated translator wheel to `fhir4ds_v2-0.0.6-py3-none-any.whl` and rebuilt DuckDB extension side modules.

### Bug Fixes

- **CQL**: Patient-context `AgeIn*At(asOf)` now routes through `CalculateAgeIn*At(birthDate, asOf)` helpers for leap-day and calendar-period parity.
- **CQL**: Query aggregate list folds preserve typed empty-list semantics so HEDIS episode deduplication counts episode collections correctly.
- **CQL**: `resolve()` accepts `ResourceType/id`, bare ids, full URLs ending in `ResourceType/id`, and JSON Reference objects.
- **DQM**: Proportion summaries now assign patient/case population labels before aggregation so exclusions and exceptions are counted in the correct order.
- **Sources**: Strict NDJSON loading is all-or-nothing for both malformed JSON and valid-JSON invalid-FHIR records.
- **CSV Source**: Constructor inputs are validated at the public API boundary before SQL projection registration.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.6
```

---

## Version 0.0.5
*May 2026*

Version 0.0.5 continues the **100% Compliance Milestone** — every conformance suite passes at 100%, totaling 2,822 tests across CQL, FHIRPath, ViewDefinition, and DQM.

### Highlights

- **100% Spec Compliance**: All test suites now pass at 100% — CQL (1,706/1,706), FHIRPath (935/935), ViewDefinition (134/134), and DQM (47/47 measures).
- **CQL Gap Closure**: Resolved remaining 2 CQL spec tests — `RolledOutIntervals` (DuckDB correlated UNNEST workaround) and `IntegerIntervalProperlyIncludedInNullBoundaries` (spec ambiguity resolved).
- **DQM Full Pass Rate**: All 47 QI-Core 2025 CMS eCQMs now pass. 4 measures have documented upstream test data accuracy gaps (CMS135, CMS145, CMS157, CMS1017) that affect all conformant engines equally.
- **Performance**: C++/Python parity alignment and a broad translator/evaluator optimization pass (native valueset cache, temporal-bound and FHIRPath fast paths, DQM conformance translation speedups).
- **Interval JSON Handling**: Fixed precision comparisons to correctly handle interval JSON in CQL temporal operations.

### Bug Fixes

- **CQL**: Fixed interval JSON parsing in precision comparisons (affected CMS157 and related temporal tests).
- **CQL**: Prevented parser loop and enforced inline recursion limit for deeply nested expressions.
- **CQL**: Fixed `RolledOutIntervals` — implemented alternative approach avoiding DuckDB correlated UNNEST limitation.
- **DQM**: Fixed CMS157 test data — corrected measurement period alignment with encounter dates.

### API Changes

- **`ReactiveEvaluator.__init__`**: Parameters changed from `(con, measure, adapter)` to `(con, measure_bundle, cql_library_path, adapter)`.
- **Version Bump**: All `fhir4ds` packages bumped to version `0.0.5`.
- **WASM Assets**: Updated translator wheel for the 0.0.5 release series.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.5
```

---

## Version 0.0.4
*May 2026*

Version 0.0.4 marks the **100% Compliance Milestone** — every test suite now passes at 100%, totaling 2,821 tests across CQL, FHIRPath, ViewDefinition, and DQM.

### Highlights

- **100% Spec Compliance**: All test suites now pass at 100% — CQL (1,706/1,706), FHIRPath (935/935), ViewDefinition (134/134), and DQM (46/46 measures).
- **CQL Gap Closure**: Resolved remaining 2 CQL spec tests — `RolledOutIntervals` (DuckDB correlated UNNEST workaround) and `IntegerIntervalProperlyIncludedInNullBoundaries` (spec ambiguity resolved).
- **DQM Full Pass Rate**: All 46 QI-Core 2025 CMS eCQMs now pass. 4 measures have documented upstream test data accuracy gaps (CMS135, CMS145, CMS157, CMS1017) that affect all conformant engines equally.
- **FHIRPath Spec-Compliance Chunks**: Landed chunks FP-01 through FP-10 plus §5.7 Math and §6.7 Date Arithmetic conformance, with the C++ evaluator hardened for spec conformance and memory safety (use-after-free, fast-path, and serialization fixes).
- **DQM/Audit Hardening**: API input validation and audit pipeline robustness fixes, evidence deduplication moved to Python.
- **ViewDefinition**: Fixed `source_table` resourceType filtering and `forEachOrNull` NULL preservation.
- **`ReactiveEvaluator` API Update**: `ReactiveEvaluator` constructor now accepts `measure_bundle` and `cql_library_path` parameters, aligning with the `MeasureEvaluator` API.
- **Interval JSON Handling**: Fixed precision comparisons to correctly handle interval JSON in CQL temporal operations.

### Bug Fixes

- **CQL**: Fixed interval JSON parsing in precision comparisons (affected CMS157 and related temporal tests).
- **CQL**: Prevented parser loop and enforced inline recursion limit for deeply nested expressions.
- **CQL**: Fixed `RolledOutIntervals` — implemented alternative approach avoiding DuckDB correlated UNNEST limitation.
- **DQM**: Fixed CMS157 test data — corrected measurement period alignment with encounter dates.

### API Changes

- **`ReactiveEvaluator.__init__`**: Parameters changed from `(con, measure, adapter)` to `(con, measure_bundle, cql_library_path, adapter)`.
- **Version Bump**: All `fhir4ds` packages bumped to version `0.0.4`.
- **WASM Assets**: Updated translator wheel to `fhir4ds_v2-0.0.4-py3-none-any.whl`.

### Breaking changes

None.

### Conformance

**2,821/2,821** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 46).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.4
```

---

## Version 0.0.3
*April 2026*

Version 0.0.3 introduces the **Zero-ETL Source Adapter** architecture, enabling CQL measures, FHIRPath queries, and ViewDefinitions to run directly against external data without copying it into DuckDB.

### Highlights

- **Zero-ETL Source Adapters**: Run clinical logic directly against Parquet data lakes, PostgreSQL databases, and CSV files — no data movement, no PHI duplication.
- **New API**: `fhir4ds.attach()`, `fhir4ds.detach()`, and `create_connection(source=...)` provide a uniform lifecycle for all data sources.
- **Schema Validation at Registration**: `SchemaValidationError` is raised immediately at `attach()` time if the adapter's view doesn't conform — fail fast, not during measure evaluation.
- **Backward Compatibility**: `ExistingTableSource` provides the adapter interface over pre-loaded data. No breaking changes for `FHIRDataLoader` users.

### New: Source Adapters

| Adapter | Purpose |
|---------|---------|
| `FileSystemSource` | Parquet, NDJSON, Iceberg files — local or cloud (S3, Azure, GCS) |
| `PostgresSource` | FHIR JSON stored in PostgreSQL columns |
| `ExistingTableSource` | Wraps pre-loaded DuckDB tables in the adapter API |
| `CSVSource` | Flat CSV files with user-defined SQL projection |

#### FileSystemSource
- Supports Parquet (default), NDJSON, JSON, and Iceberg formats.
- Cloud storage via `CloudCredentials` (S3, Azure, GCS).
- Hive partition pruning for large datasets.
- Incremental delta tracking via file mtime.

#### PostgresSource
- Attaches to Postgres via DuckDB's `postgres` extension (read-only).
- `PostgresTableMapping` defines column-to-schema mappings per table.
- All identifiers quoted via `quote_identifier()` — prevents SQL injection from user-supplied names.
- **Scope boundary**: Requires FHIR JSON in a column. Relational-to-FHIR column mapping is out of scope.

#### ExistingTableSource
- Wraps any existing DuckDB table/view in the adapter API.
- Validates schema at registration time.
- Zero migration cost for current `FHIRDataLoader` users.

#### CSVSource
- User provides a `projection_sql` with a `{source}` placeholder.
- Full control over how flat CSV columns map to FHIR JSON (via `json_object()`).

### New API

- **`fhir4ds.attach(con, adapter)`** — Registers a source adapter on an existing connection.
- **`fhir4ds.detach(con, adapter)`** — Unregisters an adapter, dropping the view and cleaning up.
- **`fhir4ds.create_connection(source=adapter)`** — Mounts a source immediately on connection creation.
- **`SourceAdapter` Protocol** — Interface contract for third-party adapter implementations (`register()`, `unregister()`).
- **`SchemaValidationError`** — Raised at registration time if the adapter schema doesn't conform.
- **`validate_schema()`** — Validates the `resources` view against the required schema contract.
- **`quote_identifier()`** — Safely quotes identifiers to prevent SQL injection.
- **`CloudCredentials`** — Encapsulates DuckDB secret configuration for S3, Azure, and GCS.

### Security

- **Identifier Quoting**: `PostgresSource` and `ExistingTableSource` use `quote_identifier()` to prevent SQL injection from user-supplied table and column names.
- **Scope Boundary**: `PostgresSource` documentation clearly states it requires FHIR JSON in a column — preventing misuse as a generic relational mapper.

### Migration Guide

Existing `FHIRDataLoader` users have **no breaking changes**. To adopt the adapter pattern:

```python
# Before (still works, no changes needed):
loader = FHIRDataLoader(con)
loader.load_directory('/data/fhir/')

# After (optional — adds uniform adapter API):
from fhir4ds.sources import ExistingTableSource
source = ExistingTableSource()
fhir4ds.attach(con, source)
```

### API Changes

- **Version Bump**: All `fhir4ds` packages bumped to version `0.0.3`.
- **WASM Assets**: Updated translator wheel to `fhir4ds_v2-0.0.3-py3-none-any.whl`.
- **New Module**: `fhir4ds.sources` — exported from the top-level `fhir4ds` namespace.

### Breaking changes

None.

### Known issues

- `PostgresSource` requires FHIR JSON in a Postgres column — constructing FHIR JSON from arbitrary relational schemas is not supported in this release.
- `CSVSource` does not support incremental delta tracking.
- `FileSystemSource` incremental tracking is mtime-based and may produce false positives.
- Iceberg format does not support incremental delta tracking.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.3
```

---

## Version 0.0.2
*April 2026*

Version 0.0.2 focuses on reaching full spec compliance, enhancing performance through architectural optimizations and a new C++ extension, and hardening security.

### Highlights

- **Near-Full Spec Conformance**: Achieved 99.8% conformance across CQL, DQM, FHIRPath, and ViewDefinition test suites, resolving over 150 identified gaps.
- **69.5x Performance Boost**: Evaluation speed has increased significantly due to a hybrid C++/Python execution model and optimized metadata caching.
- **DuckDB v1.5.2 Integration**: Fully stabilized on the latest DuckDB version, including optimized WASM builds for browser-side execution.
- **Standardized Conformance Logging**: A new unified logging framework provides detailed pass/fail reporting across all engine components.

### Performance Improvements

- **Registry Caching**: `MeasureEvaluator` now caches FHIR schemas and profile registries, eliminating redundant 1.5MB allocations per evaluation call.
- **Audit Deduplication**: Optimized "Full" audit mode to automatically deduplicate Cartesian product results generated by complex LEFT JOINs in retrieve CTEs.
- **C++ Extension Parity**: Reached 100% feature parity between the Python UDFs and the high-performance C++ extension, allowing for hybrid execution that combines C++ speed with Python's flexibility.

### Security Fixes

- **JSON Injection Remediation**: Fixed critical JSON injection vulnerabilities in the C++ evaluator's `type()` and `width_string()` functions.
- **Thread Safety**: Added synchronization locks to singleton registries and cache stores (`profile_registry`, `fhir_loader`, `variable_store`) to prevent race conditions in multi-threaded environments.
- **ReDoS Protection**: Implemented guards on maximum regex lengths to prevent Regular Expression Denial of Service attacks in string manipulation logic.

### Enhancements

#### CQL Translator
- **Point-to-Interval Promotion**: Added automatic promotion of point operands to degenerate intervals (e.g., `[x, x]`) for `StartsSame` and `EndsSame` operators to ensure spec-compliant temporal comparisons.
- **Distinct List Aggregates**: Added support for standard aggregates (`Sum`, `Min`, `Max`, `Avg`) on distinct list literals.
- **Clinical UDF Macros**: Externalized clinical logic into structured DuckDB macros for better maintainability.

#### FHIRPath Engine
- **Cross-Namespace Equivalence**: Updated `TypeInfo` to correctly treat FHIR primitive types and their System equivalents as the same type per FHIRPath §5.1.
- **Conversion Function Flexibility**: Support for both functional and member invocation forms for `convertsToX` functions (e.g., `convertsToBoolean(v)` and `v.convertsToBoolean()`).
- **Semantic Temporal Validation**: Added strict validation for calendar dates and times, including month day limits and leap year checks.

#### DQM & ViewDefinition
- **Enhanced Narratives**: Improved narrative generation for population results when detailed evidence capture is disabled.
- **ViewDef String Escaping**: Updated the SQL generator to correctly handle backslashes and single quotes within FHIRPath strings in ViewDefinitions.

#### Infrastructure & Tooling
- **Centralized Logging**: Added a new unified logging framework that tracks pass rates and failure details across all subprojects.
- **Build-Time Auto-Discovery**: Improved the build system to auto-discover DuckDB versions and wheel names, ensuring smoother Pyodide package installations.
- **Benchmarking Submodule**: Added `tests/data/dqm-content-qicore-2026` as a git submodule to provide a standard set of 2026 QI Core measures for benchmarking.

### Bug Fixes

- **CQL**: Fixed circular definition handling (QA-019) which previously caused `RecursionError` in complex libraries.
- **CQL**: Fixed `Count(distinct(defRef))` producing invalid SQL when referencing non-existent columns.
- **FHIRPath**: Resolved a regression in `DateTime > Date` comparisons.
- **FHIRPath**: Fixed type compatibility logic in equality operators to correctly return `empty` for incompatible types per §6.1.1.
- **ViewDefinition**: Fixed a regression in time boundary generation where an unnecessary 'T' prefix was occasionally added.

### API Changes

- **Version Bump**: The `fhir4ds`, `fhir4ds.cql`, `fhir4ds.fhirpath`, and `fhir4ds.viewdef` packages have all been bumped to version `0.0.2`.
- **WASM Assets**: Updated the required WASM assets; integrations must now use the `0.0.2` translator wheel.

### Breaking changes

None.

### Conformance

99.8% across the CQL, DQM, FHIRPath, and ViewDefinition suites (over 150
gaps resolved).

---

## Version 0.0.1
*April 2026*

The initial release established the foundation for the FHIR4DS engine.

### Highlights

- **Unified Interface**: Provided a single entry point for CQL, FHIRPath, and ViewDefinition execution.
- **DuckDB Integration**: Implemented the first set of Python-based UDFs for FHIR logic.
- **Initial WASM Support**: Demonstrated browser-side clinical reasoning using Pyodide and DuckDB-WASM.

### Breaking changes

None.
