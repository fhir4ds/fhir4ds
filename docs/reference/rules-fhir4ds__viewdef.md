# Rules — ViewDefinition

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/viewdef/AGENTS.md`. Each entry keeps its id
(`VD###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| VD002 | SQLQuery composition steps (2026-10-27) | fhir4ds/viewdef/AGENTS.md |
| VD005 | Architecture | fhir4ds/viewdef/AGENTS.md |
| VD009 | IPS library (2026-12-11) — what the next person must not re-learn | fhir4ds/viewdef/AGENTS.md |
| VD010 | IPS composition, `$summary` (2026-12-11) — what the next person must not re-learn | fhir4ds/viewdef/AGENTS.md |

<a id="VD002"></a>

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


<a id="VD005"></a>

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


<a id="VD009"></a>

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


<a id="VD010"></a>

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



