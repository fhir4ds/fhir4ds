# web/dev-server — working notes
> **DRAFT: awaiting Joel's review.** Not yet a source of truth.

Notebook-style React IDE for CQL authoring/evaluation, served by the Python
dev server. Architecture page: [docs/architecture/web__dev-server.md](../../docs/architecture/web__dev-server.md).

## Where things live

- src/App.tsx — the shell: owns buffer/cell/selection state, mounts every
  pane and dialog, keyboard shortcuts and layout dividers.
- src/boxes.ts — box projection over the buffer (split/splice/rename) and
  the shared Monaco theme; pure string functions.
- src/cells.ts — notebook-cell parsing mirroring fhir4ds/devserver/cells.py
  (no non-test caller found in this app).
- src/transport.ts — type-only Transport seam plus all wire shapes.
- src/http-transport.ts — the production Transport (REST + one /api/events
  WebSocket); src/wasm-transport.ts — compile-only engine-agnostic fixture.
- Panes: ValueSetPane, ParamsPane, MeasurePane, VdPane, DatasetPane,
  ResourceBuilderPane, ExpectedResultsPane, TestsPane, RunHistoryPane.
- Dialogs/modals: TerminologyDialog, PathPickerDialog, EvidenceModal,
  PatientSlideOut; crash shell: main.tsx + ErrorBoundary.
- vite.config.ts, playwright.config.ts — build and e2e config.

## Rules to keep

- Every pane talks to the transport, never to fetch/WebSocket directly
  (exceptions noted in the notes: App.tsx badge/peek fetches,
  PatientSlideOut full-resource fetch). Keep Transport changes compatible
  with BOTH HttpTransport and the wasm fixture — that dual check is the
  whole point of wasm-transport.ts.
- Box char spans are the two-way sync contract with the server split;
  never change the line-terminator or marker-offset semantics in boxes.ts.
- runCell syncs the whole buffer before running; keep that ordering.
- Panes that mutate server state must raise their callbacks
  (onStaleChange(true) for valuesets; onText threading in ParamsPane) —
  skipping them desyncs the editor buffer or leaves the kernel stale
  silently.
- Terminology config: env-var NAME only, never the key value; call
  markInteracted on every new field's onChange or a late GET clobbers edits.
- MeasurePane POPULATIONS order must match the server's POPULATION_ORDER.
- Mirror hand-fixes into the parallel copies in web/wasm-demo
  (ErrorBoundary, ResourceBuilder logic, EvidenceModal pattern) and keep
  cells.ts in sync with fhir4ds/devserver/cells.py and
  web/cql-cleanroom/src/lib/cells.ts.
- Vite dedupe list (react, react-dom, @monaco-editor/react) stays; the
  @wasm-demo alias compiles wasm-demo sources with this package's deps.
- New backend routes need matching Vite proxy entries in dev
  (only /api and /health are proxied today).

## Traps

- HttpTransport get/post never check HTTP status; only unwrap-based
  methods surface diagnostics — a copied POST wrapper can silently return
  error envelopes as success.
- Socket errors in runCell/syncCells/onWorkspaceEvent are swallowed; no
  reconnect policy beyond reuse-while-OPEN.
- Cell state maps are keyed by `box.name ?? ""` — all non-define boxes
  share the empty-string key.
- renameDefine replaces the define name globally across the buffer.
- Build output goes to fhir4ds/devserver/static and is emptied every
  build — never hand-place files there.
- Playwright tests do NOT start a server: the Python server must be
  listening on 127.0.0.1:18901 with the UI already built, and the port
  must stay in sync with tests/e2e/cells.spec.ts.
- ValueSet grid drafts/keys are array indexes; server reorders shift them
  silently. ParamsPane: an empty default means "no default" (null).
- ResourceBuilder: array elements encode as path#N (strip the suffix in
  new writers); numeric-looking strings are coerced to numbers, so ids
  like "007" become numbers.
- localStorage keys dev.railW / dev.outFrac persist the layout.
- Possible dead code (do not assume used): cells.ts, TestsPane,
  QuantityInput in ResourceBuilderPane — see Open questions in the
  architecture page.

## Running tests

- E2E: npm script test:e2e (playwright test) in this package. It is
  serial, chromium-only, and requires the Python dev server on 127.0.0.1:18901
  serving a pre-built UI from fhir4ds/devserver/static — start the server
  and build the UI first; there is no webServer block.
- No pytest suite applies to this TypeScript package; the Python-side
  devserver package owns its own tests.
