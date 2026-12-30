# extensions/fhirpath — working notes

The native C++ DuckDB extension that evaluates FHIRPath expressions against FHIR JSON resources inside DuckDB queries; it is the shape authority the Python fallback in `fhir4ds/fhirpath/` is pinned to.

## Where things are

- `extensions/fhirpath/src/fhirpath_extension.cpp` — extension entry: UDF registration, bind and state management.
- `extensions/fhirpath/src/fhirpath/lexer.cpp`, `parser.cpp`, `evaluator.cpp`, `ast.hpp` — tokenizer, recursive-descent parser, tree-walking evaluator and the C++11 tagged-union AST (`NodeValue`).
- `extensions/fhirpath/src/fhirpath/expression_cache.hpp`, `arena_allocator.hpp` — LRU cache of parsed expressions and the per-batch arena for temporary strings.
- `extensions/fhirpath/include/fhirpath_extension.hpp` — extension class declaration.
- `extensions/fhirpath/test/sql/fhirpath.test` — the DuckDB sqllogictest suite.
- `extensions/fhirpath/duckdb/` — the DuckDB source checkout used to build (not committed as plain files); `extension_config.cmake`, `CMakeLists.txt`, `Makefile` are the extension-harness files.

## Rules to keep

- C++11 only: no `std::optional`, `std::variant`, `std::string_view` or structured bindings (EF007).
- yyjson types live in `namespace duckdb_yyjson`; forward declarations go inside that namespace (EF007).
- No `ExtensionUtil` and no `ExpressionState::GetFunctionData<T>()`: use `ExtensionLoader` / `loader.RegisterFunction()` and `FunctionLocalState` (EF007).
- `ListVector::GetData()` returns a pointer: bind it with `auto`, never `auto &` (EF007).
- Browser SQL must not depend on Python-only FHIRPath UDFs: a helper the browser needs (for example `fhirpath_repeat`) is implemented and tested here, or the generator stops emitting it (EF009).
- Numeric JSON children keep both their numeric value and raw number text, and FHIR `date`/`dateTime`/`time` strings coerce by field metadata before boundary functions (EF009).
- After touching `fhirpath_repeat` or the evaluator, rebuild and let the build script copy the bundled extension; `test_environment_type_parity.py` and the ViewDefinition runner regressions must stay aligned (EF009).

## Traps

- The old `## Build` recipe (EF002-EF006) is a hand `cmake` run pinned to DuckDB v1.5.2. Do not follow it: build only with `python3 scripts/build_extension_bundles.py --verify` (gate) and `--build --abi <abi> [--extension fhirpath]`. The supported DuckDB releases are exactly the slots in `fhir4ds/extension_bundles.json` (1.5.6 and 2.0.1); the "pinned to v1.5.2" line in EF007 is out of date.
- After any C++ change rebuild the wasm bundles too (`scripts/build_wasm_extensions.py --build --extension fhirpath`).
- A rebuilt artifact whose md5 did not change linked nothing; check it (S098).
- The browser engine lists its statically linked extensions lazily; the browser catalog must be recaptured after every wasm bundle rebuild.

## Testing and procedures

```
python3 scripts/build_extension_bundles.py --verify
python3 scripts/build_extension_bundles.py --build --abi 2.0.1 --extension fhirpath
python3 -m pytest fhir4ds/fhirpath/tests fhir4ds/fhirpath/duckdb/tests -q
```

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Package invariants and doctrine | [invariants-extensions.md](../../docs/reference/invariants-extensions.md) |
| Rules a maintainer must keep (4 sections) | [docs/reference/rules-extensions__fhirpath.md](../../docs/reference/rules-extensions__fhirpath.md) |
| Procedures and commands (7 sections) | [docs/reference/procedures-extensions__fhirpath.md](../../docs/reference/procedures-extensions__fhirpath.md) |
| Dated records (launches, iterations, audits) (1 section) | [docs/history/extensions__fhirpath-agents-log.md](../../docs/history/extensions__fhirpath-agents-log.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (EF001) | H1 title line only: # FHIRPath DuckDB Extension (C++) plus a 2-line description of the native C++ extension. | [text](../../docs/reference/procedures-extensions__fhirpath.md#EF001) |
| (EF002) | ## Build heading: requirements (VS 2022, CMake 3.5+) and the start of a hand cmake recipe continued by EF003-EF006. No make release, so no direct conflict with the root rule, but bypasses build_extension_bundles.py; pins duckdb … | [text](../../docs/reference/procedures-extensions__fhirpath.md#EF002) |
| (EF003) | code-comment fragment of the Build recipe (step 1), verbatim: git submodule update --init --recursive, duckdb pinned v1.5.2 (out of date: slots are 1.5.6 / 2.0.1); belongs with ## Build. | [text](../../docs/reference/procedures-extensions__fhirpath.md#EF003) |
| (EF004) | code-comment fragment of the Build recipe (step 2), verbatim: hand cmake configure with extension_config.cmake into build/release; belongs with ## Build. | [text](../../docs/reference/procedures-extensions__fhirpath.md#EF004) |
| (EF005) | code-comment fragment of the Build recipe (step 3), verbatim: cmake --build build/release --config Release -j 8; belongs with ## Build. | [text](../../docs/reference/procedures-extensions__fhirpath.md#EF005) |
| (EF006) | code-comment fragment of the Build recipe (step 4), verbatim, plus the closing fence: unittest.exe fhirpath run (72 assertions) and the VS 2022 cmake path; belongs with ## Build. | [text](../../docs/reference/procedures-extensions__fhirpath.md#EF006) |
| (EF007) | DuckDB coding constraints (C++11 only, yyjson namespace, no ExtensionUtil, FunctionLocalState, ListVector::GetData pointer). OUT OF DATE: says pinned to v1.5.2; extension_bundles.json has slots 1.5.6 and 2.0.1 only. | [text](../../docs/reference/rules-extensions__fhirpath.md#EF007) |
| (EF008) | Architecture notes: src module map (lexer, parser, evaluator, AST tagged union, 1024-entry LRU expression cache, arena allocator), the 4-stage pipeline and the bind-time compile and simple-path fast path design; descriptive. | [text](../../docs/reference/rules-extensions__fhirpath.md#EF008) |
| (EF009) | Table of the 9 registered fhirpath UDFs plus the Browser/WASM Registration Invariant: browser SQL uses C++ UDFs or macros only (fhirpath_repeat, primitive metadata, root where). | [text](../../docs/reference/rules-extensions__fhirpath.md#EF009) |
| (EF010) | Inventory of the FHIRPath surface the native extension supports (navigation, filtering, functions, operators, choice types, literals); descriptive feature list, no dated record, no command. | [text](../../docs/reference/rules-extensions__fhirpath.md#EF010) |
| (EF011) | Test file pointer: test/sql/fhirpath.test with 72 assertions covering all UDFs, NULL handling, where clauses, string functions and malformed input; where the native tests live. | [text](../../docs/reference/procedures-extensions__fhirpath.md#EF011) |
