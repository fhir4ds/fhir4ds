/**
 * SQLQuery composition — ONE CANVAS (feature plan §6.9, model v3).
 *
 * A composition is a FLAT LIST OF NODES. A node is a **View** (a
 * ViewDefinition) or a **Query** (a label, an SQL body and the labels of the
 * nodes it depends on). There is no document-level `sql` and no special
 * "primary" node: every Query is what an `sqlView` view was in model v2 plus
 * the right to be run; any node runs when its tab is active.
 *
 * ONE model for every web app (the viewing room and the CQL Cleanroom), like
 * `web/shared/valuesetBridge.ts`. It is pure TypeScript; its ONE import is the
 * sibling `conceptMap` module (the concept-map declaration's shape), so either
 * app's bundler can load it from outside its root. Editor chrome stays per app.
 *
 * The document is the ONLY stored form (plan §5.2, INV-6). What leaves it is
 * the standards artifact, a pure function of the document AND the ENTRY node
 * (plan decision 21: "export = the node you export is the entry"):
 *
 *  - `composeNodeBundle(node, doc)` — the export. A Query entry gives ONE
 *    `sql-query` Library whose `relatedArtifact` are its DIRECT dependencies,
 *    then one `sql-view` Library per Query node reachable from it
 *    (dependencies first, each with its own `relatedArtifact`), then every
 *    reachable ViewDefinition stamped with the `url` its relatedArtifact
 *    names. A View entry gives that one ViewDefinition and no Library.
 *  - `composeNodeLibrary(node, doc)` + `composeNodeDependencies(node, doc)` —
 *    what the Python planner (`plan_sqlquery` / `plan_sqlquery_parts`) is
 *    handed to RUN a node. For a Query it is the entry Library of its export;
 *    for a View it is a run-only Library that depends on the view alone, so
 *    the reducer plans `parts=[0]` and executes the view's own body exactly
 *    as a view run did before.
 *
 * This is exactly what `plan_sqlquery` accepts today; `fhir4ds/sqlquery/tests/
 * test_compose_fixture_v3.py` pins it against the real planner.
 *
 * TypeScript checks SHAPE only. The composer's ONE label rule is the spec's
 * sql-name (`^[A-Za-z][A-Za-z0-9_]*$`), enforced at the label input; labels
 * are unique per document. Self, missing and cyclic references are NOT checked
 * here (INV-1): a missing label is the planner's "Resolver failed for
 * relatedArtifact.label=…", a ring is `SQLQueryCycleError` — both surface in
 * Diagnostics with the label. This module never orders, expands or reports on
 * dependencies for the run, builds DDL or selects content (INV-1).
 *
 * Model v2 (`compose: 1`: ONE `sql` + `views[]`) is read only through
 * `migrateComposeDocument`.
 */

import { CONCEPT_MAP_TABLE, conceptSourceProblem, readsConceptMap, type ComposeConceptSource } from "./conceptMap";
import { SQL_NAME, sqlNameKey } from "./sqlName";

/**
 * Which resources a node reads. An app with ONE staged table (the viewing
 * room) leaves this out; the CQL Cleanroom has two and says which:
 * `dataset` = the loaded FHIR dataset, `measureReports` = the MeasureReports
 * the CQL evaluation just produced.
 */
export type ComposeSource = "dataset" | "measureReports";

interface ComposeNodeBase {
  /**
   * The table name the SQL references — the relatedArtifact `label` the
   * planner turns into `CREATE OR REPLACE VIEW "<label>"`. A sql-name
   * (`^[A-Za-z][A-Za-z0-9_]*$`), unique per document.
   */
  label: string;
  /** Canonical linking the Library to this node. */
  resource: string;
  source?: ComposeSource;
}

/** A View: a ViewDefinition. It depends on nothing. */
export interface ComposeViewNode extends ComposeNodeBase {
  kind: "view";
  viewDefinition: Record<string, unknown>;
}

/** A Query: its own SQL body, built on other nodes of this document by `label`. */
export interface ComposeQueryNode extends ComposeNodeBase {
  kind: "query";
  sql: string;
  /** Labels of other nodes (either kind, any depth) this one is built on. */
  dependsOn: string[];
}

export type ComposeNode = ComposeViewNode | ComposeQueryNode;

