# devserver, mcp — release v0.0.33 record

## 2026-12-31 — evolution FIX, Remediation Engineer B (`fhir4ds/devserver/**`, `fhir4ds/mcp/**`)

No native half; `conformance/scripts/run_cql.py` not needed. Tests: `fhir4ds/devserver/tests/test_security_boundary.py` (22), `fhir4ds/mcp/tests/test_mcp_server.py` (+7, 3 rewritten to assert the envelope).

| id | root cause | fix |
|---|---|---|
| QA-D20-001 (HIGH) | `_serve_static` built `static_root / rel` where `rel` begins with `/` for `/cleanroom//<abs>`; pathlib discards the root for an absolute right operand | new `sandbox.resolve_inside` (strict resolve + `is_relative_to`) on every static candidate; 404 on escape |
| QA-D20-003 (MEDIUM) | baseline raw/delete trusted any file whose parent directory is named `expected` | `_baseline_dir()` (the directory the listing uses) is the containment root for both routes |
| QA-D20-004 (MEDIUM) | no `Host`/`Origin` check; the loopback bind was the whole trust boundary | `_reject_untrusted_request` at the top of `do_GET`/`do_POST`: loopback `Host` allow-list, same-`Host` `Origin`, 403 and no mutation |
| QA-D20-005 (MEDIUM) | valueset edit read and rewrote with plain `open()`; concurrent threads read truncated files and overwrote each other | read-modify-write under `sandbox.file_lock(path)`, written by `sandbox.atomic_write_text` (temp file + `os.replace`); reads share the lock |
| QA-D20-015 (LOW) | discovery followed symlinks anywhere | `discovery._contained` skips a symlink resolving outside the scanned directory; routes re-check through `_workspace_member` |
| QA-D20-002 (HIGH, mcp) | `measure_from_definitions_tool` passed `mapping` positionally to a keyword-only parameter | `mapping=mapping`; `test_every_registered_tool_is_callable` calls every registered tool through `_tool_manager.call_tool` |
| QA-D20-013 (LOW, mcp) | FastMCP argument models ignore extra keys; `libs[-1]` on an empty list; an all-null `DatasetSpec` loaded nothing; explain with nothing loaded | `_forbid_unknown_keys` (`extra="forbid"`, `additionalProperties: false` in every schema); typed `input_error` for empty `libraries[]`, empty dataset spec, explain with no dataset |
| QA-D20-014 (LOW, mcp) | FastMCP converts a raised exception to text, dropping `payload` | tools register through `_tool(mcp)`, which returns `{schema: 1, ok: false, diagnostics: [payload]}` |

Decision for QA-D20-015: the devserver contract states only "dependency dirs are read-only" and never documents symlink following; `/api/fs/list` already refused symlinked directories, so refusing outside-root targets (over following them) makes the route families agree.
