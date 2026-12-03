import { Fragment, useRef, type ReactNode } from "react";
import {
  BookOpen,
  Database,
  Settings2,
  Table,
  Tags,
  Target,
  type LucideIcon,
} from "lucide-react";
import { DrawerSection, DrawerRow } from "./nav/DrawerSection";
import { ComposeNodeList, ComposeNodeRow } from "./nav/ComposeNodeRow";
import { Spinner } from "./Spinner";
import { DropdownMenu } from "./DropdownMenu";
import type { NavItem, NavSectionId } from "../lib/navSections";

/**
 * REORG phase 6d — maps-style nav. L1: an icon strip, one button per
 * section (testid `nav-toggle-{id}`; clicking the active section
 * collapses the rail). L2: a slide-out panel hosting exactly ONE
 * DrawerSection at a time (App defaults it to Tests so the dataset
 * tree stays the visible boot signal). The drawer header caret closes the
 * panel (`nav-close-{id}`). Legacy e2e aliases survive: `library-tabs`
 * (hidden span), `library-tab-N`, `library-tab-add`, `rail-collapse`,
 * `nav-rail`, and the `.rail-badge.*` classes. The rail's T button
 * (`drawer-terminology-toggle`) toggles Terminology as an EDITOR tab
 * (REORG 6e), not a section panel.
 */

export interface NavRailSectionModel {
  title: string;
  items: NavItem[];
  count: number;
  filter: string;
  showFilter?: boolean;
}

const SECTION_ORDER: NavSectionId[] = [
  "libraries",
  "valuesets",
  "config",
  "tests",
  "expected",
  "views",
];

const SECTION_ICONS: Record<NavSectionId, LucideIcon> = {
  libraries: BookOpen,
  valuesets: Tags,
  // S29: Measure + Parameters grouped under one Setup/Config section.
  config: Settings2,
  tests: Database,
  expected: Target,
  views: Table,
};

function rowTestId(item: NavItem, index: number): string {
  if (item.kind === "library") {
    return `library-tab-${item.meta?.index ?? index}`;
  }
  return `nav-item-${item.kind}-${String(item.id).replace(/[^a-zA-Z0-9_-]/g, "-")}`;
}

/** REORG 6h #64: the section header's ▾ imports items from files (the
 *  + button still creates from scratch). File-interop only — tests may
 *  import a single resource OR a Bundle; everything else is typed. */
const IMPORT_ITEMS: Partial<
  Record<NavSectionId, Array<{ item: string; label: string }>>
> = {
  // Config carries both the Measure and the CQL Parameters imports.
  config: [
    { item: "measure-json", label: "Import Measure .json…" },
    { item: "parameters-json", label: "Import Parameters .json…" },
  ],
  libraries: [
    { item: "library-cql", label: "Import .cql…" },
    { item: "library-json", label: "Import FHIR Library .json…" },
  ],
  valuesets: [{ item: "valueset-json", label: "Import ValueSet .json…" }],
  views: [{ item: "view-json", label: "Import View .json…" }],
  tests: [
    { item: "resource-json", label: "Import resource .json…" },
    { item: "bundle-json", label: "Import Bundle .json…" },
  ],
  expected: [
    { item: "expected-json", label: "Import MeasureReport .json…" },
  ],
};

/**
 * The drawer's rows, with ONE composition's node rows collected into a single
 * `role="listbox"` (T4c a11y fix: the nodes are a list of selectable items, one
 * of which the main area shows — not tabs, and the main area has no tablist).
 * Everything else passes through untouched, in order.
 */
function composeNodeRows(items: NavItem[], render: (item: NavItem, index: number) => React.ReactNode): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let run: React.ReactNode[] = [];
  let runKey: string | null = null;
  const flush = () => {
    if (run.length === 0) return;
    out.push(
      <ComposeNodeList key={`nodes-${runKey}`} label="Nodes of this composition">
        {run}
      </ComposeNodeList>,
    );
    run = [];
    runKey = null;
  };
  items.forEach((item, i) => {
    const node = item.meta?.composeNode === true;
    if (node) {
      const group = String(item.meta?.viewDefId ?? "");
      if (runKey !== null && group !== runKey) flush();
      runKey = group;
      run.push(render(item, i));
      return;
    }
    flush();
    out.push(render(item, i));
  });
  flush();
  return out;
}