export interface ComposeDocument {
  /** Format discriminator; the only non-FHIR key in the document. */
  compose: 3;
  name: string;
  description?: string;
  nodes: ComposeNode[];
  /**
   * Where this workspace's concept-map translations come from (machine provenance, never fetched by a
   * node): the terminology server, its release, the operation, and the vocabulary names the map's
   * systems are reported under. Absent when the workspace reads no concept map.
   *
   * `used_by` names the node(s) whose SQL reads the derived table (`concept_map_translations`); the app
   * collects the loaded dataset's codes for them, translates them, and materialises the table. The SQL
   * itself only ever names the TABLE — there is no URL and no `read_parquet` anywhere.
   */
  source?: ComposeConceptSource;
}

/** `doc.source`'s problem, or null when the block is well-shaped and names real nodes. */
function conceptSourceDocProblem(source: unknown, doc: ComposeDocument): string | null {
  const problem = conceptSourceProblem(source, "source");
  if (problem) return problem;
  const labels = new Set(doc.nodes.map((n) => n.label));
  for (const label of (source as ComposeConceptSource).used_by) {
    if (!labels.has(label)) {
      return `source.used_by names "${String(label)}", which is not a View or Query of this workspace.`;
    }
  }
  return null;
}

/** A model-v2 document as it was persisted (`compose: 1`). Read only through `migrateComposeDocument`. */
export interface ComposeDocumentV2 {
  compose: 1;
  name: string;
  description?: string;
  sql: string;
  views: Array<
    | { label: string; resource: string; source?: ComposeSource; kind?: "viewDefinition"; viewDefinition: Record<string, unknown> }
    | { label: string; resource: string; source?: ComposeSource; kind: "sqlView"; sql: string; dependsOn: string[] }
  >;
}

/** The SQL-on-FHIR SQLQuery / SQLView profile canonicals, official form. */
export const SQLQUERY_PROFILE = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery";
export const SQLVIEW_PROFILE = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView";

/** LibraryTypesCodes `sql-query` / `sql-view`; the parser requires the fixed code. */
export const SQLQUERY_TYPE_CODE = "sql-query";
export const SQLVIEW_TYPE_CODE = "sql-view";
export const LIBRARY_TYPES_SYSTEM = "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes";

export const SQL_CONTENT_TYPE = "application/sql;dialect=duckdb";

/** Where the canonicals this module mints live. */
export const RESOURCE_PREFIX = {
  view: "https://example.org/ViewDefinition/",
  query: "https://example.org/SQLQuery/",
  /** Model v2 minted Query canonicals (then `sqlView` views) here; a migrated node keeps its canonical. */
  legacyQuery: "https://example.org/SQLView/",
  library: "https://example.org/SQL/",
} as const;

/**
 * The spec's sql-name (SOF-SQ-01) and the key an identifier folds to once the
 * engine resolves it — one rule, defined in `sqlName.ts`, re-exported here
 * because this module is the composer's public surface for it.
 */
export { SQL_NAME, sqlNameKey } from "./sqlName";

export function isQueryNode(node: ComposeNode): node is ComposeQueryNode {
  return node.kind === "query";
}

export function isViewNode(node: ComposeNode): node is ComposeViewNode {
  return node.kind === "view";
}

