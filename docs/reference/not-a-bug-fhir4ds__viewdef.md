# Rules — ViewDefinition

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/viewdef/AGENTS.md`. Each entry keeps its id
(`VD###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| VD004 | NOT A BUG Registry | fhir4ds/viewdef/AGENTS.md |

<a id="VD004"></a>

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


