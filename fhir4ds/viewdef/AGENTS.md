# ViewDefinition Agent Notes

## SQLQuery composition steps (2026-10-27)

- OUTPUT-TABLE UNIQUENESS (2026-11-22, v0.0.26 D5 EXPLORER QA-D5E-001):
  `build_composition_plan` ends with a uniqueness check over every step's
  `table_sql` (view/union/sqlquery alike) raising a typed ValueError naming
  both owners. The stem/table normalizations map DISTINCT manifest keys onto
  one output table — stems `a-b-view` vs `a.b-view` both -> `a_b` (and
  `x-view-view` vs `x-view` both -> `x`, because `.replace("-view","")` is
  global); a single stem `fam-view` collides with union table `fam`; a
  SQLQuery table collides with a VD view. Pre-fix consequences: VD-vs-VD
  collisions silently last-wins (CREATE OR REPLACE shadows an earlier step —
  wrong rows, no error); union-vs-single had the single step (order 4)
  silently OVERWRITE the union table (order 3); sqlquery-vs-view created a
  SELF-REFERENTIAL view failing at select time with a raw DuckDB
  BinderException ("infinite recursion detected"). Pinned by
  `TestEvolV0026D5Explorer` (3 collision tests + non-colliding control incl.
  unicode stems + quoting-needing schema + sqlquery-over-union).
- LOW registry (D5 EXPLORER 2026-11-22, documented, no fix):
  - An orphan `projections` key (its stem consumed by a `materialize`
    override, or naming a table that never materializes) is SILENTLY
    ignored — no table, no error. Loud only if a SQLQuery happens to
    reference the never-created table (Catalog error).
  - The "nameless VDs are not join-resolvable by design" wording above is
    imprecise: `resolve_materialization_order` DOES resolve a `join.view`
    equal to a nameless VD's stem. A hyphenated stem then fails LOUD+typed
    at generation (strict identifier quoter); an identifier-safe stem
    (e.g. `tgt_view`) works end-to-end as a feature.
- RENDER PIPELINE SQLQUERY ORDERING (2026-11-22, v0.0.26 D5 HISTORIAN
  QA-D5H-002): `render_view_sqls` must NOT emit sqlquery steps, and
  `render_composition_ddl` must append their CREATE statements at the END
  (after unions/projection wrappers). A SQLQuery may read a union-family or
  projected table that only exists after the pass-2 DDL executes — emitting
  the CREATE in pass 1 Catalog-errors on the browser/render path while
  `run_composition` (plan order) succeeds. `build_composition_plan` embeds
  the decoded Library SQL in each sqlquery step (`step["sql"]`) so the pure
  renderer needs no vd_dir; a plan without it raises a typed ValueError.
  Pinned by `TestEvolV0026D5Historian::test_render_pipeline_sqlquery_over_union_parity`.
- MANIFEST VD-NAME IDENTITY (2026-11-22, v0.0.26 D5 HISTORIAN QA-D5H-001):
  `resolve_materialization_order` keys VD identity by `vd.name or stem`.
  VD `name` is 0..1 per the published SD — two nameless VDs previously
  crashed `build_composition_plan` with a raw KeyError (None-key collapse),
  and duplicate DECLARED names crashed identically. Nameless VDs now
  identify by stem (not join-resolvable by design); duplicate declared names
  raise a typed ValueError (ambiguous join.view resolution). Pinned by
  `TestEvolV0026D5Historian::test_nameless_vds_compose_and_duplicate_names_are_typed`.
- `_referenced_views` matches only UNQUOTED schema spellings
  (`omop.person`, `OMOP . "person"`); a quoted schema ref
  (`"My Schema".person`) is NOT seen, so the dependency is missed at
  planning. The failure mode is LOUD (DuckDB Catalog error at CREATE when
  the dep view does not exist yet) or benign on re-run (CREATE OR REPLACE
  converges) — never silently wrong rows. Manifests with quoting-needing
  schemas should keep SQL refs unquoted-schema where possible; tightening
  the regex needs a proper SQL tokenizer (deferred, LOW).

`manifest.sql_queries` maps a table to a SQLQuery `Library` under
`sqlqueries/`. The runner materializes its decoded `application/sql` body as
`CREATE OR REPLACE VIEW <schema>.<table> AS ...`, after the views it reads
(`<schema>.<name>` references in the SQL text, topologically ordered; cycles
and unknown references are typed errors). `render_view_sqls` includes these
steps so the browser creates them in the same pass. A table owns its shaping:
declaring a `projections` entry for a SQLQuery table raises, because the SQL
would then be hashed/defaulted twice. `viewdef` must not import `sqlquery`
(the dependency is one-way) — the Library content is decoded inline.

Every OMOP table now follows this shape: a `*-source-view.json` reshape
(no joins, carrying the map's code + system as `source_code` /
`source_system` staging columns) plus a `<table>-omop` SQLQuery that joins
`omop.omop_conceptmap`, assigns the integer keys and concept defaults, and
(for `drug_exposure`) unions the five arm views. `manifest.projections` and
`manifest.unions` are gone; `manifest.materialize` names the conceptmap
lookup and the five `drug_exposure__<arm>` views. The ViewDefinition
`joins` feature is still supported (and tested) but the library no longer
uses it.

Behaviour note: the old projection hashed columns unconditionally, so a
NULL `visit_occurrence_id` became `hash(NULL) & mask` — a fabricated key.
The SQLQuery hashes with a NULL guard, so optional foreign keys stay NULL.

