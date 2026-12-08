---
id: viewing-room
title: SQL-on-FHIR Viewing Room
sidebar_label: Viewing Room
description: A ViewDefinition playground — load FHIR resources, author Views and Queries on one canvas, and see the flattened SQL view recalculate live, entirely in your browser via FHIR4DS-WASM.
hide_table_of_contents: true
---

# SQL-on-FHIR Viewing Room

The Viewing Room is a browser-native playground for
[SQL-on-FHIR v2 ViewDefinitions](https://build.fhir.org/ig/HL7/sql-on-fhir/index.html) —
the radiology reading room where you examine what a view really produces.
Load or edit FHIR resources, author or edit a ViewDefinition, and the
flattened SQL output recalculates live as you type. Several Views and the
Queries built on them live on one canvas, as tabs. No Run button, no
server: the FHIR4DS viewdef engine runs in Pyodide, the generated SQL
executes on DuckDB-WASM, and nothing leaves the browser.

:::info
First boot takes ~30–60 seconds (Pyodide + DuckDB-WASM download); warm
boots are cached. The Viewing Room needs no server.
:::

import ViewingRoomWC from '@site/src/components/ViewingRoomWC';

<ViewingRoomWC height="85vh" popout />

## Walkthrough

### 1. Browse what's loaded

The data pane opens on **Browse** — your resources grouped by type, with
the ViewDefinition's target type highlighted. Switch to the **Editor** tab
to edit the raw NDJSON (one resource per line, or a JSON array).

### 2. Edit and watch it recalc

Every edit to the ViewDefinition or the resources triggers a debounced
auto-recalc (~0.8 s) — the output table and the SQL update without
pressing anything. Rapid typing collapses to the latest state. On the
canvas, opening a View or Query tab runs that node; the `+` button adds a
View or a Query, and *Export* on a tab downloads the node and what it
depends on as FHIR Library and Bundle files. The tabs wrap rather than
scroll sideways; the boundary between the code and the output is draggable
(the arrow keys move it when it has focus); a long dependency list shows
eight nodes and then *+N more*.

### 3. Inspect the exact SQL

The **SQL** tab shows the verbatim SQL the FHIR4DS generator emitted —
the exact-SQL doctrine made visible: what you see is exactly what ran on
DuckDB, never rewritten or prettified. The tab's **How this ran** section
folds the last run into three steps — Generate, Create, Execute — each
opening to the SQL it produced or ran.

### 4. Read errors in the results

An invalid ViewDefinition (missing `select`, unknown column type,
malformed JSON) or a Query that cannot run shows a notice above the
table — severity, code, and the engine's message — never a blank screen.
There is no Diagnostics tab. Wrong-resourceType input yields a 0-rows
hint that names both the view's target and what you actually loaded.

### 5. Load a sample

Every sample in the gallery opens on the canvas, the OMOP ones included:
the sql-on-fhir.org reference demographics set (the default — same
patients and VD as the reference playground), patient addresses
(`forEach`), a patient + contact address union (`unionAll`), US Core blood
pressures (deep `forEach` + `where` on component coding), questionnaire
responses (`repeat`), observation values (`collection: true` typed
columns rendered as JSON arrays), a five-View screening composition, and
three OMOP Query samples that open as generated View nodes plus the
sample's own Query.

The OMOP samples do not carry a concept map: theirs is **translated for the
data that is loaded**. On the first run the app collects the codes the loaded
resources actually contain, asks the terminology demo server for their concept
ids (one `ConceptMap/$translate` request per 500 codes) and inserts the answers
as a FHIR **ConceptMap resource** — `ConceptMap/athena-crosswalk` — beside the
loaded data, in the same `resources` table. The `athena_concept_map` Query
reads that resource like any other data, through the `concept_map` View. No
file is downloaded, and nothing large is fetched into the page or kept in the
repository. The samples need that server to be reachable: when it cannot
answer, the run stops and the results notice names the View or Query and the
reason. The next section spells out what is sent, what is cached, and what a
workspace declares to point at its own terminology server.

## The concept map for the OMOP samples

Nothing about the map is shipped with the app or kept in the repository — no
Parquet file, no snapshot to re-pin, no download at load. It is the terminology
server's answer for the codes *your* data carries, and it is rebuilt whenever
the data changes.

### What a run does

1. **Collect** — every coding object in the loaded resources (`system` +
   `code`, wherever it sits: a `CodeableConcept`, a `Coding`, an extension's
   `valueCoding`), plus the system-less code fields the workspace declares
   (`Patient.gender`).
2. **Translate** — one `ConceptMap/$translate` batch per 500 codes, posted to
   `<endpoint>/fhir` as a FHIR `batch` Bundle.
3. **Cache** — the answer is kept in the browser keyed by endpoint, concept
   map, the map's own version when declared, the server release, the identity
   of the dataset and a hash of its code set. A reload of unchanged data costs
   zero requests; a code the data has never carried is asked for on the load
   that introduces it.
4. **Resource** — one FHIR `ConceptMap` (`id: "athena-crosswalk"`, `status:
   "active"`, `version` = the server release, `meta.source` = the endpoint),
   with one `group` per source system and one `element` per mapped code:

   ```json
   {
     "resourceType": "ConceptMap",
     "id": "athena-crosswalk",
     "status": "active",
     "version": "2026.11.16.1",
     "meta": { "source": "https://fhir4ds-terminology-demo-server.hf.space" },
     "group": [
       {
         "source": "http://snomed.info/sct",
         "target": "urn:athena:concept-id",
         "element": [
           { "code": "44054006", "target": [{ "code": "201826", "equivalence": "equivalent" }] }
         ]
       }
     ]
   }
   ```

   The resource is inserted into `resources` with **no patient** — it is
   vocabulary, not clinical data — so a View can select it like any other row
   (`concept_map` is that View in the OMOP examples). Systems and codes are
   sorted, so the same data always produces the same resource. The
   `athena_concept_map` Query reads it, and it also carries the handful of
   concept ids FHIR's own vocabularies need (gender, encounter class,
   condition category), because no Athena vocabulary corresponds to them.

