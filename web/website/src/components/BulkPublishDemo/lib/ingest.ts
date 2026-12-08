/**
 * Bulk Publish ingest: manifest walking, body classification, and batched
 * inserts into the shared `resources` table.
 *
 * Three rules this module exists to enforce:
 *
 *  1. A body is classified by its CONTENT. A publisher's NDJSON file lives at
 *     an arbitrary path — including one containing `$bulk-publish`, e.g.
 *     `/$bulk-publish-output/<token>.ndjson` — so a URL can never tell us
 *     whether a body is a manifest. Only a manifest-shaped document is one:
 *     an `output` array whose entries carry a `url`, with the
 *     `transactionTime` / `request` fields of the SMART Scheduling Links
 *     manifest as supporting evidence. A FHIR `Task` also has an `output`
 *     element, and it is data.
 *  2. Rows are inserted in batches. A 13-part feed is ~150k resources, and one
 *     awaited INSERT per resource is 150k round trips to the DuckDB worker.
 *     A row DuckDB rejects costs that row, not the batch it landed in.
 *  3. One run is a bounded walk. A URL that has already been fetched is not
 *     fetched again (it is not re-ingested either), and the run has a budget of
 *     URLs, manifest entries and characters; exceeding it is a named error
 *     rather than a longer wait. The manifest body is still fetched once and
 *     both classified and ingested from that same text.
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

/** URLs one ingest run may fetch. A scheduling feed is tens, not thousands. */
export const MAX_TOTAL_FETCHES = 500;

/** Manifest output entries one ingest run may walk. */
export const MAX_TOTAL_ENTRIES = 2_000;

/** Characters one ingest run may download (JS string lengths, approximate). */
export const MAX_TOTAL_BYTES = 512 * 1024 * 1024;

/** Every bound on a single ingest run. */
export interface IngestLimits {
  maxManifestDepth: number;
  maxTotalFetches: number;
  maxTotalEntries: number;
  maxTotalBytes: number;
}

export const DEFAULT_INGEST_LIMITS: IngestLimits = {
  maxManifestDepth: MAX_MANIFEST_DEPTH,
  maxTotalFetches: MAX_TOTAL_FETCHES,
  maxTotalEntries: MAX_TOTAL_ENTRIES,
  maxTotalBytes: MAX_TOTAL_BYTES,
};

/**
 * What one ingest run has consumed so far. Shared by every URL in the run, so
 * two endpoints that publish the same file fetch it once.
 */
export interface IngestRunState {
  /** Absolute URLs already fetched by this run. */
  readonly fetched: Set<string>;
  /** Manifest output entries walked so far. */
  entries: number;
  /** Characters downloaded so far. */
  bytes: number;
}

export function createIngestRunState(): IngestRunState {
  return { fetched: new Set<string>(), entries: 0, bytes: 0 };
}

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

/** Thrown when one ingest run would exceed {@link IngestLimits}. */
export class IngestBudgetError extends Error {
  readonly budget: "fetches" | "entries" | "bytes";
  readonly limit: number;

  constructor(
    message: string,
    budget: IngestBudgetError["budget"],
    limit: number,
  ) {
    super(message);
    this.name = "IngestBudgetError";
    this.budget = budget;
    this.limit = limit;
  }
}

/**
 * Thrown when rows could not be inserted, so the page must not report a
 * completed ingest. Carries what actually landed.
 */
export class IngestIncompleteError extends Error {
  readonly rowsInserted: number;
  readonly rowsSkipped: number;
  /** The failure that stopped the insert, kept for the console. */
  readonly originalError: unknown;

