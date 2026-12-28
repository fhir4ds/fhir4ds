# FHIR analytics in the browser

**Scheduled title:** FHIR analytics in the browser: SQL on FHIR, OMOP and CQL with zero backend  
**Event:** Analytics on FHIR 2026, hosted by Health Samurai  
**Speaker:** Joel Montavon, clinical informaticist and creator of fhir4ds  
**Format:** 20-minute presentation with one standalone CQL Cleanroom demo

## Talk premise

[fhir4ds](https://github.com/fhir4ds/fhir4ds) compiles CQL and SQL on FHIR v2 ViewDefinitions to DuckDB SQL. In the browser, Pyodide runs the compiler and DuckDB-WASM executes the SQL against local FHIR data. The FHIRPath and CQL extensions provide functions for resource navigation, intervals, and quantities. The standalone demo needs a static host for application assets and runs cohort evaluation without uploading the sample records.

Local processing opens up care-gap review, quality measurement, ValueSet grouping, and cohort selection without uploading source records. It can also support selective exports, such as mapped OMOP tables for analysis or a validated FHIR International Patient Summary (IPS) for transfer of care.

Follow one CMS125 breast cancer screening example through CQL, generated SQL, patient-level evidence, and a tabular ViewDefinition over MeasureReports. Then show how a SQL definition packaged as a `SQLQuery` FHIR Library composes several ViewDefinitions into a multi-resource OMOP CDM v5.5 mapping.

## 20-minute run of show

| Time | Slides | What to show |
| --- | --- | --- |
| 0:00–2:00 | 1–3 | Introduce fhir4ds. Show what on-device processing can support, from care gaps and ValueSet-based cohorts to OMOP and IPS exports. The user decides what to share. |
| 2:00–3:30 | 4 | Show the logic and data paths into DuckDB-WASM. |
| 3:30–6:00 | 5 | Put a Patient ViewDefinition next to its generated SQL. Trace `forEachOrNull` from a FHIRPath collection to `UNNEST` and show the output row for a patient without names. |
| 6:00–8:00 | 6 | Use the CTE chart to explain patient, retrieve, and definition CTEs, plus shared scans, `let` bindings, and reusable function results. |
| 8:00–9:30 | 7 | Ask which Observation made the result true. Show how the reference for the final Observation travels with the qualifying row into the patient result. |
| 9:30–15:00 | 8 + live demo | Compare the two CMS125 fixture dates against the eligible window. In standalone CQL Cleanroom, show the numerator CQL, the true result's evidence, and the ViewDefinition over MeasureReports. |
| 15:00–18:00 | 9–10 | Walk through the worked OMOP `drug_exposure` example and the browser constraints. Five resource-specific ViewDefinitions feed a `SQLQuery` that unions their outputs and joins a ConceptMap once. Show the mapped row, then explain cold startup, available memory, and cross-origin isolation. |
| 18:00–20:00 | 11–12 | Recap local evaluation, inspectable SQL and evidence, and reusable tabular projections. Close with Cleanroom and repository links. |

## Slide 5 · ViewDefinition translation

- Explain how the column focus changes from the Patient to one name at a time. The generator computes the FHIRPath collection once per parent at this stage, expands the array with `UNNEST`, and projects `family` for each name.
- Point to p2 in the output. The `forEachOrNull` expansion supplies a singleton `NULL` when the collection is empty, so p2 stays in the table. The generator uses nested projections and expansion for this iterator, which avoids correlated joins for each expansion.

## Slide 6 · CQL translation

- The chart pairs short CQL examples with excerpts of generated DuckDB SQL. The notes include the full output for the basic Observation example and the context that triggers the optional helper CTEs.
- The retrieve CTE first limits the source to `Observation`. The FHIRPath extension extracts `status` into a reusable column. The optimizer can reuse that projection where the same FHIRPath access appears downstream.
- Each named definition contributes a relation in this example. `Final Observations` filters on the projected `status` with native SQL. `Has Final` uses a patient-correlated `EXISTS`. The final `LEFT JOIN` keeps patients who have zero matches.
- The precomputed field is a column inside the retrieve CTE. The outer `SELECT` consumes the CTEs. Larger translations can add helper CTEs for shared resource scans, query `let` bindings, and repeated function calls.
- In the verified example, there are three synthetic patients. Two final observations for p1 produce `true` and one population row. A preliminary observation for p2 and no observations for p3 both produce `false`. The `Count` variant produces `2`, `0`, and `0`.
- A second example shows where a CQL extension earns its place. `100 'cm' = 1 'm'` lowers to `quantity_compare` over parsed quantities and evaluates to `true`. DuckDB handles relational filters and joins, while the extension supplies unit-aware comparison.

## Slide 7 · Evidence

- Start with the two synthetic Observations. The filter keeps the final Observation and its reference. Clicking a patient result runs the library in full audit mode, scoped to that patient. Retrieve CTEs attach an `_audit_item`, and resource-row definitions carry it along with the rows that meet their filters.
- A Boolean definition collects the retained items into `_audit_result` and can append its name to the trace. DuckDB returns a `result` and `evidence` struct. Cleanroom decodes the struct and shows the contributing resource references and trace.
- The verified synthetic result is `true` with `Observation/o1` as its evidence target. Apply the same question to CMS125 in the live demo.

## Demo cues

- Open [CQL Cleanroom](https://fhir4ds.com/cql-cleanroom/?example=cms125-workspace) in standalone mode with the bundled `cms125-workspace` example. Let runtime assets and the public example finish loading before sharing the browser.
- Open the CMS125 main library in **Text** mode and locate `define "Numerator"`. Use **Run** if the results haven’t populated. Show the eligible window, October 1, 2024 through December 31, 2026. Compare the October 1 case (`6226b04f`) with the January 1, 2027 case (`f4d00e60`). Open the true case's numerator evidence and point to the matching Observation. Open the SQL pane if time allows.
- Open **Views → MeasureReportPopulations** to show the ViewDefinition over the computed reports. Show the result as a table. The slide on `forEachOrNull` uses a separate two-patient example to make row preservation visible.
- Clear DevTools Network after startup and inspect requests during the local run. Describe the observed data flow for this standalone session. The runtime and example assets are fetched during startup.
- If the browser stalls, use the evidence example on slide 7 and the two expected CMS125 results on slide 8. The OMOP slide shows an actual row produced by the repository's synthetic OMOP fixture.

## References

- [CQL translator design](../conformance/architecture/translator/DESIGN.md)
- [CMS125 library](../examples/cms125-workspace/Library/CMS125FHIRBreastCancerScreening.cql)
- [CQL Cleanroom architecture](../web/cql-cleanroom/README.md)
- [SQL on FHIR v2 ViewDefinition specification](https://sql-on-fhir.org/ig/2.0.0/StructureDefinition-ViewDefinition.html)
- [SQLQuery Library profile, ballot build](https://build.fhir.org/ig/HL7/sql-on-fhir/en/StructureDefinition-SQLQuery.html)
- [International Patient Summary Bundle profile](https://www.hl7.org/fhir/uv/ips/en/StructureDefinition-Bundle-uv-ips-definitions.html)
- [OMOP CDM v5.5 mapping](../web/website/docs/user-guide/modeling/omop-mapping.md)
