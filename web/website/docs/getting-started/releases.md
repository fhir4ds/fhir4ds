---
id: releases
title: What's New
description: "Release notes for every FHIR4DS version: highlights, breaking changes, new capabilities and conformance results, newest first."
---

# What's New

This page summarizes the major changes in each release of FHIR4DS. Every
entry follows the same format: **highlights**, **breaking changes** (always
listed, even when there are none), topic sections, **conformance** (where
recorded), **known issues**, and **upgrade** notes.

## Version 0.0.28
*December 2026*

### Highlights

- **The Viewing Room is one canvas of Views and Queries.** The canvas has two
  kinds of item: a **View** (a FHIR view of the loaded records, defined by its
  ViewDefinition) and a **Query** (SQL over Views and other Queries). In the
  Viewing Room they sit side by side as tabs, with no header and no summary
  above them; opening a tab runs it, and editing it runs it again. The CQL
  Cleanroom holds the same Views and Queries as two flat lists in its left
  pane, and its one console shows the results (below).
- **Adding and connecting Views and Queries.** The `+` button adds — *View…*
  and *Query…*, and in the Viewing Room *Add Query from Library…* as well. In
  the CQL Cleanroom a caret beside the `+` holds the imports — *Import View
  .json…* and *Add Query from Library…* — so adding and importing are two
  controls on one line. Adding adds exactly the one View or Query you asked
  for: a new Query starts as `SELECT 1 AS one` with nothing behind it, and you
  choose what it reads in its *Depends on* list (the CQL Cleanroom no longer
  puts a starter set of Views beside a Query you add; what it opens with comes
  from the measure or example you loaded). A Query has a name, its SQL and the Views and Queries it depends on,
  chosen from a list rather than typed. A dependency cycle, a missing dependency or a name that is not a valid
  table name is refused with a message that names the View or Query.
- **Errors and warnings appear in the results.** A View or Query that cannot
  run shows a notice above the table — severity, code and the engine's message
  — instead of a stack trace or a blank screen. The status line under the table
  names what could not run and says when the rows shown are from an earlier
  successful run.
- **"How this ran" is in the SQL tab.** Three collapsed steps — **Generate**
  (one `CREATE VIEW` statement per View plus the Query, produced without
  touching the database), **Create** (the Views are created in the browser's
  DuckDB-WASM engine), **Execute** (the Query runs against them) — each opens
  to the exact SQL that was produced or run, with one line per View.
- **Export the View or Query you are on.** *Export* on its tab downloads
  standards-conformant files for it: a FHIR Library (SQLQuery profile,
  SQL base64-encoded in `content[].data`) for the Query, one for each Query it
  depends on, and their ViewDefinitions in a Bundle, using the official
  canonicals. In both apps, a Query's JSON tab shows that same Library
  — the SQL base64-encoded in `content[0].data`, one `depends-on` entry per
  dependency — and an edit there goes back into the Query. An edit that is not
  a readable Library stays in the editor with the reason shown until it is
  fixed or explicitly discarded. SQL and JSON are the same View or Query, and
  switching shows exactly one editor.
- **Dependencies stand out as chips.** Every View or Query a Query depends on
  is a chip on its bar showing its **name** — *patients*, *encounters* — with
  its kind named in the tooltip and to screen readers (the chip itself carries
  no colour of its own), and its own remove button. The chips wrap
  onto further rows rather than scrolling, and they always show the same
  selection as the "Depends on" list. *Add Query from Library…* — in the CQL
  Cleanroom behind the caret beside the `+` — opens a new Query on its JSON so a
  Library can be pasted in.
- **Every sample opens on the canvas**, including the OMOP ones. A sample that
  is a single view is a canvas with one View. The three OMOP Query
  samples open as several generated Views and the sample's own Query,
  with the same rows as before; the app no longer reads the OMOP manifest
  from the wheel. Their concept map is **translated for the data that is
  loaded** (see *The concept map is translated for your data* below): the Query
  `athena_concept_map` reads a small `concept_map_translations` table, and no
  SQL anywhere names a file or a URL. The OMOP examples still need the
  terminology demo server to be reachable from the page when they open; when it
  is not, the translation fails, the notice names the operation and the endpoint,
  and that Query fails rather than answering with a table of zeros.
- **The measure workspaces hold one View each: *CMS125 Breast Cancer Screening*
  and *CMS69 BMI Screening*.** *File ▸ Recent Workspaces ▸ CMS125 Breast Cancer
  Screening (real eCQM)* — or `?example=cms125-workspace`, the standalone app's
  fresh-boot default — loads the measure's 10 libraries, its Measure, its 32
  value sets and its 66 test cases; its Views and Queries list holds one View,
  *MeasureReportPopulations*, which reports the measure's own population counts,
  one row per test case. That View reads the MeasureReports the CQL evaluation
  produces: it says so while there are none, and runs by itself once there are.
  *CMS69 BMI Screening* (`?example=cms69-workspace`) has the same shape — 10
  libraries, 48 value sets, 62 test cases. Neither workspace needs the
  terminology server.
