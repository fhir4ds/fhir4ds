/**
 * Cached generation — the KEY half of the stale-hit matrix (plan §6.6 b, §8.5).
 *
 * Invariant under test (INV-10/11): a key changes whenever an input that
 * changes the output changes, and only then; on any input TS cannot fully
 * enumerate the whole run is declined (uncacheable) and Python answers.
 * Keys are computed from the BUILT artifacts (Library + dependency map),
 * never from the document.
 */

import { describe, expect, it } from "vitest";
import {
  canonical,
  ComposeCache,
  computeKeys,
  isViewDefinitionDict,
  namespaceFor,
} from "../../../shared/compose/composeCache";
import { composeDependencies, composeToLibrary, type ComposeDocument, type ComposeSqlView, type ComposeView } from "../../../shared/compose/composeDocument";
import { FIXTURE_DOCUMENT, fixtureTables } from "./composeTestKit";

const NS = namespaceFor("wheelhash‖0.0.28", 1);

function keys(doc: ComposeDocument, tables = fixtureTables(doc)) {
  const r = computeKeys(composeToLibrary(doc), composeDependencies(doc), tables, NS);
  if (!r.ok) throw new Error(`fixture unexpectedly uncacheable: ${r.reason}`);
  return r;
}

const view = (doc: ComposeDocument, label: string) => doc.views.find((v) => v.label === label)! as ComposeView & { viewDefinition: Record<string, unknown> };
const setWhere = (doc: ComposeDocument, label: string, where: Record<string, unknown>) => {
  (view(doc, label).viewDefinition as { where?: unknown }).where = where;
};

describe("canonical()", () => {
  it("sorts object keys recursively and keeps array order", () => {
    expect(canonical({ b: 1, a: { d: [2, { z: 1, y: 2 }], c: 3 } })).toBe('{"a":{"c":3,"d":[2,{"y":2,"z":1}]},"b":1}');
    expect(canonical({ a: 1, b: undefined })).toBe('{"a":1}');
  });

  it("keeps an own key named __proto__ (JSON.parse creates it) — two different documents never share a key", () => {
    // JSON.parse gives the object an OWN "__proto__" data property; JSON.stringify
    // (what Python receives) emits it. A plain-object rebuild would silently
    // reassign the prototype instead and drop the key — a false hit.
    const withProto = JSON.parse('{"resource":"Patient","__proto__":{"x":1},"select":[]}') as Record<string, unknown>;
    const without = JSON.parse('{"resource":"Patient","select":[]}') as Record<string, unknown>;
    expect(JSON.stringify(withProto)).toContain("__proto__");
    expect(canonical(withProto)).toContain("__proto__");
    expect(canonical(without)).not.toContain("__proto__");
    expect(canonical(withProto)).not.toBe(canonical(without));
  });

  it("is an exact text, not a digest: different inputs, different strings", () => {
    expect(canonical(["vd", "x", 1])).not.toBe(canonical(["vd", "x", "1"]));
  });
});

