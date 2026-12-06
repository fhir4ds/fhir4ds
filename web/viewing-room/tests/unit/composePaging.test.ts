/**
 * Paging — the one page size both apps and both sections use (owner batch 5, 2026-12-05: "can you make
 * the view/query results pagable like the other section results?").
 *
 * The owner's own examples are the referees: a 1,461-row result pages (page 1 → next → last) and an
 * 8-row result is ONE page with the controls disabled. `pageOf` is what the pager renders from, so the
 * boundaries are pinned here rather than in a browser: first page, last page, a partial last page, the
 * clamping when a result shrinks under the page the user was on, and the row-range sentence.
 */

import { describe, expect, it } from "vitest";
import { RESULT_PAGE_SIZE, pageOf, pageRangeText, rowsOfPage } from "../../../shared/compose/paging";

const rows = (n: number) => Array.from({ length: n }, (_, i) => i + 1);

describe("RESULT_PAGE_SIZE", () => {
  it("is the CQL Cleanroom's own page size — one number for both sections", () => {
    // `web/cql-cleanroom/src/components/PaginatedTable.tsx` imports THIS constant; the pin is the value
    // its e2e suite asserts (`example-autorecalc.spec.ts` expects 10 rows on page 1 of the measure table).
    expect(RESULT_PAGE_SIZE).toBe(10);
  });
});

describe("pageOf", () => {
  it("is one page for a small result, with the first row range", () => {
    const view = pageOf(8, 0);
    expect(view).toEqual({ page: 0, pageCount: 1, start: 1, end: 8 });
  });

  it("pages a 1,461-row result and names the last page's range", () => {
    expect(pageOf(1461, 0)).toEqual({ page: 0, pageCount: 147, start: 1, end: 10 });
    expect(pageOf(1461, 1)).toEqual({ page: 1, pageCount: 147, start: 11, end: 20 });
    expect(pageOf(1461, 146)).toEqual({ page: 146, pageCount: 147, start: 1461, end: 1461 });
  });

  it("clamps a page that no longer exists (a smaller result than the page the user was on)", () => {
    const view = pageOf(8, 120);
    expect(view.page).toBe(0);
    expect(pageRangeText(view, 8)).toBe("1–8 of 8");
  });

  it("keeps a clean boundary exact (10 rows is one page, 11 is two)", () => {
    expect(pageOf(10, 0).pageCount).toBe(1);
    expect(pageOf(11, 1)).toEqual({ page: 1, pageCount: 2, start: 11, end: 11 });
  });

  it("is one empty page for a zero-row result (no division by zero, no page 0 of 0)", () => {
    const view = pageOf(0, 0);
    expect(view.pageCount).toBe(1);
    expect(pageRangeText(view, 0)).toBe("0 of 0");
  });
});

describe("rowsOfPage", () => {
  it("slices exactly the page's rows — the first and the last of a 1,461-row result", () => {
    const all = rows(1461);
    expect(rowsOfPage(all, pageOf(1461, 0))).toEqual(rows(10));
    expect(rowsOfPage(all, pageOf(1461, 1))[0]).toBe(11);
    expect(rowsOfPage(all, pageOf(1461, 146))).toEqual([1461]);
  });

  it("never drops or duplicates a row across the pages", () => {
    const all = rows(23);
    const seen = [0, 1, 2].flatMap((page) => rowsOfPage(all, pageOf(23, page)));
    expect(seen).toEqual(all);
  });
});

describe("pageRangeText", () => {
  it("reads like the app's own pager (an en dash, thousands separated)", () => {
    expect(pageRangeText(pageOf(1461, 1), 1461)).toBe("11–20 of 1,461");
    expect(pageRangeText(pageOf(5000, 0), 5000)).toBe("1–10 of 5,000");
  });
});
