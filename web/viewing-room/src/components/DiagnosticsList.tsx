/**
 * Diagnostics tab: two visually separate parts (feature plan §6.7 d).
 *
 * 1. *Diagnostics* — code + severity + message cards (design §4): real errors
 *    and warnings only. The tab label's count reads THIS list.
 * 2. *How this ran* — the three steps and the cache counters of the
 *    composition's last run (`howItRan`, shared with the Cleanroom).
 *    Information, never a diagnostic.
 */

import type { Diagnostic } from "../lib/protocol";
import type { ComposeStepsEnvelope } from "../../../shared/compose/composeSteps";
import { HOW_IT_RAN_TITLE, howItRan, NOT_RUN_YET, type ViewKinds } from "../../../shared/compose/composeReport";

/** `queryLabel`: the label of the Query node that ran — the envelope carries none for its SQLQuery target. */
export function DiagnosticsList({ diagnostics, steps, runSeq, viewKinds, queryLabel }: { diagnostics: Diagnostic[]; steps: ComposeStepsEnvelope | null; runSeq: number; viewKinds: ViewKinds; queryLabel?: string }) {
  const ran = steps ? howItRan(steps, viewKinds, queryLabel) : null;
  return (
    <>
      {diagnostics.length ? (
        <div data-testid="diagnostics-list">
          {diagnostics.map((d, i) => (
            <div key={i} className="diagnostic-card">
              <div className="diag-code">
                {d.code}
                {d.severity ? ` · ${d.severity}` : ""}
              </div>
              <div className="diag-message">{d.message}</div>
            </div>
          ))}
        </div>
      ) : (
        <div className="empty-hint">No diagnostics.</div>
      )}
      <section className="compose-how-it-ran" data-testid="compose-how-it-ran" aria-label={HOW_IT_RAN_TITLE}>
        <h3>{HOW_IT_RAN_TITLE}</h3>
        {!ran ? (
          <p className="compose-run-note">{NOT_RUN_YET}</p>
        ) : (
          <>
            <div className="compose-run-step" data-testid="compose-step-generate" data-status={ran.generate.status}>
              {ran.generate.line}
            </div>
            {ran.createSql.map((v) => (
              <pre className="compose-create-sql" data-testid={`compose-create-sql-${v.label}`} key={v.label}>
                {v.create_sql}
              </pre>
            ))}
            <div className="compose-run-step" data-testid="compose-step-create" data-status={ran.create.status}>
              {ran.create.line}
            </div>
            {ran.create.status === "not_run" ? (
              <span className="compose-create-summary" data-testid="compose-create-summary">
                {ran.create.summary}
              </span>
            ) : (
              <details className="compose-create-list" data-testid="compose-create-list">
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
            <div className="compose-run-step" data-testid="compose-step-execute" data-status={ran.execute.status}>
              {ran.execute.line}
            </div>
            <div className="compose-cache-report" data-testid="compose-cache-report" data-first-run={String(ran.firstRun)} data-run-seq={runSeq}>
              {ran.report}
            </div>
          </>
        )}
      </section>
    </>
  );
}