- **A second bundled workspace puts the measure and the OMOP tables over ONE
  dataset: *Analytics on FHIR Demo*.** *File ▸ Recent Workspaces ▸ Analytics on
  FHIR Demo* — or `?example=analytics-on-fhir-demo` — opens the CMS125 breast
  cancer screening measure (its 10 libraries, its Measure, its 32 value sets,
  its 66 test cases) **and** every OMOP table the mapping produces (the 13 OMOP
  Views and 10 Queries of the OMOP example, `athena_concept_map`
  included, plus the measure's own *MeasureReportPopulations* View), over the
  CMS125 test data the workspace already carries —
  **nothing is downloaded**. It opens on *MeasureReportPopulations*, the
  measure's own population counts (66 rows), so the first screen answers without
  the terminology server; the OMOP tables are in the Views and Queries list and
  need that server when you open one. On this data they answer 66 `person`, 74
  `visit_occurrence`, 24 `condition_occurrence`, 10 `procedure_occurrence`, 8
  `drug_exposure` and 15 `observation` rows, and `device_exposure`,
  `measurement` and `death` answer 0 rows and say why (this dataset holds no
  `DeviceUsage` resource, for one). **Its concept ids populate**: the CMS125
  package holds no ConceptMap of its own — and none is needed, because the map is
  the terminology server's translation of the codes this data carries. Its one
  concept-map node — the Query `athena_concept_map`, in the **Queries** group —
  reads the resolved `concept_map_translations` table **plus seven
  FHIR-vocabulary anchors** (gender, encounter class, condition category), the
  OMOP standard concepts no source-code map can express.
  `person.gender_concept_id` answers 8507/8532,
  `visit_occurrence.visit_concept_id` 9202, and
  `condition_occurrence.condition_type_concept_id` 38000245/43542353, alongside
  the SNOMED, RxNorm and LOINC ids the server resolves.
- **The CQL Cleanroom ships an OMOP example with every table in it.**
  *File ▸ Recent Workspaces ▸ OMOP (all tables)* — or
  `?example=omop-workspace` — opens a workspace whose Views and Queries are the
  whole OMOP mapping: **13 Views and 10 Queries**, one Query per mapped OMOP
  table (nine of them) plus `athena_concept_map`. It
  opens on **drug_exposure**, so that table's rows are on screen as the example
  loads. **Its data is fetched at load time, not bundled**: the example declares
  the same three NDJSON files the Viewing Room's OMOP samples read from the
  public `fhir4ds/omop-demo` Hugging Face dataset (a 25-patient Synthea cohort,
  patient/encounter/medication resources), so the app you download stays small. Everything is read and
  checked before the workspace changes: one file that cannot be read fails the
  load, naming its URL, and leaves the previous workspace as it was. The three
  files are read **once** and the parsed dataset is kept for the session, so
  opening a table — or loading the example again — downloads nothing. The concept
  map is **translated for this data** when the workspace opens (see *The concept
  map is translated for your data*): 79 distinct codes in one batch request, 71
  of them mapped, and the status bar says so once. Nothing about the map is
  shipped in the package, in the app bundle, or served next to the app. This
  example needs that server to be reachable: when it is not, the translation
  fails, the notice names the Query that reads the map and the operation, and no
  table quietly answers with a partial map. A table that answers **0 rows** now
  says why, from the dataset's own counts — "This dataset has no Condition
  resource (0 loaded), so Query condition_occurrence answers no rows." —
  instead of leaving an empty table unexplained.
- **A run in flight is the spinner, and nothing else.** While a View or Query
  is on its way — queued behind the edit delay, waiting for the measure's
  reports, or executing — the results area shows the app's own spinner, the
  same one every other section of both apps loads with: no sentence and no
  dashed box around it. It is the run's own state, not a delay, so a switch
  whose answer takes a fraction of a second shows it too, and the results
  region's height does not change when the rows arrive. Switching to another
  View or Query clears the previous one's rows and never leaves its status line
  behind: the line under the table is empty until the run settles, and then it
  names the View or Query that actually ran (or why it could not). *Not run
  yet.* is kept for the one case it describes: nothing has run and nothing is
  running.
- **The concept map is translated for your data, not downloaded.** The OMOP
  tables used to join a 27 MB Athena concept-map file the browser pulled down and
  then deduplicated in the engine — 3.3 million rows, most of them for codes no
  workspace contains. Now the app collects the codes the **loaded** data carries
  (every coding's system and code, plus the two fields the mapping reads as a
  known vocabulary), translates them against the terminology demo server in
  batches of 500 (`ConceptMap/$translate`), and materialises the answer as one
  small table, `concept_map_translations`. The OMOP example's whole map is **79
  codes → one request → 71 mapped**; the Analytics demo's is 59 codes → one
  request. What that buys:
  - **No file, no URL, no `read_parquet`** — in any View, Query or exported
    file. A node's SQL joins `"athena_concept_map"`, which reads the table.
  - **A code the data has never had is handled on the load that introduces it**:
    the resolved result is cached per dataset (its codes, the server release and
    the endpoint are all in the key), so an unchanged workspace reloads with
    **zero requests** and a changed one asks for its own codes.
  - **The count is stated once**, in the status bar while the workspace opens:
    *Translated 71 of 79 codes; 8 could not be mapped*. A code the server has no
    correspondence for answers concept id **0** — OMOP's own "No matching
    concept" — and is counted; a server that cannot be reached fails the
    translation by name rather than answering a table of zeros.
  - **No dataset ConceptMap is involved**: a `ConceptMap` resource in the loaded
    data is dropped when the dataset is staged, so it can neither stand in for
    the map nor be translated as if it were a patient finding. The seven
    FHIR-vocabulary anchors (gender, encounter class, condition category) still
    ride the map node, because no Athena source-code map can express them.
  - **The first table you open no longer pays for the map**: the `SELECT
    DISTINCT` over the 3.3 million Athena rows and the 27 MB transfer are both
    gone, so a run reads only the codes the loaded data carries.
  - **Each table's join still names the code systems it can match** — a SYSTEM
    filter, never a code filter: `drug_exposure` RxNorm and CVX,
    `measurement`/`observation` LOINC and SNOMED, `condition_occurrence` SNOMED,
    ICD-10-CM and ICD-10, and so on, derived from each Query and its source View
    and stated beside the generator — so any code in those systems still resolves
    dynamically.
- **The SQL tab shows exactly one statement: what ran.** With the map a resolved
  table there is nothing left to rewrite for the engine, so the `Executed |
  Authored` pair, the `① Generated / ③ Executed` document and the provenance
  header above it are gone. A node's SQL tab is the statement that answered — no
  URL, no second form — and the plan's per-View `CREATE VIEW` statements are one
  collapsed row each under *How this ran*, where they always were. An exported
  Query keeps the table-name form, and the export carries the map's declaration
  (endpoint, server release, operation, vocabulary map) plus one line saying the
  translations must be resolved first.
- **Room for the code or the rows, in both apps.** The boundary between the
  code editor and the output is draggable, and the arrow keys move it when it
  has focus. A canvas with many Views and Queries wraps its tabs onto further
  rows instead of scrolling sideways, and a Query's dependency list shows the
  first five and then **+N more**, which expands the rest. The CQL
  Cleanroom reports a run the same way as the Viewing Room: errors and
  warnings are the notice above the table, and **How this ran** is in its
  SQL tab.
- **The CQL Cleanroom has the same Views and Queries, in one flat list, in the
  same pane.** Its left pane lists the workspace's **Views** and **Queries** as
  two plain lists — no wrapper row per saved document — and any Query may build
  on any View or Query. Picking a row opens it in the main area, which shows
  that View or Query and never a second tab strip; renaming happens in the row
  (and the Queries that depend on it follow), and a removal is refused while
  something depends on it. The editor is the same shared pane the Viewing Room
  mounts — same bar, same SQL and JSON tabs, same dependency chips, same
  Export — so a View is edited in one place in both apps. A View may read the
  dataset's resources or the MeasureReports the current CQL evaluation
  produced, so one Query joins "who
  is in the gap" (the measure's output) with "why" (their resources). A View
  that needs reports when none exist says so — evaluate the measure and it runs
  by itself; reports older than the edited CQL are flagged as stale; the
  dataset's own table names are refused rather than shadowed.
- **Results appear in one place in the CQL Cleanroom.** The console at the
  bottom is the only output surface, in four tabs: **Results** shows the rows
  of the last run — the CQL evaluation or a View/Query, with the notice above
  the table and the run's status line under it — **SQL** shows the SQL that
  produced those rows (the CQL translation, or a View or Query run's generated
  statements) **and**, under it, *How this ran*: the three steps, exactly as
  the Viewing Room shows them in the same place. The SQL tab carries no header
  of its own: the run it belongs to is the line in the results footer (for a
  CQL evaluation, that line starts with the library the SQL came from), and the
  statement is shown in the same viewer as the Viewing Room's SQL tab — same
  frame, padding, monospace face and scrolling. What it shows is the statement
  that **ran**: a declared remote file is read through a table, so the SQL names
  that table, and the statement as authored (`read_parquet('…')`) is one click
  away on an *Executed | Authored* toggle that appears only when the two differ.
  **CQL** and **AST** are
  unchanged. Every View now has this one editor and this one output: there is
  no separate editor and results area per View any more. A load settles on one
  result: while a View or Query is queued or running — including while it waits
  for the measure's reports — the console shows that View or Query, so the
  measure's own table never appears first and is replaced a moment later. And
  the editor tab above it is named after the View or Query you are looking at,
  following a rename and a switch between them.
- **What a View reads is a choice in the View.** Its **Reads** control lists
  every resource type the loaded data holds, with how many there are, plus one
  **MeasureReport** choice; picking one makes the View read it (the Viewing
  Room's Browse tab also keeps a Resources index above its tree). MeasureReport
  is one thing, not two: it reads the CQL evaluation's reports when the session
  has them, and the dataset's own MeasureReport resources only when the CQL
  output is absent — and the choice says which source it will use.
- **Cached generation.** A part whose input did not change is not regenerated:
  edit one View's `where` clause and only that View is generated again. The
  run report says what was reused and what was regenerated, and every View is
  still confirmed present in the engine before a Query runs. The cache key
  covers the wheel version and the engine, so a new engine or a new wheel can
  never be served a stale statement.
- **Three browser demos that shipped broken in 0.0.27 are fixed.** The CQL
  Clinic, the Viewing Room and the CQL Cleanroom on fhir4ds.com asked for a
  wheel filename that the deployed snapshot did not contain, so every visit
  ended in `zipfile.BadZipFile: File is not a zip file`. The apps are now
  rebuilt together with the wheel, and a check reads the committed snapshots
  and refuses one whose worker references a wheel that is not present, or an
  app snapshot whose wheel does not contain the shared Views-and-Queries pane.

### What changed for you in this release

Three things are worth knowing before you open the apps, because two of them are
a capability change and not an addition:

- **The ViewDefinition form editor is retired.** A View — including
  `MeasureReportPopulations` — is now edited as JSON in the shared pane (the
  **SQL | JSON** switch), in both apps. The View's Raw ⇄ Form button, the guarded
  flip and the per-column form rows are gone; the JSON is the View. Validation is
  the same as before: an edit that is not a readable View stays in the editor with
  the reason until it is fixed or explicitly discarded.
- **A View or Query run shows at most 5,000 rows, ten to a page.** The cap still
  says so in a warning above the rows (`Showing the first 5000 rows; the result
  is larger.`) and the run's status line still counts what came back; the rows are
  now **paged**, exactly like the CQL evaluation and measure tables: `first` /
  `prev` / `next` / `last`, `1–10 of 1,461` and `page 1 of 147`, and Home/End plus
  the arrow keys while the pager has focus. The page size is the same number in
  both sections (`RESULT_PAGE_SIZE`, 10 rows), so a result reads the same wherever
  you see it. Paging is a view of the rows the run returned — nothing is
  re-queried, and a result with one page says `page 1 of 1` with every control
  disabled.
- **The CQL Cleanroom's canvas IS the Viewing Room's right pane.** It is one
  shared surface, not two look-alikes: the same editor for SQL and JSON, the same
  dependency chips and picker, the same results table, SQL tab with *How this
  ran*, and the same one-line status. What differs is only where you pick a View
  or Query — tabs at the top of the pane in the Viewing Room, two flat lists in
  the Cleanroom's left drawer — and the Cleanroom's own per-View
  *Reads* choice (dataset or MeasureReports).

### Upgrading a saved CQL Cleanroom workspace

A saved workspace used to hold one or more saved Views-and-Queries documents.
It now holds **one**: opening an older workspace folds its saved ViewDefinitions
into Views of the one set (a View that is already there is reused, not
duplicated) and combines several saved documents when their names allow it —
names are the table names a Query reads, so two documents that use the same name
cannot be combined.

When documents cannot be combined, **the first is kept and the others are kept
aside for you — dropped from the canvas, but not deleted.** The drawer says
which ones, once, with a *Dismiss* button and, under *Show the kept-aside View
or Query*, each one's JSON verbatim and a *Copy* button, so you can paste it
back as a View or Query at any time. A document that no longer parses, and an
entry that is not a View at all, are kept aside the same way. The kept-aside
documents are part of the workspace: they survive reloads, an autosave never
removes them, and an exported workspace zip carries them. The workspace format
version is 9.

The disclosure also appears once in the status bar, at the bottom of the app, so
it is not only in the Views drawer: a user who works in the CQL editor sees that
something was set aside, and where.

### Python additions

- `fhir4ds.sqlquery.plan_sqlquery_parts(library, dependencies, *, parts,
  source_table=...)` plans part of a SQLQuery Library — the top-level
  `relatedArtifact` entries by index and/or the `"query"` — with the same
  parsing, validation, cycle detection and typed errors as `plan_sqlquery`. It
  returns `{"views": [...], "sql": ..., "lint": ...}`; each view carries
  `label`, `resource`, `sql`, `create_sql`, `drop_sql` and `columns_sql`.
  `plan_sqlquery` now returns the same structured `views[]` beside `ddl`.
- `SQLQueryMaterializationError.for_view(label, resource, cause)` is the one
  error format for a failed `CREATE VIEW`; it names the label and the canonical.

### Breaking changes

- **Labels are unique across the whole plan, and the comparison ignores case.**
  A Library whose `relatedArtifact` entries repeat a `label` is rejected with
  `SQLQueryValidationError` (naming the label and both indexes); so is a label
  that two different Libraries in one dependency graph claim for different
  resources (naming both Libraries and both canonicals). Earlier versions
  accepted them and silently let the last view replace the first. A nested
  SQLView may reuse an outer label only when it names the SAME canonical.
  Labels compare the way SQL resolves an identifier, so `Pats` and `pats` are
  one table: give each View and Query its own label, in a distinct spelling.
  If you relied on the old behaviour, rename one of them.

### Not in this release

- Parameters are not accepted in the browser apps' Views and Queries (a typed
  rejection); desktop `SQLQueryRunner` parameter binding is unchanged.
- An exported Bundle is not accepted directly by the desktop one-liner
  `fhir4ds.run_sql(conn, bundle)`: load the entry Library and pass it with a
  resolver for its dependencies, which works today.
- At a window height of about 720 px the CQL Cleanroom's code-and-results area
  is tight: its code editor and results sit at their minimum sizes until you
  drag the console away or make the window taller.

### Known issues

- When the document is not a set of Views and Queries (for example, pasted text
  that is neither a View nor a compose document), the notice above the table
  names the View or Query of the previous run in its heading. The message
  itself is correct.
- In the Viewing Room the tab strip does not move with the arrow
  keys; use Tab. (In the CQL Cleanroom the Views and Queries are a list: the
  arrow keys move between them.)
- After *Add Query…*, keyboard focus returns to the `+` button rather than to
  the new View or Query.

### Conformance

Official conformance **3377/3384** — ViewDefinition 144/144, FHIRPath
1038/1038, CQL 2036/2043 (the seven documented pre-existing cells, described
under 0.0.27), DQM QI-Core 2025 **47/47** measures (11,762 cells), DQM US-Core
2025 **74/74** measures (22,145 cells), OMOP 38/38. All six bundled C++
extensions — cql and fhirpath for DuckDB 1.5.5, 1.5.6 and 2.0.0 — are stamped
and verify.

### Upgrade

```
pip install --upgrade fhir4ds-v2==0.0.28
```

## Version 0.0.27
*November 2026*

### Highlights

- **Cross-patient isolation and query-source correctness.** A two-day sweep of
  silent cross-patient defects closed the whole family: a query alias bound to a
  nested query's value now names the element rather than the row (so an outer
  `where` that reads the context resource resolves correctly); every per-patient
  source of a multi-source query is tied to ONE patient; a list operator's
  inline query source is correlated to the patient instead of every patient's
  rows; a list-typed parameter used as a query source binds its alias per
  ELEMENT; and a define whose body is a single-valued navigation is now
  translated *as that navigation* at every reference site rather than as the
  stored one-row list. Each fix ships with a multi-patient fixture that asserts
  the EXCLUDED values as well as the included ones — the referee the DQM
  fixtures structurally cannot be (they use one patient per case).
- **List, de-duplication and order determinism.** A define denotes one value, so
  its materialized list is now evaluated ONCE and shared by every consumer
  (positional consumers used to disagree in up to 80 of 120 executions at the
  default thread count); the dedup macro binds its argument once instead of
  re-evaluating it inside its own subqueries (that copy could be a permutation
  of itself); and an implicit `return` de-duplicates for every query-form
  definition, per CQL 1.5 §Query.
- **Aggregate correctness.** An aggregate over an element-rows define reads its
  numbers rather than its text (`Min`/`Max` used to answer `'120'` and `'80'`,
  lexicographically, on BOTH engines); a Quantity aggregate compared to a
  Quantity literal is unit-aware in both spellings (inline and through a define
  alias, which used to answer FALSE silently); and a supplied `List<Integer>`
  is no longer coerced into an interval pair.
- **A harness that cannot lie.** `LOAD` of an extension bundle is permanent per
  resolved path, so the per-call bundle copies in the test harness leaked
  ~11 mappings and ~40 MB per connection until a sweep stalled at 85 % and read
  as a timeout. Bundles are now staged once per process, a stalled run NAMES the
  test it is stuck in (banner after 120 s, abort with exit 66 after an hour), and
  the CQL conformance runner hard-fails on a missing/empty/short corpus instead
  of printing an error and passing on a stale report.

### Breaking changes

None. There are no API breaks in this release.

### Conformance

Official conformance **3377/3384** — ViewDefinition 144/144, FHIRPath
1038/1038, CQL 2036/2043 (the seven documented pre-existing cells), DQM
qi-core-2025 **47/47**, DQM us-core-2025 **74/74**, OMOP 38/38. Integration tree
runs in ONE process per half: `test_[a-l]*` and `test_[m-z]*`, 0 failures.

### Known issues

- **`medterm4ds` bumped to `>=0.0.15,<0.0.16`** (both the `terminology` and
  `ner` extras). 0.0.15 adds the opt-in `MEDTERM4DS_NATIVE_THREADS` pin, allows
  transformers 5.x, and fixes an env-var class that lands on this boundary: a
  blank `MEDTERM4DS_*`/`HF_TOKEN` value now reads as unset, and an interrupted
  refresh or a failed cache/schema build no longer leaves a half-built state
  reported as current. Re-verified on the bump: the five symbols the in-process
  adapter binds, and live `expand` (748 SNOMED codes), `expand_intensional`
  (with `compose.exclude` honoured), `search_text` lexical/hybrid and
  `search_batch`. `medterm4ds 0.0.15` is published on PyPI and both extras
  install from the index: `[terminology]` brings the service client and the
  in-process engine, `[ner]` additionally brings the ML runtime. Expansion and
  **lexical** search work on `[terminology]` alone; **hybrid/semantic** search
  needs the `[ner]` stack, which the endpoint names when it is missing.
- Cyclic define references (`define A: Max(B)` / `define B: Max(A)`) raise
  `RecursionError` instead of a typed translation error (pre-existing).
- **Seven CQL conformance cells remain open, and none of them is a value the
  engine computes incorrectly.** The conformance run now reports what the rate is
  made of instead of leaving a bare number, and the seven split cleanly:

  - **Four** are fixtures written against **earlier CQL versions** (pinned at
    `version="1.0"`/`"1.4"`) whose expected values the language itself later
    changed — the uncertain-duration lower bound and the rule that seconds and
    milliseconds are compared as a single decimal precision. This engine
    implements the current rules; the fixtures in the vendored test corpus
    predate their correction upstream.

  - **Three** request that the translator **reject** an ill-typed call at
    compile time (`~` between two tuples of different types, and `!~` on an
    untyped `null`). This engine evaluates them instead — the permissive reading
    — and answers `false`.

  Neither group affects a measure result. The four are conformance expressions
  that appear in no measure at all, and across the 415 CQL libraries of the two
  gated measure suites there is not one `~` between tuples and not one
  `null ~ null`, so the permissive reading never fires on real measure logic.

