# 0013. Population SQL prepares its own definition metadata

**Status:** accepted (AMUX-322).

## Context

The population translator classifies each reference to a CQL definition from the definition's
metadata: its row shape and value column. Definitions are lowered in library order, so a reference
to a definition that appears later in the library found no metadata and fell back to a default
shape. Only the DQM conformance runner called `prepare_population_metadata` first; the public
`fhir4ds.evaluate_measure` did not, and returned `Initial Population` and `Denominator` as true for
6 of 33 CMS50 patients where the fixtures say false. Of the 74 gated measures, 41 generated
different population SQL on the unprepared path.

## Decision

`translate_library_to_population_sql` runs `prepare_population_metadata` itself for a library the
translator has not prepared. The prepared state is the library object, so a translator reused for
another library prepares again.

Alternatives that were not taken:

- Adding the call to `evaluate_measure` leaves the same trap for every other caller.
- Raising on missing metadata is correct but moves the requirement onto every caller.
- An unconditional extra pass inside the method produced SQL different from the prepared route
  for three measures, because lowering with metadata already present differs from lowering
  without it.

## Consequences

- Every caller gets the SQL the conformance gate validates, without a preparation step.
- The conformance runner's SQL is unchanged; its explicit call is redundant.
- Translation through the public path costs more (78 s to 97 s over the 74 gated measures),
  measured against a path that was wrong.
- `translate_library` keeps the dependency; callers that need forward references there still
  call `prepare_population_metadata` first.