### What an answer from the server has to say

A code the server **answers** that it has no correspondence for is counted as
unmapped and left **out** of the map — never given a fabricated concept id —
when the answer is a `result` of `false`, a match the map marks `unmatched` or
`disjoint`, or a per-entry outcome the server labels `processing` (how the demo
server says that a source *system* has no matching vocabulary).

Everything else fails the run, by name — the endpoint, the operation, the HTTP
status and the server's own message — and caches nothing:

* a server that cannot be reached, an HTTP failure for the whole request, a
  per-entry `5xx` or `429`;
* a per-entry `4xx` that refuses the *request* rather than the code (for
  example a `conceptMapVersion` the server cannot honour), and a refusal with
  no stated reason;
* an answer that is missing an entry, or a `2xx` entry that carries neither a
  `result` nor a `match`.

A failure is never indistinguishable from "this code is not in the map": read
as one, a single transient response would be cached as an empty map and served
on every reload. There is no retry — nothing is cached on the failure path, so
the next run asks the server again.

### The `source` declaration

A workspace whose data is not the shipped samples declares where the concept
map comes from in a top-level `source` object — the machine provenance of the
`ConceptMap` resource the app derives. The declaration is validated before
anything runs; a workspace with no `source` derives no map (its Queries then
answer whatever the data actually holds, and a zero-row result says so).

```json
{
  "source": {
    "endpoint": "https://fhir4ds-terminology-demo-server.hf.space",
    "release": "2026.11.16.1",
    "operation": "ConceptMap/$translate",
    "concept_map": "urn:medterm4ds:athena-conceptmap",
    "target_system": "urn:athena:concept-id",
    "vocabularies": { "LOINC": "http://loinc.org", "SNOMED": "http://snomed.info/sct" },
    "code_paths": [
      { "resource": "Patient", "field": "gender", "system": "http://hl7.org/fhir/administrative-gender" }
    ],
    "used_by": ["athena_concept_map"]
  }
}
```

| field | required | meaning |
|---|---|---|
| `endpoint` | yes | HTTPS base URL of the terminology server. The batches are posted to `<endpoint>/fhir`. |
| `release` | yes | The server's release, as the server names it. It keys the cache, it is the resource's `version`, and the samples' build check pins it; it is not sent on the wire (the server's artifact release is not the map's version). |
| `operation` | yes | Always `ConceptMap/$translate`. |
| `concept_map` | yes | The ConceptMap the codes are translated against. |
| `concept_map_version` | no | The map's **own** version, sent as the operation's `conceptMapVersion`. A server that cannot translate a versioned map refuses the batch, which fails the run by name. The demo server's crosswalk is unversioned, so the shipped samples declare none. |
| `target_system` | yes | The system a match's code is read from (the resource's `group.target`). A match in any other system is not a concept id. |
| `vocabularies` | yes | Vocabulary id → source system URI, the server descriptor's own pairing. Provenance for a reader; nothing at runtime consumes it. |
| `code_paths` | no | The system-less code fields to collect, as `{resource, field, system}` — `Patient.gender` is read as administrative gender. |
| `used_by` | yes | The labels of the Views and Queries that read the map. Each label must name a View or Query of this workspace (provenance for an export; the run is not gated on it). |

### Limits worth knowing

* **Conditional mappings are applied unconditionally.** A ConceptMap can mark a
  mapping with `dependsOn` (another coding that must be present), but R4's
  `$translate` *output* has no dependency part — dependencies are an input the
  operation would have to be given — so a conditional mapping arrives looking
  like a plain one. A concept id that is only valid when another coding is
  present can therefore appear. Nothing on the client can see the condition.
* **Code-system versions are not carried.** The table holds
  `(source_system, source_code, concept_id)`: `Coding.version` is not collected
  and no `version` input is sent, so two versions of one code share a row. The
  *map's* version is the separate `concept_map_version` field above.

## Capabilities

*   **Auto-recalc** — debounced live recalculation on every edit; manual
    Run removed (retry-boot is the only explicit affordance).
*   **Browse + Edit** — grouped resource tree (vendored from the CQL
    Clinic data viewer) with the VD target highlighted, plus the raw
    NDJSON editor.
*   **Exact-SQL doctrine** — the SQL tab shows the generated SQL verbatim.
*   **Errors in the results** — parse/validation/evaluation errors and
    warnings as a notice above the table (severity, code, message), not a
    stack trace and not a separate tab.
*   **Composer** — Views and Queries as tabs on one canvas; a Query
    chooses the nodes it depends on; export as FHIR Library / Bundle
    files.
*   **Collection columns** — `collection: true` columns render as JSON
    arrays with NULL chips for empty cells.
*   **Web component** — the same app ships as
    `<sqlonfhir-viewing-room>` with a stable bundle filename for
    embedding (this page embeds it).

## Running locally

```bash
cd web/viewing-room
npm install
npm run build          # bundles the wheel + fhirpath WASM extension into dist/
npx vite preview --port 5177   # COOP/COEP headers required for DuckDB-WASM
```

The app requires exactly one `fhir4ds_v2-*.whl` in `public/` (built from
the working tree) plus `fhirpath.duckdb_extension.wasm` — the build
copies them into `dist/assets/`. The e2e journey suite runs against the
preview server: `npm run e2e`.
