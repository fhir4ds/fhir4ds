# web.compose-ui — architecture
Part of: [fhir4ds](../../../../AGENTS.md).

## Purpose

The shared React component package (npm name @fhir4ds/compose-ui, plain prose — see `web/compose-ui/package.json`) that renders the composer right pane used by both host apps, the viewing room and the CQL Cleanroom: the node tab strip, the node editor box (label, dependency picker, SQL/JSON Monaco editors), the output region (results table, pager, run footer, diagnostics notice, SQL view, "How this ran" report), and the anchored-menu behaviour. It is deliberately presentation-only: it owns no document state, runs no queries, and never imports an app module — apps hand it the document as text plus a run envelope and receive every edit back through callbacks.

## Module map

All under `web/compose-ui/src`:

- `index.ts` — barrel / public entry point. Its header comment states the package rules: peer-only React/Monaco dependencies, structural-only boundary types, no Monaco loader configuration.
- `ComposePane.tsx` — the whole right pane: editor box plus optional output region (draggable code|output splitter, output tab strip table|sql, notice, results table, SQL view, HowItRan). Controlled component; imports no app module.
- `ComposeEditor.tsx` (733 lines) — the node box: lenient parsing, per-node drafts keyed by node label, commit-by-reserialisation through onChange, dependency picker, export of a node Bundle as a download.
- `ComposeTabStrip.tsx` — one tab button per node plus a "+" button with a portalled Add menu.
- `ComposeAddItems.tsx` — the single canonical list of add choices (View / Query / Query from Library) shared by both apps' menus.
- `useAnchoredMenu.ts` — portal dropdown menu: fixed positioning beside an anchor, keyboard navigation, outside-press close via composedPath.
- `ComposeNotice.tsx` + `noticeTypes.ts` — diagnostics notice block and the structural NoticeDiagnostic shape.
- `ResultsTable.tsx`, `ResultsFooter.tsx`, `PagingBar.tsx`, `Spinner.tsx` — paged results, run-statistics footer, pager controls, run spinner.
- `SqlView.tsx` — the single verbatim generated-SQL viewer shared by every surface.
- `HowItRan.tsx` — the run-steps report (Generate / Create / Execute + cache report).
- `types.ts` — the structural boundary types: RunEnvelope, RunNodeFn, ComposeEditorState, OutputTab, ResultRow.
- `compose-ui.css` — the package stylesheet (the notes could not confirm which classes it defines; see Open questions).

Pure composition logic lives outside the package in `web/shared/compose` (composeDocument, composeStatus, composeSteps, composeReport, paging, portalHost, pickerWindow, queryLibrary, composeDrafts, focusedElement) and is partly re-exported through `web/compose-ui/src/index.ts`.

## How it fits together

A host app mounts ComposePane with the document text, an onChange commit callback, the active node label, a RunEnvelope for the last run, and optionally a tabs slot (ComposeTabStrip) and nodeBarExtra. ComposePane renders ComposeEditor for the active node; ComposeEditor parses the text leniently (parseComposeLeniently), keeps per-node drafts keyed by node label, and commits every edit by re-serialising the whole document through onChange. The run target is simply the active tab — the app implements RunNodeFn itself and passes the resulting RunEnvelope back down; the pane never invokes it. Output rendering flows ComposePane → ResultsTable → ResultsFooter → PagingBar, with ComposeNotice above the table and HowItRan/SqlView in the SQL tab. Both host apps mount the same components: the viewing room in `web/viewing-room/src/App.tsx` (around lines 169 and 544) and the Cleanroom in `web/cql-cleanroom/src/components/ComposerPane.tsx` (around lines 41, 183, 500, 529) and `web/cql-cleanroom/src/components/ResultsConsole.tsx` (lines 497, 673-731, 702).

## Dependencies

In (what the package imports):
- Repo-internal, by relative path from `web/shared/compose`: composeDocument, composeStatus, composeSteps, composeReport, paging, portalHost, pickerWindow, queryLibrary, composeDrafts, focusedElement, plus the sibling modules of the package itself.
- External npm packages (peer dependencies, plain prose): react, react-dom, monaco-editor, and the Monaco wrapper @monaco-editor/react. The package must never nest its own copies; each app resolves them via Vite alias/dedupe (header of `web/compose-ui/src/index.ts`, lines 7-10).
- No app module is ever imported (engine client, worker protocol, vite define); only structural types cross the boundary (lines 11-12 of `web/compose-ui/src/index.ts`).

Out (who consumes the package):
- `web/viewing-room/src/App.tsx` — mounts ComposePane and ComposeTabStrip; consumes ComposePaneHandle, ComposeEditorState, OutputTab, RunEnvelope.
- `web/cql-cleanroom/src/components/ComposerPane.tsx`, `web/cql-cleanroom/src/components/ResultsConsole.tsx`, `web/cql-cleanroom/src/components/nav/ComposeAddMenu.tsx` — mount ComposePane, ResultsTable, ComposeNotice, HowItRan, SqlView, ComposeAddItems, useAnchoredMenu.
- Tests exercising the boundary live in the host apps, e.g. `web/viewing-room/tests/unit/composeUiBoundary.test.ts`, `web/viewing-room/tests/unit/composeUiWiring.test.ts`, `web/cql-cleanroom/tests/unit/composeUiBoundary.test.ts`, `web/cql-cleanroom/tests/unit/composeUiWiring.test.ts`.

