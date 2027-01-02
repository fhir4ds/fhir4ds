---
id: terminology-service
title: Terminology Service
sidebar_label: Terminology Service
description: "The terminology-service seam between FHIR4DS and any FHIR R4 terminology provider: value sets, coding matches, search and extraction."
---

# Terminology Service

The terminology service abstraction (`fhir4ds.cql.terminology`) is the seam between fhir4ds and any FHIR R4 terminology provider. By default it ships **disabled** — `import fhir4ds` pulls no terminology dependencies. Opt in via an install extra and an environment variable, and the CQL translator, the auto-coder, and the closure-table builder all start resolving ValueSets and subsumption relationships against your chosen terminology server.

The reference backend is [medterm4ds](https://terminology.fhir4ds.com) — a UMLS-backed FHIR R4 terminology server with `$expand`, `$lookup`, `$validate-code`, `$translate`, `$subsumes`, `$closure`, plus a custom `$search` operation for lexical/hybrid/semantic concept discovery.

## 1. Install

```bash
pip install 'fhir4ds-v2[terminology]'
```

The extra pulls `httpx>=0.24` and a bounded `medterm4ds` release (`>=0.0.18,<0.0.19` at the time of writing — see `pyproject.toml` for the current bound; each minor is validated with the integration before the bound moves). fhir4ds itself never imports either at module load — both are imported lazily inside the factory when you opt into a non-disabled mode.

## 2. Configuration

The factory `fhir4ds.cql.terminology.factory.get_terminology_endpoint(config=None)` reads from explicit config or environment variables:

| Env var | Purpose | Default |
|---|---|---|
| `FHIR4DS_TERMINOLOGY_MODE` | `disabled` \| `http` \| `in_process` | `disabled` |
| `FHIR4DS_TERMINOLOGY_URL` | FHIR root URL for HTTP mode (e.g. `http://127.0.0.1:8001/fhir`) | — |
| `FHIR4DS_TERMINOLOGY_TIMEOUT` | HTTP timeout in seconds | `5.0` |
| `FHIR4DS_TERMINOLOGY_DB` | Path to medterm4ds DuckDB file (in_process mode) | medterm4ds default |
| `FHIR4DS_TERMINOLOGY_SEARCH_INDEX_DIR` | Prebuilt search-index directory (in_process mode) | — |
| `FHIR4DS_TERMINOLOGY_PROBE` | `true` to log a startup health probe | `false` |

Env vars are read **lazily inside the factory body**, not at module import. Passing an explicit `TerminologyConfig` overrides env vars.

```python
from fhir4ds.cql.terminology import (
    TerminologyConfig,
    get_terminology_endpoint,
)

# Via explicit config
endpoint = get_terminology_endpoint(
    TerminologyConfig(
        mode="http",
        url="http://127.0.0.1:8001/fhir",
        timeout_seconds=10.0,
    )
)

# Or via env vars: FHIR4DS_TERMINOLOGY_MODE=http FHIR4DS_TERMINOLOGY_URL=...
endpoint = get_terminology_endpoint()
```

## 3. HTTP mode

HTTP mode is the right choice when you already run a terminology server (medterm4ds sidecar, HL7 FHIR server, Aperture, etc.). The adapter speaks standard FHIR R4 operations: `$expand`, `$expand` with `valueSet` body (intensional), `$lookup`, `$subsumes`, `$closure`, plus medterm4ds's custom `$search`.

```python
from fhir4ds.cql.terminology import TerminologyConfig, get_terminology_endpoint

endpoint = get_terminology_endpoint(
    TerminologyConfig(
        mode="http",
        url="http://127.0.0.1:8001/fhir",
    )
)

# Expand a ValueSet by canonical URL (with fhir_vs shorthand)
refs = endpoint.expand("http://snomed.info/sct?fhir_vs=isa/73211009")
# → [CodeRef(system="http://snomed.info/sct", code="73211009", display="Diabetes mellitus (disorder)"), ...]
```

## 4. In-process mode

In-process mode embeds medterm4ds directly — no HTTP hop. The factory calls `medterm4ds.connect(db_path=...)` to build a `Terminology` facade whose `.engine` is a `DiscoveryEngine` we can drive.

```python
from fhir4ds.cql.terminology import TerminologyConfig, get_terminology_endpoint

endpoint = get_terminology_endpoint(
    TerminologyConfig(
        mode="in_process",
        medterm4ds_db_path="/path/to/lookup.duckdb",
    )
)

# Same surface as HTTP mode
refs = endpoint.expand("http://snomed.info/sct?fhir_vs=isa/73211009")
results = endpoint.search_text("diabetes", category="condition", mode="hybrid")
```

**Note:** in-process `expand_intensional` is supported from medterm4ds 0.0.6 onward (verified against 0.0.12/0.0.13: a SNOMED `is-a` filter expansion returns the full concept list). On medterm4ds releases older than that there was no programmatic entry point; the in-process adapter degraded to a WARNING and `[]`. If you see empty intensional expansions in-process, upgrade medterm4ds to the version bound declared by the `terminology` extra.

## 5. Endpoint surface

All three modes (`disabled` returns `None`) expose the same protocol (`fhir4ds.cql.terminology.endpoint.TerminologyEndpoint`):

| Method | Returns | Description |
|---|---|---|
| `expand(valueset_url)` | `list[CodeRef]` | Expand a ValueSet canonical URL (passes SNOMED `fhir_vs` implicit URLs through verbatim). |
| `expand_intensional(value_set)` | `list[CodeRef]` | Expand an intensional ValueSet (compose-walk). Supported in both HTTP and in-process modes (`medterm4ds >= 0.0.6`). |
| `search_text(query, category, *, mode)` | `list[SearchResult]` | Lexical/semantic/hybrid search over concept names. |
| `search_batch(queries, *, mode)` | `list[list[SearchResult]]` | Batched `search_text`. |
| `is_healthy()` | `bool` | Probe the underlying engine / server without raising. Never raises. |

### Backend capability note: expanding by canonical URL

`expand()` issues the FHIR R4 standard request
`GET ValueSet/$expand?url=<canonical>`. That works on a full terminology server —
verified against HL7's `tx.fhir.org` — but **medterm4ds does not implement
stored-ValueSet lookup by canonical URL**. It resolves three forms only:

- a POSTed ValueSet **body** — use `expand_intensional()`
- a SNOMED **`fhir_vs`** implicit ValueSet URL, passed through verbatim in either
  form (`http://snomed.info/sct/404684003?fhir_vs=isa` or the FHIR R4 canonical
  `http://snomed.info/sct?fhir_vs=isa/404684003`)
- a text **`filter`**

So asking a medterm4ds backend to expand a stored canonical URL is refused —
HTTP 400 over the HTTP adapter, or a `ValueError` from medterm4ds over the
in-process adapter. Both surfaces map that refusal to one
`TerminologyCapabilityError` naming the URL kind: for an implicit `fhir_vs`
URL it says the backend refused that URL (check the code system, concept code
and qualifier); for a stored canonical URL it says the backend has no registry
of stored ValueSets. Since 0.0.24 that error is surfaced and **it is not
swallowed**:

- When `DependencyResolver.resolve_valueset()` has an intensional ValueSet
  definition available — either an unexpanded local ValueSet JSON file carrying
  `compose` rules or an explicit `value_set={...}` body passed by the caller —
  a `TerminologyCapabilityError` on `expand(url)` automatically falls back to
  `expand_intensional(body)`.
- When no ValueSet body is available (or the backend refuses both forms),
  `DependencyResolver.resolve_valueset()` escalates `TerminologyCapabilityError`
  so the failure reaches whoever is running the measure. Load the ValueSet
  locally, pass/POST its definition via `expand_intensional()`, or point the
  endpoint at a full terminology server.

Transient faults — timeouts, 5xx, connection errors — keep the older
graceful-degradation contract (INV-8): one WARNING, then no codes. The split is
by exception type: `TerminologyCapabilityError` (a subclass of
`TerminologyEndpointError`) for "this backend cannot do this", the base class for
"it failed this time". The reasoning is that a retry fixes a transient fault,
while a capability mismatch silently turns a misconfiguration into criteria that
quietly under-match.

## 6. Circuit breaker

Both adapters ship with a per-instance circuit breaker. After `breaker_threshold` consecutive failures (default 5), subsequent calls short-circuit to `[]` for `breaker_cooldown_seconds` (default 60.0). A successful call resets the counter. The breaker is not thread-safe — if you share an endpoint across threads, wrap it in an external lock.

```python
from fhir4ds.cql.terminology.in_process_adapter import InProcessTerminologyEndpoint

endpoint = InProcessTerminologyEndpoint(
    breaker_threshold=10,
    breaker_cooldown_seconds=120.0,
)
```

The "not supported" path on `expand_intensional` (in-process mode, medterm4ds older than 0.0.6) intentionally **does not** trip the breaker — it's a permanent capability gap rather than a transient failure, and tripping would collateral-damage `expand` and `search_text`.

## 7. System URL normalization

medterm4ds returns source mnemonics from UMLS (`SNOMEDCT_US`, `RXNORM`, `LNC`, `ICD10CM`, `CPT`). fhir4ds expands these to their FHIR canonical URLs before returning `CodeRef`s, so downstream joins against `valueset_codes` rows that use `http://snomed.info/sct` succeed:

| UMLS mnemonic | FHIR canonical URL |
|---|---|
| `SNOMEDCT_US` | `http://snomed.info/sct` |
| `RXNORM` | `http://www.nlm.nih.gov/research/umls/rxnorm` |
| `LNC` | `http://loinc.org` |
| `ICD10CM` | `http://hl7.org/fhir/sid/icd-10-cm` |
| `CPT` | `http://www.ama-assn.org/go/cpt` |

The map lives in `fhir4ds.cql.terminology.system_mappings.SOURCE_MNEMONIC_TO_URL`. A second pass through `SystemResolver.normalize` reduces OID and SNOMED module URL variants (`http://snomed.info/sct/731000124108`) to their canonical base.

## 8. Wiring it into the loader and the translator

Once you have an endpoint, hand it to the evaluator (or the translator); the
loader takes data only:

```python
import fhir4ds
from fhir4ds.cql import FHIRDataLoader
from fhir4ds.cql.terminology import TerminologyConfig, get_terminology_endpoint

con = fhir4ds.create_connection()
endpoint = get_terminology_endpoint(TerminologyConfig(mode="http", url="http://127.0.0.1:8001/fhir"))

FHIRDataLoader(con).load_ndjson("conditions.ndjson")

# CQL retrieves against [ValueSet: <canonical>] now resolve via the endpoint.
result = fhir4ds.evaluate_measure(
    library_path="measure.cql", conn=con, terminology_endpoint=endpoint
)

# A ValueSet expansion the server cut short is reported, never silent:
# endpoint.last_expansion_truncated holds the reason, and is None when the
# last expansion was complete. Both adapters answer the same way.
```

For auto-coding of text-only `CodeableConcept`s, see [Auto-Coding](./autocoding.md). For clinical-notes NER (deriving Conditions from free text), see [Notes Pipeline](./notes-pipeline.md).
