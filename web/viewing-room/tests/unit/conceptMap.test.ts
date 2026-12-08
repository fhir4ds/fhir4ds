/**
 * The OMOP concept map as the app resolves it (owner, 2026-12-05).
 *
 * The map used to be a 27 MB Parquet file the browser downloaded; it is now the terminology server's
 * translation of the codes the LOADED data carries. These tests pin the parts a browser journey cannot see
 * cheaply: the collection rule, the batching, the cache key (and what invalidates it), and the failure
 * paths. The transport is injected, so nothing here needs a network.
 */
import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  ATHENA_CONCEPT_MAP,
  ATHENA_TARGET_SYSTEM,
  CONCEPT_MAP_RESOURCE_ID,
  ConceptTranslationError,
  NO_MATCHING_CONCEPT,
  OMOP_CODE_PATHS,
  TRANSLATION_BATCH_SIZE,
  collectConceptCodes,
  conceptCodeSetHash,
  conceptMapResource,
  conceptMapRow,
  conceptTranslationCacheKey,
  conceptTranslationMemoKey,
  datasetIdentityOf,
  resolveConceptTranslations,
  translationBatches,
  translationLine,
  withoutConceptMapResources,
  type CacheLike,
  type CacheStorageLike,
  type ComposeConceptSource,
  type ConceptCode,
} from "../../../shared/compose/conceptMap";

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const REPO = path.resolve(APP, "..", "..");
const read = (rel: string) => readFileSync(rel, "utf8");

const SOURCE: ComposeConceptSource = {
  endpoint: "https://fhir4ds-terminology-demo-server.hf.space",
  release: "2026.11.16.1",
  operation: "ConceptMap/$translate",
  concept_map: ATHENA_CONCEPT_MAP,
  target_system: ATHENA_TARGET_SYSTEM,
  vocabularies: { SNOMED: "http://snomed.info/sct" },
  used_by: ["athena_concept_map"],
};

/** A `$translate` answer for one batch: `code` `4216316`, everything else "no correspondence". */
function translateAnswer(codes: readonly ConceptCode[], mapped: Record<string, string>) {
  return {
    resourceType: "Bundle",
    type: "batch-response",
    entry: codes.map((code) => {
      const concept = mapped[code.code];
      if (concept === undefined) {
        // The pinned server's ordinary "no correspondence" answer (measured 2026-12-06): 200 + `result: false`.
        return {
          response: { status: "200" },
          resource: {
            resourceType: "Parameters",
            parameter: [
              { name: "result", valueBoolean: false },
              { name: "message", valueString: "0 matches found" },
            ],
          },
        };
      }
      return {
        response: { status: "200" },
        resource: {
          resourceType: "Parameters",
          parameter: [
            { name: "result", valueBoolean: true },
            {
              name: "match",
              part: [
                { name: "equivalence", valueCode: "equivalent" },
                { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: concept } },
              ],
            },
          ],
        },
      };
    }),
  };
}

/** A fetch double that records every request and answers with `translateAnswer`. */
function fakeFetch(mapped: Record<string, string>, status = 200) {
  const calls: Array<{ url: string; body: Record<string, unknown> }> = [];
  const impl = (async (url: string, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body ?? "{}")) as { entry?: Array<{ resource: { parameter: Array<{ name: string; valueUri?: string; valueCode?: string }> } }> };
    calls.push({ url, body: body as unknown as Record<string, unknown> });
    const codes = (body.entry ?? []).map((entry) => {
      const system = entry.resource.parameter.find((p) => p.name === "system")?.valueUri ?? "";
      const code = entry.resource.parameter.find((p) => p.name === "code")?.valueCode ?? "";
      return { system, code };
    });
    if (status !== 200) {
      return new Response(JSON.stringify({ detail: `Origin 'http://localhost:5194' is not allowed to call this demo API.` }), {
        status,
        headers: { "content-type": "application/json" },
      });
    }
    return new Response(JSON.stringify(translateAnswer(codes, mapped)), {
      status: 200,
      headers: { "content-type": "application/fhir+json" },
    });
  }) as unknown as typeof fetch;
  return { impl, calls };
}

/** A Cache API double: a Map of stored JSON. */
function fakeCaches() {
  const store = new Map<string, string>();
  const cache: CacheLike = {
    async match(request: string) {
      const hit = store.get(request);
      return hit === undefined ? undefined : new Response(hit, { headers: { "content-type": "application/json" } });
    },
    async put(request: string, response: Response) {
      store.set(request, await response.text());
    },
    async delete(request: string) {
      return store.delete(request);
    },
  };
  const storage: CacheStorageLike = { async open() { return cache; } };
  return { storage, store };
}

