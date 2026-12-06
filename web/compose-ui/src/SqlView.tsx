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
 * Owner, 2026-12-05: EXACTLY ONE statement, and it is what ran. The `Executed | Authored` pair is gone with
 * the remote-file substitution that created it — nothing rewrites a node's SQL for the engine any more, so
 * there is no second form to switch to, and no header above the statement.
 */

export interface SqlViewProps {
  /** The statement that ran (null while a run is pending or when it produced none). */
  sql: string | null;
  /**
   * The `data-testid` of the `<pre>` that holds the statement. The Cleanroom's CQL SQL surface is
   * `sql-viewer` (its journeys read it), a node's is `sql-view` (both apps).
   */
  testId?: string;
  /** Said in place of a statement when there is none (the surface knows which case it is). */
  placeholder?: string;
}

export function SqlView({ sql, testId = "sql-view", placeholder = "-- run the view to see the generated SQL" }: SqlViewProps) {
  return (
    <div className="sql-viewer" data-testid={`${testId}-frame`}>
      <pre className="sql-pre" data-testid={testId}>
        {sql ?? placeholder}
      </pre>
    </div>
  );
}
