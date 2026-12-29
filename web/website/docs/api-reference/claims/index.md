---
id: claims-api
title: claims
sidebar_label: claims
description: "API reference for fhir4ds.claims: a declarative mapping from tabular claims feeds to CARIN Blue Button FHIR R4 resources, with a versioned claim lifecycle and typed errors."
---

# `fhir4ds.claims`

`fhir4ds.claims` converts a tabular claims feed (CSV, Parquet, DuckDB or
Postgres tables, or any `TableProvider`) into FHIR R4 `ExplanationOfBenefit`
plus `Patient`, `Coverage`, `Organization` and `Practitioner`, targeting the
CARIN Blue Button profiles, through a declarative JSON or YAML mapping. The
conversion is deterministic: two runs on the same input write byte-identical
NDJSON. The how-to is the [Claims-to-FHIR ingestion guide](/docs/user-guide/sources/claims-ingestion/).

## 1. At a Glance

```python
from fhir4ds.claims import (
    load_mapping_file, mapping_from_dict,   # -> MappingConfig (validated)
    provider_from_spec,                      # the mapping's source block -> TableProvider
    fetch_tables, normalize_rows,            # provider + mapping -> contract rows
    convert_tables,                          # contract rows -> ConversionResult
    active_state,                            # the active version of a claim
    CONTRACT_TABLES,                         # the input contract, by table name
)
```

## 2. Functions

| Function | Returns | Purpose |
|----------|---------|---------|
| `load_mapping_file(path)` | `MappingConfig` | Load a JSON or YAML mapping (YAML needs `pyyaml`). |
| `mapping_from_dict(data)` | `MappingConfig` | Validate a decoded mapping object. |
| `provider_from_spec(spec)` | `TableProvider` | Build a provider from the mapping's `source` block. |
| `fetch_tables(con, provider, mapping)` | `dict[str, list[dict]]` | Fetch and normalise every mapped table the provider supplies. |
| `normalize_rows(table, raw_rows, mapping)` | `list[dict]` | Apply the bindings: source columns or literals to contract field names. |
| `convert_tables(rows_by_table, mapping, lifecycle_rules=None)` | `ConversionResult` | Convert contract rows into deterministic FHIR R4 resources, in a fixed order, with findings and coverage. |
| `active_state(versions)` | `ClaimVersion \| None` | The active version of a claim: the highest-numbered delivered version. A non-numeric version raises `LifecycleError`. |
| `resource_id(mapping_id, source_system, kind, business_key, version_discriminator='', *, namespace='')` | `str` | The stable digest identity of one generated resource. |
| `get_table(name)` | `ContractTable` | The contract table named `name`; an unknown name raises `ValueError` naming the valid ones. |

## 3. Data classes

`MappingConfig` (`mapping_id`, `mapping_version`, `source_system`,
`contract_version`, `delivery_id`, `tables: {table: {field: Binding}}`,
`source`, `code_systems`, `claim_type_codings`, `claim_type_bindings`,
`lifecycle_rules`); `Binding` (a contract field bound to a source column or a
literal); `LifecycleRules` (which normalised fields carry the version,
adjustment, final-action and cancel signals); `ConversionResult`
(`resources`, `active_state`, `findings`, `coverage`); `ConversionReport`;
`PreflightReport`; `Finding(rule, feed, resource_ref, path, severity,
evidence, suggested_verification)`; `ClaimVersion`; `CONTRACT_TABLES` is the
frozen input contract (`ContractTable(name, key, fields)`) the mapping binds
to, versioned by `CONTRACT_VERSION`.

Providers: `FileProvider(kind, table_map)` for CSV or Parquet files,
`DuckDBProvider(table_map)` for tables or views of the current or an attached
database, `PostgresProvider(connection_string, table_map, schema='public')`
through DuckDB's postgres extension. A provider is anything that implements the
`TableProvider` protocol.

## 4. Errors

| Error | Raised when |
|-------|-------------|
| `MappingError` | The mapping configuration is invalid. |
| `ProviderError` | An input provider is misconfigured or conflicting. |
| `LifecycleError` | The claim lifecycle signals are inconsistent (for example a non-numeric version). |

## 5. Command line

`fhir4ds claims preflight | convert | status`. Invalid command-line or config
input exits `2`; findings, stale state and an I/O failure exit `1`.