export function isComposeDocument(value: unknown): value is ComposeDocument {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return v.compose === 3 && Array.isArray(v.nodes);
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A bare ViewDefinition JSON file: `resource` + `select`, not a composition and not a Library. */
export function isViewDefinitionResource(value: unknown): boolean {
  return isPlainObject(value) && !("compose" in value) && value.resourceType !== "Library" && "select" in value && "resource" in value;
}

/** The persisted shapes `migrateComposeDocument` lifts: a model-v2 composition, or a bare ViewDefinition (plan §6.9 a, g). */
export function isLiftableToCompose(value: unknown): boolean {
  if (!isPlainObject(value)) return false;
  if (value.compose === 1) return Array.isArray(value.views) && typeof value.sql === "string";
  return isViewDefinitionResource(value);
}

/** `null` when `label` is a sql-name, else the sentence the label input shows (blocks commit until fixed). */
export function composeLabelProblem(label: unknown): string | null {
  if (typeof label !== "string" || label === "") return "A label is required — it is the table name the SQL references.";
  if (!SQL_NAME.test(label)) return "A label starts with a letter and continues with letters, digits or underscores (it is a table name in SQL).";
  return null;
}

function ordinal(n: number): string {
  const suffix = n % 10 === 1 && n !== 11 ? "st" : n % 10 === 2 && n !== 12 ? "nd" : n % 10 === 3 && n !== 13 ? "rd" : "th";
  return `${n}${suffix}`;
}

function nodeAt(index: number, node: ComposeNode): string {
  return `the ${ordinal(index + 1)} View or Query ("${String(node?.label ?? "")}")`;
}

/**
 * SHAPE checks only: would the document fail to become a Library at all?
 * Returns null when the document is well-shaped; every problem names its
 * node. The sql-name rule and per-document label uniqueness are the
 * composer's own (a duplicate means two editors write one table); a dangling
 * `dependsOn` is left to the Python planner's typed answer (INV-1).
 */
export function validateComposeDocument(doc: ComposeDocument): string | null {
  // Labels are keyed by `sqlNameKey`: the engine folds identifiers, so `Pats`
  // and `pats` are ONE table and two editors would write the same one
  // (QA-09-001).
  const owner = new Map<string, number>();
  const canonicalOwner = new Map<string, number>();
  for (const [i, node] of doc.nodes.entries()) {
    if (!isPlainObject(node)) return `${nodeAt(i, node as ComposeNode).replace(/ \("[^"]*"\)$/, "")} must be an object.`;
    const at = nodeAt(i, node as ComposeNode);
    const labelProblem = composeLabelProblem(node.label);
    if (labelProblem) return `${at}.label: ${labelProblem}`;
    if (typeof node.resource !== "string" || node.resource.trim() === "") {
      return `${at}.resource must be a non-empty canonical URL identifying the node.`;
    }
    const twin = owner.get(sqlNameKey(node.label));
    if (twin !== undefined) {
      const declared = doc.nodes[twin].label;
      return declared === node.label
        ? `${nodeAt(twin, doc.nodes[twin])} and ${at} share the label "${node.label}"; each View and Query needs its own (a label is a table name, and two editors would write one table).`
        : `${nodeAt(twin, doc.nodes[twin])} ("${declared}") and ${at} ("${node.label}") differ only in case; a label is a table name and SQL resolves identifiers case-insensitively, so both would write the same table.`;
    }
    owner.set(sqlNameKey(node.label), i);
    // The canonical is the identity for everything downstream: the Library's
    // depends-on names it and the dependency map is keyed by, so two nodes
    // under one canonical would keep only the last one's definition.
    const canonTwin = canonicalOwner.get(node.resource);
    if (canonTwin !== undefined) {
      return `${nodeAt(canonTwin, doc.nodes[canonTwin])} and ${at} share the canonical ${JSON.stringify(node.resource)}; each View and Query needs its own (it is what the Library depends on and what the dependency map is keyed by).`;
    }
    canonicalOwner.set(node.resource, i);
    if (node.kind === "query") {
      if (typeof node.sql !== "string" || node.sql.trim() === "") return `${at}.sql must be a non-empty SQL body.`;
      if (!Array.isArray(node.dependsOn) || !node.dependsOn.every((d) => typeof d === "string" && d !== "")) {
        return `${at}.dependsOn must be an array of labels of other nodes in this composition.`;
      }
    } else if (node.kind === "view") {
      if (!isPlainObject(node.viewDefinition)) return `${at}.viewDefinition must be a ViewDefinition object.`;
    } else {
      return `${at}.kind must be "view" or "query" (got ${JSON.stringify(node.kind)}).`;
    }
    if (node.source !== undefined && node.source !== "dataset" && node.source !== "measureReports") {
      return `${at}.source must be "dataset" or "measureReports" (got ${JSON.stringify(node.source)}).`;
    }
  }
  if (doc.source !== undefined) {
    const problem = conceptSourceDocProblem(doc.source, doc);
    if (problem) return problem;
    return null;
  }
  // The MIRROR of REV-W-006 (v0.0.28 QA-13-004): a Query whose SQL reads the derived table needs the
  // declaration that says WHERE its rows come from. Without `source` the table is never materialised
  // (StepInput.translations is wired only when the document declares one), so the run died on DuckDB's
  // own "Table with name concept_map_translations does not exist" instead of naming the missing
  // declaration — the same 0-rows-from-a-missing-input class the other direction refuses.
  for (const [i, node] of doc.nodes.entries()) {
    if (node.kind !== "query" || typeof node.sql !== "string" || !readsConceptMap(node.sql)) continue;
    return (
      `${nodeAt(i, node)} reads ${CONCEPT_MAP_TABLE}, but this workspace declares no \`source\` for the ` +
      `concept map, so the table is never materialised. Declare the terminology server, the map and its ` +
      `target system: the map is translated for the loaded data before any SQL reads it.`
    );
  }
  return null;
}

/**
 * Why the node at `index` cannot be RENAMED to `label` in `doc`: the
 * sql-name rule, or another node already carrying the label. `null` when
 * the rename is allowed. One rule for every app — the label input of a
 * tab (the viewing room) and the rename in a drawer (the Cleanroom) both
 * ask here (R24).
 */
export function composeRenameProblem(doc: ComposeDocument, index: number, label: unknown): string | null {
  const own = composeLabelProblem(label);
  if (own) return own;
  const key = sqlNameKey(String(label));
  const twin = doc.nodes.find((other, j) => j !== index && sqlNameKey(other.label) === key);
  if (!twin) return null;
  return twin.label === label
    ? `Another View or Query is already called "${String(label)}" — each needs its own label (a label is a table name).`
    : `Another View or Query is called "${twin.label}", which differs only in case — a label is a table name and SQL resolves identifiers case-insensitively, so both would write the same table.`;
}

/**
 * Rename `node` (a node OF `doc`) to `label` — MUTATES `doc`; the caller
 * works on its copy. The canonical follows the table name, and a
 * dependency names a node by its label, so every Query that depends on
 * this one follows the rename (R24: "the rename-carries-`dependsOn`
 * behaviour", the same wherever the rename is typed). `label` is not
 * re-validated here: `composeRenameProblem` is the gate.
 */
export function renameComposeNode(doc: ComposeDocument, node: ComposeNode, label: string): void {
  const before = node.label;
  node.label = label;
  node.resource = resourceForLabel(node, label);
  for (const other of doc.nodes) {
    if (other !== node && isQueryNode(other)) {
      other.dependsOn = other.dependsOn.map((l) => (sqlNameKey(l) === sqlNameKey(before) ? label : l));
    }
  }
}

/**
 * Why the node at `index` cannot be REMOVED from `doc`: the nodes whose SQL
 * is built on it, by name — removing the table they read would break their
 * next run. `null` when nothing depends on it.
 */
export function composeRemoveProblem(doc: ComposeDocument, index: number): string | null {
  const node = doc.nodes[index];
  if (!node) return `nodes[${index}] does not exist`;
  const dependents = doc.nodes.filter(
    (other): other is ComposeQueryNode =>
      isQueryNode(other) && other.dependsOn.some((l) => sqlNameKey(l) === sqlNameKey(node.label)),
  );
  if (dependents.length === 0) return null;
  const names = dependents.map((d) => `Query "${d.label}"`).join(", ");
  const verb = dependents.length === 1 ? "depends on" : "depend on";
  return `Cannot remove ${node.kind === "query" ? "Query" : "View"} "${node.label}": ${names} ${verb} it. Untick the dependency first (its Depends-on picker), then remove it.`;
}

/** A FHIR `name` (sql-name): letters/digits/underscore, starting with a letter, from any text. */
export function sqlNameFrom(text: string, fallback: string): string {
  const parts = text.split(/[^A-Za-z0-9]+/).filter(Boolean);
  const joined = parts.map((p, i) => (i === 0 ? p.charAt(0).toLowerCase() + p.slice(1) : p.charAt(0).toUpperCase() + p.slice(1))).join("");
  return joined.slice(0, 60) || fallback;
}

/** A library id from the composition name, or a stable fallback. */
export function composeLibraryId(doc: { name: string }): string {
  const slug = doc.name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  return slug.slice(0, 60) || "sqlquery-composition";
}

/** The composition's FHIR `name` (sql-name) — also the label of a migrated model-v2 query. */
export function composeName(doc: { name: string }): string {
  return sqlNameFrom(doc.name.trim(), "SqlqueryComposition");
}

/** `label`, or `label_2`, `label_3`… when `taken` already holds it — a sql-name by construction. */
function uniqueLabel(label: string, taken: ReadonlySet<string>): string {
  const takenKeys = new Set([...taken].map(sqlNameKey));
  if (!takenKeys.has(sqlNameKey(label))) return label;
  for (let n = 2; ; n += 1) {
    const candidate = `${label}_${n}`;
    if (!taken.has(candidate)) return candidate;
  }
}

function slug(text: string): string {
  return text.replace(/[^A-Za-z0-9]+/g, "-").replace(/^-+|-+$/g, "").toLowerCase();
}

/** UTF-8 safe base64 (btoa alone corrupts non-Latin1 characters). */
export function base64Utf8(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary);
}

