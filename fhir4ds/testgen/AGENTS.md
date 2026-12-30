# fhir4ds.testgen — working rules

Coverage-guided clinical test case generation (AMUX-309). Design:
`fhir4ds-private/docs/architecture/plans/FEATURE_TEST_CASE_GENERATION.md`.
See [architecture](../../docs/architecture/fhir4ds__testgen.md).

## Where things are

- `decisionpoints.py` — static extraction of decision points from the CQL AST (`fhir4ds.cql.parser`), plus `DecisionPointSet.definition_types` (retrieve types per definition).
- `coverage.py` — matches `explain_patient` evidence to decision points; `compute` aggregates into a `CoverageReport`.
- `mutations.py` — the named, seeded mutation catalogue; `apply_edits` replays recorded edits.
- `generate.py` — `RunEvaluator` (one connection per run) and the bounded `generate_candidates` loop.
- `records.py` — `Candidate` records, digests, export writers.
- `cli.py` — `fhir4ds testgen coverage|generate|replay`.

## Rules to keep

- Never label an expectation. The engine's result is recorded as `observed`; every candidate is `needs_review` with `proposed_expected = None` (INV-F).
- Includes resolve through the product's rule, never by reading a directory: `testgen` loads only the main library's include closure (transitive), each by the identifier the include names, qualified (`hl7.fhir.uv.cql.FHIRHelpers`) or not, as a `<Name>.cql` file in the `--include-dir`s (first directory wins) and then as a bundled library. An unreferenced file in an include directory is not read; a referenced include that does not parse, or cannot be found, is an error (exit 2) naming the file or the names looked for.
- Evaluation failures are surfaced (`errors` in every result and report; CLI exit 1), never reported as "not exercised".
- An unknown population define is invalid input: fail fast in `RunEvaluator` (CLI exit 2).
- Seed fixtures are read-only: deep-copy before mutating; candidates get a new patient id (`<seed>-tg<n>`) with references rewritten.
- Only `context Patient` libraries are supported. `RunEvaluator` keeps each fixture in an isolated resource snapshot and reuses terminology on the run connection.
- Everything is deterministic: seeded RNG, id-ordered iteration, content-derived ids (`dp-`, `cand-`), stable JSON output. Two runs must be byte-identical (`test_testgen_cli.py`).
- Mutations write only values known valid for their element (see the trap below); resources are never invented, only cloned from the seed or a caller-supplied template.

## Traps

- `validate_resource` checks loader identity and JSON serialization. Remove only elements established optional by base R4 metadata; added resources require their base R4 fields and valid local references. Unknown cardinality blocks removal.
- Match evidence by library and definition, then by an unambiguous decision signature. A root evaluated decision can attest its own outcome; rendered nested operand evidence cannot establish all CQL outcomes. Qualifying-row evidence must come from the same positive query. A connective arm requires evidence of its own operand.
- Key resource identities by type and id; rewrite actual references only. Replay validates the seed digest, recorded before values and observed results. Missing seeds and any failed evaluation fail the command.
- The engine retranslates audit-FULL SQL per patient pushdown (~1.5 s per new patient); loading every value set costs far more (~9 s for 712) — always narrow to the declared ones (`cli.narrow_valuesets`).
- A library must declare its value sets (`valueset "X": 'url'`); an undeclared name matches nothing and populations silently come out `False`.
- Test file basenames must be unique repo-wide (`test_testgen_*.py`): two `test_cli.py` files break the root collection.
- `fhir4ds/cli/main.py` imports this package lazily inside `main()`; keep it that way so `fhir4ds --help` stays cheap.

## Tests

```
python3 -m pytest fhir4ds/testgen/tests -q
```

## v0.0.31 rules

- A `--data` path that does not exist is invalid input (exit `2`); a seed file that
  cannot be read is reported on stderr as well as in `report.fixtures.skipped`.
- `--exclusion-template` is validated by `cli.py::_exclusion_template`: a `ValueError`
  naming the file for text that is not JSON and for a document that is not a resource.
