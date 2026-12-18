# web.dev-server — architecture
> **DRAFT: awaiting Joel's review.** Not yet a source of truth.
Part of: [fhir4ds](../../../../AGENTS.md).

## Purpose

A notebook-style React IDE for authoring and evaluating CQL against a FHIR
dataset, served by the Python dev server (`fhir4ds dev`, port 8765). The UI
splits a CQL library into marker-delimited cells, runs them against a
kernel-backed backend over an HTTP + WebSocket transport, and adds panes for
value sets, parameters, measures, view definitions, datasets, resource
building, expected-results testing, run history, terminology configuration
and patient/evidence drill-downs.

The UI is deliberately decoupled from the wire: every pane talks to a
`Transport` interface, implemented in production by an HTTP/WebSocket client
and compile-time-checked against a skeletal in-browser WASM engine shape.

## Module map

### web/dev-server/ (package root)

| file | responsibility | key symbols |
|---|---|---|
| `vite.config.ts` | Vite build config: React plugin, @wasm-demo filesystem alias, dependency dedupe, output into fhir4ds/devserver/static, dev proxy of /api and /health to 127.0.0.1:8765 | (declarative config) |
| `playwright.config.ts` | E2E test config: serial chromium-only suite, testDir tests/e2e, baseURL 127.0.0.1:18901, no webServer block | (declarative config) |

Config files cooperate as build-time vs test-time views of the same
package: Vite bundles the app and writes it outside the package into
fhir4ds/devserver/static, and Playwright assumes a Python server serving
that committed static output — neither config starts a server itself.

### web/dev-server/src/ — entry and shell

| file | responsibility | key symbols |
|---|---|---|
| `main.tsx` | Bootstrap script: mounts App in StrictMode inside ErrorBoundary into `#root`, loads stylesheets | (no exports) |
| `ErrorBoundary.tsx` | Top-level crash boundary rendering an error panel with a Reload button, logging crash + component stack | ErrorBoundary |
| `App.tsx` | Root component (1458 lines): cell editor, output tabs, icon rail, slide-out nav, all panes and dialogs, keyboard shortcuts, divider drag, localStorage layout | App, guideSteps, Tab, NavSection |

main.tsx only mounts the tree; App.tsx is the shell that owns state
(buffer, cells, selection, rail layout), wires the transport into every
pane, and composes the panes and dialogs below.

### web/dev-server/src/ — cell/box layer

| file | responsibility | key symbols |
|---|---|---|
| `boxes.ts` | Box projection (ux3): split library text into marker-delimited boxes with char spans; splice/append/rename helpers; shared Monaco theme | Box, splitBoxes, spliceBox, appendBox, renameLabel, renameDefine, markerLineEnd, defineDevTheme |
| `cells.ts` | Notebook-cell parsing of buffers into header + cells mirroring fhir4ds/devserver/cells.py | SplitCell, SplitResult, splitCells, EditorChunk, chunkEditor |

Both modules are pure string transforms over the same marker convention
(`// # %% [name: X]`). boxes.ts feeds the editor card UI in App.tsx;
cells.ts mirrors the Python split semantics but has no non-test caller
found inside dev-server.

### web/dev-server/src/ — transport seam

| file | responsibility | key symbols |
|---|---|---|
| `transport.ts` | Type-only seam: ~40 async methods plus all wire-shape interfaces | Transport, WorkspaceInfo, TranslateResult, CellEvent, WorkspaceEvent, RunEvent (defined later in file), etc. |
| `http-transport.ts` | Production implementation: fetch wrappers over the dev-server REST API plus one shared /api/events WebSocket for cell/workspace events | HttpTransport |
| `wasm-transport.ts` | Compile-time fixture proving Transport is engine-agnostic; not wired into the UI | WasmTransportContract, WasmTransport |

Panes type their transport prop either as the Transport interface
(VdPane, PathPickerDialog, TerminologyDialog) or as the concrete
HttpTransport class (most others). wasm-transport.ts exists only so that
refactors touching the seam must keep a non-HTTP shape compiling.