### Upgrade

```
pip install --upgrade fhir4ds-v2==0.0.27
```

## Version 0.0.26
*November 2026*

### Highlights

- **CQL 2.0 translation campaign.** The translator now accepts the CQL 2.0
  grammar surface: new directives and parameter/code-system declaration
  clauses, `Head(list, n)` / `Tail(list, n)` / `Slice` list operators
  (correctly typed as stored lists through alias consumers), and the
  `repeatAll()` FHIRPath projection. The WASM translate-execute gate is
  fully green for the first time, and native DOUBLE-overload
  predecessor/successor now implement the CQL 2.0 precision-based decimal
  step on every engine.
- **PIQI data-quality framework** (`fhir4ds.piqi`). The published PIQI
  standard — HDQT taxonomy, SAM checks, weighted rubrics, PIQI-Index
  scorecards — implemented on ViewDefinition + SQLQuery: 10 data-class
  views, 64 SAM instances with prerequisite chains, a packaged sample
  rubric, parameterized SAMs (regex / allowed-list) bound through prepared
  statements, and terminology SAMs that resolve against the local ValueSet
  cache or a terminology endpoint and return an explicit
  *could not assess* when neither is available. See the new
  [PIQI guide](/docs/user-guide/quality/piqi/).
- **Realism harness** (`fhir4ds.realism`). Deterministic corpus generation
  for testing identity pipelines at scale: realisticized synthetic
  populations, seeded corruption profiles (name typos, transliterations,
  DOB shifts, duplicate injection) and a MIMIC-IV demo fetch script — the
  same machinery that calibrated the matching benchmarks.
- **Name-embedding matching rules adopted.** A purpose-trained char-level
  name embedding (~85k params, pure-NumPy inference, hash-pinned artifact)
  closes the transliteration gap the fuzzy comparators cannot see
  (Mohammed → Muhummad, DL ≥ 2): on a transliteration-heavy held-out set,
  **recall rises 0.05 → 0.71** while the ONC real-corpus gate holds
  **precision at 1.0000 with zero new false positives** (recall
  0.9380 → 0.9394). Rules are additive and degrade to exact Category-1
  behavior when the artifact is absent. See the new
  [Patient Matching guide](/docs/user-guide/matching/patient-matching/).
- **Matching & deduplication hardened**: enforced approval thresholds with
  independent-field corroboration for identity entities (CR-002),
  veto-constrained single-encounter merging (CR-003), the three-tier
  code-fallback cascade with a deterministic curation queue, duplicate-id
  corpus collapse, and falsy-master cross-patient merge guards. See the new
  the Resource Dedup module.
- **~75 QA fixes across the stack** from the 15-domain × 3-personality
  evolution campaign (1 CRITICAL: an exponential scan in
  `fhirpath_is_valid` that could hang DuckDB on ≥20-operator arithmetic
  chains; 12 HIGH including silent wrong-True measure populations, corpus
  cross-patient count leaks, and an ingest crash class; ~45 MEDIUM), plus
  exact-decimal serialization parity (py + native) and a 1-ulp
  duration-quantity compare fix from the focused code review.
- **All six native extension bundles** (fhirpath + cql × DuckDB 1.5.5 /
  1.5.6 / 2.0.0) rebuilt where C++ changed and stamp-verified; DuckDB 2.0
  remains the default on Python ≥ 3.11 installs.

### Breaking changes

- None at the public API level. New packages (`fhir4ds.piqi`,
  `fhir4ds.realism`) and the matching embedding rules are additive; the
  embedding rules are on by default and can be pinned off per call with
  `match_patient(..., use_embedding=False)`.

### Conformance

ViewDefinition 144/144 · FHIRPath 1038/1038 · CQL 2029/2037 · DQM QI-Core
2025 **47/47 PERFECT** · DQM US-Core 2025 **73/73 PERFECT** · OMOP 38/38 —
**3369/3377** overall (the 8 CQL gaps are the documented upstream fixture
ceiling).

### Known issues

- **medterm4ds publish sequencing**: the `[terminology]` and `[ner]` extras
  pin `medterm4ds>=0.0.14,<0.0.15`, which is not yet on PyPI at release
  time — those extras become installable the moment medterm4ds 0.0.14
  publishes (planned immediately after this release). Core
  `pip install fhir4ds-v2` is unaffected.
- The upstream FHIRPath fixture exclusions documented under 0.0.24 remain.

### Upgrade

`pip install fhir4ds-v2==0.0.26`. Python ≥ 3.11 installs continue to get
DuckDB 2.0.x by default; Python 3.10 keeps the 1.5.x line, and
`[duckdb1]` / `[duckdb2]` remain the explicit pins.

## Version 0.0.25
*November 2026*

### Highlights

- **Packaging improvements**: the optional `[duckdb2]` extra now installs
  cleanly, and — new installs on **Python ≥ 3.11 now default to DuckDB
  2.0.x**, the engine our benchmarks recommend (~10× faster at population
  scale, with the automatic `delim_join_as_cte=false` planner tuning).
  Python 3.10 installs keep the 1.5.x line (2.x wheels are cp311+ only),
  and `[duckdb1]` remains the explicit way back to 1.5.x. The `fhir4ds`
  console script now loads DQM backends lazily so it starts quickly on
  every install. Covered by new resolver, metadata and CLI smoke tests.
- **Typed errors at public boundaries + a frozen API contract.** The
  matching, operations, dedup and serve public surfaces raise documented
  typed exceptions (no raw `AttributeError`/`KeyError` leaks), and the
  exported API is pinned by contract tests so accidental surface changes
  fail CI.
- **FHIRPath engine fixes**: choice-stem navigation (`extension.value`,
  `Observation.value`) keeps runtime element typing from the model (so
  `is`/`ofType` work over choice stems), exported math helpers accept
  `decimal.Decimal` inputs, and the native raw-JSON fast paths shadow the
  full evaluator correctly (no more divergent fast-path results).
- **CQL interval parity re-landed**: `Interval[null, null] contains 5`,
  unbounded-interval equality, and `intervalEquals` now agree between the
  Python fallback and the native extension; list operators over `collapse`
  sources no longer binder-error (JSON-list coercion at the list-operator
  boundary).
- **ViewDefinition `integer64` columns work**: a declared `integer64` column
  with a present value no longer raises a spurious type-guard violation
  (the runtime guard now accepts integer-valued JSON numbers for the
  `integer64` declaration).
- **Patient matching & deduplication hardening**: the matching normalizer
  no longer crashes on non-dict records or non-string phone values; the
  dedup patient-reference anchor no longer substring-matches, malformed
  sentinel values no longer merge distinct patients, and mixed-precision
  FHIR Periods are no longer dropped from escalation windows.
- **Terminology docs corrected**: `terminology-service.md` now describes the
  real medterm4ds bound and the in-process intensional-expansion support.
- **All six native extension bundles** (fhirpath + cql × DuckDB 1.5.5 /
  1.5.6 / 2.0.0) rebuilt from one verified source tree and stamp-verified.

### Breaking changes

- **DuckDB default flip on Python ≥ 3.11**: upgrading on Python 3.11+
  moves installs to the DuckDB 2.0.x line (the benchmark-recommended
  engine; the correct native extension loads automatically). To stay on
  1.5.x, install with the `[duckdb1]` extra. Python 3.10 installs are
  unaffected.

### Conformance

ViewDefinition 144/144 · FHIRPath 1038/1038 · CQL 2029/2037 · DQM QI-Core
2025 **47/47 PERFECT** · DQM US-Core 2025 **73/73 PERFECT** · OMOP 38/38 —
**3369/3377** overall.

### Known issues

- The upstream FHIRPath `isSemanticChecks`/`documentFunctions` fixture
  exclusions documented under 0.0.24 remain.

### Upgrade

`pip install fhir4ds-v2==0.0.25`. On Python ≥ 3.11 this now installs
DuckDB 2.0.x by default (~10× faster at population scale, with the
automatic planner tuning); Python 3.10 keeps DuckDB 1.5.x. All of
DuckDB 1.5.5 → 2.0.0 are supported and the correct native extension
loads automatically. To pin 1.5.x on Python 3.11+:
`pip install 'fhir4ds-v2[duckdb1]'`.

## Version 0.0.24
*November 2026*

### Highlights

- **Upstream FHIRPath R4 corpus refresh — 935 → 1,191 official tests.** The
  bundled conformance corpus was synced with the upstream `tests-fhir-r4.xml`
  (+256 tests) and **49 core semantic gaps** were closed **in both engines**
  (native C++ and Python fallback) in the same pass. The new FHIRPath
  conformance baseline is **1038/1038**, and the master gate rises to
  **3046/3046**.
- **Dual-engine semantics aligned with the refreshed corpus**: complex-vs-
  primitive equality, `~` on incomparable quantities, calendar-year ordering,
  `hasValue()` on complex objects, `join()` strictness, strict `\u` string
  escapes, and exact E-notation Decimal boundaries (half-unit
  `0.5 × 10^exponent`) all now match the official fixtures on both engines.
- **Model-typed temporal FHIR fields** (`valueTime`, `valueDate`,
  `effectiveDateTime`, …) now compare as their FHIR type on both engines —
  previously the native engine treated them as plain strings for ordering
  and some equality dispatch sites.
- **CQL translation fixes**: stored-list defines used as query sources now
  unnest per element (a `where` clause no longer compares the whole list),
  and interval/quantity operators over query-alias elements route by element
  type (unit-aware `2000 'mg' = 2 'g'` inside `where`).
- **All three fhirpath native ABI slots** (DuckDB 1.5.5 / 1.5.6 / 2.0.0) are
  rebuilt from one verified source tree; the wheel ships six stamped
  binaries.

### Breaking changes

- None at the public API level. Behavior changes are conformance-driven:
  strict `\uXXXX` escape validation now raises on malformed escapes
  (previously the backslash was silently dropped), and `join()` rejects
  non-String items per the spec ("takes a collection of strings").

### Conformance

ViewDefinition 144/144 · FHIRPath **1038/1038** (new baseline) · CQL
1706/1706 · DQM QI-Core 2025 47/47 · DQM US-Core 2025 73/73 · OMOP 38/38 —
**3046/3046** overall.

### Known issues

- The upstream `isSemanticChecks` fixture group (38 tests) is excluded as a
  named deferred gap — it requires static-typing engine features that are
  not yet implemented; `documentFunctions` (115 tests) is excluded as a
  non-FHIRPath custom upstream group. Both are documented in the corpus
  runner.
- `distinct()`/`subsetOf()` over model-typed temporal fields still compare
  lexically on the native engine (fixture-unpinned; same-family follow-up).

### Upgrade

`pip install fhir4ds-v2==0.0.24`. DuckDB 1.5.5 → 2.0.0 are supported; the
correct native extension for your DuckDB version loads automatically.

## Version 0.0.23
*November 2026*

### Highlights

- **Both DQM suites are now part of the release gate.** QI-Core 2025 passes
  **47/47** and US-Core 2025 passes **73/73**, alongside ViewDefinition
  144/144, FHIRPath 935/935, CQL 1706/1706 and OMOP 38/38 — **2943/2943**
  overall. A single DQM suite per release could not catch a regression that
  affected only one measure corpus.
- **ValueSet expansion follows FHIR R4 shape**: nested
  `expansion.contains.contains` is walked recursively, `compose.exclude` is
  honored, and a ValueSet that ships an `expansion` no longer has its
  `compose` re-resolved against the terminology service. Code extraction
  moved into one shared module (`fhir4ds.cql.valueset_codes`) that the
  loader, the dependency resolver, and both terminology adapters all call,
  so the four surfaces can no longer disagree about which codes a ValueSet
  contains.
- **ValueSet membership works on the Python fallback engine.** The membership
  UDF captured the cache when its factory ran, but the UDF is registered once
  per connection — so every ValueSet loaded *after* registration was
  invisible and membership answered `NULL` instead of `true`. It now reads
  the cache live.
- **`FHIR4DS_REQUIRE_CPP=1` is strict.** On a DuckDB line with no matching
  extension build, asking for native engines was silently downgraded to the
  Python fallback; both extensions now fail loudly instead. The documented
  environment switches gained a user-facing section in the engine guide.
- **`fhir4ds serve` rejects unknown resource types.** `POST /NotAResourceType`
  answered `201` and persisted the row (inside bundles too); resource types
  are a closed set and now answer `400 not-supported`.
- **ViewDefinition root joins**: `right` and `full` joins preserve their
  unmatched rows again — the root resource-type restriction had been applied
  as a row predicate, which is always false for a join-preserved `NULL` side,
  so both degraded to inner joins. Select-level `where` also routes
  join-prefixed paths now, matching root `where`.
