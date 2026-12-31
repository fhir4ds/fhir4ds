# fhir4ds.sqlquery — working notes


Rules for editing the SQL-on-FHIR v2 analytics layer package
(`fhir4ds/sqlquery`). Architecture overview:
[docs/architecture/fhir4ds__sqlquery.md](../../docs/architecture/fhir4ds__sqlquery.md).

## Where things are

- fhir4ds/sqlquery/__init__.py — pure re-export façade; no logic. New
  public symbols must be added to `__all__` or star-imports drop them
  (fhir4ds/sqlquery/__init__.py:67-109).
- fhir4ds/sqlquery/types.py — the `SQLQuery` / `SQLView` dataclasses and
  profile/content-type constants. Pure state; no logic.
- fhir4ds/sqlquery/parser.py — JSON → dataclass; owns profile detection and
  base-Resource invariants.
- fhir4ds/sqlquery/validator.py — shared profile invariants; also
  `select_best_content` for dialect choice.
- fhir4ds/sqlquery/runner.py — planning (`SQLQueryPlan`, `plan_sqlquery`,
  `plan_sqlquery_parts`) and execution (`SQLQueryRunner`), parameter
  binding/coercion, row bounds.
- fhir4ds/sqlquery/dispatch.py — `run_sql` shape-sniffing entry point.
- fhir4ds/sqlquery/lint.py — advisory static dialect lint.
- fhir4ds/sqlquery/sqltext.py — `has_sql_statement` lexical test.
- fhir4ds/sqlquery/errors.py — the typed error hierarchy.
- fhir4ds/sqlquery/tests/ — the package tests.

## Rules to keep

- One-way dependency: sqlquery may import `fhir4ds/viewdef`; viewdef must
  never import sqlquery (fhir4ds/sqlquery/__init__.py:28-63).
- All errors subclass `SQLError` (which extends `SQLOnFHIRError`); never
  change the base — consumers catch the SQL-on-FHIR root
  (fhir4ds/sqlquery/errors.py:15).
- `SQLQueryRowLimitError` must stay a subclass of
  `SQLQueryMaterializationError` (fhir4ds/sqlquery/errors.py:73-74).
- View creation follows topological `create_order`; `views` stays in
  declaration order (browser cache and `plan_sqlquery_parts` depend on it) —
  fhir4ds/sqlquery/runner.py:1253-1271.
- Resolve the whole dependency graph before the first CREATE so refusals
  leave zero views behind (fhir4ds/sqlquery/runner.py:793).
- Identifier and parameter-name uniqueness are case-insensitive via
  `fold_sql_identifier` (fhir4ds/sqlquery/validator.py:91-93).
- Parameter values bind through prepared statements only; author-controlled
  SQL is out of the threat model (fhir4ds/sqlquery/__init__.py:17-20).
- `to_dict` never rewrites a declared legacy canonical to the official one,
  and emits a system-less coding when `type_concept` is absent (open
  QA-11-006) — fhir4ds/sqlquery/types.py:204-227.
- Nested values (`meta`, `extra_fields`, ...) are deep-copied at the parser
  boundary; new fields must copy the same way (fhir4ds/sqlquery/parser.py:413-422).

## Traps

- `SQLContent.data` is already base64-decoded; do not feed encoded bytes
  (fhir4ds/sqlquery/types.py:93-95).
- Statement-less bodies (comments/separators only) are refused by
  `_require_statement` / `has_sql_statement`; DuckDB would otherwise return
  `None` (fhir4ds/sqlquery/runner.py:248-264).
- Row-count checks are bounded at limit+1 and only for join-bearing views
  (fhir4ds/sqlquery/runner.py:133-146).
- `bool` is an `int` subclass: `max_view_rows` validation and `_coerce` must
  reject bools explicitly (fhir4ds/sqlquery/runner.py:732,
  fhir4ds/sqlquery/runner.py:1529).
- Parameter coercion must stay in sync with the DuckDB type registry; an
  unhandled registry type raises a typed "registry/runner drift" error
  (fhir4ds/sqlquery/runner.py:1626).
- Lint patterns match literal-masked text; a pattern depending on string
  contents breaks the zero-false-positive bar (fhir4ds/sqlquery/lint.py:130-145).
- Directly-constructed dataclasses skip the parser's profile checks; the
  validator and runner still enforce the rest (fhir4ds/sqlquery/validator.py:48-55).
- Changing the `SQLQueryMaterializationError.for_view` message format
  desynchronizes the browser duckdb-wasm wrappers
  (fhir4ds/sqlquery/errors.py:46-51).

