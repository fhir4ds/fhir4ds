# Rules — CQL C++ extension

Rules a maintainer must keep, moved VERBATIM from `extensions/cql/AGENTS.md`. Each entry keeps its id
(`EC###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| EC014 | Known Fragile Areas (CQL-14 EXPLORER additions) | extensions/cql/AGENTS.md |

<a id="EC014"></a>

## Known Fragile Areas (CQL-14 EXPLORER additions)

- `extensions/cql/src/cql_extension.cpp:ApplyQuantityAtInputPrecision`
  lines 4697-4704 (above-seconds decimal truncation guard): MUST run
  BEFORE the conversion-divisor path. The truncation rule keys off the
  **quantity unit rank** (`unit_rank < second_rank`), not the input
  precision. If a future refactor moves this guard after the conversion-
  divisor branch or makes it input-precision-aware, the same-precision
  bug regresses. The Python mirror at
  `fhir4ds/cql/duckdb/udf/datetime.py:dateAddQuantity` line 1311 must
  stay in lockstep.
- Browser/no-Python C++ `dateAddQuantity` / `dateSubtractQuantity`
  surfaces route through `ApplyQuantityAtInputPrecision`, so this fix
  is automatically available in browser-style runtimes without separate
  Python registration. Verify with `test_wasm_cpp_surface.py` whenever
  changing this path.


