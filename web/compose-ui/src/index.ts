/**
 * @fhir4ds/compose-ui — the shared composer right pane (R21 as corrected by
 * R24). ONE implementation of the node surface used by web/viewing-room and
 * web/cql-cleanroom.
 *
 * Rules (see .ai_loop/compose_ui_plumbing_handoff.md):
 * - React, react-dom, monaco-editor and @monaco-editor/react are PEER
 *   dependencies: every import resolves to the consuming app's copy (Vite
 *   `resolve.alias` + `resolve.dedupe`), so there is one React and one Monaco
 *   per page. Never add a `dependencies` entry that could nest React.
 * - The package imports no app module (no engine client, no worker protocol,
 *   no vite define): what crosses the boundary is STRUCTURAL (`./types`).
 * - Pure composition logic stays in web/shared/compose (no React).
 * - Styles live in ./compose-ui.css; each app's styles.css `@import`s it.
 * - The package never configures Monaco's loader: each app's monaco-setup
 *   does; the package only renders `@monaco-editor/react`'s `Editor`.
 *
 * Mount `ComposePane`; pass `ComposeTabStrip` as its `tabs` slot when the app
 * shows its nodes as tabs (the viewing room). README.md has the recipe.
 */
export { ComposePane } from "./ComposePane";
export type { ComposePaneProps, ComposePaneHandle } from "./ComposePane";
export { ComposeTabStrip, kindOf } from "./ComposeTabStrip";
export type { ComposeTabStripProps } from "./ComposeTabStrip";
export { ComposeAddItems, COMPOSE_ADD_CHOICES } from "./ComposeAddItems";
export type { ComposeAddChoice, ComposeAddKind } from "./ComposeAddItems";
export { useAnchoredMenu } from "./useAnchoredMenu";
export { ComposeNotice, severityOf } from "./ComposeNotice";
export type { NoticeDiagnostic } from "./noticeTypes";
export { ResultsTable } from "./ResultsTable";
export { ResultsFooter } from "./ResultsFooter";
export type { ResultsFooterProps, ResultsPage } from "./ResultsFooter";
export { PagingBar } from "./PagingBar";
export { Spinner } from "./Spinner";
export { SqlView } from "./SqlView";
export { HowItRan } from "./HowItRan";
export { nodeTabJson, parseComposeLeniently } from "./ComposeEditor";
export type { ComposeEditorHandle, ComposeEditorProps } from "./ComposeEditor";
export type { ComposeEditorState, OutputTab, ResultRow, RunEnvelope, RunNodeFn } from "./types";
export type { ComposeDocument, ComposeNode, NodeKind, NodeRef, NodeTarget, RowsFrom, RunStatus, ViewKinds } from "./types";
export { nodeLabelProblem, dependencyBadgeKind } from "../../shared/compose/composeDocument";
export { RESULT_PAGE_SIZE, pageOf, pageRangeText, rowsOfPage } from "../../shared/compose/paging";
export type { PageView } from "../../shared/compose/paging";