describe("collecting the codes the data carries", () => {
  it("finds every coding object, de-duplicates by (system, code), and ignores what has no code", () => {
    const resources = [
      {
        resourceType: "Condition",
        id: "c1",
        code: { coding: [{ system: "http://snomed.info/sct", code: "170935008" }, { system: "http://snomed.info/sct", code: "170935008" }] },
        category: [{ coding: [{ system: "http://terminology.hl7.org/CodeSystem/condition-category", code: "encounter-diagnosis" }] }],
        meta: { tag: [{ system: "https://example.org/tags", code: "reviewed" }] },
      },
      // no code anywhere; a code with no system; a system with no code — none of these contribute
      { resourceType: "Patient", id: "p1", gender: "female" },
      { resourceType: "Observation", id: "o1", code: { coding: [{ code: "orphan-code" }] }, extension: [{ valueCoding: { system: "http://loinc.org" } }] },
      // a nested coding, three levels down, still counts
      { resourceType: "Observation", id: "o2", component: [{ code: { coding: [{ system: "http://loinc.org", code: "8480-6" }] } }] },
    ];
    // No code paths: this is the generic walk alone (the app passes the document's own `code_paths`).
    expect(collectConceptCodes(resources, [])).toEqual([
      { system: "http://loinc.org", code: "8480-6" },
      { system: "http://snomed.info/sct", code: "170935008" },
      { system: "http://terminology.hl7.org/CodeSystem/condition-category", code: "encounter-diagnosis" },
      { system: "https://example.org/tags", code: "reviewed" },
    ]);
  });

  it("adds the declared system-less code fields: Patient.gender is read as administrative-gender", () => {
    const resources = [
      { resourceType: "Patient", id: "p1", gender: "female" },
      { resourceType: "Patient", id: "p2", gender: "male" },
      { resourceType: "Patient", id: "p3", gender: "female" },
      { resourceType: "Encounter", id: "e1", gender: "not-a-patient" },
    ];
    expect(collectConceptCodes(resources, OMOP_CODE_PATHS)).toEqual([
      { system: "http://hl7.org/fhir/administrative-gender", code: "female" },
      { system: "http://hl7.org/fhir/administrative-gender", code: "male" },
    ]);
    // …and nothing when the document declares no code paths (a map that reads coding objects alone).
    expect(collectConceptCodes(resources, [])).toEqual([]);
  });

  it("drops ConceptMap resources from the staged dataset: the map is the server's, never the data's", () => {
    const resources = [
      { resourceType: "Patient", id: "p1" },
      { resourceType: "ConceptMap", id: "supplement", group: [{ source: "http://x", element: [] }] },
    ];
    expect(withoutConceptMapResources(resources).map((r) => (r as { resourceType: string }).resourceType)).toEqual(["Patient"]);
  });

  it("gives the same list, and the same identity, for the same data however it is ordered", () => {
    const a = [{ resourceType: "Patient", id: "b" }, { resourceType: "Patient", id: "a" }];
    const b = [{ resourceType: "Patient", id: "a" }, { resourceType: "Patient", id: "b" }];
    expect(datasetIdentityOf(a)).toBe(datasetIdentityOf(b));
    expect(datasetIdentityOf(a)).not.toBe(datasetIdentityOf([{ resourceType: "Patient", id: "c" }]));
    const codes = collectConceptCodes([{ resourceType: "Condition", code: { coding: [{ system: "s", code: "1" }, { system: "s", code: "2" }] } }]);
    expect(conceptCodeSetHash(codes)).toBe(conceptCodeSetHash([...codes].reverse()));
    expect(conceptCodeSetHash(codes)).not.toBe(conceptCodeSetHash([{ system: "s", code: "3" }]));
  });
});

describe("batching and translating", () => {
  it("batches at 500 codes per request, and issues ONE request for a set that fits", async () => {
    const many: ConceptCode[] = Array.from({ length: 1201 }, (_, i) => ({ system: "http://snomed.info/sct", code: String(i) }));
    expect(TRANSLATION_BATCH_SIZE).toBe(500);
    expect(translationBatches(many).map((batch) => batch.length)).toEqual([500, 500, 201]);

    const { impl, calls } = fakeFetch({ "0": "4216316" });
    const resolved = await resolveConceptTranslations(SOURCE, many.slice(0, 500), "dataset", { fetchImpl: impl, caches: null });
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`${SOURCE.endpoint}/fhir`);
    expect(resolved.report).toEqual({ codes: 500, translated: 1, unmatched: 499, requests: 1, cached: false });
  });

  it("counts an unmapped code as concept id 0 (once, in the report) and keeps it OUT of the map", async () => {
    const codes: ConceptCode[] = [
      { system: "http://snomed.info/sct", code: "mapped" },
      { system: "http://terminology.hl7.org/CodeSystem/v3-ActCode", code: "AMB" },
    ];
    const { impl } = fakeFetch({ mapped: "4216316" });
    const resolved = await resolveConceptTranslations(SOURCE, codes, "dataset", { fetchImpl: impl, caches: null });
    // The answer keeps the INPUT's order (the app's input is `collectConceptCodes`, which sorts), so a
    // translation can be paired with the code it came from.
    expect(resolved.translations).toEqual([
      { system: "http://snomed.info/sct", code: "mapped", conceptId: "4216316", equivalence: "equivalent" },
      { system: "http://terminology.hl7.org/CodeSystem/v3-ActCode", code: "AMB", conceptId: NO_MATCHING_CONCEPT, equivalence: "unmatched" },
    ]);
    // The line the app shows: the translated count, the total, and how many could not be mapped.
    expect(translationLine({ ...resolved.report, codes: 79, translated: 71, unmatched: 8 })).toBe(
      "Translated 71 of 79 codes; 8 could not be mapped",
    );
    expect(translationLine({ codes: 1, translated: 1, unmatched: 0, requests: 1, cached: false })).toBe(
      "Translated 1 of 1 code; 0 could not be mapped",
    );
  });

  it("throws a TYPED failure naming the operation and the endpoint when the server refuses the batch", async () => {
    const { impl } = fakeFetch({}, 403);
    let error: ConceptTranslationError | null = null;
    try {
      await resolveConceptTranslations(SOURCE, [{ system: "s", code: "1" }], "dataset", { fetchImpl: impl, caches: null });
    } catch (err) {
      error = err as ConceptTranslationError;
    }
    expect(error).toBeInstanceOf(ConceptTranslationError);
    expect(error!.status).toBe(403);
    expect(error!.endpoint).toBe(SOURCE.endpoint);
    expect(error!.message).toContain("ConceptMap/$translate");
    expect(error!.message).toContain(SOURCE.endpoint);
    // The server's own reason is carried through, not swallowed: it is the fastest route to the cause.
    expect(error!.message).toContain("is not allowed");
  });

  it("refuses an answer it cannot pair with its questions: a short or long bundle is a failure, not a 0-fill", async () => {
    const impl = (async () => new Response(JSON.stringify({ entry: [] }), { status: 200 })) as unknown as typeof fetch;
    await expect(resolveConceptTranslations(SOURCE, [{ system: "s", code: "1" }, { system: "s", code: "2" }], "dataset", { fetchImpl: impl, caches: null })).rejects.toThrow(
      /cannot be paired with its questions/,
    );
  });

  it("never treats a network failure as 'nothing mapped'", async () => {
    const impl = (async () => {
      throw new TypeError("Failed to fetch");
    }) as unknown as typeof fetch;
    await expect(resolveConceptTranslations(SOURCE, [{ system: "s", code: "1" }], "dataset", { fetchImpl: impl, caches: null })).rejects.toThrow(
      /could not be reached/,
    );
  });
});

