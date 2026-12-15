# Desktop CQL shadow audit

FHIR4-145 moved `intervalStart`, `intervalEnd`, `intervalFromBounds`,
`intervalContains`, `intervalIncludes` and the two peer-aware bound accessors
to the native desktop path. The audit compared direct Python and native calls
in addition to running the CQL corpus. Generated CQL does not exercise every
public SQL overload.

The remaining entries in
[`_PYTHON_PREFERRED_CPP_CONFLICTS`](../../fhir4ds/cql/duckdb/extension.py)
cover these differences.

| Functions | Representative gap |
| --- | --- |
| Width, endpoint predicates, interval comparisons and precision-qualified predicates | Signed width for empty integer intervals, three-valued results for unknown endpoints, and mixed-precision date comparisons |
| Interval intersection, union, difference and collapse | Output bounds and representation for open or partial endpoints, plus collapse with an explicit null `per` argument |
| `HighBoundary`, `LowBoundary`, `predecessorOf`, `successorOf`, `quantityToInterval`, quantity rounding | Decimal precision, temporal boundary representation and large-magnitude Quantity serialization |
| `dateAddQuantity`, `dateSubtractQuantity`, `cqlDateTimeAdd` | Adding a unit finer than the input precision |
| `CanConvertQuantity`, `quantityConvert`, `quantity_convert`, `ratioCompare` | Compound and reciprocal UCUM conversion, such as `mg/dL` to `g/L` |
| `ToQuantity`, `ToRatio`, `ConvertsToQuantity`, `ConvertsToDate` | Structured Quantity and Ratio inputs, reciprocal units, and Date conversion from a DateTime with an offset |

The [interval retirement regression tests](../../fhir4ds/cql/duckdb/tests/integration/test_interval_shadow_retirement.py)
exercise raw native and Python fallback calls across closed and open bounds,
nulls, peer sentinels, and temporal precision. Use the integration parity suite
and the official CQL corpus when removing more desktop shadows.
