/**
 * SQLQuery composition: several views (ViewDefinitions and reusable
 * SQLViews) plus one SQLQuery body, authored as a single document.
 *
 * ONE model for every web app (the viewing room and the CQL Cleanroom), like
 * `web/shared/valuesetBridge.ts`. It is pure TypeScript with no imports so
 * either app's bundler can load it from outside its root; editor chrome stays
 * per app.
 *
 * The document is the ONLY stored form (feature plan §5.2, INV-6). What
 * leaves it is the standards artifact, a pure function of the document:
 * `composeToLibrary` builds the SQL-on-FHIR SQLQuery Library (base64 SQL
 * body, one `depends-on` relatedArtifact per view whose `label` is the table
 * name the SQL references); an SQLView view becomes its own SQLView Library
 * the outer Library depends on; `composeToBundle` wraps it all into a FHIR
 * Bundle with every ViewDefinition stamped with the `url` its relatedArtifact
 * names, so a desktop resolver keyed by canonical can find each one.
 *
 * TypeScript checks SHAPE only. Every profile rule — label syntax, label
 * uniqueness, dependency existence, cycles, dialect — is answered by the ONE
 * Python planner (`fhir4ds.sqlquery`) that consumes the Library, typed. This
 * module never resolves a dependency, detects a cycle, orders or expands a
 * view, builds DDL or selects content (INV-1).
 *
 * SQL is authored as PLAIN TEXT here because nobody edits base64 in a
 * browser editor; the Library is where it gets encoded.
 */

/**
 * Which resources a view reads. An app with ONE staged table (the viewing
 * room) leaves this out; the CQL Cleanroom has two and says which:
 * `dataset` = the loaded FHIR dataset, `measureReports` = the MeasureReports
 * the CQL evaluation just produced.
 */
export type ComposeSource = "dataset" | "measureReports";

interface ComposeViewBase {
  /** Table name the SQL references — the relatedArtifact `label` (sql-name). */
  label: string;
  /** Canonical linking the Library to this view. */
  resource: string;
  source?: ComposeSource;
}

/** A ViewDefinition, flattened into a view by the planner. */
export interface ComposeViewDefinitionView extends ComposeViewBase {
  kind?: "viewDefinition";
  viewDefinition: Record<string, unknown>;
}

/**
 * A reusable SQL view: its own SQL body, built on other views of this
 * document named by their `label`. The planner expands what it depends on
 * before what uses it, at any depth, and reports a ring as a cycle.
 */
export interface ComposeSqlView extends ComposeViewBase {
  kind: "sqlView";
  sql: string;
  /** Labels of other views in this document this one is built on. */
  dependsOn: string[];
}

export type ComposeView = ComposeViewDefinitionView | ComposeSqlView;

export interface ComposeDocument {
  /** Format discriminator; the only non-FHIR key in the document. */
  compose: 1;
  name: string;
  description?: string;
  sql: string;
  views: ComposeView[];
}

/** The SQL-on-FHIR SQLQuery / SQLView profile canonicals, official form. */
export const SQLQUERY_PROFILE = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery";
export const SQLVIEW_PROFILE = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView";

/** LibraryTypesCodes `sql-query` / `sql-view`; the parser requires the fixed code. */
export const SQLQUERY_TYPE_CODE = "sql-query";
export const SQLVIEW_TYPE_CODE = "sql-view";
export const LIBRARY_TYPES_SYSTEM = "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes";

export const SQL_CONTENT_TYPE = "application/sql;dialect=duckdb";

export function isComposeDocument(value: unknown): value is ComposeDocument {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return v.compose === 1 && Array.isArray(v.views) && typeof v.sql === "string";
}

export function isSqlView(view: ComposeView): view is ComposeSqlView {
  return view.kind === "sqlView";
}

/**
 * SHAPE checks only: would the document fail to become a Library at all?
 * Returns null when the document is well-shaped. Nothing here is a profile
 * rule; those are the Python planner's typed answers.
 */
