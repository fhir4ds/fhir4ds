/**
 * Cached generation for SQLQuery compositions (feature plan §6.6).
 *
 * Pure TypeScript, no imports (the `valuesetBridge.ts` pattern). The logic
 * here keeps, per engine generation, the generated SQL of each view block
 * and of the query, keyed by the exact text of every input that produced
 * it; a run recomputes the keys and asks the Python planner only for the
 * keys it does not hold. Whether a view is still IN the engine is never
 * decided here — the engine map is bookkeeping for identity and retirement;
 * presence is the engine's own answer to the view's column probe
 * (`composeSteps.ts`).
 *
 * The one failure this module must never have is a FALSE HIT (a stale block
 * served as current). Its only unilateral error is a needless miss: on any
 * surprise it reports `ok: false` and the run is planned in full by Python
 * (INV-11). Keys are exact canonical-JSON strings, not digests — a `Map` on
 * the text cannot collide.
 *
 * INV-1: the key walk below never orders, validates, expands or reports on
 * dependencies. It reads the declared `depends-on` edges of the BUILT
 * artifacts (the Library and its dependency map — the same bytes Python
 * receives) for one purpose, and stops at the first thing it does not
 * fully recognise.
 */


export interface PlannedViewJson {
  label: string;
  resource: string;
  sql: string;
  create_sql: string;
  drop_sql: string;
  columns_sql: string;
  /**
   * The view's rank in the DOCUMENT's creation order (QA-06-004). `views` are answered in
   * declaration (`relatedArtifact`) order — that is the order a per-block cache and
   * `plan_sqlquery_parts` speak — while a `CREATE OR REPLACE VIEW` binds its body immediately, so a view
   * that joins a later-declared sibling can only be created after it. The rank is the order to APPLY in;
   * a plan whose declaration order already works ranks 0..n-1 in place.
   */
  create_order?: number;
  /** The `joins[].view` references this view declares: what a join can multiply its rows by. */
  join_targets?: string[];
  /**
   * A BOUNDED row count for a join-bearing view (QA-06-003): its rows up to the plan's
   * `max_view_rows + 1`, so an over-cap view is named here instead of surfacing as the engine's
   * `Failed to allocate block` when something finally reads it. Absent/null for a view without `joins`.
   */
  row_count_sql?: string | null;
}

export interface LintItem {
  code: string;
  message: string;
  line: number;
  excerpt: string;
}

/** The planner's output for one top-level relatedArtifact entry (its block). */
export interface BlockEntry {
  key: string;
  views: PlannedViewJson[];
}

export interface QueryEntry {
  key: string;
  sql: string;
  lint: LintItem[];
}

/**
 * What this worker successfully created on this engine: per LABEL, one
 * record per BLOCK KEY. Python's plan repeats a label when an SQLView pulls
 * in a view that is also top-level, and those occurrences sit in different
 * blocks — so "the map holds label → blockKey" is only well-defined per
 * (label, blockKey). A CREATE for a label removes that label's other records
 * whose STATEMENT differs (they just became false: the engine now holds the
 * new text under the name) and keeps those whose statement is identical
 * (still true). A record is written only after its create_sql succeeded and
 * removed only after the label's drop_sql succeeded.
 */
export interface EngineMapRecord {
  /** Key of the block whose SQL created this view; null for an uncacheable run (never reused). */
  blockKey: string | null;
  compositionId: string;
  /** The planner's own retirement statement for this label. */
  dropSql: string;
  /** The exact statement that created the view. */
  createSql: string;
}

type Json = Record<string, unknown>;

/** JSON with object keys sorted recursively: key order and whitespace cannot cause a miss. */
export function canonical(value: unknown): string {
  return JSON.stringify(sortDeep(value));
}

