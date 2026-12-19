# History — ViewDefinition

Dated records, moved VERBATIM from `fhir4ds/viewdef/AGENTS.md`. Each entry keeps its id
(`VD###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| VD006 | SOF-VD-13 EXPLORER launch note (2026-08-24) | fhir4ds/viewdef/AGENTS.md |
| VD007 | Evolution iter 13 / Domain 5 SKEPTIC (2026-09-20, duckdb 1.5.5 campaign) | fhir4ds/viewdef/AGENTS.md |
| VD008 | Evolution iters 14-15 / Domain 5 HISTORIAN+EXPLORER (2026-09-20) | fhir4ds/viewdef/AGENTS.md |

<a id="VD006"></a>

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


<a id="VD007"></a>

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


<a id="VD008"></a>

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


