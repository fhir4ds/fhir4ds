# 0002. Browser conversion functions are desktop SQL macros or C++ mirrors, and the Python UDF stays the desktop authority

**Status:** accepted (historical decision, extracted from the root AGENTS.md on 2026-12-18)

## Context

The web apps run translated SQL on duckdb-wasm with C++ wasm extension bundles plus a generated macro bundle, so a DuckDB function that exists only as a Python UDF on desktop is missing in the browser. The CQL conversion surface (`ToString`, `ToDateTime`, `ConvertsTo*`, and similar) had such gaps (2026-10-24).

## Decision

- Functions whose desktop body is pure SQL ("Class A") ship to the browser as the desktop SQL, copied from `duckdb_functions().macro_definition`, never hand-transcribed. Functions backed by a Python UDF ("Class B") get a C++ mirror registered in `cql_extension.cpp`.

- Desktop keeps the Python implementation as the authority for mirrored functions: any name that `_register_python_supplements` also registers must be added to `_PYTHON_PREFERRED_CPP_CONFLICTS` in `fhir4ds/cql/duckdb/extension.py`.

- Acceptance is a correctness gate, not a parity gate: `fhir4ds/operations/tests/wasm_surface_harness.py` must show the expected answer against desktop AND against the browser. Browser equal to desktop is not enough.

## Consequences

- When you add a C++ function whose name is also a Python UDF, desktop silently switches to the C++ version unless the name is in `_PYTHON_PREFERRED_CPP_CONFLICTS`. Check that set in the same change.

- A change to a desktop macro body must be followed by regenerating the browser macro bundle.

- The CQL `toQuantity` in C++ accepts bare calendar keywords; the 30-integer-digit extent guard stays in the conversion checks (`ConvertsToQuantity`/`ToRatio`), not in `parse_quantity_json`.

- The source notes one open spelling gap: native `ToQuantity` renders integer-authored values as `10.0` where desktop renders `10`. The later WASM parity gates are in [the parity procedure](../procedures/S119-wasm-parity-gates-the-browser-surface-is-gated-like-the-desk.md).

## Source (verbatim)

<a id="S013"></a>

## WASM conversion-surface completion (2026-10-24, S32 continuation)

- **Class A (pure SQL macros) needs no C++.** `ToString`, `ToInteger`,
  `ToDecimal`, `ToBoolean`, `ConvertsToString` desktop bodies use only DuckDB
  builtins; the browser macros must carry the desktop SQL verbatim (source:
  `duckdb_functions().macro_definition`, not hand-transcription).
- **Class B (Python-UDF-backed) needs C++ mirrors:** `ToDateTime`, `ToTime`,
  `ToLong`, `ToRatio`, `ConvertsTo*`, `CanConvertQuantity`. Implemented as
  `RegisterSpecialScalar` VARCHAR functions in `cql_extension.cpp`; desktop
  keeps the Python authority.
- **CRITICAL registration rule:** adding a C++ function with a name that
  `_register_python_supplements` also registers silently makes DESKTOP use the
  C++ implementation (`_SafeConnection.create_function` skips duplicates).
  To keep the Python authority, add the name to
  `_PYTHON_PREFERRED_CPP_CONFLICTS` (`fhir4ds/cql/duckdb/extension.py`), which
  installs the Python UDF plus a shadow macro. Applies to every new mirrored
  UDF, not just ToDate-style macros (macros always override by name).
- **Correctness gate, not parity gate:** `fhir4ds/operations/tests/
  wasm_surface_harness.py` executes the browser-equivalent surface (C++
  extensions + `cql-macros.ts` verbatim) and asserts **expected vs desktop AND
  expected vs browser** on `(value, typeof)`. Browser == desktop alone is not
  acceptance (Joel 2026-10-24).
- `cql::to_quantity` accepts bare calendar duration keywords (`5 years`,
  `4 days`) per CQL-06; the JSON Quantity 30-integer-digit extent guard lives
  at the conversion checks (`ConvertsToQuantity`/`ToRatio`), NOT in
  `parse_quantity_json` (which would regress `quantityConvert`, which
  intentionally accepts huge magnitudes).
- Known open gap: native `ToQuantity` renders integer-authored values as
  `10.0` vs desktop `10` (JSON-number spelling only; semantic value equal).
