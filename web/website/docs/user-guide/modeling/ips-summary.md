---
id: ips-summary
title: IPS Patient Summary
sidebar_label: IPS Patient Summary
description: "Extract HL7 International Patient Summary (IPS) documents into SQL with the fhir4ds ViewDefinition and SQLQuery library: all sixteen coded sections, the Composition header, and the join that resolves section entries to their resources."
---

# IPS Patient Summary

The [International Patient Summary](https://build.fhir.org/ig/HL7/fhir-ips/en/) (IPS)
is HL7's minimal, non-exhaustive patient summary for unplanned cross-border care. A
document is a FHIR `Bundle` of type `document` whose `Composition` carries the summary
as **coded sections**, each listing `entry` references to resources in the same Bundle.

fhir4ds ships a library that reads those documents: `fhir4ds/viewdef/resources/ips/`,
the same shape as the [OMOP library](./omop-mapping.md). It is a set of ViewDefinitions
that reshape a document into rows, plus SQLQuery resources that answer the questions a
report actually asks.

The library follows IPS **2.0.1** (package `hl7.fhir.uv.ips#2.0.1`, FHIR R4 4.0.1).

## All sixteen sections, not six

The Composition declares **sixteen** section slices — not the six that are most often
quoted. Three are `1..1` (a conformant document must carry them) and thirteen are `0..1`:

| section | LOINC | card | section | LOINC | card |
|---|---|---|---|---|---|
| Problems | `11450-4` | **1..1** | Alerts | `104605-1` | 0..1 |
| Allergies | `48765-2` | **1..1** | Functional Status | `47420-5` | 0..1 |
| Medications | `10160-0` | **1..1** | Past Problems | `11348-0` | 0..1 |
| Immunizations | `11369-6` | 0..1 | Pregnancy | `10162-6` | 0..1 |
| Results | `30954-2` | 0..1 | Patient Story | `81338-6` | 0..1 |
| Procedures | `47519-4` | 0..1 | Plan of Care | `18776-5` | 0..1 |
| Medical Devices | `46264-8` | 0..1 | Social History | `29762-2` | 0..1 |
| Advance Directives | `42348-3` | 0..1 | Vital Signs | `8716-3` | 0..1 |

**Sections do not nest.** IPS closes `section.section` (`0..0` in all sixteen slices), unlike base
FHIR. A document that nests anyway is still extracted, so no data is lost, and it is reported as a
finding (below).

## Using the library

```python
import fhir4ds
from fhir4ds.viewdef.ips_runner import create_ips_views

con = fhir4ds.create_connection()          # or your own connection with the UDFs
# ...load IPS documents into a table with a `resource` JSON column named `resources`...
create_ips_views(con, source_table="resources")

# One row per document, with the entry count of every section
con.execute("SELECT * FROM ips.ips_document_summary").fetchdf()

# One row per section entry, with the referenced resource projected
con.execute("SELECT * FROM ips.ips_section_content").fetchdf()

# Which required sections are populated, empty, or absent
con.execute("SELECT * FROM ips.ips_missing_required").fetchdf()
```

`create_ips_views` materialises every view as `ips.<name>` (`ips.document`,
`ips.section`, `ips.problem`, `ips.observation`, …) and the three queries as
`ips.ips_document_summary`, `ips.ips_section_content` and `ips.ips_missing_required`.

From the shell, the conformance suite runs the whole library against the official IPS
example bundles:

```bash
python3 conformance/scripts/run_ips.py
```

## Two things that decide the shape of the output

**A reference is a string, and `resolve()` does not work inside a ViewDefinition.** In
this engine the FHIRPath `resolve()` is accepted but resolves nothing inside a view (the
DuckDB UDF never sets the data root), so `section.entry.reference` cannot be traversed.
The views therefore emit reference strings and resource keys, and the
`ips_section_content` query joins them. Real documents use three forms, and the join
matches all of them:

| form | example | matched against |
|---|---|---|
| `urn:uuid:` | `urn:uuid:d5f7…` | `entry.fullUrl` |
| relative | `Patient/66033` | `getResourceKey()` |
| absolute | `https://…/Patient/66033` | suffix match on `fullUrl` |

**A `urn:uuid` is unique only within its document.** Two documents in one corpus — and
two of the official example bundles are variants of one summary — routinely reuse the
same uuids. Every content view therefore carries `document_id`, and the join is scoped to
it. Skip that and every per-document count silently doubles.

## Five things that are not the same

"How much allergy data does this summary have?" has five different answers, and
conflating them is how a report says "no allergies" when the truth is "nobody looked":

| outcome | how it appears | what it means |
|---|---|---|
| **no known allergies** | an `AllergyIntolerance` coded `716186003` (SNOMED) | asked and answered: the patient has none |
| **no information** | an entry coded `1287211007` "No information available" (SNOMED) | the source has nothing to say; both are flagged `is_no_known` |
| **section present, empty, with `emptyReason`** | a row in `ips.section` with `entry_count = 0` and `empty_reason` | asked, no information recorded, and the sender says why |
| **section present, empty, no `emptyReason`** | `entry_count = 0`, `empty_reason` NULL | the sender did not say which of the two above it is |
| **section lists entries that resolve to nothing** | a section row with `entry_count > 0`, but `resolved_entries = 0` | the section looks full and says nothing |
| **section absent** | no row at all | not included in this document |

`ips_section_content` reports the first as `is_no_known = true`; it is **flagged, never
filtered**, so a consumer decides whether to count it. `ips_missing_required` reports the
other four for the required sections, as `populated`, `unresolved`, `empty`,
`empty-silent` or `absent`.

## Sections that carry no code

IPS codes every section, but a real document can hold one that isn't. Such a section can't be
attributed to any IPS section, so nothing calls it "the problem list". It is still counted:

- `ips_document_summary` includes it in `sections_present`, and reports `sections_uncoded` and
  `entries_in_uncoded_sections`.
- `ips_missing_required` reports `uncoded_sections` on every row. An `absent` status with a
  non-zero `uncoded_sections` means no section *carries that code*, not that the document is empty.
- `ips_section_content` keeps its entries, with a null `section_code`.

## Checking a document against the profile's structure

`ips.ips_conformance` holds one row per finding per document. It covers the rules the IPS
profiles state about the document's own shape:

| finding | severity | rule |
|---|---|---|
| `COMPOSITION_COUNT`, `PATIENT_ENTRY_COUNT` | error | exactly one Composition and one Patient entry |
| `COMPOSITION_TYPE` | error | `type` is LOINC `60591-5` |
| `ENTRY_WITHOUT_FULL_URL` | error | every entry has a `fullUrl` |
| `NESTED_SECTION` | error | sections do not nest |
| `SECTION_WITHOUT_TITLE`, `_NARRATIVE` | error | each is `1..1` |
| `SECTION_WITHOUT_CODE` | error | IPS requires `section.code` `1..1`: an automated processor cannot identify the section |
| `UNRECOGNISED_SECTION_CODE` | warning | conformant: a code IPS does not define (section slicing is open) |
| `ENTRY_TYPE_NOT_PERMITTED` | warning | conformant, but not a type IPS defines for that section |
| `REQUIRED_SECTION_ABSENT`, `_UNRESOLVED` | error | the three `1..1` sections |
| `REQUIRED_SECTION_EMPTY_WITHOUT_REASON` | error | empty and no `emptyReason` (a SHALL: invariant `ips-comp-1`) |

**Warnings are conformant documents.** The IG slices sections *open* on code and slices each
section's entries *open* too (its "Design Conventions" page says so). A section with another
code and an entry of an unlisted type are valid; they are reported because an IPS consumer may
not know what to do with them. A section with **no** code is different: the profile constrains
`section.code` to `1..1` on the element itself, outside any slice, so open slicing does not
reach it.

**This is not profile validation.** It checks the document's shape. Whether a Condition
satisfies the IPS Condition profile needs the reference validator.

`ips.structure` holds the measurements behind it (entry counts, sections missing a code, title or
narrative, and so on), and is useful on its own.

## What the views do not decide

Following the same doctrine as the OMOP library: **the views extract and the queries
decide.** No ViewDefinition carries a vocabulary constant, a code-system URL or a clinical
threshold — a test enforces it. That is why the "no known" concepts above are flagged in
the query rather than in the views.

## Composing a summary from loose resources

The other direction: given a patient's ordinary resources, build an IPS document.

```python
import fhir4ds
from fhir4ds.cql import FHIRDataLoader
from fhir4ds.viewdef.ips_summary import compose, ips_valueset_cache

con = fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
FHIRDataLoader(con).load_resources(patient_resources)      # the patient's resources
summary = compose(con, timestamp="2026-12-11T00:00:00Z")[0] # an IPSSummary
summary.bundle                                            # the document, as a dict
```

Three standard artifacts do the work, and none of it is Python logic:

| step | artifact | decides |
|---|---|---|
| grouping | CQL, `resources/ips/summary/grouping.cql` | which resource belongs in which section |
| period | SQL | the date window, for the sections that describe an event |
| assembly | a SQLQuery Library, `summary/composer.json` | the document: header, sixteen flat sections, narrative, references |

The document is **deterministic**: the same resources and the same `timestamp` give a
byte-identical Bundle, because every `fullUrl` is derived from a hash. Every resource an entry
cites travels inside the Bundle, so no reference dangles.

**The IG gives no rule for what is relevant in a summary.** It says so, and leaves it to the
server or practitioner. So the grouping rules are this project's defaults, and they are written
to be changed one define at a time:

| section | default rule |
|---|---|
| Problems / Past Problems | by `clinicalStatus`: active, recurrence, relapse are current; inactive, resolved, remission are past. A **refuted** condition is neither |
| Allergies | everything not refuted or entered in error |
| Medications | statements that are not inactive or erroneous; requests that are active, completed or on hold and not `doNotPerform` (a negated order is not a medication the patient takes) |
| Results, Vital Signs, Social History | the `Observation.category` the IPS profiles require, plus observations a report groups |
| Pregnancy | the three Observation profiles the section permits, by the codes the IG fixes or enumerates: `82810-3` (status), the EDD set, the outcome set |

Where a rule exists in the IG, the composer uses the IG's rule. Where it does not, the default
is the simplest structural reading and is written to be replaced one define at a time.

Scored against the official example documents (stripped to loose resources and composed again):
**32 of 34**, **9 of 9** and **3 of 3** entries land in the section the official summary put
them in. The two that differ are both places the IG states no rule: which `Condition` is a
functional-status one, and a `Consent` the official summary also lists under Patient Story.

**A period is our extension.** The IG's `$summary` takes no period. Ours defaults to 999 years,
which is to say "everything", and bounds only the event-dated sections. It never removes a
current problem, an allergy or a medication, and never removes a resource with no date.



## Scope and limitations

* **Extraction, not validation.** A document can extract cleanly and still violate the
  profiles. Producing or validating a conformant IPS document (narrative `text`, section
  ordering, the required profiles) is a separate gate, and a green extraction must not be
  read as "this document is valid".
* **Document Bundles.** The views read `Bundle` rows. A corpus of loose resources is not
  a summary: there is no Composition, so there are no sections.
* **References are matched by string.** A document whose section entries cite
  resources that are not in the Bundle produces `unresolved` rows (the reference is
  kept, the content columns are null) rather than an error; the report exists so that
  shape is visible. A document that carries the same entry twice is de-duplicated.
* **Sections may not nest.** IPS closes `section.section`. Nested sections are extracted and
  reported, not treated as a feature.
* **The corpus is the referee.** The tests run against the official HL7 example bundles
  plus one synthesised document that covers what they omit (`MedicationRequest`,
  `DiagnosticReport`, a nested subsection, a "no known" entry). If a real sender uses a
  shape none of those produce, that is a bug worth reporting against the library.

## Calling it over HTTP

The serve layer exposes the IG's own operation. It is a read that happens to be a POST, so it needs no write key, and it persists nothing:

```bash
curl -X POST https://your-server/Patient/p1/$summary
curl -X POST 'https://your-server/Patient/p1/$summary?periodStart=2020-01-01'
```

The response is the document Bundle. Parameters may also be sent as a FHIR `Parameters` resource in the body: `periodStart`, `periodEnd`, `language` and `title`. An unknown patient is a `404` `OperationOutcome`; a malformed parameter is a `400`.

The operation holds the server's connection while it composes, so it runs under the
server's query timeout: a composition that exceeds it is a `408` `OperationOutcome`
and does not keep other requests waiting. A blank `language` or `title`, and a
`periodStart` after `periodEnd`, are a `400`. Each parameter may be given once; a
repeated one is a `400` rather than silently taking the first or last value.

Only `POST` is served. The IG declares `GET` as well; a `GET` answers `405` in this
release.

The composer loads the IPS ValueSets the first time it runs, so that first call is
slower. On a writable store they are loaded once at startup instead.

:::note[Repeating elements are trimmed to one]
Three Views take the **first** element of a repeating field:
`Composition.event` in `ips.document`, `Immunization.protocolApplied` in
`ips.immunization` and `ImmunizationRecommendation.recommendation` in
`ips.immunization_recommendation`. A document with two events yields one `period`
pair and one `event_codes` list from the first. This keeps the Views at one row per
resource; read the raw resource if you need every element.
:::

## It runs in the browser too

Everything above is CQL and SQL, so it behaves the same on desktop and on duckdb-wasm. That is checked against the real engine, not assumed: a gate in CI boots headless Chromium with the shipped wasm bundles, replays the composer's statements and all 22 views for every official example document, and requires the browser's document to be identical to the desktop's.
