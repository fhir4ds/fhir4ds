# deploy — working notes
> **DRAFT: awaiting Joel's review.** Not yet a source of truth.

Architecture page: [docs/architecture/deploy.md](../docs/architecture/deploy.md).

## Where things live

- `deploy/hf-space/` — the Hugging Face Space: one boot script
  (`deploy/hf-space/seed_registries.py`) plus its seed data under
  `deploy/hf-space/data/seed/` (`Library-FreeSlotsQuery.json`,
  `schedule-view.json`, `slot-view.json`).
- `deploy/docker/` — not covered by the current notes; see the Open
  questions section of the architecture page before touching it.

## Rules to keep

- `deploy/hf-space/seed_registries.py` is a standalone script, standard
  library only (`json`, `os`, `sys`, `urllib.error`, `urllib.request`,
  `pathlib.Path`), with no imports from inside the repo
  (`deploy/hf-space/seed_registries.py:15-20`). Keep it that way; it is not
  part of the `fhir4ds` package.
- Ordering matters: ViewDefinition seeds before Library, so registries seed
  before Libraries that reference them by canonical
  (`deploy/hf-space/seed_registries.py:61-62`). Keep `RESOURCE_TYPE_ORDER`
  as-is when adding seed types.
- Skip-if-present: POST only when the check GET returns exactly 404
  (`deploy/hf-space/seed_registries.py:74-80`). The dataset copy wins over
  the seed.
- `ADMIN_KEY` stays in memory as a header only; never log or print it
  (`deploy/hf-space/seed_registries.py:48`,
  `deploy/hf-space/seed_registries.py:31`).

## Traps

- `main` always returns 0 by design — the server is the Space's main process
  and must stay up regardless (`deploy/hf-space/seed_registries.py:64-90`).
  Do not "fix" the always-zero exit code without changing that contract.
- The check GET carries no `X-Admin-Key` header
  (`deploy/hf-space/seed_registries.py:73` vs
  `deploy/hf-space/seed_registries.py:82`). If the registry GET ever becomes
  admin-tier, every resource would be re-POSTed.
- Malformed or resourceType-less seed JSON is skipped with a warning, not
  fatal (`deploy/hf-space/seed_registries.py:57-58`,
  `deploy/hf-space/seed_registries.py:68-70`); a partially broken seed
  directory still seeds what it can.
- The serving side of the registry API (`fhir4ds/serve/`) was not documented;
  the 200/404 GET and application/fhir+json POST contract is assumed from
  this script. Verify against the server before changing the script's
  assumptions.

## Tests

`deploy` has no test suite of its own; the package's Python file is a boot
script. To run the repo's Python tests (not deploy-specific):

```
python3 -m pytest deploy -q
```
