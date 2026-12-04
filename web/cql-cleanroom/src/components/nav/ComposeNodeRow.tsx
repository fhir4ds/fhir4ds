import type { ComposeSource } from "../../../../shared/compose/composeDocument";
import type { NavItem } from "../../lib/navSections";
import { COMPOSE_SOURCE_LABELS } from "../../lib/navSections";

/**
 * R24 (0.0.28): one View or Query as a row of the drawer — the Cleanroom's
 * composer surface lives in the LEFT pane, so this row is what the viewing
 * room's tab is: the node's NAME, the open one marked as selected. The test ids
 * are the canvas's own (`sqlquery-tab-view-<label>` /
 * `sqlquery-tab-query-<label>`): the journeys' promise "I pick a node" is the
 * same, its place moved.
 *
 * 2026-12-04 review: the row looks like every other drawer row — same height,
 * same type scale, same hover/selected treatment, the name on the LEFT and no
 * badge or type text (the two lists already say Views and Queries). The KIND
 * and what a View reads live in the row's accessible name and its tooltip, and
 * what it reads is also a control of its own in the pane (`Reads`).
 *
 * A11Y (T4c, RV-T4C-07): the drawer's Views and Queries are a SINGLE-SELECT
 * LISTBOX — the list of the workspace's Views and Queries, one of which the main
 * area shows — so a row is `role="option"` with `aria-selected`, and the rows
 * are wrapped, together, in one `role="listbox"` (`ComposeNodeList`, NavRail).
 * They were `role="tab"` with no tablist ancestor (invalid ARIA). The list is
 * ONE tab stop (roving tabindex: only the open row is tabbable, the arrows move
 * focus, Enter/Space opens the focused row, Escape goes back to the list).
 *
 * Renaming happens HERE, where the name is shown (R24): right-click →
 * Rename, or double-click. The input keeps the canvas's ids
 * (`sqlquery-view-label`, `sqlquery-label-problem`) and the shared model's
 * rule (sql-name, unique per composition); a refused name is named at the
 * input and commits nothing. Removing is the row's × — refused, naming the
 * dependent, while another node depends on it (the App decides and shows it).
 */

import { useRef, type KeyboardEvent as ReactKeyboardEvent } from "react";

export function ComposeNodeRow({
  item,
  renaming,
  renameValue,
  renameProblem,
  disabled,
  onSelect,
  onStartRename,
  onContextMenu,
  onRenameChange,
  onRenameCommit,
  onRenameCancel,
  onRemove,
}: {
  item: NavItem;
  renaming: boolean;
  renameValue: string;
  renameProblem: string | null;
  /** The composition is read-only (connected server, or a build that cannot compose). */
  disabled: boolean;
  onSelect: () => void;
  onStartRename: () => void;
  onContextMenu: (e: React.MouseEvent) => void;
  onRenameChange: (v: string) => void;
  onRenameCommit: () => void;
  onRenameCancel: () => void;
  onRemove: () => void;
}) {
  const label = String(item.meta?.nodeLabel ?? item.label);
  const kind = item.meta?.nodeKind === "query" ? "query" : "view";
  const source = item.meta?.nodeSource;
  const sourceKey: ComposeSource | null = source === "dataset" || source === "measureReports" ? source : null;
  const testId = `sqlquery-tab-${kind}-${label}`;
  const words = kind === "query" ? "Query" : "View";
  const reads = kind === "view" ? (sourceKey ? COMPOSE_SOURCE_LABELS[sourceKey] : "source unset") : null;
  const title = reads ? `${words} ${label} — reads ${reads}` : `${words} ${label}`;
  return (
    <div
      className={`compose-node-row${item.entry ? " active" : ""}`}
      data-testid="compose-node-row"
      data-kind={kind}
      data-label={label}
      data-composition={String(item.meta?.viewDefId ?? "")}
    >
      {renaming ? (
        <div className="nav-item renaming compose-node-rename" data-testid={`${testId}-rename`}>
          <input
            ref={(el) => {
              if (el) {
                el.focus();
                el.select();
              }
            }}
            value={renameValue}
            onChange={(e) => onRenameChange(e.target.value)}
            onKeyDown={(e) => {
              // Enter commits an allowed name; a refused one stays at the input with its reason. Escape cancels.
              if (e.key === "Enter") {
                if (renameProblem === null) onRenameCommit();
              } else if (e.key === "Escape") onRenameCancel();
            }}
            onBlur={() => (renameProblem === null ? onRenameCommit() : onRenameCancel())}
            aria-label={`Rename ${words} ${label} (the table name the SQL references)`}
            aria-invalid={renameProblem !== null}
            aria-describedby={renameProblem ? "sq-label-problem" : undefined}
            data-testid="sqlquery-view-label"
            spellCheck={false}
          />
          {renameProblem ? (
            <span className="sqlquery-label-problem" id="sq-label-problem" role="alert" data-testid="sqlquery-label-problem">
              {renameProblem}
            </span>
          ) : null}
        </div>
      ) : (
        <>
          <button
            type="button"
            role="option"
            aria-selected={item.entry === true}
            // Roving tabindex: the open row is the list's single tab stop.
            tabIndex={item.entry === true ? 0 : -1}
            aria-label={`${words} ${label}`}
            className={`nav-item compose-node-tab${item.entry ? " active" : ""}`}
            onClick={onSelect}
            onDoubleClick={onStartRename}
            onContextMenu={(e) => {
              e.preventDefault();
              onContextMenu(e);
            }}
            data-testid={testId}
            data-kind={kind}
            data-source={kind === "view" ? (source ?? "") : undefined}
            title={title}
          >
            <span className="nav-item-label">{label}</span>
          </button>
          <button type="button" className="compose-node-remove" onClick={onRemove} disabled={disabled} title={`Remove ${words} ${label}`} aria-label={`Remove ${words} ${label}`} data-testid={`sqlquery-remove-${label}`}>
            ×
          </button>
        </>
      )}
    </div>
  );
}

/**
 * The rows of ONE composition, as a single-select LISTBOX (T4c a11y fix).
 *
 * The open composition's nodes are a list of selectable items, and exactly one
 * of them is what the main area shows — that is a listbox with options, not a
 * tablist without tabs. ArrowUp/ArrowDown walk the options (one tab stop,
 * reached from the drawer), Enter/Space opens the focused node (the button's
 * own activation), Escape leaves the list. The container carries no visual
 * rule of its own: the rows look exactly as they did.
 */
export function ComposeNodeList({ label, children }: { label: string; children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Escape" && e.key !== "Home" && e.key !== "End") return;
    const options = Array.from(ref.current?.querySelectorAll<HTMLElement>('[role="option"]') ?? []);
    if (options.length === 0) return;
    if (e.key === "Escape") {
      // The list's single tab stop is the open row.
      (ref.current?.querySelector<HTMLElement>('[role="option"][aria-selected="true"]') ?? options[0])?.focus();
      return;
    }
    e.preventDefault();
    const at = options.indexOf(document.activeElement as HTMLElement);
    if (e.key === "Home") {
      options[0].focus();
      return;
    }
    if (e.key === "End") {
      options[options.length - 1].focus();
      return;
    }
    const next = e.key === "ArrowDown" ? Math.min(options.length - 1, at + 1) : Math.max(0, at <= 0 ? 0 : at - 1);
    options[at < 0 ? 0 : next]?.focus();
  };
  return (
    <div role="listbox" aria-label={label} ref={ref} onKeyDown={onKeyDown} data-testid="compose-node-list">
      {children}
    </div>
  );
}
