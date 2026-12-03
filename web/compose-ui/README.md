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

Rules use only class names the package renders (`compose-*`) and the colour
variables both apps define on `:root` (`--err`, `--warn`, `--border`,
`--bg-elevated`, …). Keep it that way: a new variable must be defined by both
apps' `:root`, and a selector must not collide with an app's own class.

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

Layout, the public surface and how the next components move in:
`fhir4ds-private/docs/prompts/.ai_loop/compose_ui_plumbing_handoff.md`.