describe("the key covers every input that changes the output (S-1 … S-8)", () => {
  it("S-1 a view's own content: editing a top-level ViewDefinition's where changes that block only", () => {
    const before = keys(FIXTURE_DOCUMENT);
    const doc = structuredClone(FIXTURE_DOCUMENT);
    ((view(doc, "observations").viewDefinition as { where: unknown })).where = { path: "status", expr: "'final'" };

    const after = keys(doc);
    expect(after.blockKeys[1]).not.toBe(before.blockKeys[1]);
    expect(after.blockKeys[0]).toBe(before.blockKeys[0]);
    expect(after.blockKeys[2]).toBe(before.blockKeys[2]);
    expect(after.blockKeys[3]).toBe(before.blockKeys[3]);
    expect(after.queryKey).toBe(before.queryKey);
  });

  it("S-2 a nested dependency edited: the dependency's block AND the SQLView's block change", () => {
    const before = keys(FIXTURE_DOCUMENT);
    const doc = structuredClone(FIXTURE_DOCUMENT);
    setWhere(doc, "patients", { path: "active", expr: "true" });

    const after = keys(doc);
    expect(after.blockKeys[0]).not.toBe(before.blockKeys[0]); // patients
    expect(after.blockKeys[2]).not.toBe(before.blockKeys[2]); // joined depends on patients
    expect(after.blockKeys[1]).toBe(before.blockKeys[1]); // observations
  });

  it("S-3 transitive, depth ≥ 2: editing patients changes patients, joined, summary — not observations", () => {
    const before = keys(FIXTURE_DOCUMENT);
    const doc = structuredClone(FIXTURE_DOCUMENT);
    setWhere(doc, "patients", { path: "active", expr: "true" });
    const after = keys(doc);

    expect([0, 2, 3].map((i) => after.blockKeys[i] !== before.blockKeys[i])).toEqual([true, true, true]);
    expect(after.blockKeys[1]).toBe(before.blockKeys[1]);
  });

  it("an SQLView's own SQL and its edge ORDER are in its key; the query is untouched", () => {
    const before = keys(FIXTURE_DOCUMENT);
    const sql = (doc: ComposeDocument, patch: Partial<ComposeSqlView>): ComposeDocument => {
      const d = structuredClone(doc);
      Object.assign(view(d, "joined") as ComposeSqlView, patch);
      return d;
    };

    expect(keys(sql(FIXTURE_DOCUMENT, { sql: "SELECT 1 AS one" })).blockKeys[2]).not.toBe(before.blockKeys[2]);
    expect(keys(sql(FIXTURE_DOCUMENT, { dependsOn: [] })).blockKeys[2]).not.toBe(before.blockKeys[2]);
    for (const doc of [sql(FIXTURE_DOCUMENT, { sql: "SELECT 1 AS one" }), sql(FIXTURE_DOCUMENT, { dependsOn: [] })]) {
      expect(keys(doc).blockKeys[3]).not.toBe(before.blockKeys[3]); // summary sits on joined
      expect(keys(doc).queryKey).toBe(before.queryKey);
    }
  });

  it("a label or canonical rename changes the block and every block above it", () => {
    const before = keys(FIXTURE_DOCUMENT);
    const doc = structuredClone(FIXTURE_DOCUMENT);
    const patients = view(doc, "patients");
    const old = patients.resource;
    patients.label = "people";
    patients.resource = old.replace("patients", "people");
    (view(doc, "joined") as ComposeSqlView).dependsOn = ["people"];

    const after = keys(doc);
    expect([0, 1, 2, 3].map((i) => after.blockKeys[i] !== before.blockKeys[i])).toEqual([true, false, true, true]);
  });

  it("S-6 the source table: switching a view's table changes that block only (the FROM clause)", () => {
    const before = keys(FIXTURE_DOCUMENT);
    const tables = fixtureTables(FIXTURE_DOCUMENT);
    tables[FIXTURE_DOCUMENT.views[0].resource] = "__staged_reports";

    const after = keys(FIXTURE_DOCUMENT, tables);
    expect(after.blockKeys[0]).not.toBe(before.blockKeys[0]);
    expect(after.blockKeys[1]).toBe(before.blockKeys[1]); // observations reads the same table
    // Merkle: the blocks built on patients carry its key inside theirs.
    expect(after.blockKeys[2]).not.toBe(before.blockKeys[2]);
    expect(after.blockKeys[3]).not.toBe(before.blockKeys[3]);
  });

  it("S-7 the query text: editing the SQL body changes the query key and no block", () => {
    const before = keys(FIXTURE_DOCUMENT);
    const doc = structuredClone(FIXTURE_DOCUMENT);
    doc.sql = `${doc.sql}\nWHERE s.n > 0`;
    const after = keys(doc);

    expect(after.queryKey).not.toBe(before.queryKey);
    expect(after.blockKeys).toEqual(before.blockKeys);
  });

  it("S-8 query content type / a second content entry / a library-level field: the query key changes", () => {
    const library = composeToLibrary(FIXTURE_DOCUMENT);
    const deps = composeDependencies(FIXTURE_DOCUMENT);
    const tables = fixtureTables(FIXTURE_DOCUMENT);
    const base = computeKeys(library, deps, tables, NS);
    if (!base.ok) throw new Error(base.reason);

    const second = structuredClone(library);
    (second.content as unknown[]).push({ contentType: "application/sql", data: (library.content as Array<{ data: string }>)[0].data });
    const otherDialect = structuredClone(library);
    (otherDialect.content as Array<{ contentType: string }>)[0].contentType = "application/sql;charset=utf-8";
    const renamed = { ...library, name: "somethingElse" };

    for (const variant of [second, otherDialect, renamed]) {
      const r = computeKeys(variant, deps, tables, NS);
      if (!r.ok) throw new Error(r.reason);
      expect(r.queryKey).not.toBe(base.queryKey);
      expect(r.blockKeys).toEqual(base.blockKeys);
    }
  });

  it("the Library's outer id/url/name/title/status/type are in the QUERY key only (they are builder output)", () => {
    const library = composeToLibrary(FIXTURE_DOCUMENT);
    const deps = composeDependencies(FIXTURE_DOCUMENT);
    const tables = fixtureTables(FIXTURE_DOCUMENT);
    const a = computeKeys({ ...library, description: "changed" }, deps, tables, NS);
    const b = computeKeys(library, deps, tables, NS);
    if (!a.ok || !b.ok) throw new Error("uncacheable");
    expect(a.blockKeys).toEqual(b.blockKeys);
    expect(a.queryKey).not.toBe(b.queryKey);
  });
});

