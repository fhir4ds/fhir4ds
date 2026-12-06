/**
 * Session-table signatures must see UNQUOTED dependency references (REV-W-003).
 *
 * Shipped samples quote every label, so the quoted-only match looked fine; a hand-written Query that
 * writes `FROM person_source` got a signature blind to that View, so editing the View left the held
 * session table `reused` and the run answered stale rows. These cases are the rule, not the samples.
 */
import { describe, expect, it } from "vitest";
import { sessionSignatures, sqlReferencedLabels } from "../../../shared/compose/composeSqlRefs";

const PLAIN = "SELECT resource FROM resources";
const VIA = (spelling: string) => `SELECT p.id FROM ${spelling} AS p`;

describe("sqlReferencedLabels", () => {
  it("sees a label however it is spelled in the SQL", () => {
    expect(sqlReferencedLabels(VIA('"person_source"'), ["person_source"])).toEqual(["person_source"]);
    expect(sqlReferencedLabels(VIA("person_source"), ["person_source"])).toEqual(["person_source"]);
    // Unquoted identifiers resolve case-insensitively, so a differently-cased spelling is the same table.
    expect(sqlReferencedLabels(VIA("Person_Source"), ["person_source"])).toEqual(["person_source"]);
  });

  it("ignores string literals and comments", () => {
    expect(sqlReferencedLabels(`SELECT 'person_source' AS note FROM resources`, ["person_source"])).toEqual([]);
    expect(sqlReferencedLabels(`SELECT 1 -- person_source\nFROM resources`, ["person_source"])).toEqual([]);
    expect(sqlReferencedLabels(`SELECT 1 /* person_source */ FROM resources`, ["person_source"])).toEqual([]);
    // …but a quoted identifier inside a nested statement is a reference again.
    expect(sqlReferencedLabels(`SELECT * FROM (SELECT 1 AS x FROM "person_source") AS s`, ["person_source"])).toEqual([
      "person_source",
    ]);
  });

  it("does not match a label that is only a PREFIX of a longer identifier", () => {
    expect(sqlReferencedLabels(VIA("person_source_2026"), ["person_source"])).toEqual([]);
    expect(sqlReferencedLabels(`SELECT person_source_id FROM resources`, ["person_source"])).toEqual([]);
  });

  it("returns plan labels, not the SQL text, so callers can index their own maps", () => {
    expect(sqlReferencedLabels(`SELECT * FROM person WHERE person_source = 1`, ["person", "person_source"]).sort()).toEqual([
      "person",
      "person_source",
    ]);
  });
});

describe("sessionSignatures", () => {
  const plan = [
    { label: "person_source", sql: PLAIN },
    { label: "person_summary", sql: 'SELECT count(*) AS n FROM "person_source"' },
  ];

  it("folds a QUOTED dependency in (the samples' spelling)", () => {
    const before = sessionSignatures(plan);
    const after = sessionSignatures([{ label: "person_source", sql: `${PLAIN} WHERE true` }, plan[1]]);
    expect(after.get("person_summary")).not.toBe(before.get("person_summary"));
  });

  it("folds an UNQUOTED dependency in — the defect this rule exists for", () => {
    const unquoted = [
      { label: "person_source", sql: PLAIN },
      { label: "person_summary", sql: "SELECT count(*) AS n FROM person_source" },
    ];
    const before = sessionSignatures(unquoted);
    // Editing the View the Query names must change the Query's (here: the dependent view's) signature,
    // or the session table is reused with the previous shape's rows.
    const after = sessionSignatures([{ label: "person_source", sql: `${PLAIN} WHERE true` }, unquoted[1]]);
    expect(after.get("person_summary")).not.toBe(before.get("person_summary"));
    // An unchanged plan is an unchanged signature (the reuse path must still reuse).
    expect(sessionSignatures(unquoted)).toEqual(before);
    expect(before.get("person_summary")).toContain("SELECT count(*) AS n FROM person_source");
  });

  /**
   * QA-05B-001 — the fold runs to a FIXPOINT, not in plan order.
   *
   * A plan is `relatedArtifact` PICK order, so a dependency can be planned AFTER the view that reads it.
   * The old single pass folded `signatures.get(label) ?? ""`, so that reader's signature never moved when
   * its dependency was edited, and the held table kept answering with the previous shape's rows.
   */
  const reversed = [
    { label: "person_summary", sql: 'SELECT count(*) AS n FROM "person_source"' },
    { label: "person_source", sql: PLAIN },
  ];

  it("folds a dependency that is planned AFTER its reader", () => {
    const before = sessionSignatures(reversed);
    const after = sessionSignatures([reversed[0], { label: "person_source", sql: `${PLAIN} WHERE true` }]);
    expect(after.get("person_summary")).not.toBe(before.get("person_summary"));
    // An unchanged reversed plan is still an unchanged signature.
    expect(sessionSignatures(reversed)).toEqual(before);
  });

  it("does not care which order the entries are declared in", () => {
    expect(sessionSignatures(reversed).get("person_summary")).toBe(sessionSignatures(plan).get("person_summary"));
    expect(sessionSignatures(reversed).get("person_source")).toBe(sessionSignatures(plan).get("person_source"));
  });

  it("carries an edit through a chain declared back to front", () => {
    const chain = [
      { label: "c", sql: 'SELECT * FROM "b"' },
      { label: "b", sql: 'SELECT * FROM "a"' },
      { label: "a", sql: "SELECT 1" },
    ];
    const edited = [chain[0], chain[1], { label: "a", sql: "SELECT 2" }];
    const before = sessionSignatures(chain);
    const after = sessionSignatures(edited);
    for (const label of ["a", "b", "c"]) expect(after.get(label)).not.toBe(before.get(label));
  });

  it("terminates on a cycle and still couples every member to every edit", () => {
    const cycle = [
      { label: "a", sql: 'SELECT * FROM "b"' },
      { label: "b", sql: 'SELECT * FROM "a"' },
    ];
    // Bounded (the engine refuses a cycle anyway; the fold must not hang or return order-dependent text).
    const before = sessionSignatures(cycle);
    const after = sessionSignatures([{ label: "a", sql: 'SELECT * FROM "b" WHERE true' }, cycle[1]]);
    expect(after.get("a")).not.toBe(before.get("a"));
    expect(after.get("b")).not.toBe(before.get("b"));
  });

  it("does not fold in a label that appears only in a literal or a comment", () => {
    const literal = [
      { label: "person_source", sql: PLAIN },
      { label: "person_summary", sql: "SELECT 'person_source' AS note" },
    ];
    const before = sessionSignatures(literal);
    const after = sessionSignatures([{ label: "person_source", sql: `${PLAIN} WHERE true` }, literal[1]]);
    expect(after.get("person_summary")).toBe(before.get("person_summary"));
  });
});
