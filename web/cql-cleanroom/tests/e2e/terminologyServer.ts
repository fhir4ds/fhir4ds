import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { type Page } from "@playwright/test";

/**
 * The terminology demo server answers ONLY origins on its allow-list (fhir4ds.com, localhost:3000,
 * and the dev ports 5177 / 5190 / 5191). On any other port set `R23_RELAY_PARQUET=1` and this relay
 * answers the engine's requests to the pinned map from the harness's own API client (which sends no
 * Origin), honouring `Range` — so httpfs, the range reads and the app are exercised while the server's
 * origin policy is NOT. Every test that uses it says so.
 *
 * The URL is READ FROM THE PIN (`web/viewing-room/scripts/omop_concept_map_pin.json`, the one pin both
 * apps write) — never copied here, so the relay and the examples cannot disagree about the release.
 * The implementation mirrors the viewing room's `tests/e2e/terminologyServer.ts`; the two are separate
 * apps with separate Playwright installs, and this one constant-free form is why they can stay in step.
 */
const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");

export const TERMINOLOGY_MAP_URL = (
  JSON.parse(readFileSync(path.join(REPO_ROOT, "web/viewing-room/scripts/omop_concept_map_pin.json"), "utf8")) as {
    file_url: string;
  }
).file_url;

/**
 * The pinned map's bytes, fetched ONCE per test process.
 *
 * Batch 7: the app now downloads the whole file itself (one 27 MB `fetch`, verified against the pin)
 * instead of DuckDB issuing a handful of small range reads, so every test that loads the example pulls
 * 27 MB across the network. Measured 2026-12-05: one such pull took 1.3 s and the next exceeded the API
 * client's 30 s default — a harness flake that would make these journeys intermittent for a reason that
 * has nothing to do with the app. The bytes are immutable (the pin is a release + its md5), so they are
 * fetched once and reused; the timeout is generous for the FIRST fetch, which is the only real transfer.
 */
let pinnedMap: Promise<Uint8Array> | null = null;

function mapBytes(page: Page): Promise<Uint8Array> {
  pinnedMap ??= (async () => {
    const response = await page.request.get(TERMINOLOGY_MAP_URL, { timeout: 300_000 });
    if (!response.ok()) throw new Error(`the pinned concept map answered HTTP ${response.status()}`);
    return new Uint8Array(await response.body());
  })().catch((err: unknown) => {
    pinnedMap = null; // a failed fetch is forgotten, so a retry can fetch again
    throw err;
  });
  return pinnedMap;
}

export async function relayTerminologyMap(page: Page): Promise<void> {
  if (process.env.R23_RELAY_PARQUET !== "1") return;
  await page.route(TERMINOLOGY_MAP_URL, async (route) => {
    const req = route.request();
    const range = req.headers()["range"] as string | undefined;
    let bytes: Uint8Array;
    try {
      bytes = await mapBytes(page);
    } catch (err) {
      // The page closed under a read still in flight (the test ended): nothing to answer.
      if (page.isClosed()) return;
      throw err;
    }
    // A range read (DuckDB's HTTP filesystem, still used by the viewing room) is answered from the same
    // bytes, so this relay keeps working whichever side asks.
    if (range) {
      const match = /^bytes=(\d+)-(\d*)$/.exec(range.trim());
      if (match) {
        const start = Number(match[1]);
        const end = match[2] === "" ? bytes.length - 1 : Math.min(Number(match[2]), bytes.length - 1);
        await route.fulfill({
          status: 206,
          headers: {
            "access-control-allow-origin": new URL(page.url()).origin,
            "access-control-expose-headers": "*",
            "content-range": `bytes ${start}-${end}/${bytes.length}`,
            "accept-ranges": "bytes",
            "content-type": "application/vnd.apache.parquet",
          },
          body: Buffer.from(bytes.subarray(start, end + 1)),
        });
        return;
      }
    }
    await route.fulfill({
      status: 200,
      headers: {
        "access-control-allow-origin": new URL(page.url()).origin,
        "access-control-expose-headers": "*",
        "content-type": "application/vnd.apache.parquet",
        "content-length": String(bytes.length),
      },
      body: Buffer.from(bytes),
    });
  });
}
