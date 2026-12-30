# web/compose-ui — working notes

Architecture page: [docs/architecture/web__compose-ui.md](../../docs/architecture/web__compose-ui.md)

## Where things live

- All source in `web/compose-ui/src` (package npm name @fhir4ds/compose-ui, written as plain prose): `index.ts` is the barrel; components are ComposePane, ComposeEditor, ComposeTabStrip, ComposeAddItems, ComposeNotice, ResultsTable, ResultsFooter, PagingBar, Spinner, SqlView, HowItRan; hooks/helpers are useAnchoredMenu, noticeTypes, types; stylesheet `web/compose-ui/src/compose-ui.css`.
- Shared, React-free composition logic the package re-exports lives in `web/shared/compose` (composeDocument, composeStatus, composeSteps, composeReport, paging, portalHost, pickerWindow, queryLibrary, composeDrafts, focusedElement). Keep pure logic there, not in this package.
- Host integrations to check when changing the boundary: `web/viewing-room/src/App.tsx`, `web/cql-cleanroom/src/components/ComposerPane.tsx`, `web/cql-cleanroom/src/components/ResultsConsole.tsx`, `web/cql-cleanroom/src/components/nav/ComposeAddMenu.tsx`, and the Monaco setup in `web/viewing-room/src/lib/monaco-setup.ts`.
- There is no tests directory in this package; its tests live in the host apps, e.g. `web/viewing-room/tests/unit/composeUiBoundary.test.ts`, `web/viewing-room/tests/unit/composeUiWiring.test.ts`, `web/cql-cleanroom/tests/unit/composeUiBoundary.test.ts`, `web/cql-cleanroom/tests/unit/composeUiWiring.test.ts`.

## Rules to keep

- Peer-only dependencies: react, react-dom, monaco-editor and the Monaco wrapper @monaco-editor/react (plain prose) must stay peers in `web/compose-ui/package.json`; never nest a copy, never configure the Monaco loader inside this package — each app's monaco-setup does.
- Never import an app module (engine client, worker protocol, vite define). Only structural types cross the boundary: `web/compose-ui/src/types.ts` and `web/compose-ui/src/noticeTypes.ts` must stay import-free of app types; structural typing is the decoupling mechanism.
- Every edit commits by re-serialising the WHOLE document through onChange — no local mutation without a commit.
- Drafts and editor maps are keyed by node LABEL, never index. The exported kindOf in `web/compose-ui/src/ComposeTabStrip.tsx` and the private duplicate in `web/compose-ui/src/ComposeEditor.tsx` (line 127) are separate declarations — change the right one.
- Add-menu labels are product vocabulary (View / Query / Query from Library), never spec words (ViewDefinition / SQLView / SQLQuery); the canonical list is COMPOSE_ADD_CHOICES in `web/compose-ui/src/ComposeAddItems.tsx`, and the Cleanroom menu must keep consuming it so both UIs match.
- SqlView renders verbatim SQL only, never a rewritten or authored variant; placeholder text is passed per surface.
- ResultsFooter must render in every run state (pending, zero-row, failed): journeys and tests read its data attributes (data-run-seq from envelope seq) as the run signal.

## Traps

- documentId on ComposeEditor is required; a NEW value drops all per-node drafts (it means a document load). resetKey is separate: it remounts ComposeEditor and clears split state.
- An invalid JSON draft is never auto-discarded — only a valid draft is dropped, or the explicit Discard button. Don't "fix" this into discarding.
- severityOf treats any severity except the exact string "warning" as an error — "info"/"fatal" render as errors with role="alert".
- Duplicate node labels collide in tab React keys and test selectors (`web/compose-ui/src/ComposeTabStrip.tsx`, at lines 74 and 82).
- Splitter: host must mount the pane in a flex column with height, using the namespaced compose-splitter classes; ArrowUp SHRINKS the code area, ArrowDown grows it.
- PagingBar pages are zero-based in PageView but one-based in the DOM (data-page, label); test ids derive from the testId prop — a wrong base silently breaks selectors and focus recovery.
- useAnchoredMenu: style must be applied before the layout effect measures; outside-press detection must use composedPath (not closest) because of shadow roots; the document keydown listener is capturing and stops propagation.
- A failed run's RunEnvelope keeps the last good run's columns/rows named via rowsFrom — check status, don't treat rows as success.

## Running the tests

This package has no test directory of its own. Its behaviour is covered by the host apps' suites — the unit tests listed above under "Where things live", run from those apps' package roots (see each app's package.json scripts; the notes did not record the exact commands, so consult `web/viewing-room/package.json` and `web/cql-cleanroom/package.json` rather than guessing).

