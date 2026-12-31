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