  constructor(
    message: string,
    detail: {
      rowsInserted: number;
      rowsSkipped: number;
      originalError?: unknown;
    },
  ) {
    super(message);
    this.name = "IngestIncompleteError";
    this.rowsInserted = detail.rowsInserted;
    this.rowsSkipped = detail.rowsSkipped;
    this.originalError = detail.originalError;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** A manifest output entry: an object carrying a non-empty `url` string. */
function isManifestEntry(
  entry: unknown,
): entry is { url: string; type?: string } {
  return (
    isRecord(entry) && typeof entry.url === "string" && entry.url.length > 0
  );
}

/**
 * Is this parsed document a Bulk Publish / Bulk Data manifest?
 *
 * `output: []` alone is not enough: FHIR `Task` (and any other resource with an
 * `output` element) would match, and treating a resource as a manifest skips it
 * as data and contributes zero rows. The rules are therefore:
 *
 * - `output` must be an array;
 * - every entry must carry a `url` string, or the document must carry the
 *   manifest's own `transactionTime` / `request` evidence (a malformed entry in
 *   a real manifest then fails the entry — and the walk says so — instead of
 *   silently reclassifying the whole feed as data);
 * - an empty `output` is a manifest only with that evidence, because it carries
 *   no entries to check.
 */
export function isManifestDocument(
  value: unknown,
): value is BulkPublishManifest {
  if (!isRecord(value)) return false;
  const output = value.output;
  if (!Array.isArray(output)) return false;

  const hasEvidence =
    typeof value.request === "string" ||
    typeof value.transactionTime === "string";
  if (output.length === 0) return hasEvidence;
  return output.every(isManifestEntry) || hasEvidence;
}

/**
 * Classify a fetched body by content.
 *
 * - a manifest-shaped JSON document is a manifest (see
 *   {@link isManifestDocument});
 * - anything else — NDJSON, a JSON document that is not a manifest, malformed
 *   JSON — is data. Unparseable lines are skipped by the row reader, so a
 *   stray non-JSON line never aborts an otherwise valid feed;
 * - an HTML document is an error: it means the URL is wrong, and silently
 *   ingesting zero rows would hide that.
 */
export function classifyIngestBody(
  text: string,
  source?: string,
): IngestBody {
  // A leading UTF-8 BOM is legal in a served file and JSON.parse rejects it, so
  // a BOM-prefixed manifest would otherwise be read as one data line. The
  // project's loaders tolerate `utf-8-sig`; do the same here.
  const cleaned = text.replace(/^\uFEFF/, "");
  const head = cleaned.trimStart();

  if (head.startsWith("<")) {
    throw new IngestBodyError(
      `Expected a Bulk Publish manifest or NDJSON but got an HTML document${source ? ` from ${source}` : ""}. Check the endpoint URL.`,
    );
  }

  if (head.startsWith("{")) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(head);
    } catch {
      // Not JSON as a whole: an NDJSON feed's first line also starts with `{`,
      // so fall through to data.
      parsed = undefined;
    }
    if (isManifestDocument(parsed)) {
      return { kind: "manifest", manifest: parsed };
    }
  }

  return { kind: "data", lines: splitLines(cleaned) };
}

function splitLines(text: string): string[] {
  return text.split("\n").filter((line) => line.trim().length > 0);
}

/** Schemes an ingest will fetch. Everything else is skipped, not followed. */
const INGEST_URL_PROTOCOLS = new Set(["http:", "https:"]);

/**
 * Resolve a possibly-relative URL against the document that referenced it.
 * Manifests served from a same-origin path (the bundled synthetic dataset) use
 * relative output URLs.
 *
 * Throws for a URL that cannot be resolved or is not `http(s)` — the caller
 * skips that entry with a warning, so one bad entry cannot abort a feed.
 */
