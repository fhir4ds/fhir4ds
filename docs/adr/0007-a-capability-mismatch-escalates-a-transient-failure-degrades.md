# 0007. A capability mismatch escalates; a transient endpoint failure degrades

**Status:** accepted (owner ruling AMUX-115, 2026-11-12; extracted from `fhir4ds/cql/AGENTS.md` on 2026-12-18)

## Context

`ValueSet/$expand?url=<canonical>` is the FHIR R4 standard call and works on full terminology servers, but one backend answered it with an HTTP 400 because it only resolves a POSTed body, an implicit `fhir_vs` URL or a filter. The client degraded that refusal to a warning and an empty expansion, which under-matched a ValueSet silently. A unit test that mocks the client and asserts the request shape can never see such a rejection.

## Decision

- A terminology backend that cannot serve the request at all must fail loudly to the measure author; only transient faults keep the graceful-degradation path.
- The error hierarchy is split in `fhir4ds/cql/terminology/errors.py` and code branches on TYPE, never on message text: `TerminologyCapabilityError` (HTTP 400/422, with the server's diagnostics and remedies) is re-raised by `DependencyResolver.resolve_valueset()`; `TerminologyEndpointError` (transient) keeps the warning plus `None` contract.

## Consequences

- When adding an adapter or endpoint operation, decide explicitly which class a refusal raises; a new "permanent gap" path that returns `[]` with a warning recreates the silent under-match.
- Keep a server-contract test (a mocked 400) next to `test_expand_invokes_get_with_canonical_url`.
- ADR 0006 stays valid for transient faults: the two adapters still differ there on purpose.

## Source (verbatim)

Source text of section `CL152` of the package `AGENTS.md`, kept exactly as written.

## Capability mismatches escalate; transient endpoint failures degrade (AMUX-115, 2026-11-12)

Owner ruling: a terminology backend that **cannot serve the request at all** must
fail loudly to the measure author; only **transient** faults may keep the
graceful-degradation path.

Implemented by splitting the error hierarchy in
`fhir4ds/cql/terminology/errors.py` and branching on TYPE, never on message text:

- `TerminologyCapabilityError` (subclass of `TerminologyEndpointError`) — the
  endpoint refused the *form* of the request. `HTTPTerminologyEndpoint.expand()`
  raises it for HTTP 400/422, with the server's OperationOutcome diagnostics,
  the reason (medterm4ds resolves only a POSTed body, a `fhir_vs` implicit URL,
  or a filter — no stored-ValueSet registry), and the remedies.
  `DependencyResolver.resolve_valueset()` RE-RAISES it.
- `TerminologyEndpointError` (base) — transient failure; the resolver keeps its
  INV-8 contract (WARNING + `None`).

Lesson that produced it: `ValueSet/$expand?url=<canonical>` is the FHIR R4
standard and works on full servers (verified against HL7 `tx.fhir.org`), so this
is a backend capability gap, not a client defect. The unit test
`test_expand_invokes_get_with_canonical_url` mocks the client and asserts we SEND
`url=`, so it can never detect server-side rejection — keep a server-contract
test (mocked 400) alongside it.

When adding a new adapter or endpoint operation, decide explicitly which class a
refusal raises; a new "permanent gap" path that returns `[]` + WARNING recreates
the silent-under-match bug this ruling exists to prevent.
