# 0001. Translators emit SQL that calls DuckDB UDFs; the FHIRPath engine is the core layer

**Status:** accepted (historical decision, extracted from the root AGENTS.md on 2026-12-18). This section is descriptive rather than a decision record: it is a layering diagram, kept here as the record of the chosen layering.

## Context

The repository grew several front ends (CQL measures, FHIRPath queries, ViewDefinitions) that all need to run on DuckDB, and it was not written down anywhere how the pieces stack up.

## Decision

- The diagram fixes four layers. An application layer holds the three kinds of input. A translation layer (`fhir4ds.cql`, `fhir4ds.viewdef`) turns CQL and ViewDefinitions into SQL. A DuckDB UDF layer (`fhir4ds.fhirpath.duckdb`, `fhir4ds.cql.duckdb`) provides functions such as `fhirpath()`, `fhirpath_text()`, `AgeInYears()` and `DurationInDays()` that the generated SQL calls. A core layer (`fhir4ds.fhirpath`) is the FHIRPath parser and evaluator engine that the UDF layer uses.

## Consequences

- Translators produce SQL; they do not evaluate FHIRPath themselves. They call the UDF layer.

- Work on FHIRPath semantics belongs in the core layer, with the UDF layer as a wrapper. A change to evaluation made in a translator or in a UDF is in the wrong layer.

- A new front end is a new translator that targets DuckDB SQL and the existing UDFs.

- The package pages in `docs/architecture/` describe the current structure in more detail; see [`fhir4ds.md`](../architecture/fhir4ds.md).

## Source (verbatim)

<a id="S005"></a>

## Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                      APPLICATION LAYER                          │
│  CQL Measures  │  FHIRPath Queries  │  ViewDefinitions         │
└────────┬───────────────┬───────────────────┬───────────────────┘
         │               │                   │
         ▼               ▼                   ▼
┌─────────────────────────────────────────────────────────────────┐
│                      TRANSLATION LAYER                          │
│  fhir4ds.cql  │  (direct)          │  fhir4ds.viewdef          │
│  CQL → SQL    │                    │  ViewDef → SQL            │
└────────┬───────────────┴───────────────────┴───────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────────────┐
│                      UDF LAYER (DuckDB)                         │
│  fhir4ds.fhirpath.duckdb     │  fhir4ds.cql.duckdb             │
│  fhirpath(), fhirpath_text() │  AgeInYears(), DurationInDays() │
└────────┬───────────────────────┴────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────────────┐
│                      CORE LAYER                                 │
│  fhir4ds.fhirpath                                               │
│  FHIRPath parser and evaluator engine                           │
└─────────────────────────────────────────────────────────────────┘
```
