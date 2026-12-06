/**
 * One row-cap wrapper for both apps (REV-W-004).
 *
 * The same Query document must run the same way in the viewing room and the Cleanroom. It did not: the
 * Cleanroom trimmed a trailing `;` before wrapping the statement in the cap and the viewing room did
 * not, so a body ending in `;` (legal SQL, and what a person pastes) ran in one app and failed with a
 * parser error at execution in the other.
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { cappedStatement } from "../../../shared/compose/rowCap";

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const read = (rel: string) => readFileSync(path.join(APP, rel), "utf8");

describe("cappedStatement", () => {
  it("wraps the statement and adds the cap", () => {
    expect(cappedStatement("SELECT 1 AS x", 5001)).toBe("SELECT * FROM (\nSELECT 1 AS x\n) AS _capped LIMIT 5001");
  });

  it("trims a trailing semicolon (and the whitespace/newline after it) so a pasted body still runs", () => {
    expect(cappedStatement("SELECT 1 AS x;", 5)).toContain("(\nSELECT 1 AS x\n)");
    expect(cappedStatement("SELECT 1 AS x;\n", 5)).toContain("(\nSELECT 1 AS x\n)");
    expect(cappedStatement("  SELECT 1 AS x  ;  \n\n", 5)).toBe("SELECT * FROM (\nSELECT 1 AS x\n) AS _capped LIMIT 5");
  });

  it("leaves inner semicolons and inner newlines alone", () => {
    const body = "SELECT 'a;b' AS x,\n       (SELECT 1) AS y";
    expect(cappedStatement(body, 3)).toBe(`SELECT * FROM (\n${body}\n) AS _capped LIMIT 3`);
  });

  it("is what BOTH apps call — no app may keep its own wrapper", () => {
    const viewingRoom = read("src/lib/executor.ts");
    const cleanroom = read(path.join("..", "cql-cleanroom", "src", "workers", "cleanroom.worker.ts"));
    for (const source of [viewingRoom, cleanroom]) {
      expect(source).toContain("cappedStatement(sql");
      // The old shapes: a hand-rolled subquery wrapper, or an inline `;` trim beside it.
      expect(source).not.toMatch(/`SELECT \* FROM \(\\n\$\{sql/);
    }
  });
});