### web/dev-server/src/ — panes

| file | responsibility | key symbols |
|---|---|---|
| `ValueSetPane.tsx` | Editable valueset grid over compose.include, VSAC preview/import with provenance, UMLS code search; raises the kernel staleness flag on any mutation | ValueSetPane |
| `ParamsPane.tsx` | Library header / parameter editor via stateless server transforms whose returned text is adopted into the shared buffer | ParamsPane |
| `MeasurePane.tsx` | Measure builder: population-code→define mapping table, scaffold/run, baseline save/load/delete, expected-vs-actual compare | MeasurePane, POPULATIONS, SCORINGS |
| `VdPane.tsx` | ViewDefinition pane: Monaco JSON editor, constants table, schema-assisted path suggestions, run against dataset or last measure reports | VdPane, typedValue, constantsToRows, rowsToConstants, collectPaths |
| `DatasetPane.tsx` | One dataset file: kernel-loaded stats, parsed resource list, parse errors, resource detail with edit-in-builder | DatasetPane, normalizeStats |
| `ResourceBuilderPane.tsx` | Schema-guided FHIR resource builder: templates, curated code bindings, recursive structured-group renderer, reference browse popover, JSON fallback editor, validate/save | ResourceBuilderPane, StructuredGroup, fieldsFor, RefPopover, TEMPLATES, CURATED_BINDINGS |
| `ExpectedResultsPane.tsx` | Expected-results surface: capture per-patient MeasureReport counts, edit grid, persist expectations, re-run diffs | ExpectedResultsPane, patientOf, groupsOf, withEditedGroups |
| `TestsPane.tsx` | Test-cases grid (patient × population/define × expected boolean) run via transport.verify | TestsPane, Case, parseParams |
| `RunHistoryPane.tsx` | Run-history tab over the server's .runlog.jsonl: kind filter, expandable events, copy-SQL-by-sha, clear history | RunHistoryPane, KINDS |

Panes are siblings with no cross-imports: each receives the transport (and
callbacks such as onText, onStaleChange, onReopen) from App.tsx and renders
independently; App.tsx is the only coordinator.

### web/dev-server/src/ — dialogs and modals

| file | responsibility | key symbols |
|---|---|---|
| `TerminologyDialog.tsx` | Modal configuring the terminology provider (VSAC / FHIR R4 http / disabled); persists the [terminology] section of fhir4ds.toml; env-var name only, never the key value | TerminologyDialog |
| `PathPickerDialog.tsx` | Modal for picking server-side workspace files/dirs via the sandboxed fs list endpoint and adding them to the [dev] manifest | PathPickerDialog |
| `EvidenceModal.tsx` | Per-patient explain modal: narrative per define, logic-trace breadcrumb, evidence table via transport.explain | EvidenceModal, ExplainPayload, ExplainDefinition, ExplainEvidence |
| `PatientSlideOut.tsx` | Right-side slide-out listing a patient's FHIR resources by type, with JSON detail and open-in-builder | PatientSlideOut |

Dialogs are also transport-fed leaves mounted by App.tsx. EvidenceModal and
PatientSlideOut additionally fetch full resource/explain payloads through
the transport or direct /api endpoints.

## How it fits together

1. index.html loads src/main.tsx (web/dev-server/src/main.tsx), which mounts App inside ErrorBoundary
   into `#root` (web/dev-server/src/main.tsx:8-9).
2. App.tsx constructs one HttpTransport (empty base = same-origin) and
   shares it with every pane and dialog (web/dev-server/src/App.tsx, per
   http-transport.ts notes: `new HttpTransport("")`).
3. The user's CQL buffer is split into header + marker-delimited boxes by
   splitBoxes in a useMemo; each box is an editor card whose char span is
   the two-way sync contract (web/dev-server/src/boxes.ts:23-40).
4. Edits splice back into the buffer at the box span via spliceBox; title
   renames rewrite the marker (renameLabel) or the define name
   (renameDefine) (web/dev-server/src/boxes.ts:104-128).