export function validateComposeDocument(doc: ComposeDocument): string | null {
  // The canonical is the view's identity for everything downstream: the
  // Library's depends-on names it and the dependency map is keyed by, so
  // two views under one canonical would keep only the last one's
  // definition. Label uniqueness stays the Python planner's answer: when
  // the labels are equal the canonical collision is that error's shadow
  // (the label input syncs the canonical), and the planner refuses it.
  const canonicalOwner = new Map<string, number>();
  for (const [i, view] of doc.views.entries()) {
    const at = `views[${i}]`;
    if (typeof view.label !== "string" || view.label === "") return `${at}.label must be a non-empty string; it is the table name the SQL references.`;
    if (typeof view.resource !== "string" || view.resource.trim() === "") {
      return `${at}.resource must be a non-empty canonical URL identifying the view.`;
    }
    const owner = canonicalOwner.get(view.resource);
    if (owner !== undefined && doc.views[owner].label !== view.label) {
      return `views[${owner}] and ${at} share the canonical ${JSON.stringify(view.resource)}; each view needs its own (it is what the Library depends on and what the dependency map is keyed by).`;
    }
    if (owner === undefined) canonicalOwner.set(view.resource, i);
    if (view.kind === "sqlView") {
      if (typeof view.sql !== "string" || view.sql.trim() === "") return `${at}.sql must be a non-empty SQL body.`;
      if (!Array.isArray(view.dependsOn) || !view.dependsOn.every((d) => typeof d === "string" && d !== "")) {
        return `${at}.dependsOn must be an array of table names (labels) of other views in this composition.`;
      }
    } else if (view.kind !== undefined && view.kind !== "viewDefinition") {
      return `${at}.kind must be "viewDefinition" or "sqlView" (got ${JSON.stringify(view.kind)}).`;
    } else if (typeof view.viewDefinition !== "object" || view.viewDefinition === null || Array.isArray(view.viewDefinition)) {
      return `${at}.viewDefinition must be a ViewDefinition object.`;
    }
    if (view.source !== undefined && view.source !== "dataset" && view.source !== "measureReports") {
      return `${at}.source must be "dataset" or "measureReports" (got ${JSON.stringify(view.source)}).`;
    }
  }
  if (doc.sql.trim() === "") return '"sql" is empty.';
  return null;
}

/** UTF-8 safe base64 (btoa alone corrupts non-Latin1 characters). */
export function base64Utf8(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary);
}

function libraryShell(id: string, url: string, name: string, profile: string, typeCode: string, sql: string) {
  return {
    resourceType: "Library",
    id,
    url,
    name,
    status: "active",
    type: { coding: [{ system: LIBRARY_TYPES_SYSTEM, code: typeCode }] },
    meta: { profile: [profile] },
    content: [{ contentType: SQL_CONTENT_TYPE, data: base64Utf8(sql) }],
  };
}

/**
 * The SQLView Library an `sqlView` view stands for. Each `dependsOn` label
 * becomes a `depends-on` on that view's canonical. A `dependsOn` naming no
 * view of this document is emitted as a dependency on that name itself —
 * the planner's typed "Resolver failed for relatedArtifact.label=…
 * resource=…" is then the one answer (TS does not check it).
 */
export function composeSqlViewLibrary(view: ComposeSqlView, doc: ComposeDocument): Record<string, unknown> {
  const byLabel = new Map(doc.views.map((v) => [v.label, v] as const));
  return {
    ...libraryShell(sqlViewId(view.label), view.resource, sqlViewName(view.label), SQLVIEW_PROFILE, SQLVIEW_TYPE_CODE, view.sql),
    relatedArtifact: view.dependsOn.map((label) => ({
      type: "depends-on",
      label,
      resource: byLabel.get(label)?.resource ?? label,
    })),
  };
}

/** Build the SQL-on-FHIR SQLQuery Library this composition stands for. */
export function composeToLibrary(doc: ComposeDocument): Record<string, unknown> {
  const library: Record<string, unknown> = {
    ...libraryShell(
      composeLibraryId(doc),
      composeLibraryUrl(doc),
      composeName(doc),
      SQLQUERY_PROFILE,
      SQLQUERY_TYPE_CODE,
      doc.sql,
    ),
    title: doc.name,
    relatedArtifact: doc.views.map((v) => ({ type: "depends-on", label: v.label, resource: v.resource })),
  };
  if (doc.description) library.description = doc.description;
  return library;
}

/** A ViewDefinition with the `url` its relatedArtifact names (so a canonical-keyed resolver finds it). */
export function stampedViewDefinition(view: ComposeViewDefinitionView): Record<string, unknown> {
  return { ...view.viewDefinition, url: view.resource };
}

