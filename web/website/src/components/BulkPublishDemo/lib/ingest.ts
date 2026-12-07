/**
 * Bulk Publish ingest: manifest walking, body classification, and batched
 * inserts into the shared `resources` table.
 *
 * Two rules this module exists to enforce:
 *
 *  1. A body is classified by its CONTENT. A publisher's NDJSON file lives at
 *     an arbitrary path — including one containing `$bulk-publish`, e.g.
 *     `/$bulk-publish-output/<token>.ndjson` — so a URL can never tell us
 *     whether a body is a manifest. Only `{ "output": [...] }` does.
 *  2. Rows are inserted in batches. A 13-part feed is ~150k resources, and one
 *     awaited INSERT per resource is 150k round trips to the DuckDB worker.
 *
 * Each URL is fetched exactly once: the text used for classification is the
 * text that is ingested.
 */

/** One row of the FHIR4DS `resources` table. */
export interface ResourceRow {
  id: string | null;
  resourceType: string;
  /** The raw NDJSON line, verbatim. DuckDB casts it into the JSON column. */
  resource: string;
  patientRef: string | null;
  publisher: string;
}

/** Insert target, in column order, for {@link ResourceRow}. */
export const RESOURCES_INSERT_COLUMNS =
  "id, resourceType, resource, patient_ref, publisher";

/** Rows per INSERT statement. 150k rows → ~600 statements at this size. */
export const DEFAULT_INSERT_BATCH_SIZE = 250;

/** Guards against a manifest that points at itself (or a very deep feed). */
export const MAX_MANIFEST_DEPTH = 8;

/** The Bulk Data / SMART Scheduling Links manifest shape we care about. */
export interface BulkPublishManifest {
  transactionTime?: string;
  request?: string;
  output: Array<{ type?: string; url?: string }>;
}

/** What a fetched body turned out to be. */
export type IngestBody =
  | { kind: "manifest"; manifest: BulkPublishManifest }
  | { kind: "data"; lines: string[] };

/** Per-publisher progress events; the UI streams these as ingest proceeds. */
export type IngestProgress =
  | { phase: "start"; publisher: string }
  | { phase: "resource"; publisher: string; resourceType: string; count: number }
  | { phase: "publisher_done"; publisher: string }
  | { phase: "all_done"; totalTimeMs: number };

/** Thrown for a body that cannot be a manifest or NDJSON (e.g. an HTML page). */
export class IngestBodyError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "IngestBodyError";
  }
}

/**
 * Classify a fetched body by content.
 *
 * - a JSON object carrying an `output` array is a manifest;
 * - anything else — NDJSON, a JSON document that is not a manifest, malformed
 *   JSON — is data. Unparseable lines are skipped by the row reader, so a
 *   stray non-JSON line never aborts an otherwise valid feed;
 * - an HTML document is an error: it means the URL is wrong, and silently
 *   ingesting zero rows would hide that.
 */
export function classifyIngestBody(text: string, source?: string): IngestBody {
  const head = text.trimStart();
  if (head.startsWith("<")) {
    throw new IngestBodyError(
      `Expected a Bulk Publish manifest or NDJSON but got an HTML document${source ? ` from ${source}` : ""}. Check the endpoint URL.`,
    );
  }

  if (head.startsWith("{")) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch {
      // Not JSON as a whole: an NDJSON feed's first line also starts with `{`,
      // so fall through to data.
      parsed = undefined;
    }
    if (
      parsed !== null &&
      typeof parsed === "object" &&
      !Array.isArray(parsed) &&
      Array.isArray((parsed as { output?: unknown }).output)
    ) {
      return { kind: "manifest", manifest: parsed as BulkPublishManifest };
    }
  }

  return { kind: "data", lines: splitLines(text) };
}

function splitLines(text: string): string[] {
  return text.split("\n").filter((line) => line.trim().length > 0);
}

/**
 * Resolve a possibly-relative URL against the document that referenced it.
 * Manifests served from a same-origin path (the bundled synthetic dataset) use
 * relative output URLs.
 */