5. Running a cell first syncs the whole buffer to the kernel with
   transport.syncCells, then sends the run frame; results, errors and rows
   arrive as CellEvent frames over the shared /api/events WebSocket and are
   keyed by define name (web/dev-server/src/App.tsx:506-507, 406-408;
   web/dev-server/src/http-transport.ts:79-92, 444-452).
6. Save/apply posts the whole buffer as a single library named by the
   selected workspace entry, and workspace changes arrive as
   WorkspaceEvent frames (web/dev-server/src/App.tsx:449-476).
7. Side panes read and write server state through the transport: value sets
   (with import provenance and kernel staleness), parameters (stateless
   transforms adopted back into the buffer), measures (scaffold → run →
   baseline compare), view definitions (run against dataset or last measure
   reports), datasets, resources, tests and run history.
8. Terminology configuration is edited in TerminologyDialog and persisted
   server-side to the [terminology] section of fhir4ds.toml; API keys are
   referenced by env-var name only.
9. In dev, Vite serves the UI and proxies /api and /health to the Python
   server on 127.0.0.1:8765; for production/e2e the built bundle is written
   to fhir4ds/devserver/static and served by that server.

## Dependencies

**Into the package**

- react, react-dom, @monaco-editor/react, vite, @vitejs/plugin-react,
  @playwright/test (per vite.config.ts and package.json notes).
- The workspace package @wasm-demo via a filesystem alias: SQLOutput,
  ResultsTable (+ QueryResult type) and shared styles index.css, compiled
  with this package's node_modules (vite.config.ts:12-18; main.tsx:5).
- The Python dev server (fhir4ds dev, default port 8765) as runtime peer
  behind the /api and /health proxies (vite.config.ts:26-27).
- fhir4ds/devserver/cells.py as the semantic mirror that cells.ts must
  stay in sync with (web/dev-server/src/cells.ts:4).
- Remote services reached through the transport: VSAC terminology
  expansion/import and UMLS code search (ValueSetPane.tsx notes).

**Out of the package (what other code relies on)**

- fhir4ds/devserver/static: this package's build output is the committed
  UI the Python server and the Playwright suite serve (vite.config.ts:21,
  playwright.config.ts:3-4).
- No other repo module imports dev-server source; cells.ts and
  ResourceBuilderPane/EvidenceModal/ErrorBoundary have parallel copies in
  web/cql-cleanroom and web/wasm-demo rather than consumers.

## Resources

- Build writes (and empties) fhir4ds/devserver/static on every build
  (vite.config.ts:21-22).
- localStorage keys dev.railW and dev.outFrac persist the rail/output
  divider layout (web/dev-server/src/App.tsx:112-113, 205, 209).
- Server-side state touched through the transport: workspace files,
  valueset files with import provenance, measures/expected baselines
  (measures/expected/<name>.baseline.vN.json), patient expectation files
  under measures/expected/patients/<measureName>/, the [terminology]
  section of fhir4ds.toml, and the server-side .runlog.jsonl history.
- One WebSocket to /api/events for cell and workspace events.
- Playwright writes trace artifacts and test-results/ under the package.

## Invariants and traps

- Box char spans are the two-way sync contract and must match server split
  semantics exactly: line terminators belong to the preceding line
  (web/dev-server/src/boxes.ts:23-26, 34-40).
- spliceBox with includeMarker=false requires box.start to point at the
  marker's first char; a differently computed span splices at the wrong
  offset (web/dev-server/src/boxes.ts:104-108).
- renameDefine replaces the name globally across the buffer, including
  occurrences outside the box (web/dev-server/src/boxes.ts:125-128).
- runCell always syncs the current buffer before running, so running with
  a stale buffer silently overwrites kernel state
  (web/dev-server/src/App.tsx:506-507).
- Cell state maps are keyed by `box.name ?? ""`, so all non-define boxes
  share the empty-string key; per-cell lookups are only meaningful for
  define boxes (web/dev-server/src/App.tsx:1098, 1123, 1131, 1172).
- Cell events with a falsy cell name fall back to "" and land under that
  key (web/dev-server/src/App.tsx:406-408).
