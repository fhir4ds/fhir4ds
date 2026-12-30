---
title: bulk-publish-demo-server
emoji: 🗓️
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# fhir4ds bulk-publish demo server

A Docker Space serving the fhir4ds FHIR R4 / SQL-on-FHIR surface and
publishing every write to the **private** dataset
[`fhir4ds/bulk-publish-demo-data`](https://huggingface.co/datasets/fhir4ds/bulk-publish-demo-data).
The Space itself is public, and so is its bulk-publish feed; only the dataset
needs a token.

| Surface | Path |
| --- | --- |
| Health / CapabilityStatement | `/health`, `/metadata` |
| SQL-on-FHIR `$sqlquery-run` | `/Library/{id}/$sqlquery-run`, `/Library/$sqlquery-run` |
| ViewDefinition `$run` | `/ViewDefinition/{id}/$run` |
| FHIR writes | `POST /{type}`, `PUT`, `DELETE`, `GET`, `_history`, `POST /Bundle` |
| Publish | flush every 30 s / 50 rows; `POST /admin/flush` |
| Bulk publish manifest | `GET /$bulk-publish` |
| Bulk publish type files | `GET /bulk-publish/{Type}.ndjson` |
| API reference (OpenAPI) | `/api-docs`, `/openapi.json` |

## The bulk-publish feed

`$bulk-publish` belongs to **HL7 SMART Scheduling Links 1.0.0**, not to Bulk Data `$export`.

* **`GET /$bulk-publish`** is the manifest: `transactionTime`, `request` (the
  manifest's own URL, **as a string**), `output[]` with **one entry per resource
  type** (each `url` serves only that type — §sched-11), and `error[]`. There is
  no `requiresAccessToken`: the feed is public (§sched-9).
* **`GET /bulk-publish/{Type}.ndjson`** is that type's data, one FHIR resource
  per line, `application/fhir/ndjson`. Note the path carries no `$` — only the
  manifest is an operation. The bytes do not depend on `Accept` (§sched-3), the
  response is cacheable with `Cache-Control: max-age=60` (§sched-5/6), `?_since`
  is ignored (§sched-7/8), tombstones are skipped, and each id appears once at
  its latest version. A malformed type name is a `400`; a well-formed type the
  store does not carry is a `404`.

**The dataset is private; the feed is not.** Writes land in
`fhir4ds/bulk-publish-demo-data`, which needs `HF_TOKEN`, and every type file is
streamed from the server's own store when requested. No Hugging Face
`resolve/main/...` URL is ever handed out, so an anonymous client can consume
the feed (§sched-9) without any way to reach the dataset — the previous
per-part parquet `output[]` did the opposite and answered `401`.

Browser demo: the fhir4ds website's bulk-publish example has this server as a
preset. The app allow-lists `fhir4ds.com`, `www.fhir4ds.com` and
`localhost:3000` through `--cors-origins` in `start.sh` — but note that
**Hugging Face's edge answers cross-origin requests for any origin** as well
(it reflects the request's `Origin` and sends `access-control-expose-headers:
*`), so the feed is readable from any page. Testing CORS against the Space URL
therefore tells you about the platform edge, not about the app's configuration;
to check the allow-list, run the server yourself and probe it directly.

## What is seeded

* **Resources** — the SMART Scheduling Links `$bulk-publish` example set
  (`data/smart/`): Location, Device, Schedule, PractitionerRole and ~11.5k Slot
  resources, loaded at boot via `--resources` (skip-if-present).
* **Definitions** — the IG example Libraries and their ViewDefinitions
  (`data/seed/`), POSTed after health only when absent.

## Durability model

Writes land in the in-memory versioned log and are flushed to the dataset as
append-only parquet parts. On restart the server **rehydrates** from the
dataset: rows return with their original `_seq` (versionIds match the
published parts), tombstones included, and served definitions return to the
registry. `meta/state.json` in the dataset keeps `_seq` monotonic across
restarts even without persistent storage.

Parquet parts are **storage, not the wire format**: the bulk-publish feed is
derived from them on request and served as NDJSON, which is why the dataset can
stay private while the feed is public.

Secrets: `HF_TOKEN` (write access to `fhir4ds/bulk-publish-demo-data`) is
configured as a Space secret, never baked into the image.

## Deploy

The image installs `fhir4ds-v2[serve,hf]==<version>` **from PyPI** (see the
`pip install` line in the `Dockerfile`), so a rebuild only picks up a release
that is already published. Order matters: publish to PyPI first, then rebuild
the Space — a rebuild before the publish fails at the install step.

From the repository root (see `deploy/hf-space/`):

```bash
# 1. Build the wheel. It carries the committed bundles only (ADR 0018): no
#    DUCKDB_*_EXT override, no build-tree discovery. A rebuilt binary must be
#    built with scripts/build_extension_bundles.py, verified and committed first.
python3 scripts/build_extension_bundles.py --verify && hatch build -t wheel

# 2. Stage payload + wheel OUTSIDE the repo (the local .gitignore that keeps
#    the wheel out of git also makes `hf upload` skip it — and a .gitignore
#    pushed to the Space would ignore it REMOTELY too; never upload that file)
mkdir -p /tmp/space-upload && cp -r deploy/hf-space/. /tmp/space-upload/
rm -f /tmp/space-upload/.gitignore
cp dist/fhir4ds_v2-*.whl /tmp/space-upload/

# 3. Upload
hf upload fhir4ds/bulk-publish-demo-server /tmp/space-upload . --repo-type space
```

Single writer by design: do not run two instances against the same dataset.
