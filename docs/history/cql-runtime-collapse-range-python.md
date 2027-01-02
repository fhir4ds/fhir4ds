# Collapse merge window at the range end — Python engine (bug_fix round 8, 2026-12-30)

Remediation engineer `python_interval`, review `code_review_findings_3.md` (REV3-001..005). Python-only
round: the native bundles were being rebuilt from HEAD, so nothing under `extensions/` changed and every
native answer below is source reading until the rebuild.

## REV3-001 — a `per` past the supported-value cap merged everything (MEDIUM, introduced by `3de2658ca1a`)
Root cause: `_extend_bound_by_per` told "the extension left the range" from "unsupported operand" with a
zero-quantity probe of `dateAddQuantity`; the probe clears the operand but not the per VALUE, so
`per 20000 years` (cap 10000) was taken for a range stop and the high bound became the type maximum.
Native `extend_high` (`extensions/cql/src/cql_extension.cpp:7087-7090`) checks
`IsSupportedDateQuantityValue` first and keeps the unextended bound. Fix: the same check before the
arithmetic (`_is_supported_date_quantity_value(per_value, unit)` → no extension). CQL 1.5 §9.1: the
window is `[low, high + per]`; a per with no supported value has no window size and widens nothing.
Failing-first: HEAD merged `[@9999-12-29, @9999-12-29]` and `[@9999-12-31, @9999-12-31]` under
`per 20000 years` (1 interval); now 2, on both interpreters.

## REV3-002 — `per 1 day/hour/minute/second` at the range end raised `OverflowError` (MEDIUM, pre-existing)
Root cause: `_temporal_precision_meets_or_overlaps` builds the successor of the truncated high with
`date`/`datetime + timedelta` and caught `ValueError` only; at the type maximum the successor is
`OverflowError`. Fix: `except OverflowError: return True` — the successor of the maximum lies beyond
every representable low, so `low <= successor` always holds and the intervals merge (CQL 1.5 §9.1, type
end §1.6/§1.7; native `TemporalPrecisionMeetsOrOverlaps` `:6965-6996` is pure arithmetic and merges).
Failing-first: HEAD raised `Invalid Input Error: … OverflowError: date value out of range` for
`collapse { Interval[@9999-12-31, @9999-12-31], Interval[@9999-12-31, @9999-12-31] } per 1 day`
(and hour/minute/second analogues); now one interval.

## REV3-005 — a sub-day `per` on Date-precision bounds (LOW, pre-existing)
Python: the Date Add scalar rejects sub-day units (§8.1 Add) so `per 48 hours` was an "unsupported
operand" and extended nothing. Native (`ApplyQuantityAtInputPrecision`, `:6555-6571`) converts a finer
unit to the input precision: 48 hours → 2 days. Decision: native is the better reading. CQL 1.5 §9.1
Collapse: "For Date-, DateTime-, and Time-valued intervals, this means a quantity with a temporal
unit" and "the per argument partitions the value-space for the operation into units of size 'per'" —
a 48-hour partition of the Date value-space is two days; silently discarding a legal per is the wrong
side. The corpus has no collapse cell with a Date bound and a sub-day per (grep of
`CqlIntervalOperatorsTest.xml`: only `expand` of Time intervals carries hour per). Fix: `_extend_bound_by_per`
restates a sub-day per on a Date-precision bound (no `T`) in whole days, truncated toward zero
(`int(int(value) / 24|1440|86400|86400000)`), zero days → no extension; `dateAddQuantity` itself is
unchanged (§8.1 pins Date + hours = null). Native for `per 1 hour` on Date bounds runs the
`per_precision` branch (`:7080-7081`, before the extension); Python takes `PRECISION_MEETS` first and
its hour path refuses a 10-char bound (`len(h) < n`) — both answer "no merge beyond what already
overlaps". Unverified on native until the rebuild: `sub-day-per-date`, `whole-day-per-date`,
`sub-day-per-date-under-a-day` cpp_only ids.

## REV3-003 / REV3-004 — `fhir4ds/cql/AGENTS.md`
REV3-004: the collapse range-stop rule now has a line in the Python package rules (§9.1), with the
over-cap `per` and `per 1 unit` outcomes. REV3-003: the `ToString` sentence was false for the literal
path. Probe (Python surface): `toString(@2020-12-31T23:59:59.9996)` → `'2020-12-31T23:59:59.9996'`,
`toString(@2020-12-31T23:59:59.9996Z)` → `'2020-12-31T23:59:59.9996Z'`, `toString(@T23:59:59.9996)` →
`'23:59:59.999'`, `millisecond from @2020-12-31T23:59:59.9996` → 999,
`toString(ToDateTime('…59.9996'))` → `'…59.999+00:00'`. Cause: `_translate_date_time_literal`
(`fhir4ds/cql/translator/expressions/_core.py:535-580`) returns the DateTime literal's text verbatim
(only the `@T`-only form truncates); the macro's `[0-9]{1,3}` shape then does not match and falls to the
plain `CAST` branch (`fhir4ds/cql/duckdb/macros/evaluation.py:70-76`). Out of this round's file area
(translator): the rule now states the limit. Follow-up for the orchestrator: decide whether a DateTime
`@` literal should be rewritten to three digits at translation (as the `@T` literal is) so `toString`
agrees with the value and the offset-appending branch applies; the Time literal already does.
