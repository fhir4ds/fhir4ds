# fhir4ds/viewdef — working notes

Working rules for editing the `fhir4ds/viewdef` package (SQL-on-FHIR v2 ViewDefinition → DuckDB SQL).

Architecture overview: [docs/architecture/fhir4ds__viewdef.md](../../docs/architecture/fhir4ds__viewdef.md).

## Where things are

- `fhir4ds/viewdef/parser.py` — strict official-JSON parsing boundary (typed `ParseError`); `validate_view_definition` is the permissive, warning-returning sibling. Keep the two severity levels separate.
- `fhir4ds/viewdef/types.py` — shared field validators, `Column`/`Select`/`Constant`/`Join`/`ViewDefinition` dataclasses, Tabular profile checks, `fhir_type_to_duckdb` map.
- `fhir4ds/viewdef/generator.py` — `SQLGenerator`: validation preflight, root/view joins, iterator chain, unionAll expansion, `generate()`/`generate_from_json()`.
- `fhir4ds/viewdef/constants.py` — `%constant` resolution (lexical scanner); `fhir4ds/viewdef/utils.py` — identifier quoting/folding/pluralization; `fhir4ds/viewdef/metadata.py` — allowlists.
- `fhir4ds/viewdef/runner.py` — manifest-driven composition runner; `build_composition_plan` is the pure planner and `referenced_tables` the public form of the SQLQuery dependency scan, `sql_without_literals` blanks strings and comments before it, and `reads_relation` tells whether SQL reads a given table (the dbt template in `fhir4ds/dbt` declares its DAG from all three); `omop_runner.py` / `ips_runner.py` are thin path-resolving wrappers; `ips_summary.py` composes the IPS document Bundle.
- `fhir4ds/viewdef/join.py`, `union.py`, `unnest.py` — legacy/deprecated helper surfaces preserved for compatibility; the main generator implements joins and unions inline.
- `fhir4ds/viewdef/resources/` — package data: the OMOP (v5.5) and IPS (2.0.1) libraries, manifests, demo corpora, `fhir_array_elements.json`. Resolved relative to the module files, so it must ship as package data.

## Rules to keep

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
- Every error inherits `SQLOnFHIRError`, which inherits `ValueError` on purpose (see `fhir4ds/viewdef/errors.py` lines 11 and 18-23) — callers catching `except ValueError` must keep working. Do not change the base class.
- Where predicates are strictly `fhirpath_json(...) = '[true]'` (`fhir4ds/viewdef/generator.py:2057`); never reintroduce permissive `fhirpath_bool` truthiness.
- Built-in FHIRPath variables beat user constants in resolution order (`fhir4ds/viewdef/constants.py:388`); substitution is lexical and skips string literals, backtick identifiers and comments (`constants.py:64-81`).
- Two quoting doctrines: strict `quote_identifier` for logical sql-names, loose `quote_sql_identifier` for physical relations; caller `source_table` splits on dots, engine relations are quoted whole (`fhir4ds/viewdef/generator.py:102-130`, `utils.py:36-50`).
- Keep viewdef one-way: no import of the sqlquery package, and the cql package only via relative lazy imports (see ips_summary.py lines 127-137, enforced by `fhir4ds/operations/tests/test_api_surface_contract.py`).
- Reset per-query generator state at the top of `generate()` (`_pending_chain`, `_base_type_filter_in_from`, `_alias_counter`, `_constant_resolver` — `generator.py:3095-3139`); reused instances must not leak state.
- A `collection: true` column is a list whatever the path, bare `$this`/`%context` included:
  the collection branch runs before the `$this` fast path (`generator.py::generate_column_expr`).
- Iterator aliases must start with an ASCII letter: a Decimal literal in a `forEach`
  path makes the text after the last `.` start with a digit (`generator.py::_next_alias`).
- A FHIRPath-to-FHIRPath root-join key is scalar or aborts. The guard is the join KEY
  (`generator.py::_scalar_join_key`), never a volatile `error()` in a join filter or
  inside `TRY(...)`: DuckDB re-evaluates a join filter on rows outside the match, and
  `TRY` rejects volatile functions.
- A guard runs its projection ONCE: DuckDB does not share a volatile call, so a UDF call
  spelled twice is evaluated twice. A column pays cardinality + type probe + value, the
  cardinality `CASE` outermost with its own message (`generator.py::_guard_case`,
  `_cardinality_guard`); a join key is `list_transform([fhirpath(...)], lambda _key:
  CASE ... _key[1] ...)[1]`, one `fhirpath` per side. The census of UDF calls per OMOP
  view is pinned in `tests/integration/test_qa_v0033_d05.py::TestBENCH001OneEvaluationPerGuard`
  (747 calls = the `dev` latency of the OMOP demo ladder; the 905 of the v0.0.33 guard split cost +15 %).
