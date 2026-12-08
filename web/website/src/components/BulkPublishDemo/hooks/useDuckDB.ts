import { useState, useEffect, useCallback, useRef } from "react";
import { clearStaleDuckDBStorage, createDuckDBConnection } from "../lib/duckdb-wasm";
import { getAssetBase } from "../lib/asset-base";
import {
  createIngestRunState,
  createResourceInsertBatcher,
  ingestBulkPublishUrl,
  IngestIncompleteError,
  type IngestConnection,
  type IngestProgress,
  type ResourceInsertBatcher,
  type ResourceRow,
} from "../lib/ingest";

export type { IngestProgress } from "../lib/ingest";

export interface QueryResult {
  columns: string[];
  rows: unknown[][];
  rowCount: number;
  executionTimeMs: number;
}

export type { BulkPublishManifest } from "../lib/ingest";

export interface IngestResult {
  /** Per-provider, per-resource-type counts (e.g. { allina: { Slot: 6424, ... } }). */
  providerCounts: Record<string, Record<string, number>>;
  /** Totals across all providers, by resource type. */
  resourceCounts: Record<string, number>;
  totalTimeMs: number;
  /** Rows actually in `resources` after this ingest. */
  insertedRows: number;
  /** Rows DuckDB rejected (each retried on its own) and skipped. */
  skippedRows: number;
}

