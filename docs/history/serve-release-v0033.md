# serve — release v0.0.33 FIX round (`viewdef_serve`, 2026-12-31)

QA Domain 13 findings, all RESOLVED in `fhir4ds/serve/`:

| id | fix | tests |
|---|---|---|
| QA-D13-001 | `search.py`: `identifier_groups` — repeated parameter AND, comma list OR | `test_qa_v0033_d13.py::TestQAD13001…` |
| QA-D13-002 | `writes.py::representation_media_type` + read/search/history/vread routes | `TestQAD13002…` |
| QA-D13-003 | `ResourceWriter.apply_bundle` claims identities per entry (transaction only) | `TestQAD1303…` |
| QA-D13-004 | explicit HEAD route on `/bulk-publish/{Type}.ndjson` | `TestQAD1304…` |
| QA-D13-005 | `app.py` 405 handler keeps `exc.headers` (`Allow`) | `TestQAD1305…` |
| QA-D13-006 | vread sends `Last-Modified` | `TestQAD1306…` |
| QA-D13-007 | `resources.py` FHIR `integer` regex for `_count`/`_offset` | `TestQAD1307…` |
| QA-D13-008 | `parameters.py` duplicate-key hook + raw-body check in `guard.py` | `TestQAD1308…` |
| QA-D13-009 | `guard.py::_deny` adds `WWW-Authenticate` on 401 | `TestQAD1309…` |

New file: 68 of 107 tests failed on the baseline tree, 107 pass after. Operation routes
(`$run`, `$sqlquery-run`, `$summary`) keep their own `_format` handling unchanged.

## Round 3 (code review 2C, 2027-01-01)

| id | root cause | fix |
|---|---|---|
| REV2C-003 (MEDIUM) | the duplicate-key guard decoded `utf-8-sig` only, and `decode_json_body`'s hooks were dead: FastAPI's `Body(default=None)` had already decoded the body last-wins (`json.loads(bytes)` accepts UTF-16/32) | `parameters.parse_json_body` is the ONE parse: `json.detect_encoding` on the raw bytes (RFC 8259 §8.1), `parse_constant` (§6) and `object_pairs_hook` (§7) → 400 `structure`. `GuardMiddleware` runs it and publishes the document under `scope["state"][JSON_BODY_SCOPE_KEY]`; every body route takes `Depends(parsed_json_body)`; `duplicate_json_key` (the second parse) is removed. Side effect: the OpenAPI document no longer lists an untyped `requestBody` for those routes |
| REV2C-012 (LOW) | `state["json"] += chunk` (quadratic) and a second full parse | chunks collected in a list, joined once; the guard's parse is the only one and its result is what the route consumes |
| REV2C-013 (LOW) | `float("nan")`/`inf` poisoned the `Accept` comparison | a `q` outside `[0, 1]` weighs 0 (RFC 9110 §12.4.2 qvalue grammar) |

Tests: `fhir4ds/serve/tests/test_rev2c_r3_serve.py` (36: UTF-16LE/BE, UTF-32LE/BE with and without BOM, invalid UTF-8, chunked guard, qvalue grammar).