- Columns must stay projected at their defining chain level (carried `__col_<name>` aliases) — outer-level re-evaluation re-parses parent elements per row, a measured 12.6s → 0.19s regression (`generator.py:2368-2381`).
- unionAll branch validation is full schema equality (names, types, collection flags, order), and duplicate-name checks use only the first branch's schema (`generator.py:1959-1973`, `parser.py:580-609`).
- The OMOP contract: views extract, queries map. Mapping fixes go in `fhir4ds/viewdef/resources/omop/manifest.json` and the `sqlqueries/*.json` Libraries; vocabulary priorities live in `fhir4ds/viewdef/resources/omop/vocabulary.json` — never in generated SQL. Enforced by `fhir4ds/viewdef/tests/omop/test_no_vocabulary.py:3`.
- Do not edit `fhir4ds/viewdef/resources/ips/demo/resources.ndjson` (official CC0 IG examples); corrections go in `resources-synthetic.ndjson` (`fhir4ds/viewdef/resources/ips/demo/README.md`).
- Adding a FHIR primitive: edit `_FHIR_TYPE_TO_DUCKDB` (`types.py:1343-1347`); adding a known type: refresh `fhir4ds/fhirpath/models/r4/type2Parent.json`, not a list in `metadata.py`. New profile canonicals go into the `*_CANONICALS` frozensets (`metadata.py:14-30`).
- Adding a modeled ViewDefinition field: update the known-keys frozenset in `parser.py:663-667` or the field silently becomes an "extra".
- New public exports must be added to `__all__` in `fhir4ds/viewdef/__init__.py:58-79`, and `__version__` there must be bumped in lockstep with `fhir4ds/operations/__init__.py` (`fhir4ds/viewdef/__init__.py:56`).

## Traps

- `generate()` mutates its input (`profile`, `fhirVersion`, `resource` reassigned) and `_validate_where_shapes` rewrites `where` lists in place (`generator.py:3113-3142`, `1612-1617`).
- `Column.__post_init__` rewrites `self.type`; isinstance checks must tolerate `str` (`types.py:691-694`, `588-597`). `extra_fields` is excluded from equality (`types.py:1116`).
- A view-target join without a `view_tables` entry falls back to `<view_schema>.<view_name>` with schema defaulting to `omop` — generation succeeds but execution fails if the schema is missing (`generator.py:1098-1099`).
- forEachOrNull null-row preservation is a pinned draft-spec extension: filters wrap `(<var> IS NULL OR cond)`; union suppression keys on wrapper identity, not path (`generator.py:2408-2413`, `3015-3032`).
- Runner stem normalization is a global `.replace("-view","")` and can collide; the output-table uniqueness check (`runner.py:488-500`) must not be bypassed. A SQLQuery table with a projection is a hard error (`runner.py:573-580`).
- The `joins` feature is a fhir4ds extension not in the SQL-on-FHIR v2 spec (`fhir4ds/viewdef/__init__.py:10-26`); `join.py`/`union.py`/`unnest.py` are legacy surfaces — don't build new behavior on them.
- Demo ndjson corpora double as test fixtures with exact row counts; a one-line edit breaks assertions.

## Testing and procedures

```
python3 -m pytest fhir4ds/viewdef/tests -q
```

The official ViewDefinition suite is part of `python3 conformance/scripts/run_all.py`.

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/fhir4ds__viewdef.md](../../docs/architecture/fhir4ds__viewdef.md) |
| Package invariants and doctrine | [invariants-fhir4ds__viewdef.md](../../docs/reference/invariants-fhir4ds__viewdef.md) |
| Rules a maintainer must keep (4 sections) | [docs/reference/rules-fhir4ds__viewdef.md](../../docs/reference/rules-fhir4ds__viewdef.md) |
| Procedures and commands (1 section) | [docs/reference/procedures-fhir4ds__viewdef.md](../../docs/reference/procedures-fhir4ds__viewdef.md) |
| Behaviours verified correct (NOT A BUG) (1 section) | [docs/reference/not-a-bug-fhir4ds__viewdef.md](../../docs/reference/not-a-bug-fhir4ds__viewdef.md) |
| Known fragile areas (1 section) | [docs/reference/fragile-areas-fhir4ds__viewdef.md](../../docs/reference/fragile-areas-fhir4ds__viewdef.md) |
| Dated records (launches, iterations, audits) (3 sections) | [docs/history/fhir4ds__viewdef-agents-log.md](../../docs/history/fhir4ds__viewdef-agents-log.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (VD001) | H1 title line only (no content): # ViewDefinition Agent Notes. | [text](../../docs/reference/procedures-fhir4ds__viewdef.md#VD001) |
| (VD002) | Dated 2026-10-27 but a contract: SQLQuery composition rules for the OMOP library (output-table uniqueness QA-D5E-001, sqlquery DDL last, vd name-or-stem identity, reference->id grammar, vocabulary.json gate); also a LOW registry … | [text](../../docs/reference/rules-fhir4ds__viewdef.md#VD002) |
| (VD005) | Architecture, 274 lines: ~23 imperative design rules (SOF-VD-01..09: validation centralized in types.py/metadata.py, unionAll as rowset, where as exact-Boolean boundary, constant scanner), then ~12 dated 2026-08-23 launch records … | [text](../../docs/reference/rules-fhir4ds__viewdef.md#VD005) |
| (VD009) | Dated 2026-12-11 doctrine for resources/ips: resolve() is inert, urn:uuid unique per document (join on document_id), 16 flat sections, ips-comp-1 emptyReason, ips.ips_conformance is structural, no arithmetic in FHIRPath columns, … | [text](../../docs/reference/rules-fhir4ds__viewdef.md#VD009) |
| (VD010) | Dated 2026-12-11 doctrine for ips_summary.compose and $summary: define without return keeps patient_id, bind ? left to right, ORDER BY in aggregate not honoured under GROUP BY, avoid exists(...coding.code X where), wasm replay … | [text](../../docs/reference/rules-fhir4ds__viewdef.md#VD010) |
