import type {
  WorkspaceLibrary,
  WorkspaceMeasureEntry,
  WorkspaceViewDefEntry,
} from "../state/workspace";
import { migrateComposeDocument } from "../../../shared/compose/composeDocument";
import { isSqlQueryEntry } from "../state/workspace";

/**
 * WORKBENCH_REORG phase 2 — the 7 nav drawers' shared item model. Pure
 * adapters from workspace collections to render-ready items so filtering
 * and labeling stay unit-testable and the drawer stays dumb.
 */

export type NavKind =
  | "measure"
  | "library"
  | "valueset"
  | "parameter"
  | "test"
  | "expected"
  | "view";

export type NavSectionId =
  | "libraries"
  | "valuesets"
  | "config"
  | "tests"
  | "expected"
  | "views";

export interface NavItem {
  /** Stable identity: `${kind}:${resourceId}`. */
  id: string;
  kind: NavKind;
  label: string;
  sublabel?: string;
  /** Small chip on the row's right edge (e.g. resource version). */
  pill?: string;
  entry?: boolean;
  error?: boolean;
  /** S6: item sourced from the server workspace disk (/api/fs). */
  onDisk?: boolean;
  /** S6: a session item that ALSO exists on disk (chip copy differs). */
  diskShadow?: boolean;
  /** S6: watcher-marked changed on disk (amber row treatment). */
  changed?: boolean;
  /** Row payload for handlers (index, resource, source, …). */
  meta?: Record<string, unknown>;
  /** S29: sub-group heading rendered before this row (Config panel:
   *  "Measure" then "Parameters"). A change of value inserts a header. */
  group?: string;
}

export function filterItems(items: NavItem[], q: string): NavItem[] {
  const needle = q.trim().toLowerCase();
  if (!needle) return items;
  return items.filter(
    (it) =>
      it.label.toLowerCase().includes(needle) ||
      it.id.toLowerCase().includes(needle) ||
      (it.sublabel ?? "").toLowerCase().includes(needle),
  );
}

/** Pull `library <name> version '<ver>'` out of the CQL header — the
 *  text is authoritative, so the nav labels default from it. */
export function parseLibraryHeader(
  text: string,
): { name?: string; version?: string } {
  const m = /\blibrary\s+([A-Za-z][A-Za-z0-9_]*)\s*(?:version\s+'([^']*)')?/.exec(
    text,
  );
  if (!m) return {};
  return { name: m[1], version: m[2] };
}

export function libraryItems(
  libraries: WorkspaceLibrary[],
  entrypointId: string | null,
  errorsById?: Record<string, boolean>,
): NavItem[] {
  return libraries.map((lib, i) => {
    const header = parseLibraryHeader(lib.text);
    return {
      id: `library:${lib.id}`,
      kind: "library" as const,
      label: header.name ?? lib.name,
      pill: header.version,
      entry: lib.id === entrypointId,
      error: errorsById?.[lib.id] === true,
      meta: { index: i, libraryId: lib.id },
    };
  });
}

export function measureItems(
  measures: WorkspaceMeasureEntry[],
  activeMeasureId: string | null,
): NavItem[] {
  return measures.map((m) => {
    const name =
      typeof m.resource?.name === "string"
        ? (m.resource.name as string)
        : undefined;
    const version =
      typeof m.resource?.version === "string"
        ? (m.resource.version as string)
        : undefined;
    return {
      id: `measure:${m.id}`,
      kind: "measure" as const,
      label: name ?? m.id,
      pill: version,
      entry: m.id === activeMeasureId,
      meta: {
        measureId: m.id,
        mainLibraryId: m.mainLibraryId,
        name,
      },
    };
  });
}

/** Human label for a ValueSet resource: `name`, then `title`, then `id`,
 *  then the url's last path segment (fresh workspace valuesets are born
 *  with only a generated url). Undefined when the resource is unusable. */
export function valuesetLabel(
  v: Record<string, unknown> | null | undefined,
): string | undefined {
  if (!v) return undefined;
  const str = (k: string) =>
    typeof v[k] === "string" && (v[k] as string).trim() !== ""
      ? (v[k] as string)
      : undefined;
  const url = str("url");
  const seg = url?.includes("/")
    ? url.slice(url.lastIndexOf("/") + 1)
    : undefined;
  return str("name") ?? str("title") ?? str("id") ?? seg ?? url;
}

