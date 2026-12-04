import { useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { getPortalHost } from "../../../../shared/compose/portalHost";
// ONE implementation of the menu (R21/RV-T4C-01): the anchoring hook and the three
// choices come from the shared package — this app keeps no copy of either.
import { ComposeAddItems, useAnchoredMenu } from "@fhir4ds/compose-ui";

/**
 * R26 (0.0.28): the Views drawer's ONE add control — a "+" whose menu is the
 * short one: **View…**, **Query…** and **Add Query from Library…** (a new
 * Query opened on its JSON view; a Library pasted there becomes the Query —
 * the shared codec, `queryLibrary.ts`), then **Import View .json…** (a
 * ViewDefinition, or a whole saved document of Views and Queries, loaded from
 * a file into this workspace).
 *
 * ONE control, on ONE line (the owner's 2026-12-04 review): the drawer used to
 * carry a second control (a "▾" import dropdown beside the "+") whose one item
 * this menu now holds — the add affordances never wrap onto a second line, and
 * nothing a user could do before is gone.
 *
 * It adds to the workspace's one canvas (R29), so it never asks the user to
 * open something first. When the build cannot compose (a connected server, an
 * engine without the planner) the button is disabled and its title says why —
 * never silently inert. The menu is the viewing room's: a portal, fixed beside
 * its anchor, keyboard-driven (Enter/↓ opens, focus lands on the first item,
 * ↑/↓ cycle, Esc closes and hands focus back, Tab closes). Choosing an item
 * closes the menu and hands focus back to "+".
 */

export type ComposeAddKind = "view" | "query" | "library";

export function ComposeAddMenu({
  disabled,
  reason,
  onAdd,
  onImportView,
}: {
  disabled: boolean;
  reason: string | null;
  onAdd: (kind: ComposeAddKind) => void;
  /** "Import View .json…" — the drawer's second control (a "▾") folded into this menu. */
  onImportView?: () => void;
}) {
  const addButton = useRef<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const menu = useAnchoredMenu(open, addButton, "sqlquery-add-menu", () => setOpen(false));
  const choose = (run: () => void) => {
    setOpen(false);
    addButton.current?.focus();
    run();
  };
  return (
    <span className="sqlquery-add-root" data-testid="sqlquery-add-root">
      <button
        type="button"
        className="nav-add-btn nav-add-btn-wide sqlquery-add"
        ref={addButton}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Add a View or a Query"
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
            e.preventDefault();
            setOpen(true);
          }
        }}
        data-testid="sqlquery-add"
        title={disabled && reason ? reason : "Add a View or a Query"}
        // RV-T4C-07: a disabled button cannot be focused, so its reason is also a
        // description in the accessibility tree — not the tooltip alone.
        aria-describedby={disabled && reason ? "sqlquery-add-reason" : undefined}
        disabled={disabled}
      >
        +
      </button>
      {disabled && reason ? (
        <span id="sqlquery-add-reason" className="visually-hidden" data-testid="sqlquery-add-reason">
          {reason}
        </span>
      ) : null}
      {open
        ? createPortal(
            <div className="sqlquery-add-menu" role="menu" aria-label="Add a View or a Query" data-testid="sqlquery-add-menu" ref={menu.ref} style={menu.style} onKeyDown={(e: ReactKeyboardEvent<HTMLDivElement>) => menu.onKeyDown(e)}>
              <ComposeAddItems
                ids={{ view: "sqlquery-add-view", query: "sqlquery-add-query", library: "sqlquery-add-query-library" }}
                itemClassName="sqlquery-add-item"
                hintClassName="sqlquery-add-hint"
                firstItemRef={menu.firstItem}
                onChoose={(kind) => choose(() => onAdd(kind))}
              />
              {onImportView ? (
                <button
                  type="button"
                  role="menuitem"
                  className="sqlquery-add-item"
                  data-testid="sqlquery-add-view-import"
                  onClick={() => choose(onImportView)}
                >
                  Import View .json…
                  <span className="sqlquery-add-hint">a ViewDefinition, or a saved document of Views and Queries, from a file</span>
                </button>
              ) : null}
            </div>,
            getPortalHost(),
          )
        : null}
    </span>
  );
}
