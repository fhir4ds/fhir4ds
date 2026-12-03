import type { ComposeSource } from "../../../../shared/compose/composeDocument";
import type { NavItem } from "../../lib/navSections";
import { COMPOSE_SOURCE_LABELS } from "../../lib/navSections";

/**
 * R24 (0.0.28): one NODE of a composition as a row of the Views drawer — the
 * Cleanroom's composer tabs live in the LEFT pane, so this row is what the
 * viewing room's tab is: a View/Query badge, the name, what a View reads, and
 * the open node marked as open. The test ids are the canvas's own
 * (`sqlquery-tab-view-<label>` / `sqlquery-tab-query-<label>`): the journeys'
 * promise "I pick a node" is the same, its place moved.
 *
 * Renaming happens HERE, where the name is shown (R24): right-click →
 * Rename, or double-click. The input keeps the canvas's ids
 * (`sqlquery-view-label`, `sqlquery-label-problem`) and the shared model's
 * rule (sql-name, unique per composition); a refused name is named at the
 * input and commits nothing. Removing is the row's × — refused, naming the
 * dependent, while another node depends on it (the App decides and shows it).
 */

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
  const title = kind === "view" ? `View — ${sourceKey ? COMPOSE_SOURCE_LABELS[sourceKey] : "source unset"}` : "Query";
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
            role="tab"
            aria-selected={item.entry === true}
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
            <span className={`sqlquery-tab-kind sqlquery-tab-kind-${kind}`}>{words}</span>
            <span className="nav-item-label">{label}</span>
            {kind === "view" ? <span className="sqlquery-tab-source">{sourceKey ? COMPOSE_SOURCE_LABELS[sourceKey] : "source unset"}</span> : null}
          </button>
          <button type="button" className="compose-node-remove" onClick={onRemove} disabled={disabled} title={`Remove ${words} ${label}`} aria-label={`Remove ${words} ${label}`} data-testid={`sqlquery-remove-${label}`}>
            ×
          </button>
        </>
      )}
    </div>
  );
}
