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
| Width, endpoint predicates, interval comparisons and precision-qualified ordering predicates | Signed width for empty integer intervals, three-valued results for unknown endpoints, and mixed-precision date comparisons |
| Interval intersection, union, difference and collapse | Output bounds and representation for open or partial endpoints, plus collapse with an explicit null `per` argument |
| `HighBoundary`, `LowBoundary`, `predecessorOf`, `successorOf`, `quantityToInterval`, quantity rounding | Decimal precision, temporal boundary representation and large-magnitude Quantity serialization |
| `dateAddQuantity`, `dateSubtractQuantity`, `cqlDateTimeAdd` | Adding a unit finer than the input precision |
| `CanConvertQuantity`, `quantityConvert`, `quantity_convert`, `ratioCompare` | Compound and reciprocal UCUM conversion, such as `mg/dL` to `g/L` |
| `ToQuantity`, `ToRatio`, `ConvertsToQuantity`, `ConvertsToDate` | Structured Quantity and Ratio inputs, reciprocal units, and Date conversion from a DateTime with an offset |

### Precision-qualified containment (FHIR4-147, closed; FHIR4-149, open)

`intervalContainsPrecise`, `intervalIncludesPrecise` and
`intervalIncludedInPrecise` compared raw bounds on both sides. An interval with
an open bound therefore did not include itself at any precision, and at a
precision coarser than the successor step the container's own open bound
compared equal to the successor it excludes. Both sides now compare effective
bounds (CQL 1.5 9.14 Start / 9.15 End), as the non-precision overloads and the
Python authority do. Measured by a differential probe of the C++-only and
Python-only connections: definite-wrong answers fell from 101 to 37 per
function, and every remaining open-bound case is a timezone-offset case.

The three functions stay shadowed. The 37 remaining disagreements per function
come from three separate causes, tracked in FHIR4-149 and not to be changed
before each is settled against the specification text:

| Cause | Cases | C++ | Python | Settled? |
| --- | --- | --- | --- | --- |
| Timezone offsets: `10:00:00+02:00` is `08:00:00Z` | 16 | True | False | No: the offset-normalisation text still has to be quoted |
| A Quantity interval against itself | 14 | True | False | Appendix B Includes: an interval includes itself, so Python is wrong |
| Decimal against Integer bounds: `[1.5, 3.5]` includes `[2, 3]` | 7 | False | True | Appendix B Includes: C++ is wrong |

The [interval retirement regression tests](../../fhir4ds/cql/duckdb/tests/integration/test_interval_shadow_retirement.py)
exercise raw native and Python fallback calls across closed and open bounds,
nulls, peer sentinels, and temporal precision. Use the integration parity suite
and the official CQL corpus when removing more desktop shadows.