- THE VIEWS EXTRACT AND THE QUERIES MAP (2026-12-08): a View reshapes a FHIR
  resource and nothing else — no `%*_uri` vocabulary constant and no OMOP
  type concept anywhere in the library. Type concepts live in the Queries
  (a CASE over the union's `src`, or the literal `32810`); vocabulary is the
  `vocabulary` CTE every reducing Query carries, and it is the priority
  REDUCTION's second key, not a per-table `source_system IN (...)` filter —
  crosswalk membership decides first, so a coding the map resolves wins
  whatever its system. Codings EXPLODE to one row per code, then reduce to
  one row per event (`ROW_NUMBER() OVER (PARTITION BY the event key)`), and
  `medication` resolves a `medication[x]` reference to the code it carries.
  The `vocabulary` CTE is RENDERED FROM `vocabulary.json` — there is no
  generator, so the five copies are hand-written and the drift gate is
  `tests/omop/test_manifest_contract.py::TestVocabularyJsonIsThePriorityTheQueriesUse`,
  which parses the CTEs back out of the SQL and compares them with the file
  in order. Change a priority on either side without the other and that test
  is the one that fails; the reducing set it gates is DERIVED from
  `manifest.sql_queries` ∩ "the SQL has `QUALIFY ROW_NUMBER`" (`reducing_queries()`),
  so a new reducing table is gated without editing a list.
- THE EVENT KEY EXCLUDES THE CODING COLUMNS (2026-12-09): a reducing Query
  partitions by the resource's own `id`, and an id-less row by the non-coding
  columns it projects (`COALESCE(id, 'no-id:' || ...)`). The exclusion is not
  an oversight — one event's own codings ARE what has to group together, and
  they differ in exactly those columns. The boundary that follows is
  DOCUMENTED AND ACCEPTED rather than hidden: two resources without an `id`
  that differ ONLY in their codings are indistinguishable to the key, so they
  reduce to ONE row carrying the priority winner's concept id and the other
  coding's concept is lost (multiplicity included). FHIR requires `id`
  (1..1), so valid FHIR cannot reach it; it is reachable only through a
  non-strict load into the resources table. Do not "fix" it by inventing an
  event ordinal: a `rowid` or `row_number()` over a source is not stable
  across the ViewDefinition/Query boundary (the Views have already exploded
  the codings and dropped the source row), so it would fabricate an identity
  rather than recover one. Pinned by
  `tests/omop/test_reduction_invariants.py::TestIdlessEventsAreNotCollapsed::test_two_idless_events_differing_only_in_their_codings_reduce_to_one_row`.
  Both web apps build their OMOP samples from THIS shipped library
  (`web/cql-cleanroom/scripts/build_omop_example.py`,
  `web/viewing-room/scripts/build_omop_compose_samples.py`), never from a
  divergent copy: a divergence layer in those generators means the browser
  runs a mapping the wheel does not ship. Do not reintroduce one.
- THE CDM COLUMN CONTRACTS THE LIBRARY OWNS, AND THE ONES IT REFUSES
  (v0.0.29 QA wave 2, QA-D05-001..007). Each of these is a deliberate answer,
  not an oversight; the manifest's `etl_assumptions` says the same thing for
  a consumer who reads data rather than code:
  - **`reference -> id` reads only WELL-FORMED, TARGET-TYPED references.**
    Every `person_id` / `visit_occurrence_id` / device column derives its id
    with ONE expression: `urn:uuid:{id}` (non-empty), or
    `^(https?://.*)?<Type>/[A-Za-z0-9.-]{1,64}(/_history/[A-Za-z0-9.-]{1,64})?$`
    with any `/_history/{vid}` stripped to the current id. A trailing slash, an
    empty segment, a bare id, or a reference to another resource type
    attributes NOTHING (`split('/').last()` did all four wrong and keyed the
    VERSION id of a versioned reference). This is the loader/adapter rule, not a
    new one: `FHIRDataLoader._extract_patient_ref` and
    `FileSystemSource._raw_fhir_patient_ref_sql` enforce the same grammar for the
    same reason, and `tests/omop/test_qa_v0029_d05.py` pins the forms that must
    attribute. Keep the three in lockstep; a view that is more permissive than
    the loader silently orphans events from `person`. The FHIRPath form has to
    avoid nested quantifiers (`([^/]+/)*`) — the shared ReDoS guard rejects them
    and the matcher then answers EMPTY, so the pattern is written `(https?://.*)?`.
  - **`person_id` is NULL for an id-less Patient.** DuckDB `hash(NULL)` is not
    NULL, so an unguarded hash gave every id-less Patient ONE fabricated primary
    key and doubled every person-level aggregate. `CASE WHEN person_source_value
    IS NULL THEN NULL ELSE hash(...) END`, exactly like the sibling foreign keys.
  - **`race_concept_id` / `ethnicity_concept_id` are 0, and the birth date parts
    are INTEGER.** Both race columns are `NOT NULL` in CDM 5.5 and FHIR R4
    Patient has no such element (the values live in the US Core omb-race /
    omb-ethnicity extensions), so the Queries emit the CDM's own unmapped value
    0. A path declared `integer` must EVALUATE to an Integer — the engine
    validates the declared type and raises `violates collection=false / declared
    type integer` on a VARCHAR — so the birth parts go through `.toInteger()`.
  - **The drug arm's `medicationReference` join is TARGET-TYPED too**
    (v0.0.29 second review, REV-011). The Queries' SQL form of the same rule is
    `urn:uuid:{id}` -> `regexp_replace(ref,'^urn:uuid:','')`, else
    `regexp_full_match(ref, '^(https?://.*)?Medication/[A-Za-z0-9.-]{1,64}(/_history/[A-Za-z0-9.-]{1,64})?$')`
    -> last segment with `/_history/...` stripped, else `NULL`. Taking the last
    path segment unconditionally (what the join did) resolved `Group/m1` or
    `Device/m1` to `Medication/m1`.
    GOTCHA that shaped the expression: on a `fhir4ds.create_connection()` the CQL
    `Substring` macro shadows DuckDB's native `substring` and is **0-based**, so
    `substring(ref, 10)` silently drops a character. Any shipped SQLQuery that
    must run on BOTH a registered connection and plain duckdb (the web apps)
    should use `regexp_replace`/`list_last` rather than `substring`.
  - **`drug_exposure_id` hashes `<src>||'/'||<id>`** (REV-012). The table unions
    five resource types, so hashing the bare `id` gave two events of different
    types the SAME primary key (`MedicationRequest/same-id` +
    `MedicationDispense/same-id` -> one repeated key). The partition key was
    already `(src, event_key)`; the surrogate now matches it. Changing it moves
    every `drug_exposure_id` value, which is why it is a `*_id`-only change: the
    keys are surrogates, and `tests/omop/test_rev011_rev012_drug_exposure.py`
    pins both the distinctness and the NULL-id guard.
  - **A CDM date column accepts the dateTime arm AND the Period arm** of a FHIR
    choice (`Period.start` for a start column, `Period.end` for an end column),
    the same fallback the drug arms always used for `effective[x]`. Age/Range/
    string arms stay NULL: they are not a date.
  - **The drug arm's date and datetime of the SAME fact must agree.** A
    MedicationRequest's `end_date` and `end_datetime` both read
    `dosageInstruction.timing.boundsPeriod.end` when it exists, both fall back to
    `authoredOn` otherwise. An edit that lands on one column only is the bug this
    pair was found with.
  - **`death.cause_source_value` is deliberately NULL**: FHIR records WHEN a
    patient died, never a cause; carrying the timestamp there duplicated
    `death_datetime` inside a `*_source_value` column.
  - **The `map` CTE reads `MIN(concept_id) FILTER (WHERE concept_id <> 0)`.** A
    plain `MIN` prefers an explicit 0 (OMOP's "No matching concept"), which the
    reduction's first ordering rule reads as UNRESOLVED, so a converter that
    emits a 0 row beside its real target lost every mapping for that code. A code
    whose ONLY row is 0 stays unresolved (concept 0 downstream), as before.
  - The vocabulary gate proves USE, not presence: `reduction_order_terms()`
    parses the `QUALIFY ROW_NUMBER` ORDER BY back out and requires the documented
    chain, and `reducing_queries()` derives over `sql_queries` + `analytics_queries`
    (the two maps are shaped differently: a CDM table -> Library name, and a
    Library name -> description). Deleting `vocabulary_priority NULLS LAST,` from
    one Query's ORDER BY is a gate failure (QA-D05-008).

## Known Fragile Areas

- ROOT-JOIN RIGHT/FULL OVER A SHARED SOURCE TABLE (2026-11-12, v0.0.23 D5
  HISTORIAN): the shared-table `resourceType` restriction defines the base
  RELATION, not a row filter. Emitting it as a `WHERE` predicate silently
  degrades `right`/`full` root joins to inner joins, because the rows those
  join types exist to preserve carry a NULL base resource and the predicate
  is then false. `_generate_single_resource` now wraps the source table in a
  filtered subquery and passes `base_type_filter_in_from=True`, which makes
  `_build_single_query` skip the WHERE predicate (both the flat and the
  pipelined-chain path). The flag is per-query generator state
  (`self._base_type_filter_in_from`, reset at the top of `generate()`) so
  union-branch builds inherit it and a reused `SQLGenerator` cannot leak it
  into a later ViewDefinition. When touching the shared-table filter, keep
  `TestRootJoinRightAndFullPreserveUnmatchedRows` green (right=2 / full=4 /
  inner=1 / left=2 rowsets).

- UNNEST LOWERING (2026-10-27, feat/unnest-cte-lowering): forEach/
  forEachOrNull/repeat lower to a PIPELINED SUBQUERY CHAIN, not correlated
  LATERAL joins (the lateral form is O(N x payload): DuckDB re-parses the
  full resource JSON per output row; 20k-element collections needed ~39 GB,
  50k+ OOMed, and the Viewing Room SQLQuery sample OOMed in-browser at the
  3.1 GiB DuckDB-WASM cap). Chain shape per iterator level: compute step
  `(SELECT src.*, TRY_CAST(fhirpath_json(<bind>, path) AS JSON[]) AS __js_N
  FROM <prev> AS src)` then expand step `(SELECT src.*, unnest(<elems>) AS
  <alias>, unnest(<idx>) AS <alias>__row_index FROM ...)`. DuckDB planner
  constraints that shaped the design (all verified on 1.5.5): (1) SELECT-form
  lateral subqueries decorrelate into LEFT_DELIM_JOIN+HASH_JOIN which
  REVERSES row order and re-evaluates per row — never reintroduce
  `CROSS JOIN LATERAL (SELECT ...)`; (2) a WHERE cannot reference UNNEST
  aliases defined in the same SELECT — level wheres wrap the expand step in
  a filter subquery; (3) a SELECT-list expression cannot reference an unnest
  alias defined in the same SELECT either — level COLUMN projections go in a
  settle subquery one level up, under private carried aliases (`__col_<name>`)
  that the outer projection re-aliases (per-level projection is load-bearing:
  projecting parent element expressions at the outer level re-parses parent
  payloads per child row — measured 12.6 s -> 0.19 s on nested 4x5k).
  Process(S,N) step 3 null semantics use CASE arrays (forEachOrNull empty ->
  `[NULL::JSON]`/`[0]::BIGINT[]`; nested-forEach-under-orn null-preserve via
  null_preserve_var CASE), NOT UNION ALL synthetic rows. unionAll null-row
  suppression applies at the alias-defining expand level
  (chain.suppress_aliases re-assembly), NOT by text-patching branch SQL.
  Primitives: `unnest(NULL::JSON[])` -> 0 rows (forEach empty = inner join);
  `unnest([NULL::JSON])` -> 1 NULL row; multi-unnest zips in lockstep incl.
  NULL slots; fhirpath_json filters JSON null elements AND returns SQL NULL
  for empty collections (udf.py) so both contracts hold through TRY_CAST.
  No-iterator VDs keep the legacy flat assembly; the deprecated union.py
  public compat surface keeps the lateral helpers (SOF-VD-08). Guards:
  tests/integration/test_unnest_large_collections.py (memory-capped 50k +
  nested + CI-safe 20k/10s smoke + parity pins). Second opinion (Gemini 4
  Argon) rejected both the LATERAL-zipped and MATERIALIZED-CTE designs;
  spot-check table + probes in .temp/qa/unnest-fix/.
- SOF-VD-10 HISTORIAN pass verified clean (2026-08-23), zero fixes. New
  pins from a fresh fetch of the official validator
  `FHIR/sql-on-fhir.js@main/sof-js/src/validate.js` (cached at
  `.temp/qa/sof_vd10_historian_2026_08_23/validate.js`) plus a full SD
  element/invariant dump: (1) constant items have NO
  `additionalProperties:false` in the official validator — unknown fields
  on a constant item are ACCEPTED (do not "tighten" this to match
  column/select/where; they genuinely differ). value[x] is a oneOf over 20
  typed fields: dual/missing/null value[x], valueInteger=1.5,
  valuePositiveInt=0, valueUnsignedInt=-1 are all rejected — matches
  official. (2) `valueInteger: 3.0` is rejected by fhir4ds but ACCEPTED by
  Ajv (`Number.isInteger(3.0)` is true) — intended stricter boundary per
  FHIR integer representation (no decimal point); do not loosen. (3) The
  2.0.0 SD snapshot has NO `select.where` and NO `select.repeat` elements;
  both are accepted per reference-validator/doctrine (SOF-VD-05/09) —
  re-confirmed, not drift. (4) validation-order: resource and select
  required-field errors surface before name/constant/iterator errors;
  deeply multi-fault VDs yield a single typed ParseError (no stacks).
  (5) `Constant.to_dict()` emits `decimal.Decimal` on the strict
  JSON-string parse path, so `json.dumps(vd.to_dict())` raises TypeError
  for decimal constants, and dict-input vs string-input parses give float
  vs Decimal (dataclass inequality across entry points). DEFERRED with
  doctrine: Decimal is the canonical lossless in-memory repr
  (parse_float=Decimal doctrine); callers serializing to JSON must use a
  Decimal-aware encoder; stdlib json cannot losslessly encode FHIR's
  18-digit decimals as a built-in. No production consumer today.
  Probes: `.temp/qa/sof_vd10_historian_2026_08_23/{probe,probe2}.py`
  (33+13 assertions, maximal-VD round-trip, dual-engine decimal constant).

- SOF-VD-10 SKEPTIC cross-cutting sweep verified clean (2026-08-23):
  re-verified the whole validation surface against a freshly fetched
  ig/2.0.0 StructureDefinition (saved at
  `.temp/qa/sof_vd10_skeptic_2026_08_23/sd-vd-v2.json`). Pins for future
  chunks: (1) sql-name has NO length cap in the SD — 65/300/1000-char names
  and SQL-keyword names (`select`) are VALID; do not add a length limit.
  (2) `ViewDefinition.profile` carries NO constraint in SD 2.0.0, and FHIR
  canonical is `<url>[|<version>[|<fragment>]]` with regex `\S*` — accepting
  `|` and `#` in profile arrays is spec-compliant (space rejection is the
  only normative lexical rule); cnl-1 on single-value `ViewDefinition.url` is
  WARNING severity per the official SD (FHIR/sql-on-fhir-v2
  StructureDefinition-ViewDefinition.xml element ViewDefinition.url,
  severity=warning; sql-on-fhir.js reference implementation does not check it
  at all) — `|`/`#` urls parse and round-trip; the warning is produced by
  `cnl1_url_warning` (types.py) from validate_view_definition (parser.py);
  whitespace stays a lexical `uri` error in `validate_canonical_string`.
  (3) sql-expressions in SD 2.0.0 is `(forEach|forEachOrNull).count()<=1`
  only — repeat is absent from the SD; fhir4ds' <=1-of-3 rule is the
  fixture-pinned superset (keep it). (4) expectError official fixtures
  (11/144) are asserted explicitly via `assert_spec_error_is_raised`
  (pytest.fail on acceptance) at generation and execution — the parse-level
  test intentionally tolerates either outcome because the error may surface
  at generation. (5) types.py validators raise plain ValueError; the strict
  parser boundary wraps them into typed ParseError, and direct-dataclass
  __post_init__ surfaces ValueError — acceptable because SQLOnFHIRError
  subclasses ValueError (SOF-VD-01); do not churn raise sites for this.
  Probes: `.temp/qa/sof_vd10_skeptic_2026_08_23/{probe,probe2}.py`
  (95 assertions, dual-engine execution parity).

- SOF-VD-09 SKEPTIC fresh rerun fixed (2026-08-23): `_parse_where`
  (`fhir4ds/viewdef/parser.py`) delegated wholly to the permissive
  `validate_where_conditions` convenience validator, so the strict official
  JSON boundary accepted non-array `where` (bare string, single object),
  list-of-string items, and where items with unknown extra keys. The official
  validator (FHIR/sql-on-fhir.js sof-js/src/validate.js) declares
  ViewDefinition.where as {type: array, items: {type: object, required:
  ['path'], additionalProperties: false, properties: {path, description}}},
  and FHIR JSON repeating (max="*") elements MUST be arrays. `_parse_where`
  now enforces that shape with typed ParseError; `validate_where_conditions`
  (types.py) intentionally remains permissive for direct-dataclass /
  serializer boundaries (SOF-VD-10 strict/permissive split). Regression class
  `TestWhereOfficialJsonShapePerSpecSofVd09Skeptic` in tests/unit/test_parser.py;
  three tests that encoded the string shorthand were updated. All other
  chunk behaviors re-verified conformant on BOTH engines (32-assertion probe
  `.temp/qa/sof_vd09_skeptic_2026_08_23/probe.py`): 0..* where AND semantics,
  false/empty/missing/non-boolean/multi-item exclusion via exact
  `fhirpath_json(...) = '[true]'`, description retention + null/numeric
  rejection, %constants in where incl. backtick %`name` (spaced names
  unreachable: Constant.name is sql-name-locked per SD), constants inside
  where() args, complex FHIRPath (exists/iif/where()/substring), root-scope
  preservation before top-level forEach rows, %resource/%rootResource in
  where, resourceType-filter composition. Post-fix: viewdef pytest 1216/1216,
  conformance 2832/2832.
- SOF-VD-05 SKEPTIC fresh rerun fixed (2026-08-23): `_parse_select`
  (`fhir4ds/viewdef/parser.py`) silently accepted unknown select-level fields
  (e.g. a FHIR StructureDefinition-style `contentReference` or a `columns`
  typo), dropping them and evaluating remaining columns in the parent context
  — silent wrong results. The official validator
  (`FHIR/sql-on-fhir.js sof-js/src/validate.js`) declares select items
  `additionalProperties:false` (column, select, unionAll, forEach,
  forEachOrNull, repeat), and neither SD 2.0.0 (releases) nor 3.0.0-ballot
  (main) defines any other select element. `_parse_select` now rejects unknown
  fields with a typed ParseError (allowlist keeps `where` per established
  select-level-where doctrine, SOF-VD-09). Same fix also parses `column` and
  nested `select` arrays with `require_non_empty=True` (validator minItems:1;
  unionAll/repeat already had their guards). Regression class
  `TestSelectUnknownFieldAndEmptyContainerRejectionPerSpecSofVd05Skeptic` in
  tests/unit/test_parser.py. Probe:
  `~/src/fhir4ds/.temp/qa/sof_vd05_skeptic/probe.py` (17 behavioral
  hypotheses + native/fallback parity — all nesting semantics verified
  conformant: child context = foci per item under parent iterators else
  parent $this; cross-join rowset composition; null-preserved rows with
  collection columns NULL; %rowIndex reset per level; nested where null-guard;
  %resource at depth; nested unionAll under non-iterator parent).
- SOF-VD-04 EXPLORER fixed (2026-08-23): `ColumnTag` (types.py) reused the
  whitespace-stripping `validate_required_string` — a doctrine correct for
  FHIRPath-bearing fields (column.path, where.path) but overreach for opaque tag
  metadata. The canonical v2 SD defines tag.name/tag.value as plain string 1..1
  with NO minLength, so whitespace-only values like ' ' are spec-valid and were
  wrongly rejected at parse. New `validate_tag_string` (non-empty, whitespace
  allowed) is now used at all three ColumnTag validation sites; regression test
  `test_column_tag_whitespace_only_strings_accepted` in tests/unit/test_parser.py.
  DOCTRINE: each field validator must encode its OWN SD constraint — never borrow
  strictness across semantically different field kinds. Also verified conformant
  this launch (native/fallback parity): mixed-type multi-value collections,
  nested collections in forEach/forEachOrNull, type-URI form matrix, 125-tag
  volume/duplicate/`ansi/type`/unicode/5KB round-trips, unionAll collection-flag
  mismatch rejection, collection on %constant paths, absent-field depth behavior.
- SOF-VD-02 EXPLORER fixed (2026-08-23): `generator.py:_path_supports_runtime_type_guard`
  classified the FHIRPath keyword literals `true`/`false` as simple navigation
  (they lexically match `_SIMPLE_FHIRPATH_NAV_RE`), sending bare boolean
  literal/constant columns (`column: [{name: flag, path: '%Flag'}] with
  valueBoolean) into the simple-path runtime type guard whose type-unset
  allowed set has only lowercase FHIR primitive names — `type().name` reports
  System `Boolean`, so the row was rejected as "non-primitive outputs require
  column.type". Spec: column.type is required only for non-primitive returns.
  Fix routes bare `true`/`false` to the expression complex guard; dual-engine
  regression tests in `tests/integration/test_duckdb.py::test_boolean_constant_column_without_type_*`.
- SOF-VD-02 SKEPTIC fixed (2026-08-23): `constants.py:resolve_constant` silently
  substituted integer64 constants outside the FHIRPath Integer (32-bit) literal
  range as bare numeric literals; BOTH engines (native + Python fallback) fold
  out-of-range literals to the empty collection with no error — silent NULL
  columns / filtered-out rows. Now raises typed `ConstantResolutionError` at
  resolution (and end-to-end via `SQLGenerator.generate`). Regression tests in
  `tests/unit/test_constants.py::TestInteger64Range`. Note: full 64-bit
  FHIRPath literal support would be net-new engine functionality (FP-chunk
  scope); the guard converts silent wrong results into an explicit error.
- SOF-VD-01 EXPLORER fixed (2026-08-23): `FHIR_VERSION_CODES` in
  `fhir4ds/viewdef/metadata.py` had been populated with only the 24
  top-level `[publication].[major]` codes of
  http://hl7.org/fhir/FHIR-version. The required binding
  http://hl7.org/fhir/ValueSet/FHIR-version includes the codesystem with
  NO filter, so every child concept is in scope: full versions
  (`4.0.1`, `4.3.0`, `5.0.0`, `6.0.0`, `1.0.2`, `0.0.82`), milestone
  suffixes (`4.3.0-cibuild`, `4.3.0-snapshot1`, `5.0.0-snapshot1..3`,
  `5.0.0-ballot`, `5.0.0-draft-final`, `6.0.0-ballot1..4`). The set now
  carries the full 60-code 6.0.0-ballot4 list. Warning for future
  refreshes: when re-deriving a FHIR value set, check whether the compose
  include uses a `filter` or `concept` list — an unfiltered codesystem
  include pulls ALL concepts including hierarchical children, and matching
  only parent codes silently inverts validity (the old test asserted
  `4.0.1` is INVALID). Also verified clean this launch (no action needed):
  resource case/whitespace/empty/unicode/long forms all rejected by the
  ResourceType binding; `profile` is informative (relative URLs, `|version`,
  urn, `#frag`, duplicates, 150 entries all parse and never filter rows);
  shared-table resourceType filter matches only top-level `$.resourceType`
  (contained and Bundle-entry-nested same-type resources excluded);
  `SQLGenerator` reuse across `generate()` calls rebinds
  `_current_resource_type` per call (no cross-view leakage in one DuckDB
  session); zero-row VDs yield [] through where/forEach; a VD declaring
  `fhirVersion: ["4.0"]` still evaluates R6-only paths (returns NULL,
  no filtering — informative semantics).

- §G-5 spec suite refresh (2026-08-11): Pulled current
  `FHIR/sql-on-fhir.js` tests/ snapshot (134 → 144 tests; 12 new
  `repeat.json` tests covering recursive-traversal + forEach + unionAll
  + constants + nested iteration). Four triage fixes landed:
  (1) `_split_top_level_union_all` and `_has_top_level_where` in
  `test_spec_compliance.py` are depth- and string-aware so generated SQL
  containing UNION ALL *inside* LATERAL subqueries (the SOF-VD-05 ARCH-003
  null-preservation pattern, used by `repeat` inside `forEachOrNull`) is
  not fragmented by the resourceType-filter adapter. Any future generator
  change that introduces top-level UNION ALL should re-verify both helpers.
  (2) `generator.generate_column_expr` wraps uncast `fhirpath_text(...)`
  calls in `NULLIF(..., '')` so an empty FHIRPath collection surfaces as
  NULL, not empty string (FHIRPath empty-collection semantics for
  non-collection columns; see fn_join spec tests). TRY_CAST paths already
  convert empty to NULL via the cast, so the wrap is only needed when no
  SQL cast applies. (3) `_allowed_actual_type_names` extends the `dateTime`
  compat set to `{DateTime, Date, String, dateTime, date, string}` and
  symmetrically extends `date` to accept `DateTime`, because FHIRPath
  boundary functions (`lowBoundary`/`highBoundary`) on date inputs
  legitimately return Date (a strict subtype of DateTime). See fn_boundary
  date lowBoundary/highBoundary spec tests. (4) `datetime.py:_time_boundary`
  preserves input-precision `second`/`ms` (match_list[2]/[3]) and only
  falls back to fill values for components below the input's precision;
  highBoundary of `12:34:00` now correctly yields `12:34:00.999` rather
  than `12:34:59.999`. Post-refresh: ViewDefinition spec 144/144,
  viewdef+fhirpath 2656/2656.
- SOF-VD-05 HISTORIAN iter 3 fixed (2026-07-05): `forEachOrNull`
  with a nested `forEach` was dropping the parent row when the outer
  collection was empty. Per SQL-on-FHIR v2 Process(S, N) algorithm step 3
  (https://build.fhir.org/ig/FHIR/sql-on-fhir-v2/StructureDefinition-ViewDefinition.html),
  when `foci` is empty and `forEachOrNull` is defined, the implementation
  MUST emit one row binding ALL columns from `ValidateColumns(V, [])` (including
  columns produced by nested `forEach` / nested `select`) to null. The
  generator already emitted `LEFT JOIN LATERAL` for the outer `forEachOrNull`
  to preserve the parent NULL row, but the inner `forEach` still emitted
  `CROSS JOIN LATERAL` which evaluated `fhirpath(NULL_alias, 'childPath')`
  -> empty collection -> CROSS JOIN with empty -> 0 rows -> the parent's
  preserved NULL row was eliminated. Fix in `fhir4ds/viewdef/generator.py`
  (`_process_selects` forEach branch threads `null_preserve_var`) and
  `fhir4ds/viewdef/unnest.py` (`generate_foreach_unnest` gains a
  `null_preserve_var` parameter). When set, the unnest subquery short-circuits
  the unnest when the enclosing forEachOrNull alias IS NULL (gating the
  VALUES row on `null_preserve_var IS NOT NULL`) and UNION ALLs a single
  synthetic NULL row produced only when the enclosing alias IS NULL. This
  preserves the parent NULL row ONLY when the enclosing forEachOrNull's foci
  is itself empty (Process(S, N) step 3), while keeping ordinary INNER JOIN
  semantics for non-empty wrapper foci (a contact with empty telecom is
  still dropped per Process(S, N) step 2). `_generate_single_resource` also
  tracks forEachOrNull unnest aliases across UNION ALL alternatives and
  suppresses the null row in non-first alternatives that share the same
  wrapper forEachOrNull path, so the spec's "emit one null row total" rule
  holds across union branches. Pre-existing test
  `test_nested_foreach_under_foreachornull_keeps_inner_semantics` was
  updated to reflect the spec-mandated `(patient-2, None)` row that the
  previous buggy behavior silently dropped. Three new regression tests in
  `TestForeachOrNullNestedForeachSpecSofVd05Historian` (B3a outer-empty,
  B3a outer-non-empty control, mixed partial-contact scenario). Post-fix:
  ViewDefinition pytest 1058/1058. Probe at
  `~/src/fhir4ds/fhir4ds-private/docs/prompts/.ai_loop/.temp/qa/iter3/probe_b3_simplified.py`.
  Keep coverage aligned when touching `generate_foreach_unnest` or
  `_generate_single_resource` UNION ALL handling.
- SOF-VD-05 HISTORIAN ARCH-003 follow-up (iter 3, 2026-07-05): the same
  parent-row-drop bug shape that QA-005 fixed for nested `forEach` also
  existed for nested `repeat` under an enclosing `forEachOrNull`.
  `generate_repeat_unnest` (`fhir4ds/viewdef/unnest.py`) emitted an
  unconditional CROSS JOIN LATERAL against `fhirpath_repeat`, which
  eliminated the parent's preserved NULL row when the outer
  forEachOrNull's foci was empty (Process(S, N) step 3 violation). Fix
  mirrors QA-005 exactly: `generate_repeat_unnest` gained a
  `null_preserve_var` parameter; when set, the source VALUES row is
  gated on `{null_preserve_var} IS NOT NULL` and a synthetic NULL row
  is UNION ALLed only when `{null_preserve_var} IS NULL`.
  `_process_selects` repeat branch (`fhir4ds/viewdef/generator.py`)
  threads `null_preserve_var` into the call. `_collect_foreachornull_paths`
  did NOT need extension because it tracks forEachOrNull *wrappers*
  (the dedup unit), not inner unnests; `repeat` is a consumer of the
  null-preserving var just like nested `forEach`. Three regression
  tests in `TestForeachOrNullNestedRepeatSpecSofVd05Architect`. Post-fix:
  ViewDefinition pytest 1061/1061. Probe at
  `~/src/fhir4ds/fhir4ds-private/docs/prompts/.ai_loop/.temp/qa/iter3/probe_arch003.py`.
- SOF-VD-04 SKEPTIC fresh rerun verified clean (2026-07-03): 38-assertion /
  10-battery hypothesis-driven probe targeted collection default false +
  bool-only invariant, multi-value non-collection error, type URI handling
  for primitive/non-primitive, type mismatch reporting, tag 0..* with
  required name/value, and `__post_init__` patterns. All 8 SKEPTIC
  hypotheses empirically rejected. Notable confirmations: `Column.__post_init__`
  (added by SOF-VD-03 SKEPTIC 2026-07-03) enforces all spec invariants at
  construction; `forEachOrNull` null-row correctly projects SQL NULL for
  child collection columns (preserves SOF-VD-05 HISTORIAN invariant); tags
  with whitespace-only name/value correctly rejected; non-collection multi-
  value path raises typed runtime error at execution. Two informational
  observations (not bugs): `_URI_RE = r"^\S*$"` matches empty string at the
  regex layer but `validate_optional_uri_string` guards before the regex;
  `ColumnType.normalize_name` strips the resource-type prefix for
  `URL#fragment` form (matches FHIR canonical URL semantics). Probe at
  `~/src/fhir4ds/.temp/qa/sof_vd04_skeptic_2026_07_03_fresh/probe.py`.
  Post-iteration: ViewDefinition pytest 1055/1055, full conformance
  2822/2822 (ViewDefinition 134/134, FHIRPath 935/935, CQL 1706/1706,
  DQM 47/47).
- SOF-VD-03 EXPLORER fresh rerun fixed (2026-07-03):
  `validate_required_string` at `fhir4ds/viewdef/types.py:47` only checked
  `not value`, which is True only for empty strings. It did not reject
  whitespace-only strings, so `column.path`, `select.forEach`,
  `select.forEachOrNull`, `where.path`, `column.tag.name`, and
  `column.tag.value` silently accepted whitespace-only values at
  construction/parse time. The malformed value propagated through
  `Column.__post_init__`, parser, `Select.to_dict`, and only surfaced at
  SQL generation with a misleading message ("FHIRPath expression must be a
  non-empty string" — even though the string was non-empty). Per spec,
  `column.path` / `forEach` / `forEachOrNull` / `where.path` are FHIRPath
  expressions, and FHIRPath §3 lexical grammar requires at least one
  expression token; whitespace-only strings are not valid FHIRPath
  expressions. Fix: tightened `validate_required_string` to also reject
  whitespace-only strings via `value.strip()`. This is the central choke
  point used by all the affected fields, so adding the check here fixes
  the entire class of pathological input at the model boundary instead of
  patching each caller individually. Regression class
  `TestWhitespaceFhirPathRejectionPerSpecSofVd03Explorer` in
  `test_parser.py` (22 tests). Post-fix: ViewDefinition pytest 1055/1055
  (was 1033), full conformance 2822/2822 unchanged. Probe at
  `~/src/fhir4ds/.temp/qa/sof_vd03_explorer_2026_07_03_fresh/probe.py`.
- SOF-VD-03 HISTORIAN fresh rerun fixed (2026-07-03):
  `parse_view_definition()` and `ViewDefinition.to_dict()` did not reject
  duplicate column names in the effective output schema, even though the
  SQL-on-FHIR v2 `ValidateColumns` algorithm step 2.1 throws "Column Already
  Defined" and the parser already enforced duplicate `Constant.name` at parse
  time. The duplicate was previously caught only by
  `SQLGenerator._validate_unique_output_names()` (strict, at generate) and
  `validate_view_definition()` (permissive warnings). Fix: added an
  effective-output-schema duplicate-name check in `parse_view_definition()`
  (parser.py, after the select-parsing loop) and in `ViewDefinition.to_dict()`
  (types.py, after each `select.to_dict()` validates container shapes). The
  helper counts each select's direct columns, nested select effective schemas,
  and only the first `unionAll` branch's effective schema (matching
  `SQLGenerator._collect_select_output_schema`), so legitimate matching
  unionAll branch schemas are not flagged. Regression class
  `TestDuplicateColumnNameRejectionPerSpecSofVd03Historian` in
  `test_parser.py` (9 tests). Two existing generator tests updated to assert
  the parser path now rejects. Post-fix: ViewDefinition pytest 1033/1033
  (was 1024), full conformance 2822/2822 unchanged. Probe at
  `~/src/fhir4ds/.temp/qa/sof_vd03_historian_2026_07_03_fresh/probe.py`.
- SOF-VD-03 SKEPTIC fresh rerun fixed (2026-07-03): The `Column` dataclass
  at `fhir4ds/viewdef/types.py:528` had a `__post_init__` that only validated
  `type` and `tag`, deferring `path`/`name`/`description`/`collection`
  validation to `to_dict()` and `SQLGenerator._validate_column_shape`. This
  was the same anti-pattern SOF-VD-02 SKEPTIC fixed for `Constant` on
  2026-07-03 — when a module has multiple spec-owning dataclasses, the
  newest or least-tested one will be missing the `__post_init__` invariant
  its siblings enforce. Direct construction silently accepted
  `Column(path='id', name='')`, `Column(path='', name='x')`,
  `Column(path='id', name='x', description=123)`,
  `Column(path='id', name='_bad')`, `Column(path='id', name='bad-name')`.
  Fix: `Column.__post_init__` at `fhir4ds/viewdef/types.py:546-575` now
  invokes `validate_column_fields(self.path, self.name, self.description)`
  and `validate_optional_boolean(self.collection, "Column.collection")` at
  the top of the method, before the existing type/tag conversion logic.
  Five existing tests that encoded the spec-violation deferral as expected
  behavior were updated to assert construction-time rejection. New
  regression class `TestDirectColumnValidationPerSpecSofVd03Skeptic` in
  `test_columns.py` (8 methods / 13 assertions). Post-fix: ViewDefinition
  pytest 1024/1024 (was 1005), full conformance 2822/2822 unchanged.
  Probe at `~/src/fhir4ds/.temp/qa/sof_vd03_skeptic_2026_07_03_fresh/probe.py`.
- SOF-VD-03 DEFERRED (2026-07-03): `ViewDefinition(select=[])` and
  `Select(...)` lack `__post_init__`, so direct construction with
  spec-invalid shapes (empty root select, non-array columns, etc.) defers
  to `to_dict()`/`generate()`. Per Minimal Footprint and the SOF-VD-02
  SKEPTIC precedent (only Constant was fixed; ViewDefinition/Select
  symmetry was left for a future iteration), this lower-priority symmetry
  concern is DEFERRED. The parser already enforces non-empty select via
  `_parse_select`, and direct dataclass construction with `select=[]` is
  rare. Future SOF-VD chunks adding spec-owning dataclasses should adopt
  the `__post_init__` pattern from the start.
- SOF-VD-02 EXPLORER iter 1 fresh rerun fixed (2026-07-03): The constant
  resolver at `fhir4ds/viewdef/constants.py:resolve_constants_in_path` had a
  silent precedence bug — it checked `if const_name in constants:` BEFORE
  consulting `FHIRPATH_BUILTIN_VARIABLES`. When a user authored a `Constant`
  whose `name` matched a FHIRPath built-in environment variable (`context`,
  `resource`, `rootResource`, `rowIndex`, `ucum`) and referenced `%<name>`
  in a FHIRPath expression, the user's value silently overrode the FHIR
  runtime variable. Per FHIRPath v3.0.0-ballot §"Environment variables",
  builtins are "set for all contexts" and MUST NOT be shadowable by user
  constants. Fix: reordered the resolver to consult `FHIRPATH_BUILTIN_VARIABLES`
  FIRST, preserving `%<name>` verbatim for runtime evaluation. The
  generator's `_validate_constants` (generator.py:1052) was already correct
  (treats builtins as always-defined) — only the resolver had drifted.
  Coverage: `TestBuiltinVariablePrecedencePerSpecSofVd02Explorer` class
  in `test_constants.py` (8 parametrized cases). Post-fix: ViewDefinition
  pytest 1005/1005 (was 997), full conformance 2822/2822 unchanged.
  Probe at `~/src/fhir4ds/.temp/qa/sof_vd02_explorer_2026_07_03_fresh/probe.py`.
- SOF-VD-02 HISTORIAN iter 1 fresh rerun verified clean (2026-07-03):
  7-battery / 141-assertion systematic spec-walkthrough probe confirmed
  all 10 golden-standard invariants for `ViewDefinition.constant` are
  preserved end-to-end (parser → from_dict → Constant → to_dict →
  SQLGenerator → DuckDB execution). All earlier SOF-VD-02
  SKEPTIC/HISTORIAN/EXPLORER fixes remain intact, including the
  2026-07-03 SKEPTIC fix that added `Constant.__post_init__` to enforce
  sql-name + value[x] allowlist uniformly. The supported primitive
  choice list (`CONSTANT_VALUE_TYPE_FIELDS`) matches the official spec's
  19 primitives exactly (no extra historical Coding/CodeableConcept).
  Built-in FHIRPath variables are canonically centralized in
  `constants.py:FHIRPATH_BUILTIN_VARIABLES` and shared by resolver + SQL
  generator. Substitution is FHIRPath-lexical (string literals and
  backtick identifiers not substituted), string values are properly
  escaped as FHIRPath single-quoted literals, and undefined user
  constants raise `ConstantResolutionError`. DuckDB execution parity
  native ↔ forced Python fallback confirmed with spec-expected results.
  Probe at
  `~/src/fhir4ds/.temp/qa/sof_vd02_historian_2026_07_03_fresh2/probe.py`.
  Post-iteration: ViewDefinition pytest 997/997, full conformance
  2822/2822 (ViewDefinition 134/134, FHIRPath 935/935, CQL 1706/1706,
  DQM 47/47).
- SOF-VD-02 SKEPTIC fresh rerun fixed (2026-07-03): The `Constant`
  dataclass at `fhir4ds/viewdef/types.py:687` was missing `__post_init__`,
  unlike sibling spec-owning dataclasses `Column`, `ColumnTag`, and
  `Join`. Direct construction accepted invalid `name` (sql-name
  violations) and unsupported `value_type` values (markdown, Coding,
  CodeableConcept, Address, etc.). The AGENTS.md SOF-VD-02 SKEPTIC
  fresh rerun (2026-05-31) invariant already required direct Constant
  validation, but the dataclass boundary was missed. Fix added
  `Constant.__post_init__` calling the canonical
  `validate_constant_fields(self.name, self.value, self.value_type)`
  helper, matching the pattern of sibling dataclasses. All four
  spec-owning viewdef dataclasses now consistently enforce invariants
  at construction. Regression coverage: `TestDirectDataclassValidation`
  class in `test_constants.py` (8 new test cases). Post-fix:
  ViewDefinition pytest 997/997 (was 985); full conformance 2822/2822
  unchanged. Probe at
  `~/src/fhir4ds/.temp/qa/sof_vd02_skeptic_2026_07_03_fresh/probe.py`.
  Optional future cleanup: Coding/CodeableConcept/null/empty-string
  branches in `resolve_constant` (`fhir4ds/viewdef/constants.py`) are
  now unreachable through normal Constant construction; remain as
  defensive code paths tested via attribute mutation.
- SOF-VD-01 EXPLORER fresh rerun verified clean (2026-07-03):
  42/42 pathological-input probes passed across 6 batteries: resource field
  (missing/empty/array/null/numeric/object/unknown/lowercase/whitespace/
  control-char/100K-char DoS/CJK/newline-injection + valid baseline), profile
  canonical (null/non-array/empty-string/non-string/whitespace/newline/
  very-long/Unicode/Shareable-with-version-suffix/duplicate URLs),
  fhirVersion (null/string/unknown/whitespace/empty/numeric/valid mixed
  R4+R5), shared-table resourceType filtering with DuckDB execution
  (Patient filter, Observation where, zero-matching-resource zero rows,
  forEachOrNull null-row preservation, SQL-injection payload rejected at
  generator guard), pathological VD shapes (10K columns, 100-deep nested
  select, 1K profile entries), and permissive validator (warns for unknown
  resource, accepts absent profile). Probe at
  `~/src/fhir4ds/.temp/qa/sof_vd01_explorer_2026_07_03_fresh/probe.py`.
  Behavioral spec confirmation (NOT A BUG): FHIR `uri` datatype regex is
  officially `\S*` ("very permissive") per https://build.fhir.org/datatypes.html
  — profile canonical values containing Unicode characters such as
  `http://éxample.com/Y` match the spec's `uri` production and are
  spec-compliant when accepted. SQL injection via `resource` is impossible
  because `validate_resource_type()` rejects any non-ResourceType string
  before SQL emission. Conformance 2822/2822 unchanged.
- SOF-VD-01 HISTORIAN fresh rerun fixed (2026-07-03):
  `ViewDefinition.from_dict()` had an over-broad `except Exception` wrapper
  that re-raised every parser exception as a generic `ValueError`, erasing
  the typed `ParseError`/`ValidationError` exception info the parser throws.
  This violated GLOBAL_RULES.md "No Silent Fallbacks: Fail fast with typed
  exceptions." Fix made `SQLOnFHIRError` inherit from `ValueError` so all
  typed errors remain catchable as ValueError for backward compatibility,
  and removed the over-broad wrapper in `from_dict` so typed exceptions
  propagate directly. Regression test:
  `test_from_dict_preserves_typed_parse_error_per_spec_sof_vd01_historian`.
  Probe at `~/src/fhir4ds/.temp/qa/sof_vd01_historian_2026_07_03_fresh/probe.py`.
  ViewDefinition pytest 985/985; conformance 2822/2822.
- SOF-VD-01 SKEPTIC fresh rerun verified clean (2026-07-03):
  38/38 hypothesis-driven probes passed across parser (resource 1..1
  ResourceType binding, profile 0..* canonical, fhirVersion 0..* FHIRVersion
  binding), public `ViewDefinition.from_dict`, direct dataclass
  `SQLGenerator.generate`, DuckDB execution over mixed-resource shared table,
  permissive `validate_view_definition`, and the official `view_resource.json`
  fixture. The shared-table resourceType filter, direct-dataclass generator
  guards, and permissive validator warnings remain aligned with prior
  SKEPTIC/HISTORIAN/EXPLORER fixes. Probe at
  `~/src/fhir4ds/.temp/qa/sof_vd01_skeptic_2026_07_03_fresh/probe.py`.
  Non-blocking architectural observation: `_generate_multi_resource_union`
  (generator.py:1779-1797) is unreachable dead code because
  `validate_resource_type` rejects non-string resources before SQL generation;
  preserved for historical compatibility, low-priority cleanup candidate.
- Release 0.0.8 Domain 5 SPECIALIST verified clean (2026-06-07):
  Fresh composed ViewDefinition probing found no new issues across
  `forEachOrNull` row preservation, nested `unionAll`, branch-local `where`,
  constants, shared `source_table` resource filtering, native-loaded versus
  forced Python fallback execution, and invalid `unionAll` parser/generator
  boundaries. Keep `.temp/qa/domain5_specialist_probe.py`, full
  ViewDefinition pytest, and `conformance/scripts/run_viewdef.py` aligned when
  changing iterator, union, constant, or type/schema validation paths.
- SOF-VD-12 EXPLORER fresh rerun verified clean (2026-06-01):
  combined ShareableViewDefinition and TabularViewDefinition `meta.profile`
  declarations with version suffixes still activate supported profile
  constraints correctly, official JSON field names round-trip, XML input fails
  with the explicit unsupported-format error, and unsupported top-level
  `mapping` remains ignored and omitted. Metadata-heavy valid views execute
  identically under native-loaded DuckDB FHIRPath and forced Python fallback.
  Scratch probes under `.ai_loop/.temp` must prepend the repository root, not
  `fhir4ds-private`, or they can import an installed package and report stale
  ViewDefinition behavior.
- SOF-VD-12 HISTORIAN fresh rerun fixed (2026-06-01): supported
  ShareableViewDefinition and TabularViewDefinition profile activation must
  include inherited CanonicalResource metadata constraints. The official
  profile pages mark `ViewDefinition.status` as `1..1` with required
  PublicationStatus binding, so parser, direct serializer/generator, and
  permissive validator paths now reject or warn when a supported profiled
  ViewDefinition omits `status`. Keep
  `.ai_loop/.temp/qa/sof_vd12_historian_probe.py` and focused parser tests
  aligned with profile metadata handling.
- SOF-VD-12 SKEPTIC fresh rerun fixed (2026-06-01): supported
  ShareableViewDefinition and TabularViewDefinition profile constraints must
  be enforced consistently across parser, direct serializer, direct generator,
  and permissive validator boundaries. `ViewDefinition.to_dict()` must not
  emit official JSON for a direct dataclass whose `meta.profile` activates
  Shareable required metadata/column-type rules or Tabular scalar primitive
  column rules, and `validate_view_definition()` must warn for those same
  direct-dataclass violations without raising. Keep
  `test_to_dict_validates_supported_profile_constraints` and
  `test_validate_warns_for_sof_vd12_supported_profile_constraints` aligned
  when touching profile metadata handling.
- SOF-VD-11 EXPLORER fresh rerun fixed (2026-06-01): iterator
  fast paths must still enforce ViewDefinition column type declarations.
  `forEach`/`forEachOrNull`/`repeat` contexts intentionally avoid the normal
  `type().name` guard because unrolled JSON fragments can report
  backend-dependent type names, but they still need portable physical JSON
  shape guards. Direct `$this` numeric/Boolean projections must not build
  mixed-type `COALESCE(..., VARCHAR)` SQL, and invalid declarations such as
  integer iterator values declared as `string` or `%rowIndex` declared as
  `string`/`boolean` must error instead of silently coercing. Keep
  `sof_vd11_explorer_probe.py`, the iterator primitive regression in
  `test_duckdb.py`, native/fallback parity, ViewDefinition conformance, and
  full conformance aligned when touching `SQLGenerator.generate_column_expr()`
  or iterator type guards.
- SOF-VD-11 HISTORIAN fresh rerun fixed (2026-06-01): direct `%rowIndex`
  columns are a ViewDefinition runner type boundary, not a raw DuckDB ordinal
  leak. SQL-on-FHIR defines `%rowIndex` as integer, and a column declared with
  `type: "integer"` must emit an `INTEGER` result under both native C++
  FHIRPath registration and forced Python fallback. Keep focused `typeof(...)`
  coverage with the official `row_index.json` examples because the generator
  has a fast path that bypasses ordinary FHIRPath UDF casting.
- SOF-VD-11 SKEPTIC fresh rerun fixed (2026-06-01): SQL-on-FHIR View Runner
  official example/spec parity depends on native C++ FHIRPath preserving JSON
  primitive metadata exactly like the forced Python fallback. `fn_boundary`
  runner cases require JSON decimal scale (`1.0` -> precision 1), FHIR
  `date`/`dateTime`/`time` boundary coercion, and typed column guards to agree
  under both backends. `where.json` also depends on root-level
  `where(criteria)` dispatch, not only chained `.where(criteria)`. Keep the
  fresh SOF-VD-11 probe, `test_environment_type_parity.py`, ViewDefinition
  runner regressions, local official spec_tests, and full conformance aligned;
  rebuild/copy the bundled native extension before validating runner parity.
- SOF-VD-10 EXPLORER fresh rerun fixed (2026-06-01): permissive
  `validate_view_definition()` must warn for the same direct-dataclass
  SQL-on-FHIR constraint violations that strict parser/generator paths reject,
  without raising. Keep warnings aligned for ResourceType binding,
  FHIRVersion binding, root `ViewDefinition.name`, `Column.name`, and
  `Constant.name` `sql-name` violations. Strict parse/generation still fail
  fast; direct dataclass `None` remains the omitted metadata representation.
- SOF-VD-10 HISTORIAN fresh rerun verified clean (2026-06-01): Official
  sql-name, sql-expressions, cardinality, ResourceType/FHIRVersion binding,
  and local `expectError` fixture handling remained aligned across parser,
  `ViewDefinition.from_dict()`, `to_dict()`, direct generator guards, and
  DuckDB execution. Preserve the strict/permissive split: parse/generation
  reject invalid official JSON and mutated direct dataclasses, while
  `validate_view_definition()` returns warnings for direct-dataclass issues.
  Keep native-loaded and forced Python fallback execution probes paired when
  these constraint boundaries are touched.
- SOF-VD-10 SKEPTIC fresh rerun fixed (2026-06-01): strict
  `parse_view_definition()` / `ViewDefinition.from_dict()` must distinguish an
  absent optional root metadata field from a present JSON null. Root
  `resourceType`, `id`, `meta`, `url`, `version`, `status`, `title`, and
  `description` are omitted when absent, but present null is invalid FHIR JSON
  shape and must raise before dataclass construction. The parser now routes
  those fields through `_parse_optional_root_metadata()` before shared metadata
  validation; direct dataclass `None` still means omitted metadata.
- SOF-VD-09 SKEPTIC fresh rerun fixed (2026-06-01): root
  `ViewDefinition.where` is an official logical-model serialization boundary,
  not just a parser/generator preflight concern. `ViewDefinition.to_dict()`
  must route root `where` through the same `validate_where_conditions()` helper
  as parser, `ViewDefinition.from_dict()`, `Select.to_dict()`, and
  `SQLGenerator.generate()` so missing `path` or null/non-string
  `description` cannot be emitted as official JSON.
- SOF-VD-08 SKEPTIC fresh rerun fixed (2026-06-01): strict official JSON
  parsing must reject a present empty `select.unionAll: []` instead of
  normalizing it to absence. `unionAll` is a rowset-producing branch list; when
  it appears, it must contain at least one selection structure, and FHIR JSON
  empty repeating properties should be omitted. Keep parser and
  `ViewDefinition.from_dict()` coverage aligned while preserving direct
  dataclass `Select.unionAll=[]` as the default absent state.
- Release 0.0.7 Domain 5 verified clean (2026-05-24): Fresh
  ViewDefinition domain testing found no new issues across `forEachOrNull`,
  nested select/unionAll, root/select `where`, constants, type columns, and
  column collision guards. `ViewDefinition.from_dict()` currently delegates to
  `parse_view_definition()`, and legacy join helpers validate and quote
  aliases/resource table names. Keep full unit/integration/spec-compliance
  coverage, conformance `run_viewdef.py`, and native-vs-forced-fallback
  execution probes together when changing these paths.
- SOF-VD-12 EXPLORER verified clean (2026-05-20): Boundary probes for
  combined Shareable+Tabular `meta.profile` declarations with version suffixes,
  unsupported profile URL aliases, top-level unsupported `mapping` input,
  official JSON field-name round trips, explicit XML-unsupported behavior, and
  metadata-heavy DuckDB execution all passed against current source. Unsupported
  `mapping` is ignored and omitted from `to_dict()`; keep this documented
  behavior consistent unless the logical model adds a supported mapping field.
- SOF-VD-12 HISTORIAN verified clean (2026-05-20): Fresh parser,
  serializer, SQL generation, and DuckDB execution probes confirmed
  Shareable/Tabular `meta.profile` constraints, CanonicalResource metadata
  retention, official JSON field-name round trips, explicit XML-unsupported
  behavior, and ignored unsupported top-level `mapping` input. Keep official
  example execution paired across native C++ FHIRPath registration and forced
  Python fallback when revisiting profile/metadata behavior.
- SOF-VD-12 SKEPTIC fixed (2026-05-20): ViewDefinition
  `meta.profile` must activate supported logical-model profile constraints.
  ShareableViewDefinition requires root `url`, `name`, `fhirVersion`, and
  every `select.column.type`; TabularViewDefinition forbids collection columns
  and non-primitive column types. Root CanonicalResource metadata such as
  `url`, `version`, and `status` is retained by the parser/serializer without
  changing generated SQL execution. XML parsing is intentionally
  unsupported unless a dedicated XML parser is added; document that boundary
  explicitly instead of surfacing only a generic invalid-JSON parse error.
- SOF-VD-11 EXPLORER verified (2026-05-20): ViewDefinition runner probes for
  Patient key projection, Observation filtering, Patient.address `forEach`,
  `forEachOrNull`, `%rowIndex` filters, collection typed output, and parser
  rejection paths pass against the current source tree under both native C++
  DuckDB registration and forced Python fallback. Scratch scripts under
  `.ai_loop/.temp` must prepend the repo root to `sys.path`; otherwise they can
  accidentally import an installed package and report stale ViewDefinition
  behavior.
- SOF-VD-11 HISTORIAN fixed (2026-05-20): SQL-on-FHIR View Runner helper
  functions `getResourceKey()` and `getReferenceKey()` must work under both
  native C++ DuckDB registration and forced Python fallback. The Python
  fallback already returned canonical `ResourceType/id` keys, but native C++
  treated these functions as unknown and generated NULL rows in official
  PatientDemographics/PatientAddresses/UsCoreBloodPressures-style
  ViewDefinitions. Keep runner example tests paired across native/fallback and
  rebuild/copy `fhirpath.duckdb_extension` after touching native FHIRPath.
- SOF-VD-11 SKEPTIC fixed (2026-05-20): Observation ViewDefinition
  execution with a decimal `valueQuantity.value` column must work on both
  native C++ registration and forced Python fallback. The generator's runtime
  type guard asks FHIRPath for `(valueQuantity.value).type().name`; fallback
  FHIRPath must report numeric Quantity values as `decimal`, not the broad
  `.value` suffix fallback `string`, or valid filtered Observation views raise
  a collection/type guard error only on fallback.
- SOF-VD-10 EXPLORER fixed (2026-05-20): strict
  `parse_view_definition()` must reject present JSON null for repeating
  logical-model fields such as `constant`, `profile`, and `fhirVersion`.
  Absence remains valid for optional fields, but a present field must preserve
  FHIR JSON shape rules: repeating elements are arrays and properties are not
  null. Keep `ViewDefinition.from_dict()` aligned through its parser
  delegation, and keep permissive `validate_view_definition()` limited to
  direct dataclass warning inspection.
- SOF-VD-10 HISTORIAN fixed (2026-05-20): keep parser and generator strict for
  SQL-on-FHIR `sql-expressions`, but keep
  `parser.validate_view_definition()` permissive. It should collect warnings
  for direct-dataclass issues such as combined `forEach`/`forEachOrNull`/
  `repeat`, missing `column.path`, and missing `column.name`; it must not raise
  before returning its warning list. Strict parse and SQL generation paths have
  separate guards for the same error constraints.
- SOF-VD-10 SKEPTIC fixed (2026-05-20): parser/public
  `ViewDefinition.from_dict()` enforce the SQL-on-FHIR `sql-name` invariant on
  optional `ViewDefinition.name`, and strict SQL generation validates direct
  dataclass root `name`, `fhirVersion`, and `Constant.name`/`value[x]`
  bypasses before SQL generation. Keep parser coverage for required
  `resource`, `select`, `column.path`, `column.name`, `constant.name`,
  `constant.value[x]`, `where.path`, ResourceType binding, FHIRVersion binding,
  and forEach/forEachOrNull/repeat mutual exclusion aligned with direct
  generator guard paths while preserving `validate_view_definition()` as a
  permissive warning API.
- SOF-VD-09 SKEPTIC fixed (2026-05-20): root/select
  `where` predicates must not coerce non-Boolean FHIRPath results into
  inclusion. ViewDefinition SQL uses exact `fhirpath_json(...) = '[true]'`
  predicates instead of the permissive public `fhirpath_bool` convenience UDF,
  so numeric/string results such as `valueInteger`, `1`, or `"true"` do not
  satisfy root/select where constraints. Keep native C++ and forced Python
  fallback parity for this generated SQL boundary.
- SOF-VD-09 SKEPTIC fixed (2026-05-20): `where.description` is optional
  string/markdown metadata and should be validated at parser,
  `ViewDefinition.from_dict()`, and generator direct-dataclass boundaries while
  preserving valid strings. Do not preserve present numeric/null description
  values as opaque dict extras.
- SOF-VD-08 EXPLORER fixed (2026-05-20): the deprecated/importable
  `UnionGenerator.validate_union_columns()` helper is still a public
  compatibility surface and must validate the same effective union branch
  schema as `generate_union_all()` and `SQLGenerator`: column name, order,
  declared FHIR type, and `collection` cardinality. Name-only warnings can
  falsely bless spec-invalid `unionAll` branches even though execution rejects
  them later; the helper now compares effective schema triples.
- SOF-VD-08 HISTORIAN fixed (2026-05-20): the legacy/importable
  `fhir4ds.viewdef.union.generate_union_all()` helper must preserve the same
  rowset semantics as main `SQLGenerator` for branch `forEach`,
  `forEachOrNull`, `repeat`, nested `select`, branch `where`, and nested
  `unionAll`. Do not implement direct union helpers by only rendering branch
  columns against the root resource; that silently drops iterator rows and
  nested branch columns even though the main ViewDefinition generator is
  correct.
- SOF-VD-08 SKEPTIC fixed (2026-05-20): `select.unionAll` rowsets compose
  like ordinary `select` rowsets. Multiple sibling unionAll groups, and nested
  unionAll groups under a parent select, must be expanded into branch
  combinations and cross-joined with sibling selects rather than concatenated
  as independent SQL UNION groups. Effective output-schema validation must also
  include each unionAll rowset's first-branch schema so sibling union groups
  cannot silently project the same column name.
- SOF-VD-08 SKEPTIC fixed (2026-05-20): A unionAll branch may contain direct
  columns plus nested select/unionAll columns. Branch schema collection and SQL
  generation must preserve both the branch-local columns and nested union
  columns in column order; treating a branch's direct columns as a reason to
  ignore nested unionAll output silently drops data.
- SOF-VD-07 EXPLORER fixed (2026-05-20): `select.repeat` over raw deeply
  nested JSON must preserve native C++ and forced Python fallback parity beyond
  Python/orjson recursion limits. The fallback `fhirpath_repeat` path now
  parses with a depth-derived recursion budget under the repeat fallback
  recursion-limit lock, traverses iteratively, and uses iterative JSON
  serialization for repeated child nodes. Keep raw JSON ViewDefinition coverage
  for nested `QuestionnaireResponse.item` depth above the default Python
  recursion ceiling; dict fixtures serialized with `json.dumps` can hide this
  class of bug before DuckDB is reached.
- SOF-VD-07 HISTORIAN fixed (2026-05-20): ViewDefinition
  `select.repeat` columns and repeat entries may explicitly use `$this` as the
  current repeated-node focus. Keep forced Python fallback and native C++
  parity for `$this.linkId`, `$this.text.exists()`, and repeat expressions
  such as `$this.item`; otherwise columns can silently return NULL only on the
  fallback path even though ordinary relative paths like `linkId` work.
- SOF-VD-07 SKEPTIC fixed (2026-05-20): `select.repeat` entries are
  FHIRPath expressions, not only dotted JSON keys. ViewDefinition SQL routes
  repeat traversal through `fhirpath_repeat`, so the Python fallback and native
  C++ UDF must both evaluate each repeat expression at the current repeated
  node, recursively visit object results to any parsed depth, union duplicate
  node hits across paths, and preserve column evaluation against each repeated
  node. Keep parser/generator validation rejecting scalar JSON `repeat:
  "path"`; present `repeat` is a 0..* array field.
- SOF-VD-07 SKEPTIC fresh rerun fixed (2026-06-01): a present empty
  `select.repeat: []` is invalid FHIR JSON shape for the repeat directive and
  must not be treated as repeat absence/default `$this`. Parser,
  serializer, and direct SQL generator validation now share the central repeat
  validator so empty repeat arrays fail before generated SQL can skip
  `fhirpath_repeat`. Keep the fresh probe and parser/generator/repeat coverage
  aligned with ViewDefinition conformance.
- SOF-VD-07 HISTORIAN fresh rerun verified clean (2026-06-01): official
  recursive repeat semantics remain aligned across parser,
  `ViewDefinition.from_dict()`, `Select.to_dict()`, direct
  `SQLGenerator.generate()`, native-loaded DuckDB, and forced Python fallback.
  Keep coverage for multiple repeat FHIRPath expressions, duplicate path
  union/de-duplication, `$this` traversal cycle guards, deep nested
  QuestionnaireResponse-style trees, `%rowIndex`, and repeated-node column
  context together with the empty-repeat rejection guard.
- SOF-VD-07 EXPLORER fresh rerun verified clean (2026-06-01): repeat stayed
  aligned across native-loaded DuckDB and forced Python fallback under edge
  combinations: overlapping repeat paths with repeated-node `where`, nested
  `forEachOrNull` below repeat, `%rowIndex` columns on repeated nodes,
  `$this` self-traversal as a cycle-style guard, malformed direct
  `fhirpath_repeat` path arrays, and deep raw JSON. Preserve `%rowIndex` as
  the stable traversal-position signal; physical SQL row order may still need
  an explicit sort by callers when a select-level filter is present.
- SOF-VD-06 EXPLORER fixed (2026-05-20): `%rowIndex` is a
  ViewDefinition/FHIRPath environment variable, not only a standalone pseudo
  column. Columns and select `where` predicates inside `forEach`/
  `forEachOrNull` must support `%rowIndex` embedded in larger FHIRPath
  expressions such as `iif(%rowIndex = 0, ...)` or `%rowIndex = 1`; otherwise
  the DuckDB FHIRPath UDF sees an undefined variable and silently returns
  NULL/empty rows. The generator now substitutes the active row-index SQL
  value into the FHIRPath expression argument before calling DuckDB UDFs.
- SOF-VD-06 EXPLORER fixed (2026-05-20): Embedded `%resource` and
  `%rootResource` references inside iterator expressions must still target the
  root resource, not the unnested item. Root-only embedded expressions route to
  the root input; expressions that mix root variables with current-focus paths
  or `%context` fail fast because the public DuckDB FHIRPath UDF accepts one
  JSON context input.
- SOF-VD-06 SKEPTIC fresh rerun fixed (2026-06-01): strict parser/public
  constructor input must distinguish absent iterator fields from present JSON
  null. `select.forEach` and `select.forEachOrNull` are optional `0..1 string`
  FHIRPath fields; absent means no iterator, while present null is invalid
  official JSON and must raise before SQL generation. Direct dataclass
  `Select(forEach=None)` / `Select(forEachOrNull=None)` still means omitted.
- SOF-VD-06 HISTORIAN fresh rerun verified clean (2026-06-01): official
  `forEach`/`forEachOrNull` semantics remain aligned across parser,
  serializer/direct dataclass guard paths, SQL generation, native-loaded DuckDB,
  and forced Python fallback. Keep row multiplication, empty `forEach`
  suppression, `forEachOrNull` null-row preservation, nested column focus,
  `%context` current-item routing, `%resource`/`%rootResource` root routing, and
  `%rowIndex` substitution in where/column/child iterator expressions covered
  together.
- SOF-VD-06 EXPLORER fresh rerun verified clean (2026-06-01): iterator
  composition remains aligned across native-loaded DuckDB and forced Python
  fallback when parent `%rowIndex` is embedded in child iterator expressions
  such as `%context.given[%rowIndex]`, sibling nested `forEachOrNull` null rows
  are combined with sibling `forEach` row suppression, and top-level
  `%rowIndex` evaluates to 0. Mixed current/root built-ins in one expression
  should continue to fail fast until the DuckDB FHIRPath UDF surface supports
  multiple JSON contexts.
- SOF-VD-06 HISTORIAN fixed (2026-05-20): The SQL-on-FHIR
  `sql-expressions` constraint applies to all three iterator fields. Parser,
  `ViewDefinition.from_dict()`, direct dataclass validation, and generator
  guard paths must reject any `select` that combines `forEach`,
  `forEachOrNull`, and/or `repeat`; do not defer this to SQL generation only.
- SOF-VD-06 HISTORIAN fixed (2026-05-20): Leading `%context.`,
  `%resource.`, and `%rootResource.` expressions may include ordinary FHIRPath
  functions or predicates, not only dot navigation. Route the whole tail to the
  correct current/root JSON input in ViewDefinition SQL generation. If an
  iterated expression mixes root and current built-ins in one FHIRPath string,
  fail fast rather than evaluating it against the iterator alias and returning
  plausible but wrong rows.
- SOF-VD-06 SKEPTIC fixed (2026-05-20): ViewDefinition iterators change the
  current column evaluation context to the unnested element, but FHIRPath
  `%resource` and `%rootResource` must still resolve to the containing/root
  resource for that element. Do not blindly pass `%resource.*` or
  `%rootResource.*` paths to `fhirpath_*` with the iterator alias as the input;
  generator routing preserves root-resource context while keeping `%context`
  relative to the iterated element and `%rowIndex` relative to the iterator.
- SOF-VD-05 EXPLORER fixed (2026-05-20): `unionAll` branch schema
  validation must compare effective column name, order, declared FHIR type, and
  `collection` cardinality. Matching names alone are insufficient; otherwise a
  spec-invalid union can be accepted and coerced only by the physical SQL
  backend. Direct generator guard paths must also validate recursive
  `select`/`unionAll`/`column` containers as arrays of dataclass objects so
  public dataclass construction cannot bypass parser shape checks or fail with
  raw `TypeError`/`AttributeError`.
- SOF-VD-05 HISTORIAN fixed (2026-05-20): nested `select` is a full
  recursive `contentReference` to `ViewDefinition.select`, so a child
  `select` containing `unionAll` must be processed at any depth even when no
  parent `forEach`/`forEachOrNull`/`repeat` context exists. Do not limit nested
  union hoisting to iterator parents; default `$this` wrapper selects must
  still emit the union branch rows and combine parent columns with branch
  columns.
- SOF-VD-05 EXPLORER fresh rerun fixed (2026-06-01): direct dataclass
  serialization of recursive nested `select.where` must share parser/generator
  validation. `Select.to_dict()` now routes non-empty `where` values through
  `validate_where_conditions()` and rejects `where=None`, so malformed objects
  such as missing `path` or non-string/null `description` cannot be emitted
  under child selects. Keep serializer, parser/public constructor, and
  generator direct-input guards aligned for recursive `select.select`
  contentReference boundaries.
- SOF-VD-04 EXPLORER fixed (2026-05-20): `collection=true` primitive
  typed columns must preserve the declared primitive element type in generated
  DuckDB output. `fhirpath()` returns `VARCHAR[]`, so generator collection
  expressions explicitly cast integer/boolean/numeric primitive declarations
  with DuckDB `list_transform` while preserving string/date/time and complex
  JSON representations.
- SOF-VD-04 HISTORIAN fixed (2026-05-20): `column.type` element ID
  notation such as `Observation.referenceRange` must not be fed directly into
  simple `type().name` equality guards. FHIRPath engines may report a
  datatype-like runtime name such as `Range`/`range` for that backbone element;
  SQL generation should preserve element-ID declarations while still enforcing
  cardinality.
- SOF-VD-04 HISTORIAN fixed (2026-05-20): `$this` column expressions bypass
  the normal simple-path runtime type guard path. Keep explicit SQL JSON-shape
  safeguards for non-primitive `$this` values when `column.type` is unset or
  primitive, especially inside `forEach` contexts where `$this` can be a
  complex element.
- SOF-VD-04 SKEPTIC fixed (2026-05-20): `column.collection` defaults to
  false, and public SQL generation/execution must report an error when a
  non-collection column produces multiple values. Do not rely on permissive
  `fhirpath_text()` first-value behavior for scalar ViewDefinition columns.
- SOF-VD-04 SKEPTIC fixed (2026-05-20): `column.type` is a FHIR
  StructureDefinition URI field, not only the local enum spelling. Preserve
  relative/full FHIR URIs, require explicit type for non-primitive outputs, and
  report primitive/non-primitive mismatches instead of silently returning text
  or NULL.
- SOF-VD-04 SKEPTIC fixed (2026-05-20): `column.tag` is a 0..* backbone
  element with required string `name` and `value`. Parser, public
  `ViewDefinition.from_dict()`, and direct dataclass/generator guard paths must
  validate and preserve tags; database/type-hint tags are metadata unless an
  implementation explicitly handles them.
- SOF-VD-04 SKEPTIC fresh rerun fixed (2026-05-31): column metadata uses the
  singular official `tag` field only. Do not accept or canonicalize a plural
  column-level `tags` alias at strict parser/public-constructor boundaries, and
  revalidate `ColumnTag.name` / `ColumnTag.value` in serializer and direct
  SQL-generator guard paths so mutated dataclass objects cannot emit invalid
  official JSON or execute with malformed metadata.
- SOF-VD-04 HISTORIAN fresh rerun fixed (2026-05-31): non-simple FHIRPath
  column expressions such as `code.coding.where(...)` must still report
  non-primitive JSON object/array results when `column.type` is unset or
  primitive-incompatible. Keep the narrow expression guard in SQL generation:
  simple navigation paths use full `type().name` checks, while non-simple
  expressions only reject physically complex JSON results whose runtime type
  names are absent or incompatible, preserving official primitive boundary
  functions such as `lowBoundary()` / `highBoundary()`.
- SOF-VD-04 EXPLORER fresh rerun fixed (2026-06-01): non-simple primitive
  FHIRPath expressions with a declared `column.type` must not silently coerce
  incompatible primitive values to NULL. When `type().name` reports a runtime
  type for a non-simple expression, generated SQL now checks it against the
  declared primitive type so cases like `'abc'` as `integer` or `1` as
  `string` raise column type errors in native-loaded and forced Python
  fallback execution. Keep temporal boundary functions in the compatibility
  set: the conformance runner's `VARCHAR` resource transport can report
  `String` for valid `dateTime`/`time` `lowBoundary()` and `highBoundary()`
  outputs, while JSON transport reports the temporal System type directly.
- Milestone code review finding (2026-05-20, OPEN): Public
  `ViewDefinition.from_dict()` must stay in lockstep with
  `parse_view_definition()` for root metadata and `where` parsing. It currently
  accepts invalid `resource`/`profile`/`fhirVersion` shapes and can silently
  drop parser-supported root `where` dict/string filters during SQL generation.
  Remediation should reuse shared parser/type helpers or delegate dict
  construction through the parser, with regression tests at both boundaries.
- Milestone code review finding (2026-05-20, OPEN): Legacy public join helpers
  in `join.py` interpolate join aliases/resources into generated SQL. Validate
  `join.name` as SQL-on-FHIR `sql-name`, validate `join.resource` against
  ResourceType metadata, and quote aliases/table references before treating
  joins as executable SQL generation surface.
- SOF-VD-03 EXPLORER fixed (2026-05-20): Select iteration fields need
  logical-model shape validation before SQL generation. `forEach` and
  `forEachOrNull` are optional string FHIRPath expressions, while `repeat` is a
  repeating string field; do not coerce arbitrary iterables such as dicts into
  repeat path lists.
- SOF-VD-03 EXPLORER fixed (2026-05-20): `column.collection` is a boolean
  logical-model field. String values such as `"false"` must not be accepted or
  interpreted through Python truthiness, because that changes scalar columns
  into collection-valued SQL output.
- SOF-VD-03 HISTORIAN fixed (2026-05-20): Treat present `null` values for
  repeating select containers (`column`, nested `select`, `unionAll`) as invalid
  parser/public-constructor input, not as absent arrays. SQL-on-FHIR inherits
  FHIR JSON repeating-element shape: present repeating elements are arrays.
- SOF-VD-03 HISTORIAN fixed (2026-05-20): Duplicate output column-name checks
  must include the effective schema produced by `unionAll` plus sibling/parent
  columns. Matching names across branches are required, but a branch column must
  not collide with sibling columns projected into the same output row.
- SOF-VD-03 SKEPTIC fixed (2026-05-20): Select/column parser validation
  must enforce logical-model container and primitive shapes at the parser and
  public `ViewDefinition.from_dict()` boundaries. `ViewDefinition.select` is a
  non-empty array, `select.column`/nested `select`/`unionAll` are arrays of
  objects, `column.path` and `column.name` are non-empty strings, `column.name`
  must satisfy SQL-on-FHIR `sql-name` without a leading underscore, and
  `column.description` must be markdown/string metadata when present. Generic
  SQL table identifier quoting remains separate from ViewDefinition output
  column sql-name validation.
- SOF-VD-03 SKEPTIC fresh rerun fixed (2026-05-31): Parser and
  `ViewDefinition.from_dict()` can be strict while direct dataclass
  `SQLGenerator.generate()` and official `to_dict()` serialization bypass
  select/column rules. Keep direct root `select` non-empty validation aligned
  with parser cardinality, and keep `Column.to_dict()` / `Select.to_dict()` /
  `ViewDefinition.to_dict()` from emitting invalid official JSON for empty root
  select, missing/invalid `column.path`, invalid `column.name`, non-markdown
  `column.description`, or non-Boolean `column.collection`.
- SOF-VD-03 EXPLORER fresh rerun fixed (2026-05-31): Parser/public-constructor
  input must reject a present JSON null `select.column.description`. Direct
  dataclass `Column(description=None)` still means absent metadata, but parsed
  official JSON must distinguish missing from present-null because
  `column.description` is a `0..1 markdown` primitive.
- SOF-VD-02 EXPLORER fixed (2026-05-20): Constant substitution must be
  FHIRPath-lexical, not regex-only. `%name` inside FHIRPath string literals is
  literal text, while `%name` outside literals is an external constant; string
  constant values must be escaped as FHIRPath string literals before the
  generated FHIRPath expression is SQL-escaped.
- SOF-VD-02 EXPLORER fixed (2026-05-20): `valueInteger64` is a FHIR primitive
  represented as a JSON string in FHIR JSON. ViewDefinition parsing must reject
  JSON-number `valueInteger64` even if the numeric range is otherwise valid.
- SOF-VD-02 HISTORIAN fixed (2026-05-20): Constant validation must stay
  primitive-only for `ViewDefinition.constant.value[x]`. The current SQL-on-FHIR
  choice list does not include historical complex `valueCoding` or
  `valueCodeableConcept`, and FHIR primitive values need type/range/lexical
  validation before parser or public constructor acceptance.
- SOF-VD-02 HISTORIAN fixed (2026-05-20): Public convenience constructors must
  parse the spec singular `constant` field consistently with
  `parse_view_definition`; otherwise constants disappear before `%name`
  validation/substitution reaches SQL generation.
- SOF-VD-02 SKEPTIC fixed (2026-05-20): `ViewDefinition.constant.name`
  must enforce the SQL-on-FHIR `sql-name` invariant
  `^[A-Za-z][A-Za-z0-9_]*$`; accepting names such as `_bad`, `bad-name`, or
  `bad.name` lets parser state and FHIRPath `%name` reference extraction drift.
- SOF-VD-02 SKEPTIC fixed (2026-05-20): `ViewDefinition.constant.value[x]`
  must be exactly one supported primitive choice. Do not silently choose the
  first of multiple `value*` fields, accept unknown `valueFoo`, or rely on
  fallback casing for supported choices such as canonical and integer64.
- SOF-VD-01 SKEPTIC fixed (2026-05-20): `ViewDefinition.resource` must remain a single required FHIR `ResourceType` code. Parser and generator now reject arrays and unknown resource codes; do not reintroduce array/multi-resource root support unless the SQL-on-FHIR logical model changes.
- SOF-VD-01 SKEPTIC fixed (2026-05-20): `ViewDefinition.profile` and `ViewDefinition.fhirVersion` are logical-model declarations and must be parsed/preserved with validation even though they do not currently alter generated SQL.
- SOF-VD-01 SKEPTIC fresh rerun (2026-05-31): `ViewDefinition.profile`
  is a 0..* `canonical(StructureDefinition)` declaration, not an arbitrary
  string list. Parser and direct generator guard paths must reject present
  non-arrays, null arrays, non-string members, empty strings, and canonical
  strings with whitespace while preserving valid version-suffixed canonical
  URLs. The shared `validate_canonical_array()` helper is the guard for root
  `profile`, `meta.profile`, serialization, and direct SQL generation.
- SOF-VD-01 HISTORIAN fresh rerun (2026-05-31): `ViewDefinition.to_dict()`
  is an official JSON serialization boundary, not a best-effort dump of direct
  dataclass attributes. It must reuse the same root logical-model validators as
  parser and SQL generation for `resource`, `profile`, `fhirVersion`, and
  CanonicalResource metadata such as `meta.profile`; otherwise direct
  dataclass construction can emit invalid ViewDefinition JSON even though
  parser/generator reject it.
- SOF-VD-02 SKEPTIC fresh rerun (2026-05-31): `ViewDefinition.constant` is the
  singular official JSON field. Reject the legacy plural `constants` alias in
  strict parser/public-constructor paths, reject duplicate constant names before
  `%name` substitution, and keep direct `Constant` objects validated by the same
  primitive `value[x]` allowlist/range/shape rules as parser dictionaries.
  `resolve_constants_in_path()` must raise `ConstantResolutionError` for
  undefined user constants while preserving built-in FHIRPath variables such as
  `%resource`.
- SOF-VD-02 HISTORIAN fresh rerun (2026-05-31): Verified clean after the fresh
  SKEPTIC fixes. Parser, public constructor, serializer, direct dataclass
  generator preflight, lexical resolver substitution, native-loaded DuckDB
  execution, and forced Python fallback all preserve the current SQL-on-FHIR
  constant contract for the singular `constant` array, `sql-name` names,
  exactly-one primitive `value[x]`, undefined user constants, and built-in
  `%resource`/`%rootResource`/`%rowIndex` pass-through. Keep official
  `constant.json` and `constant_types.json` evidence paired with fresh probes.
- SOF-VD-02 EXPLORER fresh rerun (2026-05-31): Constant FHIR primitive
  validation must reject partial `dateTime`/`instant` strings that attach a
  time component to an incomplete date, such as `2024T00:00:00Z` or
  `2024-01T00:00:00Z`. `dateTime` values with a time component require a
  complete `YYYY-MM-DD` date and timezone, and `instant` requires full date,
  time, and timezone. Keep parser, `Constant.from_dict()`, `Constant.to_dict()`,
  and direct `SQLGenerator` dataclass validation aligned.

## NOT A BUG Registry

- V23-002-D5 (2026-11-12): a `view`-target root join with no `view_tables`
  entry resolves to `<view_schema>.<view_name>`, and `view_schema` defaults to
  `"omop"` — so `SQLGenerator().generate()` on such a ViewDefinition emits
  `JOIN "omop"."<view>"`, which fails unless that schema exists. This is a
  DOCUMENTED convention with working overrides (verified: setting
  `gen.view_schema = "main"` resolves and executes correctly, and
  `runner.generate_view_sql(..., view_schema=...)` exposes the same knob),
  matching the one-way `viewdef` → OMOP runner contract. Do not "fix" it by
  silently dropping the schema qualification: that would make the reference
  search-path dependent. A caller wanting an unqualified or different
  relation supplies `view_tables` / `view_schema`.

  **Amended 2026-12-06 (ARCH-033): `SQLGenerator(view_tables=...)` is a real
  constructor contract, and it is keyed by the view NAME the reference uses.**
  The knob the entry above predicted is now supplied by a caller (the SQLQuery
  planner), so the contract is written down:
  - `view_tables: Mapping[str, str]` maps a `joins[].view` reference to the SQL
    reference of the relation the caller materialised. Keys are **the view name
    a reference uses** — SQL-on-FHIR `ViewDefinition.Joining.view` names the
    target ViewDefinition's `name`, not a library label — and an entry under the
    materialised relation's label is honoured too, because a target that
    declares no `name` can only be referenced that way. `sqlquery`'s planner
    supplies BOTH spellings.
  - Keys are compared through `fold_sql_identifier` (ASCII lower-case), the way
    the engine resolves identifiers, so `Genders_Flat` and `genders_flat` are
    one target. Two entries that fold together with different relations are
    refused at construction rather than resolved by declaration order.
  - Lookup order is unchanged: the map first, then `<view_schema>.<name>` with
    `view_schema` defaulting to `omop` (the entry above).
  - A join ON comparison is wrapped in `TRY(...)`, so a key that cannot take
    the typed column's type is a NON-MATCH (NULL) instead of a
    `ConversionException` that aborts the whole query (ARCH-028). The generator
    cannot know a hand-written view's column types, so `TRY` — not a per-type
    `TRY_CAST` — is what keeps that safe.
  - A declared `column.type` is enforced on BOTH cardinalities: the scalar and
    the `collection=true` branches raise the same runtime `error(...)` instead
    of the collection branch letting `TRY_CAST` turn a mistyped element into
    NULL (ARCH-029).

- SOF-VD-07 HISTORIAN (2026-08-23): repeat paths accept full FHIRPath
  expressions (where()-filters, `|` unions, children(), $this), not just dotted
  paths — verified conformant with native==fallback parity on both engines
  (fixture-untested but SD-permitted: "A list of FHIRPath expressions").
  Invalid FHIRPath in a repeat path is rejected at generate time with a typed
  ValidationError, identical to column-path treatment (the UDF-level catch is
  defense-in-depth). `%resource`/`%context` inside repeat paths bind to the
  per-node evaluation root on BOTH engines (fhirpath.js per-node evaluate
  semantics). `%`-constants in repeat paths are VALUES, not path fragments:
  `repeat: ['%P']` with valueString 'item' yields empty (string filtered by
  dict-only collection) — correct FHIRPath semantics, do not "fix" by textual
  substitution. Cycle-equivalent fixpoints (`$this`, `$this | item`,
  `children() | $this.children()`) terminate via dedup on both engines. Deep
  repeat is TIME-bound beyond ~10k JSON depth on WSL (O(n²) serialized
  subtrees); timeout-without-crash is expected, not a defect (recursion-budget
  segfault fix re-verified at depth 6000 exercising the worker-thread branch).
  Probes: .temp/qa/sof_vd07_historian/{probe,probe2}.py.
- SOF-VD-05 SKEPTIC (2026-08-23): `select.select` is the StructureDefinition
  contentReference recursion to `ViewDefinition#ViewDefinition.select` — an SD
  mechanism, NOT a user-facing field. No v2 SD version (2.0.0 or 3.0.0-ballot)
  defines a per-select `contentReference`; "contentReference changes context
  without creating rows" is FHIR StructureDefinition terminology and must not
  be implemented. Child select context per functional-model.md: parent
  forEach/forEachOrNull foci per item, else parent's `$this`. Related spec
  fact: `where` is root-only in SD 2.0.0/3.0.0-ballot and absent from the
  official validator's select schema; fhir4ds select-level `where` is a tested
  superset (SOF-VD-09 doctrine) and remains supported. Also NOT A BUG: an
  empty select object `{}` (no columns/children/iterator) is schema-valid per
  the official validator (no required select-item fields) and behaves as an
  identity rowset; present-empty `select: []`/`column: []` arrays ARE invalid
  (minItems:1) and now rejected.

- SOF-VD-02 SKEPTIC (2026-08-23): Temporal constants (date/dateTime/time/
  instant) substitute as quoted STRING literals, not `@`-literals. The engine
  coerces strings with semantics identical to native temporal literals
  (equality works; precision-mismatch comparisons are empty in both forms),
  and all official `constant_types.json` fixtures pass end-to-end. Also NOT A
  BUG: `.hour` on a time constant is empty because the engine lacks
  time-literal `.hour` natively too (`@T12:30:00.hour` -> []) — engine gap,
  not constant-substitution divergence. Also NOT A BUG: unknown extra fields
  inside `constant` items are tolerated, consistent with §G-3 unknown-field
  roundtrip preservation; typo'd `value*` fields ARE rejected by the value[x]
  extractor.

- SOF-VD-05 HISTORIAN iter 3 (2026-07-05): String constants substituted into
  `forEach` paths produce literal-string foci, not navigation. Per FHIRPath
  `%Const` substitutes the constant's *value* into the expression — a string
  constant becomes a FHIRPath string literal `'name'`, not the bare
  navigation path `name`. forEach over a literal string is not navigation;
  this is a fundamental FHIRPath limitation, not a fhir4ds bug. The spec's
  only constant example (`code=%bp_code` in a where predicate) substitutes
  into a comparison, which is the intended use. Direct dataclass / parser /
  generator paths all behave consistently with this FHIRPath semantic.
- SOF-VD-09 EXPLORER fresh rerun (2026-06-01): Root `where`
  stays scoped to the root resource when projections use composed rowset
  features. Fresh native-loaded and forced Python fallback probes verified
  constants, exact singleton Boolean true filtering, false/empty/null/string/
  numeric/multi-item non-inclusion, `where.description` retention, parser /
  `to_dict()` / direct generator malformed-shape rejection, and root context
  preservation through `forEach`, `forEachOrNull`, `repeat`, nested `select`,
  and `unionAll`. Keep `fhirpath_json(...) = '[true]'` exactness and root
  environment routing together when changing generated filter SQL.
- SOF-VD-09 HISTORIAN fresh rerun (2026-06-01): Verified clean against
  official SQL-on-FHIR v2 root `where` semantics. Root `where` predicates keep
  only exact singleton Boolean true results (`fhirpath_json(...) = '[true]'`);
  false, empty, missing/null, strings such as `'true'`, numeric literals, and
  ordinary scalar values are row-exclusion signals rather than inclusion
  signals. Constants and complex FHIRPath predicates resolve before SQL
  generation, valid `where.description` metadata is retained, malformed
  `where.path`/`where.description` is rejected at parser/serializer/direct
  generator boundaries, and root filters stay scoped to the root resource even
  when projections use `forEach`, `unionAll`, or branch-local `where`.
- SOF-VD-08 HISTORIAN fresh rerun (2026-06-01): Verified clean against
  official SQL-on-FHIR v2 `unionAll` semantics. `unionAll` concatenates branch
  rowsets without de-duplicating, branch schemas must match by count/name/order/
  declared FHIR type/collection flag, and nested `unionAll` composes like an
  ordinary `select` rowset. Branch-local `where` filters stay branch scoped,
  root/select filters wrap their own scope, and direct dataclass
  `Select.unionAll=[]` remains the absent/default state even though present
  official JSON `unionAll: []` is rejected.
- SOF-VD-08 EXPLORER fresh rerun (2026-06-01): Verified clean with pathological
  `unionAll` compositions across parser, serializer, direct dataclass,
  SQL-generation, native-loaded DuckDB FHIRPath, and forced Python fallback.
  Keep coverage for duplicate-preserving branches, scoped root/branch `where`,
  `forEachOrNull` null-valued branch rows, nested `unionAll`, `repeat` branches,
  malformed direct dataclass items, and branch schema mismatches together.
- SOF-VD-07 EXPLORER fresh rerun (2026-06-01): SQL row order after
  repeat-level filtering is not a conformance signal by itself. The repeat
  generator provides `%rowIndex` for traversal position, and probes should
  assert ordering-sensitive behavior through `%rowIndex` rather than relying
  on unsorted physical DuckDB result order.
- SOF-VD-05 SKEPTIC fresh rerun (2026-06-01): Fresh nested-select probes
  verified parser, `to_dict()`, direct `SQLGenerator`, native-loaded DuckDB,
  and forced Python fallback behavior for recursive `select.select`
  contentReference semantics. Child selects inherit parent `forEach`/
  `forEachOrNull` focus, no-iterator children default to `$this`, parent/child
  and sibling rowsets compose by the SQL-on-FHIR recursive Cartesian model, and
  an empty nested select under a column-bearing parent behaves as an identity
  rowset. Preserve duplicate-name checks across parent/child select recursion.
- SOF-VD-05 HISTORIAN fresh rerun (2026-06-01): Verified clean against the
  official nested-select and multiple-select definitions. Recursive
  `select.select` contentReference behavior is preserved through parser,
  serializer, direct dataclass generation, native-loaded DuckDB execution, and
  forced Python fallback. A parent `forEachOrNull` with no match produces a
  null-preserved row, and child columns in that null row are SQL NULL even when
  the child column is collection-valued; do not normalize those null-row
  values to empty arrays.
- SOF-VD-09 EXPLORER verified clean (2026-05-20): Root `where`
  predicates that produce empty/null, non-Boolean strings such as `"true"`,
  or multi-item Boolean collections such as `true | false` are not inclusion
  signals. Generated SQL requires exact singleton Boolean true and preserves
  root-resource scope for `$this`, leading `%resource`, and embedded
  `%resource`/`%rootResource` expressions in both native C++ and forced Python
  fallback execution.
- SOF-VD-09 HISTORIAN verified clean (2026-05-20): A valid FHIRPath
  expression used as root `where` that returns a non-Boolean scalar, such as
  `id`, `'true'`, or `1`, is not a row-inclusion signal. Generated
  ViewDefinition SQL requires exact singleton Boolean true
  (`fhirpath_json(...) = '[true]'`), so these cases are excluded
  row-resiliently in both native C++ and forced Python fallback execution.
- SOF-VD-05 SKEPTIC (2026-05-20): A nested child `forEach` under an
  enclosing `forEachOrNull` keeps its own inner-flattening semantics. If the
  outer `forEachOrNull` creates a NULL row and the child `forEach` has no
  collection to iterate, that child branch may produce no row. This matches the
  SQL-on-FHIR functional model precedence (`forEachOrNull` then `select`) and
  the official `foreach.json` unionAll cases, where null-preserved rows are not
  duplicated by child `forEach` branches.
- SOF-VD-01 SKEPTIC (2026-05-20): With `SQLGenerator(source_table="resources")`, generated SQL must add a `json_extract_string(t.resource, '$.resourceType') = '<resource>'` filter. This preserves one ViewDefinition's single root resource type when several resource types share one physical table.
- SOF-VD-01 HISTORIAN verified clean (2026-05-20): `profile` and `fhirVersion` are logical-model declarations parsed and preserved on `ViewDefinition`; they do not currently change generated SQL. Root resource execution still comes from `resource` plus the physical table/resourceType filter contract.
- SOF-VD-01 EXPLORER verified clean (2026-05-20): A root `Patient` ViewDefinition over a shared mixed-resource table should filter out non-Patient rows while still allowing zero-or-more output rows per Patient. `forEachOrNull` preserving a Patient row with null nested columns is required behavior, not a leak from the resourceType filter.
- SOF-VD-01 EXPLORER fresh rerun (2026-05-31): Parser input,
  direct dataclass construction, `to_dict()`, `SQLGenerator(source_table=...)`,
  and DuckDB execution all preserve the single-root-resource contract after the
  SKEPTIC/HISTORIAN fixes. A shared mixed `resources` table must filter rows by
  the validated `ViewDefinition.resource`, while `forEachOrNull` may still
  produce a null-valued child row for a matching resource with no child
  collection. Root `profile` and `fhirVersion` declarations remain
  validated/preserved metadata and do not change row-producing SQL semantics.
- SOF-VD-02 HISTORIAN fresh rerun (2026-05-31): It is expected that
  SQL-on-FHIR built-in FHIRPath environment variables remain unresolved by the
  user constant resolver. `%resource`, `%rootResource`, `%context`, `%rowIndex`,
  and `%ucum` are runtime variables, while any other undefined `%name` is a
  user constant error.

## Architecture

- SOF-VD-09 SKEPTIC (2026-05-20): Treat `where` as a
  ViewDefinition-specific exact-Boolean SQL boundary. Public convenience UDFs
  such as `fhirpath_bool` may remain permissive for broader SQL callers, but
  generated SQL-on-FHIR filters must require the FHIRPath result to serialize
  as singleton Boolean true and must preserve root/current context routing.
  Keep `where` metadata validation centralized in `types.py` and reused by
  parser, public constructor, and generator guard paths.
- SOF-VD-08 EXPLORER (2026-05-20): Keep `unionAll` effective schema
  extraction centralized. Deprecated/importable helpers such as
  `UnionGenerator.validate_union_columns()` may be legacy, but while public
  they must delegate to the same `(name, type, collection)` schema boundary as
  `generate_union_all()` and main `SQLGenerator`.
- SOF-VD-08 SKEPTIC (2026-05-20): Treat `unionAll` as a rowset-producing
  select expression, not as a top-level SQL string mode. SQL generation expands
  union branches into alternatives, then composes those alternatives with
  sibling selects via the same rowset cross-join semantics as ordinary nested
  selects. Effective schema collection is the shared source for duplicate
  output-name validation and branch compatibility.
- SOF-VD-05 EXPLORER (2026-05-20): Treat `unionAll` output schema as
  name/order/FHIR-type/collection-cardinality, not just a sequence of SQL
  aliases. Parser validation and direct generator dataclass guardrails must
  enforce the same recursive container boundaries for `column`, `select`, and
  `unionAll` before SQL generation starts.
- SOF-VD-05 HISTORIAN (2026-05-20): Treat nested `select` and `unionAll`
  as the same recursive `ViewDefinition.select` grammar at every depth.
  Parent context inheritance includes explicit iterators and the implicit
  default `$this` context; hoisting/generation logic must not special-case
  only iterator parents.
- SOF-VD-05 SKEPTIC (2026-05-20): Preserve the official row-composition
  layering for nested selects. `forEachOrNull` is a row-preserving iterator for
  its own expression, while descendant `select`, child `forEach`, and
  `unionAll` composition still follow their normal row-set semantics; do not
  broaden child iteration behavior based only on an enclosing null-preserved
  context.
- SOF-VD-03 EXPLORER (2026-05-20): Keep select iteration field and
  `column.collection` validation centralized in `types.py` helpers and reused
  by parser, public `ViewDefinition.from_dict()`, and generator direct-input
  guard paths. Parser/public constructors should fail typed logical-model shape
  errors before SQL generation; generator guards are the final safety net for
  manually constructed dataclasses.
- SOF-VD-03 HISTORIAN (2026-05-20): Keep `unionAll` validation split into two
  concerns: branch alternatives must match each other by column name/order, and
  each effective branch schema must remain duplicate-free against sibling and
  parent projected columns. Do not collapse those rules into a global duplicate
  check that rejects legitimate matching branch schemas.
- SOF-VD-03 SKEPTIC (2026-05-20): Keep ViewDefinition output column
  validation centralized through shared type helpers and reused by parser and
  public `ViewDefinition.from_dict()`. Keep generator-side column-name
  validation as the final guard for direct dataclass construction, but do not
  reuse the stricter SQL-on-FHIR `sql-name` rule for implementation-controlled
  table references.
- SOF-VD-04 SKEPTIC (2026-05-20): Keep `collection`, `type`, and `tag`
  validation split by responsibility: parser/types enforce logical-model JSON
  shape and URI/tag metadata, while generator execution guards enforce
  result-cardinality and only safe runtime type checks. Broad `type().name`
  wrapping over all FHIRPath expressions regresses valid literals, functions,
  and nested unrolled element contexts.
- SOF-VD-04 HISTORIAN (2026-05-20): Element-ID `column.type` declarations are
  FHIR element-shape metadata, not runtime `type().name` strings. `$this`
  paths need their own JSON-shape guard because they intentionally bypass
  normal path navigation and may point at a complex current focus.
- SOF-VD-01 EXPLORER (2026-05-20): Keep root metadata validation centralized in `metadata.py`; parser and generator should consume shared ResourceType/FHIRVersion constants instead of drifting into separate allowlists.
- SOF-VD-01 SKEPTIC fresh rerun (2026-05-31): Keep logical-model
  root-field primitive/container validators centralized in `types.py`.
  Parser, serializer, and direct generator guard paths must consume the same
  helpers for `resource`, `profile`, `fhirVersion`, and CanonicalResource
  metadata so direct dataclass construction cannot bypass strict JSON parsing.
- SOF-VD-01 EXPLORER fresh rerun (2026-05-31): Keep the root-resource
  execution contract end-to-end: strict parser/dataclass validation feeds one
  validated `resource` code into the generator, shared-table SQL injects the
  explicit `resourceType` predicate, and FHIRPath column/iterator execution
  stays on the registered DuckDB UDF surface for both native and forced Python
  fallback registrations.
- SOF-VD-02 SKEPTIC (2026-05-20): Keep constant `name` and `value[x]` validation metadata centralized in `types.py` so parser and public convenience constructors enforce the same supported field set and exactly-one behavior.
- SOF-VD-02 SKEPTIC fresh rerun (2026-05-31): Treat direct `Constant`
  dataclass input and `Constant.to_dict()` as official logical-model
  boundaries. They must reuse the same `types.py` value[x] metadata and
  primitive validators as parser dictionaries. Constant resolver construction
  must reject duplicate names, and undefined user constants must raise at the
  resolver boundary; do not rely on downstream FHIRPath evaluation to discover
  those errors.
- SOF-VD-02 HISTORIAN (2026-05-20): Keep FHIR primitive constant value
  validation centralized before substitution. SQL generation should only consume
  parsed `Constant` objects through `ConstantResolver`; it must not rediscover
  `value[x]` fields or rely on DuckDB/FHIRPath coercion to reject invalid
  primitive constants later.
- SOF-VD-02 HISTORIAN fresh rerun (2026-05-31): Treat `types.py` as the
  constant value-choice metadata owner, `parser.py` and `Constant.to_dict()` as
  logical-model boundaries, `constants.py` as the sole lexical substitution
  boundary, and `generator.py` as a consumer of already validated `Constant`
  objects. Do not add parallel constant allowlists or regex-only replacement in
  generator code.
- SOF-VD-02 EXPLORER (2026-05-20): Keep FHIRPath lexical scanning for
  constants centralized in `constants.py`; generator validation and substitution
  must share the same scanner so `%name` handling cannot drift between
  preflight and execution.
- SOF-VD-01 SKEPTIC fixed (2026-08-23): `FHIR_VERSION_CODES` in
  `fhir4ds/viewdef/metadata.py` is a stale R4B-era 42-code three-segment set.
  The SQL-on-FHIR IG (3.0.0-ballot) builds on FHIR 6.0.0-ballot5 whose
  REQUIRED FHIR-version binding (http://hl7.org/fhir/ValueSet/FHIR-version,
  R6 code system) contains only 24 two-segment codes (`4.0`, `5.0`, `6.0`,
  ...). Spec-valid codes were rejected and spec-invalid codes accepted. Fix:
replaced the set with the official 24-code binding (two-segment
[publication].[major]: 4.0, 5.0, 6.0, ...); three-segment (4.0.1) and
milestone codes (5.0.0-snapshot1) are now correctly REJECTED per the
required binding. When FHIR publishes new versions, refresh this set from
https://build.fhir.org/codesystem-FHIR-version.json.
  All other chunk elements verified clean (resource binding, profile
  informative semantics + canonical validation, shared-table resourceType
  root-row filter incl. unionAll branches and contained-resource
  non-leakage, zero/multi-row semantics, default per-type table, generator
  reuse state, official view_resource.json incl. expectError). Probe:
  `.temp/qa/sof_vd01_skeptic_2026_08_23/probe.py`.

- SOF-VD-02 EXPLORER (2026-08-23): `birthDate + %Years years` is REJECTED with
  an explicit ValidationError by design: FHIRPath quantity literals are
  Number + unit, and an external constant is a term, so `%Years years` is
  ungrammatical even though the substituted text would lex as a quantity.
  Grammar validation runs on the pre-substitution expression; keep it that
  way. Also verified (fixed, see Known Fragile Areas): bare boolean-constant
  columns must execute without column.type — Boolean is a FHIR primitive;
  `true`/`false` are literals, not navigation, and must NOT match
  `_SIMPLE_FHIRPATH_NAV_RE` guard routing. OPEN DEFERRAL (QA-002 LOW):
  constants named after FHIRPath builtins (`resource`, `context`, `ucum`,
  `rootResource`, `rowIndex`) parse but the builtin always wins at
  `%name` resolution — spec is silent; consider a parse-time warning/error
  when upstream clarifies.

- SOF-VD-03 SKEPTIC (2026-08-23): Select chunk verified compliant. NOT A BUG:
  sibling top-level `select` blocks are CROSS JOINED (per IG notes "Multiple
  Select Expressions"), not UNIONed — do not "fix" this. NOT A BUG: unionAll
  branch column matching is enforced at generation time (not parse time) with
  a branch-diff error — spec only requires implementations to report an error.
  NOT A BUG: `column.description` is retained via `to_dict()` roundtrip but not
  emitted as a DDL COMMENT — spec defines it as documentation only. NOT A BUG:
  SQL-reserved keywords as column names (`select`, `order`, ...) parse and
  execute (identifiers are quoted). Fixed this launch: permissive-mode
  collection preflight warning falsely claimed truncation ("only the first
  will be used"); text now states the runtime guard raises per spec
  (Select.column.collection SHALL). Deferred (LOW): runtime guard message
  conflates multi-value cardinality violations with missing column.type
  (single boolean guard condition; suite pins the fragment).

- SOF-VD-04 HISTORIAN (2026-08-23): Column chunk (collection/type/tag) verified
  against the canonical v2 2.0.0 StructureDefinition (HL7/sql-on-fhir releases
  branch, ig/2.0.0/StructureDefinition-ViewDefinition.json; saved at
  `.temp/qa/sof_vd04_historian/sd-viewdefinition-v2.json` — the live CI build now
  serves v3.0.0-ballot). Conformant incl. sql-name on column.name, duplicate
  column-name rejection, complex/primitive collection LIST output, decimal<-int
  widening, string<-code acceptance, complex-under-primitive-declaration runtime
  errors, native/fallback parity throughout. Fixed this launch (LOW diagnostic):
  `_is_element_id_type` previously classified ANY dotted string as element-ID
  notation, so absolute URIs with dots ('HTTP://…', third-party SD URLs,
  'urn:oid:…') got the misleading cross-resource element-ID error; it now
  requires a colon-free dotted path and such URIs raise the actionable
  "Unsupported ViewDefinition column type" error. NOT A BUG: same-resource
  element-ID misdeclaration (type 'Patient.contact' on a HumanName path) is
  unreported — spec verb is "should", backbones are not runtime-typeable
  (portable runtime-guard doctrine, SOF-VD-04 SKEPTIC).

- SOF-VD-05 HISTORIAN (2026-08-23): nested-select chunk re-audited with new
  composition probes (19/19, `~/src/fhir4ds/.temp/qa/sof_vd05_historian/probe.py`)
  on top of the SKEPTIC fixes (unknown select-field rejection + minItems:1 empty
  containers — both re-verified at depth-3 and inside unionAll branches). Newly
  pinned conformant: forEachOrNull-parent + child-forEach empty-part suppression
  and null-preservation; per-focus `where` under forEach; unionAll branch
  containing a nested select+forEach (rows set-equal; unionAll row order is
  explicitly unpinned by the spec — never order-assert across union branches);
  %rowIndex reset in a nested unionAll branch; nested select under repeat;
  constants in depth-3 nested where; duplicate names across nested select vs
  unionAll branch and at depth 4; 25-level identity nesting; %resource at depth.
  NOT A BUG (QA-001 LOW INTENDED): `fhirpath_repeat` collects only complex (dict)
  elements (udf.py `_evaluate_repeat_expression` isinstance-dict filter), so
  primitive-yielding repeat paths like ["contact.name.given"] return empty on BOTH
  engines. The v2 SD (2.0.0 releases) defines NO select.repeat element — repeat is
  pinned solely by the legacy sql-on-fhir.js fixture suite, whose repeat paths all
  traverse objects, and upstream sof-js (main) no longer implements repeat. Do not
  "fix" without a fixture pin. Also re-pinned: column `type` must match the FHIR
  primitive type of the path at runtime ("string" on birthDate errors — declare
  "date"), and `repeat` is an array of FHIRPath strings.

- SOF-VD-06 SKEPTIC (2026-08-23): forEach/forEachOrNull chunk re-audited against
  the canonical v2 `StructureDefinition-ViewDefinition-notes.md` Process(S,N)
  formal semantics (fetched from FHIR/sql-on-fhir-v2 main) plus the sql-on-fhir.js
  reference implementation (`forEach()`/`forEachOrNull()`/`select()` in
  sof-js/src/index.js). Zero CRITICAL/HIGH/MEDIUM divergences; 144/144 conformance
  and 1185 pytest green. Pinned conformant behaviors (do not regress): singleton
  foci (e.g. `forEach: "gender"`, `count()`, boolean) yield exactly one row on
  both forEach and forEachOrNull; collection=true column is `[]` on a real focus
  with empty result (Process step 2) but SQL NULL on the forEachOrNull-preserved
  null row (step 3 binds null, not []); `%rowIndex` is 0 on the preserved null row
  (step 3.1) and 0 at top level; sibling iterators carry independent
  `%rowIndex` sequences; `%context` tracks the iterated focus (Process evaluates
  `fhirpath(col.path, f)`, consistent with reference envVars); duplicate
  `forEach` JSON keys fall through JSON last-wins exactly like the reference
  JSON.parse (NOT A BUG); local spec_tests foreach/row_index/where JSONs are
  byte-identical to upstream FHIR/sql-on-fhir.js tests. Doctrine note: v2 removed
  `Select.where` (moved to `ViewDefinition.where`); our select-level where
  (SOF-VD-09 superset) is evaluated per iterated focus when combined with forEach
  on the same select — the reference impl instead drops such where entirely; our
  per-focus reading follows Process step 2 and is the pinned behavior.

- SOF-VD-06 EXPLORER (2026-08-23): third clean launch, chunk closed. New
  parity-verified pins: heavy-FHIRPath forEach targets (exists-gated,
  where().first(), iif-driven, extension.where, contained.ofType fast path),
  JSON-null array elements excluded from iteration with %rowIndex counting the
  filtered collection, evaluation-error forEach degrades to tolerant-empty
  (forEach 0 rows / forEachOrNull 1 null row, both engines — Process(S,N)
  silent on errors), list-valued %constants inexpressible per SD (parser
  rejection correct), %rowIndex arithmetic/where at depth 3-5, depth-5 = one
  flat JOIN LATERAL per level. Do NOT raise on iterator evaluation errors or
  iterate null elements — both are pinned.

- SOF-VD-09 EXPLORER (2026-08-23): fourth launch, clean — chunk SOF-VD-09
  (root ViewDefinition.where) closed. Boundary pins, all native==fallback:
  56 AND-chained root wheres lower to ONE flat WHERE (no nested subqueries);
  heavy where trees (nested where()/exists()/iif + `birthDate + 10 years >
  @2000-01-01`) correct; HISTORIAN's prefix-mixed-focus fail-loud guard holds
  at forEach depth, inside unionAll branches, and under 3-level iterator
  stacks; absent/JSON-null where operands exclude on every probed type;
  collection-boolean where results ({true,true}, {true,false} via
  `name.select(...)`) EXCLUDE the row (FHIRPath: only singleton true is true)
  — NOT A BUG registry; where.description round-trips 5KB unicode/markdown
  exactly; root where composes with resourceType guard on mixed shared tables
  at 400 rows; non-boolean where results (numeric/string/string-collection)
  exclude; `%constant` refs in where work; unknown `%bogus` builtins fail loud.
  Probe trap to avoid: when hand-rolling P(...) builders, `"female" if i % 2
  else "male"` maps ODD→female — verify builder vs expectation before logging
  volume-test diffs (cost ~1h this launch).

- SOF-VD-12 SKEPTIC (2026-08-23): chunk Profiling/Shareable/Tabular/Mappings/
  XML/JSON closed CLEAN at iteration 1 after 1 fix. PIN: the Shareable/
  Tabular profile SDs exist ONLY in the 3.0.0-ballot era (upstream added
  2026-08-06/07, commits b5c475b2/ea6a303d "Ballot prep fixes"); their
  canonical URLs have ALWAYS been http://hl7.org/fhir/uv/sql-on-fhir/
  StructureDefinition/{Shareable,Tabular}ViewDefinition (also the form the
  official ShareablePatientDemographics example declares). metadata.py now
  recognizes BOTH those and the legacy https://sql-on-fhir.org/ig/... via
  SHAREABLE/TABULAR_VIEWDEFINITION_PROFILE_CANONICALS alias frozensets —
  add future canonicals to the registry, never as branch logic. Verified-good:
  full CanonicalResource metadata (publisher/experimental/purpose/copyright/
  contact/useContext/identifier/mapping/language/text/extension) round-trips
  verbatim via extra_fields; versioned meta.profile canonicals (url|ver)
  recognized; XML rejected with explicit ParseError (documented unsupported);
  profiled VDs execute end-to-end; ShareablePatientDemographics output exact
  (getResourceKey()→"Patient/<id>"). Engine stance (NOT A BUG registry):
  profile conformance is validator-level; this engine enforces the two
  profiles it knows at parse AND to_dict; unknown profile canonicals are
  accepted without enforcement. Gates: viewdef pytest 1232, ViewDef 144/144,
  master 2832/2832; md5 fhirpath 57d0634b…, cql c5b22d58… repo==site-packages
  (Python-only fix). Probes: .temp/qa/sof_vd12_skeptic/.
- SOF-VD-12 HISTORIAN 2nd launch (2026-08-23): Shareable/Tabular rule set is
  COMPLETE. Enumerated every differential constraint from the ACTUAL upstream
  profile SDs (HL7/sql-on-fhir HEAD `input/resources/viewdefinition/
  StructureDefinition-{Shareable,Tabular}ViewDefinition.xml` AND the canonical
  ig/2.0.0 build — both identical): Shareable = url/name/fhirVersion/
  select.column.type min=1; Tabular = INV no-collections + INV primitives-only
  (18-type list byte-identical to TABULAR_PRIMITIVE_TYPE_NAMES). Enforcement
  holds at ALL nesting depths (select.select AND select.unionAll via
  _iter_select_columns). Versioned canonicals enforce; foreign unknown
  canonicals ignored + retained (official sof-js validator never inspects
  meta.profile). NOT A BUG pins: (1) plain VD without `status` parses — base
  SD snapshot says 1..1 but official validator requires only
  ['resource','select'] (validator outranks prose); profiled VDs missing
  status ARE rejected (engine stricter, documented). (2) Full-URI Column.type
  (http://hl7.org/fhir/StructureDefinition/code) accepted + normalized to the
  primitive name — 2.0.0 column.type is `uri`; ColumnType.normalize_name
  doctrine. Official 2.0.0 Binary-ShareablePatientDemographics round-trips
  BYTE-IDENTICAL and executes (0 rows without `use='official'` name is correct
  — forEach inner-join). Gates: viewdef pytest 1232, ViewDef 144/144, master
  2832/2832, md5 57d0634b/c5b22d58 repo==site-packages. Probes:
  .temp/qa/sof_vd12_historian2/.

## SOF-VD-13 EXPLORER launch note (2026-08-24)
- Fixed QA-001 (LOW): cnl-0 name warning in `parser.py:validate_view_definition`
  gated on unicode-aware `str.isupper()`; spec regex first-char class [A-Z] is
  ASCII-only. Now an explicit `"A" <= name[0] <= "Z"` range check. Regression:
  `TestCnl0NameWarningPerSpecG2::test_non_ascii_capital_name_warns`. Only
  reachable via directly-constructed ViewDefinition objects — JSON parse raises
  the sql-name ParseError first.
- NOT A BUG Registry additions:
  - `generate_view_sql()` intentionally does not log/return validator warnings;
    programmatic capture is the exported `validate_view_definition()` list.
    The sql-on-fhir.js reference surfaces no cnl warnings either.
  - Empty-string `column.tag.name` is a parse error (1..1 string, opaque
    metadata but non-empty).
  - Non-string (numeric/None) top-level dict keys — impossible in JSON — are
    stringified into extra_fields and round-trip JSON-serializably.
- Verified clean: cnl-1 warns exactly once for any |/# combo incl. multiple;
  warn-worthy urls generate SQL and execute end-to-end in DuckDB; urn:uuid,
  unicode, and 3000-char urls parse without spurious warnings; cnl-0 warns
  once at 256 chars and 1 char; tag 'ansi/type'-style slashed names do NOT
  warn (SOF-VD-04 note confirmed); extra_fields retains nested nulls, 100KB
  values, case-colliding keys (Note/URL); text.div retention-only for CDATA,
  entities, xmlns, malformed xhtml; profile[]/meta.profile[] accept |version.
- Probes: ~/src/fhir4ds/.temp/qa/ (inline heredocs); gate log
  .temp/qa/gate.log (2832/2832).

## Evolution iter 13 / Domain 5 SKEPTIC (2026-09-20, duckdb 1.5.5 campaign)

CLEAN — 20+ case battery, zero defects. Pins re-verified on duckdb
1.5.5: forEachOrNull preserves rows for absent paths (root-level,
unionAll branches, sibling selects); forEach empty suppression
(cartesian zero); typed columns (boolean/date/decimal, absent → NULL);
collection=true flattening; collection=false runtime multi-value typed
error; name-collision rejection; unionAll arm model (no standalone base
row); %rowIndex; %rootResource at depth; forEach over singleton
collections; constants (int/bool/tiny decimal; int64 beyond int32 range
raises typed ConstantResolutionError per SOF-VD-02).

INTENDED pin (select-level where is the fhir4ds draft-spec extension):
where conditions inside a forEachOrNull context are null-wrapped
(`({var} IS NULL OR cond)`) so the null-preserved row survives where
filters — by design (generator.py `_process_selects`), keep wrapped.

## Evolution iters 14-15 / Domain 5 HISTORIAN+EXPLORER (2026-09-20)

- it14 HISTORIAN CLEAN: 144/144 official spec_tests across all 22
  categories on live duckdb 1.5.5; API surface (generate_view_sql
  facade with dict AND ViewDefinition input, CREATE VIEW
  materialization, parse/to_dict round-trip regeneration) all
  row-identical. NOTE: bare SQLGenerator() defaults to per-type tables
  (`patients`) — pass source_table="resources" for a shared table.
- it15 EXPLORER CLEAN: deep nesting (children() chains suppress via
  cartesian-zero when primitives have no children — spec semantics),
  250-column wide views, exotic FHIRPath column paths, constants in
  forEach where-paths, unionAll combinatorics, empty/null/unicode
  inputs. Duplicate column names across the select tree correctly
  rejected (official unionAll form = sibling selects with matching
  branch column names — distinct from enclosing+branch names).
- Domain 5 CLOSED (iters 13-15: three consecutive CLEAN personalities).

## IPS library (2026-12-11) — what the next person must not re-learn

`fhir4ds/viewdef/resources/ips/` is package data alongside `resources/omop/`: a manifest,
21 ViewDefinition bodies, three SQLQuery `Library` resources (base64 SQL), and a demo
corpus in `demo/` (the official `hl7.fhir.uv.ips#2.0.1` example bundles plus ONE
synthesised document). `fhir4ds/viewdef/ips_runner.py::create_ips_views` composes it
through the shared `runner.run_composition`; `conformance/scripts/run_ips.py` (38 checks)
is wired into the master gate as "IPS Patient Summary".

**`resolve()` is INERT inside a ViewDefinition.** The DuckDB FHIRPath UDF never sets the
data root, so `section.entry.reference.resolve()` silently yields nothing. Do not model
any Bundle-document traversal on `resolve()`. The IPS library emits reference strings and
`getResourceKey()`, and the `section-content` query joins them.

**A `urn:uuid` fullUrl is unique only WITHIN a document.** Two example bundles in the
corpus are variants that reuse every uuid. Every content view therefore carries
`document_id` and the join is scoped to it — without that, per-document counts double
(measured: 88 section-content rows instead of 70, every medication row twice).

**The section model is sixteen, not six, and sections DO NOT NEST.** `Composition.section`
is `3..*` with sixteen slices, and `section.section` is `0..0` in every one of them (base FHIR
allows subsections; IPS 2.0.1 closes them). Problems `11450-4`, Allergies `48765-2`,
Medications `10160-0` are `1..1`; Immunizations `11369-6`, Results `30954-2`, Procedures
`47519-4`, Devices `46264-8`, Advance Directives `42348-3`, Alerts `104605-1`, Functional
Status `47420-5`, Past Problems `11348-0`, Pregnancy `10162-6`, Patient Story `81338-6`,
Plan of Care `18776-5`, Social History `29762-2`, Vital Signs `8716-3` are `0..1`. Each
section also requires `code`, `title` and `text` 1..1. An earlier fixture here carried a
nested Results → Laboratory subsection and a test pinned its row: that fixture was not a
conformant document. The views stay lenient (a real document that nests still extracts),
`ips.structure` measures it (`all_section_count - section_count`) and `ips.ips_conformance`
reports `NESTED_SECTION`. Any composer must emit flat sections.

**A required section with no entries SHALL carry an emptyReason** (invariant `ips-comp-1`,
Empty Sections & Missing Data): that finding is an ERROR. Not every finding is: the
IG slices `Composition.section` OPEN on `code` and each section's `entry` OPEN as well (Design
Conventions), so an unrecognised or absent section code and an entry of an unlisted type are
CONFORMANT and are reported as warnings. I had those three as errors. The IG's codes for it are `unavailable`
or `not-asked`; `unkw` is not what the guidance names. To state absence explicitly, a resource
coded SNOMED `1287211007` "No information available" is the IG's recommendation.

**`ips.ips_conformance` is structural, and it is not profile validation.** It reports the
rules the profiles state about the document's shape (envelope counts, the fixed `60591-5`
type, `fullUrl` on every entry, section code/title/narrative, permitted entry resource types
per section, the three required sections). Whether a Condition satisfies the IPS Condition
profile needs the reference validator. The shipped corpus must have ZERO findings (the
conformance suite asserts it), so a new finding is either a bad document or a bad rule.

**Bundle entry slicing is OPEN** (discriminators type and profile), with named slices for
particular profiles. Any resource type may appear in a document Bundle; do not treat the
list of slices as an allow-list.

**No arithmetic inside a FHIRPath column.** `a.count() - b.count()` as one ViewDefinition
column did not evaluate reliably (it read as negative on every document). Expose both counts
and subtract in SQL. And `div` is a reserved word: write ``text.`div` ``.

**Four outcomes that must stay distinct** (see the docs page): a "no known X" resource
(flagged `is_no_known` in the query, never filtered), a section that is present and empty
*with* an `emptyReason`, one that is empty *without* it, and a section that is absent
(no row). Collapsing them turns "nobody looked" into "no allergies".

**Views carry no vocabulary constants** — the section codes and the seven "no known / no information"
concepts (including SNOMED 1287211007) live in the query SQL, and `test_ips_views.py::test_no_view_carries_a_vocabulary_or_clinical_constant`
enforces it by walking every `path`/`forEach`/`repeat` expression (not the descriptions,
which legitimately say "LOINC").

**Naming:** the composition runner materialises a view under its FILE STEM minus `-view`
(`problem-view.json` → `ips.problem`), while an SQLQuery keeps its manifest key
(`ips.ips_document_summary`). Query SQL must therefore reference `ips.problem`, not
`ips.ips_problem_view`.

## IPS composition, `$summary` (2026-12-11) — what the next person must not re-learn

`fhir4ds/viewdef/ips_summary.py::compose(con, ...)` builds an IPS document from a patient's
resources in `resources` (the `FHIRDataLoader` table, which carries `patient_ref`). CQL decides
section membership (`resources/ips/summary/grouping.cql`), a SQLQuery Library assembles the
document (`summary/composer.json`), and `ips.ips_conformance` read back through the views is
the acceptance test: a composed document has ZERO findings.

**A define without `return` keeps `patient_id`**; a define with `return Tuple {...}` selects the
value alone and loses it (the single-column value-projection invariant), and two patients with
identical content collapse into one row. Compose from whole-row defines.

**Bind parameters by walking the SQL left to right** (`ips_summary._bind`). DuckDB binds `?`
positionally; grouping values by parameter name silently filtered every event-dated section by
an empty date window (14 placeholders, values in the wrong order, no error). And never name a
parameter in a SQL comment: DuckDB counts `$name` there as a parameter and ignores a `?` there.

**`ORDER BY` inside an aggregate is not honoured under `GROUP BY`.** Arrays in the composer are
ordered by sorting structs carrying the sort keys alongside the JSON value (`list_sort(list({'ord': ..., 'v': ...}))`),
and the final query ends with `ORDER BY c.patient_id`. Two runs of the same input differing is the symptom.

**Do NOT use `exists (X.<multi>.coding.code V where V = ...)` in `grouping.cql`:** precomputed
retrieve columns lower that pattern to scalar `fhirpath_text(...)`, which inspects only index 0 and
silently misses non-first codings/categories. Use `'code' in X.<multi>.coding.code` or
`exists (X.<multi>.coding.code intersect { ... })`, both of which lower to the full
`from_json(fhirpath(...), '["VARCHAR"]')` list. And in `composer.json`, DuckDB's `json_tree`
returns `j.value` as JSON-quoted text — always unquote with `json_extract_string(j.value, '$')`
when `j.type = 'VARCHAR'` and scope joins by `patient_ref IS NULL OR patient_ref = patient_id`.

**Sections do not nest and the composer never nests them.** A section with no entries is
omitted when optional and carries `emptyReason: unavailable` when required (ips-comp-1).

**The real-engine check is a REPLAY, and four things are easy to get wrong in it**
(`operations/tests/test_wasm_parity_ips_summary.py`; use `wasm_real`, which skips without a
browser and fails in CI). (1) `RealWasmEngine.job()` installs NO macros unless you call
`use_reference(...)`: without it `CQLListContainsEq` is "missing" and it looks like a product
gap. (2) `prepare()` creates the `ips_summary` schema; a replay that skips that statement fails
on the first assignment. (3) A browser job takes text, not parameters: inline bound values as
literals on the desktop side. (4) A result's rows are `{column: [typeof, text]}`. In a worktree
set `FHIR4DS_WASM_NODE_MODULES` to a checkout that ran `npm install`, and run it uncapped.

**The official fixtures are the referee, with one trap.** `IPS-examples-Bundle-with-immunization`
has a Patient whose `id` differs from the `urn:uuid` every other resource cites. Stripped to
loose resources, the loader attributes the Patient under one key and its data under another, so
nothing composes for it: its agreement floor is 0 by design, not by neglect.

**The two known disagreements** with `bundle-ips-all-sections` both need a rule the IG does not
state: which `Condition` is a functional-status one, and a `Consent` the official summary also
lists under Patient Story. See `fhir4ds-private`, "IPS terminology brief".

**Read the StructureDefinition before calling something a terminology gap.** The Pregnancy
entry was the third "known disagreement", explained for a week as needing an unpublished value
set. `Composition-uv-ips` names the two profiles the section permits and each fixes or binds
its LOINC code to a set the IG enumerates (status `82810-3`; `edd-method-uv-ips`;
`pregnancies-summary-uv-ips`). The rule existed; a category predicate was looking in the wrong
place, because those observations carry no `Observation.category`. An enumerated IG value set
needs no terminology service: copy the published resource and add `compose.include[].concept`
as the expansion. The same reading corrected the conformance report: `section.code` is `1..1`
on the base element, so an uncoded section is an ERROR, and open slicing only forgives a code
IPS does not define.