describe("S-18 key order / whitespace cannot cause a miss — nor a wrong hit", () => {
  it("reordering JSON keys inside a ViewDefinition leaves the key identical", () => {
    const library = composeToLibrary(FIXTURE_DOCUMENT);
    const deps = composeDependencies(FIXTURE_DOCUMENT);
    const reordered: Record<string, Record<string, unknown>> = {};
    for (const [canonical, dep] of Object.entries(deps)) {
      reordered[canonical] = Object.fromEntries(Object.entries(dep).reverse()) as Record<string, unknown>;
    }
    const a = computeKeys(library, deps, fixtureTables(FIXTURE_DOCUMENT), NS);
    const b = computeKeys(library, reordered, fixtureTables(FIXTURE_DOCUMENT), NS);
    if (!a.ok || !b.ok) throw new Error("uncacheable");
    expect(a).toEqual(b);
  });
});

describe("the namespace (S-11, S-12)", () => {
  it("a different wheel tag or engine generation changes EVERY key", () => {
    const library = composeToLibrary(FIXTURE_DOCUMENT);
    const deps = composeDependencies(FIXTURE_DOCUMENT);
    const tables = fixtureTables(FIXTURE_DOCUMENT);
    const one = computeKeys(library, deps, tables, namespaceFor("hash‖0.0.28", 1));
    const otherWheel = computeKeys(library, deps, tables, namespaceFor("otherhash‖0.0.28", 1));
    const otherEngine = computeKeys(library, deps, tables, namespaceFor("hash‖0.0.28", 2));
    if (!one.ok || !otherWheel.ok || !otherEngine.ok) throw new Error("uncacheable");

    expect(otherWheel.blockKeys.some((k, i) => k === one.blockKeys[i])).toBe(false);
    expect(otherEngine.blockKeys.some((k, i) => k === one.blockKeys[i])).toBe(false);
    expect(otherWheel.queryKey).not.toBe(one.queryKey);
    expect(otherEngine.queryKey).not.toBe(one.queryKey);
  });

  it("bind() to a new namespace empties the block cache and the engine map", () => {
    const cache = new ComposeCache();
    cache.bind("a");
    cache.putBlock("k", []);
    cache.putQuery({ key: "q", sql: "SELECT 1", lint: [] });
    cache.engineSet("patients", { blockKey: "k", compositionId: "P", dropSql: 'DROP VIEW IF EXISTS "patients"', createSql: "CREATE A" });
    expect(cache.size).toBe(2);
    expect(cache.engineGet("patients", "k")).toBeDefined();

    cache.bind("a");
    expect(cache.getBlock("k")).toBeDefined();
    cache.bind("b");
    expect(cache.getBlock("k")).toBeUndefined();
    expect(cache.getQuery("q")).toBeUndefined();
    expect(cache.engineGet("patients", "k")).toBeUndefined();
  });
});

