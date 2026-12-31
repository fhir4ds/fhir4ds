# cql — release v0.0.33 record

## 2026-12-31 — evolution FIX, Remediation Engineer C (terminology; Domain 12)

All in `fhir4ds/cql/terminology/`, no native half. Tests: `fhir4ds/cql/tests/unit/terminology/test_qa_v0033_d12_parity.py` (recorded medterm4ds 0.0.18 payloads, no database, no server).

| id | root cause | fix |
|---|---|---|
| QA-D12-001 (HIGH) | `InProcessTerminologyEndpoint._expand_locked` never read the `$expand` payload's `total` / `valueset-toocostly` marker; only the intensional sibling did, so a depth-limited answer read as the whole ValueSet | `expansion_truncation(payload)` → `_note_truncated` on `expand` (same flag, counter and INCOMPLETE warning as HTTP) |
| QA-D12-004 | `endpoint.expansion_truncation` read only a top-level `valueString`; medterm4ds writes `valueBoolean` + a nested `extension[url=reason].valueString`; no text gave "too costly: too costly" | nested reason text is read; no text gives "too costly" |
| QA-D12-005 | `_expand_locked` did not reset `last_expansion_truncated` | reset on entry (as HTTP and the intensional sibling) |
| QA-D12-003 | HTTP `search_batch` (2+ queries) caught every exception from a future | `TerminologyCapabilityError` re-raised (ADR 0007) |
| QA-D12-007 | httpx's `UnicodeEncodeError` for a lone surrogate escaped raw and counted toward the breaker | raised as `TerminologyCapabilityError … from exc`, no count (the in-process behaviour) |
| QA-D12-006 | each adapter had its own item rule and claimed parity with the other | one rule, `endpoint.coderef_from_item`, plus `system_mappings.normalize_system_url`, used by both transports |
| QA-D12-002 (test) | the ML guard asserted the module's absence from the session, but the plugin collects `MLItem` proxies into it | `isolation_verdict`: proxies only, child verdicts for what this process ran, `torch` absent; negative inner-project test proves it fires under `--ml-in-process` |

Spec: FHIR R4 `valueset-operation-expand.html` ("Limited Expansion"), `extension-valueset-toocostly.html`, `extensibility.html` (nested extensions); FHIR R4 `ValueSet.expansion.contains.code` / `CodeSystem.code` 1..1 `code`; ADR 0007; `errors.py` ("do NOT catch this one into a WARNING + empty result").
