/**
 * Remote NDJSON datasets for an example workspace (2026-12-04, owner).
 *
 * "we want it to work like the viewing room and get the data from the hf repo. is that what it
 * does? we can't bundle the data in the wasm because it will be on our site."
 *
 * So an example DECLARES its data instead of carrying it: `resources/extras/compose.json` lists the
 * NDJSON files, and this module fetches and parses them at load time. Nothing is bundled and there
 * is NO fallback to bundled data — a file that cannot be read fails the load, naming its URL.
 *
 * All-or-nothing: every file is fetched and parsed before ANY of it is handed to the app, so a load
 * that fails half way leaves the previous workspace exactly as it was rather than a partial dataset.
 *
 * The union is de-duplicated by `(resourceType, id)` — the three OMOP files carry the SAME patients —
 * and a duplicate whose content DIFFERS is an error, not a silent pick: the files disagreeing about a
 * resource is something a person has to know.
 *
 * READ ONCE PER DATASET IDENTITY (owner, 2026-12-04: "im getting 0 rows from any of the omop views/queries.
 * it is also very slow to execute each one" — measured: the three files were fetched TWICE on every boot).
 * A dataset is identified by the files it declares (`datasetIdentity`): the FIRST call for an identity
 * fetches, a call made while that fetch is in flight JOINS it (one request per file, one parse), and a
 * later call for the same identity on the same page session is answered from the parsed union. Nothing is
 * persisted across page loads — a reload is a new session and re-reads the data it declares.
 */

/** One file, while it is being read (for the load's progress line). */
export interface RemoteNdjsonProgress {
  /** Files finished (parsed), 0-based count. */
  done: number;
  /** Files declared by the example. */
  total: number;
  /** The file that just finished (or, on failure, the one that failed). */
  url: string;
}

export interface RemoteNdjsonOptions {
  /** Called as each file finishes; a thrown error here is the caller's, not the dataset's. */
  onProgress?: (progress: RemoteNdjsonProgress) => void;
  /** Test seam: `fetch` by default. */
  fetchImpl?: typeof fetch;
}

export class RemoteDatasetError extends Error {
  constructor(
    message: string,
    /** The file the failure belongs to (named in the message too). */
    readonly url: string,
  ) {
    super(message);
    this.name = "RemoteDatasetError";
  }
}

/** The example's declaration: absolute NDJSON URLs, at least one. `null` when the example declares none. */
export function readRemoteData(value: unknown, at: string): string[] | null {
  if (value === undefined || value === null) return null;
  if (!Array.isArray(value) || value.length === 0) {
    throw new Error(`${at}: "remoteData" must be a non-empty list of NDJSON URLs`);
  }
  const urls: string[] = [];
  for (const [i, url] of value.entries()) {
    if (typeof url !== "string" || !/^https?:\/\/\S+$/.test(url)) {
      throw new Error(`${at}: "remoteData"[${i}] must be an absolute http(s) URL`);
    }
    if (!urls.includes(url)) urls.push(url);
  }
  return urls;
}

/** `text` → resources; an invalid line names its file and line number. */
export function parseNdjson(text: string, url: string): Array<Record<string, unknown>> {
  const resources: Array<Record<string, unknown>> = [];
  const lines = text.split(/\r?\n/);
  for (const [index, line] of lines.entries()) {
    if (line.trim() === "") continue;
    let parsed: unknown;
    try {
      parsed = JSON.parse(line);
    } catch (e) {
      throw new RemoteDatasetError(`${url} line ${index + 1}: not valid JSON (${(e as Error).message})`, url);
    }
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new RemoteDatasetError(`${url} line ${index + 1}: not a JSON object`, url);
    }
    const resource = parsed as Record<string, unknown>;
    if (typeof resource.resourceType !== "string" || resource.resourceType === "") {
      throw new RemoteDatasetError(`${url} line ${index + 1}: no resourceType`, url);
    }
    resources.push(resource);
  }
  return resources;
}

/**
 * Fetch every file and return ONE resource list: parsed, de-duplicated by `(resourceType, id)`, in the
 * order the example declared the files. REJECTS (nothing returned, nothing swapped) when a file cannot
 * be read, when a line is not a resource, or when two files disagree about one resource.
 *
 * ONE READ PER DATASET IDENTITY: an identical call made while a read is in flight joins it, and a repeat
 * call after it finished is answered from the parsed union — no second download, no second parse, and no
 * progress replay. Only a FAILED read is forgotten (a retry must be able to read again).
 */