export function NavRail({
  sections,
  navPanel,
  onNavPanelChange,
  onFilterSection,
  onItemSelect,
  onItemDoubleClick,
  onItemContextMenu,
  renaming,
  renameValue,
  onRenameChange,
  onRenameCommit,
  onRenameCancel,
  onAddLibrary,
  onAddMeasures,
  onAddTests,
  onAddView,
  onAddSqlQuery,
  composeUnavailableReason,
  onAddExpected,
  onAddValuesets,
  onImportItem,
  diskLoading,
  panelWidth,
  detailWidth,
  onPanelWidth,
  onDetailWidth,
  detailSlot,
  testsSlot,
  composeAdd,
  composeNotice,
  composeDisabled = false,
  onItemRename,
  onItemRemove,
  renameProblem = null,
}: {
  sections: Record<NavSectionId, NavRailSectionModel>;
  /** The single open section (null = collapsed rail). */
  navPanel: NavSectionId | null;
  onNavPanelChange: (id: NavSectionId | null) => void;
  onFilterSection: (id: NavSectionId, v: string) => void;
  onItemSelect: (item: NavItem) => void;
  onItemDoubleClick: (item: NavItem) => void;
  onItemContextMenu: (item: NavItem, x: number, y: number) => void;
  renaming: string | null;
  renameValue: string;
  onRenameChange: (v: string) => void;
  onRenameCommit: () => void;
  onRenameCancel: () => void;
  onAddLibrary: () => void;
  /** Creates a blank Measure bound to the entrypoint library. */
  onAddMeasures: () => void;
  /** Opens a fresh resource-builder tab (dataset authoring). */
  onAddTests: () => void;
  onAddView: () => void;
  /** Views drawer: create a SQLQuery composition (optional; omitted hides it). */
  onAddSqlQuery?: () => void;
  /** Why "+SQL" is unavailable on this build (shown in its place; never silently hidden). */
  composeUnavailableReason?: string | null;
  onAddExpected: () => void;
  /** Creates a fresh workspace ValueSet and opens its editor tab. */
  onAddValuesets: () => void;
  /** #64: the ▾ split-button — import one item from a file into the
   *  section (`IMPORT_ITEMS[section]` keys the chosen item). */
  onImportItem: (section: NavSectionId, item: string) => void;
  /** S6: re-list server workspace files (drawers hosting disk items). */
  /** S6: disk listing in flight (suppress the "none" flash). */
  diskLoading?: boolean;
  /** REORG 6h: resizable slide-outs — px widths + drag callbacks. */
  panelWidth: number;
  detailWidth: number;
  onPanelWidth: (w: number) => void;
  onDetailWidth: (w: number) => void;
  /** REORG 6e: focused Tests patient (drives the slide-out overlay). */
  focusedPid?: string | null;
  /** REORG 6e: L3 detail panel, rendered over the section panel. */
  detailSlot?: ReactNode;
  testsSlot?: ReactNode;
  /** R24: the composer's "+ Node" menu, in the Views drawer's toolbar (the Cleanroom's node tabs live here). */
  composeAdd?: ReactNode;
  /** R24: a refusal of the drawer's own (a node another node depends on cannot be removed), shown in the Views drawer. */
  composeNotice?: ReactNode;
  /** R24: compositions are read-only (connected server, or a build that cannot compose). */
  composeDisabled?: boolean;
  /** R24: start renaming a composition node row (double-click). */
  onItemRename?: (item: NavItem) => void;
  /** R24: remove a composition node row (its ×). */
  onItemRemove?: (item: NavItem) => void;
  /** R24: why the name being typed for a node is refused (null: allowed). */
  renameProblem?: string | null;
}) {
  const panelId = navPanel;
  const sec = panelId ? sections[panelId] : null;
  // REORG 6h: slide-out resize — pointer drag on the edge handles; px
  // deltas map 1:1 onto the width while the grid column (--nav-w) tracks.
  const dragRef = useRef<{
    key: "panel" | "detail";
    startX: number;
    startW: number;
  } | null>(null);
  const resizeDown = (key: "panel" | "detail") => (e: React.PointerEvent) => {
    dragRef.current = {
      key,
      startX: e.clientX,
      startW: key === "panel" ? panelWidth : detailWidth,
    };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const resizeMove = (e: React.PointerEvent) => {
    const d = dragRef.current;
    if (!d) return;
    const [min, max] = d.key === "panel" ? [168, 480] : [208, 640];
    const w = Math.min(max, Math.max(min, d.startW + (e.clientX - d.startX)));
    (d.key === "panel" ? onPanelWidth : onDetailWidth)(w);
  };
  const resizeUp = (e: React.PointerEvent) => {
    dragRef.current = null;
    e.currentTarget.releasePointerCapture(e.pointerId);
  };
  const resizeHandle = (key: "panel" | "detail") => (
    <div
      className="nav-resize"
      role="separator"
      aria-orientation="vertical"
      aria-label={`Resize ${key} panel`}
      data-testid={`nav-resize-${key}`}
      onPointerDown={resizeDown(key)}
      onPointerMove={resizeMove}
      onPointerUp={resizeUp}
    />
  );
  const plusButton =
    // S29: the Config panel's "+" adds a Measure (parameters come from
    // the workspace Parameters resource / CQL declarations).
    panelId === "config" ? (
      <button
        className="nav-add-btn"
        data-testid="nav-add-measures"
        title="new Measure"
        onClick={onAddMeasures}
      >
        +
      </button>
    ) : panelId === "tests" ? (
      <button
        className="nav-add-btn"
        data-testid="nav-add-tests"
        title="new resource"
        onClick={onAddTests}
      >
        +
      </button>
    ) : panelId === "libraries" ? (
      <button
        className="nav-add-btn"
        data-testid="library-tab-add"
        title="add library"
        onClick={onAddLibrary}
      >
        +
      </button>
    ) : panelId === "views" ? (
      <>
        <button
          className="nav-add-btn"
          data-testid="nav-add-views"
          title="new View"
          onClick={onAddView}
        >
          +
        </button>
        {composeAdd}
        {onAddSqlQuery ? (
          <button
            className="nav-add-btn nav-add-btn-wide"
            data-testid="nav-add-sqlquery"
            title="new composition (Views and Queries)"
            onClick={onAddSqlQuery}
          >
            +SQL
          </button>
        ) : composeUnavailableReason ? (
          <button
            className="nav-add-btn nav-add-btn-wide"
            data-testid="nav-add-sqlquery"
            title={`Composition is unavailable on this build: ${composeUnavailableReason}`}
            disabled
          >
            +SQL
          </button>
        ) : null}
      </>
    ) : panelId === "expected" ? (
      <button
        className="nav-add-btn"
        data-testid="nav-add-expected"
        title="author expected results"
        onClick={onAddExpected}
      >
        +
      </button>
    ) : panelId === "valuesets" ? (
      <button
        className="nav-add-btn"
        data-testid="nav-add-valuesets"
        title="new ValueSet"
        onClick={onAddValuesets}
      >
        +
      </button>
    ) : undefined;
  // Split button: + | ▾ — the ▾ opens the section's file-import items.
  const importItems = panelId ? (IMPORT_ITEMS[panelId] ?? []) : [];
  const actions = (
    <>
      {plusButton}
      {importItems.length > 0 && panelId && (
        <DropdownMenu label="" testId={`nav-import-${panelId}`}>
          {importItems.map((it) => (
            <button
              key={it.item}
              className="dropdown-item"
              data-testid={`nav-import-${panelId}-${it.item}`}
              onClick={() => onImportItem(panelId, it.item)}
            >
              {it.label}
            </button>
          ))}
        </DropdownMenu>
      )}
    </>
  );
  return (
    <nav
      className={`nav-rail ${panelId ? "" : "collapsed"}`}
      data-testid="nav-rail"
      aria-label="workspace navigation"
    >
      {/* Legacy alias: e2e greps `^=library-tab-` — the wrapper keeps the
          per-item testid, this hidden span keeps the container testid. */}
      <span hidden data-testid="library-tabs" />
      <div className="rail-strip">
        <div className="rail-header">
          <button
            className="rail-collapse-btn"
            data-testid="rail-collapse"
            title={panelId ? "collapse rail" : "expand rail"}
            onClick={() => onNavPanelChange(panelId ? null : "libraries")}
          >
            {panelId ? "«" : "»"}
          </button>
        </div>
        {SECTION_ORDER.map((id) => {
          const Icon = SECTION_ICONS[id];
          return (
            <button
              key={id}
              className={`rail-item ${panelId === id ? "active" : ""}`}
              data-testid={`nav-toggle-${id}`}
              title={sections[id].title}
              // S30: clicking the ACTIVE section is a no-op — opening is
              // idempotent (close via the panel caret or rail-collapse),
              // so "open the Libraries panel" never closes it by accident.
              onClick={() => {
                if (panelId !== id) onNavPanelChange(id);
              }}
            >
              <span className="rail-glyph">
                <Icon size={15} strokeWidth={1.8} aria-hidden />
              </span>
              <span className="rail-name">{sections[id].title}</span>
            </button>
          );
        })}
      </div>
      {panelId && sec && (
        <div className="nav-panel-wrap">
          <div className="nav-panel">
            <DrawerSection
            key={panelId}
            id={panelId}
            title={sec.title}
            count={sec.count}
            expanded
            onToggle={() => onNavPanelChange(null)}
            filter={sec.filter}
            onFilter={(v) => onFilterSection(panelId, v)}
            showFilter={sec.showFilter !== false}
            actions={actions}
          >
            {sec.items.length === 0 && panelId !== "tests" && !diskLoading && (
                  <div className="nav-empty">none</div>
                )}
            {sec.items.length === 0 && diskLoading && (
                  <div className="nav-empty" data-testid="nav-loading">
                    <Spinner label="loading workspace files" />
                  </div>
                )}
            {composeNotice}
            {composeNodeRows(sec.items, (item, i) => (
              <Fragment key={item.id}>
                {item.group && item.group !== sec.items[i - 1]?.group && (
                  <div
                    className="nav-group-label"
                    data-testid={`nav-group-${item.group.toLowerCase()}`}
                  >
                    {item.group}
                  </div>
                )}
                {item.meta?.composeNode ? (
                  <ComposeNodeRow
                    item={item}
                    renaming={renaming === item.id}
                    renameValue={renameValue}
                    renameProblem={renameProblem}
                    disabled={composeDisabled}
                    onSelect={() => onItemSelect(item)}
                    onStartRename={() => onItemRename?.(item)}
                    onContextMenu={(e) => onItemContextMenu(item, e.clientX, e.clientY)}
                    onRenameChange={onRenameChange}
                    onRenameCommit={onRenameCommit}
                    onRenameCancel={onRenameCancel}
                    onRemove={() => onItemRemove?.(item)}
                  />
                ) : (
                  <DrawerRow
                  item={item}
                  active={item.entry}
                  testId={rowTestId(item, i)}
                  onClick={() => onItemSelect(item)}
                  onDoubleClick={() => onItemDoubleClick(item)}
                  onContextMenu={(e) => onItemContextMenu(item, e.clientX, e.clientY)}
                  renaming={renaming === item.id}
                  renameValue={renameValue}
                  onRenameChange={onRenameChange}
                  onRenameCommit={onRenameCommit}
                  onRenameCancel={onRenameCancel}
                />
                )}
              </Fragment>
            ))}
            {panelId === "tests" && testsSlot}
          </DrawerSection>
          </div>
          {resizeHandle("panel")}
          {panelId === "tests" && detailSlot && (
            <div className="nav-panel-detail" data-testid="nav-detail">
              {detailSlot}
              {resizeHandle("detail")}
            </div>
          )}
        </div>
      )}
    </nav>
  );
}