export function resolveUrl(
  url: string,
  baseUrl: string,
  origin?: string,
): string {
  const base = /^https?:\/\//.test(baseUrl)
    ? baseUrl
    : origin ||
      (typeof window !== "undefined"
        ? window.location.origin
        : "http://localhost");

  let resolved: URL;
  try {
    resolved = new URL(url, base);
  } catch {
    throw new Error(`not a valid URL: ${url}`);
  }
  if (!INGEST_URL_PROTOCOLS.has(resolved.protocol)) {
    throw new Error(
      `unsupported URL scheme ${resolved.protocol} (only http/https): ${url}`,
    );
  }
  return resolved.href;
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

/**
 * Best-effort patient_ref extraction matching the FHIR4DS resources schema.
 *
 * `resource` is `unknown` on purpose: the caller only knows that a line parsed
 * as JSON, which can be `[]`, `"x"` or `null` just as easily as a resource.
 */
export function extractPatientRef(resource: unknown): string | null {
  if (!isRecord(resource)) return null;
  const { resourceType, id } = resource;
  if (resourceType === "Patient") return typeof id === "string" ? id : null;
  for (const path of ["subject", "patient", "beneficiary"]) {
    const refObj = resource[path];
    if (isRecord(refObj)) {
      const reference = refObj.reference;
      if (typeof reference === "string") {
        if (reference.startsWith("Patient/")) {
          return reference.slice("Patient/".length);
        }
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

/** The slice of a DuckDB connection the ingest needs. */
export interface IngestConnection extends InsertConnection {
  query(sql: string): Promise<unknown>;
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
  /** Rows actually in the table: a rejected row is not counted here. */
  readonly insertedRowCount: number;
  /** Rows DuckDB rejected, each retried on its own and skipped. */
  readonly skippedRows: readonly ResourceRow[];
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
 *
 * A batch statement is all-or-nothing, and `JSON.parse` accepts rows DuckDB's
 * JSON cast rejects (a lone surrogate escape is the classic case). A failed
 * batch is therefore retried row by row: a bad resource costs its own row, is
 * counted in {@link ResourceInsertBatcher.skippedRows}, and the rest land. If
 * *every* row of a batch fails on its own the connection is broken rather than
 * the data, and that throws — a batch of one row that fails is simply skipped.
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
  let insertedRowCount = 0;
  let statementCount = 0;
  const skippedRows: ResourceRow[] = [];
  const prepared = new Map<number, InsertStatement>();

  async function statementFor(rows: number): Promise<InsertStatement> {
    let statement = prepared.get(rows);
    if (!statement) {
      statement = await conn.prepare(buildInsertSql(rows));
      prepared.set(rows, statement);
    }
    return statement;
  }

  async function insertRows(rows: ResourceRow[]): Promise<void> {
    const statement = await statementFor(rows.length);
    const params: unknown[] = [];
    for (const row of rows) params.push(...rowParams(row));
    await statement.query(...params);
    statementCount += 1;
    insertedRowCount += rows.length;
  }

  async function flush(): Promise<void> {
    if (pending.length === 0) return;
    const batch = pending;
    pending = [];

    try {
      await insertRows(batch);
      return;
    } catch (batchError) {
      if (batch.length === 1) {
        skippedRows.push(batch[0]);
        console.warn(
          `[DuckDB] Skipping a row that DuckDB rejected (${messageOf(batchError)})`,
        );
        return;
      }

      const reasons: string[] = [];
      for (const row of batch) {
        try {
          await insertRows([row]);
        } catch (rowError) {
          skippedRows.push(row);
          reasons.push(messageOf(rowError));
        }
      }

      if (reasons.length === batch.length) {
        throw new IngestIncompleteError(
          `Ingest incomplete: none of the ${batch.length} queued row(s) could be inserted, so the connection is failing rather than the data (${reasons[0]}). ${insertedRowCount} row(s) landed, ${skippedRows.length} skipped.`,
          {
            rowsInserted: insertedRowCount,
            rowsSkipped: skippedRows.length,
            originalError: batchError,
          },
        );
      }

      console.warn(
        `[DuckDB] Skipped ${reasons.length} of ${batch.length} row(s) DuckDB rejected (${reasons[0]})`,
      );
    }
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
    get insertedRowCount() {
      return insertedRowCount;
    },
    get skippedRows() {
      return skippedRows;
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
  /** Fetch a URL as text. Called at most once per URL in a run. */
  fetchText: (url: string) => Promise<string>;
  batcher: ResourceInsertBatcher;
  onProgress?: (progress: IngestProgress) => void;
  /** URL → publisher id override; defaults to {@link publisherFromUrl}. */
  publisherForUrl?: (url: string) => string | null;
  /** Base for relative output URLs; defaults to the page origin. */
  origin?: string;
  /** Shared budget state; one per run. Created on demand. */
  run?: IngestRunState;
  /** Overrides for {@link DEFAULT_INGEST_LIMITS}. */
  limits?: Partial<IngestLimits>;
}

export interface UrlIngestStats {
  /** Rows inserted for this URL's subtree. */
  rows: number;
  /** Manifests walked in this URL's subtree (1 for a bare data file). */
  manifests: number;
  /** Manifest entries not followed (no url, unusable url, unsupported scheme). */
  skippedEntries: number;
  /** URLs already fetched earlier in the run, so not fetched again. */
  duplicateUrls: number;
}

/**
 * Ingest one Bulk Publish URL — a manifest or a data file — and, for a
 * manifest, everything it points at.
 *
 * The body is fetched once and classified by content, so a manifest entry
 * whose URL happens to contain `$bulk-publish` is still read as data when it
 * is data. A URL that appears twice in the run is fetched once.
 */
export async function ingestBulkPublishUrl(
  url: string,
  ctx: IngestUrlContext,
  depth = 0,
  inheritedPublisher: string | null = null,
): Promise<UrlIngestStats> {
  const limits = { ...DEFAULT_INGEST_LIMITS, ...ctx.limits };
  // One budget state per run: created on the first call and shared by every
  // recursion, so a URL listed twice is fetched once even across endpoints.
  const run = (ctx.run ??= createIngestRunState());

  if (depth > limits.maxManifestDepth) {
    throw new Error(
      `Bulk Publish manifests nested more than ${limits.maxManifestDepth} levels deep at ${url} — the feed looks self-referential.`,
    );
  }

  if (run.fetched.has(url)) {
    console.warn(`[DuckDB] Skipping ${url}: already fetched in this ingest`);
    return { rows: 0, manifests: 0, skippedEntries: 0, duplicateUrls: 1 };
  }
  if (run.fetched.size >= limits.maxTotalFetches) {
    throw new IngestBudgetError(
      `Bulk Publish ingest stopped: it would fetch more than ${limits.maxTotalFetches} URLs. A scheduling feed is tens of files, not thousands.`,
      "fetches",
      limits.maxTotalFetches,
    );
  }
  run.fetched.add(url);

  const publisherFor = ctx.publisherForUrl ?? publisherFromUrl;
  const text = await ctx.fetchText(url);
  run.bytes += text.length;
  if (run.bytes > limits.maxTotalBytes) {
    throw new IngestBudgetError(
      `Bulk Publish ingest stopped: it downloaded more than ${Math.round(limits.maxTotalBytes / (1024 * 1024))} MB.`,
      "bytes",
      limits.maxTotalBytes,
    );
  }

  const body = classifyIngestBody(text, url);

  if (body.kind === "manifest") {
    const publisher = publisherFor(url);
    if (publisher) ctx.onProgress?.({ phase: "start", publisher });

    // The whole entry list counts against the budget up front, so a hostile
    // 10,000-entry manifest is rejected before its first fetch.
    run.entries += body.manifest.output.length;
    if (run.entries > limits.maxTotalEntries) {
      throw new IngestBudgetError(
        `Bulk Publish ingest stopped: the feed lists more than ${limits.maxTotalEntries} output entries (${url}).`,
        "entries",
        limits.maxTotalEntries,
      );
    }

    let rows = 0;
    let manifests = 0;
    let skippedEntries = 0;
    let duplicateUrls = 0;
    let followed = 0;
    let productive = 0;

    for (const entry of body.manifest.output) {
      if (!isManifestEntry(entry)) {
        console.warn(`[DuckDB] Skipping manifest entry without a url in ${url}`);
        skippedEntries += 1;
        continue;
      }

      let childUrl: string;
      try {
        childUrl = resolveUrl(entry.url, url, ctx.origin);
      } catch (error) {
        console.warn(
          `[DuckDB] Skipping manifest entry in ${url}: ${messageOf(error)}`,
        );
        skippedEntries += 1;
        continue;
      }

      const stats = await ingestBulkPublishUrl(
        childUrl,
        ctx,
        depth + 1,
        publisher ?? inheritedPublisher,
      );
      rows += stats.rows;
      manifests += stats.manifests;
      skippedEntries += stats.skippedEntries;
      duplicateUrls += stats.duplicateUrls;
      followed += 1;
      if (stats.rows > 0 || stats.manifests > 0) productive += 1;
    }

    if (body.manifest.output.length > 0 && followed === 0) {
      throw new IngestBodyError(
        `Bulk Publish manifest${publisher ? ` for ${publisher}` : ""} lists ${body.manifest.output.length} output entries but none of them could be followed${skippedEntries > 0 ? ` (${skippedEntries} unusable)` : ""}. Check the manifest at ${url}.`,
      );
    }
    if (body.manifest.output.length > 0 && productive === 0) {
      console.warn(
        `[DuckDB] ${url} contributed no rows: every output entry was empty or already ingested`,
      );
    }

    if (publisher) ctx.onProgress?.({ phase: "publisher_done", publisher });
    return {
      rows,
      manifests: manifests + 1,
      skippedEntries,
      duplicateUrls,
    };
  }

  // A data file. Trust the publisher of the manifest that points here; fall
  // back to the data URL itself so a CDN-hosted file still lands somewhere
  // sensible.
  const publisher = inheritedPublisher ?? publisherFor(url);
  if (!publisher) {
    console.warn(`[DuckDB] Skipping NDJSON entry outside any publisher: ${url}`);
    return { rows: 0, manifests: 0, skippedEntries: 0, duplicateUrls: 0 };
  }

  const typeCounts: Record<string, number> = {};
  let rows = 0;
  for (const line of body.lines) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(line);
    } catch {
      continue;
    }
    if (!isRecord(parsed)) continue;
    const resourceType = parsed.resourceType;
    if (typeof resourceType !== "string" || resourceType.length === 0) continue;

    const id = parsed.id;
    await ctx.batcher.add({
      id: typeof id === "string" ? id : null,
      resourceType,
      resource: line,
      patientRef: extractPatientRef(parsed),
      publisher,
    });
    typeCounts[resourceType] = (typeCounts[resourceType] ?? 0) + 1;
    rows += 1;
  }

  for (const [resourceType, count] of Object.entries(typeCounts)) {
    ctx.onProgress?.({ phase: "resource", publisher, resourceType, count });
  }
  console.log(
    `[DuckDB] Ingested ${publisher}: ${rows} rows from ${url}` +
      (Object.keys(typeCounts).length
        ? ` (${Object.entries(typeCounts)
            .map(([t, n]) => `${t}=${n}`)
            .join(", ")})`
        : ""),
  );

  return { rows, manifests: 0, skippedEntries: 0, duplicateUrls: 0 };
}
