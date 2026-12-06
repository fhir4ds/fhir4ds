/**
 * Which SQL a surface shows (owner batch 9, 2026-12-05).
 *
 * The run's envelope carries two statements when it substituted a declared remote read: what the engine
 * EXECUTED (`read_parquet('<url>')` replaced by the session's table — the `substituteRemoteReads` result) and
 * what the document AUTHORED. The promise these tests pin, in the owner's terms: "show what actually ran …
 * and keep the authored form reachable with a small toggle … if the authored and executed forms are
 * identical, show one form and no toggle."
 */

import { describe, expect, it } from "vitest";
import { authoredSqlOf, sqlDocument, sqlDocumentForms, sqlForForm, sqlForms } from "../../../shared/compose/sqlForms";

const URL = "https://example.org/concept-map.parquet";
const TABLE = "__cr_remote_concept_map_1a2b3c4d";

describe("sqlForms", () => {
  it("one form when the run substituted nothing — no authored text, no toggle", () => {
    const same = 'CREATE OR REPLACE VIEW "v" AS SELECT 1';
    expect(sqlForms(same, same)).toEqual({ executed: same, authored: null, differs: false });
    expect(sqlForms(same, null)).toEqual({ executed: same, authored: null, differs: false });
    expect(sqlForms(same, undefined)).toEqual({ executed: same, authored: null, differs: false });
  });

  it("two forms when the executed statement is not the authored one", () => {
    const executed = `CREATE OR REPLACE VIEW "m" AS SELECT * FROM "${TABLE}"`;
    const authored = `CREATE OR REPLACE VIEW "m" AS SELECT * FROM read_parquet('${URL}')`;
    const forms = sqlForms(executed, authored);
    expect(forms.differs).toBe(true);
    expect(forms.executed).toBe(executed);
    expect(forms.authored).toBe(authored);
    // The default is what RAN: the authored `read_parquet('<url>')` is never the first thing seen.
    expect(sqlForForm(forms, "executed")).toBe(executed);
    expect(sqlForForm(forms, "authored")).toBe(authored);
  });

  it("nothing ran: no form at all, and asking for the authored one answers nothing", () => {
    const forms = sqlForms(null, "authored text");
    expect(forms).toEqual({ executed: null, authored: null, differs: false });
    expect(sqlForForm(forms, "authored")).toBeNull();
    expect(sqlForForm(forms, "executed")).toBeNull();
  });

  it("asking for the authored form when there is only one form answers that one", () => {
    const forms = sqlForms("SELECT 1", "SELECT 1");
    expect(sqlForForm(forms, "authored")).toBe("SELECT 1");
  });
});

describe("authoredSqlOf", () => {
  const executed = "SELECT * FROM \"t\"";
  it("pairs the envelope's authored_sql with the statement on screen", () => {
    expect(authoredSqlOf({ sql: executed, authored_sql: "SELECT * FROM read_parquet('u')" }, executed)).toBe("SELECT * FROM read_parquet('u')");
  });

  it("refuses to pair another run's authored text with this run's statement", () => {
    // A failed run keeps the last successful run's SQL while the envelope describes the failure.
    expect(authoredSqlOf({ sql: "SELECT * FROM \"other\"", authored_sql: "SELECT * FROM read_parquet('u')" }, executed)).toBeNull();
  });

  it("no envelope, no statement, or no authored_sql → nothing to pair", () => {
    expect(authoredSqlOf(null, executed)).toBeNull();
    expect(authoredSqlOf({ sql: executed }, executed)).toBeNull();
    expect(authoredSqlOf({ sql: executed, authored_sql: "x" }, null)).toBeNull();
  });
});

describe("sqlDocument / sqlDocumentForms — the SQL tab's document for one run", () => {
  const views = [
    { create_sql: `CREATE OR REPLACE VIEW "map" AS SELECT * FROM read_parquet('${URL}')`, executed_sql: `CREATE OR REPLACE VIEW "map" AS SELECT * FROM "${TABLE}"` },
    { create_sql: 'CREATE OR REPLACE VIEW "a" AS SELECT 1' },
  ];
  const executedStatement = 'SELECT * FROM "a"';
  const authoredStatement = `SELECT * FROM "a" JOIN read_parquet('${URL}') m ON true`;

  it("the executed document names the session table and carries no URL", () => {
    const doc = sqlDocument(views, executedStatement, "executed")!;
    expect(doc).toContain(`-- ① Generated: one CREATE VIEW per View (2)`);
    expect(doc).toContain(TABLE);
    expect(doc).not.toContain(URL);
    expect(doc).not.toContain("read_parquet");
    expect(doc).toContain("-- ③ Executed");
    // A view whose statement was not substituted keeps its authored text (there is nothing else to show).
    expect(doc).toContain('CREATE OR REPLACE VIEW "a" AS SELECT 1');
  });

  it("the authored document keeps the URL, so the toggle has something to show", () => {
    const doc = sqlDocument(views, authoredStatement, "authored")!;
    expect(doc).toContain(`read_parquet('${URL}')`);
    expect(doc).not.toContain(TABLE);
  });

  it("both forms differ → a toggle; identical → one form and no toggle", () => {
    const diff = sqlDocumentForms(views, executedStatement, authoredStatement);
    expect(diff.differs).toBe(true);
    expect(diff.authored).toContain(`read_parquet('${URL}')`);
    expect(diff.executed).not.toContain(URL);

    const same = sqlDocumentForms([views[1]], 'SELECT * FROM "a"', 'SELECT * FROM "a"');
    expect(same.differs).toBe(false);
    expect(same.authored).toBeNull();
    expect(same.executed).toContain('-- ③ Executed');
  });

  it("a run that planned no views is just its statement", () => {
    expect(sqlDocument([], "SELECT 1", "executed")).toBe("SELECT 1");
    expect(sqlDocument([], null, "executed")).toBeNull();
  });
});
