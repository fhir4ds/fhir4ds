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

### Precision-qualified containment (FHIR4-147 and FHIR4-149)

`intervalContainsPrecise`, `intervalIncludesPrecise` and
`intervalIncludedInPrecise` compared raw bounds on both sides. An interval with
an open bound therefore did not include itself at any precision, and at a
precision coarser than the successor step the container's own open bound
compared equal to the successor it excludes. Both sides now compare effective
bounds (CQL 1.5 9.14 Start / 9.15 End), as the non-precision overloads and the
Python authority do. Measured by a differential probe of the C++-only and
Python-only connections: definite-wrong answers fell from 101 to 37 per
function, and every remaining open-bound case is a timezone-offset case.

The 37 disagreements per function that FHIR4-147 left open were three causes, tracked
as FHIR4-149 and settled against the specification before any engine changed. Each is
fixed on both engines, together with two further causes the same probe found:

| Cause | Python | Native |
| --- | --- | --- |
| Quantity bounds and points | Serialised a parsed Quantity bound through `repr` (not a point), so self-inclusion at a bound was false | correct |
| Integer versus Decimal bounds | correct | Treated the type mix as incomparable, so containment was false |
| Timezone offsets at hour-or-finer precision | correct | Compared components and ignored offsets |
| One bound definitely false, the other unknown | correct | Answered NULL before the false bound could decide |
| Outer interval with an OPEN null bound | Treated a typed-null inner bound as vacuously included, so it answered TRUE where the plain predicate answers NULL (FHIR4-42) | correct |

The native precise predicates compare an OPEN bound through its EFFECTIVE bound, as the
Python authority does: an exclusion finer than the requested precision is not a definite
false (`Interval[@2024, @2024-12-31) contains @2024-01-01` is TRUE at year precision). The
non-precise native `Interval::contains_point` still checks the authored open flag; it is
unchanged here.

`python -m fhir4ds.cql.duckdb.tests.probes.precise_containment_differential` compares the
three functions on both engines over literal, Quantity, Integer/Decimal, Time, partial-date,
null-bound (`__null__`, open and closed) and FHIR Period operands: 11,084 cells, 0
disagreements. The three names STAY in `_PYTHON_PREFERRED_CPP_CONFLICTS`: zero
disagreements on the probe is the precondition for retiring a shadow, not the proof, and
retiring them moves desktop measure evaluation onto the native path, which needs its own
DQM digest comparison first.

The [interval retirement regression tests](../../fhir4ds/cql/duckdb/tests/integration/test_interval_shadow_retirement.py)
exercise raw native and Python fallback calls across closed and open bounds,
nulls, peer sentinels, and temporal precision. Use the integration parity suite
and the official CQL corpus when removing more desktop shadows.