export function useDuckDB(enabled = true) {
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dbRef = useRef<any>(null);
  const connRef = useRef<any>(null);

  useEffect(() => {
    if (!enabled) {
      setReady(false);
      setError(null);
      return;
    }

    let cancelled = false;

    async function init() {
      try {
        await new Promise((r) => setTimeout(r, 300));
        if (cancelled) return;

        console.log("[DuckDB] Initializing DuckDB-WASM...");
        await clearStaleDuckDBStorage();

        const { db, conn } = await createDuckDBConnection();

        // FHIR4DS convention: a single `resources` table holds all resource
        // types. ViewDefinitions and CQL both generate SQL against this shape.
        await conn.query(`
          CREATE TABLE IF NOT EXISTS resources (
            id VARCHAR,
            resourceType VARCHAR,
            resource JSON,
            patient_ref VARCHAR,
            publisher VARCHAR
          )
        `);

        // Register a distance_miles macro so the §4 SQL panel reads cleanly:
        //   WHERE distance_miles(location_lat, location_lon, 44.98, -93.27) <= 25
        // instead of the 5-line haversine formula inline.
        await conn.query(`
          CREATE MACRO distance_miles(lat1, lon1, lat2, lon2) AS (
            2 * 3959 * asin(sqrt(
              pow(sin(radians(lat2 - lat1) / 2), 2) +
              cos(radians(lat1)) * cos(radians(lat2)) *
              pow(sin(radians(lon2 - lon1) / 2), 2)
            ))
          );
        `);

        // ZIP centroid table for the consumer-side geo fallback. When a
        // published Location omits `position` (spec-optional), the cross-
        // resource normalization SQL resolves lat/lon from postalCode via
        // this table. Bundled at public/data/zip-centroids.json.
        await loadZipCentroids(conn);

        if (!cancelled) {
          dbRef.current = db;
          connRef.current = conn;
          (window as any).duckdbConn = conn;
          setReady(true);
          setError(null);
          console.log("[DuckDB] Ready — extensions loaded");
        }
      } catch (err) {
        console.error("[DuckDB] Initialization failed:", err);
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err));
        }
      }
    }

    init();

    return () => {
      cancelled = true;
      connRef.current?.close?.();
      dbRef.current?.terminate?.();
      connRef.current = null;
      dbRef.current = null;
      setReady(false);
    };
  }, [enabled]);

  /**
   * Fetch a Bulk Publish manifest and ingest its contents. If the manifest is
   * an aggregator (its output entries point at other manifests), recurse into
   * each. NDJSON files are ingested into the shared `resources` table with the
   * FHIR4DS schema (id, resourceType, resource, patient_ref).
   *
   * The publisher identity is derived from the URL path
   * (`/publishers/<provider>/$bulk-publish` → `<provider>`). Aggregator-level
   * manifests (no `/publishers/<id>/` segment) are recursed into rather than
   * themselves contributing resources.
   */
  const ingestManifest = useCallback(
    async (
      manifestUrl: string,
      onProgress?: (p: IngestProgress) => void,
      proxyUrl?: string | null,
    ): Promise<IngestResult> => {
      const conn = connRef.current;
      if (!conn) throw new Error("DuckDB not initialized");
      return runIngest(conn, [manifestUrl], proxyUrl ?? null, onProgress);
    },
    [],
  );

  /**
   * Ingest multiple Bulk Publish endpoints into the shared `resources`
   * table as one federated dataset. TRUNCATEs once up front (so this is
   * also the "refresh all connections" path), then walks every manifest.
   * Publisher counts are merged across endpoints.
   */
  const ingestManifests = useCallback(
    async (
      manifestUrls: string[],
      onProgress?: (p: IngestProgress) => void,
      proxyUrl?: string | null,
    ): Promise<IngestResult> => {
      const conn = connRef.current;
      if (!conn) throw new Error("DuckDB not initialized");
      return runIngest(conn, manifestUrls, proxyUrl ?? null, onProgress);
    },
    [],
  );

  const executeQuery = useCallback(async (sql: string): Promise<QueryResult> => {
    const conn = connRef.current;
    if (!conn) throw new Error("DuckDB not initialized");

    const start = performance.now();
    const result = await conn.query(sql);
    const elapsed = performance.now() - start;

    const columns = result.schema.fields.map((f: any) => f.name);
    const rows: unknown[][] = [];
    for (let i = 0; i < result.numRows; i++) {
      const row: unknown[] = [];
      for (const col of columns) {
        const vec = result.getChild(col);
        row.push(vec?.get(i));
      }
      rows.push(row);
    }

    return {
      columns,
      rows,
      rowCount: result.numRows,
      executionTimeMs: elapsed,
    };
  }, []);

  /**
   * Materialize the three derived tables once ingest + ViewDefinition
   * translation have both completed:
   *
   *   v_slot_flat  ← the ViewDefinition's flat projection (slot's own fields,
   *                  schedule_ref, specialty from serviceType, book_url from
   *                  the deep-link extension). This is literally the SQL that
   *                  `fhir4ds.generate_view_sql` returns, wrapped in
   *                  CREATE TABLE AS.
   *
   *   v_schedules  ← the cross-resource normalization across the 4 schema
   *                  variants (PractitionerRole actor, direct Practitioner,
   *                  contained PractitionerRole). Hand-written SQL using
   *                  fhirpath UDFs; ~80 lines in lib/cross-resource.ts.
   *
   *   v_slots      ← the join of v_slot_flat + v_schedules. The full result
   *                  table that the runtime queries SELECT against.
   *
   * The runtime SQL then becomes a clean `SELECT * FROM v_slots WHERE …` —
   * readable in 5 seconds, no FHIR magic visible.
   *
   * Note: crossResourceSql is expected to start with `WITH schedules_via_role
   * AS (...)` and end at the closing `)` of the v_schedules CTE — no final
   * SELECT. We append `SELECT * FROM v_schedules` to make it a complete query.
   */
  const materializeSlotsView = useCallback(
    async (viewDefSql: string, crossResourceSql: string): Promise<void> => {
      const conn = connRef.current;
      if (!conn) throw new Error("DuckDB not initialized");

      // 1. v_slot_flat: literal CREATE TABLE AS <ViewDefinition SQL>
      await conn.query(`CREATE OR REPLACE TABLE v_slot_flat AS\n${viewDefSql}`);

      // 2. v_schedules: wrap the WITH ... CTE chain with a final SELECT
      await conn.query(
        `CREATE OR REPLACE TABLE v_schedules AS\n${crossResourceSql}\nSELECT * FROM v_schedules;`,
      );

      // 3. v_slots: join the two. practitioner_name computed here so both
      //    v_slots columns and the runtime WHERE see the same value.
      await conn.query(`
        CREATE OR REPLACE TABLE v_slots AS
        SELECT
            slot.slot_id,
            slot."status",
            slot."start",
            slot."end",
            slot.book_url,
            COALESCE(NULLIF(slot.specialty, ''), sched.schedule_specialty_code) AS specialty,
            COALESCE(NULLIF(sched.schedule_specialty_display, ''), NULLIF(slot.specialty, ''), 'Unknown') AS specialty_display,
            slot.schedule_ref,
            COALESCE(NULLIF(src.publisher, ''), regexp_extract(slot.slot_id, '^[^-]+', 0)) AS provider,
            sched.practitioner_given || ' ' || sched.practitioner_family AS practitioner_name,
            sched.location_name,
            sched.location_city,
            sched.location_state,
            CAST(sched.location_lat AS DOUBLE) AS location_lat,
            CAST(sched.location_lon AS DOUBLE) AS location_lon
        FROM v_slot_flat slot
        LEFT JOIN v_schedules sched
            ON sched.schedule_id = regexp_extract(slot.schedule_ref, 'Schedule/(.*)', 1)
        LEFT JOIN resources src
            ON src.resourceType = 'Slot' AND src.id = slot.slot_id;
      `);
    },
    [],
  );

  /**
   * Look up a single ZIP code in the in-memory zip_centroids table. Used by
   * the geo resolver when a user types a ZIP into the location search box.
   * Returns null if the ZIP isn't in the bundled dataset.
   */
  const lookupZip = useCallback(
    async (
      zip: string,
    ): Promise<{ city: string; state: string; lat: number; lon: number } | null> => {
      const conn = connRef.current;
      if (!conn) return null;
      try {
        const result = await conn.query(
          `SELECT city, state, lat, lon FROM zip_centroids WHERE zip = '${zip.replace(/'/g, "''")}' LIMIT 1;`,
        );
        if (result.numRows === 0) return null;
        return {
          city: String(result.getChild("city")?.get(0) ?? ""),
          state: String(result.getChild("state")?.get(0) ?? ""),
          lat: Number(result.getChild("lat")?.get(0) ?? 0),
          lon: Number(result.getChild("lon")?.get(0) ?? 0),
        };
      } catch {
        return null;
      }
    },
    [],
  );

  /**
   * Reverse-geocode a (lat, lon) point to the nearest ZIP in the in-memory
   * zip_centroids table. Used by the location search when the user clicks
   * "use my location" — the browser gives us coordinates, but a human-readable
   * label like "Minneapolis, MN 55408" is more useful for display.
   *
   * Returns null if the table is empty or the query fails. The caller should
   * fall back to displaying the raw coordinates.
   */
  const reverseGeocode = useCallback(
    async (
      lat: number,
      lon: number,
    ): Promise<{ zip: string; city: string; state: string; lat: number; lon: number; distanceMiles: number } | null> => {
      const conn = connRef.current;
      if (!conn) return null;
      try {
        const result = await conn.query(`
          SELECT zip, city, state, lat, lon,
            2 * 3959 * asin(sqrt(
              pow(sin(radians(CAST(lat AS DOUBLE) - ${lat}) / 2), 2) +
              cos(radians(${lat})) * cos(radians(CAST(lat AS DOUBLE))) *
              pow(sin(radians(CAST(lon AS DOUBLE) - ${lon}) / 2), 2)
            )) AS distance_miles
          FROM zip_centroids
          ORDER BY distance_miles ASC
          LIMIT 1;
        `);
        if (result.numRows === 0) return null;
        return {
          zip: String(result.getChild("zip")?.get(0) ?? ""),
          city: String(result.getChild("city")?.get(0) ?? ""),
          state: String(result.getChild("state")?.get(0) ?? ""),
          lat: Number(result.getChild("lat")?.get(0) ?? 0),
          lon: Number(result.getChild("lon")?.get(0) ?? 0),
          distanceMiles: Number(result.getChild("distance_miles")?.get(0) ?? 0),
        };
      } catch {
        return null;
      }
    },
    [],
  );

  /**
   * Look up a city + state abbreviation in zip_centroids. Used by the geo
   * resolver when the user types "Tampa, FL" or "Boston, MA" — finds the
   * nearest ZIP centroid for that city.
   */
  const lookupCityState = useCallback(
    async (
      city: string,
      state: string,
    ): Promise<{ zip: string; city: string; state: string; lat: number; lon: number } | null> => {
      const conn = connRef.current;
      if (!conn) return null;
      try {
        const result = await conn.query(
          `SELECT zip, city, state, CAST(lat AS DOUBLE) AS lat, CAST(lon AS DOUBLE) AS lon
           FROM zip_centroids
           WHERE UPPER(city) LIKE UPPER('${city.replace(/'/g, "''")}%') AND state = '${state.replace(/'/g, "''")}'
           LIMIT 1;`,
        );
        if (result.numRows === 0) return null;
        return {
          zip: String(result.getChild("zip")?.get(0) ?? ""),
          city: String(result.getChild("city")?.get(0) ?? ""),
          state: String(result.getChild("state")?.get(0) ?? ""),
          lat: Number(result.getChild("lat")?.get(0) ?? 0),
          lon: Number(result.getChild("lon")?.get(0) ?? 0),
        };
      } catch {
        return null;
      }
    },
    [],
  );

  return { ready, error, ingestManifest, ingestManifests, executeQuery, materializeSlotsView, lookupZip, lookupCityState, reverseGeocode };
}