interface ShellInput {
  id: string;
  url: string;
  name: string;
  title?: string;
  description?: string;
  profile: string;
  typeCode: string;
  sql: string;
}

function libraryShell(input: ShellInput): Record<string, unknown> {
  const library: Record<string, unknown> = {
    resourceType: "Library",
    id: input.id,
    url: input.url,
    name: input.name,
    status: "active",
    type: { coding: [{ system: LIBRARY_TYPES_SYSTEM, code: input.typeCode }] },
    meta: { profile: [input.profile] },
    content: [{ contentType: SQL_CONTENT_TYPE, data: base64Utf8(input.sql) }],
  };
  if (input.title !== undefined) library.title = input.title;
  if (input.description !== undefined) library.description = input.description;
  return library;
}

/** The `depends-on` entry for a dependency: its label, and its canonical (or the label itself when no node carries it — for Python to refuse). */
function dependsOn(label: string, doc: ComposeDocument): { type: "depends-on"; label: string; resource: string } {
  return { type: "depends-on", label, resource: nodeByLabel(doc, label)?.resource ?? label };
}

/**
 * A Query node as the Library a planner consumes: an `sql-query` Library when
 * it is the ENTRY, an `sql-view` Library when it is a dependency of another
 * node. Its `relatedArtifact` are its DIRECT dependencies, in `dependsOn`
 * order. No parameters on either (the SQLView parser refuses them).
 */
