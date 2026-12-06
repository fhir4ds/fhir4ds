/**
 * Paging for a results table — ONE page size for both apps and both sections.
 *
 * Owner batch 5, 2026-12-05: "can you make the view/query results pagable like the other section
 * results?" The CQL Cleanroom already pages its CQL evaluation and measure tables at
 * `RESULT_PAGE_SIZE` rows (`web/cql-cleanroom/src/components/PaginatedTable.tsx`), so a View or Query's
 * results page at the SAME size — a second pager with a different step, in the same console, is the kind
 * of inconsistency this file exists to prevent. Both sections import this constant; change it here only.
 *
 * The row COUNT is never truncated: a run still caps what it fetches (the composer's 5,000-row engine
 * cap), and paging is a view of the rows that came back, never a second cut.
 */

/** Rows one page of a results table shows. */
export const RESULT_PAGE_SIZE = 10;

/** Where one page sits in a result: 1-based `start`/`end` for the row-range text, and the page count. */
export interface PageView {
  /** 0-based, always inside `0..pageCount-1`. */
  page: number;
  pageCount: number;
  /** 1-based first row shown ("1" for page 1) — displayed as `start`–`end of rowCount`. */
  start: number;
  /** 1-based last row shown, INCLUSIVE. */
  end: number;
}

/** The page view of `rowCount` rows at `page` (clamped into range), `pageSize` rows per page. */
export function pageOf(rowCount: number, page: number, pageSize: number = RESULT_PAGE_SIZE): PageView {
  const size = Math.max(1, Math.floor(pageSize));
  const total = Math.max(0, Math.floor(rowCount));
  const pageCount = Math.max(1, Math.ceil(total / size));
  const clamped = Math.min(Math.max(0, Math.floor(page) || 0), pageCount - 1);
  const start = clamped * size;
  const end = Math.min(start + size, total);
  return { page: clamped, pageCount, start: start + 1, end };
}

/** The rows of one page — `rows.slice(...)` expressed in the same terms as `pageOf`. */
export function rowsOfPage<T>(rows: readonly T[], view: PageView, pageSize: number = RESULT_PAGE_SIZE): T[] {
  const size = Math.max(1, Math.floor(pageSize));
  return rows.slice(view.page * size, view.page * size + size);
}

/** The row-range sentence the pager shows: `1–10 of 1,461` (an empty result reads `0 of 0`). */
export function pageRangeText(view: PageView, rowCount: number): string {
  const total = Math.max(0, Math.floor(rowCount)).toLocaleString("en-US");
  if (view.end < view.start) return `0 of ${total}`;
  return `${view.start.toLocaleString("en-US")}–${view.end.toLocaleString("en-US")} of ${total}`;
}
