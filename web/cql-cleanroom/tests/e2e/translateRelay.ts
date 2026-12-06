import { type Page } from "@playwright/test";

/**
 * The terminology demo server answers only origins on its allow-list — `fhir4ds.com`, `localhost:3000` and
 * the dev ports 5177 / 5190 / 5191. The committed Playwright config serves the app on 5176, which is not on
 * it, so a `$translate` posted from the page is refused with the server's own
 * `Origin 'http://localhost:5176' is not allowed to call this demo API.`
 *
 * On an allow-listed port (3000) these journeys run with **nothing installed** and exercise the server's
 * real origin policy — that is how they were verified on 2026-12-06. On any other port, set
 * `CONCEPT_MAP_RELAY=1` and this relay answers the page's translation batches from the harness's own API
 * client, which sends no `Origin` header. It exercises everything except that policy, and every test that
 * depends on it would fail loudly if the relay were wrong — a refusal is never papered over inside the app.
 */
const ORIGIN_REFUSAL = /is not allowed to call this demo API/;

export function translateRelayEnabled(): boolean {
  return process.env.CONCEPT_MAP_RELAY === "1";
}

export async function relayTranslations(page: Page): Promise<void> {
  if (!translateRelayEnabled()) return;
  await page.route("**/fhir", async (route) => {
    const request = route.request();
    if (request.method() !== "POST") return route.continue();
    const response = await page.request.post(request.url(), {
      data: request.postData() ?? "",
      headers: { "Content-Type": "application/fhir+json", Accept: "application/fhir+json" },
      timeout: 120_000,
    });
    const body = await response.text();
    if (ORIGIN_REFUSAL.test(body)) {
      throw new Error(
        `the terminology server refused the harness's own request too: ${body.slice(0, 200)} — the relay sends no Origin header, so this is not the page's origin policy`,
      );
    }
    await route.fulfill({ status: response.status(), body, headers: { "content-type": "application/fhir+json" } });
  });
}
