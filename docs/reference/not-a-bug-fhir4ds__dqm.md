# Rules — DQM

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/dqm/AGENTS.md`. Each entry keeps its id
(`DQ###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| DQ006 | NOT A BUG Registry | fhir4ds/dqm/AGENTS.md |

<a id="DQ006"></a>

## NOT A BUG Registry

- **`denominator_exception` masking when patient is in numerator**:
  correctly sets `effective_result=False` when numerator is True. Per
  CMS eCQM Logic Guidance, exceptions only apply when patient is NOT in
  numerator.

- **Resource ID traceability format**: every evidence `target` is a
  well-formed `ResourceType/id` string (e.g., `Encounter/abc-123`).

- **Exclusion-persona pruning for non-excluded patients**: when a patient
  has denominator_exclusion criteria raw=True but is NOT in denominator
  (e.g., failed IP), `effective_result=False` correctly prunes the
  evidence.

- **Deduplication of audit rows in FULL mode**:
  `_execute_compiled_group` (evaluator.py:1411-1419) drops Cartesian-
  product duplicates by `patient_id` keep=first.