describe("the cache: one resolution per dataset, and nothing stale", () => {
  it("re-resolves when the dataset changes, and issues ZERO requests for the same one", async () => {
    const codes: ConceptCode[] = [{ system: "http://snomed.info/sct", code: "170935008" }];
    const { storage } = fakeCaches();
    const first = fakeFetch({ "170935008": "4062333" });
    await resolveConceptTranslations(SOURCE, codes, "dataset-1", { fetchImpl: first.impl, caches: storage });
    expect(first.calls).toHaveLength(1);

    // Same dataset, same codes: answered from the cache, no request at all.
    const second = fakeFetch({ "170935008": "4062333" });
    const reused = await resolveConceptTranslations(SOURCE, codes, "dataset-1", { fetchImpl: second.impl, caches: storage });
    expect(second.calls).toHaveLength(0);
    expect(reused.report.cached).toBe(true);
    expect(reused.report.requests).toBe(0);
    expect(reused.translations).toEqual([
      { system: "http://snomed.info/sct", code: "170935008", conceptId: "4062333", equivalence: "equivalent" },
    ]);

    // A code the data has never had is resolved on THAT load: its own code set, its own key.
    const grown = [...codes, { system: "http://loinc.org", code: "8480-6" }];
    const third = fakeFetch({ "170935008": "4062333", "8480-6": "3016169" });
    const fresh = await resolveConceptTranslations(SOURCE, grown, "dataset-2", { fetchImpl: third.impl, caches: storage });
    expect(third.calls).toHaveLength(1);
    expect(fresh.translations.map((t) => t.conceptId)).toEqual(["4062333", "3016169"]);
  });

  it("a new server release, endpoint or map is a different key", () => {
    const codes: ConceptCode[] = [{ system: "s", code: "1" }];
    const base = conceptTranslationCacheKey(SOURCE, "dataset", conceptCodeSetHash(codes));
    expect(conceptTranslationCacheKey({ ...SOURCE, release: "2026.12.01.1" }, "dataset", conceptCodeSetHash(codes))).not.toBe(base);
    expect(conceptTranslationCacheKey({ ...SOURCE, endpoint: "https://other.example" }, "dataset", conceptCodeSetHash(codes))).not.toBe(base);
    expect(conceptTranslationCacheKey({ ...SOURCE, concept_map: "urn:x" }, "dataset", conceptCodeSetHash(codes))).not.toBe(base);
    expect(conceptTranslationCacheKey(SOURCE, "dataset-2", conceptCodeSetHash(codes))).not.toBe(base);
    expect(conceptTranslationCacheKey(SOURCE, "dataset", conceptCodeSetHash([{ system: "s", code: "2" }]))).not.toBe(base);
    // …and it names the operation.
    expect(base).toContain("ConceptMap/$translate");
  });

  it("a damaged cache entry is dropped and the codes translated again", async () => {
    const codes: ConceptCode[] = [{ system: "s", code: "1" }];
    const { storage, store } = fakeCaches();
    const key = conceptTranslationCacheKey(SOURCE, "dataset", conceptCodeSetHash(codes));
    store.set(key, JSON.stringify([["wrong", "shape"]]));
    const { impl, calls } = fakeFetch({ "1": "42" });
    const resolved = await resolveConceptTranslations(SOURCE, codes, "dataset", { fetchImpl: impl, caches: storage });
    expect(calls).toHaveLength(1);
    expect(resolved.translations[0].conceptId).toBe("42");
  });
});

/**
 * The map is DATA now (owner, 2026-12-07): ONE FHIR `ConceptMap` (`athena-crosswalk`) built from the resolved
 * translations, inserted into `resources` beside the loaded resources — no session table, no second copy.
 */