/**
 * The composition as a FHIR Bundle (type `collection`): the SQLQuery Library
 * first, then every SQLView Library, then every ViewDefinition — each
 * stamped with its `url`. This is the portable artifact; the desktop recipe
 * is to take the first entry as the Library and resolve the rest by `url`
 * (pinned by `fhir4ds/sqlquery/tests/test_compose_fixture.py`).
 */
export function composeToBundle(doc: ComposeDocument): Record<string, unknown> {
  return {
    resourceType: "Bundle",
    type: "collection",
    entry: [
      composeToLibrary(doc),
      ...doc.views.filter(isSqlView).map((v) => composeSqlViewLibrary(v, doc)),
      ...doc.views.filter((v) => !isSqlView(v)).map((v) => stampedViewDefinition(v as ComposeViewDefinitionView)),
    ],
  };
}

/**
 * Map each relatedArtifact canonical to what it names — the `dependencies`
 * mapping `fhir4ds.sqlquery.plan_sqlquery` resolves against. The same
 * objects the Bundle carries, so what the browser plans IS what a desktop
 * would run.
 */
export function composeDependencies(doc: ComposeDocument): Record<string, Record<string, unknown>> {
  const out: Record<string, Record<string, unknown>> = {};
  for (const v of doc.views) {
    out[v.resource] = isSqlView(v) ? composeSqlViewLibrary(v, doc) : stampedViewDefinition(v);
  }
  return out;
}

/** A library id from the composition name, or a stable fallback. */
export function composeLibraryId(doc: ComposeDocument): string {
  const slug = doc.name.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  return slug.slice(0, 60) || "sqlquery-composition";
}

function composeLibraryUrl(doc: ComposeDocument): string {
  return `https://example.org/SQL/${composeLibraryId(doc)}`;
}

/** FHIR `name` (sql-name): letters/digits/underscore, starting with a letter. */
export function composeName(doc: ComposeDocument): string {
  const parts = doc.name.trim().split(/[^A-Za-z0-9]+/).filter(Boolean);
  const joined = parts.map((p, i) => (i === 0 ? p.charAt(0).toLowerCase() + p.slice(1) : p.charAt(0).toUpperCase() + p.slice(1))).join("");
  return joined.slice(0, 60) || "SqlqueryComposition";
}

function sqlViewId(label: string): string {
  const slug = label.replace(/[^A-Za-z0-9]+/g, "-").replace(/^-+|-+$/g, "").toLowerCase();
  return (slug || "sqlview").slice(0, 60);
}

function sqlViewName(label: string): string {
  const parts = label.split(/[^A-Za-z0-9]+/).filter(Boolean);
  const joined = parts.map((p, i) => (i === 0 ? p.charAt(0).toLowerCase() + p.slice(1) : p.charAt(0).toUpperCase() + p.slice(1))).join("");
  return joined.slice(0, 60) || "SqlView";
}

let added = 0;

function freshLabel(existing: ComposeView[]): string {
  const taken = new Set(existing.map((v) => v.label));
  let label: string;
  do {
    added += 1;
    label = `view${added}`;
  } while (taken.has(label));
  return label;
}

/** A fresh, runnable ViewDefinition stub for a new view tab. */
export function newComposeView(existing: ComposeView[]): ComposeViewDefinitionView {
  const label = freshLabel(existing);
  return {
    label,
    resource: `https://example.org/ViewDefinition/${label}`,
    viewDefinition: {
      resource: "Patient",
      select: [{ column: [{ name: "id", path: "id", type: "string" }] }],
    },
  };
}

/** A fresh SQLView stub for a new view tab, built on the first view there is. */
export function newComposeSqlView(existing: ComposeView[]): ComposeSqlView {
  const label = freshLabel(existing);
  const base = existing[0]?.label;
  return {
    kind: "sqlView",
    label,
    resource: `https://example.org/SQLView/${label}`,
    sql: base ? `SELECT * FROM ${base}` : "SELECT 1 AS one",
    dependsOn: base ? [base] : [],
  };
}

/** The canonical prefix a view's `resource` gets when its table name changes. */
export function resourceForLabel(view: ComposeView, label: string): string {
  return isSqlView(view) ? `https://example.org/SQLView/${label || "view"}` : `https://example.org/ViewDefinition/${label || "view"}`;
}

export function serializeComposeDocument(doc: ComposeDocument): string {
  return JSON.stringify(doc, null, 2) + "\n";
}
