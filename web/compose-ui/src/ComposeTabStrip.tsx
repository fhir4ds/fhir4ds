/**
 * ComposeTabStrip: ONE tab per node, badged with its kind in text and in
 * its accessible name (`View patients`, `Query adults`), WRAPPING onto
 * further rows (R15: no tab is hidden, nothing scrolls sideways), and the
 * ONE "+" menu: Add View… / Add Query… / Add Query from Library… (a new
 * Query opened on its JSON view).
 *
 * A CONTROLLED component: the app owns the document and the open tab, and
 * performs the add (the pane's handle, `ComposePaneHandle`, does it against
 * the same document). The viewing room mounts it as the pane's `tabs` slot,
 * at the top of its right pane; the Cleanroom mounts none — its nodes are
 * listed in its Views drawer, which calls the same handle (R24).
 *
 * The menu renders through a portal to the app's portal host with
 * `position: fixed`, so no scroll container or the composer's own Monaco
 * containment can clip it.
 */

import { useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { isQueryNode, isViewNode, type ComposeNode } from "../../shared/compose/composeDocument";
import { NODE_KIND_LABEL, type NodeKind } from "../../shared/compose/composeStatus";
import { getPortalHost } from "../../shared/compose/portalHost";
import { useAnchoredMenu } from "./useAnchoredMenu";

export const kindOf = (node: ComposeNode): NodeKind => (isQueryNode(node) ? "query" : "view");

export interface ComposeTabStripProps {
  /** The composition's nodes, in document order. */
  nodes: ReadonlyArray<ComposeNode>;
  /** The open tab, by label. `null` opens the LAST node (a composition's entry). */
  activeLabel: string | null;
  onActiveLabelChange: (label: string) => void;
  /** The "+" menu's three actions; the app performs each against the document (see `ComposePaneHandle`). */
  onAddView: () => void;
  onAddQuery: () => void;
  onAddQueryFromLibrary: () => void;
  /** Composition unavailable on this build: "+" is disabled and says nothing (the pane says why). */
  disabled?: boolean;
}

export function ComposeTabStrip({ nodes, activeLabel, onActiveLabelChange, onAddView, onAddQuery, onAddQueryFromLibrary, disabled = false }: ComposeTabStripProps) {
  const addButton = useRef<HTMLButtonElement | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const addMenu = useAnchoredMenu(addOpen, addButton, "compose-add-menu", () => setAddOpen(false));
  const wanted = activeLabel === null ? -1 : nodes.findIndex((n) => n.label === activeLabel);
  const activeIndex = nodes.length === 0 ? -1 : wanted >= 0 ? wanted : nodes.length - 1;

  const onAddKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
      e.preventDefault();
      setAddOpen(true);
    }
  };

  // Choosing from the menu adds the node, opens its tab (the app then runs it) and closes the menu.
  const choose = (action: () => void) => {
    setAddOpen(false);
    addButton.current?.focus();
    action();
  };

  return (
    <>
      <div className="compose-toolbar">
        <div className="compose-tab-strip tab-strip" role="tablist" aria-label="Composition nodes" data-testid="compose-tabs">
          {nodes.map((node, i) => {
            const kind = kindOf(node);
            const label = String(node.label);
            const isActive = i === activeIndex;
            return (
              <button
                key={label}
                id={`vr-compose-tab-${i}`}
                role="tab"
                aria-controls="vr-compose-panel"
                aria-selected={isActive}
                aria-label={`${NODE_KIND_LABEL[kind]} ${label}`}
                className={`compose-tab-kind-${kind}${isActive ? " active" : ""}`}
                onClick={() => onActiveLabelChange(label)}
                data-testid={`compose-tab-${label}`}
                data-kind={kind}
                title={isViewNode(node) ? `View — ${String(node.viewDefinition.resource)}` : `Query — depends on ${node.dependsOn.join(", ") || "nothing"}`}
              >
                <span className="compose-tab-kind">{NODE_KIND_LABEL[kind]}</span> {label}
              </button>
            );
          })}
          <span className="compose-add-root" data-testid="compose-add-root">
            <button
              type="button"
              className="compose-add"
              ref={addButton}
              aria-haspopup="menu"
              aria-expanded={addOpen}
              aria-label="Add a View or a Query"
              onClick={() => setAddOpen((open) => !open)}
              onKeyDown={onAddKeyDown}
              data-testid="compose-add"
              title="Add a View or a Query to the composition"
              disabled={disabled}
            >
              +
            </button>
          </span>
        </div>
      </div>
      {addOpen
        ? createPortal(
            <div
              className="compose-add-menu"
              role="menu"
              aria-label="Add a View or a Query"
              data-testid="compose-add-menu"
              ref={addMenu.ref}
              style={addMenu.style}
              onKeyDown={(e) => addMenu.onKeyDown(e)}
            >
              <button type="button" role="menuitem" className="compose-add-item" onClick={() => choose(onAddView)} data-testid="compose-add-view" ref={addMenu.firstItem}>
                Add View…
              </button>
              <button type="button" role="menuitem" className="compose-add-item" onClick={() => choose(onAddQuery)} data-testid="compose-add-query">
                Add Query…
                <span className="compose-add-hint">over the Views and Queries it depends on</span>
              </button>
              <button type="button" role="menuitem" className="compose-add-item" onClick={() => choose(onAddQueryFromLibrary)} data-testid="compose-add-query-from-library">
                Add Query from Library…
                <span className="compose-add-hint">a new Query, opened on its JSON — paste the Library there</span>
              </button>
            </div>,
            getPortalHost(),
          )
        : null}
    </>
  );
}
