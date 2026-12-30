# 0006. Terminology adapter failure models stay different on purpose

**Status:** accepted (historical decision, extracted from `fhir4ds/cql/AGENTS.md` on 2026-12-18; pinned by tests)

## Context

ValueSet expansion reaches the translator through two terminology adapters: an in-process one backed by the optional medterm4ds engine, and an HTTP one backed by a remote terminology server. A review iteration (Iteration 22 / Domain 9, SKEPTIC) asked whether their error handling should be made uniform.

## Decision

- The two adapters fail differently and must not be "aligned". `InProcessTerminologyEndpoint.expand()` degrades to `[]` (warning, circuit breaker), because an absent local engine means "no terminology data here". `HTTPTerminologyEndpoint.expand()` re-raises, because a remote service that fails is an outage the caller must see.
- `DependencyResolver.resolve_valueset` is the only place that degrades (warning plus `None`).

## Consequences

- Do not add degradation to the HTTP adapter and do not make the in-process adapter raise; the pinned tests `test_expand_degrades_to_empty_on_helper_error` and `test_in_process_circuit_breaker_trips_and_short_circuits` fail first.
- A later owner ruling (AMUX-115, ADR 0007) refined this: a backend that cannot serve the request at all escalates through `TerminologyCapabilityError`; only transient faults degrade.
- The section also records a release-time check, not a code defect: re-verify the medterm4ds symbol surface when a newly pinned release is published.

## Source (verbatim)

Source text of section `CL149` of the package `AGENTS.md`, kept exactly as written.

## Iteration 22 / Domain 12 SKEPTIC — adapter failure models are intentionally different

PINNED, do not "align" these two:
- `InProcessTerminologyEndpoint.expand()` degrades to `[]` on helper failure or
  an unsupported URL, logs a WARNING and increments the circuit breaker. The
  local medterm4ds engine is an OPTIONAL feature: absent engine / unsupported
  URL means "no terminology data here", not an outage.
  Pinned by `test_expand_degrades_to_empty_on_helper_error` and
  `test_in_process_circuit_breaker_trips_and_short_circuits`.
- `HTTPTerminologyEndpoint.expand()` re-raises after counting the failure — a
  remote service that fails IS an outage and callers must see it.
Both feed `DependencyResolver.resolve_valueset`, which wraps the call in
`try/except → WARNING + None` and is the only place that must degrade.

Adapter symbol surface verified against the INSTALLED medterm4ds (0.0.10):
`LocalDuckDBEngine`, `connect`, `Terminology`,
`apps.fhir_api.expand_url_pattern`, `apps.fhir_api.expand_intensional_value_set`,
`services.discovery.search_names` all present. The pyproject pin
(`>=0.0.12,<0.0.13`) does NOT match the installed 0.0.10 — that is the
user-directed ahead-of-index pin; re-verify symbol presence when 0.0.12 is
published (release-time check, not a code defect).