- **Loading robustness**: `FileSystemSource` accepts legal id-less raw
  documents (FHIR `Resource.id` is `0..1`), and malformed documents raise a
  typed error naming the accepted shapes instead of leaking a DuckDB binder
  message. ValueSet extraction errors carry `valuesets[i] (url=...)`
  attribution, and one malformed ValueSet file no longer aborts corpus
  indexing unattributed.

### Scale

- The ValueSet expansion walk is iterative: deeply nested expansions no
  longer raise a raw `RecursionError` around 1000 levels of nesting.
- `load_valuesets` refreshes only the URLs it just loaded instead of
  rebuilding the whole cache on every call (273 ms → 8 ms at 200k cached
  codes).

### Website / demos

- wasm-demo, cql-clinic, cql-cleanroom, viewing-room, bulk-publisher and the
  auto-coding demo all run on the 0.0.23 wheel.

### Breaking changes

- None to the Python or SQL API.
- **Dependency note**: `[terminology]` and `[ner]` both pin
  `medterm4ds>=0.0.12,<0.0.13`. The extras previously pinned *disjoint* bounds
  (`<0.0.11` and `<0.0.10`), so requesting both together could never resolve —
  they are now composable, and both resolve against PyPI since medterm4ds
  0.0.12 published on 2026-11-13.

### Conformance

- Full conformance suite: **2943/2943** (ViewDefinition 144, FHIRPath 935,
  CQL 1706, DQM QI-Core 2025 47, DQM US-Core 2025 73, OMOP 38).

### Known issues

- Carried from 0.0.22: audit evidence findings for where-filtered retrieves
  are retrieve-level — they list every candidate resource examined, including
  ones that did not satisfy the filter. Result values remain correct.
- Pre-existing, unrelated to this release: one unit test in
  `fhir4ds/cql/tests/unit/test_sql_optimization.py` asserts an unwrapped
  interval low bound while the generator deliberately emits
  `COALESCE(bound, sentinel)` (a 0.0.7 correctness fix).

### Upgrade

- `pip install fhir4ds-v2==0.0.23` — no migration steps.

## Version 0.0.22
*November 2026*

### Highlights

- **Auto-Coding that actually codes** (`fhir4ds.cql.loader.AutoCoder`): the
  shipped in-process terminology adapter now routes to medterm4ds's scored
  search engine (`services.search`) with `searchMode` honored — results carry
  real `score`/`match_grade` values the AutoCoder threshold can act on
  (previously every in-process result graded `ambiguous` at 0.0 and the
  default threshold silently dropped everything). The HTTP search-mode
  contract is regression-tested against the sidecar.
- **One analytics entry point** (`fhir4ds.run_sql`): a single dispatcher for
  the SQL-on-FHIR Analytics Layer — pass a SQLQuery/SQLView Library, a
  ViewDefinition, or a composition manifest path and it routes to the right
  runner. Ships with a static SQL dialect linter
  (`fhir4ds.sqlquery.lint_sql_body`) that flags common non-DuckDB syntax
  (T-SQL `TOP`/`ISNULL`, MySQL backticks/`LIMIT o,c`, Oracle `NVL`/`ROWNUM`,
  Postgres `DISTINCT ON`, ...) before execution.
- **Notes pipeline family-history support**: `NotesPipelineConfig.
  include_family` forwards to both extraction paths (local `medterm4ds.
  extract` and sidecar `$extract?includeFamily=`), so family-history
  concepts are reachable at all — medterm4ds excludes them by default, and
  client-side filtering alone could never surface them.
- **CQL translator**: static scalar-literal defines referenced by alias
  (`define S: 'hello'; define T: S`) no longer Binder-error — library
  constants inline at reference sites, mirroring the clinical/temporal
  inlining doctrines. Message severities written as define references
  correctly reach `CQLMessage` (runtime Error severity stops evaluation).
- **AutoCoder config validation**: `search_mode` and `min_match_grade` are
  enum-validated at construction (a typo now fails fast instead of silently
  returning empty results).
- **Build integrity**: the wheel build hook now pins the default extension
  slots to the pyproject duckdb version floor — a stray newer-ABI build in
  the tree can no longer silently ship an unloadable default binary.

### Website / demos

- The NLP example's Auto-Coding demo runs on the 0.0.22 wheel with the
  workaround-free worker; the demo's wheel discovery handles HTML-escaped
  directory listings.
- Bulk-publisher, wasm-demo, cql-clinic, cql-cleanroom, and viewing-room
  apps all carry the 0.0.22 wheel.

### Breaking changes

- None.

### Conformance

- Full conformance suite: **2870/2870** (ViewDefinition 144, FHIRPath 935,
  CQL 1706, DQM 47, OMOP 38).

### Known issues

- Audit evidence findings for where-filtered retrieves are retrieve-level:
  they list every candidate resource examined, including ones that did not
  satisfy the filter (result values remain correct). Per-finding
  qualification metadata is planned.

### Upgrade

- `pip install fhir4ds-v2==0.0.22` — no migration steps.

## Version 0.0.21
*November 2026*

### Highlights

- **FHIR R4 REST write surface, hardened**: boot-time dataset rehydration
  (original version ids, tombstones, served definitions, and write keys all
  come back after a restart), two-tier API keys with runtime rotation
  persisted to the dataset, request caps (10 MB body / 413, 30 s query
  timeout / 408 with watchdog interrupt, bounded wait queue / 503, row caps),
  query-string operation parameters, and configurable CORS.
- **Self-hosted API docs**: every `fhir4ds serve` instance now ships
  executable same-origin documentation at `/api-docs`.
- **Durability fixes** (QA campaign): one corrupt parquet part no longer
  discards the whole dataset on restart (per-part restore, surfaced on
  `/health`); overlapping parts can never double-restore a version; a lying
  `Content-Length` can no longer bypass the body cap; dataset-provided keys
  are validated like runtime-added keys.
- **FHIR conformance**: `Location` headers now carry the
  `/{type}/{id}/_history/{vid}` form on create/update and in transaction
  bundle responses; unknown operation parameters in the query string are a
  400 naming the supported set (matching the body path), not silently ignored.
- **Packaging**: `fhir4ds.serve` and `fhir4ds.sqlquery` version constants
  join the release-consistency set; importing the serve app without the
  `[serve]` extra raises an actionable error naming the install command.

### Breaking changes

- None. (Unknown query-string operation parameters that were previously
  ignored now return 400 — see highlights; anything relying on the old
  silent-ignore behavior should drop the extra parameters.)

### Conformance

- 2870/2870 (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47/47,
  OMOP Mapping 38).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.21
```

## Version 0.0.20
*November 2026*

The performance + serve release: compile-to-SQL measure execution
optimized end to end, a native FHIR serve layer, and DuckDB 1.5.6
support.

### Highlights

- **Measure-execution optimizations (Phase 1 + 2)**: shared
  per-resourceType retrieve CTEs (`AS MATERIALIZED`, one base scan per
  type instead of one per CQL define — CMS130 scans 43→10), the
  `_patients` CTE rebuilt as a single Patient scan, `in_valueset`
  global-mutex serialization fixed in the C++ extension (8.3x on that
  hot path), and conditional CTE materialization by reference count.
  Measured on the 5,000-patient Synthea rung (dual-version retest,
  `benchmarks/scaling/`): CMS130 −79% (DuckDB 1.5.5) / −98% (2.0.0),
  CMS68 −91%/−95%, CMS2 −71% on 1.5.5; scan amplification 42x→9x;
  peak RSS 43.9 GB → 16–20 GB. All 27 measure/rung cells
  population-identical to baseline.
- **DuckDB 1.5.6 support**: 1.5.6 breaks the 1.5.5 extension ABI, so
  the wheel now bundles THREE binaries per extension — v1.5.5, v1.5.6
  (`.duckdb156_extension`), and v2.0 (`.duckdb2_extension`). The
  loader picks by runtime version (patch-aware on the 1.5 line), so a
  plain `pip install fhir4ds` resolving duckdb 1.5.6 loads the native
  C++ engine instead of silently falling back to Python UDFs. Base pin
  stays `>=1.5.5,<2`; **experimental** DuckDB 2.0.0 support is
  available via the `[duckdb2]` opt-in extra.
- **FHIR serve layer** (`fhir4ds.serve`, phases 1–3): a native FHIR R4
  HTTP surface — search, $cql facade, library/viewdefinition
  endpoints, typed search, conditional create/update, FHIR-native
  writes with an append-only publish store, and a container image
  (`deploy/docker/fhir4ds-serve`). 227+ serve tests; seven independent
  review findings landed with failing-first tests.
- **VD form editor** (cleanroom): guarded Form ⇄ Raw editing for
  ViewDefinitions — unsupported fields flagged, never dropped.
- **Terminology provenance**: medterm4ds pin 0.0.7→0.0.8 (licensing/
  canonical release; integration surfaces unchanged, re-verified). New
  provenance rule: in-process terminology search pins
  `MEDTERM4DS_LAYOUT=terminology` so serving always binds the
  HuggingFace `fhir4ds/terminology` release when cached — no silent
  fallback to stale legacy caches.
- **QA**: full 12-domain × 3-personality evolution pass (zero engine
  defects; all findings traced to probe-authoring vs pinned doctrine),
  plus a structural-cost benchmark suite (`benchmarks/scaling/`) with
  EXPLAIN ANALYZE attribution and ranked optimization candidates.

### Breaking changes

None.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.20
```