## Resources

- One file write: exportNode in `web/compose-ui/src/ComposeEditor.tsx` (line 403) builds a Blob typed as application/fhir+json (MIME type, plain prose) of the active node's Bundle and triggers a browser download named by composeBundleFileName. No other file or network I/O exists in the package; everything else is pure DOM/React rendering.
- Monaco models: SQL editors use a Monaco path keyed to the node label; models are global by path and are disposed on unmount. The JSON editor is mounted on demand with no kept model (line 676 of `web/compose-ui/src/ComposeEditor.tsx`).

## Invariants and traps

- Peer-only dependencies: adding a nested React or configuring the Monaco loader inside the package is forbidden (header of `web/compose-ui/src/index.ts`, lines 7-10 and 15-16); each app's monaco-setup owns loader configuration.
- Every edit commits by re-serialising the WHOLE document through onChange; local mutation without a commit diverges the app's source of truth (`web/compose-ui/src/ComposeEditor.tsx`, comment at lines 26-30, commit at 182-190).
- Drafts and editor keys are keyed by node LABEL, never index; index keying handed out disposed editors (the T4c bug, lines 202-210 of `web/compose-ui/src/ComposeEditor.tsx`). Duplicate node labels collide in tab keys and test selectors (`web/compose-ui/src/ComposeTabStrip.tsx`, at lines 74 and 82).
- documentId is REQUIRED on ComposeEditor; a new value means a document LOAD and drops all per-node drafts even when labels match (REV-W-002, lines 90-100 of `web/compose-ui/src/ComposeEditor.tsx`).
- Editing is lenient: invalid labels or JSON stay editable; validation happens only at run time in the app. An invalid JSON draft is never discarded by picker/badge edits or the SQL/JSON switch; only a valid draft is dropped (lines 31-33 and 351-354 of `web/compose-ui/src/ComposeEditor.tsx`).
- The SQL shown must be exactly what ran — never rewritten (`web/compose-ui/src/SqlView.tsx`, header comment at lines 11-13). Two test-id families coexist by design: the Cleanroom CQL surface uses sql-viewer while node SQL uses sql-view (comment at lines 20-22).
- Controlled state everywhere: the pane never owns document, active node or output tab; splitter semantics are inverted-looking (ArrowUp shrinks the code area) and depend on a flex-column host with the namespaced compose-splitter classes (`web/compose-ui/src/ComposePane.tsx`, lines 15-20, 104, 125-130, 193-198).
- ResultsFooter renders in EVERY state (pending, zero-row, failed) — journeys use it as the run signal via data-run-seq from envelope seq, which must be monotonic per composition (`web/compose-ui/src/ResultsFooter.tsx` lines 13-16; `web/compose-ui/src/types.ts` line 33). A failed run keeps the last good run's rows, named via rowsFrom — check status, not row presence (`web/compose-ui/src/types.ts`, line 29).
- severityOf maps any diagnostic severity except the exact string "warning" to error — including "info" or "fatal" (`web/compose-ui/src/ComposeNotice.tsx`, line 20; `web/compose-ui/src/noticeTypes.ts`).
- A private duplicate of kindOf exists inside `web/compose-ui/src/ComposeEditor.tsx` (line 127) distinct from the exported one in `web/compose-ui/src/ComposeTabStrip.tsx` (line 27); editing one does not change the other.
- useAnchoredMenu must apply style before its layout effect measures, must write visibility both to the DOM and to React state, must use composedPath (not closest) for outside-press detection across shadow roots, and installs a capturing document keydown listener that stops propagation (`web/compose-ui/src/useAnchoredMenu.ts`, lines 24, 42-44, 79-91, 96-105).
- Product vocabulary, not spec words, in add-menu labels — never rename to ViewDefinition/SQLView/SQLQuery (`web/compose-ui/src/ComposeAddItems.tsx`, lines 8-10). The Cleanroom has its own structurally identical ComposeAddKind type in `web/cql-cleanroom/src/components/nav/ComposeAddMenu.tsx` (line 33).
- Paging is zero-based in the PageView but one-based in the DOM (`web/compose-ui/src/PagingBar.tsx`, lines 76 and 102-104); test ids derive from the testId prop, so a wrong base silently breaks every selector.
- Structural typing at the boundary is intentional: do not import app-specific types into `web/compose-ui/src/noticeTypes.ts` or `web/compose-ui/src/types.ts`.

## Open questions

- Which stylesheet defines the .compose-splitter, .compose-toolbar, .compose-output, .sql-viewer, .sql-pre, .compose-spinner and .compose-pager classes: the notes repeatedly could not locate them; `web/compose-ui/src/compose-ui.css` exists in the package but the notes never inspected it, and some classes may live in the host apps' stylesheets.
- Whether any app passes nodeBarExtra other than the Cleanroom's per-View source selector (stated in comments, not verified across apps).
- Which app-side implementations of RunNodeFn exist outside the viewing room's worker path `web/viewing-room/src/lib/engineClient.ts` is not established by the notes.
- Whether NoticeDiagnostic guarantees a severity field at all (default implied by comment, not verifiable from the notes).
- Enter/Space activation of the focused menu item is mentioned in the useAnchoredMenu header comment but not implemented there; it presumably relies on native button behaviour of the menu items — unconfirmed.