/** Workspace ValueSets override dataset ones by url (same merge rule as
 *  evalDataset). Sources are labeled so deletes only touch workspace copies. */
export function valuesetItems(
  workspaceValuesets: Array<Record<string, unknown>>,
  datasetValuesets: Array<Record<string, unknown>>,
): NavItem[] {
  const wsUrls = new Set(
    workspaceValuesets
      .map((v) => (typeof v?.url === "string" ? v.url : null))
      .filter(Boolean) as string[],
  );
  const ws = workspaceValuesets.map((v, i) => ({
    id: `valueset:ws:${String(v.url ?? i)}`,
    kind: "valueset" as const,
    label: valuesetLabel(v) ?? `valueset ${i + 1}`,
    pill:
      typeof v.version === "string" && v.version.trim() !== ""
        ? v.version
        : undefined,
    meta: {
      source: "workspace" as const,
      index: i,
      url: v.url,
      name: typeof v.name === "string" ? v.name : undefined,
    },
  }));
  const ds = datasetValuesets
    .filter((v) => !(typeof v?.url === "string" && wsUrls.has(v.url)))
    .map((v, i) => ({
      id: `valueset:ds:${String(v.url ?? i)}`,
      kind: "valueset" as const,
      label: valuesetLabel(v) ?? `dataset valueset ${i + 1}`,
      pill:
        typeof v.version === "string" && v.version.trim() !== ""
          ? v.version
          : undefined,
      meta: { source: "dataset" as const, url: v.url },
    }));
  return [...ws, ...ds];
}

export function parameterItems(
  params: Array<{ name: string; value: string }>,
): NavItem[] {
  return params.map((p) => ({
    id: `parameter:${p.name}`,
    kind: "parameter" as const,
    label: p.name,
    sublabel: p.value.trim() === "" ? "unbound" : p.value,
    meta: { name: p.name },
  }));
}

/** One EXPECTED item per measure — the expectations editor is
 *  per-measure (its grid gains rows as patients are added), so the nav
 *  lists the resource even before any expectations are authored. */
export function expectedItems(
  measures: WorkspaceMeasureEntry[],
  expectedReports: Record<string, Array<Record<string, unknown>>>,
): NavItem[] {
  return measures.map((m) => {
    const reports = expectedReports[m.id] ?? [];
    // S26: fixture-official (MADiE) MeasureReports carry the patient in
    // contained[Parameters].parameter[name=subject]; authored ones use
    // subject.reference. Count BOTH shapes.
    const patientOf = (r: Record<string, unknown>): string | null => {
      const ref = (r.subject as { reference?: string } | undefined)?.reference;
      if (typeof ref === "string") return ref;
      for (const c of (r.contained as Array<Record<string, unknown>> | undefined) ?? []) {
        if (c?.resourceType !== "Parameters") continue;
        for (const p of (c.parameter as Array<Record<string, unknown>> | undefined) ?? []) {
          if (p?.name === "subject") {
            const vr = (p.valueReference as { reference?: string } | undefined)
              ?.reference;
            const vs = p.valueString;
            if (typeof vr === "string") return vr;
            if (typeof vs === "string") return vs;
          }
        }
      }
      return null;
    };
    const nPatients = reports.filter((r) => patientOf(r) !== null).length;
    const name =
      typeof m.resource?.name === "string"
        ? (m.resource.name as string)
        : m.id;
    return {
      id: `expected:${m.id}`,
      kind: "expected" as const,
      label: name,
      sublabel: `${nPatients} patients`,
      meta: { measureId: m.id },
    };
  });
}