## Testing and procedures

```
python3 -m pytest fhir4ds/sqlquery/tests -q
```

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/fhir4ds__sqlquery.md](../../docs/architecture/fhir4ds__sqlquery.md) |
| Rules a maintainer must keep (6 sections) | [docs/reference/rules-fhir4ds__sqlquery.md](../../docs/reference/rules-fhir4ds__sqlquery.md) |
| Procedures and commands (1 section) | [docs/reference/procedures-fhir4ds__sqlquery.md](../../docs/reference/procedures-fhir4ds__sqlquery.md) |
| Behaviours verified correct (NOT A BUG) (1 section) | [docs/reference/not-a-bug-fhir4ds__sqlquery.md](../../docs/reference/not-a-bug-fhir4ds__sqlquery.md) |
| Known fragile areas (2 sections) | [docs/reference/fragile-areas-fhir4ds__sqlquery.md](../../docs/reference/fragile-areas-fhir4ds__sqlquery.md) |
| Dated records (launches, iterations, audits) (4 sections) | [docs/history/fhir4ds__sqlquery-agents-log.md](../../docs/history/fhir4ds__sqlquery-agents-log.md) |
| Decisions (ADRs) | [0008-the-sqlquery-plan-computes-creation-order.md](../../docs/adr/0008-the-sqlquery-plan-computes-creation-order.md) — the plan computes creation order | [0009-a-join-product-is-bounded-and-named-never-an-oom.md](../../docs/adr/0009-a-join-product-is-bounded-and-named-never-an-oom.md) — a join product is bounded and named |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (SQ001) | H1 title line only (no content). | [text](../../docs/reference/procedures-fhir4ds__sqlquery.md#SQ001) |
| (SQ002) | Architecture invariants I-1 (viewdef must not import sqlquery) and I-3 (parameters bound through prepared statements with fhir_type_to_duckdb coercion, never interpolated); runner materializes a CREATE OR REPLACE VIEW per … | [text](../../docs/reference/rules-fhir4ds__sqlquery.md#SQ002) |
| (SQ005) | Extension Disclosure: parse contracts from the HISTORIAN and EXPLORER launches and the v0.0.28 remediation (extra_fields round trip, status 1..1, parameter.type bound to all R4 types, sql-text extension matched by segment, … | [text](../../docs/reference/rules-fhir4ds__sqlquery.md#SQ005) |
| (SQ010) | AMUX-35: fhir4ds.sqlquery.run_sql is the ONE analytics-layer entry point and how it routes each shape (typed SQLDispatchError); lint.py flags only constructs DuckDB rejects or misreads, no style rules. | [text](../../docs/reference/rules-fhir4ds__sqlquery.md#SQ010) |
| (SQ011) | Planning without a connection: SQLQueryRunner.plan and plan_sqlquery, _iter_views must stay a lazy generator, parameters are not part of a plan (typed refusal). | [text](../../docs/reference/rules-fhir4ds__sqlquery.md#SQ011) |
| (SQ012) | Per-block planning for cached generation: plan_sqlquery_parts contract (parts=[0..n-1] equals the whole plan, pinned by test_plan.py), parts generated against the document-wide relation map, parts must be a sequence, … | [text](../../docs/reference/rules-fhir4ds__sqlquery.md#SQ012) |
| (SQ014) | v0.0.28 remediation contracts: every declared parameter type reaches DuckDB (decimal as DECIMAL(38,8)), declarations the engine cannot honour are refused, statement-less body is a typed refusal, plan-wide refusal before the first … | [text](../../docs/reference/rules-fhir4ds__sqlquery.md#SQ014) |

## v0.0.33 rules

- A `:name` placeholder is matched to the declared parameters case-insensitively (DuckDB's
  own rule for named-parameter tokens) and rewritten to the DECLARED spelling; an exact-match
  lookup left `:Age` for a declared `age` unrevised and a raw `ParserException` escaped
  (`runner.py::_rewrite_named_placeholders`, `test_qa_v0033_d18_runner.py`).
- Every sibling ViewDefinition NAME of a level is registered in the relation map before any
  SQL of that level is generated (`_iter_views` pass 0; `_plan_wide_tables` snapshots the same
  map for every entry): a `joins[].view` by name whose target is declared LATER used to be
  rendered against the `<schema>.<name>` fallback although the plan had ordered the CREATEs
  right (ADR 0008: both declaration orders answer identical rows).