- Kernel restart marks previously ok/error cells stale but leaves other
  states untouched (web/dev-server/src/App.tsx:494-499).
- Reordering the NAV_SECTIONS array silently rebinds the Alt+1..Alt+7
  hotkeys (web/dev-server/src/App.tsx:116-124, 143-158).
- railSection === null means "show all sections", not "nav closed"; closing
  is the separate railClosed flag (web/dev-server/src/App.tsx:125-129,
  177-180).
- HttpTransport's get/post never check HTTP status; only unwrap-based
  methods surface diagnostics, so new POST wrappers copied from plain post
  silently return error envelopes as success
  (web/dev-server/src/http-transport.ts:102-114, 243-315).
- runCell/syncCells/onWorkspaceEvent swallow socket errors — callers get no
  signal that a run request never reached the server
  (web/dev-server/src/http-transport.ts:438, 444-452).
- The WebSocket is only reused while OPEN; CONNECTING returns the pending
  promise, with no reconnect policy beyond that
  (web/dev-server/src/http-transport.ts:59-71).
- Transport shape changes must keep both HttpTransport and the wasm fixture
  valid — that compile-time check is wasm-transport.ts's entire reason to
  exist (web/dev-server/src/wasm-transport.ts:2-5, 9).
- HealthInfo.terminology is presence-only and must never carry key
  material; api_key_set is a boolean (web/dev-server/src/transport.ts:80-85).
- TerminologyPreviewResult writes no disk; TerminologyImportResult writes a
  local valueset file with provenance — easy to swap and silently persist
  data (web/dev-server/src/transport.ts:233, 243).
- TerminologyDialog must call markInteracted on every field's onChange; a
  new field without it reintroduces the late-GET clobber bug
  (web/dev-server/src/TerminologyDialog.tsx:28-31, 48, 108, 121, 131, 144).
- Never add a field that accepts or displays the raw API key; only its
  env-var name is handled (web/dev-server/src/TerminologyDialog.tsx:7-8).
- ValueSetPane display column is documentation only and ignored for
  membership evaluation (web/dev-server/src/ValueSetPane.tsx:331, 334,
  358-359).
- Every valueset mutation must call onStaleChange(true); the amber
  restart-kernel badge persists until a kernel restart
  (web/dev-server/src/ValueSetPane.tsx:115, 139, 186-189).
- ValueSet grid drafts and React keys are array indexes; server-triggered
  reorders shift drafts silently (web/dev-server/src/ValueSetPane.tsx:39,
  138, 339, 343).
- ParamsPane edits are stateless transforms: each edit must thread the
  returned text via onText or the shared editor buffer desyncs
  (web/dev-server/src/ParamsPane.tsx:49-61).
- An empty parameter default input means "no default" (sent as null), not
  an empty-string default (web/dev-server/src/ParamsPane.tsx:56).
- MeasurePane POPULATIONS order is a contract with the server's
  POPULATION_ORDER; reordering client-side breaks correspondence
  (web/dev-server/src/MeasurePane.tsx:11).
- Measure JSON is never auto-saved: each action re-scaffolds and the last
  in-memory scaffold is what runs (web/dev-server/src/MeasurePane.tsx:171,
  235, 319).
- Capture in ExpectedResultsPane only seeds state; expectations are not
  persisted until Save, and removePatient deletes the persisted file
  immediately, before any Save (web/dev-server/src/ExpectedResultsPane.tsx:
  107, 115, 180).
- The resource builder encodes array elements as path#N and writers must
  strip the suffix; setAtPath silently drops edits with out-of-range
  indexes (web/dev-server/src/ResourceBuilderPane.tsx:296, 489, 739-744).
- The builder's typed parse converts numeric-looking strings to numbers,
  so codes/ids like "007" become numbers in the saved JSON
  (web/dev-server/src/ResourceBuilderPane.tsx:715, 392-397).
- Curated code bindings are a client-side limitation: the schema tree
  carries no valueSet metadata, so unbound codes fall back to free text
  (web/dev-server/src/ResourceBuilderPane.tsx:74-78, 87-93).
