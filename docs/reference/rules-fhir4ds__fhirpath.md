# Rules — FHIRPath (Python)

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/fhirpath/AGENTS.md`. Each entry keeps its id
(`FP###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| FP007 | QA it14 (v0.0.28, Domains 1+2) — `fhirpath_is_valid` arithmetic classifier and the conversion `format` argument | fhir4ds/fhirpath/AGENTS.md |

<a id="FP007"></a>

## QA it14 (v0.0.28, Domains 1+2) — `fhirpath_is_valid` arithmetic classifier and the conversion `format` argument

Two validity-surface defects the iteration-14 SKEPTIC pass filed; both are
fallback-only (native was already correct on the Quantity family) and neither
touches evaluation semantics.

- **QA-14-001: the classifier must recognise the arithmetic type-error family
  STRUCTURALLY.** `_is_valid_empty_result_error` (duckdb/udf.py) used to accept
  `Cannot [` messages **unless** they contained
  `fhir4ds.fhirpath.engine.nodes.FP_` — a substring any legitimate operand
  rendering leaked, because `str()` of an operand COLLECTION renders each node
  through `__repr__` (`<class '…FP_Quantity'><1 'mg'>`, and `FP_TimeBase`
  subclasses have no `__repr__` at all, so they rendered
  `<…FP_Date object at 0x7f…>` — a memory address). Result: every legal §6.6
  type error whose operand was a Quantity (`'a' + 1 'mg'`) was INVALID on the
  fallback and VALID natively. Now: messages are rendered per element
  (`math._render_arithmetic_operand`, no Python `repr`) and classified by SHAPE
  (`udf._is_arithmetic_type_error_message`: `Cannot ` + a space-delimited
  `+ - * / div mod` token). `&`'s "Cannot concatenate a collection with more
  than one item" carries no operator token and stays INVALID.
- **Temporal operands take the date/time family, not the numeric one.** Native
  reports a mismatched temporal operand as "Invalid operands for date/time
  arithmetic" and its classifier does NOT accept that family (the pinned
  temporal-arithmetic validity contract), so
  `math._arithmetic_type_error` emits that message whenever an operand is an
  `FP_TimeBase` or a temporal-shaped String. `'a' + @2024-01-01` is therefore
  INVALID on both engines while `'a' + 1 'mg'` is VALID on both. Do not
  "unify" these two families — the divergence from §6.6 prose is native's, and
  parity plus the pinned contract govern. Known residual (pre-existing, carded):
  `'a' * @2024-01-01` / `'a' div @T10:00` are still VALID on the fallback and
  INVALID natively — the `* / div mod` operands fail
  `check_number_param`'s "Expected number or quantity, got:" family before the
  operator runs, which would need a static temporal-operand precheck.
- **QA-14-002: the §5.5.4/§5.5.5 `format` argument is validated only where it
  is USED.** `toDate`/`toDateTime`/`convertsToDate`/`convertsToDateTime` now
  declare arity `1: ["Any"]` and validate inside
  `misc._format_argument`, i.e. only on the String-input branch: `1.toDate(1)`
  is valid (the format is never consulted) while `'2015'.toDate(1)` keeps the
  exact eager message (`Expected string, got: 1`) and stays invalid, matching
  native. `conformsTo(<unresolvable profile>)` joined the accepted execution
  families ("Unable to resolve structure definition: ", fixture
  `testConformsTo3` invalid="execution").
- Guards: `fhir4ds/fhirpath/tests/unit/test_arithmetic_error_messages.py`
  (message contract) and
  `fhir4ds/fhirpath/duckdb/tests/integration/test_qa14_validity_classification.py`
  (dual-path validity + a classifier contract test + the retained-invalid
  controls). Sweep every expression in `tests-fhir-r4.xml` through both
  `fhirpath_is_valid` implementations after touching the classifier — it is the
  cheapest way to see a family flip (0/1168 divergences at the time of writing).


