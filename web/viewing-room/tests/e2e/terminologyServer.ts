import { type Page } from "@playwright/test";

/**
 * The terminology demo server answers ONLY origins on its allow-list (fhir4ds.com, localhost:3000,
 * and the dev ports 5177 / 5190 / 5191). The committed Playwright config runs on 5177, where the
 * browser reads the file DIRECTLY — nothing here is installed. On another port (a session whose
 * 5177 is taken) set `R23_RELAY_PARQUET=1`: the harness then answers the engine's requests to the
 * pinned file from its own API client (which sends no Origin), honouring `Range`, so httpfs and the
 * engine are exercised while the server's origin policy is NOT. Every journey that uses it says so.
 */
export const TERMINOLOGY_MAP_URL = "https://fhir4ds-terminology-demo-server.hf.space/athena/concept-map/2026.11.16.1.parquet";

export const TERMINOLOGY_DESCRIPTOR_URL = "https://fhir4ds-terminology-demo-server.hf.space/athena/concept-map";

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
    const headers = Object.fromEntries(Object.entries(response.headers()).filter(([k]) => !k.startsWith("access-control-") && !["content-encoding", "content-length", "transfer-encoding"].includes(k)));
    await route.fulfill({
      status: response.status(),
      headers: { ...headers, "access-control-allow-origin": origin, "access-control-expose-headers": "*" },
      body: await response.body(),
    });
  });
}