export async function fetchNdjsonResources(
  urls: readonly string[],
  options: RemoteNdjsonOptions = {},
): Promise<Array<Record<string, unknown>>> {
  const total = urls.length;
  if (total === 0) throw new Error("fetchNdjsonResources: no URLs to read");
  const identity = datasetIdentity(urls);
  const alreadyRead = remoteDatasetReads.get(identity);
  if (alreadyRead) return alreadyRead;
  const running = remoteDatasetReadsInFlight.get(identity);
  if (running) return running;
  const read = readDataset(urls, options)
    .then((resources) => {
      remoteDatasetReads.set(identity, resources);
      return resources;
    })
    .finally(() => {
      remoteDatasetReadsInFlight.delete(identity);
    });
  remoteDatasetReadsInFlight.set(identity, read);
  return read;
}

/**
 * The identity of a declared dataset: the files it names, in the order it names them. Two examples that
 * declare the same files are the same dataset; a different list (a file added, removed or replaced) is a
 * different one and is read on its own.
 */
export function datasetIdentity(urls: readonly string[]): string {
  return JSON.stringify([...urls]);
}

/** Parsed unions by dataset identity, and the reads still in flight (one entry each). */
const remoteDatasetReads = new Map<string, Array<Record<string, unknown>>>();
const remoteDatasetReadsInFlight = new Map<string, Promise<Array<Record<string, unknown>>>>();

/** Forget every read: a test seam, so one test's bodies cannot answer another's. */
export function resetRemoteDatasetCache(): void {
  remoteDatasetReads.clear();
  remoteDatasetReadsInFlight.clear();
}

/** The read itself: every file, parsed, de-duplicated. Only ever runs once per identity. */
async function readDataset(
  urls: readonly string[],
  options: RemoteNdjsonOptions,
): Promise<Array<Record<string, unknown>>> {
  const fetchImpl = options.fetchImpl ?? fetch;
  const total = urls.length;
  let done = 0;
  /**
   * Once ONE file has failed the load is over, and the files still in flight must stop reporting progress.
   * Without this a big file finishing after a small one failed overwrote the failure line with "read 2 of 3
   * data files (…)" — which is what the user then saw, forever: the truth (a named failure) was on screen
   * for a fifth of a second.
   */
  let failed = false;

  const read = async (url: string): Promise<Array<Record<string, unknown>>> => {
    let response: Response;
    try {
      response = await fetchImpl(url, { headers: { Accept: "application/x-ndjson, application/json" } });
    } catch (e) {
      failed = true;
      // A network failure has no status: the URL is the whole story.
      throw new RemoteDatasetError(`the data file ${url} could not be read (${(e as Error).message})`, url);
    }
    if (!response.ok) {
      failed = true;
      throw new RemoteDatasetError(`the data file ${url} could not be read (HTTP ${response.status})`, url);
    }
    const text = await response.text();
    // Parsed BEFORE progress is reported: a body with a bad line must fail this file, not count as read.
    const resources = parseNdjson(text, url);
    if (failed) {
      // Another file already failed; this one is not an answer, and must not overwrite the reason.
      throw new RemoteDatasetError(`the data file ${url} finished while the load was already failing`, url);
    }
    done += 1;
    options.onProgress?.({ done, total, url });
    return resources;
  };

  let bodies: Array<Array<Record<string, unknown>>>;
  try {
    bodies = await Promise.all(urls.map(read));
  } catch (error) {
    failed = true;
    throw error;
  }

  const byKey = new Map<string, { resource: Record<string, unknown>; url: string; json: string }>();
  for (const [i, resources] of bodies.entries()) {
    const url = urls[i];
    for (const resource of resources) {
      const id = typeof resource.id === "string" ? resource.id : "";
      const key = `${String(resource.resourceType)}/${id}`;
      const json = id ? JSON.stringify(resource) : "";
      const seen = byKey.get(key);
      if (!seen) {
        byKey.set(key, { resource, url, json });
        continue;
      }
      if (seen.json !== json) {
        throw new RemoteDatasetError(
          `the data files disagree about ${key}: ${seen.url} and ${url} carry different content for it`,
          url,
        );
      }
      // Identical copy: the union holds it once (the OMOP files repeat the same patients).
    }
  }
  return [...byKey.values()].map((entry) => entry.resource);
}
