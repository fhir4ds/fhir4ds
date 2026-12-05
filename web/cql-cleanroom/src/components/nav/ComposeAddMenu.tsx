import { useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { getPortalHost } from "../../../../shared/compose/portalHost";
// ONE implementation of the menu (R21/RV-T4C-01): the anchoring hook and the choices come
// from the shared package — this app keeps no copy of either.
import { ComposeAddItems, useAnchoredMenu } from "@fhir4ds/compose-ui";

/**
 * R26 (0.0.28), re-cut by the owner (batch 2, 2026-12-04): the Views drawer has
 * TWO controls on one line, and each one does one kind of thing.
 *
 *  - **"+" adds.** Its menu is only **View…** and **Query…** — the two things a
 *    canvas is made of.
 *  - **"▾" imports.** A caret beside it, styled and behaving like every other
 *    rail section's import caret, whose menu is **Import View .json…** (a
 *    ViewDefinition, or a whole saved document of Views and Queries, from a
 *    file) and **Add Query from Library…** (a new Query opened on its JSON view;
 *    a Library pasted there becomes the Query — the shared codec,
 *    `queryLibrary.ts`).
 *
 * Both menus are the viewer's shared one: a portal, placed beside its own anchor,
 * keyboard-driven (Enter/↓ opens, focus lands on the first item, ↑/↓ cycle, Esc
 * closes and hands focus back, Tab closes). Choosing an item closes ITS menu and
 * hands focus back to ITS button. One tab stop per control.
 *
 * It adds to the workspace's one canvas (R29), so it never asks the user to open
 * something first. When the build cannot compose (a connected server, an engine
 * without the planner) "+" is disabled and its title says why — never silently
 * inert; the caret stays usable because importing into the workspace is a file
 * operation, and only its "Add Query from Library…" item inherits the reason.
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
  /** "Import View .json…" — the caret's first item. */
  onImportView?: () => void;
}) {
  const addButton = useRef<HTMLButtonElement | null>(null);
  const importButton = useRef<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const menu = useAnchoredMenu(open, addButton, "sqlquery-add-menu", () => setOpen(false));
  const importMenu = useAnchoredMenu(importOpen, importButton, "sqlquery-import-menu", () => setImportOpen(false));
  const choose = (run: () => void) => {
    setOpen(false);
    setImportOpen(false);
    addButton.current?.focus();
    run();
  };
  const chooseImport = (run: () => void) => {
    setImportOpen(false);
    setOpen(false);
    importButton.current?.focus();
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
      <button
        type="button"
        className="nav-import-caret"
        ref={importButton}
        aria-haspopup="menu"
        aria-expanded={importOpen}
        aria-label="Import a View, or add a Query from a Library"
        onClick={() => setImportOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
            e.preventDefault();
            setImportOpen(true);
          }
        }}
        data-testid="sqlquery-import"
        title="Import a View .json…, or add a Query from a Library…"
      >
        ▾
      </button>
      {open
        ? createPortal(
            <div className="sqlquery-add-menu" role="menu" aria-label="Add a View or a Query" data-testid="sqlquery-add-menu" ref={menu.ref} style={menu.style} onKeyDown={(e: ReactKeyboardEvent<HTMLDivElement>) => menu.onKeyDown(e)}>
              <ComposeAddItems
                kinds={["view", "query"]}
                ids={{ view: "sqlquery-add-view", query: "sqlquery-add-query", library: "sqlquery-add-query-library" }}
                itemClassName="sqlquery-add-item"
                hintClassName="sqlquery-add-hint"
                firstItemRef={menu.firstItem}
                onChoose={(kind) => choose(() => onAdd(kind))}
              />
            </div>,
            getPortalHost(),
          )
        : null}
      {importOpen
        ? createPortal(
            <div className="sqlquery-add-menu" role="menu" aria-label="Import a View, or add a Query from a Library" data-testid="sqlquery-import-menu" ref={importMenu.ref} style={importMenu.style} onKeyDown={(e: ReactKeyboardEvent<HTMLDivElement>) => importMenu.onKeyDown(e)}>
              {onImportView ? (
                <button
                  type="button"
                  role="menuitem"
                  className="sqlquery-add-item"
                  data-testid="sqlquery-add-view-import"
                  ref={importMenu.firstItem}
                  onClick={() => chooseImport(onImportView)}
                >
                  Import View .json…
                  <span className="sqlquery-add-hint">a ViewDefinition, or a saved document of Views and Queries, from a file</span>
                </button>
              ) : null}
              <button
                type="button"
                role="menuitem"
                className="sqlquery-add-item"
                data-testid="sqlquery-add-query-library"
                onClick={() => chooseImport(() => onAdd("library"))}
                disabled={disabled}
                title={disabled && reason ? reason : undefined}
              >
                Add Query from Library…
                <span className="sqlquery-add-hint">a new Query, opened on its JSON — paste the Library there</span>
              </button>
            </div>,
            getPortalHost(),
          )
        : null}
    </span>
  );
}