describe("the ConceptMap resource the translations become", () => {
  const translations = [
    { system: "http://snomed.info/sct", code: "44054006", conceptId: "201826", equivalence: "equivalent" },
    { system: "http://snomed.info/sct", code: "170935008", conceptId: "4062333", equivalence: "wider" },
    { system: "http://loinc.org", code: "8480-6", conceptId: "3004249", equivalence: "equivalent" },
    // The server ANSWERED "no correspondence": counted, and never a target in the map.
    { system: "http://hl7.org/fhir/administrative-gender", code: "female", conceptId: NO_MATCHING_CONCEPT, equivalence: "unmatched" },
  ];

  it("is one plain ConceptMap resource: the contract's id, status, the server release and the endpoint", () => {
    const resource = conceptMapResource(SOURCE, translations);
    expect(resource).toMatchObject({
      resourceType: "ConceptMap",
      id: "athena-crosswalk",
      status: "active",
      version: "2026.11.16.1",
      meta: { source: "https://fhir4ds-terminology-demo-server.hf.space" },
    });
    // No invented profile: this is a plain resource, not a claim about a structure it cannot check.
    expect((resource.meta as Record<string, unknown>).profile).toBeUndefined();
    expect(CONCEPT_MAP_RESOURCE_ID).toBe("athena-crosswalk");
  });

  it("groups per source system and carries the answered equivalence, with unmapped codes ABSENT", () => {
    const groups = conceptMapResource(SOURCE, translations).group as Array<Record<string, unknown>>;
    // One group per system, sorted; the gender system mapped nothing, so it contributes no group at all.
    expect(groups.map((g) => g.source)).toEqual(["http://loinc.org", "http://snomed.info/sct"]);
    for (const group of groups) expect(group.target).toBe(ATHENA_TARGET_SYSTEM);
    const snomed = groups.find((g) => g.source === "http://snomed.info/sct")!;
    // Elements are sorted by code, and the concept id and equivalence are the server's own answer.
    expect(snomed.element).toEqual([
      { code: "170935008", target: [{ code: "4062333", equivalence: "wider" }] },
      { code: "44054006", target: [{ code: "201826", equivalence: "equivalent" }] },
    ]);
    const loinc = groups.find((g) => g.source === "http://loinc.org")!;
    expect(loinc.element).toEqual([{ code: "8480-6", target: [{ code: "3004249", equivalence: "equivalent" }] }]);
    expect(JSON.stringify(groups)).not.toContain('"0"');
  });

  it("is byte-stable: the same codes in any order build the same resource", () => {
    const forward = JSON.stringify(conceptMapResource(SOURCE, translations));
    const reversed = JSON.stringify(conceptMapResource(SOURCE, [...translations].reverse()));
    expect(reversed).toBe(forward);
    // …and a system whose every code was unmapped contributes nothing rather than an empty group.
    const empty = conceptMapResource(SOURCE, [translations[3]]);
    expect(empty.group).toEqual([]);
  });

  it("stages as the row `resources` holds, with NO patient (vocabulary, not clinical data)", () => {
    const row = conceptMapRow(conceptMapResource(SOURCE, translations));
    expect(row.patient_ref).toBeNull();
    expect(row.resourceType).toBe("ConceptMap");
    expect(row.id).toBe("athena-crosswalk");
    expect(JSON.parse(row.resource)).toMatchObject({ resourceType: "ConceptMap", id: "athena-crosswalk" });
  });

  it("is inserted by both workers through the same staging the loaded data uses", () => {
    const viewingRoom = read(path.join(APP, "..", "viewing-room", "src", "workers", "viewing-room.worker.ts"));
    const cleanroom = read(path.join(APP, "..", "cql-cleanroom", "src", "workers", "cleanroom.worker.ts"));
    // The viewing room stages the map as one more resource of `__vd_src`…
    expect(viewingRoom).toContain("conceptMapResource(");
    expect(viewingRoom).toContain("srcStagingStatements(staged)");
    // …and the Cleanroom writes the same row into `resources`, with a NULL patient.
    expect(cleanroom).toContain("conceptMapRow(");
    expect(cleanroom).toContain("INSERT INTO resources (patient_ref, resourceType, id, resource) VALUES (NULL,");
  });
});

/**
 * The deletion: the session table this module used to materialise is GONE — no CREATE, no rows, no reuse
 * bookkeeping, no status copy naming it. A grep is the honest assertion for that (a unit test can only see
 * what it imports, and the point is that nothing anywhere names it).
 */
describe("the session table is deleted, not disabled", () => {
  /** Every source file of the shared compose modules and the two apps (no build output, no samples: the
   *  shipped example documents are another workstream's regenerated data). */
  function appSources(): string[] {
    const roots = [
      path.join(REPO, "web", "shared", "compose"),
      path.join(REPO, "web", "viewing-room", "src"),
      path.join(REPO, "web", "cql-cleanroom", "src"),
      path.join(REPO, "web", "compose-ui", "src"),
    ];
    const out: string[] = [];
    const walk = (dir: string) => {
      for (const entry of readdirSync(dir, { withFileTypes: true })) {
        const at = path.join(dir, entry.name);
        if (entry.isDirectory()) walk(at);
        else if (/\.(ts|tsx)$/.test(entry.name)) out.push(at);
      }
    };
    for (const root of roots) walk(root);
    return out;
  }

  it("no application source names concept_map_translations", () => {
    const named = appSources().filter((file) => read(file).includes("concept_map_translations"));
    expect(named).toEqual([]);
  });

  it("nothing creates, drops or inserts into a session table for the map", () => {
    const offenders = appSources().filter((file) => {
      const text = read(file);
      return /CREATE TABLE\s+"?concept_map/.test(text) || /DROP TABLE IF EXISTS\s+"?concept_map/.test(text);
    });
    expect(offenders).toEqual([]);
  });
});

/**
 * REV-W-001: the in-session memo decides "already materialised" BEFORE the Cache API is consulted, so it
 * must carry everything the cache key carries. Re-pointing a workspace's `source` mid-session (another
 * concept map or another target vocabulary) used to keep the old map's concept ids for the rest of the
 * session - stale rows, no request, no notice.
 */
describe("the in-session memo key", () => {
  const CODES: ConceptCode[] = [
    { system: "http://snomed.info/sct", code: "170935008" },
    { system: "http://loinc.org", code: "8480-6" },
  ];

  it("changes when the concept MAP or the TARGET SYSTEM changes, which the old key ignored", () => {
    const base = conceptTranslationMemoKey(SOURCE, "dataset-1", CODES);
    expect(conceptTranslationMemoKey({ ...SOURCE, concept_map: "https://example.org/ConceptMap/other" }, "dataset-1", CODES)).not.toBe(base);
    expect(conceptTranslationMemoKey({ ...SOURCE, target_system: "http://example.org/other-vocab" }, "dataset-1", CODES)).not.toBe(base);
  });

  it("changes with the endpoint, the release, the dataset identity and the code set", () => {
    const base = conceptTranslationMemoKey(SOURCE, "dataset-1", CODES);
    expect(conceptTranslationMemoKey({ ...SOURCE, endpoint: "https://other.example.org" }, "dataset-1", CODES)).not.toBe(base);
    expect(conceptTranslationMemoKey({ ...SOURCE, release: "2027.01.01" }, "dataset-1", CODES)).not.toBe(base);
    expect(conceptTranslationMemoKey(SOURCE, "dataset-2", CODES)).not.toBe(base);
    expect(conceptTranslationMemoKey(SOURCE, "dataset-1", [...CODES, { system: "http://loinc.org", code: "8867-4" }])).not.toBe(base);
    // …and is stable for the same answer, in either code order (the hash sorts inside).
    expect(conceptTranslationMemoKey(SOURCE, "dataset-1", [...CODES].reverse())).toBe(base);
  });

  it("carries the remote session where the app has one, and not otherwise", () => {
    const base = conceptTranslationMemoKey(SOURCE, "dataset-1", CODES);
    expect(conceptTranslationMemoKey(SOURCE, "dataset-1", CODES, null)).toBe(base);
    expect(conceptTranslationMemoKey(SOURCE, "dataset-1", CODES, "session-a")).not.toBe(base);
    expect(conceptTranslationMemoKey(SOURCE, "dataset-1", CODES, "session-b")).not.toBe(conceptTranslationMemoKey(SOURCE, "dataset-1", CODES, "session-a"));
  });

  it("is what both workers key the memo on (no worker builds its own)", () => {
    const viewingRoom = read(path.join(APP, "..", "viewing-room", "src", "workers", "viewing-room.worker.ts"));
    const cleanroom = read(path.join(APP, "..", "cql-cleanroom", "src", "workers", "cleanroom.worker.ts"));
    expect(viewingRoom).toContain("conceptTranslationMemoKey(");
    expect(cleanroom).toContain("conceptTranslationMemoKey(");
    // The old keys: endpoint|release|dataset|<codes> / a hand-built md5 of the same.
    expect(viewingRoom).not.toContain("${source.endpoint}|${source.release}");
    expect(cleanroom).not.toMatch(/\$\{input\.datasetKey\}\|\$\{input\.source\.endpoint\}/);
  });
});

