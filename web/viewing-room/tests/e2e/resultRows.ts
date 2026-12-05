/**
 * A View or Query's result PAGES (owner batch 5, 2026-12-05: "can you make the view/query results
 * pagable like the other section results?"). The shared `ResultsTable` shows ONE page —
 * `RESULT_PAGE_SIZE` rows, the same size the CQL Cleanroom's tables page at — and the pager under the
 * table names the WHOLE result (`1–10 of 1,461`).
 *
 * These journeys used to read a result's size off `tbody tr`; that is the page's size now, so every
 * assertion checks BOTH: the rows on the page, and the total the pager states. A truncated result
 * therefore cannot read as a small one.
 */
import { expect, type Locator } from "@playwright/test";

/** `RESULT_PAGE_SIZE` (web/shared/compose/paging.ts). */
export const RESULT_PAGE_ROWS = 10;

/** `table` is the `output-table` element (the shared results table); `total` is the result's row count. */
export async function expectResultRows(table: Locator, total: number, timeout = 60_000): Promise<void> {
  const shown = Math.min(total, RESULT_PAGE_ROWS);
  await expect(table.locator("tbody tr")).toHaveCount(shown, { timeout });
  await expect(table.getByTestId("output-table-range")).toHaveText(
    `${total === 0 ? "0" : `1–${shown}`} of ${total.toLocaleString("en-US")}`,
    { timeout },
  );
}

/** The page count the pager states (`page 1 of 147`), as a number. */
export async function resultPageCount(table: Locator): Promise<number> {
  const text = (await table.getByTestId("output-table-page").textContent()) ?? "";
  return Number(/of (\d+)\s*$/.exec(text.trim())?.[1] ?? "0");
}

/**
 * EVERY row of a paged result, as text cells — page 1, next, next… — so a journey that asserts about
 * "rows" still talks about the whole result while the table shows one page at a time. The pager is
 * client-side (the run returned every row it returned), so this is a few cheap clicks.
 */
export async function allResultCells(table: Locator, pageLimit = 600): Promise<string[][]> {
  const out: string[][] = [];
  for (let page = 0; page < pageLimit; page += 1) {
    out.push(
      ...(await table.locator("tbody tr").evaluateAll((rows) =>
        rows.map((row) => [...row.querySelectorAll("td")].map((cell) => cell.textContent?.trim() ?? "")),
      )),
    );
    const next = table.getByTestId("output-table-next");
    if (await next.isDisabled()) return out;
    await next.click();
  }
  throw new Error(`the pager never reached its last page (${pageLimit} pages followed)`);
}