For experimental DuckDB 2.0.0 support: `pip install
'fhir4ds-v2[duckdb2]'`. The base DuckDB pin stays `>=1.5.5,<2`
(*correction, 0.0.25 QA: with that base pin the one-line
`[duckdb2]` install only resolves from 0.0.25 onward, which scopes
the base pin with `; extra != 'duckdb2'`; on 0.0.20–0.0.24 use
`pip install fhir4ds-v2 && pip install --upgrade 'duckdb>=2.0.0,<2.1'`.
See the installation guide's "DuckDB 2.0" section.*).

---

## Version 0.0.19
*October 2026*

The OMOP release: FHIR R4 → OMOP CDM v5.5 through standard SQL-on-FHIR
artifacts only.

### Highlights

- **OMOP CDM v5.5 mapping library** (`fhir4ds.viewdef.resources.omop`):
  9 CDM tables (person, visit_occurrence, condition_occurrence,
  procedure_occurrence, drug_exposure, device_exposure,
  measurement/observation value-type split, death). Each table is two
  standard artifacts — a `<table>-source-view.json` reshape (source
  columns only, no joins) and a `sqlqueries/<table>-omop.json` SQLQuery
  that joins the flattened ConceptMap, applies concept-0 defaults,
  assigns stable positive 63-bit integer keys, and (for drug_exposure)
  unions the five FHIR medication resource types. Coding precedence
  (SNOMED > ICD-10, LOINC > SNOMED, RxNorm > first coding) lives in the
  reshape; the query joins on the staged `source_code`/`source_system`.
- **SQLQuery composition steps**: `manifest.sql_queries` maps a table to
  a FHIR Library of type `sql-query`; the composition runner materializes
  its decoded SQL after the views it reads (dependencies inferred from
  `<schema>.<view>` references in the SQL text). `projections`/`unions`
  manifest blocks are retired — a table owns its own shaping. The
  ViewDefinition `joins` extension remains supported but the library no
  longer uses it.
- **One ConceptMap, 108,683 mappings** on the demo dataset
  ([fhir4ds/omop-demo](https://huggingface.co/datasets/fhir4ds/omop-demo),
  25-patient Synthea cohort): RxNorm (all product-level classes), CVX,
  and gender/encounter-class supplements — 1,143/1,143 RxCUIs and
  318/318 immunizations resolve, zero NULL concept ids.
- **Reference normalization**: bundle-local `urn:uuid:` references (the
  only form in Synthea's NDJSON) normalize to the target resource id
  alongside `Patient/{id}` and absolute URLs, so event-table foreign keys
  actually join person (was 0/1,461). Also fixed: the old key projection
  hashed NULL into a fabricated key (`hash(NULL)` is a constant);
  optional foreign keys now stay NULL. Referential integrity is now
  checked for every event table in conformance.
- **Pipelined unnest lowering**: `forEach` computes each array once per
  parent row and expands it in a pipelined subquery chain (no more
  correlated LATERAL joins) — a 5,000 × 100-element ConceptMap-shaped
  payload went 3.94 s / 4.9 GB → 0.05 s / 220 MB; previously-OOM'ing
  50,000-row and nested cases complete in under half a second.
  Monolithic 100k-element maps are the recommended shape (chunking
  retired).
- **Viewing Room**: five OMOP samples mirroring the library — Person
  (ViewDef), Person (SQLQuery), Encounters (SQLQuery), Medications
  (ViewDef), and Medications (SQLQuery: 5 arms unioned, mapped, keyed —
  1,461 rows over live Hugging Face data). The Browse tab renders
  100k+-element resources smoothly (paged JSON trees, lazy groups), and
  BIGINT-safe serialization keeps 63-bit keys exact in the browser.
- **Docs**: new **FHIR → OMOP** step-by-step walkthrough
  ([/docs/examples/fhir-to-omop/](/docs/examples/fhir-to-omop/)) —
  reshape → translate → compose, with real cohort data and the demo
  embedded; OMOP notebook in the Examples gallery (Colab); user-guide
  mapping page updated to the SQLQuery architecture.
- **medterm4ds 0.0.7** dependency (core and `[extraction]` extras, the
  Athena-complete pin): the terminology integration was re-verified
  deliberately — in-process adapter suite, notes pipeline + autocoding
  units, and the expansion/search contracts against the published 0.0.7.

### Breaking changes

None.

### Conformance

**2,870/2,870** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47),
with the sectioned OMOP suite grown to 38 checks (schema, required,
grain incl. per-table referential integrity, mapping, vd-conformance).

### Benchmarks (demo scale)

VD generation ~200 ms; composition ~450 ms flat from 10 to 2,000 staged
resources; the unnest fix above is the headline perf change. Browser:
1,461-row drug_exposure over the full ConceptMap executes in ~2.5 s in
DuckDB-WASM.

### Sources & attribution

Field mappings mined from the OMOP-on-FHIR v5.4-R4 project with
per-file attribution; the v5.5 delta (optional fields only) and the
v5.4 variant are documented in the library manifest. Vocabulary data
from OHDSI Athena (pinned snapshot).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.19
```

---

## Version 0.0.18
*October 2026*

Version 0.0.18 is the **engine + platform** release that grew out of the
CQL Cleanroom campaign. The translator gains deterministic definition
ordering and patient-property evidence leaves; the operations layer and
dev server become thread-safe and warm-starting; the connected workbench
runs every evaluation path server-side; and the terminology integration
moves to **medterm4ds 0.0.5**.

### Highlights

#### CQL translator

- Definitions are **topologically sorted** (Kahn's algorithm) before
  translation, so forward references and out-of-order dependents no longer
  break translation.
- **Context-patient audit leaves**: patient-property lineage is exported
  from the translator (`patient_property_defs`) and consumed by
  `explain_patient`, so evidence for age-derived defines
  (`AgeInYearsAt`/`CalculateAge*`, including `age in Interval[...]`
  membership comparisons) names the patient's `birthDate`, the derived
  value, and the threshold instead of reporting "no contributing
  resources".
- Numeric/embedded evidence leaves ride the same audit machinery through
  `audit_comparison`; the review-round merge blockers around the
  non-boolean leaf projection are fixed.

#### Cell editor definitions

- Cell markers accept quoted CQL define names with spaces
  (`[name: Initial Population]`), matching the engine's define grammar —
  cell labels, dependency graphs, and `// # %%` round-trips agree.

#### Operations layer

- A bounded **translation LRU cache** (keyed on library texts, audit mode,
  output columns, parameters, patient ids) makes repeat evaluations
  execute-only: ~3–6 s cold vs ~1 s warm on the CMS125 workspace.
- The dev server **warm-starts the primary library** at boot (translation
  and first execution) and after workspace switches / kernel restarts, so
  the first heartbeat is warm.

#### Dev server

- Kernel operations are serialized behind a re-entrant lock (DuckDB
  connections are not thread-safe), and superseded kernels are **retired
  rather than closed**, eliminating a use-after-close race on workspace
  switches.
- New/extended routes for the connected workbench: server-side parse
  (`/api/parse`), MeasureReport materialization from evaluation rows
  (`/api/measure/report-from-rows`), ViewDefinition flatten with explicit
  resources, and workspace folder browsing/saving for the File menu.
- Workspace discovery now ships library versions, ValueSet canonical URLs
  and versions, and ViewDefinition metadata; workspace `Parameters`
  defaults surface as bound values in the UI.
- Expected MeasureReports follow the `MeasureReport/<measure>/<case>.json`
  convention; the CMS125/CMS69 example workspaces use the official 2025
  eCQM test cases (66/66 matching expected results for CMS125), and the
  MADiE closure export was reworked for the canonical type-folder layout.

#### Terminology

- **medterm4ds 0.0.5** dependency (core and `[extraction]` extras). The
  in-process adapter and notes pipeline were re-verified against the new
  engine stack (LocalDuckDB hybrid serving); the fail-loud embedding-space
  / directory pin machinery is exercised by medterm4ds' own configuration.

#### WASM runtime parity

- `ToDate` is now a spec-aware **C++ extension scalar** with the same
  semantics as the desktop Python UDF: ISO date shapes are validated
  (month/day ranges, leap years) and datetime-shaped strings have their
  time portion dropped, always returning `VARCHAR` (NULL for invalid
  input). The browser previously used a `CAST(x AS DATE)` SQL macro,
  which returned `DATE` and broke generated population SQL with
  `Cannot mix values of type DATE and VARCHAR in CASE expression`
  (CMS125 dementia-medications CTE). The macro is removed; the C++
  scalar serves both the native and WebAssembly runtimes.
- The remaining conversion surface now has C++ mirrors for the no-Python
  runtime: `ToDateTime`, `ToTime`, `ToLong`, `ToRatio`, `ConvertsTo*`, and
  `CanConvertQuantity` (VARCHAR transport, null-resilient, spec-shaped).
  Pure-SQL macros `ToString`/`ToInteger`/`ToDecimal`/`ToBoolean`/
  `ConvertsToString` now carry the desktop bodies verbatim in the browser
  surface, and a three-way harness asserts **spec-expected vs desktop vs
  browser** (value + DuckDB type).

#### Cleanroom surfaces (web)

- Persistent footer status bar (workspace location, engine, save state,
  latest status/error, version) replaces header chips and top-of-page
  flashes; consistent spinner loading states.
- Nav restructure: Libraries · Value Sets · Config (Measure + Parameters) ·
  Test Cases · Expected · Views, with the primary library as the default
  section; version pills replace on-disk provenance chips.
- File menu redesign: Open File (MADiE package / test cases), Open
  Workspace (server folder picker), Recent Workspaces (pinned examples +
  last 10), Reset, Save Workspace (server folder in connected / download in
  standalone), Share — with a "Switching workspace…" overlay.
- Cells: one batch evaluation for Run All (composed library sliced per
  cell) and a Declarations card styled like the cell cards; console tabs
  use one "Results" vocabulary per surface; the measure funnel is limited
  to the measure's own populations.
- Standalone (WASM) parity with the connected workbench: cell runs carry
  `patient_id` so per-patient cell tables and the evidence drill-in work
  without a server; the in-browser evaluator, hover evaluation, and cell
  evidence receive the full include closure (no more "Could not resolve
  included library" on Run/hover/explain); view output shows real
  progress/diagnostics instead of a static hint; Reset Workspace is
  atomic (persists the clean demo snapshot immediately, reload-safe) and
  auto-cellify fires on buffer arrival only — typing no longer swaps the
  editor into cells mid-keystroke.
- All shipped WASM examples now run the same 0.0.18 build: cql-clinic
  (was 0.0.15, including a stale CQL extension binary) and viewing-room
  (was 0.0.17) upgraded alongside the cleanroom and playground.

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Known issues

- 21 deep-comparator SQL macros remain browser-gap allowlisted.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.18
```

---

## Version 0.0.17
*September 2026*

Version 0.0.17 ships the **CQL Cleanroom** — a fully browser-native CQL
workbench built on the operations layer. Every capability runs client-side:
Pyodide hosts the fhir4ds wheel for stateless operations (parse, translate,
validate), DuckDB-WASM executes the translated SQL, and the TS executor
emits schema:1 envelopes that are **field-for-field identical** to the CLI
and MCP adapters.

### Highlights

#### Operations layer (shared core)

- New capabilities: `validate_resource` (loader-identity validation —
  a resource that passes validation always loads cleanly) and
  `resource_schema` (FHIR R4 StructureDefinition-driven field metadata).
- `translate_cql` gains an audit-mode enum (`none` / `population` / `full`),
  `output_columns` aliasing, and `patient_ids` pushdown; results carry
  `column_types` CQL metadata.
- `parse_cql(include_ast=True)` exposes statement-level AST trees.
- New `compare_evidence` capability: strict evidence-payload diff with
  moved/added/removed/flipped classifications per patient and population.
- CLI `verify --evidence` / `--baseline` writes and compares evidence
  artifacts; MCP gains `compare_evidence_tool`.

#### CQL Cleanroom (web/cql-cleanroom)

- Monaco CQL editor with live diagnostics (markers from structured
  `Diagnostics.location`), parameter panel, and multi-library tabs with
  IndexedDB workspace persistence + zip export/import.
- Evaluation, test, and evidence panes over DuckDB-WASM: typed result
  tables, SQL viewer, test harness with failure reasons, patient
  drill-in with audit evidence, and population Sankey flows.
- Evidence compare mode (baseline paste vs. current explain) and share
  links (LZ-compressed URL fragments, ≤100 KB, never contain datasets).
- Resource Builder: schema-driven FHIR resource forms (8 types + raw JSON
  fallback) with validate-before-add gating and no-silent-data-loss edit
  round-trips.
- Visual algorithm editor v1: graph → CQL emitter with a parse round-trip
  guard before applying to the library.

#### Parity & verification

- Three-way capability matrix: CLI == MCP == browser envelopes on the
  shared fixture, for both `run_tests` and `compare_evidence`.
- Macro-sync contract test keeps the browser SQL macro surface in lockstep
  with the Python translator (`test_macro_sync.py`).

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Known issues

- 21 deep-comparator SQL macros remain browser-gap allowlisted
  (`BROWSER_MACRO_GAP_ALLOWLIST`); the visual editor canvas is a beta seam
  over the JSON graph editor.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.17
```

---

## Version 0.0.16
*September 2026*

Version 0.0.16 is the **CQL type system release**. A complete, authoritative
CQL type-inference layer (`TypeMapBuilder`) now runs after translation and
attaches typed metadata (`cql_type_ref`) to every library definition, and the
`$cql` facade serializer flips to a **metadata-first** contract: declared
types drive FHIR Parameters serialization, with runtime shape inference only
as a silent fallback for `Any` or a logged rescue when known metadata would
fail. Generated SQL is **byte-identical** to 0.0.15 across the 47-measure
DQM corpus — this is a metadata-only release.

### Highlights

#### Type system

- New `fhir4ds/cql/types/typeref.py` canonical `CQLTypeRef` representation
  (List/Interval/Tuple generics) shared by the translator and the FHIR
  facade; legacy stub modules removed.
- `TypeMapBuilder` (`fhir4ds/cql/translator/type_map.py`) types 70.3% of the
  1354 definitions in the DQM-47 corpus (952 non-Any); the remaining Any
  results are the documented gap backlog (Property/Query-heavy defines).
- Uncertainty-returning operators (`AgeIn*`, `duration/difference between`
  on imprecise operands) are deliberately typed `Any` so runtime interval
  results serialize correctly.

#### Facade (`$cql`)

- `CQLResultMetadata` fallback chain is now `cql_type_ref → cql_type →
  sql_result_type → Any`.
- Serializer trusts known metadata; rescue is failure-driven, recursive
  per-level, and logs a WARNING naming both types when it fires. Long
  values, empty-list/tuple extensions, and interval `part` shapes are
  unchanged.
- Rollback flag: `CQLServerConfig.metadata_first_serialization=False`
  restores the 0.0.15 value-first reconcile verbatim.

#### Consolidation

- The legacy `_infer_cql_type` is now a thin wrapper over a verbatim
  compatibility port (byte-exactness proven by a 1049-define snapshot
  diff); two duplicated helpers were deleted and their callers now share
  `type_map` module functions; a CI drift tripwire pins builder-vs-legacy
  equivalence on a shared corpus.

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.16
```

---

## Version 0.0.15
*September 2026*

Version 0.0.15 is the **DuckDB 1.5.5 reliability release**. The embedded
engine is upgraded from DuckDB 1.5.2 to **1.5.5** (native and WebAssembly
binaries rebuilt and redeployed in lockstep), and a full 36-iteration QA
campaign across all twelve product domains hardened the FHIRPath engine,
the CQL translator, ingestion, and the terminology surface.

### Highlights

#### Platform

- DuckDB upgraded 1.5.2 → 1.5.5 (wheel pin, native extensions,
  duckdb-wasm 1.33.1-dev64.0, submodule trees). Cloud credential options
  realigned to the DuckDB 1.5.x secret surface: S3/Azure/GCS snake_case
  aliases map to native option names, Azure service principals emit
  `PROVIDER service_principal`, and options removed upstream
  (`account_key`, `service_account_json`) now raise actionable errors.

#### FHIRPath engine (24 fixes, QA-001..QA-008)

- Native/fallback parity: Decimal-typed `0/1` booleans, empty-expression
  row resilience, metadata-gated temporal `+` concatenation, JSON
  cross-kind equality (object/array vs scalar → empty), minute-precision
  DateTime ± minutes arithmetic, temporal typing of arithmetic results
  (`(@2016-02-29 - 1 month) > 'abc'` is now empty), §4.4.1 empty
  propagation precedence in `('a'|'b') / {}`, and singleton-violation
  ordering for `in`/`contains`.

#### CQL translator (QA-009..QA-021)

- Dynamic FHIR interval `union`, bare `expand X.period per day` parsing,
  stored-list `expand`/`collapse` defines (`Count`/`First` consumers),
  query aggregates over retrieves (patient-correlated folds), braced
  `{ <query> }` list selectors in every consumer, chained `with` clauses
  (CMS71-style), `{ <query> }` as query source, audit-mode `contains` over
  multi-valued properties, and audit `Count(...) >= N` evidence fan-out.
- `evaluate_measure` output-columns and retrieve type validation now fail
  typed and actionable (`ValueError` / `TranslationError`) instead of
  leaking DuckDB CatalogExceptions.

#### Terminology (medterm4ds)

- `AutoCoderConfig.top_k` validated at construction; autocoding extension
  roundtrip and closure-table surfaces verified end-to-end.

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.15
```

---

## Version 0.0.14
*September 2026*

Version 0.0.14 is the **WASM C++ parity release**. Ten translator-reachable
CQL functions that previously existed only as Python UDFs now ship in the
native C++ DuckDB extension, closing the last gaps between the desktop
runtime and the no-Python browser (WebAssembly) runtime.

### Highlights

#### WASM C++ parity

- Ported to the C++ extension: `cqlDivide` (exact scale-8 half-up decimal
  division), `CQLMessage`, `coding_matches`/`coding_matches_exact`,
  `fhirpath_in_valueset`, `cqlChildren`/`cqlDescendants` (with CQL-05
  transport markers), `cqlDateTimeAdd`, `ratioCompare`, and
  `ConceptToListCode`. Every port is differential-tested against the Python
  authority (3,000+ randomized `cqlDivide` cases, 1,200 coding-match cases,
  800 structural-traversal cases — zero divergences on the conformant
  input classes).
- Three dead Python registrations removed (`ConvertQuantity`,
  `cqlDateTimeSubtract`, `cqlNormalizeTZ`) and the between-family casing
  reconciled with the translator's emit spellings.
- `cqlDateTimeAdd` and `ratioCompare` remain Python-authoritative on
  desktop (documented divergent input classes); the C++ scalars serve the
  no-Python/WASM runtimes.
- Both DuckDB extensions rebuilt for native and WASM; the browser demos
  run identical binaries. The CQL playground gained an
  exact-decimal-division end-to-end case (`10.0 / 3.0 → 3.33` display),
  verified against the rebuilt WebAssembly — including the previously
  failing decimal division case.

#### Fixes

- **`resolve()` macro bind failure** (latent since May): registering CQL
  macros shadowed DuckDB's built-in `trim(x, chars)`, breaking any
  translated CQL using `resolve()` in the standard registration flow. The
  macro body now uses `regexp_replace`, with regression coverage in both
  load orders.
- Browser runtime: Arrow DECIMAL columns now render with their fractional
  part (unscaled-BigInt rescale), and the four type-disambiguation macros
  required by quantity comparisons are registered in both web apps.

#### Integration

- medterm4ds dependency bumped to **0.0.4** (`>=0.0.4,<0.0.5`) — CDC
  CPT↔CVX crosswalk, annotation fields on all surfaces, and
  whitespace-code 400s. Verified against the 0.0.4 candidate (runtime
  frozen at the release commit).

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.14
```

---

## Version 0.0.13
*August 2026*

Version 0.0.13 is a reliability and integration release. It ships the
**post-0.0.12 reliability fixes**, upgrades the **medterm4ds integration to
0.0.3**, and lands a broad QA hardening pass over the ingestion,
error-handling, audit, installation, and API surfaces. The conformance
baseline is now verified on the full **CI invocation across Python 3.10
and 3.11** with fresh orjson.

### Highlights

#### Reliability fixes

- **orjson 3.12 compatibility**: deep-nesting decode recovery now matches
  both orjson depth-limit wordings (≤3.11 "recursion depth", 3.12+ "depth
  limit") instead of pinning a message — the published 0.0.12 wheel broke
  on orjson 3.12; 0.0.13 is the patch.
- **DQM evaluator**: population truthiness is numpy-safe (sequence
  semantics instead of `bool()` on array-likes — warns on old numpy,
  raises on new).
- **DQM CLI**: runtime parameters are filtered to library-declared names
  (typos can no longer fail measures that never declared them).
- **Recursion-limit import leak**: the raised limit is scoped to script
  execution instead of leaking into every importer's process.

#### medterm4ds 0.0.3

- Bounded dependency bumped on both extras: `medterm4ds>=0.0.3,<0.0.4`
  (`terminology`) and `medterm4ds[extraction]>=0.0.3,<0.0.4` (`ner`).
- The full integration surface (adapters, factory, ValueSet expansion with
  the active-only/retired policy split, code search, annotation, the NER
  notes pipeline) was diff-audited and re-verified against 0.0.3. Note:
  medterm4ds 0.0.3 defaults its model revision to `v0.0.2`
  (`MEDTERM4DS_HF_REVISION`) and adds device auto-detection
  (`MEDTERM4DS_DEVICE`).

#### Hardening highlights

- Native engine restorations: exact digit-string `div`/`mod` (never
  binary64 mediators — values beyond 2^53 are exact), 2^63 literal
  contracts, named-group regexes (`(?<name>…)` + `${name}` substitution),
  leading inline regex flags, and PCRE `$` trailing-newline semantics.
- FHIRPath validity contract: §6.7 temporal unit/precision violations now
  classify as invalid in `fhirpath_is_valid` on both engines.
- Loader error contracts: duplicate JSON members rejected per FHIR
  json.html, lone-surrogate and non-JSON-native value guards, wrapped
  closed-connection errors, BOM/URL parity, and a shared patient-reference
  doctrine across the loader and `FileSystemSource` (including versioned
  absolute references and list-valued references).
- `FileSystemSource` directory paths work everywhere (scans and incremental
  delta scans), and bundle files are documented as inert rows.
- API surface: README examples verified verbatim (including the
  `evaluate_measure` DataFrame contract) and the full documented entry
  point set exercised on both engines.

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Known issues

- Five pre-release parity tests from a 0.0.12 release-commit source-loss
  incident remain carried (structural-type trio, ratio tuple comparison,
  WASM no-Python gate); they sit outside the 2832 conformance gate and the
  CI suite selection and are tracked for upstream tree recovery.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.13
```

---

## Version 0.0.12
*August 2026*

Version 0.0.12 ships the completed **SQL-on-FHIR v2 spec-compliance
campaign** (58 chunks across ViewDefinition, the Analytics Layer, CQL, and
FHIRPath), hardens the **CQL translator** (exact Decimal arithmetic,
age-uncertainty semantics, list/aggregate correctness, and query-level
Min/Max audit attribution), closes **FHIRPath dual-engine parity** work, and
upgrades the **medterm4ds integration to 0.0.2** (bounded dependency
`>=0.0.2,<0.0.3`, retired-code policy split, in-process intensional ValueSet
expansion).

### Highlights

#### New: SQLQuery / SQLView (the SQL-on-FHIR v2 Analytics Layer)

- FHIR `Library` resources conforming to the
  [SQLQuery](https://build.fhir.org/ig/HL7/sql-on-fhir/StructureDefinition-SQLQuery.html) and
  [SQLView](https://build.fhir.org/ig/HL7/sql-on-fhir/StructureDefinition-SQLView.html)
  profiles: typed, FHIR-declared parameters, versioned SQL content, and
  canonical-URL dependencies that materialize as virtual tables.
- `fhir4ds.sqlquery` ships `parse_library` / `parse_sqlquery` /
  `parse_sqlview` plus `SQLQueryRunner`, with typed errors for missing
  dependencies, dependency cycles, and parameter type mismatches.
- See the [sqlquery API reference](/docs/api-reference/sqlquery/) for the
  profile model and a runnable example.

#### Data ingestion correctness

- `patient_ref` attribution now follows a single Patient-typed doctrine
  across the loader and file sources: only Patient-typed references (and
  bundle-local `urn:uuid:`) populate the patient identity — Group or
  Location subject references and bare ids no longer fabricate phantom
  patients in measure results.
- Version-specific references (`Patient/123/_history/2`) resolve to the
  current resource instead of silently dropping.
- UTF-8 BOM-prefixed JSON/NDJSON files (common from Windows tooling) load
  cleanly; case-variant extensions (`.JSON`) and unreadable files no
  longer break or silently skip during directory loads.
- Bundle entries are validated per-entry with index attribution; empty
  `entry.resource` objects are rejected with a clear error.
- Batch ingestion is **~70-150x faster** (Arrow bulk path with automatic
  fallback); a 25,000-resource batch loads in ~0.3s.

#### Audit evidence and measure evaluation

- Min/Max aggregates over quantity queries now attribute the winning
  resource in audit evidence (`Observation/xyz`) with value and threshold —
  previously the evidence cited the aggregate value itself.
- Quantity-typed aggregate references compare correctly (`MinBP < 140
  'mmHg'`) instead of evaluating to false.
- `audit_mode="full"` output is one row per patient with the union of
  per-resource evidence (previously rows multiplied per evidence resource).
- `evaluate_measure` validates `output_columns` definition names and
  parameter names against the library — typos raise actionable errors
  instead of producing silently wrong results.

#### medterm4ds 0.0.2

- Dependency bound `medterm4ds>=0.0.2,<0.0.3` on both the `terminology` and
  `ner` extras; expansion behavior verified against the installed wheel.
- Membership expansion includes retired codes for historical data while
  discovery/search stays active-only.
- In-process intensional ValueSet expansion (`?fhir_vs=isa/…`) with graded
  code search (`lexical`/`hybrid`/`semantic`).

### Breaking changes

None.

### Conformance

**2,832/2,832** (ViewDefinition 144, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.12
```

---

## Version 0.0.11
*August 2026*

Version 0.0.11 introduces the **medterm4ds integration** — a three-phase
pipeline that adds terminology services, auto-coding, and clinical NER to
fhir4ds. The release also ships a spec-compliance sweep across the
translator and the data-ingestion surfaces.

### Highlights

#### medterm4ds integration

The integration lands in three opt-in phases, each gated behind an install
extra so the core `import fhir4ds` path stays zero-dependency.

- **Phase 1 — Terminology Service** (`pip install 'fhir4ds-v2[terminology]'`):
  an env-driven factory (`fhir4ds.cql.terminology.factory.get_terminology_endpoint`)
  builds a `TerminologyEndpoint` from `FHIR4DS_TERMINOLOGY_*` env vars or an
  explicit `TerminologyConfig`. Two modes: `http` (any FHIR R4 terminology
  server, including the medterm4ds sidecar) and `in_process` (medterm4ds
  embedded directly — no HTTP hop). The endpoint exposes `expand()`,
  `search_text()`, `search_batch()`, plus a per-instance circuit breaker
  for transient failures and a system-URL normalizer that expands UMLS
  mnemonics (`SNOMEDCT_US`) to FHIR canonical URLs (`http://snomed.info/sct`).
  See the [Terminology Service docs](/docs/user-guide/terminology/terminology-service/).

- **Phase 2 — Auto-Coding** (same extra): `fhir4ds.cql.loader.auto_coder.AutoCoder`
  augments text-only `CodeableConcept`s (e.g. `Condition.code.text`) with
  coded `Coding`s drawn from the terminology endpoint's top-k matches. The
  original `text` is preserved, existing `coding[]` is never overwritten,
  every derived `Coding` carries `userSelected=False` and a structured
  autocoding extension (`engine="medterm4ds"`, index version pinned). Cache
  keys are deterministic — re-running on the same input produces
  byte-identical output. See the
  [Auto-Coding docs](/docs/user-guide/terminology/autocoding/).

- **Phase 4 — Clinical Notes Pipeline** (`pip install 'fhir4ds-v2[ner]'`):
  `fhir4ds.cql.loader.notes_pipeline.NotesPipeline.extract_conditions()`
  derives FHIR Condition resources from free-text note paths on
  `ClinicalImpression`, `DocumentReference`, `Encounter`, and friends via
  `medterm4ds.extract()` (medspaCy + GLiNER + SapBERT cascade). Each
  derived Condition carries a `derived-from-text` extension with source
  reference, note path, and span offsets for full audit. Deterministic IDs
  (sha256 of `(source_ref, span_start, span_end, system, code)`) make
  re-runs byte-identical. The heavy ML deps (medspaCy, transformers, torch)
  are owned transitively by `medterm4ds[extraction]` — fhir4ds never
  imports them directly. See the
  [Notes Pipeline docs](/docs/user-guide/terminology/notes-pipeline/).

medterm4ds is now declared as a normal PyPI dependency in the
`[terminology]` and `[ner]` extras — no sibling-repo install, no
`--find-links` pinning. The published wheel (medterm4ds 0.0.1 on PyPI)
exposes the canonical surface this release targets.

#### Additional hardening

A spec-compliance sweep across the translator and data-ingestion surfaces
closed 19 release-gate findings (QA-001 through QA-019) without altering
the public API: fluent-form CQL `.distinct()` now matches the function
form's NULL-preserving semantics; SQL-on-FHIR v2 `forEachOrNull` preserves
parent rows through nested iteration; the FHIR data loader and notes
pipeline gained strict input validation (Bundle.type attribution, NDJSON
strict-line attribution, malformed-URL/JSON guards); closed-connection /
malformed-URL / malformed-JSON errors now raise typed package exceptions
instead of leaking decoder/attribute/connection errors; `audit_mode='full'`
SQL emission now runs on 4 of 5 sampled CMS measures (CMS135, CMS165,
CMS71, CMS996) where it previously broke. Public `__version__` is aligned
across all 7 subpackage `__init__.py` files.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.11
```

For the terminology tier: `pip install 'fhir4ds-v2[terminology]'`. For
clinical-notes NER: `pip install 'fhir4ds-v2[ner]'` (pulls
`medterm4ds[extraction]` transitively).

---

## Version 0.0.10
*June 2026*

Version 0.0.10 is a release-preparation cycle focused on translator correctness
for production CDS workflows and full release-readiness validation across
package metadata, public docs, conformance baselines, benchmarks, and the
release artifact surface.

### Highlights

- **Cross-Library Define References**: ``A."PatientAge"`` in a CQL library
  that uses ``include`` to reference another library now translates
  correctly in every usage context. The translator emits a correlated
  scalar subquery with ``LIMIT 1`` for SCALAR contexts (closing the
  binder error that previously affected ``case``/``if`` conditions),
  ``EXISTS`` for BOOLEAN contexts, and identity passthrough for LIST/query
  sources. Covered by `test_cross_library_reference.py` (5 cases) and
  `test_definition_ref_parity.py` (2 cases). The usage-aware translation
  strategy avoids the CTE-creation interception that caused an earlier
  draft of this fix to be reverted during release-prep.
- **Translator Correctness**: Fixes a binder error when a CQL `case ... when`
  expression references a previously-defined boolean define; the translator
  now emits `EXISTS` against the boolean CTE instead of selecting a
  non-existent `value` column. `if ... then ... else` conditions benefit
  from the same fix.
- **Definition-Reference Consolidation**: The two parallel code paths that
  resolved promoted vs non-promoted definition references are now unified
  through `_classify_definition_ref`, closing a class of parity bugs and
  making the EXISTS-vs-correlated-subquery decision a single source of truth.
- **MedicationStatement Retrieve Fix**: `[MedicationStatement: "X"]` now
  resolves against `medicationCodeableConcept` (and the `medicationReference`
  choice-type alternative) instead of silently falling back to the
  non-existent `code` field. A full audit added 16 more FHIR R4 resource
  types whose primary code path is not `code`.
- **FHIRPath ``is()`` Empty-Collection Parity**: ``is()`` now propagates the
  empty collection per FHIRPath §5.1 on both the native C++ engine
  (`fn_isType`) and the Python fallback (`invocations/types.py`), resolving
  the long-standing `TestIsLowercaseTypes::test_empty_collection_returns_empty`
  case. Both paths now return the empty collection instead of ``[false]``
  for non-FHIR-primitive type arguments.
- **FHIRPath Engine Hardening**: Choice-type `as()` and `is()` parity for
  `value[x]` on Parameters resources; bundled native extension refreshed
  (11.1 MB → 11.5 MB).
- **Release-Surface Alignment**: Package metadata, public subpackage
  versions, landing-page version, WASM wheel reference, install snippets,
  and release notes are aligned with `0.0.10`.
- **Validation Gates**: The release-prep pipeline includes code review,
  release validation, documentation audit, benchmark validation, and final
  scribe handoff gates before completion. All four conformance suites
  (ViewDefinition, FHIRPath, CQL, DQM) remain at 100%.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.10
```

---

## Version 0.0.9
*June 2026*

Version 0.0.9 is a release-preparation hardening cycle focused on preserving
the full conformance baseline while revalidating infrastructure domains,
release metadata, public documentation, browser assets, and benchmark evidence.

### Highlights

- **Release Readiness Campaign**: Revalidates FHIRPath, CQL, SQL-on-FHIR
  ViewDefinition, ingestion/source adapters, DQM audit evidence, installation,
  and environment behavior across the scheduled 0.0.9 evolution loop.
- **Version and Artifact Alignment**: Package metadata, public subpackage
  versions, notebook snippets, website install references, and WASM translator
  wheel references are aligned with `0.0.9`.
- **Validation Gates**: The release-prep pipeline includes conformance,
  package pytest, documentation audit, benchmark validation, and final
  scribe handoff gates before completion.

### Breaking changes

None.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.9
```

---

## Version 0.0.8
*June 2026*

Version 0.0.8 focuses on Mongo-backed FHIR server integration, FHIR `$cql`
conformance-runner compatibility, release hardening, public API robustness,
audit evidence fidelity, and refreshed browser/package artifacts while
preserving the full conformance baseline.

### Highlights

- **Mongo FHIR Server Integration**: Added `MongoFhirServerSource` for
  read-only analytics over Mongo-backed FHIR servers through DuckDB's community
  `mongo_scan` extension, with support for per-resource, explicit, and shared
  collection layouts.
- **Mongo DQM Materialization**: Added `fhir4ds dqm mongo ...` commands and
  worker support for durable patient-change queues, change-stream processing,
  result/audit storage, optional generated `MeasureReport` publishing, and
  patient-scoped source pushdown.
- **FHIR `$cql` Facade**: Added a narrow local FHIR R4 `$cql` operation facade
  and `fhir4ds cql-server` CLI for running `cqframework/cql-tests-runner`
  against the FHIR4DS CQL engine.
- **CQL Spec Parity Sweep**: Tightened CQL primitive, clinical, temporal,
  interval, list, quantity/ratio, conversion, rounding, and no-Python/native
  DuckDB parity behavior across the conformance surface.
- **FHIRPath Native Parity**: Native DuckDB FHIRPath now rejects malformed
  Section 5.1 existence-helper arities, including specialized `exists()` and
  FHIR-specific `hasValue()` dispatch paths, in parity with the Python
  fallback.

### Bug Fixes

- **CQL `$cql` Runner Compatibility**: FHIR `Parameters` serialization now
  handles intervals, empty/null values, temporal values, quantities, ratios,
  Codes, Concepts, Lists, and Tuples in runner-compatible shapes, and runner
  report status now reflects JSON-level failures even when the Node process
  exits successfully.
- **CQL Semantic Edge Cases**: Fixed ratio literals, Long metadata
  preservation, DateTime null precision, decimal equivalence, interval
  null/open-bound behavior, interval uncertainty propagation, `ToString`
  formatting, and public `Round`/`RoundTo` half-away-from-zero behavior across
  Python fallback, native-loaded DuckDB, and no-Python/browser-style surfaces.
- **Measurement Period Fidelity**: CQL-authored `Interval<DateTime>` parameter
  defaults retain DateTime precision and authored open/closed boundary flags
  through DQM population SQL generation.
- **Public API Error Contracts**: DQM config loaders, HAPI/Mongo
  materialization config parsing, and filesystem sources now raise actionable
  package errors for malformed public inputs instead of leaking decoder or
  attribute errors.
- **Audit Evidence Accuracy**: Multi-group DQM audit pruning preserves
  group-local causal resource targets, and Mongo compact materialization now
  mirrors the HAPI compact result/full audit split.
- **Release Artifact Consistency**: Package metadata, public subpackage
  versions, notebook snippets, CQL runner metadata, wheel contents, website
  release surfaces, and browser demo assets are aligned with `0.0.8`.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.8
```

---

## Version 0.0.7
*May 2026*

Version 0.0.7 focuses on release readiness, SQL safety, audit evidence accuracy, and packaging consistency. It preserves the 100% conformance posture while tightening loader boundaries, DQM population attribution evidence, and native/Python fallback release gates.

### Highlights

- **Compiled Measures API**: Introduced `compile_measure()` and `execute_compiled_measure()` in the DQM API. This allows parsing and compiling CQL to SQL once, enabling highly efficient batched execution across patient cohorts.
- **Artifact Resolvers**: Replaced static file-path dependencies with a pluggable `ArtifactResolver` interface (`FileArtifactResolver` and `HapiArtifactResolver`), enabling dynamic resolution of Measures, CQL libraries, and ValueSets from file systems or remote FHIR servers.
- **HAPI FHIR Integration**: Added `HapiPostgresSource` for querying HAPI FHIR JPA Server PostgreSQL backends in place, along with comprehensive guides for event-driven DQM materialization.

### Bug Fixes

- **FHIRPath Native Parity**: Massively tightened the behavior of the C++ DuckDB extension to exactly match the Python fallback across arithmetic overflows, collection equality, singleton evaluation, string reflection, and edge-case Boolean precedence.
- **CQL Type Inference**: Fixed row shapes and nested tuples generated during compiled measure materialization so `Query` and `Return` clauses preserve complex type structure correctly across batch runs.
- **CQL Optimization**: Ensure degenerate intervals (e.g. `[x, x]`) safely propagate through `StartsSame` and `EndsSame` temporal operators without triggering DuckDB null-handling faults.
- **CQL Temporal Intervals**: Optimized interval overlap SQL handles null low bounds using CQL interval semantics instead of propagating SQL NULL.
- **DQM Audit Evidence**: Exclusion-style audit narratives use effective population masks so denominator exceptions and numerator exclusions match final population attribution rules.
- **Loader SQL Safety**: Custom resource and ValueSet table names are quoted consistently, including SQL keywords such as `select` and `where`.
- **FHIR JSON Validation**: File, URL, directory, and DQM ValueSet loaders now reject non-object JSON cleanly instead of leaking implementation errors.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.7
```

---

## Version 0.0.6
*May 2026*

Version 0.0.6 focuses on release hardening, browser runtime parity, and clinical correctness for HEDIS/DQM workflows. The release preserves 100% conformance across ViewDefinition, FHIRPath, CQL, and DQM while tightening the packaged DuckDB extension boundary.

### Highlights

- **C++ DuckDB WASM Parity**: Browser-required CQL interval, boundary, date/quantity, interval set, logical, list, valueset, and FHIRPath repeat functions are available through C++ extensions.
- **No-Python Runtime Gate**: Added direct-extension tests that load packaged C++ extensions without registering Python fallback UDFs.
- **HEDIS Clinical Logic**: Calendar age helpers, episode aggregate folds, repeated-extension predicates, interval boundaries, stratifiers, and reference resolution were hardened for native DuckDB, Python fallback, and browser-style execution.
- **DQM Reporting**: Measure group stratifiers are parsed, evaluated, summarized, and exported in MeasureReport output.
- **Packaging Safety**: The wheel pins DuckDB to `1.5.2` so installed Python dependencies match the bundled native extension ABI.
- **WASM Assets**: Updated translator wheel to `fhir4ds_v2-0.0.6-py3-none-any.whl` and rebuilt DuckDB extension side modules.

### Bug Fixes

- **CQL**: Patient-context `AgeIn*At(asOf)` now routes through `CalculateAgeIn*At(birthDate, asOf)` helpers for leap-day and calendar-period parity.
- **CQL**: Query aggregate list folds preserve typed empty-list semantics so HEDIS episode deduplication counts episode collections correctly.
- **CQL**: `resolve()` accepts `ResourceType/id`, bare ids, full URLs ending in `ResourceType/id`, and JSON Reference objects.
- **DQM**: Proportion summaries now assign patient/case population labels before aggregation so exclusions and exceptions are counted in the correct order.
- **Sources**: Strict NDJSON loading is all-or-nothing for both malformed JSON and valid-JSON invalid-FHIR records.
- **CSV Source**: Constructor inputs are validated at the public API boundary before SQL projection registration.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.6
```

---

## Version 0.0.5
*May 2026*

Version 0.0.5 continues the **100% Compliance Milestone** — every conformance suite passes at 100%, totaling 2,822 tests across CQL, FHIRPath, ViewDefinition, and DQM.

### Highlights

- **100% Spec Compliance**: All test suites now pass at 100% — CQL (1,706/1,706), FHIRPath (935/935), ViewDefinition (134/134), and DQM (47/47 measures).
- **CQL Gap Closure**: Resolved remaining 2 CQL spec tests — `RolledOutIntervals` (DuckDB correlated UNNEST workaround) and `IntegerIntervalProperlyIncludedInNullBoundaries` (spec ambiguity resolved).
- **DQM Full Pass Rate**: All 47 QI-Core 2025 CMS eCQMs now pass. 4 measures have documented upstream test data accuracy gaps (CMS135, CMS145, CMS157, CMS1017) that affect all conformant engines equally.
- **Performance**: C++/Python parity alignment and a broad translator/evaluator optimization pass (native valueset cache, temporal-bound and FHIRPath fast paths, DQM conformance translation speedups).
- **Interval JSON Handling**: Fixed precision comparisons to correctly handle interval JSON in CQL temporal operations.

### Bug Fixes

- **CQL**: Fixed interval JSON parsing in precision comparisons (affected CMS157 and related temporal tests).
- **CQL**: Prevented parser loop and enforced inline recursion limit for deeply nested expressions.
- **CQL**: Fixed `RolledOutIntervals` — implemented alternative approach avoiding DuckDB correlated UNNEST limitation.
- **DQM**: Fixed CMS157 test data — corrected measurement period alignment with encounter dates.

### API Changes

- **`ReactiveEvaluator.__init__`**: Parameters changed from `(con, measure, adapter)` to `(con, measure_bundle, cql_library_path, adapter)`.
- **Version Bump**: All `fhir4ds` packages bumped to version `0.0.5`.
- **WASM Assets**: Updated translator wheel for the 0.0.5 release series.

### Breaking changes

None.

### Conformance

**2,822/2,822** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 47).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.5
```

---

## Version 0.0.4
*May 2026*

Version 0.0.4 marks the **100% Compliance Milestone** — every test suite now passes at 100%, totaling 2,821 tests across CQL, FHIRPath, ViewDefinition, and DQM.

### Highlights

- **100% Spec Compliance**: All test suites now pass at 100% — CQL (1,706/1,706), FHIRPath (935/935), ViewDefinition (134/134), and DQM (46/46 measures).
- **CQL Gap Closure**: Resolved remaining 2 CQL spec tests — `RolledOutIntervals` (DuckDB correlated UNNEST workaround) and `IntegerIntervalProperlyIncludedInNullBoundaries` (spec ambiguity resolved).
- **DQM Full Pass Rate**: All 46 QI-Core 2025 CMS eCQMs now pass. 4 measures have documented upstream test data accuracy gaps (CMS135, CMS145, CMS157, CMS1017) that affect all conformant engines equally.
- **FHIRPath Spec-Compliance Chunks**: Landed chunks FP-01 through FP-10 plus §5.7 Math and §6.7 Date Arithmetic conformance, with the C++ evaluator hardened for spec conformance and memory safety (use-after-free, fast-path, and serialization fixes).
- **DQM/Audit Hardening**: API input validation and audit pipeline robustness fixes, evidence deduplication moved to Python.
- **ViewDefinition**: Fixed `source_table` resourceType filtering and `forEachOrNull` NULL preservation.
- **`ReactiveEvaluator` API Update**: `ReactiveEvaluator` constructor now accepts `measure_bundle` and `cql_library_path` parameters, aligning with the `MeasureEvaluator` API.
- **Interval JSON Handling**: Fixed precision comparisons to correctly handle interval JSON in CQL temporal operations.

### Bug Fixes

- **CQL**: Fixed interval JSON parsing in precision comparisons (affected CMS157 and related temporal tests).
- **CQL**: Prevented parser loop and enforced inline recursion limit for deeply nested expressions.
- **CQL**: Fixed `RolledOutIntervals` — implemented alternative approach avoiding DuckDB correlated UNNEST limitation.
- **DQM**: Fixed CMS157 test data — corrected measurement period alignment with encounter dates.

### API Changes

- **`ReactiveEvaluator.__init__`**: Parameters changed from `(con, measure, adapter)` to `(con, measure_bundle, cql_library_path, adapter)`.
- **Version Bump**: All `fhir4ds` packages bumped to version `0.0.4`.
- **WASM Assets**: Updated translator wheel to `fhir4ds_v2-0.0.4-py3-none-any.whl`.

### Breaking changes

None.

### Conformance

**2,821/2,821** (ViewDefinition 134, FHIRPath 935, CQL 1706, DQM 46).

### Upgrade

```bash
pip install fhir4ds-v2==0.0.4
```

---

## Version 0.0.3
*April 2026*

Version 0.0.3 introduces the **Zero-ETL Source Adapter** architecture, enabling CQL measures, FHIRPath queries, and ViewDefinitions to run directly against external data without copying it into DuckDB.

### Highlights

- **Zero-ETL Source Adapters**: Run clinical logic directly against Parquet data lakes, PostgreSQL databases, and CSV files — no data movement, no PHI duplication.
- **New API**: `fhir4ds.attach()`, `fhir4ds.detach()`, and `create_connection(source=...)` provide a uniform lifecycle for all data sources.
- **Schema Validation at Registration**: `SchemaValidationError` is raised immediately at `attach()` time if the adapter's view doesn't conform — fail fast, not during measure evaluation.
- **Backward Compatibility**: `ExistingTableSource` provides the adapter interface over pre-loaded data. No breaking changes for `FHIRDataLoader` users.

### New: Source Adapters

| Adapter | Purpose |
|---------|---------|
| `FileSystemSource` | Parquet, NDJSON, Iceberg files — local or cloud (S3, Azure, GCS) |
| `PostgresSource` | FHIR JSON stored in PostgreSQL columns |
| `ExistingTableSource` | Wraps pre-loaded DuckDB tables in the adapter API |
| `CSVSource` | Flat CSV files with user-defined SQL projection |

#### FileSystemSource
- Supports Parquet (default), NDJSON, JSON, and Iceberg formats.
- Cloud storage via `CloudCredentials` (S3, Azure, GCS).
- Hive partition pruning for large datasets.
- Incremental delta tracking via file mtime.

#### PostgresSource
- Attaches to Postgres via DuckDB's `postgres` extension (read-only).
- `PostgresTableMapping` defines column-to-schema mappings per table.
- All identifiers quoted via `quote_identifier()` — prevents SQL injection from user-supplied names.
- **Scope boundary**: Requires FHIR JSON in a column. Relational-to-FHIR column mapping is out of scope.

#### ExistingTableSource
- Wraps any existing DuckDB table/view in the adapter API.
- Validates schema at registration time.
- Zero migration cost for current `FHIRDataLoader` users.

#### CSVSource
- User provides a `projection_sql` with a `{source}` placeholder.
- Full control over how flat CSV columns map to FHIR JSON (via `json_object()`).

### New API

- **`fhir4ds.attach(con, adapter)`** — Registers a source adapter on an existing connection.
- **`fhir4ds.detach(con, adapter)`** — Unregisters an adapter, dropping the view and cleaning up.
- **`fhir4ds.create_connection(source=adapter)`** — Mounts a source immediately on connection creation.
- **`SourceAdapter` Protocol** — Interface contract for third-party adapter implementations (`register()`, `unregister()`).
- **`SchemaValidationError`** — Raised at registration time if the adapter schema doesn't conform.
- **`validate_schema()`** — Validates the `resources` view against the required schema contract.
- **`quote_identifier()`** — Safely quotes identifiers to prevent SQL injection.
- **`CloudCredentials`** — Encapsulates DuckDB secret configuration for S3, Azure, and GCS.

### Security

- **Identifier Quoting**: `PostgresSource` and `ExistingTableSource` use `quote_identifier()` to prevent SQL injection from user-supplied table and column names.
- **Scope Boundary**: `PostgresSource` documentation clearly states it requires FHIR JSON in a column — preventing misuse as a generic relational mapper.

### Migration Guide

Existing `FHIRDataLoader` users have **no breaking changes**. To adopt the adapter pattern:

```python
# Before (still works, no changes needed):
loader = FHIRDataLoader(con)
loader.load_directory('/data/fhir/')

# After (optional — adds uniform adapter API):
from fhir4ds.sources import ExistingTableSource
source = ExistingTableSource()
fhir4ds.attach(con, source)
```

### API Changes

- **Version Bump**: All `fhir4ds` packages bumped to version `0.0.3`.
- **WASM Assets**: Updated translator wheel to `fhir4ds_v2-0.0.3-py3-none-any.whl`.
- **New Module**: `fhir4ds.sources` — exported from the top-level `fhir4ds` namespace.

### Breaking changes

None.

### Known issues

- `PostgresSource` requires FHIR JSON in a Postgres column — constructing FHIR JSON from arbitrary relational schemas is not supported in this release.
- `CSVSource` does not support incremental delta tracking.
- `FileSystemSource` incremental tracking is mtime-based and may produce false positives.
- Iceberg format does not support incremental delta tracking.

### Upgrade

```bash
pip install fhir4ds-v2==0.0.3
```

---

## Version 0.0.2
*April 2026*

Version 0.0.2 focuses on reaching full spec compliance, enhancing performance through architectural optimizations and a new C++ extension, and hardening security.

### Highlights

- **Near-Full Spec Conformance**: Achieved 99.8% conformance across CQL, DQM, FHIRPath, and ViewDefinition test suites, resolving over 150 identified gaps.
- **69.5x Performance Boost**: Evaluation speed has increased significantly due to a hybrid C++/Python execution model and optimized metadata caching.
- **DuckDB v1.5.2 Integration**: Fully stabilized on the latest DuckDB version, including optimized WASM builds for browser-side execution.
- **Standardized Conformance Logging**: A new unified logging framework provides detailed pass/fail reporting across all engine components.

### Performance Improvements

- **Registry Caching**: `MeasureEvaluator` now caches FHIR schemas and profile registries, eliminating redundant 1.5MB allocations per evaluation call.
- **Audit Deduplication**: Optimized "Full" audit mode to automatically deduplicate Cartesian product results generated by complex LEFT JOINs in retrieve CTEs.
- **C++ Extension Parity**: Reached 100% feature parity between the Python UDFs and the high-performance C++ extension, allowing for hybrid execution that combines C++ speed with Python's flexibility.

### Security Fixes

- **JSON Injection Remediation**: Fixed critical JSON injection vulnerabilities in the C++ evaluator's `type()` and `width_string()` functions.
- **Thread Safety**: Added synchronization locks to singleton registries and cache stores (`profile_registry`, `fhir_loader`, `variable_store`) to prevent race conditions in multi-threaded environments.
- **ReDoS Protection**: Implemented guards on maximum regex lengths to prevent Regular Expression Denial of Service attacks in string manipulation logic.

### Enhancements

#### CQL Translator
- **Point-to-Interval Promotion**: Added automatic promotion of point operands to degenerate intervals (e.g., `[x, x]`) for `StartsSame` and `EndsSame` operators to ensure spec-compliant temporal comparisons.
- **Distinct List Aggregates**: Added support for standard aggregates (`Sum`, `Min`, `Max`, `Avg`) on distinct list literals.
- **Clinical UDF Macros**: Externalized clinical logic into structured DuckDB macros for better maintainability.

#### FHIRPath Engine
- **Cross-Namespace Equivalence**: Updated `TypeInfo` to correctly treat FHIR primitive types and their System equivalents as the same type per FHIRPath §5.1.
- **Conversion Function Flexibility**: Support for both functional and member invocation forms for `convertsToX` functions (e.g., `convertsToBoolean(v)` and `v.convertsToBoolean()`).
- **Semantic Temporal Validation**: Added strict validation for calendar dates and times, including month day limits and leap year checks.

#### DQM & ViewDefinition
- **Enhanced Narratives**: Improved narrative generation for population results when detailed evidence capture is disabled.
- **ViewDef String Escaping**: Updated the SQL generator to correctly handle backslashes and single quotes within FHIRPath strings in ViewDefinitions.

#### Infrastructure & Tooling
- **Centralized Logging**: Added a new unified logging framework that tracks pass rates and failure details across all subprojects.
- **Build-Time Auto-Discovery**: Improved the build system to auto-discover DuckDB versions and wheel names, ensuring smoother Pyodide package installations.
- **Benchmarking Submodule**: Added `tests/data/dqm-content-qicore-2026` as a git submodule to provide a standard set of 2026 QI Core measures for benchmarking.

### Bug Fixes

- **CQL**: Fixed circular definition handling (QA-019) which previously caused `RecursionError` in complex libraries.
- **CQL**: Fixed `Count(distinct(defRef))` producing invalid SQL when referencing non-existent columns.
- **FHIRPath**: Resolved a regression in `DateTime > Date` comparisons.
- **FHIRPath**: Fixed type compatibility logic in equality operators to correctly return `empty` for incompatible types per §6.1.1.
- **ViewDefinition**: Fixed a regression in time boundary generation where an unnecessary 'T' prefix was occasionally added.

### API Changes

- **Version Bump**: The `fhir4ds`, `fhir4ds.cql`, `fhir4ds.fhirpath`, and `fhir4ds.viewdef` packages have all been bumped to version `0.0.2`.
- **WASM Assets**: Updated the required WASM assets; integrations must now use the `0.0.2` translator wheel.

### Breaking changes

None.

### Conformance

99.8% across the CQL, DQM, FHIRPath, and ViewDefinition suites (over 150
gaps resolved).

---

## Version 0.0.1
*April 2026*

The initial release established the foundation for the FHIR4DS engine.

### Highlights

- **Unified Interface**: Provided a single entry point for CQL, FHIRPath, and ViewDefinition execution.
- **DuckDB Integration**: Implemented the first set of Python-based UDFs for FHIR logic.
- **Initial WASM Support**: Demonstrated browser-side clinical reasoning using Pyodide and DuckDB-WASM.

### Breaking changes

None.