/**
 * R4 4.10.15.1: `result` "can only be true if at least one returned match has an equivalence which is
 * not unmatched or disjoint", and "implementers have to check the match.equivalence for each match". A
 * match marked `unmatched`/`disjoint` is a NOTE that a mapping is excluded — never a concept id
 * (v0.0.28 QA-13-001). The pinned demo server expresses "no correspondence" two other ways (a 400 per
 * entry, and 200 with no match), which is why the defect shipped unnoticed.
 */
describe("a match the map marks unmatched or disjoint is concept id 0, and is counted", () => {
  /** One batch answer built from a per-code Parameters resource (as the server sends it). */
  function answerWith(codes: readonly ConceptCode[], parameters: (code: ConceptCode) => unknown[]) {
    return {
      resourceType: "Bundle",
      type: "batch-response",
      entry: codes.map((code) => ({
        response: { status: "200" },
        resource: { resourceType: "Parameters", parameter: parameters(code) },
      })),
    };
  }

  function fetchAnswering(body: unknown) {
    const impl = (async () =>
      new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/fhir+json" } })) as unknown as typeof fetch;
    return impl;
  }

  it("answers 0 for an unmatched/disjoint match, and reports it as unmapped", async () => {
    const codes: ConceptCode[] = [
      { system: "http://snomed.info/sct", code: "unmatched" },
      { system: "http://snomed.info/sct", code: "disjoint" },
    ];
    const body = answerWith(codes, (code) => [
      { name: "result", valueBoolean: code.code !== "unmatched" },
      {
        name: "match",
        part: [
          { name: "equivalence", valueCode: code.code },
          { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: "777777" } },
        ],
      },
    ]);
    const resolved = await resolveConceptTranslations(SOURCE, codes, "dataset", {
      fetchImpl: fetchAnswering(body),
      caches: null,
    });
    expect(resolved.translations.map((t) => t.conceptId)).toEqual([NO_MATCHING_CONCEPT, NO_MATCHING_CONCEPT]);
    expect(resolved.report).toMatchObject({ codes: 2, translated: 0, unmatched: 2 });
  });

  it("lets the real match win when an unmatched match comes FIRST (no first-match-wins)", async () => {
    const codes: ConceptCode[] = [{ system: "http://snomed.info/sct", code: "170935008" }];
    const body = answerWith(codes, () => [
      { name: "result", valueBoolean: true },
      {
        name: "match",
        part: [
          { name: "equivalence", valueCode: "unmatched" },
          { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: "111111" } },
        ],
      },
      {
        name: "match",
        part: [
          { name: "equivalence", valueCode: "equivalent" },
          { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: "222222" } },
        ],
      },
    ]);
    const resolved = await resolveConceptTranslations(SOURCE, codes, "dataset", {
      fetchImpl: fetchAnswering(body),
      caches: null,
    });
    expect(resolved.translations[0].conceptId).toBe("222222");
    expect(resolved.report).toMatchObject({ translated: 1, unmatched: 0 });
  });

  it("treats result:false as no correspondence even when a match rides along", async () => {
    const codes: ConceptCode[] = [{ system: "http://snomed.info/sct", code: "c" }];
    const body = answerWith(codes, () => [
      { name: "result", valueBoolean: false },
      {
        name: "match",
        part: [
          { name: "equivalence", valueCode: "equivalent" },
          { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: "333333" } },
        ],
      },
    ]);
    const resolved = await resolveConceptTranslations(SOURCE, codes, "dataset", {
      fetchImpl: fetchAnswering(body),
      caches: null,
    });
    expect(resolved.translations[0].conceptId).toBe(NO_MATCHING_CONCEPT);
  });

  it("keeps every genuine equivalence a mapping (the deny-list is unmatched/disjoint only)", async () => {
    // An allow-list would drop these: R4 defines all of them as mappings that QUALIFY a match.
    const equivalences = ["equivalent", "equal", "wider", "narrower", "subsumes", "subsumed-by", "relatedto", "specializes", "inexact"];
    const codes: ConceptCode[] = equivalences.map((e) => ({ system: "http://snomed.info/sct", code: e }));
    const body = answerWith(codes, (code) => [
      { name: "result", valueBoolean: true },
      {
        name: "match",
        part: [
          { name: "equivalence", valueCode: code.code },
          { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: "7" } },
        ],
      },
    ]);
    const resolved = await resolveConceptTranslations(SOURCE, codes, "dataset", {
      fetchImpl: fetchAnswering(body),
      caches: null,
    });
    expect(resolved.translations.map((t) => t.conceptId)).toEqual(equivalences.map(() => "7"));
    expect(resolved.report).toMatchObject({ translated: equivalences.length, unmatched: 0 });
  });

  it("still maps a match that carries no equivalence part at all", async () => {
    // `match.equivalence` is 1..1 in R4, but a server that omits it has still returned a concept; the
    // operation's own deny-list is what decides, so an absent code is not a refusal to map.
    const codes: ConceptCode[] = [{ system: "http://snomed.info/sct", code: "c" }];
    const body = answerWith(codes, () => [
      { name: "result", valueBoolean: true },
      { name: "match", part: [{ name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: "4062333" } }] },
    ]);
    const resolved = await resolveConceptTranslations(SOURCE, codes, "dataset", {
      fetchImpl: fetchAnswering(body),
      caches: null,
    });
    expect(resolved.translations[0].conceptId).toBe("4062333");
  });
});

