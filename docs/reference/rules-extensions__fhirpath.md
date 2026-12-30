# Rules — FHIRPath C++ extension

Rules a maintainer must keep, moved VERBATIM from `extensions/fhirpath/AGENTS.md`. Each entry keeps its id
(`EF###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| EF007 | DuckDB Version Compatibility | extensions/fhirpath/AGENTS.md |
| EF008 | Architecture | extensions/fhirpath/AGENTS.md |
| EF009 | Registered UDFs | extensions/fhirpath/AGENTS.md |
| EF010 | Supported FHIRPath Features | extensions/fhirpath/AGENTS.md |

<a id="EF007"></a>

## DuckDB Version Compatibility

Pinned to **DuckDB v1.5.2**. Key constraints:

- **C++11 only** — DuckDB compiles with C++11. No `std::optional`, `std::variant`, `std::string_view`, structured bindings, or other C++17+ features.
- **yyjson namespace** — yyjson types are wrapped in `namespace duckdb_yyjson`. Use `using namespace duckdb_yyjson;` in .cpp files. Forward declarations must be inside `namespace duckdb_yyjson {}`.
- **No `ExtensionUtil`** — Removed in v1.5.0. Use `ExtensionLoader` and `loader.RegisterFunction()`.
- **No `ExpressionState::GetFunctionData<T>()`** — Use `FunctionLocalState` via `init_local_state` callback + `ExecuteFunctionState::GetFunctionState(state)`.
- **`ListVector::GetData()` returns a pointer** — Use `auto list_entries = ...` not `auto &list_entries = ...`.


<a id="EF008"></a>

## Architecture

```
src/
  fhirpath_extension.cpp    — Extension entry, 10 UDF registrations, bind/state management
  include/
    fhirpath_extension.hpp  — Extension class declaration
  fhirpath/
    lexer.hpp/cpp            — Tokenizer (314 lines)
    parser.hpp/cpp           — Recursive descent parser → AST (509 lines)
    evaluator.hpp/cpp        — Tree-walking evaluator (1505 lines)
    ast.hpp                  — AST node types with C++11 tagged union (NodeValue)
    expression_cache.hpp     — LRU cache (1024 entries) for parsed expressions
    arena_allocator.hpp      — Per-batch arena allocator for temporary strings
```

### Pipeline: Expression String → Result

1. **Lexer** tokenizes the FHIRPath expression
2. **Parser** builds a shared_ptr AST (`ASTNode` tree)
3. **Evaluator** walks the AST against a yyjson-parsed FHIR resource
4. Results are converted from `FPValue` collection to DuckDB output types

### Performance Optimizations

- **Bind-time compilation**: Constant FHIRPath expressions are parsed once at bind time
- **Expression cache**: LRU cache (1024 entries) avoids re-parsing identical expressions
- **Simple path fast path**: Expressions like `birthDate` or `name.given` (pure member access chains) bypass the full evaluator and use direct yyjson field lookup. Falls back to full evaluator on miss (e.g., choice types).
- **Arena allocator**: Per-batch temporary string allocation reuse


<a id="EF009"></a>

## Registered UDFs

| Function | Signature | Returns |
|---|---|---|
| `fhirpath` | `(JSON, VARCHAR) → VARCHAR[]` | All matching values as string list |
| `fhirpath_text` | `(JSON, VARCHAR) → VARCHAR` | First matching value as string |
| `fhirpath_number` | `(JSON, VARCHAR) → DOUBLE` | First matching value as double |
| `fhirpath_date` | `(JSON, VARCHAR) → VARCHAR` | First date value, normalized to YYYY-MM-DD |
| `fhirpath_bool` | `(JSON, VARCHAR) → BOOLEAN` | First matching value as boolean |
| `fhirpath_json` | `(JSON, VARCHAR) → VARCHAR` | Results as JSON array string |
| `fhirpath_timestamp` | `(JSON, VARCHAR) → VARCHAR` | First datetime value as-is |
| `fhirpath_quantity` | `(JSON, VARCHAR) → VARCHAR` | First quantity value as string |
| `fhirpath_is_valid` | `(VARCHAR) → BOOLEAN` | Whether expression parses successfully |

### Browser/WASM Registration Invariant

SQL-on-FHIR/ViewDefinition browser SQL must not depend on Python-only FHIRPath
DuckDB UDFs. If generated browser SQL needs helper functions such as
`fhirpath_repeat`, implement and test them in the C++ extension or change the
generator so the browser path uses only C++ UDFs and SQL macros.

SQL-on-FHIR runner parity also depends on primitive metadata surviving native
evaluation. JSON numeric children must carry both their numeric value and raw
number text (`1.0` scale matters for `precision()`, `lowBoundary()`, and
`highBoundary()`), FHIR `date`/`dateTime`/`time` strings must coerce by
field/choice metadata before boundary functions, and root-level
`where(criteria)` must dispatch through the same filter implementation as
chained `.where(criteria)`. This was fixed by the SOF-VD-11 SKEPTIC fresh
rerun on 2026-06-01; keep `test_environment_type_parity.py`,
ViewDefinition runner regressions, and native/fallback official spec_tests
aligned after evaluator changes.

`fhirpath_repeat` is a public SQL-on-FHIR compatibility surface. Repeat paths
are FHIRPath expressions, not simple key chains; native C++ must stay aligned
with the Python fallback for recursive expression evaluation, duplicate-node
unioning, and deep parsed-JSON traversal. Rebuild and copy the bundled
extension into `fhir4ds/fhirpath/duckdb/extensions/` after touching this path.


<a id="EF010"></a>

## Supported FHIRPath Features

- **Navigation**: member access (`name.given`), indexing (`[0]`), `ofType()`
- **Filtering**: `where()`, `exists()`, `extension(url)`
- **Functions**: `count()`, `first()`, `last()`, `single()`, `empty()`, `hasValue()`, `not()`, `all()`, `allTrue()`, `anyTrue()`, `startsWith()`, `endsWith()`, `contains()`, `matches()`, `replace()`, `substring()`, `length()`, `upper()`, `lower()`, `trim()`, `toInteger()`, `toDecimal()`, `toString()`, `toDate()`, `toDateTime()`, `toBoolean()`, `toQuantity()`, `abs()`, `ceiling()`, `floor()`, `round()`, `ln()`, `log()`, `power()`, `sqrt()`, `truncate()`, `iif()`, `select()`, `repeat()`, `distinct()`, `combine()`, `union()`, `intersect()`, `exclude()`, `tail()`, `take()`, `skip()`
- **Operators**: `=`, `!=`, `<`, `>`, `<=`, `>=`, `and`, `or`, `xor`, `implies`, `+`, `-`, `*`, `/`, `mod`, `div`, `&` (string concat), `|` (union), `in`, `contains`
- **Choice types**: `value` resolves `valueString`, `valueQuantity`, etc. (FHIR `value[x]` pattern)
- **Literals**: integer, decimal, string, boolean, date (`@2024-01-01`), dateTime, time, quantity


