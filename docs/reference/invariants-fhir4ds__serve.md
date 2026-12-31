# Invariants and doctrine — fhir4ds/serve

Rules and verified doctrine for this area, moved verbatim from the repository root
`AGENTS.md` (2026-Q2 architecture audit and later notes). Each entry keeps its
original id so it can be cited (`S012`, `K018`). Not auto-loaded into any agent's context.

| id | title | status |
|---|---|---|---|
| S097 | Serve HTTP Surface Doctrine (v0.0.21 campaign, Domain 13, 2026-11-04) |  |

<a id="S097"></a>

## Serve HTTP Surface Doctrine (v0.0.21 campaign, Domain 13, 2026-11-04)

Known fragile areas — all FIXED in iterations 1-2, keep regression-tested:
- **Rehydration is per-part, never all-or-nothing** (V22-QA-001):
  `serve/rehydrate.py::_restore_rows` restores parts one at a time; a corrupt
  part loses only its own rows (logged + `rehydrate_skipped_parts` on
  `/health`; snapshot-level failure sets `rehydrate_error`). Never reintroduce
  a single multi-part `read_parquet([...])` — one bad part used to discard the
  whole dataset silently with `/health` green.
- **Per-part restore also dedups overlapping `_seq`** (V22-QA-002): the
  per-statement `NOT EXISTS` sees earlier parts' inserts. A version id is
  restored exactly once even if two parts carry it.
- **Query-string operation parameters face the same validation as body
  parameters** (V22-QA-006): unknown names are a 400 naming the supported set
  (`parameters.py::merge_query`), not silently ignored — a typo'd `?limitt=`
  must never silently change the result set.
- **Location headers are FHIR `/{type}/{id}/_history/{vid}`** (V22-QA-007)
  on create/update and in bundle `entry.response.location`.
- Streaming cap applies regardless of Content-Length (guard.py always installs
  `capped_receive`); `adopt_write_keys` validates labels/values like runtime
  adds (`__env__` label exempt).
- NOT A BUG registry: bundle `entry.response.status` = "201 Created" (FHIR:
  SHALL start with a 3-digit code, MAY carry the description); unknown
  resourceType answers 400-with-reason (server choice vs 404); re-POST of an
  existing id is 400 (documented; PUT is the update path).
- Verified clean: transaction rollback (real BEGIN/ROLLBACK), If-None-Exist
  0/1/many -> 201/200/412, If-Match stale -> 412, delete -> 410 with vread
  survival, 408 watchdog interrupt (0.5s cap, recursive CTE), 503 gate
  saturation, source path traversal rejection, tier matrix + uniform 401.

### `$bulk-publish` is SMART Scheduling Links, not Bulk Data `$export` (2026-12-07)

The `$bulk-publish` convention belongs to **HL7 SMART Scheduling Links 1.0.0**
(`https://build.fhir.org/ig/HL7/smart-scheduling-links/en/specification.html`).
Its manifest is `{transactionTime, request (URL **string**), output[], error[]}`
with one `output` entry **per resource type**, each URL serving only that type
(§sched-11); there is NO `requiresAccessToken` (that field is Bulk Data's). The
feed is public (§sched-9), `Accept`-independent (§sched-2 for the manifest,
§sched-3 for the files) and carries `Cache-Control: max-age` (§sched-5, clients
poll at most once a minute, §sched-6). Type files live at
`/bulk-publish/{Type}.ndjson` — no `$`: only the manifest is an operation.

The dataset is durability only: no manifest document is written into it, because
that copy cannot be a working feed (the demo repo is private → every `resolve`
URL answers 401, and a part is parquet). The live manifest is derived from the
parts on every request; the type file streams the store's local snapshot over a
DuckDB connection of its own (never the server lock) with a `LIMIT 0` bind before
the body, skipping tombstones and serving the latest version per id. A non-type
name is a 400, an absent type a 404, an unreadable part a 422. Implementation:
`fhir4ds/serve/bulk_publish.py` + `routes` in `writes.py`; clause-named tests in
`fhir4ds/serve/tests/test_bulk_publish_files.py`.


## v0.0.31 (Domain 13 QA)

- Version ids are ASCII digits; `str.isdigit()` alone is not a validation.
- `NaN`/`Infinity` in a request body is a 400 `structure`, never a stored or emitted token.
- DELETE of an already deleted resource is idempotent (204, no new version); a
  never-existing id is 404.
- Conditional update, one match, body id differs: 400.
- `Last-Modified` (from `meta.lastUpdated`) accompanies every resource response;
  `HEAD` mirrors `GET` on resources and `/health`.
- Rehydration restores one version id once per part, even when a part carries it twice.
- Still open (LOW, deferred): `transactionTime` is not stable across a restart until the
  first flush (no persisted commit time), and `_history` reports the creating interaction
  as `PUT` (the log does not record the method).

## v0.0.33 (Domain 13 QA)

- R4 `search.html` §3.1.1.2: comma list = OR, repeated parameter = AND; the ANDed
  comma list let `If-None-Exist` create duplicates although a match existed.
- R4 `http.html` §3.1.0.1.9: JSON-only negotiation, 406 otherwise; `_format` over `Accept`.
- R4 `http.html` §3.1.0.11.2: overlapping identities in a transaction fail (batch does not).
- RFC 8259 §7, RFC 9110 §11.6.1/§15.4.6, R4 `integer` lexical space, vread `Last-Modified`
  (§3.1.0.3), HEAD on the feed type file (§3.1.0.15).

