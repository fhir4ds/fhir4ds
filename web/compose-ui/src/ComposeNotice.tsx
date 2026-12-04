/**
 * The notice block in the results (Amendment 5, R11): every error and every
 * warning of the last run, ABOVE the table, in the panel the user is looking
 * at — the CQL Cleanroom's pattern (`SqlQueryPane.tsx`: one
 * `<strong>{severity}</strong> {message}` row per diagnostic). There is no
 * Diagnostics tab in the viewing room: the results are where the user is
 * when something goes wrong.
 *
 * - rendered only when there is something to say (a clean run shows NO
 *   block — never the words "No diagnostics");
 * - `role="alert"` when it holds an error, `role="status"` otherwise;
 * - its heading names the node the diagnostics belong to (`<Kind> <label>`,
 *   from the run's status, as the footer names it).
 */

import type { NoticeDiagnostic } from "./noticeTypes";
import { nodeName, type NodeRef } from "../../shared/compose/composeStatus";

/** A diagnostic without an explicit `warning` severity is an error (the envelope's default). */
export const severityOf = (d: NoticeDiagnostic): "error" | "warning" => (d.severity === "warning" ? "warning" : "error");

export function ComposeNotice({ diagnostics, node }: { diagnostics: NoticeDiagnostic[]; node: NodeRef | null }) {
  if (diagnostics.length === 0) return null;
  const hasError = diagnostics.some((d) => severityOf(d) === "error");
  return (
    <div className="compose-notice" data-testid="compose-notice" role={hasError ? "alert" : "status"} data-node={node ? nodeName(node) : ""}>
      <div className="compose-notice-heading">
        {node ? nodeName(node) : "The workspace"}
        {hasError ? " could not run:" : ":"}
      </div>
      <ul className="compose-notice-list">
        {diagnostics.map((d, i) => {
          const severity = severityOf(d);
          return (
            <li key={i} className={`compose-diagnostic-card diagnostic-card compose-notice-row${severity === "warning" ? " compose-notice-warning" : ""}`} data-testid="compose-notice-row" data-severity={severity}>
              <strong>{severity}</strong> · {d.code} — {d.message}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