export function resolveUrl(url: string, baseUrl: string, origin?: string): string {
  if (/^https?:\/\//.test(url)) return url;
  const base = /^https?:\/\//.test(baseUrl)
    ? baseUrl
    : origin || (typeof window !== "undefined" ? window.location.origin : "http://localhost");
  return new URL(url, base).href;
}

/**
 * Derive a publisher identity from a URL.
 *
 * For the bundled synthetic aggregator: extracts from the path segment
 *   /publishers/allina/$bulk-publish  → "allina"
 *
 * For real-world endpoints (CVS, Epic, …) that don't follow this convention:
 * falls back to the hostname
 *   https://www.cvs.com/.../$bulk-publish  → "cvs"
 *
 * Returns null for a same-origin relative path with no `/publishers/` segment,
 * which is what an aggregator manifest looks like.
 */
export function publisherFromUrl(url: string): string | null {
  const pattern = /\/publishers\/([^/]+)\//;
  const m = url.match(pattern);
  if (m) return m[1];

  try {
    const u = new URL(url);
    const hostname = u.hostname.replace(/^www\./, "");

    // S3 bucket URLs: bucket-name.s3.*.amazonaws.com → use bucket name
    if (hostname.includes(".s3.") || hostname.includes(".s3-")) {
      const bucket = hostname.split(".")[0];
      return bucket.split("-").pop() ?? bucket;
    }

    // GitHub raw URLs: extract username from path
    if (hostname === "raw.githubusercontent.com") {
      const pathParts = u.pathname.split("/").filter(Boolean);
      if (pathParts.length >= 1) return pathParts[0];
    }

    // Simple hostnames: use second-to-last segment ("cvs.com" → "cvs")
    const parts = hostname.split(".");
    if (parts.length >= 2) return parts[parts.length - 2];
    return hostname;
  } catch {
    return null;
  }
}

/** Best-effort patient_ref extraction matching the FHIR4DS resources schema. */
export function extractPatientRef(resource: any): string | null {
  const { resourceType, id } = resource;
  if (resourceType === "Patient") return id ?? null;
  for (const path of ["subject", "patient", "beneficiary"]) {
    const refObj = resource[path];
    if (refObj && typeof refObj === "object") {
      const reference = refObj.reference;
      if (typeof reference === "string") {
        if (reference.startsWith("Patient/")) return reference.slice("Patient/".length);
        return reference.split("/").pop() ?? null;
      }
    }
  }
  return null;
}

/** A prepared statement handle, as far as the batcher is concerned. */
export interface InsertStatement {
  query(...params: unknown[]): Promise<unknown>;
  close?(): Promise<void>;
}

/** The slice of a DuckDB connection the batcher needs. */
export interface InsertConnection {
  prepare(sql: string): Promise<InsertStatement>;
}

export interface ResourceInsertBatcher {
  /** Queue one row. Flushes automatically when the batch is full. */
  add(row: ResourceRow): Promise<void>;
  /** Insert whatever is still queued. Call once, at the end of an ingest. */
  flush(): Promise<void>;
  /** Close the prepared statements. Call once, after the final flush. */
  close(): Promise<void>;
  /** Rows queued so far, including any still pending. */
  readonly rowCount: number;
  /** INSERT statements executed so far. */
  readonly statementCount: number;
  /** Rows per statement this batcher was created with. */
  readonly batchSize: number;
}

/** `INSERT INTO resources (...) VALUES (?, ?, ?, ?, ?), (?, ...), ...` */
export function buildInsertSql(rowCount: number): string {
  if (rowCount < 1) throw new Error("buildInsertSql needs at least one row");
  const tuple = "(?, ?, ?, ?, ?)";
  return `INSERT INTO resources (${RESOURCES_INSERT_COLUMNS}) VALUES ${new Array(rowCount)
    .fill(tuple)
    .join(", ")}`;
}

function rowParams(row: ResourceRow): unknown[] {
  return [row.id, row.resourceType, row.resource, row.patientRef, row.publisher];
}

/**
 * Create a batcher that inserts `batchSize` rows per statement.
 *
 * 150k rows at 250/statement is 600 awaited round trips instead of 150k, and
 * the wall time becomes proportional to the data rather than to the row count
 * times a round-trip latency.
 *
 * DuckDB-WASM binds parameters through a prepared statement (`connection.query`
 * takes SQL only, `statement.query(...params)` binds), so each batch size gets
 * one prepared INSERT that is reused — full batches share one, and the final
 * partial batch prepares its own.
 */
export function createResourceInsertBatcher(
  conn: InsertConnection,
  batchSize: number = DEFAULT_INSERT_BATCH_SIZE,
): ResourceInsertBatcher {
  if (!Number.isInteger(batchSize) || batchSize < 1) {
    throw new Error(`batchSize must be a positive integer (got ${batchSize})`);
  }

  let pending: ResourceRow[] = [];
  let rowCount = 0;
  let statementCount = 0;
  const prepared = new Map<number, InsertStatement>();

  async function statementFor(rows: number): Promise<InsertStatement> {
    let statement = prepared.get(rows);
    if (!statement) {
      statement = await conn.prepare(buildInsertSql(rows));
      prepared.set(rows, statement);
    }
    return statement;
  }

  async function flush(): Promise<void> {
    if (pending.length === 0) return;
    const batch = pending;
    pending = [];
    const statement = await statementFor(batch.length);
    const params: unknown[] = [];
    for (const row of batch) params.push(...rowParams(row));
    await statement.query(...params);
    statementCount += 1;
  }

  return {
    async add(row: ResourceRow): Promise<void> {
      pending.push(row);
      rowCount += 1;
      if (pending.length >= batchSize) await flush();
    },
    flush,
    async close(): Promise<void> {
      const statements = [...prepared.values()];
      prepared.clear();
      for (const statement of statements) await statement.close?.();
    },
    get rowCount() {
      return rowCount;
    },
    get statementCount() {
      return statementCount;
    },
    get batchSize() {
      return batchSize;
    },
  };
}

export interface IngestUrlContext {
  /** Fetch a URL as text. Must be called once per URL. */
  fetchText: (url: string) => Promise<string>;
  batcher: ResourceInsertBatcher;
  onProgress?: (progress: IngestProgress) => void;
  /** URL → publisher id override; defaults to {@link publisherFromUrl}. */
  publisherForUrl?: (url: string) => string | null;
  /** Base for relative output URLs; defaults to the page origin. */
  origin?: string;
  maxManifestDepth?: number;
}

export interface UrlIngestStats {
  /** Rows inserted for this URL's subtree. */
  rows: number;
  /** Manifests walked in this URL's subtree (1 for a bare data file). */
  manifests: number;
}

/**
 * Ingest one Bulk Publish URL — a manifest or a data file — and, for a
 * manifest, everything it points at.
 *
 * The body is fetched once and classified by content, so a manifest entry
 * whose URL happens to contain `$bulk-publish` is still read as data when it
 * is data.
 */
export async function ingestBulkPublishUrl(
  url: string,
  ctx: IngestUrlContext,
  depth = 0,
  inheritedPublisher: string | null = null,
): Promise<UrlIngestStats> {
  const maxDepth = ctx.maxManifestDepth ?? MAX_MANIFEST_DEPTH;
  if (depth > maxDepth) {
    throw new Error(
      `Bulk Publish manifests nested more than ${maxDepth} levels deep at ${url} — the feed looks self-referential.`,
    );
  }

  const publisherFor = ctx.publisherForUrl ?? publisherFromUrl;
  const text = await ctx.fetchText(url);
  const body = classifyIngestBody(text, url);

  if (body.kind === "manifest") {
    const publisher = publisherFor(url);
    if (publisher) ctx.onProgress?.({ phase: "start", publisher });

    let rows = 0;
    let manifests = 0;
    for (const entry of body.manifest.output) {
      if (!entry || typeof entry.url !== "string" || entry.url.length === 0) {
        console.warn(`[DuckDB] Skipping manifest entry without a url in ${url}`);
        continue;
      }
      const childUrl = resolveUrl(entry.url, url, ctx.origin);
      const stats = await ingestBulkPublishUrl(
        childUrl,
        ctx,
        depth + 1,
        publisher ?? inheritedPublisher,
      );
      rows += stats.rows;
      manifests += stats.manifests;
    }

    if (publisher) ctx.onProgress?.({ phase: "publisher_done", publisher });
    return { rows, manifests: manifests + 1 };
  }

  // A data file. Trust the publisher of the manifest that points here; fall
  // back to the data URL itself so a CDN-hosted file still lands somewhere
  // sensible.
  const publisher = inheritedPublisher ?? publisherFor(url);
  if (!publisher) {
    console.warn(`[DuckDB] Skipping NDJSON entry outside any publisher: ${url}`);
    return { rows: 0, manifests: 0 };
  }

  const typeCounts: Record<string, number> = {};
  let rows = 0;
  for (const line of body.lines) {
    let parsed: any;
    try {
      parsed = JSON.parse(line);
    } catch {
      continue;
    }
    if (!parsed || !parsed.resourceType) continue;
    await ctx.batcher.add({
      id: parsed.id ?? null,
      resourceType: parsed.resourceType,
      resource: line,
      patientRef: extractPatientRef(parsed),
      publisher,
    });
    typeCounts[parsed.resourceType] = (typeCounts[parsed.resourceType] ?? 0) + 1;
    rows += 1;
  }

  for (const [resourceType, count] of Object.entries(typeCounts)) {
    ctx.onProgress?.({ phase: "resource", publisher, resourceType, count });
  }
  console.log(
    `[DuckDB] Ingested ${publisher}: ${rows} rows from ${url}` +
      (Object.keys(typeCounts).length ? ` (${Object.entries(typeCounts).map(([t, n]) => `${t}=${n}`).join(", ")})` : ""),
  );

  return { rows, manifests: 0 };
}
