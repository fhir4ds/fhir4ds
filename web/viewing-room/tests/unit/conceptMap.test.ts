/**
 * The OMOP concept map as the app resolves it (owner, 2026-12-05).
 *
 * The map used to be a 27 MB Parquet file the browser downloaded; it is now the terminology server's
 * translation of the codes the LOADED data carries. These tests pin the parts a browser journey cannot see
 * cheaply: the collection rule, the batching, the cache key (and what invalidates it), and the failure
 * paths. The transport is injected, so nothing here needs a network.
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  ATHENA_CONCEPT_MAP,
  ATHENA_TARGET_SYSTEM,
  CONCEPT_MAP_TABLE,
  ConceptTranslationError,
  NO_MATCHING_CONCEPT,
  OMOP_CODE_PATHS,
  TRANSLATION_BATCH_SIZE,
  collectConceptCodes,
  conceptCodeSetHash,
  conceptTranslationCacheKey,
  conceptTranslationInputProblem,
  conceptTranslationMemoKey,
  conceptTranslationStatements,
  datasetIdentityOf,
  readsConceptMap,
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
const read = (rel: string) => readFileSync(rel, "utf8");

const SOURCE: ComposeConceptSource = {
  endpoint: "https://fhir4ds-terminology-demo-server.hf.space",
  release: "2026.11.16.1",
  operation: "ConceptMap/$translate",
  concept_map: ATHENA_CONCEPT_MAP,
  target_system: ATHENA_TARGET_SYSTEM,
  table: CONCEPT_MAP_TABLE,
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
        return {
          response: { status: "400", outcome: { issue: [{ diagnostics: `no correspondence for ${code.code}` }] } },
          resource: { resourceType: "OperationOutcome", issue: [] },
        };
      }
      return {
        response: { status: "200" },
        resource: {
          resourceType: "Parameters",
          parameter: [
            { name: "result", valueBoolean: true },
            { name: "match", part: [{ name: "concept", valueCoding: { system: ATHENA_TARGET_SYSTEM, code: concept } }] },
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
    expect(resolved.report).toEqual({ codes: 500, translated: 1, unmatched: 499, requests: 1, cached: false, table: CONCEPT_MAP_TABLE });
  });

  it("counts an unmapped code as concept id 0 (once, in the report) and keeps it in the table", async () => {
    const codes: ConceptCode[] = [
      { system: "http://snomed.info/sct", code: "mapped" },
      { system: "http://terminology.hl7.org/CodeSystem/v3-ActCode", code: "AMB" },
    ];
    const { impl } = fakeFetch({ mapped: "4216316" });
    const resolved = await resolveConceptTranslations(SOURCE, codes, "dataset", { fetchImpl: impl, caches: null });
    // The answer keeps the INPUT's order (the app's input is `collectConceptCodes`, which sorts), so a
    // translation can be paired with the code it came from.
    expect(resolved.translations).toEqual([
      { system: "http://snomed.info/sct", code: "mapped", conceptId: "4216316" },
      { system: "http://terminology.hl7.org/CodeSystem/v3-ActCode", code: "AMB", conceptId: NO_MATCHING_CONCEPT },
    ]);
    // The line the app shows: the translated count, the total, and how many could not be mapped.
    expect(translationLine({ ...resolved.report, codes: 79, translated: 71, unmatched: 8 })).toBe(
      "Translated 71 of 79 codes; 8 could not be mapped",
    );
    expect(translationLine({ codes: 1, translated: 1, unmatched: 0, requests: 1, cached: false, table: CONCEPT_MAP_TABLE })).toBe(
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
    expect(reused.translations).toEqual([{ system: "http://snomed.info/sct", code: "170935008", conceptId: "4062333" }]);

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

describe("the statements and the node", () => {
  it("materialises the owner's shape: source_system, source_code, concept_id", () => {
    const statements = conceptTranslationStatements({ table: CONCEPT_MAP_TABLE }, [
      { system: "http://snomed.info/sct", code: "170935008", conceptId: "4062333" },
      { system: "http://terminology.hl7.org/CodeSystem/v3-ActCode", code: "O'Brien", conceptId: "0" },
    ]);
    expect(statements[0]).toBe(`DROP TABLE IF EXISTS "${CONCEPT_MAP_TABLE}"`);
    expect(statements[1]).toBe(`CREATE TABLE "${CONCEPT_MAP_TABLE}" (source_system VARCHAR, source_code VARCHAR, concept_id VARCHAR)`);
    expect(statements[2]).toContain("('http://snomed.info/sct', '170935008', '4062333')");
    // A quote in a code is escaped, never a broken statement.
    expect(statements[2]).toContain("('http://terminology.hl7.org/CodeSystem/v3-ActCode', 'O''Brien', '0')");
  });

  it("recognises a statement that reads the resolved table, and only that table", () => {
    expect(readsConceptMap(`SELECT * FROM "concept_map_translations"`)).toBe(true);
    // A node that reads the MAP node is not a reader of the table itself (it depends on that node).
    expect(readsConceptMap(`SELECT * FROM "athena_concept_map"`)).toBe(false);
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
 * REV-W-006: a run that declares `source` but carries no concept input built an EMPTY
 * `concept_map_translations` and reported "Translated 0 of 0 codes" - a 0-row answer from a missing input.
 * An EMPTY code set stays legal (the FHIR-vocabulary anchors still populate the table).
 */
describe("a run with no concept input refuses instead of materialising an empty map", () => {
  it("names the map and the target system when the input is missing", () => {
    const problem = conceptTranslationInputProblem(SOURCE, null);
    expect(problem).not.toBeNull();
    expect(problem).toContain(ATHENA_CONCEPT_MAP);
    expect(problem).toContain(ATHENA_TARGET_SYSTEM);
    expect(problem).toContain(CONCEPT_MAP_TABLE);
    expect(conceptTranslationInputProblem(SOURCE, undefined)).toBe(problem);
  });

  it("allows an empty code set (a real answer, the anchors still populate the table)", () => {
    expect(conceptTranslationInputProblem(SOURCE, { codes: [] })).toBeNull();
    expect(conceptTranslationInputProblem(SOURCE, { codes: [{ system: "http://loinc.org", code: "8480-6" }] })).toBeNull();
  });

  it("says nothing about a document that declares no map", () => {
    expect(conceptTranslationInputProblem(null, null)).toBeNull();
  });

  it("is what the Cleanroom's worker calls before it resolves anything", () => {
    const cleanroom = read(path.join(APP, "..", "cql-cleanroom", "src", "workers", "cleanroom.worker.ts"));
    expect(cleanroom).toContain("conceptTranslationInputProblem(doc.source, concepts)");
    expect(cleanroom).toMatch(/if \(problem\) throw new ConceptTranslationError/);
  });
});
