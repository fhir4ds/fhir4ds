# History — DQM

Dated records, moved VERBATIM from `fhir4ds/dqm/AGENTS.md`. Each entry keeps its id
(`DQ###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| DQ007 | Carded: evidence for a FALSE comparison (QA-20-005, iteration 20) | fhir4ds/dqm/AGENTS.md |

<a id="DQ007"></a>

## Carded: evidence for a FALSE comparison (QA-20-005, iteration 20)

A FALSE comparison definition carries NO evidence, while a FALSE `exists()`
carries the sanctioned `operator='absent'` sentinel — so a narrative can name the
resource that SATISFIED a threshold but not the Observation whose value missed
it. **Carded, not fixed**, because it is an evidence-model decision rather than a
mechanical defect:

- `audit_comparison` (fhir4ds/cql/duckdb/macros/audit.py) already emits one
  evidence row regardless of `result_val`, so the loss is DOWNSTREAM of the
  macro, not a missing emission.
- The natural carrier is the boolean define CTE, which is row-PRESENCE encoded
  (root AGENTS.md, CQL-04 doctrine: do not add value columns to boolean CTEs
  without reworking every `EXISTS` reference). Carrying not-met findings means a
  row for every non-qualifying patient and a matching change in the population
  SQL, evidence compaction and narrative/export surface.
- No wrong answer is produced (masks, counts and attribution are unaffected), so
  the two product choices — emit a not-met finding naming the failing operand,
  or register the exists-only convention as NOT A BUG — belong with the CQL audit
  owner, not with a count/attribution fix.


