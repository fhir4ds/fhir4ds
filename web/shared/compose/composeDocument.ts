/**
 * SQLQuery composition: several ViewDefinitions + one SQLQuery, authored as
 * a single document.
 *
 * ONE model for every web app (the viewing room and the CQL Cleanroom), like
 * `web/shared/valuesetBridge.ts`. It is pure TypeScript with no imports so
 * either app's bundler can load it from outside its root; editor chrome stays
 * per app.
 *
 * The document is an AUTHORING convenience for this workbench. What leaves
 * it is the standards artifact: `composeToLibrary` builds the SQL-on-FHIR
 * SQLQuery Library (base64 SQL body, one `depends-on` relatedArtifact per
 * view whose `label` is the table name the SQL references), and
 * `composeToBundle` wraps it with the ViewDefinitions into a FHIR Bundle
 * that `fhir4ds.run_sql` executes unchanged on the desktop.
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

export interface ComposeView {
  /** Table name the SQL references — the relatedArtifact `label` (sql-name). */
  label: string;
  /** Canonical used to link the Library to its ViewDefinition. */
  resource: string;
  viewDefinition: Record<string, unknown>;
  source?: ComposeSource;
}

export interface ComposeDocument {
  /** Format discriminator; the only non-FHIR key in the document. */
  compose: 1;
  name: string;
  description?: string;
  sql: string;
  views: ComposeView[];
}

/** The SQL-on-FHIR SQLQuery profile canonical, as the runner requires it. */
export const SQLQUERY_PROFILE = "https://sql-on-fhir.org/ig/StructureDefinition/SQLQuery";

/** LibraryTypesCodes `sql-query`; the runner requires the fixed code. */
export const SQLQUERY_TYPE_CODE = "sql-query";
/**
 * The LibraryTypesCodes system, as `fhir4ds/sqlquery/types.py`
 * (LIBRARY_TYPES_CODESYSTEM_CANONICALS) requires: the spec's own examples
 * use the sql-on-fhir.org spelling, not the base-FHIR `library-type` system.
 */
export const LIBRARY_TYPES_SYSTEM = "https://sql-on-fhir.org/ig/CodeSystem/LibraryTypesCodes";

/** Mirrors `SQL_NAME_PATTERN` in fhir4ds/sqlquery/validator.py. */
const SQL_NAME = /^[A-Za-z][A-Za-z0-9_]*$/;

export function isComposeDocument(value: unknown): value is ComposeDocument {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return v.compose === 1 && Array.isArray(v.views) && typeof v.sql === "string";
}

/**
 * Structural checks whose failures would otherwise surface as opaque parser
 * errors from the Library. Returns null when the document is well-formed.
 */
export function validateComposeDocument(doc: ComposeDocument): string | null {
  if (doc.views.length === 0) return "A composition needs at least one ViewDefinition.";
  const labels = new Set<string>();
  const resources = new Set<string>();
  for (const [i, view] of doc.views.entries()) {
    const at = `views[${i}]`;
    if (typeof view.label !== "string" || !SQL_NAME.test(view.label)) {
      return `${at}.label must start with a letter and use only letters, digits and "_" (got ${JSON.stringify(view.label)}); it is the table name the SQL references.`;
    }
    if (labels.has(view.label)) return `${at}.label "${view.label}" is used by an earlier view; labels must be unique.`;
    labels.add(view.label);
    if (typeof view.resource !== "string" || view.resource.trim() === "") {
      return `${at}.resource must be a non-empty canonical URL identifying the ViewDefinition.`;
    }
    if (resources.has(view.resource)) return `${at}.resource "${view.resource}" is also used by an earlier view.`;
    resources.add(view.resource);
    const vd = view.viewDefinition;
    if (typeof vd !== "object" || vd === null || typeof vd.resource !== "string" || !Array.isArray(vd.select)) {
      return `${at}.viewDefinition must be a ViewDefinition object with "resource" and "select".`;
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

/** Build the SQL-on-FHIR SQLQuery Library this composition stands for. */
export function composeToLibrary(doc: ComposeDocument): Record<string, unknown> {
  const library: Record<string, unknown> = {
    resourceType: "Library",
    id: composeLibraryId(doc),
    url: composeLibraryUrl(doc),
    name: composeName(doc),
    title: doc.name,
    status: "active",
    type: { coding: [{ system: LIBRARY_TYPES_SYSTEM, code: SQLQUERY_TYPE_CODE }] },
    meta: { profile: [SQLQUERY_PROFILE] },
    content: [{ contentType: "application/sql;dialect=duckdb", data: base64Utf8(doc.sql) }],
    relatedArtifact: doc.views.map((v) => ({ type: "depends-on", label: v.label, resource: v.resource })),
  };
  if (doc.description) library.description = doc.description;
  return library;
}

/**
 * The composition as a FHIR Bundle (type `collection`): the SQLQuery Library
 * first, then every ViewDefinition. This is the portable artifact — the same
 * bytes run on the desktop through `fhir4ds.sqlquery.run_sql`.
 */
export function composeToBundle(doc: ComposeDocument): Record<string, unknown> {
  return {
    resourceType: "Bundle",
    type: "collection",
    entry: [composeToLibrary(doc), ...doc.views.map((v) => v.viewDefinition)],
  };
}

/**
 * Map each relatedArtifact canonical to the ViewDefinition it names — the
 * `dependencies` mapping `fhir4ds.sqlquery.plan_sqlquery` resolves against.
 */
export function composeDependencies(doc: ComposeDocument): Record<string, Record<string, unknown>> {
  const out: Record<string, Record<string, unknown>> = {};
  for (const v of doc.views) out[v.resource] = v.viewDefinition;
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

let added = 0;

/** A fresh, runnable ViewDefinition stub for a new view tab. */
export function newComposeView(existing: ComposeView[]): ComposeView {
  added += 1;
  let label = `view${added}`;
  const taken = new Set(existing.map((v) => v.label));
  while (taken.has(label)) {
    added += 1;
    label = `view${added}`;
  }
  return {
    label,
    resource: `https://example.org/ViewDefinition/${label}`,
    viewDefinition: {
      resource: "Patient",
      select: [{ column: [{ name: "id", path: "id", type: "string" }] }],
    },
  };
}

export function serializeComposeDocument(doc: ComposeDocument): string {
  return JSON.stringify(doc, null, 2) + "\n";
}
