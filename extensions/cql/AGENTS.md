# extensions/cql — working notes

The native C++ DuckDB extension that implements CQL operations (age, date/time, interval algebra, clinical selection, quantity and ratio arithmetic, valueset helpers, aggregates) as scalar UDFs; DuckDB-WASM cannot call the Python fallback, so every CQL function emitted into browser SQL must exist here or as a pure SQL macro.

## Where things are

- `extensions/cql/src/cql_extension.cpp` — extension entry: UDF registration (about 80 functions).
- `extensions/cql/src/cql/optional.hpp` — `cql::Optional<T>`, the C++11 replacement for `std::optional`.
- `extensions/cql/src/cql/datetime.cpp`, `age.cpp`, `interval.cpp`, `clinical.cpp`, `valueset.cpp`, `aggregate.cpp`, `ratio.cpp`, `quantity.cpp` — one module per function family (also `boundary.cpp`, `logical.cpp`, `math.cpp`).
- `extensions/cql/include/cql_extension.hpp` — extension class declaration.
- `extensions/cql/test/sql/cql.test` — the DuckDB sqllogictest suite; `extensions/cql/test/python/` and `extensions/cql/scripts/run_cql_conformance.py` — Python-side parity checks.

## Rules to keep

- C++11 only: use `cql::Optional<T>` (`NullOpt<T>()`, `MakeOptional(value)`), never `std::optional` (EC007, EC010).
- No `ExtensionUtil` and no `ExpressionState::GetFunctionData<T>()`: use `ExtensionLoader` / `loader.RegisterFunction()` and `FunctionLocalState` (EC007).
- A function emitted into browser SQL is registered by this extension or supplied as a pure SQL macro; never leave a browser-required registration behind `__EMSCRIPTEN__` without a native validation path (EC009).
- Every CamelCase function keeps its snake_case alias (EC009).
- `Time(...)` constructors: trailing null components are unspecified precision (`Time(12, null)` is `T12`); a finer component below a null one is SQL NULL (EC010).
- `collapse` / `expand ... per` keep the authored Quantity and enforce point-type compatibility; incompatible `per` lowers to SQL NULL, malformed non-null `per` arguments return SQL NULL (EC010).
- `intervalStart` / `intervalEnd` return effective boundaries (successor / predecessor on open bounds); equality and equivalence use semantic boundaries, and helpers return NULL when precision makes the relation unknown (EC010).
- Forced Python, native-loaded and no-Python/browser-style C++ surfaces must agree; change all three together (EC010).

## Traps

- The old `## Build` recipe (EC002-EC006) is a hand `cmake` run pinned to DuckDB v1.5.2. Do not follow it: build only with `python3 scripts/build_extension_bundles.py --verify` (gate) and `--build --abi <abi> [--extension cql]`. The supported DuckDB releases are exactly the slots in `fhir4ds/extension_bundles.json` (1.5.6 and 2.0.1); the "pinned to v1.5.2" line in EC007 is out of date.
- `in_valueset` in the extension reads an in-process cache that only `cql_valueset_cache_add` fills; an unseeded cache answers NULL for every row (see the root `AGENTS.md`, "Browser ValueSet cache").
- After any C++ change rebuild the wasm bundles too (`scripts/build_wasm_extensions.py --build --extension cql`), and remember that a C++ behaviour fix adds no function name, so Tier B's staleness check stays green while the browser still runs the old logic; Tier C is the referee.
- A rebuilt artifact whose md5 did not change linked nothing; check it (S098).

## Testing and procedures

```
python3 scripts/build_extension_bundles.py --verify
python3 scripts/build_extension_bundles.py --build --abi 2.0.1 --extension cql
python3 -m pytest fhir4ds/cql/duckdb/tests -q
```

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Package invariants and doctrine | [invariants-extensions.md](../../docs/reference/invariants-extensions.md) |
| Rules a maintainer must keep (4 sections) | [docs/reference/rules-extensions__cql.md](../../docs/reference/rules-extensions__cql.md) |
| Procedures and commands (7 sections) | [docs/reference/procedures-extensions__cql.md](../../docs/reference/procedures-extensions__cql.md) |
| Known fragile areas (1 section) | [docs/reference/fragile-areas-extensions__cql.md](../../docs/reference/fragile-areas-extensions__cql.md) |
| Dated records (launches, iterations, audits) (2 sections) | [docs/history/extensions__cql-agents-log.md](../../docs/history/extensions__cql-agents-log.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (EC001) | H1 title line only: # CQL DuckDB Extension (C++) plus a 2-line description of the CQL scalar UDFs (age, datetime, interval, clinical, quantity, ratio, valueset, aggregate). | [text](../../docs/reference/procedures-extensions__cql.md#EC001) |
| (EC002) | ## Build heading: requirements (VS 2022, CMake 3.5+) and the start of a hand cmake recipe continued by EC003-EC006. No make release, so no direct conflict with the root rule, but bypasses build_extension_bundles.py; pins duckdb … | [text](../../docs/reference/procedures-extensions__cql.md#EC002) |
| (EC003) | code-comment fragment of the Build recipe (step 1), verbatim: git submodule update --init --recursive, duckdb pinned v1.5.2 (out of date: slots are 1.5.6 / 2.0.1); belongs with ## Build. | [text](../../docs/reference/procedures-extensions__cql.md#EC003) |
| (EC004) | code-comment fragment of the Build recipe (step 2), verbatim: hand cmake configure with extension_config.cmake into build/release; belongs with ## Build. | [text](../../docs/reference/procedures-extensions__cql.md#EC004) |
| (EC005) | code-comment fragment of the Build recipe (step 3), verbatim: cmake --build build/release --config Release -j 8; belongs with ## Build. | [text](../../docs/reference/procedures-extensions__cql.md#EC005) |
| (EC006) | code-comment fragment of the Build recipe (step 4), verbatim, plus the closing fence: unittest.exe cql run (628 assertions; test file says 746) and the VS 2022 cmake path; belongs with ## Build. | [text](../../docs/reference/procedures-extensions__cql.md#EC006) |
| (EC007) | DuckDB coding constraints (C++11 only via cql::Optional<T>, yyjson namespace, no ExtensionUtil, ListVector::GetData pointer). OUT OF DATE: says pinned to v1.5.2; extension_bundles.json has slots 1.5.6 and 2.0.1 only. | [text](../../docs/reference/rules-extensions__cql.md#EC007) |
| (EC008) | Architecture notes: src module map (optional, datetime, age, interval, clinical, valueset, aggregate, ratio, quantity) with per-module responsibilities; says every module depends on datetime and in_valueset is a stub; descriptive. | [text](../../docs/reference/rules-extensions__cql.md#EC008) |
| (EC009) | Inventory of about 90 registered UDFs by category, the snake_case alias rule and the Browser/WASM Registration Invariant (no Python UDFs in browser SQL). | [text](../../docs/reference/rules-extensions__cql.md#EC009) |
| (EC010) | Implementation contracts to keep: cql::Optional<T>, CQL-14 Time null-precision constructor, CQL-15 collapse/expand per boundaries, DateTimeValue, unit conversion, interval parsing, semantic intervalStart/End and equality. | [text](../../docs/reference/rules-extensions__cql.md#EC010) |
| (EC011) | Test file pointer: test/sql/cql.test with 746 assertions covering all UDF categories, NULL handling and edge cases; where the native tests live. | [text](../../docs/reference/procedures-extensions__cql.md#EC011) |