- VdPane never saves; the Run button is disabled while the buffer is dirty
  because edits must round-trip through the file writer elsewhere
  (web/dev-server/src/VdPane.tsx:200, 231).
- Build output lands outside the package in fhir4ds/devserver/static and is
  emptied every build — hand-placed files there are destroyed
  (vite.config.ts:21-22).
- The dedupe list (react, react-dom, @monaco-editor/react) is what keeps a
  single copy of each despite the wasm-demo alias; removing it risks
  duplicate React instances (vite.config.ts:12-18).
- The Playwright config never starts a server: tests fail with connection
  errors unless the Python server is listening on 127.0.0.1:18901 with the
  UI already built into fhir4ds/devserver/static
  (playwright.config.ts:3-4, 12-13).
- The suite is deliberately serial (fullyParallel:false, workers:1);
  raising parallelism may break tests sharing server state
  (playwright.config.ts:7, 10).
- Duplicated files must be mirrored by hand when fixed: ErrorBoundary,
  ResourceBuilder logic and EvidenceModal have near-copies in
  web/wasm-demo/src (ErrorBoundary.tsx notes; ResourceBuilderPane.tsx:557
  area; EvidenceModal.tsx:60-64), and cells.ts duplicates
  web/cql-cleanroom/src/lib/cells.ts and fhir4ds/devserver/cells.py
  (web/dev-server/src/cells.ts:4).

## Open questions

- cells.ts has no non-test caller found in dev-server; whether it is
  imported via a bundler alias or is currently dead code could not be
  established from this file alone (web/dev-server/src/cells.ts notes,
  Open questions).
- Similarly, TestsPane has no importing module in the repo besides itself —
  mounted dynamically, newly added, or dead code is unknown
  (web/dev-server/src/TestsPane.tsx notes, Open questions).
- Whether QuantityInput in ResourceBuilderPane (no caller found) is planned
  for use or should be deleted, and which copy of the builder logic is
  authoritative between dev-server and wasm-demo, is unclear
  (web/dev-server/src/ResourceBuilderPane.tsx notes, Open questions).
- Whether the server-side split_boxes accepts [name: ...] labels with the
  same charset as the client MARKER regex — parity not verifiable from
  boxes.ts (web/dev-server/src/boxes.ts notes, Open questions).
- What the `schema` version number present on nearly every transport result
  is versioned against, and what transport.ts lines 501-547 add, is unknown
  (web/dev-server/src/transport.ts notes, Open questions).
- Intended reconnect policy after an abnormal WebSocket close, and whether
  the server ever returns non-200 statuses the client should distinguish
  (web/dev-server/src/http-transport.ts notes, Open questions).
- Whether an omitted base_url/timeout_seconds in the terminology config
  POST resets or keeps the server value, and the intent of the always-null
  assignment at TerminologyDialog.tsx:83
  (web/dev-server/src/TerminologyDialog.tsx notes, Open questions).
- Whether the backend matches patient expectations by id or full subject
  reference (patientOf takes the last path segment), and what
  testsExpectedSave's r.count counts
  (web/dev-server/src/ExpectedResultsPane.tsx notes, Open questions).
- Which command builds the UI into fhir4ds/devserver/static and starts the
  Python server on port 18901 for the e2e suite, and whether CI sets the
  CI env var for this package (playwright.config.ts notes, Open questions).
- Whether the server guarantees newest-first ordering of runsList results,
  claimed by a comment but not enforced client-side
  (web/dev-server/src/RunHistoryPane.tsx notes, Open questions).
- Whether transport.patientResources and the direct
  /api/patient/resources fetch return the same entry shape
  (web/dev-server/src/PatientSlideOut.tsx notes, Open questions).
- The exact role of the dev-server app relative to the other web apps
  (viewing-room, cql-clinic, cql-cleanroom, wasm-demo) was flagged as not
  determinable from main.tsx alone (web/dev-server/src/main.tsx notes,
  Open questions).
