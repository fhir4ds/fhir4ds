/**
 * A Query's JSON tab IS the Library (owner ruling R19, 2026-12-03).
 *
 * The JSON view of a Query node shows the standards-conformant `sql-query`
 * Library a planner reads — exactly `composeQueryLibrary(node, doc, "entry")`:
 * `content[].data` holds the SQL base64-encoded, and there is one
 * `relatedArtifact` `{type: "depends-on", label, resource}` per dependency.
 * This module is the way back: it decodes an edited or pasted Library into
 * the node's own fields (the SQL, the `dependsOn` labels, the label), or it
 * says exactly why it cannot. Nothing is guessed and nothing is dropped
 * silently: a Library that is not accepted is the caller's to KEEP as a draft
 * with the problem shown (the Amendment 6 draft rule).
 *
 * Pure TypeScript, no React, no DOM beyond `atob` / `TextDecoder`; both apps'
 * composers call the same three functions.
 *
 * What the decoder does NOT keep, by design: the Library's `id`, `url`,
 * `title`, `description` and `status` value. They identify and describe the
 * Library; the composer derives `id`, `url`, `name`, `title` and
 * `description` from the document every time it writes one, and it always
 * writes `status: "active"`. The editors say so under the JSON view.
 * `fhir4ds/sqlquery/tests/test_compose_fixture_library.py` pins that the
 * real Python parser accepts what `queryLibraryJson` writes.
 */

import { SQL_NAME, SQLQUERY_PROFILE, composeName, composeQueryLibrary, renameComposeNode, sqlNameFrom, sqlNameKey, type ComposeDocument, type ComposeQueryNode } from "./composeDocument";

/** The JSON text a Query's JSON tab shows: its `sql-query` entry Library, pretty-printed. */
export function queryLibraryJson(node: ComposeQueryNode, doc: ComposeDocument): string {
  return JSON.stringify(composeQueryLibrary(node, doc, "entry"), null, 2);
}

/** What a Library carries into a Query node. `label: null` keeps the node's label. */
export interface DecodedQueryLibrary {
  sql: string;
  dependsOn: string[];
  label: string | null;
}

export type QueryLibraryDecode =
  | { ok: true; value: DecodedQueryLibrary }
  | { ok: false; problem: string };

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Strict base64 → UTF-8 text, or `null`: the alphabet and padding must be
 * exact (Python's `base64.b64decode(validate=True)` on the planner side
 * refuses the same inputs) and the bytes must be valid UTF-8.
 */
export function decodeBase64Utf8(data: string): string | null {
  if (!/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(data)) return null;
  let binary: string;
  try {
    binary = atob(data);
  } catch {
    return null;
  }
  const bytes = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return null;
  }
}

/**
 * Decode a Library into a Query's fields.
 *
 * @param library  the parsed JSON of the editor (or a pasted file)
 * @param doc      the composition the node lives in — the ONLY place a
 *                 depends-on label may point
 * @param self     the label of the node being edited (`null` when the Library
 *                 will become a NEW node): a dependency on it is refused
 *
 * Refused, each naming what is wrong: not a Library; a profile other than
 * the SQLQuery one; no `application/sql` content; `data` that is not strict
 * base64 of UTF-8; an empty SQL body; no `status`; a relatedArtifact that is
 * not `depends-on`; a depends-on label that is not a sql-name, that names no
 * node of this composition, that names the node itself, or whose `resource`
 * is not that node's canonical; a label that is taken (an edit of an existing
 * node).
 */
