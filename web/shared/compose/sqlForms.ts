/**
 * Which form of a statement a SQL surface shows (owner batch 9, 2026-12-05: "the SQL tab shows the authored
 * statement, which still contains read_parquet('<url>') even though the run substituted a session table").
 *
 * A run has two statements when it reads a DECLARED remote file: the one the document AUTHORED
 * (`read_parquet('<url>')`) and the one the engine EXECUTED (`substituteRemoteReads` points that call at the
 * session's table). The executed form is what ran, so it is what the surface shows by default; the authored
 * form stays reachable behind a toggle. When nothing was substituted they are the SAME statement, and a
 * toggle between two identical blocks would be a lie — so there is one form and no toggle.
 *
 * Pure on purpose: this is the whole decision, and it is tested on its own.
 */

export type SqlForm = "executed" | "authored";

export interface SqlForms {
  /** What ran. */
  executed: string | null;
  /** What was written, when it differs from `executed`; null when the two are the same statement. */
  authored: string | null;
  /** True when there are two forms to choose between (and a toggle belongs on screen). */
  differs: boolean;
}

/** The two forms of one statement — `authored` is kept only when it differs from `executed`. */
export function sqlForms(executed: string | null, authored: string | null | undefined): SqlForms {
  if (executed === null) return { executed: null, authored: null, differs: false };
  if (authored === null || authored === undefined || authored === executed) {
    return { executed, authored: null, differs: false };
  }
  return { executed, authored, differs: true };
}

/** The text to render for a chosen form (an absent authored form falls back to what ran). */
export function sqlForForm(forms: SqlForms, form: SqlForm): string | null {
  if (form === "authored" && forms.differs) return forms.authored;
  return forms.executed;
}

/**
 * The authored counterpart of the statement an APP is showing, from the envelope that produced it.
 *
 * A failed run keeps the last successful run's `sql` while the envelope describes the failure, so the
 * envelope's own `sql` must equal what is on screen before its `authored_sql` may be paired with it —
 * otherwise the toggle would show one run's authored text beside another run's executed text.
 */
export function authoredSqlOf(envelope: { sql?: string; authored_sql?: string } | null | undefined, executed: string | null): string | null {
  if (!envelope || !executed) return null;
  if (envelope.sql !== executed) return null;
  return envelope.authored_sql ?? null;
}

/** One planned view's statement, as the run reported it (both forms, when they differ). */
export interface StatementView {
  create_sql: string;
  executed_sql?: string;
}

/**
 * The SQL tab's document for one run: a `① Generated` block (one `CREATE VIEW` per planned view, in plan
 * order) followed by the statement that produced the rows. `form` picks which TEXT — what ran
 * (`executed_sql ?? create_sql`) or what the document authored. A run that planned no views is just its
 * statement.
 */
export function sqlDocument(views: readonly StatementView[], statement: string | null, form: SqlForm): string | null {
  if (views.length === 0) return statement;
  const head = `-- ① Generated: one CREATE VIEW per View (${views.length})\n${views
    .map((v) => `${(form === "executed" ? v.executed_sql ?? v.create_sql : v.create_sql).trim().replace(/;$/, "")};`)
    .join("\n\n")}`;
  return statement ? `${head}\n\n-- ③ Executed\n${statement}` : head;
}

/** Both forms of one run's SQL document — `differs` is false, one form and no toggle, when nothing was substituted. */
export function sqlDocumentForms(
  views: readonly StatementView[],
  executedStatement: string | null,
  authoredStatement: string | null | undefined,
): SqlForms {
  return sqlForms(sqlDocument(views, executedStatement, "executed"), sqlDocument(views, authoredStatement ?? executedStatement, "authored"));
}
