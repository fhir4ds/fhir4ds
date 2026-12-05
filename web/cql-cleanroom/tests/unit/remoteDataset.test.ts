/**
 * Remote NDJSON datasets (`src/lib/remoteDataset.ts`) — the OMOP example's data source.
 *
 * The example declares its data instead of carrying it (owner, 2026-12-04: the data cannot ship in the
 * bundle fhir4ds.com serves), so this module is what stands between a failed/partial fetch and a workspace
 * full of half a dataset. These tests use TWO TINY NDJSON BODIES through a mocked `fetch`, so the load path
 * is covered whether or not the network (or the Hugging Face dataset) is reachable.
 */

import { beforeEach, describe, expect, it } from "vitest";
import {
  RemoteDatasetError,
  datasetIdentity,
  fetchNdjsonResources,
  parseNdjson,
  readRemoteData,
  resetRemoteDatasetCache,
} from "../../src/lib/remoteDataset";

const PATIENTS = [
  '{"resourceType":"Patient","id":"p1","gender":"female"}',
  '{"resourceType":"Patient","id":"p2","gender":"male"}',
].join("\n");
const ENCOUNTERS = [
  '{"resourceType":"Encounter","id":"e1","subject":{"reference":"Patient/p1"}}',
  '{"resourceType":"Patient","id":"p1","gender":"female"}', // the OMOP files repeat the patients
].join("\n");

const URL_A = "https://example.test/patient-resources.ndjson";
const URL_B = "https://example.test/encounter-resources.ndjson";

/** A `fetch` that answers from a URL → body map (missing = 404), counting calls. */
function mockedFetch(bodies: Record<string, string>): { fetchImpl: typeof fetch; calls: string[] } {
  const calls: string[] = [];
  const fetchImpl = (async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    const body = bodies[url];
    if (body === undefined) return new Response("not found", { status: 404 });
    return new Response(body, { status: 200 });
  }) as typeof fetch;
  return { fetchImpl, calls };
}

describe("fetchNdjsonResources", () => {
  // The read cache is per PAGE SESSION (that is the point); each test is a new session.
  beforeEach(() => resetRemoteDatasetCache());

  it("reads every declared file and returns ONE list, in the declared order", async () => {
    const { fetchImpl, calls } = mockedFetch({ [URL_A]: PATIENTS, [URL_B]: ENCOUNTERS });
    const progress: string[] = [];
    const resources = await fetchNdjsonResources([URL_A, URL_B], {
      fetchImpl,
      onProgress: ({ done, total, url }) => progress.push(`${done}/${total} ${url}`),
    });
    expect(calls).toEqual([URL_A, URL_B]);
    expect(resources.map((r) => `${r.resourceType}/${r.id}`)).toEqual(["Patient/p1", "Patient/p2", "Encounter/e1"]);
    // The repeated Patient is ONE resource, not two: the union is de-duplicated by (resourceType, id).
    expect(progress).toHaveLength(2);
  });

  it("changes nothing when ONE file cannot be read — the error names the URL", async () => {
    const { fetchImpl } = mockedFetch({ [URL_A]: PATIENTS }); // URL_B 404s
    await expect(fetchNdjsonResources([URL_A, URL_B], { fetchImpl })).rejects.toThrow(
      new RegExp(`${URL_B} could not be read \\(HTTP 404\\)`),
    );
  });

  it("names the URL and the line of a body that is not NDJSON of resources", async () => {
    const { fetchImpl } = mockedFetch({ [URL_A]: '{"resourceType":"Patient","id":"p1"}\nnot json\n', [URL_B]: ENCOUNTERS });
    await expect(fetchNdjsonResources([URL_A, URL_B], { fetchImpl })).rejects.toBeInstanceOf(RemoteDatasetError);
    await expect(fetchNdjsonResources([URL_A, URL_B], { fetchImpl })).rejects.toThrow(/line 2: not valid JSON/);
    const noType = mockedFetch({ [URL_A]: '{"id":"x"}', [URL_B]: ENCOUNTERS });
    await expect(fetchNdjsonResources([URL_A, URL_B], { fetchImpl: noType.fetchImpl })).rejects.toThrow(
      /line 1: no resourceType/,
    );
  });

  it("refuses two files that DISAGREE about one resource, naming both", async () => {
    const conflicting = [
      '{"resourceType":"Patient","id":"p1","gender":"male"}', // p1 is female in URL_A
      '{"resourceType":"Patient","id":"p2","gender":"male"}',
    ].join("\n");
    const { fetchImpl } = mockedFetch({ [URL_A]: PATIENTS, [URL_B]: conflicting });
    await expect(fetchNdjsonResources([URL_A, URL_B], { fetchImpl })).rejects.toThrow(
      /disagree about Patient\/p1/,
    );
  });

  it("reports NO progress for a file that finishes after another one failed", async () => {
    // The real bug this pins: a 10 MB file finishing after a small one failed overwrote the failure line
    // with "read 2 of 3 data files (…)", so the user saw a stuck loading line instead of the reason.
    let release: (() => void) | undefined;
    const slow = new Promise<void>((resolve) => {
      release = () => resolve();
    });
    const fetchImpl = (async (input: RequestInfo | URL) => {
      if (String(input) === URL_A) {
        await slow;
        return new Response(PATIENTS, { status: 200 });
      }
      return new Response("nope", { status: 500 });
    }) as typeof fetch;
    const progress: string[] = [];
    const load = fetchNdjsonResources([URL_A, URL_B], { fetchImpl, onProgress: (p) => progress.push(p.url) });
    await expect(load).rejects.toThrow(/HTTP 500/);
    release?.();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(progress).toEqual([]);
  });

  it("treats a network failure as a named failure, not an empty dataset", async () => {
    const fetchImpl = (async () => {
      throw new TypeError("Failed to fetch");
    }) as unknown as typeof fetch;
    await expect(fetchNdjsonResources([URL_A], { fetchImpl })).rejects.toThrow(
      new RegExp(`${URL_A} could not be read \\(Failed to fetch\\)`),
    );
  });
});

