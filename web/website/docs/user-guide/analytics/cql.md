---
id: cql
title: Clinical Quality Language (CQL)
sidebar_label: CQL
description: "How FHIR4DS translates Clinical Quality Language (CQL) to SQL on DuckDB, and how to run measures and expression logic at population scale."
---

# Clinical Quality Language (CQL)

Clinical Quality Language (CQL) is an HL7 standard designed for expressing clinical knowledge, such as quality measures and decision support rules. FHIR4DS provides a high-performance, SQL-native translator that allows you to execute complex clinical logic at population scale.

:::tip
New to CQL? Work through the [CQL Clinic](/docs/examples/cql-clinic/) — twelve
interactive lessons that run in your browser — then experiment freely in the
[CQL Playground](/docs/examples/cql-playground/). For an architectural deep dive and benchmarks against legacy Java engines, read [CQL to SQL: Translating Clinical Quality Language to Relational Queries](/blog/cql-to-sql-translation/).
:::

## 1. Overview

The `cql` module is the "brain" of the FHIR4DS toolkit. It handles the complexity of healthcare logic—such as time-interval math and terminology resolution—by translating it directly into optimized DuckDB SQL.

-   **Accuracy**: passes 2,591 of 2,591 official CQL conformance cells at the `cql-tests` corpus pin of 2026-12-30, with no excluded cells.
-   **Speed**: Leveraging columnar execution provides a **~99× median execution speedup** over traditional sequential engines on shared successful benchmark measures (2025 QI-Core suite, DuckDB 2.0.1).
-   **Transparency**: The resulting SQL is fully inspectable, allowing for auditability and debugging.
-   **Portable**: measures that `include` other libraries can be resolved from
    FHIR packages, pinned by content hash and replayed offline — see
    [Distributing CQL Artifacts](/docs/user-guide/analytics/cql-artifacts/).

---

## 2. Basic Usage

Evaluating a clinical measure is handled via the high-level `evaluate_measure` API.

```python
import fhir4ds

# 1. Initialize connection
con = fhir4ds.create_connection()

# 2. Evaluate a CQL library
# This translates the logic to SQL and executes it across all patients
result = fhir4ds.evaluate_measure(
    library_path="./CMS165.cql",
    conn=con,
    parameters={"Measurement Period": ("2025-01-01", "2025-12-31")}
)

# 3. Analyze results as a pandas DataFrame
df = result  # evaluate_measure returns a pandas.DataFrame
```

---

## 3. The Translation Pipeline

FHIR4DS achieves its performance by treating CQL as a compiled language. The translation pipeline operates in four distinct stages:

### Stage 1: Parsing and AST Generation
The CQL source is parsed into an Expression Logical Model (ELM) compatible Abstract Syntax Tree (AST). This stage ensures the logic is syntactically correct.

### Stage 2: Logical Optimization
The engine analyzes the AST to simplify expressions, deduplicate library dependencies, and resolve terminology (ValueSets) into set-based identifiers.

### Stage 3: SQL Generation
Every node in the logic tree is translated into a corresponding DuckDB SQL fragment. This moves the logic from a patient-by-patient loop into a **set-based population query**.

### Stage 4: Columnar Execution
DuckDB executes the final SQL statement. Because the logic is now part of the database query, it utilizes modern CPU optimizations (SIMD) to process thousands of patients in milliseconds.

---

## 4. SQL Integration

In addition to full measure evaluation, FHIR4DS registers specialized clinical primitives directly in your DuckDB connection. You can use these in standard SQL queries:

-   **Age Calculation**: `AgeInYears()`, `AgeInMonths()`.
-   **Interval Logic**: `intervalContains()`, `intervalOverlaps()`.
-   **Code Membership**: `in_valueset()`.

---

## 5. Semantics to know

Both engines (the C++ extension and the Python fallback, parity-tested on
the same cells) implement these rules:

- **Units have dimensions.** A UCUM unit resolves to a dimension and an exact
  factor (`fhir4ds/cql/duckdb/udf/quantity.py`). Arithmetic and comparison
  between convertible units of one dimension succeed: `1 'g' + 1 'ng'` is
  `1000000001 'ng'`, `1 'g' / 1 'ng'` is `1000000000 '1'`, and `mod` /
  `div` answer in the divisor's unit. Equivalence (`~`) converts to the less
  granular unit, so `10 'mm' ~ 2 'cm'` is `false` and `1 'mo' ~ 30.4375 'd'`
  is `true`. The UCUM year is 365.25 days everywhere.
- **`expand` is bounded.** More than 10,000 points (`EXPAND_MAX_POINTS`) is
  refused, not truncated: the native engine raises a DuckDB `Invalid Input
  Error` naming the cap and the remedy, the Python engine `ExpandLimitError`
  (`fhir4ds/cql/duckdb/udf/interval.py`).
  Without `per`, the step is one unit of the coarsest precision written on
  the bounds (CQL 1.5 §9.10): `expand Interval[@T00:00:00, @T00:00:02]` has
  three points. A list element with no expansion inside the DateTime range
  makes the whole result `null`; a list element that is `null` is skipped.
- **`as` binds tighter than arithmetic** (CQL 1.5 grammar): `1 + 2 as Integer`
  is `1 + (2 as Integer)`. Parenthesise to cast a whole sum.
- **`in` with a literal list** inside a retrieve is lowered to a constant
  `IN` list (`_static_primitive_list_in`), so a thousand literals cost no
  per-row unnest. A list held in a parameter or a column is still evaluated
  per element.
- **Time zones.** DateTime values with different offsets are normalised to
  the evaluation request's offset when compared at hours or finer; day and
  week durations read the written wall clock (`fhir4ds/evaluation.py`).

---

:::tip 

Advanced Configuration
For details on low-level translator classes, ELM exports, and **Audit Mode** configuration, see the [CQL API Reference](/docs/api-reference/cql/).

:::
