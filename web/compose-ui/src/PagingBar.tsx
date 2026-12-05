/**
 * The pager a results table renders under its rows — the CQL Cleanroom's existing pager control
 * (`‹ prev` · `1–10 of 66` · `next ›`), extended with first/last and the keyboard, in the SHARED
 * package so both apps page identically (owner batch 5, 2026-12-05: "can you make the view/query results
 * pagable like the other section results?").
 *
 * It is ALWAYS rendered for a row-bearing table, and every control is DISABLED when there is one page —
 * a small result says "1–8 of 8 · page 1 of 1" rather than silently having no pager, so the owner's
 * "a small result shows one page with the pager disabled" is what the DOM says.
 *
 * Keyboard: the buttons are real buttons (Tab, Enter and Space work); the group also answers Home/End
 * (first/last page) and ArrowLeft/ArrowRight (previous/next) while focus is inside it, so a 500-page
 * result is navigable without tabbing through controls.
 */

import type { KeyboardEvent } from "react";
import { pageRangeText, type PageView } from "../../shared/compose/paging";

interface Props {
  /** The table's test id: the pager is `${testId}-pager`, its controls `${testId}-first|prev|next|last`. */
  testId: string;
  view: PageView;
  rowCount: number;
  onPage: (page: number) => void;
}

export function PagingBar({ testId, view, rowCount, onPage }: Props) {
  const atFirst = view.page <= 0;
  const atLast = view.page >= view.pageCount - 1;
  const go = (page: number) => onPage(Math.min(Math.max(0, page), view.pageCount - 1));

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const keys: Record<string, () => void> = {
      ArrowLeft: () => go(view.page - 1),
      ArrowRight: () => go(view.page + 1),
      PageUp: () => go(view.page - 1),
      PageDown: () => go(view.page + 1),
      Home: () => go(0),
      End: () => go(view.pageCount - 1),
    };
    const action = keys[event.key];
    if (!action) return;
    event.preventDefault();
    action();
  };

  return (
    <div
      className="compose-pager table-pager"
      data-testid={`${testId}-pager`}
      role="group"
      aria-label="Result pages"
      data-page={view.page + 1}
      data-page-count={view.pageCount}
      onKeyDown={onKeyDown}
    >
      <button type="button" data-testid={`${testId}-first`} disabled={atFirst} onClick={() => go(0)} aria-label="First page">
        « first
      </button>
      <button type="button" data-testid={`${testId}-prev`} disabled={atFirst} onClick={() => go(view.page - 1)} aria-label="Previous page">
        ‹ prev
      </button>
      <span className="compose-pager-info table-pager-info" data-testid={`${testId}-range`} aria-live="polite">
        {pageRangeText(view, rowCount)}
      </span>
      <button type="button" data-testid={`${testId}-next`} disabled={atLast} onClick={() => go(view.page + 1)} aria-label="Next page">
        next ›
      </button>
      <button type="button" data-testid={`${testId}-last`} disabled={atLast} onClick={() => go(view.pageCount - 1)} aria-label="Last page">
        last »
      </button>
      <span className="compose-pager-page" data-testid={`${testId}-page`} aria-live="polite">
        page {view.page + 1} of {view.pageCount}
      </span>
    </div>
  );
}