describe("the cache declines before it guesses (S-15, S-16, INV-11)", () => {
  const library = (doc: ComposeDocument) => composeToLibrary(doc);
  const declined = (doc: ComposeDocument, tables = fixtureTables(doc)) => computeKeys(library(doc), composeDependencies(doc), tables, NS);

  it("S-15 parameters appear", () => {
    const lib = library(FIXTURE_DOCUMENT) as Record<string, unknown>;
    lib.parameter = [{ name: "n", type: "integer", use: "in" }];
    expect(computeKeys(lib, composeDependencies(FIXTURE_DOCUMENT), fixtureTables(FIXTURE_DOCUMENT), NS)).toEqual({
      ok: false,
      reason: "the Library declares parameters",
    });
  });

  it("S-16 a cycle", () => {
    const doc = structuredClone(FIXTURE_DOCUMENT);
    (view(doc, "patients") as unknown as ComposeSqlView).kind = "sqlView";
    Object.assign(view(doc, "patients"), { sql: "SELECT * FROM summary", dependsOn: ["summary"] });
    expect(declined(doc)).toEqual({ ok: false, reason: "dependency walk revisited https://example.org/ViewDefinition/patients" });
  });

  it("S-16 a dependency that is not there (a dangling dependsOn, or a missing source mapping)", () => {
    const doc = structuredClone(FIXTURE_DOCUMENT);
    (view(doc, "joined") as ComposeSqlView).dependsOn.push("nowhere");
    expect(declined(doc)).toEqual({ ok: false, reason: "no dependency supplied for nowhere" });

    const tables = fixtureTables(FIXTURE_DOCUMENT);
    delete tables[FIXTURE_DOCUMENT.views[1].resource];
    expect(declined(FIXTURE_DOCUMENT, tables)).toEqual({ ok: false, reason: "no source table mapped for https://example.org/ViewDefinition/observations" });
  });

  it("duplicate top-level labels (a cross-entry rule no single block key can see)", () => {
    const doc = structuredClone(FIXTURE_DOCUMENT);
    doc.views.push({ ...structuredClone(doc.views[1]), resource: "https://example.org/ViewDefinition/observations2" });
    expect(declined(doc)).toEqual({ ok: false, reason: "two relatedArtifact entries share the label observations" });
  });

  it("a dependency shape TS does not recognise", () => {
    const deps = composeDependencies(FIXTURE_DOCUMENT);
    deps[FIXTURE_DOCUMENT.views[0].resource] = { resourceType: "Patient" } as unknown as Record<string, Record<string, unknown>>;
    expect(computeKeys(library(FIXTURE_DOCUMENT), deps, fixtureTables(FIXTURE_DOCUMENT), NS)).toEqual({
      ok: false,
      reason: "unrecognised dependency shape for https://example.org/ViewDefinition/patients",
    });
    expect(isViewDefinitionDict({ select: [], resource: "Patient" })).toBe(true);
    expect(isViewDefinitionDict({ select: [], resource: "Patient", resourceType: "Library" })).toBe(false);
  });

  it("a Library without relatedArtifact at all is cacheable with no blocks", () => {
    const r = computeKeys({ ...library(FIXTURE_DOCUMENT), relatedArtifact: [] }, composeDependencies(FIXTURE_DOCUMENT), fixtureTables(FIXTURE_DOCUMENT), NS);
    expect(r).toEqual({ ok: true, blockKeys: [], queryKey: expect.any(String) });
  });
});

