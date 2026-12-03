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
 * - Pure composition logic stays in web/shared/compose (no React).
 * - Styles live in ./compose-ui.css; each app's styles.css `@import`s it.
 */
export { ComposeNotice, severityOf } from "./ComposeNotice";
export type { NoticeDiagnostic } from "./noticeTypes";
