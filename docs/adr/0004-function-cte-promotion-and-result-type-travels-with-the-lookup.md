# 0004. Promoting a function to a CTE is the dedup lever, and its result type must travel with the lookup

**Status:** accepted (historical decision, extracted from the root AGENTS.md on 2026-12-18)

## Context

One measure (CMS0334) took 640 s of a ~700 s `--suite qi-core` gate. A single define's CTE held about 1,670 copies of one `fhirpath_text` extraction because `lastEstimatedGestationalAge` was on `_FUNCTION_CTE_PROMOTION_DENYLIST`, so each call inlined its body, and each inlined body re-inlined another function instead of using its promoted CTE (2026-11-11).

## Decision

- Function-CTE promotion is the lever that removes repeated evaluation: a promoted function is evaluated once per row. The denylist entry was removed, with three supporting fixes: placeholder resolution falls back to `(type, valueset)` when it is unambiguous; provisional `"<Type>: <valueset>"` retrieve names in promotion bodies are rewritten; and return-type inference consults `FunctionInfo.return_type` first, including functions from included libraries.

## Consequences

- When a function is promoted to a CTE, its RESULT TYPE must travel with the lookup. An opaque row-keyed VARCHAR lookup defeats unit-aware comparison; before the fix every patient was dropped and CMS0334 fell to 57.8% accuracy.

- Keep the denylist honest: re-enable an entry once its stated blocker is fixed, or the inline blow-up returns.

- Result recorded in the source: CMS0334 went from 640 s to about 19.5 s, SQL from 2.69 MB to 0.77 MB, accuracy unchanged at 135/135.

## Source (verbatim)

<a id="S094"></a>

## Translator performance — function-CTE promotion is the dedup lever (2026-11-11, PERF-01)

The whole `--suite qi-core` gate runtime was ONE measure: CMS0334 spent 640 s of the
gate's ~700 s, and 624 s of that was a single define's CTE
(`Delivery Encounter With Estimated Gestational Age ≥ 37 Weeks`, 1.66 MB) holding
~1,670 copies of one `fhirpath_text(TimeOfDelivery.resource, '(value).type().name')`
extraction. Root cause: `lastEstimatedGestationalAge` sat in
`_FUNCTION_CTE_PROMOTION_DENYLIST`, so every call inlined its body, and each
inlined body re-inlined `lastTimeOfDelivery`'s body instead of using that
function's promoted CTE. Promotion reduces this to one evaluation per row.

Re-enabling it needed three supporting fixes (all load-bearing):

1. **Profile-agnostic placeholder fallback** (`placeholder.resolve_placeholders`).
   Promotion CTE bodies are translated outside the measure's own retrieve scan,
   so their placeholder key carries no `profile_url` and missed the
   `(type, valueset, profile)` entry, falling back to a URL-shaped CTE name.
   Match on `(type, valueset)` when it is unambiguous.
2. **Provisional retrieve-name repair.** Query sources record a provisional
   `"<Type>: <valueset>"` CTE name on the alias symbol; references that bypass
   the `RetrievePlaceholder` (promotion bodies) emitted that string verbatim →
   `Catalog Error: Table with name "Observation: http://cts.nlm…" does not exist`.
   `resolve_placeholders` now rewrites quoted identifiers matching that shape.
3. **Declared-return-type inference** (`_is_cql_quantity_expr`). A promoted
   Quantity-returning function resolves to an opaque row-keyed VARCHAR lookup, so
   body-based inference failed and the comparison took the dynamic-value path
   `TRY_CAST(<Quantity JSON> AS DOUBLE) >= 37` → NULL → every patient dropped
   (CMS0334 fell to 57.8%). Inference now consults `FunctionInfo.return_type`
   first, including functions in included libraries (`context.includes[*].functions`).

Result: CMS0334 640 s → ~19.5 s execution (33×), SQL 2.69 MB → 0.77 MB, accuracy
unchanged at 135/135. DOCTRINE: when a function is promoted to a CTE, its RESULT
TYPE must travel with the lookup — an opaque lookup silently defeats unit-aware
comparison. And keep the denylist honest: re-enable entries once their stated
blocker is fixed, otherwise the inline blow-up returns.