/**
 * Ingest one or more Bulk Publish URLs into the shared `resources` table.
 *
 * Rows are inserted in batches of {@link DEFAULT_INSERT_BATCH_SIZE} through one
 * prepared INSERT per batch shape, so an n-row feed costs ~n/250 round trips to
 * the DuckDB worker instead of n.
 *
 * A run either completes and says so, or throws: rows DuckDB rejected are
 * counted and skipped, and anything that stops the insert is surfaced as an
 * error naming how many rows landed — the page must never print "complete"
 * over a partial table.
 */
async function runIngest(
  conn: IngestConnection,
  manifestUrls: string[],
  proxyUrl: string | null,
  onProgress?: (p: IngestProgress) => void,
): Promise<IngestResult> {
  const start = performance.now();
  await conn.query(`TRUNCATE resources`);
  const batcher = createResourceInsertBatcher(conn);
  const run = createIngestRunState();

  const providerCounts: Record<string, Record<string, number>> = {};
  const resourceCounts: Record<string, number> = {};
  const progress = collectCounts(onProgress, providerCounts, resourceCounts);
  const fetchText = bulkPublishFetchText(proxyUrl);

  let walkError: unknown = null;
  try {
    for (const url of manifestUrls) {
      await ingestBulkPublishUrl(url, {
        fetchText,
        batcher,
        onProgress: progress,
        run,
      });
    }
  } catch (error) {
    walkError = error;
  }

  // Insert whatever the last (partial) batch holds — including when the walk
  // failed part-way, so rows already fetched behave as they did before the
  // batcher existed: they stay in the table.
  let flushError: unknown = null;
  try {
    await batcher.flush();
  } catch (error) {
    flushError = error;
  }

  // Closing a prepared statement must never replace the error that stopped the
  // ingest, so this is guarded and only ever warns.
  try {
    await batcher.close();
  } catch (error) {
    console.warn(
      `[DuckDB] Could not close the ingest statements: ${error instanceof Error ? error.message : String(error)}`,
    );
  }

  // A skipped row is not in the table, so it must not stay in the counts the
  // roster renders either.
  const skippedRows: readonly ResourceRow[] = batcher.skippedRows;
  for (const row of skippedRows) {
    const perType = providerCounts[row.publisher];
    if (perType && perType[row.resourceType] > 0) perType[row.resourceType] -= 1;
    if (resourceCounts[row.resourceType] > 0) resourceCounts[row.resourceType] -= 1;
  }

  if (walkError) {
    if (flushError) {
      console.warn(
        `[DuckDB] The final batch also failed: ${errorMessage(flushError)}`,
      );
    }
    throw walkError;
  }
  if (flushError) {
    throw ingestIncompleteError(flushError, batcher);
  }

  const insertedRows = batcher.insertedRowCount;
  const skipped = skippedRows.length;
  console.log(
    `[DuckDB] Ingest complete: ${insertedRows} rows in ${batcher.statementCount} INSERT statement(s) (${batcher.batchSize} rows/statement)` +
      (skipped > 0 ? `, ${skipped} row(s) skipped` : ""),
  );
  onProgress?.({ phase: "all_done", totalTimeMs: performance.now() - start });

  return {
    providerCounts,
    resourceCounts,
    totalTimeMs: performance.now() - start,
    insertedRows,
    skippedRows: skipped,
  };
}