export function composeQueryLibrary(node: ComposeQueryNode, doc: ComposeDocument, role: "entry" | "dependency"): Record<string, unknown> {
  const entry = role === "entry";
  return {
    ...libraryShell({
      id: (entry ? `${slug(composeLibraryId(doc))}-${slug(node.label)}` : slug(node.label) || "sqlview").slice(0, 64),
      url: node.resource,
      name: entry ? sqlNameFrom(`${composeName(doc)} ${node.label}`, "SqlqueryComposition") : sqlNameFrom(node.label, "SqlView"),
      ...(entry ? { title: `${doc.name} · ${node.label}` } : {}),
      ...(entry && doc.description ? { description: doc.description } : {}),
      profile: entry ? SQLQUERY_PROFILE : SQLVIEW_PROFILE,
      typeCode: entry ? SQLQUERY_TYPE_CODE : SQLVIEW_TYPE_CODE,
      sql: node.sql,
    }),
    relatedArtifact: node.dependsOn.map((label) => dependsOn(label, doc)),
  };
}

/** The url the exported declaration rides under (an absolute extension url, no StructureDefinition needed). */
export const CONCEPT_MAP_SOURCE_EXTENSION = "https://fhir4ds.com/fhir/StructureDefinition/concept-map-source";

/**
 * The machine-readable declaration on an exported Library: WHERE the concept ids came from — the
 * endpoint, the server release, the operation, the map and its target system, the table, and the
 * vocabulary names. One `valueString` holding the declaration's own JSON, so a reader (or a script)
 * gets the whole thing and no invented profile asserts a structure it cannot check.
 */
export function conceptMapSourceExtension(source: ComposeConceptSource): Record<string, unknown> {
  const { used_by: _usedBy, ...declaration } = source;
  return { url: CONCEPT_MAP_SOURCE_EXTENSION, valueString: JSON.stringify(declaration) };
}

/**
 * The Library's description on an export that reads the concept map: the document's own description,
 * then the ONE line saying the translations must be resolved first (and how).
 */
export function conceptMapExportDescription(description: string | undefined, source: ComposeConceptSource): string {
  const line =
    `This SQL reads \`${source.table}\`, which must be resolved FIRST: ` +
    `${source.operation} against ${source.endpoint} (map ${source.concept_map}, target ${source.target_system}, ` +
    `server release ${source.release}) for the codes the loaded data carries. ` +
    `The workspace's \`source\` declaration is on this Library's \`${CONCEPT_MAP_SOURCE_EXTENSION}\` extension.`;
  return description ? `${description}\n\n${line}` : line;
}

