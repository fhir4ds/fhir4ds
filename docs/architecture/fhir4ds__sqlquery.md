# fhir4ds.sqlquery — architecture


Part of: [fhir4ds](../../AGENTS.md).

## Purpose

Implementation of the SQL-on-FHIR v2 Analytics Layer: SQLQuery and SQLView
FHIR Library profiles. It parses a Library resource (dict or JSON string),
validates its profile invariants, resolves its `relatedArtifact` dependency
graph of ViewDefinitions, plans and executes the SQL against a caller-supplied
DuckDB connection, and reports typed errors and advisory dialect lint
warnings. The author-controlled raw SQL is explicitly not defended against;
parameter values are bound via prepared statements only
(fhir4ds/sqlquery/__init__.py:17-20).

## Module map

| file | responsibility | key symbols |
|---|---|---|
| fhir4ds/sqlquery/__init__.py | Pure re-export façade: parse / validate / plan / execute / lint API and all typed errors; `__version__` (0.0.31) | `__all__`, `__version__` |
| fhir4ds/sqlquery/types.py | Dataclasses mirroring the two Library profiles plus canonical-URL, content-type and library-type constants | `SQLQuery`, `SQLView`, `SQLContent`, `SQLParameter`, `SQLRelatedArtifact`, `SUPPORTED_CONTENT_TYPES`, `matches_profile_canonical` |
| fhir4ds/sqlquery/parser.py | Profile-conformant parser: dispatches on `meta.profile`, enforces base-Resource and profile invariants, preserves unmodeled fields in `extra_fields` | `parse_library`, `parse_sqlquery`, `parse_sqlview` |
| fhir4ds/sqlquery/validator.py | Profile-conformance validation shared by parser path and direct dataclass construction; picks the best supported `content[]` entry | `validate_sql_library`, `select_best_content`, `SQL_NAME_PATTERN` |
| fhir4ds/sqlquery/runner.py | Execution layer: plan value types, topological creation order, `SQLQueryRunner.execute` with row bounds, `:name` parameter binding and coercion; connection-free planning | `SQLQueryRunner`, `SQLQueryPlan`, `PlannedView`, `plan_sqlquery`, `plan_sqlquery_parts`, `DEFAULT_MAX_VIEW_ROWS`, `plan` |
| fhir4ds/sqlquery/dispatch.py | Single entry point `run_sql`: sniffs artifact shape (instance, dict, JSON string, JSON path, Bundle, manifest) and routes to the right runner | `run_sql`, `SQLDispatchError` |
| fhir4ds/sqlquery/lint.py | Static advisory dialect lint of hand-authored SQL bodies, zero false positives on valid DuckDB SQL | `lint_sql_body`, `LintWarning` |
| fhir4ds/sqlquery/sqltext.py | Lexical test whether a SQL body holds an actual statement or only noise | `has_sql_statement` |
| fhir4ds/sqlquery/errors.py | Typed error hierarchy, one base plus seven concrete exceptions | `SQLError`, `SQLQueryParseError`, `SQLQueryValidationError`, `SQLQueryCycleError`, `SQLQueryMaterializationError`, `SQLQueryRowLimitError`, `SQLQueryTypeError`, `UnsupportedDialectError` |
| fhir4ds/sqlquery/tests/ | Package test suite | — |

## How it fits together

1. An author (or caller) hands a SQLQuery/SQLView Library — instance, dict,
   JSON string, JSON file path, Bundle or manifest — to `run_sql`
   (fhir4ds/sqlquery/dispatch.py:398).
2. `run_sql` sniffs the shape and, for Libraries, parses it via
   `parse_library` (fhir4ds/sqlquery/parser.py:332), which detects the
   profile from `meta.profile`, decodes base64 content, and calls
   `validate_sql_library` (fhir4ds/sqlquery/validator.py:29).
3. `select_best_content` (fhir4ds/sqlquery/validator.py:167) picks the most
   specific supported `content[]` entry; unsupported dialects raise
   `UnsupportedDialectError`.
