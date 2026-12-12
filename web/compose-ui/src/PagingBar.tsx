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
 *
 * Focus stays inside: a browser drops focus from a button once it becomes disabled, so without
 * help `End` (pressed with `next` focused) leaves the last page with focus on the page and the
 * next key press goes nowhere. When the control holding focus becomes disabled, focus moves to
 * the control that leads back (`prev` at the last page, `next` at the first).
 */

import { useEffect, useRef, type KeyboardEvent } from "react";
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
  const group = useRef<HTMLDivElement>(null);
  // The control inside the group that holds (or last held) focus.
  const focusedControl = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    const held = focusedControl.current;
    if (!held || !held.disabled) return;
    // Not when focus went somewhere else on purpose: a disabled button reports having lost
    // focus, which lands on the page.
    const active = document.activeElement;
    if (active !== document.body && !group.current?.contains(active)) return;
    const lead = group.current?.querySelector<HTMLButtonElement>(
      `[data-testid="${testId}-${atLast ? "prev" : "next"}"]`,
    );
    if (lead && !lead.disabled) lead.focus();
  }, [atFirst, atLast, testId]);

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
    // Keys only arrive here while a control inside the group has focus.
    focusedControl.current = event.target instanceof HTMLButtonElement ? event.target : null;
    event.preventDefault();
    action();
  };

  return (
    <div
      ref={group}
      className="compose-pager table-pager"
      data-testid={`${testId}-pager`}
      role="group"
      aria-label="Result pages"
      data-page={view.page + 1}
      data-page-count={view.pageCount}
      onKeyDown={onKeyDown}
      onFocus={() => {
        focusedControl.current =
          document.activeElement instanceof HTMLButtonElement &&
          group.current?.contains(document.activeElement)
            ? document.activeElement
            : null;
      }}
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