/**
 * The `resourceType` an exported ViewDefinition carries. It is what the desktop parser
 * (`fhir4ds.viewdef.parse_view_definition`, `types.py` `validate_root_metadata_fields`)
 * accepts — absent, or this canonical — and what the published SQL-on-FHIR IG 2.0.0
 * examples write. The literal "ViewDefinition" is REFUSED by that parser.
 */
export const VIEWDEFINITION_RESOURCE_TYPE = "https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition";

/**
 * A ViewDefinition as an EXPORTED Bundle entry: a resource (`resourceType`) with the
 * `url` its relatedArtifact names (so a canonical-keyed resolver finds it). Export only —
 * the editor's `node.viewDefinition` is never touched (a new object, no mutation).
 */
export function stampedViewDefinition(node: ComposeViewNode): Record<string, unknown> {
  return { ...node.viewDefinition, url: node.resource, resourceType: VIEWDEFINITION_RESOURCE_TYPE };
}

function nodeByLabel(doc: ComposeDocument, label: string): ComposeNode | undefined {
  return doc.nodes.find((n) => n.label === label);
}

export interface ReachableNodes {
  /** Every node reachable from the entry through `dependsOn`, the entry EXCLUDED, dependencies first. */
  dependencies: ComposeNode[];
  /** The dependencies that are Queries, in `dependencies` order. */
  queries: ComposeQueryNode[];
  /** The dependencies that are Views, in `dependencies` order. */
  views: ComposeViewNode[];
}

/**
 * What an entry node needs, by a walk of the declared `dependsOn` edges. The
 * walk only collects and keeps finite; it neither validates nor reports — a
 * label naming no node is simply absent here (its depends-on entry is still
 * emitted, so the planner says "Resolver failed …"), and a ring yields every
 * node of it once (the planner says `SQLQueryCycleError`).
 */
export function composeReachable(entry: ComposeNode, doc: ComposeDocument): ReachableNodes {
  const order: ComposeNode[] = [];
  const seen = new Set<string>([entry.label]);
  const visit = (node: ComposeNode): void => {
    if (isQueryNode(node)) {
      for (const label of node.dependsOn) {
        if (seen.has(label)) continue;
        const dep = nodeByLabel(doc, label);
        if (!dep) continue;
        seen.add(label);
        visit(dep);
        order.push(dep);
      }
    }
  };
  visit(entry);
  return {
    dependencies: order,
    queries: order.filter(isQueryNode),
    views: order.filter(isViewNode),
  };
}

/**
 * The Library the planner plans for a node. A Query → its `sql-query`
 * entry Library (the first entry of its export). A View → a run-only Library
 * (`SELECT * FROM "<label>"`, depending on the view alone) so a view run is
 * planned `parts=[0]` and the view's own body executes, as before; it is
 * never exported.
 */
export function composeNodeLibrary(node: ComposeNode, doc: ComposeDocument): Record<string, unknown> {
  if (isQueryNode(node)) return composeQueryLibrary(node, doc, "entry");
  return {
    ...libraryShell({
      id: `${slug(composeLibraryId(doc))}-${slug(node.label)}`.slice(0, 64),
      url: `${RESOURCE_PREFIX.library}${slug(composeLibraryId(doc))}-${slug(node.label)}`.slice(0, 64),
      name: sqlNameFrom(`${composeName(doc)} ${node.label}`, "SqlqueryComposition"),
      profile: SQLQUERY_PROFILE,
      typeCode: SQLQUERY_TYPE_CODE,
      sql: `SELECT * FROM "${node.label}"`,
    }),
    relatedArtifact: [dependsOn(node.label, doc)],
  };
}

/**
 * Map each relatedArtifact canonical to what it names — the `dependencies`
 * mapping `fhir4ds.sqlquery.plan_sqlquery` resolves against: every node
 * reachable from `entry`. For a View entry it is the view itself. The same
 * objects the Bundle carries, so what the browser plans IS what a desktop
 * would run.
 */