/** Errors from any code path, without assuming `instanceof Error`. */
function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Turn a failed final flush into the error the page shows: named, and carrying
 * the number of rows that did land.
 */
function ingestIncompleteError(
  error: unknown,
  batcher: ResourceInsertBatcher,
): IngestIncompleteError {
  if (error instanceof IngestIncompleteError) return error;
  return new IngestIncompleteError(
    `Ingest incomplete: the final batch could not be inserted — ${batcher.insertedRowCount} row(s) landed, ${batcher.skippedRows.length} skipped: ${errorMessage(error)}`,
    {
      rowsInserted: batcher.insertedRowCount,
      rowsSkipped: batcher.skippedRows.length,
      originalError: error,
    },
  );
}

/**
 * Wrap a URL with a CORS proxy prefix when needed.
 * Same-origin URLs (relative paths or matching origin) skip the proxy.
 */
function proxiedUrl(url: string, proxyUrl: string | null): string {
  if (!proxyUrl) return url;
  // Don't proxy same-origin requests (synthetic data, bundled assets)
  if (url.startsWith(window.location.origin) || url.startsWith("/") || url.startsWith("http://localhost") || url.startsWith("http://127.0.0.1")) {
    return url;
  }
  const base = proxyUrl.replace(/\/$/, "");
  return `${base}/${url}`;
}

