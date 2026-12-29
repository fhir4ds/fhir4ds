# fhir4ds.testgen — architecture

Part of [fhir4ds](../../AGENTS.md). See the [package rules](../../fhir4ds/testgen/AGENTS.md)
and [usage](../../fhir4ds/testgen/README.md).

## Purpose

Coverage-guided synthetic fixture development for clinical CQL logic. The tool
identifies observable decisions, evaluates existing test fixtures and proposes
reviewable mutations. Observed outcomes and approved expectations are distinct.

## Module map

| Module | Responsibility |
|---|---|
| `decisionpoints.py` | Extract stable, library-scoped AST decisions and retrieve types |
| `coverage.py` | Attribute audit evidence and evaluated root decisions, aggregate observations |
| `mutations.py` | Seeded mutations, typed references, base R4 cardinality checks and checked edit replay |
| `generate.py` | Isolated resource snapshots, population mapping and bounded candidate generation |
| `records.py` | Stable candidate identities, result records and NDJSON/JSON export |
| `cli.py` | Assemble fixture partitions and authored cases, wire coverage, generate and replay |

## Invariants

- The run owns one DuckDB connection and reuses terminology. Each evaluation
  loads a fresh resource snapshot to avoid cross-fixture interference.
- Evidence is scoped to the authored definition. Ambiguous nested decisions and
  unsupported constructs cannot be promoted to outcome coverage.
- Mutation outcomes are observations until reviewed. Resource and patient
  identities are stable, typed and distinct from the seeds. Replay checks the
  seed digest, pre-edit values, observed populations and targeted coverage.
- Input and evaluation errors surface in diagnostics and command exit status.
- Includes resolve through the product's rule, never by reading a directory: testgen loads only the main library's include closure, each library by the identifier the include names (qualified or not) as a `<Name>.cql` file in the `--include-dir`s and then as a bundled library; an unreferenced file is not read, and a referenced include that does not parse fails naming the file.
- Base R4 metadata determines optional-element deletion and required fields on
  new resources. Full invariants and profile validation require a separate validator.
- Exit codes (`fhir4ds/testgen/cli.py`): a missing `--data` path exits 2, unreadable
  seeds are reported on stderr, and an exclusion template is validated with its
  file named.