export function composeNodeDependencies(entry: ComposeNode, doc: ComposeDocument): Record<string, Record<string, unknown>> {
  const out: Record<string, Record<string, unknown>> = {};
  if (isViewNode(entry)) {
    out[entry.resource] = stampedViewDefinition(entry);
    return out;
  }
  for (const node of composeReachable(entry, doc).dependencies) {
    out[node.resource] = isQueryNode(node) ? composeQueryLibrary(node, doc, "dependency") : stampedViewDefinition(node);
  }
  return out;
}

/**
 * The export of `entry` (plan §6.9 f): a FHIR `collection` Bundle whose
 * first entry is the entry node. A Query → its `sql-query` Library, then one
 * `sql-view` Library per reachable Query (dependencies first, each with its
 * own `relatedArtifact`), then every reachable ViewDefinition stamped with
 * its `url`. A View → that one ViewDefinition, no Library. The desktop
 * recipe is `library = entry[0]; deps = {e.url: e for e in entry[1:]}`.
 */
export function composeNodeBundle(entry: ComposeNode, doc: ComposeDocument): Record<string, unknown> {
  if (isViewNode(entry)) {
    return { resourceType: "Bundle", type: "collection", entry: [stampedViewDefinition(entry)] };
  }
  const reachable = composeReachable(entry, doc);
  const entryLibrary = composeQueryLibrary(entry, doc, "entry");
  // The export as a WHOLE needs the concept map when any Library it carries reads the derived table (the
  // entry itself, or a dependency such as the `athena_concept_map` node). That is what the declaration and
  // the one "resolve it first" line are attached to — the entry Library, which is the file a person opens.
  const usesMap = doc.source !== undefined && [entry, ...reachable.queries].some((q) => isQueryNode(q) && readsConceptMap(q.sql));
  return {
    resourceType: "Bundle",
    type: "collection",
    entry: [
      usesMap ? withConceptMapDeclaration(entryLibrary, doc) : entryLibrary,
      ...reachable.queries.map((q) => composeQueryLibrary(q, doc, "dependency")),
      ...reachable.views.map(stampedViewDefinition),
    ],
  };
}

/**
 * An exported Library that (transitively) reads `concept_map_translations` carries WHERE those rows came
 * from and the one instruction a desktop reader needs: resolve the translations first. The SQL itself keeps
 * the TABLE name — no URL, no file — so the exported query is the same statement the browser ran.
 */
function withConceptMapDeclaration(library: Record<string, unknown>, doc: ComposeDocument): Record<string, unknown> {
  const source = doc.source!;
  const description = typeof library.description === "string" ? library.description : undefined;
  return {
    ...library,
    description: conceptMapExportDescription(description, source),
    extension: [conceptMapSourceExtension(source)],
  };
}

/** The export's file name: `<composition-slug>--<node-label>.bundle.json` (plan §6.9 f). */
export function composeBundleFileName(entry: ComposeNode, doc: ComposeDocument): string {
  return `${composeLibraryId(doc)}--${entry.label}.bundle.json`;
}

/**
 * Lift a persisted document to model v3 — pure: the same input gives the
 * same output and the input is never mutated.
 *
 *  - `compose: 1` → every view in order (a ViewDefinition view → a View node;
 *    an `sqlView` view → a Query node keeping its `dependsOn` labels), then
 *    ONE Query node for the former top-level SQL: the LAST tab, depending on
 *    every view it could see (which is exactly what it could see before). Its
 *    label is the composition's FHIR name (`composeName`), made unique
 *    against the views' labels.
 *  - a bare ViewDefinition (`resource` + `select`, no `compose`) → one View
 *    node: `label` = its `name` when that is a sql-name, else `view`;
 *    `resource` = its `url` or the canonical this module mints for the label.
 *  - `compose: 3` → the document itself.
 *  - anything else → null (the caller says so; nothing is guessed).
 *
 * The result is not validated: a persisted label the v3 rules refuse is
 * reported by `validateComposeDocument`, naming the node, not dropped here.
 */