/** "Composition · 2 Views · 1 Query" — the canvas's vocabulary for a composition (v3, or a v2 lifted first). */
export function compositionSublabel(resource: unknown): string {
  const doc = migrateComposeDocument(resource);
  if (!doc) return "Composition";
  const views = doc.nodes.filter((n) => n.kind === "view").length;
  const queries = doc.nodes.length - views;
  const count = (n: number, singular: string, plural: string) => (n === 0 ? [] : [`${n} ${n === 1 ? singular : plural}`]);
  const parts = [...count(views, "View", "Views"), ...count(queries, "Query", "Queries")];
  return parts.length > 0 ? ["Composition", ...parts].join(" · ") : "Composition · no nodes yet";
}

export function viewItems(viewDefs: WorkspaceViewDefEntry[]): NavItem[] {
  return viewDefs.map((v, i) => ({
    id: `view:${v.id}`,
    kind: "view" as const,
    label: v.name || v.id,
    // A composition spans several resource types; say what it is instead —
    // in the UI's words (a node is a View or a Query), never the spec's.
    sublabel: isSqlQueryEntry(v) ? compositionSublabel(v.resource)
      : String(
          (v.resource as { resource?: string } | undefined)?.resource ?? "",
        ),
    meta: { index: i, viewDefId: v.id },
  }));
}

/** "Dataset resources" | "MeasureReports (CQL output)" — the words a View's row says it reads (the canvas's vocabulary). */
export const COMPOSE_SOURCE_LABELS = { dataset: "Dataset resources", measureReports: "MeasureReports (CQL output)" } as const;

/**
 * R24 (0.0.28): a composition's nodes as the Views drawer's rows under the
 * composition's own row — the composer's "tabs" live in the LEFT pane in the
 * Cleanroom; the main area does not repeat them. Each row is a View or a
 * Query (never the exported files' words), says what a View reads, and marks
 * the composition's active node. `meta.composeNode` tells the rail this is a
 * node row (its own row, not a DrawerRow) and carries what its handlers need.
 */
export function composeNodeItems(v: WorkspaceViewDefEntry, activeNode: string | undefined): NavItem[] {
  if (!isSqlQueryEntry(v)) return [];
  const doc = migrateComposeDocument(v.resource);
  if (!doc) return [];
  const active = composeActiveLabel(doc, activeNode);
  return doc.nodes.map((n, index) => {
    const source = n.kind === "view" ? n.source : undefined;
    return {
      id: `view:${v.id}@${n.label}`,
      kind: "view" as const,
      label: n.label,
      entry: n.label === active,
      meta: {
        viewDefId: v.id,
        composeNode: true,
        nodeLabel: n.label,
        nodeIndex: index,
        nodeKind: n.kind,
        ...(n.kind === "view" ? { nodeSource: source ?? null } : {}),
      },
      // Not shown by the node row itself (it renders the source as a badge); kept for the drawer's filter.
      sublabel: source ? COMPOSE_SOURCE_LABELS[source] : undefined,
    };
  });
}

/** The node a composition opens on: its stored active node when the document still has it, else its LAST node (the entry). `null` for no nodes. */
export function composeActiveLabel(doc: { nodes: Array<{ label: string }> }, activeNode: string | undefined): string | null {
  if (activeNode !== undefined && doc.nodes.some((n) => n.label === activeNode)) return activeNode;
  return doc.nodes.length ? doc.nodes[doc.nodes.length - 1].label : null;
}

/**
 * S6 disk-provenance merge — /api/fs/list file entries flow into the TYPE
 * drawers. NavItem gains `onDisk?: boolean` (renders an "on disk" chip)
 * and `changed?: boolean` (watcher badge relocates onto these rows —
 * amber highlight treatment from ebdb9e21 carries over).
 */
export interface DiskFileRef {
  name: string;
  changed?: boolean;
}

/** Merge rule (S6 directive): one row per resource; when a resource
 *  exists BOTH on disk and in-session, disk WINS on provenance display
 *  (the row keeps its in-session id/handlers but shows the on-disk chip
 *  and carries disk open/changed semantics). */
