/**
 * Verbatim generated SQL view (design §4: never rewritten).
 *
 * Owner batch 9 (2026-12-05): ONE viewer for every SQL surface. The Cleanroom's console had its own
 * framing (`.sql-viewer` frame + `.sql-pre` code block: the dark plate, 10 px padding, 11 px monospace,
 * its own scroll region) while the viewing room and the console's node tab rendered a bare `<pre>` with
 * different padding and no frame. This component IS the console's viewer, and every surface that shows SQL
 * (the viewing room's SQL tab, the Cleanroom's SQL tab for a View or a Query, and the Cleanroom's SQL tab
 * for a CQL evaluation) now renders it, so the same statement looks the same wherever it appears.
 *
 * Owner batch 9, item 3: a run may show a DIFFERENT statement from the one authored — `substituteRemoteReads`
 * points a declared `read_parquet('<url>')` at the session's table, so what ran is not what was written.
 * The EXECUTED form is what this shows; when the authored form differs, a small `Executed | Authored`
 * toggle makes the other one reachable (never a second header, never a hidden difference). When the two are
 * identical there is one form and no toggle — nothing to choose.
 */

import { useEffect, useRef, useState } from "react";
import { sqlForForm, type SqlForm, type SqlForms } from "../../shared/compose/sqlForms";

export interface SqlViewProps {
  /**
   * The two forms of the statement — what ran, and what was authored when it differs
   * (`shared/compose/sqlForms.ts::sqlForms`). One form means no toggle.
   */
  forms: SqlForms;
  /**
   * The `data-testid` of the `<pre>` that holds the statement. The Cleanroom's CQL SQL surface is
   * `sql-viewer` (its journeys read it), a node's is `sql-view` (both apps).
   */
  testId?: string;
}

export function SqlView({ forms, testId = "sql-view" }: SqlViewProps) {
  const [form, setForm] = useState<SqlForm>("executed");
  // A NEW statement starts at the executed form: a toggle left on `Authored` by a previous run would
  // otherwise open the next run on the wrong statement (and read as if it had run that way).
  const lastExecuted = useRef(forms.executed);
  useEffect(() => {
    if (lastExecuted.current === forms.executed) return;
    lastExecuted.current = forms.executed;
    setForm("executed");
  }, [forms.executed]);

  const shown = sqlForForm(forms, form);
  return (
    <div className="sql-viewer" data-testid={`${testId}-frame`} data-form={forms.differs ? form : undefined}>
      {forms.differs ? (
        <div className="sql-view-forms" role="group" aria-label="which form of the SQL to show" data-testid={`${testId}-forms`}>
          <button type="button" data-testid={`${testId}-form-executed`} aria-pressed={form === "executed"} onClick={() => setForm("executed")}>
            Executed
          </button>
          <button type="button" data-testid={`${testId}-form-authored`} aria-pressed={form === "authored"} onClick={() => setForm("authored")}>
            Authored
          </button>
        </div>
      ) : null}
      <pre className="sql-pre" data-testid={testId}>
        {shown ?? "-- run the view to see the generated SQL"}
      </pre>
    </div>
  );
}