describe("the store", () => {
  it("is bounded, LRU: eviction costs a regeneration and nothing else", () => {
    const cache = new ComposeCache(3);
    cache.bind("ns");
    const v = [{ label: "l", resource: "r", sql: "s", create_sql: "c", drop_sql: "d", columns_sql: "p" }];
    cache.putBlock("a", v);
    cache.putBlock("b", v);
    cache.putQuery({ key: "q", sql: "SELECT 1", lint: [] });
    expect(cache.getBlock("a")).toBeDefined(); // a is now most recent
    cache.putBlock("c", v); // evicts b, the least recent
    expect(cache.getBlock("b")).toBeUndefined();
    expect(cache.getBlock("a")).toBeDefined();
    expect(cache.getBlock("c")).toBeDefined();
    expect(cache.getQuery("q")).toBeDefined();
    expect(cache.size).toBe(3);
  });

  it("hands back copies: a caller cannot corrupt a stored entry", () => {
    const cache = new ComposeCache();
    cache.bind("ns");
    const v = [{ label: "l", resource: "r", sql: "s", create_sql: "c", drop_sql: "d", columns_sql: "p" }];
    cache.putBlock("a", v);
    v[0].sql = "mutated";
    const got = cache.getBlock("a")!;
    got.views[0].sql = "mutated again";
    expect(cache.getBlock("a")!.views[0].sql).toBe("s");
  });

  it("the engine map keeps one record per (label, block key); a CREATE keeps only same-statement records of that label", () => {
    const cache = new ComposeCache();
    cache.bind("ns");
    const rec = (blockKey: string, createSql: string, compositionId = "P") => ({ blockKey, compositionId, dropSql: "d", createSql });
    // Python repeats `patients` in three blocks; all hold the same statement.
    cache.engineSet("patients", rec("k0", "A"));
    cache.engineSet("patients", rec("k2", "A"));
    cache.engineSet("patients", rec("k3", "A"));
    expect([...cache.engineEntries()].map(([l, r]) => [l, r.blockKey])).toEqual([["patients", "k0"], ["patients", "k2"], ["patients", "k3"]]);
    expect(cache.engineGet("patients", "k2")).toBeDefined();
    expect(cache.engineGet("patients", "k9")).toBeUndefined();

    // Composition Q creates a DIFFERENT `patients`: every record saying the
    // engine holds "A" is now false and must go (S-9), whatever the block.
    cache.engineSet("patients", rec("kQ", "B", "Q"));
    expect([...cache.engineEntries()].map(([, r]) => [r.blockKey, r.createSql])).toEqual([["kQ", "B"]]);

    // An identical statement under another block key keeps the others.
    cache.engineSet("patients", rec("k2", "B"));
    expect([...cache.engineEntries()]).toHaveLength(2);
    cache.engineDelete("patients");
    expect([...cache.engineEntries()]).toEqual([]);
  });

  it("holds one query per query key — another composition's query never evicts this one's", () => {
    const cache = new ComposeCache();
    cache.bind("ns");
    cache.putQuery({ key: "q1", sql: "SELECT 1", lint: [] });
    expect(cache.getQuery("q2")).toBeUndefined();
    cache.putQuery({ key: "q2", sql: "SELECT 2", lint: [] });
    expect(cache.getQuery("q1")?.sql).toBe("SELECT 1");
    expect(cache.getQuery("q2")?.sql).toBe("SELECT 2");
    // A key is either a block's or a query's, never both.
    expect(cache.getBlock("q1")).toBeUndefined();
  });
});
