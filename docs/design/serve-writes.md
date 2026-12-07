# serve layer — FHIR-native writes and the publish store (phase 3)

Status: phase 3, branch `feat/serve-layer`. Read/execute (phase 1), the container
and `$cql` (phase 2) are unchanged except where this document says so.

## Why

A read-only projection cannot answer "what did I POST?" A FHIR API needs
versions, history and conditional writes, and the demo needs a feed that keeps
working when the server does not. Phase 3 adds both halves: a versioned write
surface over DuckDB, and an append-only parquet dataset on the Hub
(`fhir4ds/bulk-publish-demo-data`) that is the durable copy.

## Storage model — one place, three consumers

```
resources_base     append-only: id, resourceType, resource, patient_ref,
                                _seq, _deleted, _ingested_at
resources (view)   row_number() OVER (PARTITION BY resourceType, id
                                      ORDER BY _seq DESC) = 1 AND NOT _deleted
```

`fhir4ds/serve/versioning.py` owns this and nothing else does. Reads
(`GET /{type}/{id}`), the SQL-on-FHIR path (`$sqlquery-run`, ViewDefinition
generation, the fhirpath UDFs) and writes all go through the `resources`
relation, so a write is visible to a query the moment it lands — while the row
is still pending publication. `_history` and vread read the base without the
dedupe.

A phase-1/2 plain `resources` **table** is migrated on first boot: its rows are
appended with fresh `_seq` values in `(resourceType, id)` order, the table is
dropped, and the view takes the name. That is why `--resources` imports and old
databases keep working.

## `_seq` — the version id

One monotonic integer owned by the writer, persisted in the dataset's
`meta/state.json` and committed with every flush. On boot the writer resumes at
`max(local log max(_seq), published seq)` — a fresh in-memory database against
an existing dataset continues from the dataset, and a surviving database
continues from its own rows. Values are never derived from timestamps and never
reused: a row buffered but never committed leaves a gap (tested).

`meta.versionId` is that number; the ETag is `W/"<seq>"` and `If-Match` accepts
`W/"<seq>"`, `"<seq>"` or `*`.

## Dataset layout (append-only)

```
README.md
resources/dt=YYYY-MM-DD/part-<seq>.parquet     id, resourceType, resource,
                                               patient_ref, _seq, _deleted,
                                               _ingested_at
viewdefinitions/*.json   sqlqueries/*.json
meta/state.json                                {seq, revision}
```

There is **no manifest file**. The dataset is durability: parts, the README that
describes them, and the writer state. The Bulk Data surface is an operation that
generates files from the live table (see "Bulk Data export" below), so a copy of
a manifest inside the tree would be a second, diverging answer to the same
question.

Parts are written once, never rewritten. The store abstraction
(`PublishStore`, `LocalDirStore`, `HfDatasetStore`) lives in `store.py` /
`hf_store.py`; the tree mechanics (part naming, state, dirty tracking) are
shared in `TreeStore` so the local and Hub stores cannot drift.

## Write surface

| Method | Path | Semantics |
| --- | --- | --- |
| POST | `/{type}` | create; server assigns `id` when absent; `201` + `Location` + `ETag`; duplicate id → `400 duplicate` |
| PUT | `/{type}/{id}` | create-or-update; `201` create / `200` update; `If-Match` mismatch → `412` |
| DELETE | `/{type}/{id}` | tombstone; `204`; unknown or already-deleted → `404` |
| GET | `/{type}/{id}` | current version + `ETag`; tombstoned → `410`; unknown → `404` |
| GET | `/{type}/{id}/_history` | `Bundle(type=history)`, newest first |
| GET | `/{type}/{id}/_history/{vid}` | vread |
| POST | `/Bundle` | `transaction`/`batch`, entries in order, one flush |
| POST | `/admin/flush` | commit now → `{revision, committed, pending, last_error}` |
| GET\|POST | `/$export` | Bulk Data kick-off → `202` + `Content-Location` |
| GET\|DELETE | `/$export-status/{id}` | `202` + `X-Progress`, then `200` + manifest; `DELETE` cancels |
| GET | `/export/{id}/{type}.ndjson` | one output file: `application/fhir+ndjson`, one resource per line, no key |

Writes accept `application/fhir+json` or `application/json`; anything else is
`415`. Every error is an `OperationOutcome`.

Generic routes are registered **after** the phase-1/2 routers, so
`/Library/{id}`, `/ViewDefinition/{id}` and their operations keep winning.

