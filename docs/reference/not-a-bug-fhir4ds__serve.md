# Rules — Serve layer

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/serve/AGENTS.md`. Each entry keeps its id
(`SV###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SV006 | NOT A BUG Registry | fhir4ds/serve/AGENTS.md |

<a id="SV006"></a>

## NOT A BUG Registry

- **Dangling dependency is 404, not 422.** The store resolver raises
  `LookupError`; the capability maps that to `NOT_FOUND`. A dependency that
  exists but fails to materialize remains 422 `processing`.
- **`POST /Library` returns 201, not 200.** Create-or-replace upsert; the
  response body is the stored resource (with a generated `id` when omitted).
- **`GET /Library` totals are the whole collection, not the page**
  (`Bundle.total` = matched resources; `_count` limits `entry` only).
- **Empty ndjson is an empty body**, not `{}` or a newline. Empty `json` is
  `[]`; empty `fhir` is `{"resourceType": "Parameters"}`; empty `csv` is just
  the header row (when `header=true`).
- **`valueInteger64` is encoded as a JSON string**, per FHIR's `integer64`
  representation, even though the SQL column is a BIGINT.
- **`valueDecimal` from REAL/FLOAT/DOUBLE is a JSON number** — the IG itself
  warns that binary→decimal conversion may introduce representation artefacts.
- **`header` only affects `csv`.** Supplying it with another `_format` is
  accepted and ignored (IG: "Applies only when csv output is requested").
- **A duplicate recipient for an unknown `Accept`** (e.g. `application/xml`)
  falls back to the default ndjson rather than 406: the IG only says servers
  MAY honour `Accept`.
- **Serving a ViewDefinition whose `resourceType` is the canonical URL works**;
  the FHIR spelling `"ViewDefinition"` is normalized away only where the engine
  parses it, so `GET` still round-trips the resource verbatim.
- **The registry is not transactional with execution.** `CREATE OR REPLACE
  VIEW` materialization is idempotent, so re-running an operation is safe; a
  failed run may leave dependency views behind (the runner documents this).


