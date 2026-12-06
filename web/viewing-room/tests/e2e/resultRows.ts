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

/**
 * Put the pager back on page 1 (nothing to do for a result with no pager, or already there): every
 * assertion below describes page ONE, and a previous read may have paged to the end.
 */
async function resetToFirstPage(table: Locator): Promise<void> {
  const first = table.getByTestId("output-table-first");
  if ((await first.count()) === 0) return;
  if (!(await first.isDisabled())) await first.click();
}

/** `table` is the `output-table` element (the shared results table); `total` is the result's row count. */
export async function expectResultRows(table: Locator, total: number, timeout = 60_000): Promise<void> {
  await resetToFirstPage(table);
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
 * The result's TOTAL row count, as the pager states it — `1–10 of 1,461` → 1461 (`0 of 0` → 0). The
 * count of `tbody tr` is the PAGE's size now, so a journey that talks about "the rows" reads the total
 * here and the page from `expectResultRows`.
 */
export async function resultTotal(table: Locator): Promise<number> {
  const text = ((await table.getByTestId("output-table-range").textContent()) ?? "").trim();
  const total = /of\s+([\d,]+)\s*$/.exec(text)?.[1];
  if (total === undefined) throw new Error(`the pager states no total: "${text}"`);
  return Number(total.replace(/,/g, ""));
}

/**
 * Wait until the result's TOTAL is no longer `from` (a filter, an edit, a different node) and return
 * it. A journey that used `.not.toHaveCount(66)` was watching the TOTAL change; `tbody tr` cannot say
 * that any more — two different totals both show one page.
 */
export async function nextResultTotalNot(table: Locator, from: number, timeout = 60_000): Promise<number> {
  await expect.poll(async () => resultTotal(table), { timeout }).not.toBe(from);
  return resultTotal(table);
}

/**
 * EVERY row of a paged result, as text cells — page 1, next, next… — so a journey that asserts about
 * "rows" still talks about the whole result while the table shows one page at a time. The pager is
 * client-side (the run returned every row it returned), so this is a few cheap clicks.
 */
export async function allResultCells(table: Locator, pageLimit = 600): Promise<string[][]> {
  const out: string[][] = [];
  // Start from the FIRST page whatever a previous read left behind, and leave the table there when
  // done: every other assertion (`1–10 of 66`) describes page 1.
  await resetToFirstPage(table);
  try {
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
  } finally {
    await resetToFirstPage(table);
  }
}

/**
 * Whether the WHOLE result shows `text` in some cell — `innerText` of the results block is one page
 * plus the footer's run statistics now (which carry a wall time), so a journey that says "the table
 * shows X" has to look at the rows the pager holds, not at one page's text.
 */
export async function expectResultToContain(table: Locator, text: string | RegExp, timeout = 60_000): Promise<void> {
  await expect
    .poll(
      async () => {
        const cells = (await allResultCells(table)).flat();
        return text instanceof RegExp ? cells.some((c) => text.test(c)) : cells.some((c) => c.includes(text));
      },
      { timeout, message: `no page of the result shows ${String(text)}` },
    )
    .toBe(true);
}
