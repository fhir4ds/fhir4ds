# Rules — DQM

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/dqm/AGENTS.md`. Each entry keeps its id
(`DQ###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| DQ005 | Known Fragile Areas (Domain 9 audit) | fhir4ds/dqm/AGENTS.md |

<a id="DQ005"></a>

## Known Fragile Areas (Domain 9 audit)

1. **`audit_mode='full'` SQL emission binder failures (FIXED iter-7)** —
   QA-016 (RESOLVED). The original bug had two failure modes:
   (a) `Referenced table "p" not found!` — fixed by replacing the
   unbound `p` alias with `_pt` in 5 sites: 3 in
   `fhir4ds/cql/translator/ast_helpers.py::_inject_audit_evidence`
   (lines ~1698/1712/1725) and 2 in
   `fhir4ds/cql/translator/cte_manager.py` audit CTE pre-compute lookup
   (lines ~614/622).
   (b) `Need named argument for struct pack` — fixed by introducing
   `_fully_demote_audit_to_bool` in
   `fhir4ds/cql/translator/expressions/_query.py:114-235`. The fix
   detects when an audit_xxx chain contains an `audit_leaf` wrapping a
   complex argument (EXISTS subquery or non-trivial function call like
   intervalContains/coding_matches) and recursively eliminates all
   audit_and/or/not/leaf macros from the boolean expression, producing a
   plain boolean that DuckDB's binder can plan safely. The audit evidence
   is preserved by the OUTER per-patient audit CTE in cte_manager.py
   which wraps the entire definition as `audit_leaf(EXISTS(...))`. The
   inner WHERE-clause audit macros were redundant — they would have
   produced duplicate evidence that the outer CTE already captures.
   Defense-in-depth: an explicit `_fully_demote_audit_to_bool` call is
   also made at the with-such-that translation site
   (`_query.py:4885-4906`). After the fix, 4/5 sampled CMS measures pass
   FULL audit (CMS135, CMS165, CMS71, CMS996). CMS2 is legitimately
   skipped (SQL > 350k chars). The conformance runner still silently
   falls back to non-audit SQL (`runner.py:201-213`) when audit fails,
   but this no longer triggers for the sampled measures.

   **Note on action hint:** the public API
   `MeasureEvaluator.evaluate(audit_mode='full')` may still wrap
   binder errors with a hint pointing to `audit_mode='population'` —
   see `fhir4ds/dqm/evaluator.py::_maybe_wrap_audit_binder_error`.
   POPULATION mode remains the recommended production path for all
   measures and is unaffected by any audit-emission binder quirks.

2. **POPULATION audit mode emits no evidence for boolean-combination
   definitions** — QA-018 (FIXED in iter-7). `evaluator.py:_generate_narrative`
   line ~1646 hardcoded `evidence_captured = audit_mode != POPULATION`,
   hiding concrete resource evidence behind the generic
   "evidence not captured in this audit mode" message. The fix makes
   `evidence_captured` reflect whether the cell actually has evidence
   (`bool(ev_dicts) or audit_mode == FULL`). Note: POPULATION mode still
   emits no `_audit_item` for boolean-combination definitions upstream
   (ast_helpers.py); the iter-7 fix only ensures that when evidence IS
   present, the narrative uses it.

3. **Numerator evidence not pruned when patient is in denominator_exclusion**
   — QA-017 (FIXED in iter-7). `_prune_population_evidence` only acted on
   `AuditPersona.EXCLUSION` cells; numerator cells kept their SQL-emitted
   evidence, which was often the denominator criterion (LVSD Encounter)
   rather than the numerator criterion (MedicationRequest). The fix
   extends `_prune_population_evidence` to detect when a patient is in
   `denominator_exclusion` and short-circuits the numerator cell,
   replacing its evidence with `[]` and setting `effective_result=False`.

4. **Conformance runner hardcodes `audit=False`** — QA-019 (FIXED in
   iter-7). `conformance/scripts/run_dqm.py` now accepts a `--audit` CLI
   flag that enables audit-mode SQL emission (POPULATION tier). Default
   remains `audit=False` to preserve the historical 47/47 baseline; CI
   can opt in via `--audit` to surface audit emission bugs.