function sortDeep(value: unknown): unknown {
  if (value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(sortDeep);
  // A null-prototype object: an own key literally named "__proto__" (JSON.parse
  // creates those) must become an own property here too, not reassign the
  // prototype — otherwise two different documents would share one key.
  const out: Json = Object.create(null);
  for (const key of Object.keys(value as Json).sort()) {
    const item = (value as Json)[key];
    if (item !== undefined) out[key] = sortDeep(item);
  }
  return out;
}

function isPlainObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The structural test Python uses (runner.py `_resolve_view_sql`): `select` + `resource`, not a Library. */
export function isViewDefinitionDict(dep: unknown): dep is Json {
  return isPlainObject(dep) && dep.resourceType !== "Library" && "select" in dep && "resource" in dep;
}

function isLibraryDict(dep: unknown): dep is Json {
  return isPlainObject(dep) && dep.resourceType === "Library";
}

export type KeyResult =
  | { ok: true; blockKeys: string[]; queryKey: string }
  | { ok: false; reason: string };

type NodeResult = { ok: true; key: string } | { ok: false; reason: string };

/**
 * `node(entry, dep)` from plan §6.6 b. A ViewDefinition keys on its own
 * content, label, canonical and physical table; an SQLView Library keys on
 * all of that PLUS its children's keys (Merkle), so an edit anywhere below
 * changes every key above it. `stack` only keeps the walk finite — a
 * revisited canonical makes the run uncacheable; the CYCLE is Python's to
 * report.
 */
function nodeKey(
  entry: Json,
  dep: unknown,
  deps: Record<string, unknown>,
  tables: Record<string, string>,
  stack: string[],
): NodeResult {
  if (dep === undefined) {
    return { ok: false, reason: `no dependency supplied for ${String(entry.resource)}` };
  }
  if (isViewDefinitionDict(dep)) {
    const table = tables[String(entry.resource)];
    if (typeof table !== "string") {
      return { ok: false, reason: `no source table mapped for ${String(entry.resource)}` };
    }
    return { ok: true, key: canonical(["vd", entry.label, entry.resource, table, dep]) };
  }
  if (isLibraryDict(dep)) {
    if (stack.includes(String(entry.resource))) {
      return { ok: false, reason: `dependency walk revisited ${String(entry.resource)}` };
    }
    const children = dep.relatedArtifact ?? [];
    if (!Array.isArray(children)) return { ok: false, reason: `relatedArtifact of ${String(entry.resource)} is not an array` };
    const childKeys: string[] = [];
    for (const child of children) {
      if (!isPlainObject(child) || typeof child.label !== "string" || typeof child.resource !== "string") {
        return { ok: false, reason: `a relatedArtifact of ${String(entry.resource)} has no label/resource` };
      }
      const childKey = nodeKey(child, deps[child.resource], deps, tables, [...stack, String(entry.resource)]);
      if (!childKey.ok) return childKey;
      childKeys.push(childKey.key);
    }
    return { ok: true, key: canonical(["sv", entry.label, entry.resource, dep, childKeys]) };
  }
  return { ok: false, reason: `unrecognised dependency shape for ${String(entry.resource)}` };
}

/**
 * Recompute every key from the CURRENT artifacts. `namespace` is
 * `wheelTag + "‖" + engineGeneration` (plan §6.6 b, NS).
 *
 * Declines (whole run uncacheable) when: the Library declares parameters;
 * two top-level entries share a label (a cross-entry rule Python enforces
 * that no single block's key can see — Decision 4); an entry lacks a
 * label/resource; or the walk meets anything it does not recognise.
 *
 * The query keys on the whole Library minus `relatedArtifact` — not only
 * `content` — so a change to ANY library-level field the planner validates
 * (content type, name, status, profile, …) regenerates the query part
 * rather than skipping the planner's validation of it. The views are
 * keyed separately, so editing the query still regenerates no view.
 */
export function computeKeys(
  library: Json,
  deps: Record<string, unknown>,
  tables: Record<string, string>,
  namespace: string,
): KeyResult {
  const parameters = library.parameter;
  if (Array.isArray(parameters) && parameters.length > 0) {
    return { ok: false, reason: "the Library declares parameters" };
  }
  const entries = library.relatedArtifact ?? [];
  if (!Array.isArray(entries)) return { ok: false, reason: "relatedArtifact is not an array" };
  const seen = new Set<string>();
  const blockKeys: string[] = [];
  for (const entry of entries) {
    if (!isPlainObject(entry) || typeof entry.label !== "string" || typeof entry.resource !== "string") {
      return { ok: false, reason: "a relatedArtifact has no label/resource" };
    }
    if (seen.has(entry.label)) return { ok: false, reason: `two relatedArtifact entries share the label ${entry.label}` };
    seen.add(entry.label);
    const node = nodeKey(entry, deps[entry.resource], deps, tables, []);
    if (!node.ok) return node;
    blockKeys.push(namespace + canonical(["block", node.key]));
  }
  const { relatedArtifact: _omitted, ...libraryLevel } = library;
  return { ok: true, blockKeys, queryKey: namespace + canonical(["query", libraryLevel]) };
}

/** Views per namespace (blocks + the query). Eviction costs a regeneration and nothing else. */
export const CACHE_BOUND = 64;

/**
 * One worker's cache: the block/query store for the current namespace, plus
 * the engine map. Bound to a namespace by `bind`; a different namespace is a
 * different engine generation or wheel, and empties everything (S-11, S-12).
 * Never persisted (A-2).
 */
export class ComposeCache {
  private namespace: string | null = null;
  /** Blocks AND queries, one bounded LRU (so one composition's query cannot evict another's). */
  private entries = new Map<string, BlockEntry | QueryEntry>();
  private engineMap = new Map<string, Map<string, EngineMapRecord>>();

  constructor(readonly bound: number = CACHE_BOUND) {}

  /** Make `namespace` current; clears every entry when it changed. */
  bind(namespace: string): void {
    if (this.namespace === namespace) return;
    this.namespace = namespace;
    this.entries.clear();
    this.engineMap.clear();
  }

  currentNamespace(): string | null {
    return this.namespace;
  }

  /** Entries held (blocks + queries), for the report. */
  get size(): number {
    return this.entries.size;
  }

  getBlock(key: string): BlockEntry | undefined {
    const hit = this.touch(key);
    return hit && "views" in hit ? hit : undefined;
  }

  putBlock(key: string, views: PlannedViewJson[]): void {
    this.put(key, { key, views: clone(views) });
  }

  getQuery(key: string): QueryEntry | undefined {
    const hit = this.touch(key);
    return hit && "sql" in hit ? hit : undefined;
  }

  putQuery(entry: QueryEntry): void {
    this.put(entry.key, { key: entry.key, sql: entry.sql, lint: clone(entry.lint) });
  }

  /** Most-recently-used last; a copy, so a caller cannot corrupt the entry. */
  private touch(key: string): BlockEntry | QueryEntry | undefined {
    const hit = this.entries.get(key);
    if (!hit) return undefined;
    this.entries.delete(key);
    this.entries.set(key, hit);
    return clone(hit);
  }

  private put(key: string, entry: BlockEntry | QueryEntry): void {
    this.entries.delete(key);
    this.entries.set(key, entry);
    while (this.entries.size > this.bound) {
      const oldest = this.entries.keys().next();
      if (oldest.done) return;
      this.entries.delete(oldest.value);
    }
  }

  /** The record for (label, blockKey), if a successful CREATE wrote one. */
  engineGet(label: string, blockKey: string | null): EngineMapRecord | undefined {
    return this.engineMap.get(label)?.get(engineKey(blockKey));
  }

  /**
   * Written ONLY after the label's create_sql succeeded. The label's records
   * for other blocks survive only while their statement is identical — the
   * engine holds exactly that text under the name; any different statement
   * it held is gone, so its records go.
   */
  engineSet(label: string, record: EngineMapRecord): void {
    const records = this.engineMap.get(label) ?? new Map<string, EngineMapRecord>();
    for (const [key, existing] of records) {
      if (existing.createSql !== record.createSql) records.delete(key);
    }
    records.set(engineKey(record.blockKey), { ...record });
    this.engineMap.set(label, records);
  }

  /** Deleted ONLY after the label's drop_sql succeeded (every block's record: the view is gone). */
  engineDelete(label: string): void {
    this.engineMap.delete(label);
  }

  *engineEntries(): IterableIterator<[string, EngineMapRecord]> {
    for (const [label, records] of this.engineMap) {
      for (const record of records.values()) yield [label, record];
    }
  }
}

function engineKey(blockKey: string | null): string {
  return blockKey ?? "\u0000uncacheable";
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

/** `wheelTag‖generation`: wheel hash + version, and the engine instance. */
export function namespaceFor(wheelTag: string, engineGeneration: number): string {
  return `${wheelTag}‖${engineGeneration}`;
}