/**
 * ONE READ PER DATASET IDENTITY (owner, 2026-12-04: the three files were fetched twice on every boot — two
 * full loads of a 10 MB dataset, which is also what made the example slow).
 */
describe("fetchNdjsonResources — one read per dataset identity", () => {
  beforeEach(() => resetRemoteDatasetCache());

  it("joins a read already in flight instead of starting a second one", async () => {
    const { fetchImpl, calls } = mockedFetch({ [URL_A]: PATIENTS, [URL_B]: ENCOUNTERS });
    // The boot this pins: React StrictMode mounts the app twice, so two calls are made at the same instant.
    const [first, second] = await Promise.all([
      fetchNdjsonResources([URL_A, URL_B], { fetchImpl }),
      fetchNdjsonResources([URL_A, URL_B], { fetchImpl }),
    ]);
    expect(calls).toEqual([URL_A, URL_B]);
    expect(second).toBe(first);
  });

  it("answers a later call for the same files from the parsed union, with no request", async () => {
    const { fetchImpl, calls } = mockedFetch({ [URL_A]: PATIENTS, [URL_B]: ENCOUNTERS });
    const first = await fetchNdjsonResources([URL_A, URL_B], { fetchImpl });
    const again = await fetchNdjsonResources([URL_A, URL_B], { fetchImpl });
    expect(calls).toEqual([URL_A, URL_B]);
    expect(again).toBe(first);
  });

  it("reads again for a DIFFERENT dataset: one file more is another dataset", async () => {
    const URL_C = "https://example.test/medication-resources.ndjson";
    const { fetchImpl, calls } = mockedFetch({ [URL_A]: PATIENTS, [URL_B]: ENCOUNTERS, [URL_C]: PATIENTS });
    await fetchNdjsonResources([URL_A, URL_B], { fetchImpl });
    await fetchNdjsonResources([URL_A, URL_B, URL_C], { fetchImpl });
    expect(calls).toEqual([URL_A, URL_B, URL_A, URL_B, URL_C]);
    expect(datasetIdentity([URL_A, URL_B])).not.toBe(datasetIdentity([URL_A, URL_B, URL_C]));
  });

  it("forgets a FAILED read, so a retry is a real retry", async () => {
    const broken = mockedFetch({ [URL_A]: PATIENTS }); // URL_B 404s
    await expect(fetchNdjsonResources([URL_A, URL_B], { fetchImpl: broken.fetchImpl })).rejects.toThrow(/HTTP 404/);
    const working = mockedFetch({ [URL_A]: PATIENTS, [URL_B]: ENCOUNTERS });
    const resources = await fetchNdjsonResources([URL_A, URL_B], { fetchImpl: working.fetchImpl });
    expect(resources).toHaveLength(3);
    expect(working.calls).toEqual([URL_A, URL_B]);
  });
});

describe("parseNdjson", () => {
  it("ignores blank lines and a trailing newline, and keeps every resource", () => {
    expect(parseNdjson(`${PATIENTS}\n\n`, URL_A)).toHaveLength(2);
  });

  it("refuses a line that is a JSON array or a scalar", () => {
    expect(() => parseNdjson("[1,2]", URL_A)).toThrow(/not a JSON object/);
    expect(() => parseNdjson('"hi"', URL_A)).toThrow(/not a JSON object/);
  });
});

describe("readRemoteData", () => {
  it("reads the example's declaration: absolute http(s) URLs, de-duplicated", () => {
    expect(readRemoteData([URL_A, URL_B, URL_A], "compose.json")).toEqual([URL_A, URL_B]);
  });

  it("is null when the example declares no remote data (it carries its own)", () => {
    expect(readRemoteData(undefined, "compose.json")).toBeNull();
  });

  it("refuses a relative URL, an empty list and a non-list", () => {
    expect(() => readRemoteData(["resources.ndjson"], "compose.json")).toThrow(/absolute http\(s\) URL/);
    expect(() => readRemoteData([], "compose.json")).toThrow(/non-empty list/);
    expect(() => readRemoteData({ urls: [URL_A] }, "compose.json")).toThrow(/non-empty list/);
  });
});
