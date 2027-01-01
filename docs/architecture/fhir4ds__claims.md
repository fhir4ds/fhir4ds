# fhir4ds.claims — architecture

Part of [fhir4ds](../../AGENTS.md). See the [package rules](../../fhir4ds/claims/AGENTS.md)
and [usage](../../fhir4ds/claims/README.md).

## Purpose

Convert medical and pharmacy claims and eligibility tables into FHIR R4
resources for the existing fhir4ds resource store and analytical tools. The
principal resource is `ExplanationOfBenefit`, with related Patient, Coverage,
Organization and Practitioner resources. A declarative, versioned input contract
allows different data sources to share the same conversion and diagnostics.

## Module map

| Module | Responsibility |
|---|---|
| `contract.py` | Logical tables, field types and required bindings |
| `mapping.py` | Mapping configuration parsing and scalar normalization |
| `sources.py` | CSV, Parquet, DuckDB and Postgres implementations of `TableProvider` |
| `preflight.py` | Source and normalized-row diagnostics for required values, keys, parents and claim types |
| `identity.py`, `lifecycle.py` | Deterministic resource identity, effective version and cancellation rules |
| `registry.py`, `resources/cbb_registry.json` | Packaged CARIN BB profile, claim-type and code-system registry, validated and frozen at import |
| `convert.py` | Pure FHIR construction, provenance, conversion findings and target-profile coverage |
| `report.py` | Machine-readable findings and report data structures |
| `cli.py` | Connection management, validation, private NDJSON output, resource loading and active-state persistence |

## Data flow and invariants

1. Parse mapping and source configuration. Resolve mapped tables and columns,
   then normalize source values to contract types. Preflight and conversion
   consume the same normalized rows.
2. Associate claim children with the correct claim version, resolve coverage
   using plan and time information, and generate FHIR resources in fixed order.
   Surface missing or ambiguous facts through findings or standard absent-data
   representations. Preserve coding versions and source evidence.
3. Validate resource identity and JSON serialization through the operations
   surface before writing NDJSON. Report CARIN target coverage and gaps.
4. Optionally load the current delivery through `FHIRDataLoader`. Maintain
   cumulative version history, contributing delivery provenance and the
   latest-claim review table within the resource-load transaction.

The `resources` table stores the historical FHIR records. Claims consumers
requiring current claim state use `claims_active_state` and its resource ID.
The state is scoped by mapping, source system, claim kind and business key.
The next load rebuilds state from generated EOB provenance; status detects stale
state. Existing versions reject incomplete evidence-losing replacements.
The output publication uses private backups and a recovery lock for interrupted
filesystem publication. Independent eligibility input is supported, while
claim-only conversion still requires supplied eligibility to establish coverage.
Clinical measures require their authored resource types and evidence. Claims
resources preserve billing evidence for quality assessment and comparison.
- A provider NPI that is not ten digits is carried (conversion drops nothing) but reported under `NPI_INVALID_RULE`; `PERIOD_REVERSED_RULE` and `PERIOD_START_MISSING_RULE` are the other contract rules of this release (`fhir4ds/claims/contract.py`, `convert.py`).

## Dependencies

The conversion, lifecycle and report modules operate on Python data. Source
providers accept a DuckDB connection and use the SQL safety helpers in
`fhir4ds.sources.base`. The CLI owns the connection, file I/O and the optional
loader integration. YAML configuration uses the optional YAML dependency.

## Verification

The claims tests exercise normalized provider parity, conversion and lifecycle
rules, deterministic output, repeated deliveries, resource references and
execution of CQL and ViewDefinition queries over loaded claims. The Docker
Postgres test uses an isolated synthetic database. Full CARIN profile
validation requires an IG validator and is outside the package's validation gate.
- `fhir4ds claims` follows the one CLI exit table (`fhir4ds/cli/README.md`): invalid
  command-line or config input exits 2 (since 0.0.31; it exited 1), findings, stale
  state and an I/O failure exit 1.
- A failed publication is rolled back by the shared `rollback_publication`
  (`fhir4ds/enrichment/publish.py`): the previous output set is restored, and the
  backups and the pending marker are kept when a restore fails, so a new
  publication is refused until a person has looked.
- A `billablePeriod` whose end precedes its start is a HIGH finding under one rule
  id, `claims.period-reversed`; a quoted location that smuggles a path out of the
  output directory is refused.