A transaction is all-or-nothing: the entries run inside one DuckDB transaction,
a failing entry rolls everything back, and no publish rows reach the flush loop.
`batch` behaves the same way (partial batches are defensible in FHIR, but not
alongside a single flush boundary).

## Bulk Data export (`$export`)

The export is the Bulk Data Access IG (v3.0.0) operation, not a bespoke feed
(https://hl7.org/fhir/uv/bulkdata/export.html):

```
GET|POST  [$base]/$export                 -> 202 + Content-Location (+ X-Progress)
GET       [$base]/$export-status/{id}     -> 202 + X-Progress while running
                                           -> 200 + manifest + Expires when done
DELETE    [$base]/$export-status/{id}     -> 202, job cancelled; later polls 404
GET       [$base]/export/{id}/{type}.ndjson
```

What matters, and why each choice is the spec's:

* **It reads the live `resources` relation, not the published parts.** The IG
  requires "only the most recent version of any exported resources"; that is
  exactly the latest-wins view, and it also means a write is exportable before
  its flush, and the export can never disagree with `GET /{type}/{id}`.
* **One file per resource type.** export.html, Output File Organization: "each
  output file SHALL contain resources of only one type" when `organizeOutputBy`
  is absent. Files are spooled to a private directory by a worker thread, so
  neither the job nor a download holds the dataset in memory, and the type name —
  never a path — selects a file.
* **`requiresAccessToken: false`, and it means something.** This server has no
  OAuth surface, so the output URLs are capability URLs: an unguessable job id
  plus `Expires` (`export_ttl_seconds`). The unit test that pins this is an
  end-to-end fetch by a client that sends no key.
* **The manifest is the IG's, field for field:** `transactionTime`,
  `request` (the original kick-off URL), `requiresAccessToken`, `output`
  (`type`/`url`/optional `count`), `error` (always `[]` today). No manifest is
  returned by the kick-off; it belongs to the status response.
* **The paths are not `$`-shaped.** `$export` and `$export-status` are
  operations; `/export/{id}/{type}.ndjson` is a plain download. The route this
  replaces — `GET /$bulk-publish` + `GET /$bulk-publish-output/<part>` — put a
  `$` on a plain GET, was in no IG, and is gone.
* **Unsupported parameters are refused, not ignored.** `_elements`, `_typeFilter`,
  `includeAssociatedData`, `organizeOutputBy`, `allowPartialManifests`, `_until`
  and `patient` answer `400 not-supported` naming the parameter, which is what
  export.html asks for: an unfiltered export that looks filtered is the worst
  answer a clinical API can give. Supported: `_type`, `_outputFormat`
  (`application/fhir+ndjson` and its two abbreviations), `_since`.
* **`_since` compares `Resource.meta.lastUpdated`.** A resource with no
  `lastUpdated` (a fixture loaded straight into the table) reads as the epoch and
  is always included — export.html explicitly allows that ("the server MAY include
  these resources in a response irrespective of the `_since` value").

## Search and conditional writes


`search.py` is a deliberately small subset, and it is **strict**: `_id`,
`identifier` (`system|value`, `|value`, `value`), `_count`, `_offset`. Any other
parameter is a `400 not-supported` naming what is supported. Silently ignoring a
filter would answer a different question than the client asked — the one failure
mode a clinical API must not have. Adding a parameter means extending
`parse_search` **and** `condition_sql`, with tests.

`identifier` matches entries of the resource's `identifier` array via
`json_each` (repeated parameters are ANDed, per FHIR). On top of that matcher:

* **conditional create** — `POST /{type}` with `If-None-Exist: <filter>`:
  zero matches create (`201`), one returns the existing resource (`200`, no new
  version), many are `412`.
* **conditional update** — `PUT /{type}?<filter>`: zero matches create (`201`),
  one updates that id (`200`), many are `412`. A call with no filter at all is
  `400 required`.
* **`GET /{type}`** — `searchset` Bundle with `total` over all matches and a
  page of `_count` (default 100, capped by `ServeConfig.max_rows`).

Generic writes refuse the types the definition registry owns (`Library`,
`ViewDefinition`) with `400 not-supported`: they would bypass the registry's
canonical/`url` handling, so the registry routes stay the only way in.

## Commit discipline

Writes never wait for the Hub. The row lands in the log (reads see it) and its
publish row is buffered; a background thread flushes every `flush_interval_seconds`
(30 s) or as soon as `flush_batch_size` (50) rows wait, and `POST /admin/flush`
forces one synchronously. One `create_commit` per flush; a `409` parent conflict
re-reads the branch head and retries **once**; any remaining failure keeps the
buffer (rows keep their `_seq`) and records `last_error`, retried on the next
tick. `GET /health` reports `pending`, `last_commit`, `last_commit_at`,
`last_error` and keeps `status: "ok"` at the top level. Single writer only.

## Decisions taken (brief silent or self-contradictory)

1. **Write status codes are the FHIR ones** (`201`/`200`/`204`), not `202`
   `{accepted, pending}`. The brief's "COMMIT DISCIPLINE" section and its "FHIR
   SURFACE" table contradict each other; clients (`cqframework/cql-tests-runner`,
   generic FHIR clients) branch on 201/ETag, so the FHIR codes win and the
   buffer state is surfaced out of band: `X-Pending-Commits` on every write,
   `pending` in `/health`, `committed` from `/admin/flush`.
2. **Deleted reads are `410 Gone`** (not 404) — the tombstone is evidence the
   resource existed; documented here as the choice the brief left open.
3. **Bulk Data export replaced the `$bulk-publish` feed.** There is one
   representation of an export (the IG's) and one way to get it (the operation).
   The feed answered a different question — "what did the last flush write" —
   with a Bulk-Data-shaped body, a `$` on a non-operation path, and two URL
   variants that had to be kept different on purpose. All of it is deleted;
   `GET /$bulk-publish` is now a 404 like any other operation this server does
   not implement.
4. **The manifest lives in the status response, never in the dataset.** It is
   generated per export from the live table, so it cannot drift from the data.
   The dataset keeps parts, `README.md`, the served definitions and
   `meta/state.json` — durability, not an API.
5. **`POST` with an existing id is a `400 duplicate`**, not an implicit update:
   silent upsert would hide a client that meant `PUT`.
6. **No cross-process locking**, by design and stated in the README: one writer,
   one DuckDB connection, one flush thread.
7. **Unknown search *filter* parameters are a 400**, not ignored. The FHIR
   spec lets a server ignore unknown parameters; doing so would return
   unfiltered data that looks filtered. The universal protocol parameter
   `_format` is the deliberate exception: it shapes the representation, not the
   result set (this surface speaks fhir+json regardless), and every generic
   client sends it — so it is accepted and ignored
   (`search.NON_FILTER_PARAMETERS`).
8. **`output[].type` is the FHIR resource type, one entry per type.** The old
   per-part feed could only say `"resources"` because a date-partitioned part
   spans types; the export writes per-type files, so the type is the type.

## Review fixes (post-addendum self-review)

A self-review after the addendum found four real defects and three gaps; all
seven are fixed, each with a regression test that failed first:

1. **Bundle `entry.request.ifMatch` now takes the FHIR string form** and a
   non-string is a loud 400. It previously accepted only a list — the
   precondition inside transactions was silently ignored (the first version's
   own test had encoded the wrong shape).
2. **Conditional create/update decide and act in ONE locked section.** With
   `match_count` / `first_match` / the write in separate acquisitions, two
   concurrent identical conditional creates could both pass the "zero matches"
   check; the test now fires four and asserts exactly one resource.
3. **`DELETE` requires no Content-Type** — it carries no body; a plain
   `curl -X DELETE` was a 415.
4. **`_format` is accepted on search** (see decision 7).
5. **A flush that fails *after* the local commit is retried as an upload, never
   as a re-buffer.** Re-buffering committed rows would write them into a second
   part and double-publish them once new rows joined the buffer; the store
   contract gained `pending_files()` / `retry_publish()` for exactly this.
6. **Search pages carry `self`/`next`/`previous` links** (filters preserved,
   no link past the last page).
7. **The `$cql` body cap is enforced before buffering** — `Content-Length`
   when stated, the running total when chunked — so an oversized body can no
   longer be read fully into memory before rejection.

## Verification

```bash
pytest fhir4ds/serve/tests -q                                  # see fhir4ds/serve/AGENTS.md
FHIR4DS_HF_INTEGRATION=1 HF_TOKEN=... \
  pytest fhir4ds/serve/tests/test_store_hf.py -q               # live publish
```

The skipped test is the live publish, gated on both `FHIR4DS_HF_INTEGRATION=1`
and `HF_TOKEN`; everything else runs with no token at all.