4. `SQLQueryRunner` (fhir4ds/sqlquery/runner.py:684) resolves the WHOLE
   dependency graph through the injected resolver before the first CREATE,
   materializes related views in stable topological `create_order`, and runs
   a bounded row-count check (`max_view_rows`, default 100,000) on
   join-bearing views.
5. Declared parameters are validated and coerced (`_bind_parameters`,
   `_coerce` at fhir4ds/sqlquery/runner.py:1526 area), `:name` tokens are
   rewritten to DuckDB `$name`, and the body executes on the caller-supplied
   connection, returning row tuples.
6. Connection-free surfaces (`plan_sqlquery`, `plan_sqlquery_parts`,
   `SQLQueryRunner.plan`) return the plan as JSON/`SQLQueryPlan` without a
   connection; `lint_sql_body` (fhir4ds/sqlquery/lint.py:148) runs
   statically for advisory warnings.

## Dependencies

- Repo: `fhir4ds/viewdef` — `fhir4ds/viewdef/types.py` (`ViewDefinition`,
  `fhir_type_to_duckdb`), `fhir4ds/viewdef/utils.py`
  (`fold_sql_identifier`, `quote_identifier`), `fhir4ds/viewdef/parser.py`
  (`parse_view_definition`), `fhir4ds/viewdef/generator.py` (`SQLGenerator`),
  `fhir4ds/viewdef/errors.py` (`SQLOnFHIRError`, base of `SQLError`),
  `fhir4ds/viewdef/metadata.py` (`PUBLICATION_STATUS_CODES`,
  `is_known_fhir_type`). The dependency is one-way: sqlquery may import
  viewdef, never the reverse (fhir4ds/sqlquery/__init__.py:28-63).
- Consumers: `fhir4ds/serve`, `fhir4ds/piqi`,
  `fhir4ds/operations/capabilities/sqlquery.py`, `fhir4ds/matching`, and the
  top-level `fhir4ds/__init__.py` re-export of `run_sql`.
