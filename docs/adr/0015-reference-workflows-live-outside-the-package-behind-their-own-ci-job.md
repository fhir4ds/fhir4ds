# ADR 0015: reference workflows live outside the package, behind their own CI job

Date: 2026-12-22 · Status: accepted · Card: AMUX-335 (RT-B)

## Context

The Developer Tooling Reference Workflows plan needs runnable demonstrations that prove the public
tools compose end to end. They are integration collateral, not product. `fhir4ds/operations` is the
JSON capability surface for the web adapters, and no other subpackage is a home for a demo harness.
`testpaths` is `["fhir4ds"]`, so nothing under `examples/` is collected by the ordinary pytest run.

## Decision

- Reference workflow code lives under `examples/reference-workflows/`, unpackaged, beside its
  mappings, expected facts and fixtures.
- It imports public `fhir4ds` names only; a test fails on a private import.
- One dedicated CI job runs `python -m pytest examples/reference-workflows` and fails on any skip.
- Its expected facts are derived from source files by separate code, never from engine output.

## Consequences

- Nothing in the wheel grows; the public API surface is unchanged.
- The job is a second explicit path list (S122): it is the only place that path runs, and a red
  directory elsewhere is not hidden by it because the sweep job is unchanged.
- A defect found in a tool becomes its own card; it is recorded here, not patched around.
- When RT-A publishes a shared manifest, the dataset root is the only thing that changes.