export function decodeQueryLibrary(library: unknown, doc: ComposeDocument, self: string | null): QueryLibraryDecode {
  if (!isPlainObject(library)) return { ok: false, problem: "a Query's JSON is one JSON object: a Library." };
  if (library.resourceType !== "Library") return { ok: false, problem: `resourceType must be "Library" (got ${JSON.stringify(library.resourceType ?? null)}).` };
  const meta = library.meta;
  const profiles = isPlainObject(meta) && Array.isArray(meta.profile) ? meta.profile : [];
  if (!profiles.includes(SQLQUERY_PROFILE)) {
    return { ok: false, problem: `meta.profile must list the Query profile ${JSON.stringify(SQLQUERY_PROFILE)} (got ${JSON.stringify(profiles)}).` };
  }
  if (typeof library.status !== "string" || library.status === "") return { ok: false, problem: "status is required (a Library always carries one)." };

  // The SQL: the first `application/sql` content (a dialect suffix is allowed).
  const content = library.content;
  if (!Array.isArray(content)) return { ok: false, problem: "content is missing: it holds the SQL as `data`, base64-encoded." };
  const sqlContents = content.filter((c) => isPlainObject(c) && typeof c.contentType === "string" && (c.contentType === "application/sql" || c.contentType.startsWith("application/sql;")));
  if (sqlContents.length === 0) return { ok: false, problem: "content has no entry whose contentType is \"application/sql\" — that entry holds the SQL." };
  const data = sqlContents[0].data;
  if (typeof data !== "string") return { ok: false, problem: "content.data must be a string: the SQL, base64-encoded." };
  const sql = decodeBase64Utf8(data);
  if (sql === null) return { ok: false, problem: "content.data is not valid base64 of UTF-8 text." };
  if (sql.trim() === "") return { ok: false, problem: "content.data holds no SQL." };

  // The dependencies: every relatedArtifact is a depends-on entry naming a node of THIS composition.
  const artifacts = library.relatedArtifact ?? [];
  if (!Array.isArray(artifacts)) return { ok: false, problem: "relatedArtifact must be an array of depends-on entries." };
  const dependsOn: string[] = [];
  for (const [i, artifact] of artifacts.entries()) {
    const at = `relatedArtifact[${i}]`;
    if (!isPlainObject(artifact)) return { ok: false, problem: `${at} must be an object.` };
    if (artifact.type !== "depends-on") return { ok: false, problem: `${at}.type must be "depends-on" (got ${JSON.stringify(artifact.type ?? null)}).` };
    const label = artifact.label;
    if (typeof label !== "string" || !SQL_NAME.test(label)) return { ok: false, problem: `${at}.label must be a table name (a label starts with a letter and continues with letters, digits or underscores).` };
    if (self !== null && sqlNameKey(label) === sqlNameKey(self)) {
      return { ok: false, problem: `${at}: "${label}" is this Query itself — a Query cannot depend on itself.` };
    }
    // Labels resolve through the engine's fold, so a depends-on entry spelled
    // in another case still names the same table (QA-09-001).
    const target = doc.nodes.find((n) => sqlNameKey(n.label) === sqlNameKey(label));
    if (!target) return { ok: false, problem: `${at}: no View or Query here is called "${label}" — a depends-on entry names an existing View or Query by its table name.` };
    if (artifact.resource !== undefined && artifact.resource !== target.resource) {
      return { ok: false, problem: `${at}: "${label}" is ${JSON.stringify(target.resource)}, not ${JSON.stringify(artifact.resource)} — the entry must name the View or Query's own canonical, or leave resource out.` };
    }
    if (dependsOn.some((d) => sqlNameKey(d) === sqlNameKey(label))) {
      return { ok: false, problem: `${at}: "${label}" is listed twice.` };
    }
    dependsOn.push(label);
  }

  // The label: the builder writes `name` as the composition's name joined with the node's label, so an
  // unchanged name means "keep the label"; any other sql-name `name` is the new label.
  let label: string | null = null;
  const name = library.name;
  if (typeof name === "string" && SQL_NAME.test(name)) {
    const written = self === null ? null : sqlNameFrom(`${composeName(doc)} ${self}`, "SqlqueryComposition");
    if (name !== written) {
      // An EDIT cannot take another node's label (two editors would write one table); a NEW node
      // (`self === null`) gets the next free spelling from `queryNodeFromLibrary`.
      if (self !== null && doc.nodes.some((n) => sqlNameKey(n.label) === sqlNameKey(name))) {
        return { ok: false, problem: `Another View or Query is already called "${name}" — each needs its own label (a label is a table name).` };
      }
      label = name;
    }
  }
  return { ok: true, value: { sql, dependsOn, label } };
}

/**
 * Write a decoded Library into `node` as `node` sits in `doc`: the SQL, the
 * dependencies, and — when the Library's `name` is a new label — the rename,
 * which every node that depends on this one follows (as the label input's does).
 */
export function applyQueryLibrary(doc: ComposeDocument, node: ComposeQueryNode, value: DecodedQueryLibrary): void {
  node.sql = value.sql;
  node.dependsOn = [...value.dependsOn];
  const next = value.label;
  if (next !== null && next !== node.label) renameComposeNode(doc, node, next);
}

/**
 * A pasted Library as a NEW Query node for `doc` (the viewing room's and the
 * Cleanroom's import paths). Its label is the Library's `name`, else its
 * `id` as a sql-name, else `query`; a taken label gets `_2`, `_3`… (it is a NEW node: the
 * composition keeps the label it already has). Its dependencies must name
 * nodes of `doc` — the same rule as an edit.
 */
export function queryNodeFromLibrary(library: unknown, doc: ComposeDocument): QueryLibraryDecode & { node?: ComposeQueryNode } {
  const decoded = decodeQueryLibrary(library, doc, null);
  if (!decoded.ok) return decoded;
  const { sql, dependsOn } = decoded.value;
  // A Library `id` may hold `-` and `.` (FHIR's id rule), which a table name may not: it becomes the sql-name form.
  const idLabel = isPlainObject(library) && typeof library.id === "string" && library.id !== "" ? sqlNameFrom(library.id, "") : "";
  const raw = decoded.value.label ?? (idLabel !== "" ? idLabel : "query");
  const taken = new Set(doc.nodes.map((n) => n.label));
  let label = raw;
  for (let n = 2; taken.has(label); n += 1) label = `${raw}_${n}`;
  const resource = isPlainObject(library) && typeof library.url === "string" && library.url !== "" ? library.url : `https://example.org/SQLQuery/${label}`;
  return { ok: true, value: decoded.value, node: { kind: "query", label, resource, sql, dependsOn } };
}

/** Is this a Library at all (the import paths ask before they decode)? */
export function isLibraryResource(value: unknown): boolean {
  return isPlainObject(value) && value.resourceType === "Library";
}

/**
 * After a badge is removed from the Query's bar (R22), which badge's remove
 * control takes focus: the one that stood after it, else the one before, else
 * `null` — the picker trigger. Pure, so both apps move focus the same way.
 *
 * @param previousCount  how many badges there were
 * @param removedIndex   the removed badge's position among them
 */
export function badgeFocusTarget(previousCount: number, removedIndex: number): number | null {
  const remaining = previousCount - 1;
  if (remaining <= 0) return null;
  return Math.min(removedIndex, remaining - 1);
}