/**
 * The request's own parameters: R4 spells the target system `targetsystem`, and the map's version (when
 * the declaration names one) rides the wire as `conceptMapVersion` (v0.0.28 QA-13-002 / QA-13-003).
 */
describe("what the batch tells the server", () => {
  function recordingFetch() {
    const calls: Array<{ entry: Array<{ resource: { parameter: Array<{ name: string; valueCode?: string; valueUri?: string; valueString?: string }> } }> }> = [];
    const impl = (async (_url: string, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as (typeof calls)[number];
      calls.push(body);
      const entry = (body.entry ?? []).map(() => ({
        response: { status: "200" },
        resource: {
          resourceType: "Parameters",
          parameter: [
            { name: "result", valueBoolean: true },
            { name: "match", part: [{ name: "equivalence", valueCode: "equivalent" }, { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: "4062333" } }] },
          ],
        },
      }));
      return new Response(JSON.stringify({ resourceType: "Bundle", type: "batch-response", entry }), {
        status: 200,
        headers: { "content-type": "application/fhir+json" },
      });
    }) as unknown as typeof fetch;
    return { impl, calls };
  }

  const CODES: ConceptCode[] = [{ system: "http://snomed.info/sct", code: "170935008" }];

  it("names the target system `targetsystem`, the operation's own spelling", async () => {
    const { impl, calls } = recordingFetch();
    await resolveConceptTranslations(SOURCE, CODES, "dataset", { fetchImpl: impl, caches: null });
    const names = calls[0].entry[0].resource.parameter.map((p) => p.name);
    expect(names).toContain("targetsystem");
    expect(names).not.toContain("targetSystem");
    expect(calls[0].entry[0].resource.parameter.find((p) => p.name === "targetsystem")?.valueUri).toBe(ATHENA_TARGET_SYSTEM);
  });

  it("sends the map's version when the declaration names one, and nothing when it does not", async () => {
    const plain = recordingFetch();
    await resolveConceptTranslations(SOURCE, CODES, "dataset", { fetchImpl: plain.impl, caches: null });
    expect(plain.calls[0].entry[0].resource.parameter.map((p) => p.name)).not.toContain("conceptMapVersion");

    const versioned = recordingFetch();
    await resolveConceptTranslations({ ...SOURCE, concept_map_version: "2026.11.16.1" }, CODES, "dataset", {
      fetchImpl: versioned.impl,
      caches: null,
    });
    const parameter = versioned.calls[0].entry[0].resource.parameter.find((p) => p.name === "conceptMapVersion");
    expect(parameter?.valueString).toBe("2026.11.16.1");
  });

  it("fails loudly when a version-pinned request is refused for EVERY entry", async () => {
    // What a server that cannot translate a versioned map does (measured on the terminology demo server
    // 2026-12-06: `conceptMapVersion` answers 400 per entry). Read as "nothing mapped", the whole
    // dataset would become concept id 0 with a count that looks like a bad map.
    const impl = (async () =>
      new Response(
        JSON.stringify({
          resourceType: "Bundle",
          type: "batch-response",
          entry: CODES.map(() => ({
            response: {
              status: "400",
              outcome: { issue: [{ diagnostics: "conceptMapVersion is not supported: the implicit ConceptMap is unversioned." }] },
            },
            resource: { resourceType: "OperationOutcome", issue: [] },
          })),
        }),
        { status: 200, headers: { "content-type": "application/fhir+json" } },
      )) as unknown as typeof fetch;
    await expect(
      resolveConceptTranslations({ ...SOURCE, concept_map_version: "2026.11.16.1" }, CODES, "dataset", {
        fetchImpl: impl,
        caches: null,
      }),
    ).rejects.toThrow(/refused every entry.*concept map version "2026\.11\.16\.1"/);
  });

  it("still reads a refused entry as concept id 0 when NO version was pinned", async () => {
    // The pinned server's OTHER shape for "no correspondence" (measured 2026-12-06): a per-entry 400 whose
    // OperationOutcome is labelled `processing`, for a source SYSTEM no vocabulary covers (e.g.
    // administrative-gender). A 400 it means as "your request is wrong" is labelled `invalid` and fails
    // the run — see the QA-17-001 block.
    const impl = (async () =>
      new Response(
        JSON.stringify({
          resourceType: "Bundle",
          type: "batch-response",
          entry: CODES.map(() => ({
            response: {
              status: "400",
              outcome: {
                resourceType: "OperationOutcome",
                issue: [
                  {
                    severity: "error",
                    code: "processing",
                    diagnostics: "Source system 'http://hl7.org/fhir/administrative-gender' has no Athena vocabulary correspondence.",
                  },
                ],
              },
            },
            resource: { resourceType: "OperationOutcome", issue: [] },
          })),
        }),
        { status: 200, headers: { "content-type": "application/fhir+json" } },
      )) as unknown as typeof fetch;
    const resolved = await resolveConceptTranslations(SOURCE, CODES, "dataset", { fetchImpl: impl, caches: null });
    expect(resolved.translations[0].conceptId).toBe(NO_MATCHING_CONCEPT);
    expect(resolved.report).toMatchObject({ translated: 0, unmatched: 1 });
  });

  it("carries the version in the cache key, so two versions of one map never share an answer", () => {
    const codes: ConceptCode[] = [{ system: "s", code: "1" }];
    const plain = conceptTranslationCacheKey(SOURCE, "dataset", conceptCodeSetHash(codes));
    const versioned = conceptTranslationCacheKey({ ...SOURCE, concept_map_version: "v1" }, "dataset", conceptCodeSetHash(codes));
    expect(versioned).not.toBe(plain);
    expect(versioned).toContain("mapversion=v1");
    // An unversioned declaration's entry keeps the key it already wrote.
    expect(plain).not.toContain("mapversion");
  });
});

