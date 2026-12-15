---
id: cms-bcda
title: CMS BCDA
sidebar_label: CMS BCDA
description: "Sync Medicare claims from the CMS Beneficiary Claims Data API (BCDA) v3 into DuckDB with fhir4ds — one call runs the export job and lands ExplanationOfBenefit, Patient and Coverage so measures and views run over them."
---

# CMS Beneficiary Claims Data API (BCDA)

The [Beneficiary Claims Data API](https://bcda.cms.gov) is how organizations in CMS
Alternative Payment Models receive Medicare Part A/B/D claims as FHIR R4. It is a
**bulk export** API: you ask for an export, CMS assembles it as an asynchronous
job, and you download the result as NDJSON.

`BCDASource` runs that whole flow — bearer token, job, polling, download — and
lands the claims in DuckDB through fhir4ds's existing loader. Because the data is
ordinary FHIR R4, every CQL measure, ViewDefinition and FHIRPath query you already
have runs over it unchanged. That is the point: **Medicare claims in, measures
out.**

| | |
|---|---|
| **Resources** | `ExplanationOfBenefit`, `Patient`, `Coverage` (CARIN Blue Button v2.2.0) |
| **API version** | v3 only — CMS disables v1/v2 on 2027-07-30 |
| **Sandbox** | Open to everyone, synthetic data, [published sample credentials](https://bcda.cms.gov/api-documentation/get-a-bearer-token.html) |
| **Production** | Real Medicare claims; needs CMS model-entity onboarding. **Untested by fhir4ds** |

## What it does

```python
import fhir4ds
from fhir4ds.sources import BCDACredentials, BCDASource

source = BCDASource(BCDACredentials.from_env())   # reads BCDA_CLIENT_ID / BCDA_CLIENT_SECRET
con = fhir4ds.create_connection(source=source)     # mounts an EMPTY 'resources' view — no network
report = source.sync(con)                          # runs the export, lands the claims
print(report)
```

A real run against the sandbox:

```text
BCDA sync job=90747 env=sandbox
  transactionTime: 2026-12-11T00:00:00Z
  rows: Coverage=175, ExplanationOfBenefit=438, Patient=94 (total 707)
  errors: 5 error file(s): 18 x error/not-found; 1 x warning/processing
```

707 resources in about eleven seconds. Every row is attributed to a patient
(94 of them — `Coverage` through its `beneficiary` reference), so
patient-context measures work immediately.

## Getting credentials

BCDA authenticates with a client id and secret, exchanged for a bearer token that
lasts 20 minutes.

```bash
export BCDA_CLIENT_ID=…
export BCDA_CLIENT_SECRET=…
```

Credentials are **read from the environment, by name, and nowhere else.** There is
deliberately no `--client-secret` flag: a value on a command line is visible in
the process list and in shell history, and in production this API carries real
Medicare claims.

:::info[Try it now with the public sandbox]
CMS publishes sample credentials for two synthetic data sets on its
["How to Get a Bearer Token"](https://bcda.cms.gov/api-documentation/get-a-bearer-token.html)
page — a small one (100 enrollees) and a large one (10,000). They are meant for
exactly this. fhir4ds does not ship them; copy them into your environment.
:::

In production, your model-specific system issues the credentials and they must be
rotated every 90 days.

## The CLI

```bash
fhir4ds bcda sync                                # full export, all resource types
fhir4ds bcda sync --type Patient,Coverage         # limit the resource types
fhir4ds bcda sync --since 2026-12-11T00:00:00Z    # only what changed since an instant
fhir4ds bcda sync --resume 90747                  # finish a job started earlier
fhir4ds bcda cancel 90747                         # cancel a running job
fhir4ds bcda jobs                                 # recent jobs
```

Useful flags:

| flag | effect |
|---|---|
| `--environment sandbox\|production` | `sandbox` by default |
| `--on-partial-error raise\|warn` | see below — `raise` is the default |
| `--out DIR` | keep the downloaded NDJSON files (written `0600`, directory `0700`) |
| `--db FILE` | load into a persistent DuckDB database instead of memory |
| `--json FILE` | write the sync report as JSON |
| `--max-workers N` | concurrent downloads, default 4 |

Exit codes: **0** success · **1** the export reported blocking errors · **2** a
configuration, authentication, transport or rate-limit failure · **130**
interrupted with Ctrl-C (the export job keeps running on CMS's side, so
`--resume` picks it up).

## Mounting is not downloading

`create_connection(source=BCDASource(...))` only **mounts** an empty, schema-valid
`resources` view. For every other fhir4ds source that call is a local operation, and
a Medicare claims download hiding inside it would be a nasty surprise. The export
runs when you call `sync()`.

If you want the one-call behaviour, opt in — it syncs once, when the table has
never been created:

```python
source = BCDASource(BCDACredentials.from_env(), sync_on_register=True)
con = fhir4ds.create_connection(source=source)   # now this syncs
```

## Partial errors: when the export reports problems

A BCDA manifest carries an `error` array of files holding FHIR `OperationOutcome`
resources. **The default is to stop.** If any issue has severity `error` or
`fatal`, `sync()` raises `BCDAPartialError` *before loading anything*:

```text
BCDA export reported errors - nothing was loaded:
  BCDA export job 90729 reported errors in 4 file(s): https://sandbox.bcda.cms.gov/data/90729/warnings-and-info.ndjson; …. Issues: 4 error file(s): 18 x error/not-found; 1 x warning/processing. Nothing was loaded.
```

Loading 94% of a population produces a plausible, wrong measure — the most
dangerous kind of failure, because nothing looks broken. So a production export
that is missing part of its population halts and names the files.

The policy is decided by **severity**, not by whether the array is non-empty:

| the error files contain | default (`raise`) | `warn` |
|---|---|---|
| any `error` or `fatal` issue | **raises, nothing loaded** | loads the complete files, logs a warning |
| only `warning` / `information` | loads, report attached | same |
| an error file that can't be fetched or parsed | **raises** | **raises** — never waived |

There is no "ignore" mode. Error files are always parsed and always reported.

:::note[Why the sandbox needs `--on-partial-error warn`]
The public sandbox cannot resolve a handful of its 100 synthetic beneficiaries, so
**every** export it produces carries `error/not-found` issues. Under the default
policy nothing would ever load from it. That is the policy working as designed —
the sandbox is simply a population with known gaps. Pass `--on-partial-error warn`
to load the complete files, and the report tells you exactly what was skipped.
:::

## Incremental sync

`--since` takes a FHIR instant and asks for resources updated after it:

```bash
fhir4ds bcda sync --since 2026-12-11T00:00:00Z
```

Two things to know, both specific to BCDA:

- **It upserts, never appends.** With `/Group`, `_since` returns everything for
  *newly attributed* enrollees, not just their recent claims — so a re-run
  delivers rows you already have. The load keys on `(resourceType, id)`, so
  re-running never duplicates. Measured on the sandbox: a `_since` re-run and a
  full re-sync both leave 707 resources at 707.
- **No news is good news.** When nothing changed since your `_since`, CMS answers a
  manifest with **no output files**. That is a successful no-op, and fhir4ds
  treats it as one rather than an error.

`sync` prints the `transactionTime` of the export — CMS recommends using it as the
next `_since`:

```text
Next incremental sync:  --since 2026-12-11T00:00:00Z
```

## Resuming a job

A BCDA job lives on CMS's side and keeps running if your process exits. Its files
stay downloadable for 24 hours. If a sync is interrupted — or an export is large
enough to outlive a laptop — pick up where it left off instead of starting over:

```bash
fhir4ds bcda sync --resume 90747
```

The job id is printed by every sync and written to the JSON report.

## What fhir4ds guards against

The connector handles the parts of this protocol that are easy to get wrong:

- **Token expiry mid-job.** Tokens last 20 minutes; jobs run longer. The token is
  refreshed as needed, so a job started under one token completes under another.
  Under concurrent downloads, one expiry costs exactly **one** refresh, not one
  per file.
- **Rate limiting.** A `429` carries `Retry-After`; the connector waits exactly
  that long before retrying, with a bounded number of attempts, then fails with a
  typed error.
- **Redirects.** Python's HTTP client re-sends your `Authorization` header to
  *any* host on a redirect. The connector refuses to follow one — CMS's flow has
  none.
- **Truncated downloads.** A dropped connection can hand back a short body
  without raising. Every file is verified complete before it can be loaded; a
  partial file writes nothing.
- **Your claims are PHI.** Downloaded files are written `0600` inside a `0700`
  directory and deleted after loading unless you ask to keep them. The base URL
  must be `https://`, and the bearer token is never sent to any host other than
  the API's own — the manifest's file URLs and the job's poll URL are data, not
  instructions. With `--out` a **copy** is kept there; the staging directory in
  the temporary folder is removed either way. A `user:password@` prefix in a URL
  never reaches a log line or an error message.
- **A half-loaded population.** An export spans many files, and a failure part
  way through would leave a cohort with only some of its claims — which measures
  happily score as if it were complete. The whole export lands in one
  transaction: every file or none. (If you are managing a transaction yourself,
  `sync(con, transaction=False)` joins it instead.)
- **A corrupt export that looks like an empty one.** A manifest entry without a
  usable `url`, or an error file that is not a list of `OperationOutcome`s, fails
  with a typed error. It is never skipped: a silently shortened manifest reads
  as "nothing to sync". A gzip body that drops a trailing member or disagrees
  with its `Content-Length` is rejected before anything is loaded.

## Running a measure over the result

Once synced, the data is a normal `resources` view:

```python
import fhir4ds
from fhir4ds.sources import BCDACredentials, BCDASource
from fhir4ds.viewdef import SQLGenerator, parse_view_definition

source = BCDASource(BCDACredentials.from_env(), on_partial_error="warn")
con = fhir4ds.create_connection(source=source)
report = source.sync(con)

view = parse_view_definition({
    "resource": "Patient",
    "select": [{"column": [{"path": "id", "name": "pid"}, {"path": "gender", "name": "gender"}]}],
})
rows = con.execute(SQLGenerator(source_table="resources").generate(view)).fetchall()
```

`evaluate_measure` works the same way — point it at the connection.

:::tip[What the sample data is]
Sandbox data is **synthetic**: 100 enrollees with a realistic distribution of
demographics and disease, and negative patient ids. It is ideal for checking that
a measure runs end to end, and meaningless for any real rate.
:::

## Scope

**Supported:** `/Group/all/$export` with `_type` and `_since`, resuming a job,
cancelling a job, and job history. All three resource types.

**Not in this release:** `/Patient/$export`, `/Group/runout/$export`, the
`_typeFilter` parameter (needed for Shared System claims), and any verification
against production.

:::warning[Production is untested]
`--environment production` uses the same workflow against `api.bcda.cms.gov` and
carries **real Medicare claims**. fhir4ds has not run against it: production
access requires CMS model-entity onboarding. Treat your first production sync as
something to watch, and start with `--type Patient`.
:::
