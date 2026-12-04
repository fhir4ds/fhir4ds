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

export async function relayTerminologyMap(page: Page): Promise<void> {
  if (process.env.R23_RELAY_PARQUET !== "1") return;
  await page.route(TERMINOLOGY_MAP_URL, async (route) => {
    const req = route.request();
    const range = req.headers()["range"] as string | undefined;
    let response;
    try {
      response = await page.request.get(TERMINOLOGY_MAP_URL, { headers: range ? { Range: range } : {} });
    } catch (err) {
      // The page closed under a read still in flight (the test ended): nothing to answer.
      if (page.isClosed()) return;
      throw err;
    }
    if (!response.ok()) {
      await route.fulfill({ status: response.status(), body: await response.text() });
      return;
    }
    const origin = new URL(page.url()).origin;
    const headers = Object.fromEntries(
      Object.entries(response.headers()).filter(
        ([k]) => !k.startsWith("access-control-") && !["content-encoding", "content-length", "transfer-encoding"].includes(k),
      ),
    );
    await route.fulfill({
      status: response.status(),
      headers: { ...headers, "access-control-allow-origin": origin, "access-control-expose-headers": "*" },
      body: await response.body(),
    });
  });
}
