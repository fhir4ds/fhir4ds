# fhir4ds.testgen — working rules

Coverage-guided clinical test case generation (AMUX-309). Design:
`fhir4ds-private/docs/architecture/plans/FEATURE_TEST_CASE_GENERATION.md`.

## Where things are

- `decisionpoints.py` — static extraction of decision points from the CQL AST (`fhir4ds.cql.parser`), plus `DecisionPointSet.definition_types` (retrieve types per definition).
- `coverage.py` — matches `explain_patient` evidence to decision points; `compute` aggregates into a `CoverageReport`.
- `mutations.py` — the named, seeded mutation catalogue; `apply_edits` replays recorded edits.
- `generate.py` — `RunEvaluator` (one connection per run) and the bounded `generate_candidates` loop.
- `records.py` — `Candidate` records, digests, export writers.
- `cli.py` — `fhir4ds testgen coverage|generate|replay`.

## Rules to keep

- Never label an expectation. The engine's result is recorded as `observed`; every candidate is `needs_review` with `proposed_expected = None` (INV-F).
- Evaluation failures are surfaced (`errors` in every result and report; CLI exit 1), never reported as "not exercised".
- An unknown population define is invalid input: fail fast in `RunEvaluator` (CLI exit 2).
- Seed fixtures are read-only: deep-copy before mutating; candidates get a new patient id (`<seed>-tg<n>`) with references rewritten.
- Only `context Patient` libraries are supported; `RunEvaluator` enforces it because isolation relies on patient pushdown.
- Everything is deterministic: seeded RNG, id-ordered iteration, content-derived ids (`dp-`, `cand-`), stable JSON output. Two runs must be byte-identical (`test_testgen_cli.py`).
- Mutations write only values known valid for their element (see the trap below); resources are never invented, only cloned from the seed or a caller-supplied template.

## Traps

- `validate_resource` is a shallow structural check, not FHIR-schema validation: an `Observation` without `code` or `status` passes. Validity is by construction; the post-mutation gate only catches gross breakage (e.g. no `resourceType`).
- Where-clause predicates emit no leaf of their own: a matched retrieve proves some row passed (`qualifying-row` basis), never each predicate's operands — such points are `exercised`, never `exercised_false`.
- The engine retranslates audit-FULL SQL per patient pushdown (~1.5 s per new patient); loading every value set costs far more (~9 s for 712) — always narrow to the declared ones (`cli.narrow_valuesets`).
- A library must declare its value sets (`valueset "X": 'url'`); an undeclared name matches nothing and populations silently come out `False`.
- Test file basenames must be unique repo-wide (`test_testgen_*.py`): two `test_cli.py` files break the root collection.
- `fhir4ds/cli/main.py` imports this package lazily inside `main()`; keep it that way so `fhir4ds --help` stays cheap.

## Tests

```
python3 -m pytest fhir4ds/testgen/tests -q
```