export function mergeDiskLibraries(
  items: NavItem[],
  disk: DiskFileRef[],
  /** S17 Muse: parsed header names per file (from /api/workspace) — rows
   *  display the CANONICAL library name; clicks resolve directly. */
  headerNames?: Record<string, string>,
  /** S30: CQL header version per file stem — the nav shows a VERSION
   *  pill instead of the old "on disk" provenance chip. */
  versions?: Record<string, string>,
): NavItem[] {
  const diskByStem = new Map(disk.map((d) => [d.name.replace(/\.cql$/i, ""), d]));
  const headerFor = (stem: string) => headerNames?.[stem] ?? stem;
  const merged = items.map((it) => {
    const stem =
      disk.find((d) => d.name.replace(/\.cql$/i, "") === it.label)?.name.replace(/\.cql$/i, "") ??
      (it.meta?.libraryId as string | undefined) ??
      "";
    const d = diskByStem.get(it.label) ?? diskByStem.get(stem);
    const version = versions?.[stem] ?? it.pill;
    return d
      ? { ...it, onDisk: true, diskShadow: true, changed: d.changed, pill: version }
      : it;
  });
  const sessionLabels = new Set(merged.map((it) => it.label));
  const extras: NavItem[] = [];
  for (const [stem, d] of diskByStem) {
    const canonical = headerFor(stem);
    if (!sessionLabels.has(stem) && !sessionLabels.has(canonical)) {
      extras.push({
        id: `library:disk:${stem}`,
        kind: "library",
        label: canonical,
        onDisk: true,
        changed: d.changed,
        pill: versions?.[stem],
        sublabel: stem === canonical ? undefined : d.name,
        meta: { source: "disk", name: d.name, libName: canonical },
      });
    }
  }
  return [...merged, ...extras];
}

export function mergeDiskValuesets(
  items: NavItem[],
  disk: DiskFileRef[],
  /** S22a: file stem -> display label (name → title → id; S26 review
   *  fix — OIDs are hostile nav labels). */
  idByStem?: Record<string, string>,
  /** S30: file stem -> ValueSet.version (nav version pill). */
  versions?: Record<string, string>,
): NavItem[] {
  const diskByName = new Map(disk.map((d) => [d.name.replace(/\.json$/i, ""), d]));
  const merged = items.map((it) => {
    const d = diskByName.get(it.label);
    const stem = d?.name.replace(/\.json$/i, "") ?? it.label;
    return d
      ? {
          ...it,
          onDisk: true,
          diskShadow: true,
          changed: d.changed,
          pill: versions?.[stem] ?? it.pill,
        }
      : it;
  });
  const sessionLabels = new Set(merged.map((it) => it.label));
  const extras: NavItem[] = [];
  for (const [stem, d] of diskByName) {
    if (!sessionLabels.has(stem)) {
      extras.push({
        id: `valueset:disk:${stem}`,
        kind: "valueset",
        label: idByStem?.[stem] ?? stem,
        onDisk: true,
        changed: d.changed,
        pill: versions?.[stem],
        meta: { source: "disk", name: d.name, stem },
      });
    }
  }
  return [...merged, ...extras];
}

export function mergeDiskViews(
  items: NavItem[],
  diskViews: DiskFileRef[],
  /** S30: file stem -> {label, version} from /api/workspace view_meta —
   *  rows label by VD name (falling back to the stem) and show the
   *  resource version pill. */
  meta?: Record<string, { label?: string; version?: string }>,
): NavItem[] {
  // S27: the Views drawer lists VIEW files only. Data-dir JSONs
  // (Parameters resources, patient bundles, ...) are NOT ViewDefinitions
  // and previously landed here as dead-end rows.
  const viewByName = new Map(
    diskViews.map((d) => [d.name.replace(/\.json$/i, ""), d]),
  );
  const merged = items.map((it) => {
    const d = viewByName.get(it.label);
    return d ? { ...it, onDisk: true, diskShadow: true, changed: d.changed } : it;
  });
  const sessionLabels = new Set(merged.map((it) => it.label));
  const extras: NavItem[] = [];
  for (const [stem, d] of viewByName) {
    if (sessionLabels.has(stem)) continue;
    extras.push({
      id: `disk-view:${stem}`,
      kind: "view",
      label: meta?.[stem]?.label ?? stem,
      onDisk: true,
      changed: d.changed,
      pill: meta?.[stem]?.version,
      meta: { source: "disk-view", name: d.name },
    });
  }
  return [...merged, ...extras];
}