/**
 * v0.0.28 QA-17-001: a per-entry FAILURE is not an answer.
 *
 * The pinned server expresses "no correspondence" three ways — `200` + `result: false`, a match marked
 * `unmatched`/`disjoint`, and a per-entry `400` whose OperationOutcome is labelled `processing` (a source
 * SYSTEM no vocabulary covers; measured 2026-12-06). Everything else a per-entry answer can be — a 5xx, a
 * 429, a refusal about the REQUEST (`400` + `invalid`), an unlabelled refusal, an entry missing from the
 * answer, a `2xx` that states nothing — says NOTHING about the code. Read as "no correspondence" it became
 * concept id 0 AND was CACHED, so one transient response persisted as an all-zero map on every reload with
 * zero requests.
 */
describe("a failed answer is never 'no correspondence' (v0.0.28 QA-17-001)", () => {
  const CODES: ConceptCode[] = [
    { system: "http://loinc.org", code: "8480-6" },
    { system: "http://hl7.org/fhir/administrative-gender", code: "female" },
  ];

  /** A batch-response double: `build` answers the codes of the REQUEST, in the request's own order. */
  function batchAnswering(build: (code: ConceptCode, index: number) => unknown) {
    const impl = (async (_url: string, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        entry?: Array<{ resource: { parameter: Array<{ name: string; valueUri?: string; valueCode?: string }> } }>;
      };
      const asked = (body.entry ?? []).map((entry) => ({
        system: entry.resource.parameter.find((p) => p.name === "system")?.valueUri ?? "",
        code: entry.resource.parameter.find((p) => p.name === "code")?.valueCode ?? "",
      }));
      return new Response(
        JSON.stringify({ resourceType: "Bundle", type: "batch-response", entry: asked.map((code, index) => build(code, index)) }),
        { status: 200, headers: { "content-type": "application/fhir+json" } },
      );
    }) as unknown as typeof fetch;
    return impl;
  }

  /** A `Parameters` answer for one entry (`200`), carrying exactly these parameters. */
  function parametersEntry(parameters: unknown[]) {
    return { response: { status: "200" }, resource: { resourceType: "Parameters", parameter: parameters } };
  }

  /** A mapped answer for `code`, attributed to this map by no `source` part at all. */
  function mapped(code: string) {
    return parametersEntry([
      { name: "result", valueBoolean: true },
      {
        name: "match",
        part: [
          { name: "equivalence", valueCode: "equivalent" },
          { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code } },
        ],
      },
    ]);
  }

  /** An entry the server failed, with the OperationOutcome it sends (a severity/code/diagnostics issue). */
  function refused(status: string, issue?: { code: string; diagnostics: string }) {
    return {
      response: { status, ...(issue === undefined ? {} : { outcome: { resourceType: "OperationOutcome", issue: [issue] } }) },
      resource: { resourceType: "OperationOutcome", issue: issue === undefined ? [] : [issue] },
    };
  }

  /** The typed failure a resolution raised, or null when it answered. */
  async function failureOf(
    fetchImpl: typeof fetch,
    options: { source?: ComposeConceptSource; codes?: readonly ConceptCode[]; caches?: CacheStorageLike | null } = {},
  ): Promise<ConceptTranslationError | null> {
    try {
      await resolveConceptTranslations(options.source ?? SOURCE, options.codes ?? CODES, "dataset", {
        fetchImpl,
        caches: options.caches ?? null,
      });
    } catch (err) {
      return err as ConceptTranslationError;
    }
    return null;
  }

  it("a 5xx for every entry fails the run, naming the endpoint, the operation, the status and the server's detail", async () => {
    const error = await failureOf(
      batchAnswering(() => refused("503", { code: "transient", diagnostics: "upstream unavailable" })),
    );
    expect(error).toBeInstanceOf(ConceptTranslationError);
    expect(error!.status).toBe(503);
    expect(error!.endpoint).toBe(SOURCE.endpoint);
    expect(error!.message).toContain("ConceptMap/$translate");
    expect(error!.message).toContain(SOURCE.endpoint);
    expect(error!.message).toContain("503");
    expect(error!.message).toContain("upstream unavailable");
    expect(error!.message).toContain("2 of 2 codes");
  });

  it("one failed entry among real answers fails the run instead of becoming 0 for that code", async () => {
    const error = await failureOf(
      batchAnswering((code) =>
        code.code === "8480-6" ? mapped("3004249") : refused("500", { code: "exception", diagnostics: "boom" }),
      ),
    );
    expect(error!.status).toBe(500);
    expect(error!.message).toContain("1 of 2 codes");
    expect(error!.message).toContain("http://hl7.org/fhir/administrative-gender female");
    expect(error!.message).toContain("boom");
  });

  it("a 429 is a failure too: a throttled batch says nothing about the codes", async () => {
    const error = await failureOf(
      batchAnswering(() => refused("429", { code: "throttled", diagnostics: "slow down" })),
    );
    expect(error!.status).toBe(429);
    expect(error!.message).toContain("slow down");
  });

  it("a 4xx that refuses the REQUEST is loud, not 'no correspondence'", async () => {
    const error = await failureOf(
      batchAnswering(() =>
        refused("400", {
          code: "invalid",
          diagnostics:
            "conceptMapVersion is not supported: the implicit ConceptMap 'urn:medterm4ds:crosswalk' is unversioned.",
        }),
      ),
    );
    expect(error!.status).toBe(400);
    expect(error!.message).toContain("invalid");
    expect(error!.message).toContain("conceptMapVersion is not supported");
  });

  it("an unlabelled refusal is a failure, not an answer", async () => {
    const error = await failureOf(batchAnswering(() => refused("400")));
    expect(error!.status).toBe(400);
    expect(error!.message).toContain("400");
  });

  it("reads the server's OWN no-correspondence refusal (400 + issue.code processing) as concept id 0", async () => {
    const resolved = await resolveConceptTranslations(SOURCE, CODES, "dataset", {
      fetchImpl: batchAnswering((code) =>
        code.code === "8480-6"
          ? mapped("3004249")
          : refused("400", {
              code: "processing",
              diagnostics:
                "Source system 'http://hl7.org/fhir/administrative-gender' has no Athena vocabulary correspondence.",
            }),
      ),
      caches: null,
    });
    expect(resolved.translations.map((t) => t.conceptId)).toEqual(["3004249", NO_MATCHING_CONCEPT]);
    expect(resolved.report).toMatchObject({ codes: 2, translated: 1, unmatched: 1 });
  });

  it("a 2xx that states nothing (no result, no match) is a failure", async () => {
    const error = await failureOf(batchAnswering(() => parametersEntry([])));
    expect(error!.status).toBe(200);
    expect(error!.message).toContain("neither a result nor a match");
  });

  it("an entry with no response part at all is a failure", async () => {
    const error = await failureOf(
      batchAnswering(() => ({ resource: { resourceType: "Parameters", parameter: [{ name: "result", valueBoolean: true }] } })),
    );
    expect(error).toBeInstanceOf(ConceptTranslationError);
    expect(error!.status).toBeNull();
    expect(error!.message).toContain("no per-entry status");
  });

  it("caches NOTHING after a failure, so the next load asks the server again", async () => {
    const { storage, store } = fakeCaches();
    const error = await failureOf(
      batchAnswering(() => refused("503", { code: "transient", diagnostics: "upstream unavailable" })),
      { caches: storage },
    );
    expect(error).toBeInstanceOf(ConceptTranslationError);
    // The defect: the all-zero map was written here and served on every later load with zero requests.
    expect(store.size).toBe(0);

    const retry = fakeFetch({ "8480-6": "3004249" });
    const resolved = await resolveConceptTranslations(SOURCE, CODES, "dataset", { fetchImpl: retry.impl, caches: storage });
    expect(retry.calls).toHaveLength(1);
    expect(resolved.report).toMatchObject({ requests: 1, cached: false });
    expect(resolved.translations[0].conceptId).toBe("3004249");
  });
});