/** A single Bulk Publish request may not hang the walk for longer than this. */
const BULK_PUBLISH_FETCH_TIMEOUT_MS = 60_000;

/**
 * Fetch a Bulk Publish URL as text (through the CORS proxy when needed).
 *
 * Returning text rather than JSON is what lets the ingest classify a body by
 * content: the manifest walk and the NDJSON reader share one fetch. A request
 * that never answers is abandoned rather than hanging the walk.
 */
function bulkPublishFetchText(proxyUrl: string | null) {
  return async (url: string): Promise<string> => {
    const response = await fetch(proxiedUrl(url, proxyUrl), {
      signal: AbortSignal.timeout(BULK_PUBLISH_FETCH_TIMEOUT_MS),
    });
    if (!response.ok) {
      const reason = response.statusText ? ` ${response.statusText}` : "";
      throw new Error(`Bulk Publish fetch failed: ${response.status}${reason} ${url}`);
    }
    return response.text();
  };
}

/**
 * Fold ingest progress into the per-publisher / per-resource-type count maps
 * that the UI renders, and pass every event on to the caller's log.
 */
function collectCounts(
  onProgress: ((p: IngestProgress) => void) | undefined,
  providerCounts: Record<string, Record<string, number>>,
  resourceCounts: Record<string, number>,
) {
  return (progress: IngestProgress): void => {
    if (progress.phase === "resource") {
      const perType = providerCounts[progress.publisher] ?? {};
      perType[progress.resourceType] = (perType[progress.resourceType] ?? 0) + progress.count;
      providerCounts[progress.publisher] = perType;
      resourceCounts[progress.resourceType] =
        (resourceCounts[progress.resourceType] ?? 0) + progress.count;
    }
    onProgress?.(progress);
  };
}
/**
 * Load the bundled ZIP-centroid dataset into DuckDB as a `zip_centroids`
 * table. Used as a fallback when a Location resource omits `position`, and
 * by the location search box to resolve user-entered ZIPs.
 *
 * The dataset is a real US ZIP code database (~42k entries, ~2.3MB) at
 * /data/zip-centroids.csv. Source: ZipCodeDatabase FREE edition. DuckDB's
 * read_csv_auto ingests it directly — no JS-side parsing, no row-by-row
 * insert. Columns: ZipCode, City, State, Latitude, Longitude, Classification,
 * Population. We project just the columns we need and rename them.
 */
async function loadZipCentroids(conn: any): Promise<void> {
  const url = `${getAssetBase()}/data/zip-centroids.csv`;
  try {
    await conn.query(`
      CREATE OR REPLACE TABLE zip_centroids AS
      SELECT
        "ZipCode" AS zip,
        "City" AS city,
        "State" AS state,
        CAST("Latitude" AS DOUBLE) AS lat,
        CAST("Longitude" AS DOUBLE) AS lon
      FROM read_csv_auto('${url}', header=true);
    `);
    const count = await conn.query("SELECT COUNT(*) AS n FROM zip_centroids");
    const n = Number(count.getChild("n")?.get(0) ?? 0);
    console.log(`[DuckDB] Loaded ${n.toLocaleString()} ZIP centroids via read_csv_auto from ${url}`);
  } catch (err) {
    console.warn(
      `[DuckDB] zip-centroids.csv load failed: ${err instanceof Error ? err.message : String(err)}. Geo fallback will be disabled.`,
    );
  }
}

// Re-export for components that need to compute asset paths (e.g., default
// publisher URL).
export { getAssetBase };
