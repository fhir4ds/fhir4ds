# FHIR analytics in the browser

*SQL on FHIR, OMOP and CQL with zero backend*\
Analytics on FHIR® 2026 · Joel Montavon · 20 minutes + 5 minutes of Q&A

## 1. Cover · 0:00–0:20

**On slide**

FHIR analytics in the browser\
SQL on FHIR, OMOP and CQL with zero backend\
Joel Montavon · Clinical informaticist and creator of fhir4ds

<!-- Use the conference template’s event details and trademark notice on the cover and closing slide. -->

**Speaker notes**

Thanks to Health Samurai for hosting. There have been some really interesting talks, including a few that touch on the problems I set out to solve with FHIR4DS. Today I’ll show what happens when we bring the analytics engine to the FHIR data in the browser.

**Backup and Q&A**

**Optional opening question.** Can we run a quality measure, explain one patient’s result, and turn the output into a table, all in a browser tab?

## 2. Speaker · 0:20–0:45

**On slide**

Joel Montavon\
Montavon Informatics LLC · Creator of fhir4ds\
Clinical informatics, software engineering, and health IT standards

![FHIR4DS logo](../web/website/static/img/icon.svg)

FHIR for Data Science

<!-- Match the homepage with Inter Black and #5FED83 green. -->

**Speaker notes**

I’m a clinical informaticist, and I’ve worked with healthcare data for over 15 years. I created the open-source project FHIR for Data Science to make SQL on FHIR and CQL accessible to data scientists without the time, resources, or experience to set up a server. I’ll use CQL Cleanroom, an IDE you can run locally on your desktop or use entirely in the browser. [Cleanroom local development command](../fhir4ds/cli/main.py) · [Cleanroom browser mode](../web/cql-cleanroom/README.md)

## 3. What is fhir4ds? · 0:45–2:00

**On slide**

Open-source Python library and DuckDB extensions for FHIR analytics