/**
 * v0.0.28 QA-17-002: R4 defines `match.source` as "the canonical reference to the concept map from which
 * this mapping comes from" (0..1). A match the server attributes to ANOTHER map is not this map's concept
 * id. The field is not required, so an absent source is never a mismatch — and the pinned server puts the
 * match's SOURCE CODING under the same part name as a `valueCoding` (measured 2026-12-06), which names the
 * code that was asked about and cannot contradict a map.
 */
describe("a match attributed to another concept map is skipped (v0.0.28 QA-17-002)", () => {
  const CODES: ConceptCode[] = [{ system: "http://snomed.info/sct", code: "170935008" }];

  /** One `$translate` answer for the one code, carrying these `match` groups. */
  function answerWithMatches(matches: unknown[][]) {
    const impl = (async () =>
      new Response(
        JSON.stringify({
          resourceType: "Bundle",
          type: "batch-response",
          entry: CODES.map(() => ({
            response: { status: "200" },
            resource: {
              resourceType: "Parameters",
              parameter: [{ name: "result", valueBoolean: true }, ...matches.map((part) => ({ name: "match", part }))],
            },
          })),
        }),
        { status: 200, headers: { "content-type": "application/fhir+json" } },
      )) as unknown as typeof fetch;
    return impl;
  }

  function matchParts(concept: string, source?: Record<string, unknown>) {
    return [
      { name: "equivalence", valueCode: "equivalent" },
      { name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: concept } },
      ...(source === undefined ? [] : [{ name: "source", ...source }]),
    ];
  }

  async function resolveOne(matches: unknown[][]) {
    return resolveConceptTranslations(SOURCE, CODES, "dataset", { fetchImpl: answerWithMatches(matches), caches: null });
  }

  it("skips a match whose source is a DIFFERENT concept map", async () => {
    const resolved = await resolveOne([matchParts("3004249", { valueUri: "urn:some:other:conceptmap" })]);
    expect(resolved.translations[0].conceptId).toBe(NO_MATCHING_CONCEPT);
    expect(resolved.report).toMatchObject({ translated: 0, unmatched: 1 });
  });

  it("accepts a match whose source IS this map, with or without a version suffix", async () => {
    for (const source of [ATHENA_CONCEPT_MAP, `${ATHENA_CONCEPT_MAP}|2026.11.16.1`, `${ATHENA_CONCEPT_MAP}/`]) {
      const resolved = await resolveOne([matchParts("3004249", { valueUri: source })]);
      expect(resolved.translations[0].conceptId).toBe("3004249");
    }
  });

  it("accepts a match that carries no source at all (the field is 0..1)", async () => {
    const resolved = await resolveOne([matchParts("3004249")]);
    expect(resolved.translations[0].conceptId).toBe("3004249");
  });

  it("accepts the pinned server's source CODING, which names the code asked about, not a map", async () => {
    // Measured 2026-12-06: {name:"source", valueCoding:{system:"http://loinc.org", code:"8480-6"}}.
    const resolved = await resolveOne([
      matchParts("3004249", { valueCoding: { system: "http://loinc.org", code: "8480-6" } }),
    ]);
    expect(resolved.translations[0].conceptId).toBe("3004249");
  });

  it("lets a later match of THIS map win over a foreign one", async () => {
    const resolved = await resolveOne([
      matchParts("111111", { valueUri: "urn:some:other:conceptmap" }),
      matchParts("222222", { valueUri: ATHENA_CONCEPT_MAP }),
    ]);
    expect(resolved.translations[0].conceptId).toBe("222222");
  });
});
