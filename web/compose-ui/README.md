# @fhir4ds/compose-ui — the shared composer right pane (R21 as corrected by R24)

ONE implementation of the composer's node surface for `web/viewing-room` and
`web/cql-cleanroom`. Pure composition logic stays in `web/shared/compose`
(no React); React components live here.

## The package is never installed

There is no workspace and no `npm install` step. Each consuming app wires the
bare specifier `@fhir4ds/compose-ui` to this directory's `src/`:

| wire | where | why |
|---|---|---|
| `resolve.alias` | the app's `vite.config.ts` (`COMPOSE_UI_SRC`) | Vite compiles the TS/TSX source from `web/compose-ui/src` in dev AND in the build |
| `resolve.dedupe` | same | every `react` / `react-dom` / `monaco-editor` / `@monaco-editor/react` import inside the package resolves to the CONSUMING app's copy — one React, one Monaco per page |
| `paths` | the app's `tsconfig.json` | the same source for type-checking; the package lives outside the app, so its peers are pointed at the app's `node_modules` (`tsc -b` fails loudly when a new peer is missing there) |
| `@import` | the first line of the app's `src/styles.css` | pulls `compose-ui.css` into the app's ONE stylesheet |

Each app pins all four in `tests/unit/composeUiWiring.test.ts`.

## Styles and the shadow root

`src/compose-ui.css` holds every rule the package renders. It is `@import`ed
by each app's `styles.css`, so Vite inlines it into that app's single
stylesheet — nothing is fetched at runtime by the package:

- standalone build: the stylesheet is `<link>`ed;
- web-component build: the same stylesheet reaches the shadow root twice over
  (inlined through `styles.css?inline`, and fetched as `assets/app.css`);
- dev: Vite injects the stylesheet; an edit to `compose-ui.css` or to a
  component hot-reloads in the consuming app.

Every rule is namespaced `compose-*` — including the results chrome that used
to be generic (`.table-wrap`, `table.results`, `.row-count`, `.empty-hint`,
`.null-chip`, `.json-cell`, `pre.sql-view`, `.diagnostic-card` are now
`.compose-table-wrap`, `table.compose-results`, `.compose-empty-hint`,
`.compose-null-chip`, `.compose-json-cell`,
`pre.compose-sql-view`, `.compose-diagnostic-card`; RV-T4C-04). The `.compose-row-count` line is gone
(owner batch 6, 2026-12-05): a result's size is stated by the run's statistics in
`.compose-results-footer`, the one footer row that also holds the pager. The elements
still carry the generic class beside it, so an app's own legacy rule does not
change — those legacy spellings are now the ONE place a future app class could
collide, and neither app defines any of them today. Colour comes from the
variables both apps define on `:root` (`--err`, `--warn`, `--border`,
`--bg-elevated`, …): a new variable must be defined by both apps' `:root`, and
a selector must not collide with an app's own class. Keep it that way.

## Rules

- `package.json` has `peerDependencies` only. Never add a `dependencies`
  entry for React, react-dom, monaco-editor or @monaco-editor/react (a nested
  copy would be a SECOND React and break hooks). Anything else the package
  needs must also be installed in BOTH apps and listed in `resolve.dedupe` +
  tsconfig `paths` of both.
- Never import from `web/viewing-room` or `web/cql-cleanroom` here (and never
  from one app into the other). Types an app passes in are structural (see
  `NoticeDiagnostic`).
- Check the package alone with
  `cd web/compose-ui && npx --prefix ../viewing-room tsc -p tsconfig.json --noEmit`
  (it type-checks against the viewing room's installed peers); the binding
  check is each app's `npx tsc -b --noEmit`.

## The pane (R21 as corrected by R24)

`ComposePane` owns everything about the SELECTED node: the optional tab strip
slot, the node bar (label, the app's `nodeBarExtra`, SQL | JSON, "Depends on"
picker + the label-only chips), the node's editor, and — when `showOutput` is
true, the default — the code | output boundary (measured limits), the output
(`ResultsTable` with `ComposeNotice` above it, or `SqlView` + `HowItRan`) and
the results-footer status line, and `ResultsTable` **pages** a node's result through `PagingBar`
(`RESULT_PAGE_SIZE` = 10 rows, the same size the CQL Cleanroom's tables page at — one constant in
`web/shared/compose/paging.ts`; prev/next + first/last, `1–10 of 1,461` and `page 1 of 147`, Home/End
and the arrow keys while the pager has focus, every control disabled on a one-page result).
`ComposeTabStrip` is a standalone controlled
component so an app can mount it above the pane — or, like the CQL Cleanroom,
not at all: it lists its Views and Queries in its drawer and passes
`showOutput={false}`, because ITS console is the only place results appear and
it renders the same `ComposeNotice`, `ResultsTable`, `HowItRan` and status line
(R30). The three "+" choices are `ComposeAddItems` (one list, both apps) and the
anchoring hook is the exported `useAnchoredMenu`.

```ts
interface ComposePaneProps {
  text: string; onChange(next: string): void;              // the app's document is the source of truth
  activeLabel: string | null; onActiveLabelChange(l: string | null): void;
  onTargetChange(t: NodeTarget): void;                     // the node the next run targets
  run: RunEnvelope | null;                                 // whatever transport produced it
  outputTab: OutputTab; onOutputTabChange(t: OutputTab): void;
  showOutput?: boolean;                                    // false: the editor alone (the app shows the results)
  unavailable: string | null;                              // why composition is disabled, if it is
  vdResource: string | null;                               // the 0-row hint names it
  tabs?: ReactNode;                                        // the app's tab strip (none in the Cleanroom)
  nodeBarExtra?(node: ComposeNode): ReactNode;             // the Cleanroom's per-View source selector
  editorState?(s: ComposeEditorState): void;               // editors for the app's hooks/tests
  resetKey?: string;                                       // remount the editing state (a loaded composition)
}
```

`RunEnvelope` (`./types`) is structural: seq, running, ranAt, columns, rows,
sql, diagnostics, steps, viewKinds, rowsFrom, status. The APP runs — the pane
never imports a worker, engine client or executor:

```ts
// the app's transport, typed by the package: the pane renders what it returns
const runNode: RunNodeFn = async (target, doc) => { /* the app's worker / engine client / staged source */ };
```

Adoption is the same in both apps: `ComposePane` inside a flex column with a
height, `text`/`onChange` wired to the app's document, `run` set from a
`runNode(target, document)` call the app owns, and `tabs` passed only by the
viewing room.