- External: `duckdb` (used by the runner's execute paths); otherwise stdlib
  only across the package.

## Resources

- No files are read or written by the package's core modules. The one I/O
  surface is `run_sql` accepting a JSON file path, read by `_load_json`
  (fhir4ds/sqlquery/dispatch.py) as UTF-8-sig text.
- All execution happens against the caller-supplied DuckDB connection;
  `duckdb` is used only indirectly there.

## Invariants and traps

- `SQLError` deliberately inherits from `SQLOnFHIRError`, not `Exception`;
  "simplifying" the base breaks consumers catching the SQL-on-FHIR root —
  fhir4ds/sqlquery/errors.py:15.
- `SQLQueryRowLimitError` subclasses `SQLQueryMaterializationError` on
  purpose so CREATE-family handlers keep catching row-limit failures —
  fhir4ds/sqlquery/errors.py:73-74.
- `for_view` sets `__cause__` only for `BaseException` causes; a string
  cause appears in the message text only, and the message format is shared
  with the browser duckdb-wasm wrappers — fhir4ds/sqlquery/errors.py:56-57,
  fhir4ds/sqlquery/errors.py:46-51.
- `SQLContent.data` is already base64-DECODED text; only `to_dict`
  re-encodes — feeding encoded bytes fails silently as bad SQL —
  fhir4ds/sqlquery/types.py:93-95.
- `execute` resolves the whole graph BEFORE the first CREATE so a plan-wide
  refusal (no statement, cycle, label collision) leaves zero views behind —
  fhir4ds/sqlquery/runner.py:793, fhir4ds/sqlquery/runner.py:801.
- Views apply in `create_order` (topological), while `views` stays in
  declaration order; reordering breaks `plan_sqlquery_parts` equality with
  `plan_sqlquery` and the browser cache — fhir4ds/sqlquery/runner.py:808,
  fhir4ds/sqlquery/runner.py:1253-1271.
- Label and parameter-name uniqueness are CASE-INSENSITIVE via
  `fold_sql_identifier` (DuckDB folds identifiers and named-parameter
  tokens) — fhir4ds/sqlquery/validator.py:91-93,
  fhir4ds/sqlquery/runner.py:1170-1174.
- `row_count_sql(limit)` counts at most limit+1 rows on purpose; the check
  fires only for views that DECLARE joins — fhir4ds/sqlquery/runner.py:133-146,
  fhir4ds/sqlquery/runner.py:858.
- `_require_statement` is the single executability check for statement-less
  bodies (DuckDB would otherwise return `None` and surface as
  `AttributeError`) — fhir4ds/sqlquery/runner.py:248-264,
  fhir4ds/sqlquery/sqltext.py:94.
- Parameter coercion is strict: `bool` refused for BOOLEAN/integer/decimal
  params, integers must be in FHIR signed width, non-finite decimals
  refused, tz-aware datetimes stripped to naive before CAST —
  fhir4ds/sqlquery/runner.py:1529, fhir4ds/sqlquery/runner.py:1543,
  fhir4ds/sqlquery/runner.py:1584, fhir4ds/sqlquery/runner.py:1614.
- The `:name` → `$name` rewrite touches only declared-and-supplied names;
  undeclared colons stay verbatim — fhir4ds/sqlquery/runner.py:963.
- Lint warnings never block execution; patterns match literal-masked text so
  dialect examples inside strings/comments never fire —
  fhir4ds/sqlquery/lint.py:16, fhir4ds/sqlquery/lint.py:130-145.
- Strict base64 decoding is intentional (URL-safe alphabet, whitespace and
  padding variants rejected) — fhir4ds/sqlquery/parser.py:163.
- Profile canonical membership and Library `type.coding` are checked by the
  parser only; a directly-constructed dataclass skips those guards —
  fhir4ds/sqlquery/validator.py:48-55.
- Adding a dialect means touching both the error docstrings and
  `select_best_content`, whose matching is EXACT string equality against
  `SUPPORTED_CONTENT_TYPES` — fhir4ds/sqlquery/errors.py:30,
  fhir4ds/sqlquery/validator.py:184.
- The façade is a pure re-export surface: a new public symbol without an
  `__all__` entry is excluded from star-imports —
  fhir4ds/sqlquery/__init__.py:67-109.
- `SQLQueryRunner._rewrite_named_placeholders` (`fhir4ds/sqlquery/runner.py`) matches a `:name` placeholder to the declared parameters case-insensitively (DuckDB's own rule for named-parameter tokens) and rewrites it to the declared spelling. `plan_sqlquery` registers every `relatedArtifact` name before it generates any SQL, so a view may join a target declared later in the same library (`docs/adr/0008`).

## Open questions

- Whether the browser worker wrappers import
  `SQLQueryMaterializationError.for_view` or re-implement its message format
  (raised by fhir4ds/sqlquery/errors.py notes).
- The docstring in fhir4ds/sqlquery/lint.py says the dispatcher surfaces
  warnings via `logging`; the exact log level and message shape at the
  `run_sql` call site was not confirmed from the notes.
- `type.coding.system` is fixed-value 1..1 in the profile but an absent
  system is tolerated by the parser (fhir4ds/sqlquery/parser.py:132);
  recorded as open item QA-11-006 requiring serializer + fixture changes
  together.
- Content types with extra parameters (e.g. charset) pass the parse-side
  prefix check but fail dialect selection (QA-003, deferred) — whether to
  constrain at parse time is undecided (fhir4ds/sqlquery/validator.py:67,
  fhir4ds/sqlquery/types.py:110-113).
- Whether `SQL_CONTENT_TYPE_PREFIX` and `DEFAULT_MAX_VIEW_ROWS` are intended
  for external callers: no non-test callers were found in the notes.
- Whether the validator is intended to stay per-Library only (plan-wide
  label uniqueness lives in the runner/planner) — the code does not answer.

