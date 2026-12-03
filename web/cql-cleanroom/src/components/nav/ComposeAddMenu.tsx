import { useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { getPortalHost } from "../../../../shared/compose/portalHost";
import { useAnchoredMenu } from "../useAnchoredMenu";

/**
 * R24 (0.0.28): the composer's "+" menu, in the Views drawer of the LEFT pane
 * (in the Cleanroom the composition's nodes are rows of that drawer, so the
 * menu that adds one sits beside the drawer's other add buttons — the main
 * area repeats nothing). Three items: Add View…, Add Query…, and Add Query
 * from Library… (a new Query opened on its JSON view; a Library pasted there
 * becomes the Query — the shared codec, `queryLibrary.ts`).
 *
 * It adds to the OPEN composition (the one whose node the main area shows).
 * With none open the button is disabled and its title says why — never
 * silently inert. The menu is the viewing room's: a portal, fixed beside its
 * anchor, keyboard-driven (Enter/↓ opens, focus lands on the first item, ↑/↓
 * cycle, Esc closes and hands focus back, Tab closes). Choosing an item closes
 * the menu and hands focus back to "+".
 */

export type ComposeAddKind = "view" | "query" | "library";

export function ComposeAddMenu({ disabled, reason, onAdd }: { disabled: boolean; reason: string | null; onAdd: (kind: ComposeAddKind) => void }) {
  const addButton = useRef<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const menu = useAnchoredMenu(open, addButton, "sqlquery-add-menu", () => setOpen(false));
  const choose = (kind: ComposeAddKind) => {
    setOpen(false);
    addButton.current?.focus();
    onAdd(kind);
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
        title={disabled && reason ? reason : "Add a View or a Query to the open composition"}
        disabled={disabled}
      >
        + Node
      </button>
      {open
        ? createPortal(
            <div className="sqlquery-add-menu" role="menu" aria-label="Add a View or a Query" data-testid="sqlquery-add-menu" ref={menu.ref} style={menu.style} onKeyDown={(e: ReactKeyboardEvent<HTMLDivElement>) => menu.onKeyDown(e)}>
              <button type="button" role="menuitem" className="sqlquery-add-item" onClick={() => choose("view")} data-testid="sqlquery-add-view" ref={menu.firstItem}>
                Add View…
              </button>
              <button type="button" role="menuitem" className="sqlquery-add-item" onClick={() => choose("query")} data-testid="sqlquery-add-query">
                Add Query… <span className="sqlquery-add-hint">over the Views and Queries it depends on</span>
              </button>
              <button type="button" role="menuitem" className="sqlquery-add-item" onClick={() => choose("library")} data-testid="sqlquery-add-query-library">
                Add Query from Library… <span className="sqlquery-add-hint">a new Query, opened on its JSON — paste the Library there</span>
              </button>
            </div>,
            getPortalHost(),
          )
        : null}
    </span>
  );
}