| Capability | What it gives you |
| --- | --- |
| **Columnar execution** | Run CQL and SQL on FHIR ViewDefinitions as vectorized SQL queries. |
| **Local execution** | Run in Python notebooks or WebAssembly without a dedicated server. |
| **Terminology support** | Expand and join ValueSets, auto-code text, and extract concepts from notes. [medterm4ds ↗](https://terminology.fhir4ds.com/) |
| **Native data connectors** | Read FHIR JSON from PostgreSQL, HAPI on PostgreSQL, or Mongo-backed FHIR. Load Parquet and NDJSON files. |
| **Interfaces** | Python or HTTP to integrate, CLI or MCP to automate, and CQL Cleanroom to review. |

**Conformance tests**\
CQL, FHIRPath, and ViewDefinition test suites, plus QI-Core and US-Core measure fixtures.

**Speaker notes**

FHIR4DS is a Python library. It translates ViewDefinitions and CQL into SQL and runs SQLQueries over the views, all in DuckDB. I chose DuckDB because it runs in-process and works on batches of values at a time. That makes it fast, and it runs in a Python notebook or in a browser with WebAssembly. [SQLQuery draft profile](https://build.fhir.org/ig/HL7/sql-on-fhir/en/StructureDefinition-SQLQuery.html) · [DuckDB vectors](https://duckdb.org/docs/stable/internals/vector)

The optional medterm4ds integration expands ValueSets, codes free text, and extracts concepts from notes. I used DuckDB’s PostgreSQL and S3 support to build connectors so teams can read from the sources they already use. Integrate through Python or HTTP. I expect agents to do more of this development, so I built a CLI and an MCP server to help author and test the artifacts. Clinical reviewers can open them in Cleanroom to review, edit, and run them. [Source adapters](../web/website/docs/user-guide/data-sources.md) · [DuckDB PostgreSQL extension](https://duckdb.org/docs/stable/extensions/postgres) · [DuckDB S3 support](https://duckdb.org/docs/stable/core_extensions/httpfs/overview) · [Shared operations](../web/website/docs/user-guide/interfaces/operations.md)

I started with ViewDefinitions and the FHIRPath expressions they need. I wanted to see how far I could take it. HL7 describes CQL as a superset of FHIRPath, so that was a natural next step. Today we test against the ViewDefinition, FHIRPath, and CQL suites, plus the QI-Core and US-Core measure fixtures. [HL7 CQL Developer’s Guide](https://cql.hl7.org/N1A/03-developersguide.html#using-fhirpath)

**Backup and Q&A**

- **Native benchmark.** DuckDB processes columnar batches and can benefit from compiler-generated SIMD. On the 46 shared 2025 QI-Core measures, median execution was about 6.9 ms per patient with DuckDB 2.0.0 and 575 ms with CQF Java Clinical Reasoning, a ratio of about 83×. The native benchmark timed execution separately from translation. [Benchmark methodology](../web/website/docs/getting-started/benchmarking.md) · [DuckDB vectorized execution](https://duckdb.org/docs/current/internals/vector) · [DuckDB SIMD FAQ](https://duckdb.org/faq#does-duckdb-use-simd)

- **Browser rehearsal.** In one headless Chromium run with a locally served Cleanroom build and 66 synthetic CMS125 patients, the first translation took about 3.1 seconds, a cached translation took under 1 ms, and DuckDB-WASM queries took about 0.6–0.8 seconds. The measurements were taken separately after startup, with query times measured after loading the dataset. [Translation cache](../fhir4ds/operations/capabilities/translate.py) · [Cleanroom SQL timing](../web/cql-cleanroom/src/lib/executor.ts)

- **Deployment.** Local Python and standalone WebAssembly execution need neither a JVM nor a Docker deployment. The browser can also run analyses on data fetched from an EHR through SMART on FHIR. That path uses the EHR’s authentication and FHIR endpoints. [Stand-alone Cleanroom](../web/cql-cleanroom/README.md) · [SMART on FHIR example](../web/website/docs/examples/smart-demo.md)

- **Connectors.** For native deployments, mention PostgreSQL, HAPI on PostgreSQL, and Mongo-backed FHIR alongside file inputs such as Parquet and NDJSON. The architecture slide shows the browser’s data path. [Data-source adapters](../web/website/docs/user-guide/data-sources.md)

- **Terminology.** The optional medterm4ds integration can run in-process with native Python or over HTTP. It supports ValueSet expansion, auto-coding of text-only CodeableConcepts, and extraction of typed FHIR resources from clinical notes, including candidate Conditions. [Terminology service](../web/website/docs/user-guide/terminology/terminology-service.md) · [Auto-coding](../web/website/docs/user-guide/terminology/autocoding.md) · [Notes pipeline](../web/website/docs/user-guide/terminology/notes-pipeline.md)

- **Test results.** The v0.0.28 release reports 1,038/1,038 FHIRPath and 144/144 ViewDefinition v2 test passes. The CQL report has 2,031 passes, 5 skips, and 7 documented failures across 2,043 cases. The 2025 measure suites report 47/47 QI-Core and 74/74 US-Core. [Release conformance summary](../web/website/docs/getting-started/releases.md#conformance) · [CQL test report](../conformance/reports/cql_report.json) · [QI-Core suite](../conformance/reports/dqm_report.json) · [US-Core suite](../conformance/reports/us_core_dqm_report.json)

## 4. Why run FHIR analytics in the browser? · 2:00–3:15

**On slide**

Bring workflows from server-based CQL engines and databases into the browser.

<!-- Place the two groups side by side with a plus sign between them. -->

**Established analytics**

- **Care gaps and quality measures** · Run a measure and inspect the evidence for an individual patient.
- **Cohorts and analytics** · Group records by ValueSet, apply eligibility rules, and reshape the results.

**Browser execution**

- **Privacy and data control** · Patient records stay on-device during evaluation. Choose what to share or export.
- **Distributed evaluation** · Run measures on-device. This reduces demand on central compute.

**Speaker notes**

So why do any of this in the browser? We already have open-source, server-based CQL engines for care gaps and quality measures, and the SQL on FHIR implementation guide lists several engines that can reshape FHIR data. Those same workflows can now run closer to the people and sites that hold the records. [CQF Clinical Reasoning](https://github.com/cqframework/clinical-reasoning) · [SQL on FHIR implementations](https://sql-on-fhir.org/extra/impls.html)

Imagine checking whether you’re eligible for a research study using FHIR records already on your device. You could do the check locally and decide whether to share anything if you qualify. Across sites, each site could run the same versioned logic against its own records and share the summaries it approves. That distributes the evaluation and can reduce demand on central compute.

**Backup and Q&A**

**If asked about exports.** A local FHIR export can be grouped by ValueSet or filtered into a cohort. The user can export a result for the next step. OMOP is the worked mapping in this talk. An IPS export is another possible workflow and would need its own assembly and validation.

## 5. Two paths into DuckDB-WASM · 3:15–5:30

**On slide**

Reuse the **Two paths into DuckDB-WASM** diagram from slide 4 of the original PowerPoint deck, with its labels and layout. Place the caption below the diagram. [Original PowerPoint](analytics_on_fhir_2026_slides.pptx)

Load local FHIR files. IndexedDB saves the workspace and its datasets.

**Speaker notes**

Follow the two paths into DuckDB. On the logic side, FHIR4DS runs in Pyodide, a Python runtime in the browser. It translates ViewDefinitions and CQL and prepares the SQL for SQLQueries and the views they depend on. DuckDB runs the relational parts. When the logic needs to navigate FHIR or compare intervals or quantities, the SQL calls functions from the FHIRPath or CQL extensions. Those runtime functions started in Python. I moved the performance-critical work into C++, which we also compile to WebAssembly. [FHIR4DS WASM integration](../web/website/docs/integrations/wasm-engine.md) · [C++ and Python runtime](../web/website/docs/user-guide/engine.md)

On the data side, load local FHIR files, or fetch data from an EHR through SMART on FHIR in a SMART-enabled deployment. DuckDB-WASM does the evaluation in the browser. Cleanroom uses IndexedDB to save the workspace and its datasets. A first translation can take a few seconds, and the worker can reuse cached SQL on subsequent runs. [Workspace persistence](../web/cql-cleanroom/src/state/workspace.ts) · [SMART on FHIR example](../web/website/docs/examples/smart-demo.md)

**Transition.** Let’s look at the SQL this generates for a ViewDefinition.

**Backup and Q&A**

**Translation and execution.** At startup, the browser initializes Pyodide and DuckDB-WASM. The CQL translation cache is in memory. A change to the CQL, parameters, patient scope, output columns, or audit mode can trigger fresh translation. The first audit for a patient can therefore incur its own translation. DuckDB executes the SQL on each evaluation. [Translation cache](../fhir4ds/operations/capabilities/translate.py)

For a larger cohort, measure startup, loading, first and cached translation, warm execution, and peak memory on the target device. Nested collections can expand to many more rows than the input contains. Filter and project early when possible. DuckDB-WASM documents a 4 GB WebAssembly memory ceiling, with browsers able to impose stricter limits. Cleanroom uses COOP and COEP headers for cross-origin isolation and `SharedArrayBuffer`. [DuckDB-WASM limits](https://duckdb.org/docs/stable/clients/wasm/troubleshoot) · [Cleanroom deployment](../web/cql-cleanroom/README.md)

## 6. How ViewDefinition translates to SQL · 5:30–7:00

**On slide**

| ViewDefinition | What it produces | DuckDB SQL, simplified |
| --- | --- | --- |
| `select` + `column` · Patient `id` → `patient_id` | A named column | `fhirpath_text(patient_json, 'id') AS patient_id` |
| `"forEach": "address"` | One row per Patient address | `UNNEST(addresses) AS address` |
| `"repeat": ["item", "answer.item"]` | One row per QuestionnaireResponse item, including nested items | `UNNEST(fhirpath_repeat(response_json, '["item", "answer.item"]'))` |
| `unionAll` · `address` and `contact.address` | Append patient and contact ZIP rows, keeping duplicates | `SELECT … UNION ALL SELECT …` |

**Speaker notes**

Start with the Patient ID column. FHIRPath selects the value and the generator chooses an extension function based on the column type. Here fhirpath_text returns the ID as text. For forEach, the extension evaluates the address path and DuckDB’s native UNNEST turns that list into one row per address.

For a QuestionnaireResponse, repeat follows nested item and answer.item paths. The FHIRPath extension handles the traversal, and UNNEST expands the returned list. Finally, unionAll uses DuckDB’s UNION ALL. It appends the Patient and contact ZIP rows and keeps duplicates. [ViewDefinition v2.0.0](https://sql-on-fhir.org/ig/2.0.0/StructureDefinition-ViewDefinition.html) · [Draft repeat directive](https://build.fhir.org/ig/HL7/sql-on-fhir/en/StructureDefinition-ViewDefinition.html#recursive-traversal-with-repeat) · [DuckDB SQL generator](../fhir4ds/viewdef/generator.py)

**Transition.** Each view gives us a table. Now let’s use a SQLQuery to compose those tables.

**Backup and Q&A**

**If asked about empty collections.** For the address example, the generated SQL evaluates the path into a JSON list, then unnests it. With forEach, an empty list produces zero rows. The forEachOrNull variant keeps a row with null values for the missing address. Each address becomes the focus for its postalCode column. The slide uses readable aliases and omits generated type and cardinality checks. [ViewDefinition v2.0.0 unnesting](https://sql-on-fhir.org/ig/2.0.0/StructureDefinition-ViewDefinition.html#unnesting-semantics)

**If asked about unionAll.** Both selections emit the same columns with matching names and types. If the Patient and the contact have the same ZIP code, both rows appear.

## 7. From FHIR JSON to OMOP rows · 7:00–9:00

**On slide**

Two synthetic FHIR records become rows in `omop.drug_exposure`.

<!-- Draw a small accent arrow between each pair of adjacent headers. -->

| JSON (FHIR) →<br />Two resource types carry codes and dates in different fields. | View →<br />Project both into columns for system, code, and start date. | Query (OMOP)<br />Stack views with `UNION ALL`. Join the ConceptMap on system and code. |
| --- | --- | --- |
| `Immunization` · vaccine code `140` · `occurrenceDateTime` `2024-02-15` | `source_system` CVX · `source_code` `140` · `drug_exposure_start_date` `2024-02-15` | `drug_source_value` `140` · `drug_concept_id` **`4056`** · `drug_exposure_start_date` `2024-02-15` |
| `MedicationRequest` · medication code `1049697` · `authoredOn` `2024-03-02T09:00:00Z` | `source_system` RxNorm · `source_code` `1049697` · `drug_exposure_start_date` `2024-03-02` | `drug_source_value` `1049697` · `drug_concept_id` **`1128940`** · `drug_exposure_start_date` `2024-03-02` |

**Speaker notes**

In this OMOP mapping, drug_exposure brings together rows from several FHIR resource types, including MedicationRequest, MedicationDispense, and even Immunization. Each gets its own ViewDefinition so the outputs have the same shape. The SQLQuery stacks those outputs with UNION ALL. [OMOP drug exposure table](https://ohdsi.github.io/CommonDataModel/cdm55.html#drug_exposure) · [OMOP SQLQuery Library](../fhir4ds/viewdef/resources/omop/sqlqueries/drug-exposure-omop.json)

Follow the Immunization across the slide. Its view gets the source system, vaccine code, and date. Then the SQLQuery joins the flattened ConceptMap on the source system and code. CVX 140 ends up as OMOP concept 4056 in this fixture. The medterm4ds Athena pipeline can turn mappings from the OMOP vocabularies into a FHIR ConceptMap. We flatten that into a lookup and join it to the stacked rows. [Synthetic input and mappings](../fhir4ds/viewdef/resources/omop/demo/resources.ndjson) · [OMOP mapping guide](../web/website/docs/user-guide/modeling/omop-mapping.md)

**Transition.** We just followed two FHIR resources into the same OMOP table. Now let’s ask a clinical question. Does this patient have a qualifying result?

**Backup and Q&A**

**If asked about the full mapping.** The five source views are MedicationRequest, MedicationDispense, MedicationAdministration, MedicationStatement, and Immunization. The date projection takes the date portion, and the query keeps the original source code and assigns stable IDs. The diagram abbreviates the system URLs as CVX and RxNorm. [OMOP SQLQuery Library](../fhir4ds/viewdef/resources/omop/sqlqueries/drug-exposure-omop.json)

The Viewing Room example downloads a FHIR ConceptMap with the public demo data and flattens it into a lookup table in DuckDB-WASM. The medterm4ds service downloads the private Athena snapshot on the server. It produces a derived Parquet file with the same lookup fields: source system, source code, and OMOP concept ID. That export is another way to supply reference data. [Viewing Room sample loader](../web/viewing-room/src/lib/samples.ts) · [Athena provisioning and mapping contract](https://github.com/fhir4ds/medterm4ds/blob/fdc9633822d2eb5587e04b24a0b4ab77b7396cc3/deploy/hf-spaces/terminology-demo/README.md#deploying-status--joels-remaining-steps)

## 8. Where CTEs show up in CQL translation · 9:00–11:00

**On slide**

| CTE use | CQL example or trigger | DuckDB SQL, simplified |
| --- | --- | --- |
| Patient population | `context Patient` | `patient_population AS (SELECT DISTINCT patient.id AS patient_id …)` |
| Resource retrieves | `[Observation] O where O.status = 'final'` | `"Observation" AS (SELECT …, fhirpath_text(resource, 'status') AS status …)` |
| Named definitions | `define "Has Final": exists ("Final Observations")` | `"Has Final" AS (SELECT patient.patient_id … WHERE EXISTS (SELECT 1 FROM "Final Observations" …))` |
| Shared resource scans | `[Condition: "VS1"]` and `[Condition: "VS2"]` | `condition_scan AS MATERIALIZED (…)` followed by ValueSet filters over the shared scan |
| Query `let` bindings | `[Encounter] E let VisitStatus: E.status where VisitStatus = 'finished' or …` | `encounter_status AS (SELECT …, status AS visit_status FROM "Encounter")` |
| Reusable function results | Repeated calls to `IsFinished(E)` | `encounter_finished_flags AS (SELECT …, status = 'finished' AS is_finished …)` |

**Speaker notes**

CTEs, or common table expressions, were a key design decision for CQL translation. Follow the first three rows. Start with the Patient context, retrieve the relevant Observations, and evaluate a named CQL definition. We can precompute a field like status in the retrieve, then use it in the logic. The final SELECT assembles the patient results.

The other rows show work the translator can put into CTEs when the query calls for it. Two retrieves can share a resource scan. A query let binding can become a reusable projection. Repeated function calls can reuse a computed result. [CQL translator design](../conformance/architecture/translator/DESIGN.md)

**Transition.** Let’s follow that same pattern through a real screening measure, all the way to the evidence.

**Backup and Q&A**

**If asked about the generated SQL.** In this population form, the final SELECT assembles one row per patient, including patients with zero matches. The names and excerpts on the slide are simplified for readability. Putting reused scans and projections in CTEs can avoid repeated work. The effect depends on the query and data. Relational operations use DuckDB SQL, and extension helpers handle clinical semantics such as unit-aware quantity comparisons. [CQL translator design](../conformance/architecture/translator/DESIGN.md)

## 9. From FHIR JSON to a measure result · 11:00–18:00

**On slide**

*Live demo · CQL Cleanroom*

**From FHIR JSON to a measure result**\
CMS125 breast cancer screening · numerator and supporting evidence

| JSON (FHIR) → | CQL → | SQL → | Result + evidence |
| --- | --- | --- | --- |
| The Observation carries a LOINC code for mammography.<br /><br />`{`<br />&nbsp;&nbsp;`"resourceType": "Observation",`<br />&nbsp;&nbsp;`"code": {`<br />&nbsp;&nbsp;&nbsp;&nbsp;`"coding": [{`<br />&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;`"system":`<br />&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;`"http://loinc.org",`<br />&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;`"code": "24604-1"`<br />&nbsp;&nbsp;&nbsp;&nbsp;`}]`<br />&nbsp;&nbsp;`}`<br />`}` | Check for a qualifying Observation using the Mammography ValueSet.<br /><br />`define "Numerator":`<br />&nbsp;&nbsp;`exists ( …`<br />&nbsp;&nbsp;`[ObservationClinicalResult:`<br />&nbsp;&nbsp;&nbsp;&nbsp;`"Mammography"]`<br />&nbsp;&nbsp;`… )` | Use `EXISTS` to check for a match for each patient.<br /><br />`"Numerator" AS MATERIALIZED (`<br />&nbsp;&nbsp;`SELECT _pt.patient_id`<br />&nbsp;&nbsp;`FROM _patients AS _pt`<br />&nbsp;&nbsp;`WHERE EXISTS (`<br />&nbsp;&nbsp;&nbsp;&nbsp;`…`<br />&nbsp;&nbsp;&nbsp;&nbsp;`AND Mammogram.patient_id`<br />&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;`= _pt.patient_id`<br />&nbsp;&nbsp;`)`<br />`)` | See that the numerator is `true` and which FHIR record supports it.<br /><br />`{`<br />&nbsp;&nbsp;`"result": true,`<br />&nbsp;&nbsp;`"evidence": [{`<br />&nbsp;&nbsp;&nbsp;&nbsp;`"target":`<br />&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;`"Observation/612a3f1d…",`<br />&nbsp;&nbsp;&nbsp;&nbsp;`"trace": ["Numerator"]`<br />&nbsp;&nbsp;`}]`<br />`}` |

**Speaker notes**

This is CMS125, the breast cancer screening measure. Read the slide left to right. The FHIR Observation carries LOINC 24604-1. The CQL checks for a qualifying Observation using the Mammography ValueSet, and the translated SQL uses EXISTS to do that check for each patient. The final column shows the true numerator result for this patient and the Observation that supports it. [Bundled CQL](../examples/cms125-workspace/Library/CMS125FHIRBreastCancerScreening.cql) · [CMS125 FHIR measure specification](https://ecqi.healthit.gov/sites/default/files/ecqm/measures/CMS125FHIR-v1.0.000-FHIR.html)

When I turn on full audit mode, SQL macros wrap the relevant evaluation steps so the result and its evidence travel together. The macros collect the supporting resource references and tag them with the CQL definitions they passed through. In Cleanroom, clicking an individual result runs that patient audit. [DuckDB audit macros](../fhir4ds/cql/duckdb/macros/audit.py) · [Cleanroom evidence](../web/website/docs/examples/cql-cleanroom.md)

**Switch to Cleanroom.** Let’s see both workflows in Cleanroom. I’ll start with an OMOP row like the one we followed earlier, then run the measure and trace one patient’s result.

1. **OMOP · 60–90 seconds.** Open the Analytics on FHIR Demo workspace. In Views and Queries, open drug_exposure__medication_request and point to a row with RxNorm 312836. Open the drug_exposure SQLQuery, show how source code 312836 maps to drug_concept_id 733531 for that row, and point out UNION ALL and the join. If the vocabulary lookup is unavailable, use the worked Immunization example on slide 7. [Open Analytics on FHIR Demo](https://fhir4ds.com/cql-cleanroom/?example=analytics-on-fhir-demo)
2. **CMS125 · 4–5 minutes.** In the same workspace, open the CMS125 library’s Text view and point to the Numerator rule. Run the measure. Open the true numerator result for patient 6226b04f… and trace it back to Observation/612a3f1d…, the mammogram from the slide. If time allows, show the generated SQL or return to MeasureReportPopulations to show how a ViewDefinition turns the measure’s output into a table. [CMS125-only fallback](https://fhir4ds.com/cql-cleanroom/?example=cms125-workspace)

**Backup and Q&A**

**Demo setup.** Open the combined workspace before the talk and confirm both examples are ready. Its OMOP queries need the terminology demo service. It sends the relevant system/code pairs from this synthetic dataset to ConceptMap/$translate and loads the returned mappings into DuckDB-WASM. CMS125 uses bundled data and ValueSets, and its evaluation works independently of that OMOP lookup. For a Network-tab walkthrough of standalone CQL execution, use the CMS125-only example, clear the log after startup, and inspect requests during evaluation. [Bundled demo configuration](../web/cql-cleanroom/public/examples/analytics-on-fhir-demo.zip) · [CMS125-only fallback](https://fhir4ds.com/cql-cleanroom/?example=cms125-workspace)

**CMS125 details if asked.** In the bundled 2026 CQL, the initial population checks for age 42–74 at the end of the measurement period, female sex, and a qualifying outpatient encounter. Examples of exclusions include hospice, palliative care, and bilateral mastectomy. The eligible mammogram dates for this run are October 1, 2024 through December 31, 2026. The population SQL excerpt selects a patient ID when a qualifying mammography Observation exists for that patient. The ellipsis omits the retrieve and the performed-study and time predicates. The result excerpt comes from the separate patient audit and shows selected evidence fields. [Bundled measure library](../examples/cms125-workspace/Library/CMS125FHIRBreastCancerScreening.cql) · [CMS125 FHIR measure specification](https://ecqi.healthit.gov/sites/default/files/ecqm/measures/CMS125FHIR-v1.0.000-FHIR.html)

For Q&A, use `audit_breadcrumb(audit_and(rule_a, rule_b), 'Eligible')` as a simplified SQL example. The two rules already carry `{result, evidence}`. `audit_and` collects evidence from both inputs, then `audit_breadcrumb` appends `Eligible` to the definition trace on each evidence item. Cleanroom reruns the calculation in full audit mode for the selected patient. [DuckDB audit macros](../fhir4ds/cql/duckdb/macros/audit.py) · [CQL comparison wrapping](../fhir4ds/cql/translator/expressions/_operators.py) · [Cleanroom evidence](../web/website/docs/examples/cql-cleanroom.md)

**Synthetic cases to keep handy.**

- Patient `6226b04f-5e2d-4977-9169-8e9451ffa939` had a completed mammogram on October 1, 2024, the first eligible day. The numerator criterion is **true**. Open the supporting Observation.

- Patient `f4d00e60-e525-4644-a397-4d7d970bcfdb` had a mammogram on January 1, 2027, the day after the window closes. The numerator criterion is **false**.

## 10. Takeaways · 18:00–19:35

**On slide**

**Run locally.**\
Evaluate a FHIR cohort without a server backend.

**Trace the result.**\
Inspect the generated SQL and the supporting FHIR records.

**Share the definitions.**\
Execute and share CQL, ViewDefinitions, and SQLQuery Libraries with open-source tools.

**Speaker notes**

In the standalone run, the browser evaluates the FHIR data locally. FHIR4DS can also run in a Python notebook. Either way, the analytics run without a dedicated server.

You can read and debug the generated DuckDB SQL. You can also see why a patient result came out the way it did and follow the evidence back to the supporting record.

The CQL, ViewDefinitions, and SQLQueries can be shared and executed with open-source tools. Share the definitions together with their dependencies so another team can reproduce the result on its own data. That’s what I hope making these standards easier to use will encourage.

**Backup and Q&A**

**If asked about inspection and portability.** The SQL can be inspected with EXPLAIN in DuckDB. The DQM evaluator can also generate readable narratives, and query results can be exported to Parquet. To reproduce a result elsewhere, version the definitions together with their CQL includes, terminology, and SQL dialect requirements. [Cleanroom evidence and SQL](../web/website/docs/examples/cql-cleanroom.md) · [DQM narrative generator](../fhir4ds/dqm/narrative.py)

## 11. Questions · 19:35–20:00

**On slide**

- [CQL Cleanroom](https://fhir4ds.com/cql-cleanroom/)
- [fhir4ds on GitHub](https://github.com/fhir4ds/fhir4ds)
- contact@fhir4ds.com

**Speaker notes**

Thanks for listening. Please check out the site or the GitHub repo, or follow the Cleanroom link to try the CMS125 example. You can reach me by email or find me directly on LinkedIn. I’m happy to take questions.

**Backup and Q&A**

If Cleanroom opens another workspace, choose CMS125 Breast Cancer Screening from the examples. Leave the links visible during questions. [FHIR4DS website](https://fhir4ds.com/) · [FHIR4DS on GitHub](https://github.com/fhir4ds/fhir4ds)
