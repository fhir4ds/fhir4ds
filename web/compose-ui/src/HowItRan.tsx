/**
 * "How this ran" — the three steps and the cache counters of the
 * composition's last run (`howItRan`, shared with the Cleanroom), as
 * INFORMATION in the SQL tab (Amendment 5, R11): three collapsed steps
 * under the generated SQL, so the surface stays the nodes and the rows.
 *
 *   ① Generate — a collapsed row; opened, ONE collapsed `CREATE VIEW <label>`
 *      line per view, each of which opens to that view's SQL.
 *   ② Create   — a collapsed row; opened, the list of views the engine holds
 *      with their columns.
 *   ③ Execute — one visible line.
 *
 * The cache report is one VISIBLE line under the steps, outside every
 * `<details>`: it needs no click to be read. Every step's status and text
 * are the `<summary>` (assertable without expanding). This is NOT a
 * diagnostic list — errors and warnings are the notice block in the results.
 */

import type { ComposeStepsEnvelope } from "../../shared/compose/composeSteps";
import { HOW_IT_RAN_TITLE, howItRan, NOT_RUN_YET, type ViewKinds } from "../../shared/compose/composeReport";

/** `queryLabel`: the label of the Query node that ran — the envelope carries none for its SQLQuery target. */
export function HowItRan({ steps, runSeq, viewKinds, queryLabel }: { steps: ComposeStepsEnvelope | null; runSeq: number; viewKinds: ViewKinds; queryLabel?: string }) {
  const ran = steps ? howItRan(steps, viewKinds, queryLabel) : null;
  return (
    <section className="compose-how-it-ran" data-testid="compose-how-it-ran" aria-label={HOW_IT_RAN_TITLE}>
      <h3>{HOW_IT_RAN_TITLE}</h3>
      {!ran ? (
        <p className="compose-run-note">{NOT_RUN_YET}</p>
      ) : (
        <>
          <details className="compose-run-step" data-testid="compose-step-generate" data-status={ran.generate.status}>
            <summary>{ran.generate.line}</summary>
            {ran.createSql.map((v) => (
              <details className="compose-create-sql-row" data-testid={`compose-create-sql-${v.label}`} key={v.label}>
                <summary>CREATE VIEW {v.label}</summary>
                <pre className="compose-create-sql">{v.create_sql}</pre>
              </details>
            ))}
          </details>
          <details className="compose-run-step" data-testid="compose-step-create" data-status={ran.create.status}>
            <summary>{ran.create.line}</summary>
            {ran.create.status === "not_run" ? (
              <span className="compose-create-summary" data-testid="compose-create-summary">
                {ran.create.summary}
              </span>
            ) : (
              <details className="compose-create-list" data-testid="compose-create-list" open>
                <summary data-testid="compose-create-summary">{ran.create.summary}</summary>
                <ul>
                  {ran.create.held.map((v) => (
                    <li key={v.label}>
                      <strong>{v.label}</strong> ({v.columns.length}): {v.columns.join(", ")}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </details>
          <div className="compose-run-step" data-testid="compose-step-execute" data-status={ran.execute.status}>
            {ran.execute.line}
          </div>
          {ran.sources.map((source) => (
            <div className="compose-remote-source" data-testid="compose-remote-source" data-status={source.status} data-origin={source.origin ?? ""} data-url={source.url} key={source.url}>
              {source.line}
            </div>
          ))}
          {ran.sessionTables.map((table) => (
            <div className="compose-session-table" data-testid={`compose-session-table-${table.label}`} data-status={table.status} key={table.label}>
              {table.line}
            </div>
          ))}
          <div className="compose-cache-report" data-testid="compose-cache-report" data-first-run={String(ran.firstRun)} data-run-seq={runSeq}>
            {ran.report}
          </div>
        </>
      )}
    </section>
  );
}