export function migrateComposeDocument(value: unknown): ComposeDocument | null {
  if (isComposeDocument(value)) return value;
  if (!isPlainObject(value)) return null;
  if (value.compose === 1) {
    const v2 = value as unknown as ComposeDocumentV2;
    if (typeof v2.name !== "string" || !Array.isArray(v2.views) || typeof v2.sql !== "string") return null;
    const nodes: ComposeNode[] = [];
    for (const view of v2.views) {
      if (!isPlainObject(view)) return null;
      const base = { label: view.label, resource: view.resource, ...(view.source !== undefined ? { source: view.source } : {}) };
      if (view.kind === "sqlView") {
        nodes.push({ kind: "query", ...base, sql: String(view.sql), dependsOn: [...(view.dependsOn ?? [])] });
      } else {
        nodes.push({ kind: "view", ...base, viewDefinition: { ...(view.viewDefinition as Record<string, unknown>) } });
      }
    }
    const label = uniqueLabel(composeName(v2) || "query", new Set(nodes.map((n) => n.label)));
    nodes.push({
      kind: "query",
      label,
      resource: `${RESOURCE_PREFIX.query}${label}`,
      sql: v2.sql,
      dependsOn: v2.views.map((v) => v.label),
    });
    return { compose: 3, name: v2.name, ...(v2.description !== undefined ? { description: v2.description } : {}), nodes };
  }
  if (isViewDefinitionResource(value)) {
    const vd = value as Record<string, unknown>;
    const label = typeof vd.name === "string" && SQL_NAME.test(vd.name) ? vd.name : "view";
    const name = typeof vd.name === "string" && vd.name.trim() !== "" ? vd.name : label;
    return {
      compose: 3,
      name,
      nodes: [{ kind: "view", label, resource: typeof vd.url === "string" && vd.url !== "" ? vd.url : `${RESOURCE_PREFIX.view}${label}`, viewDefinition: { ...vd } }],
    };
  }
  return null;
}

/** The next free `<prefix><n>` label: one past the highest such label already in the document. */
function freshLabel(prefix: "view" | "query", existing: ReadonlyArray<ComposeNode>): string {
  const taken = new Set(existing.map((n) => n.label));
  let max = 0;
  for (const label of taken) {
    const m = new RegExp(`^${prefix}(\\d+)$`).exec(label);
    if (m) max = Math.max(max, Number(m[1]));
  }
  return `${prefix}${max + 1}`;
}

/** A fresh, runnable View node for a new tab. */
export function newComposeView(existing: ReadonlyArray<ComposeNode>): ComposeViewNode {
  const label = freshLabel("view", existing);
  return {
    kind: "view",
    label,
    resource: `${RESOURCE_PREFIX.view}${label}`,
    viewDefinition: {
      resource: "Patient",
      select: [{ column: [{ name: "id", path: "id", type: "string" }] }],
    },
  };
}

/** A fresh Query node for a new tab, depending on nothing: the user picks what it depends on (plan §6.9 e). */
export function newComposeQuery(existing: ReadonlyArray<ComposeNode>): ComposeQueryNode {
  const label = freshLabel("query", existing);
  return { kind: "query", label, resource: `${RESOURCE_PREFIX.query}${label}`, sql: "SELECT 1 AS one", dependsOn: [] };
}

/** The canonical a node's `resource` becomes when its table name changes. */
export function resourceForLabel(node: ComposeNode, label: string): string {
  return isQueryNode(node) ? `${RESOURCE_PREFIX.query}${label || "query"}` : `${RESOURCE_PREFIX.view}${label || "view"}`;
}

export function serializeComposeDocument(doc: ComposeDocument): string {
  return JSON.stringify(doc, null, 2) + "\n";
}

/**
 * The label's problem for THIS document (shared by the viewing room's node
 * bar and any app that renames a node where its name is shown): the sql-name
 * rule, and no two nodes under one label (two editors would write one table).
 */
export function nodeLabelProblem(label: string, nodes: ReadonlyArray<ComposeNode>, index: number): string | null {
  // ONE rule, one sentence (RV-T4C-08): the pane's label box and a drawer's rename
  // ask the same question, so it is answered by the same function.
  return composeRenameProblem({ compose: 3, name: "", nodes: [...nodes] }, index, label);
}

/** A dependency badge's kind word: the node's kind, or `Gone` for a label that names no node any more (it can still be removed). */
export function dependencyBadgeKind(label: string, nodes: ReadonlyArray<ComposeNode>, kindLabel: Record<"view" | "query", string>): string {
  const node = nodes.find((n) => n.label === label);
  return node ? kindLabel[isQueryNode(node) ? "query" : "view"] : "Gone";
}
