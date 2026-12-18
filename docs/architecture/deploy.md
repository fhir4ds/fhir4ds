# deploy — architecture
> **DRAFT: awaiting Joel's review.** Not yet a source of truth.
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

The `deploy` package holds the artifacts that run fhir4ds as a service rather
than as a library. The documented portion is a standalone container-start
script for the Hugging Face Space (`deploy/hf-space/seed_registries.py`) that
seeds the demo ViewDefinition and Library registries over the running server's
HTTP API. It runs once at boot, after the health endpoint answers, and is deliberately
skip-if-present: the registry was already rehydrated from the dataset
(viewdefinitions/, sqlqueries/), and the dataset copy wins, so only missing
definitions are POSTed.

## Module map

### deploy/hf-space

| file | responsibility | key symbols |
|---|---|---|
| `deploy/hf-space/seed_registries.py` | Boot-time seeding of the Space's demo registries via HTTP; runs as a plain script, not part of the `fhir4ds` package | `SEED_DIR`, `RESOURCE_TYPE_ORDER`, `request`, `main` |

The Space directory pairs one script with its seed data: `main` reads every
`*.json` file under `deploy/hf-space/data/seed/` (`Library-FreeSlotsQuery.json`,
`schedule-view.json`, `slot-view.json`), sorts them by `resourceType`
(ViewDefinition before Library, so registries seed before Libraries that
reference them by canonical), checks each via GET against
`/{resourceType}/{id}`, and POSTs only when the GET is exactly 404.
`request` performs the single GET or POST and captures HTTP errors as their
code plus the first 200 bytes of the body; other exceptions return status 0.
`SEED_DIR` is resolved relative to the script itself, so the pair is
location-independent within the container.

## How it fits together

1. The Space's container starts the server (trigger outside `.py` — see Open
   questions), and `seed_registries.py` runs once at boot, after the health
   endpoint answers, via `python seed_registries.py [base_url]`
   (`deploy/hf-space/seed_registries.py:94` `__main__` guard).
2. `main` takes the base URL from `argv[1]`, defaulting to
   `http://127.0.0.1:7860`, and `rstrip("/")`s it
   (`deploy/hf-space/seed_registries.py:45`).
3. `ADMIN_KEY` is read from the environment
   (`deploy/hf-space/seed_registries.py:48`) and used in-memory as a header
   (`deploy/hf-space/seed_registries.py:31`).
4. Every `*.json` file under `deploy/hf-space/data/seed/` is read; malformed
   JSON is skipped with a warning (`deploy/hf-space/seed_registries.py:57-58`).
5. Payloads are sorted by `RESOURCE_TYPE_ORDER` — ViewDefinition before
   Library; unsupported or missing resourceType sorts last (index 99,
   `deploy/hf-space/seed_registries.py:61-62`) and is skipped
   (`deploy/hf-space/seed_registries.py:68-70`).
6. Each resource is checked with a GET (no `X-Admin-Key` header,
   `deploy/hf-space/seed_registries.py:73`); only an exact 404 triggers a POST
   with the admin key (`deploy/hf-space/seed_registries.py:74-82`).
7. `main` prints progress and a summary and always returns 0
   (`deploy/hf-space/seed_registries.py:64-90`).

## Dependencies

**In:** standard library only — `json`, `os`, `sys`, `urllib.error`,
`urllib.request`, `pathlib.Path`
(`deploy/hf-space/seed_registries.py:15-20`). No imports from inside the
repo; no third-party packages. Not part of the `fhir4ds` package.

**Out:** HTTP calls to the Space's registry API (`/{resourceType}/{id}` and
`/{resourceType}`) on the server hosted in the same container (serving side
lives in `fhir4ds/serve/` — the API contract is assumed from this script, see
Open questions). Environment: `ADMIN_KEY`.

## Resources

- Reads every `*.json` file under `deploy/hf-space/data/seed/`
  (`Library-FreeSlotsQuery.json`, `schedule-view.json`, `slot-view.json`).
- Makes HTTP GET/POST calls against the Space's registry API; writes nothing.

## Invariants and traps

- Failures are swallowed by design: `main` always returns 0, even when some
  or all seeds fail (`deploy/hf-space/seed_registries.py:64-90`). The
  docstring explains why — the server is the Space's main process and must
  stay up regardless — so do not "fix" the always-zero exit code without
  changing that contract.
- The GET check sends the admin key only on POSTs; the check GET has no
  `X-Admin-Key` header (`deploy/hf-space/seed_registries.py:73` vs
  `deploy/hf-space/seed_registries.py:82`). If the registry GET ever becomes
  admin-tier, the check would not be authorized and every resource would be
  re-POSTed.
- Skip-if-present logic: POST happens only when the GET returns exactly 404;
  any other non-200 status (500, 401, connection failure as status 0) counts
  as a failure and the resource is NOT seeded
  (`deploy/hf-space/seed_registries.py:74-80`).
- Unsupported or missing resourceType sorts last (index 99,
  `deploy/hf-space/seed_registries.py:61-62`) and is skipped at
  `deploy/hf-space/seed_registries.py:68-70`; a JSON file whose payload lacks
  resourceType silently reaches the check loop as type "" and is skipped with
  a message.
- Malformed seed JSON files are skipped with a warning, not fatal
  (`deploy/hf-space/seed_registries.py:57-58`); a partially broken seed
  directory still seeds what it can.
- `ADMIN_KEY` is read from the environment and only used in-memory as a
  header (`deploy/hf-space/seed_registries.py:48`,
  `deploy/hf-space/seed_registries.py:31`); never log or print it.

## Open questions

- Nothing in the Python tree invokes this script; the trigger is presumably
  the Space's `deploy/hf-space/Dockerfile` or startup config, which is not a
  `.py` file, so it was not documented — how and with what arguments the
  script is launched is unconfirmed.
- The exact API contract (that `/{resourceType}/{id}` returns 200/404 and
  that POST accepts the application/fhir+json content type) is assumed from
  this script; the serving side lives in `fhir4ds/serve/` and was not
  documented for this page.
- Only `deploy/hf-space/seed_registries.py` was documented. The rest of the
  package (`deploy/hf-space/` support files such as `deploy/hf-space/Dockerfile` and
  `start.sh`, and the `deploy/docker/` directory) was not covered by the
  notes and is not described here.
