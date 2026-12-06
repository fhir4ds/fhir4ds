/**
 * Owner batch 4 (2026-12-04) — the COMPOSER'S LOADING STATE, in a user's words:
 *
 *   1. "when i switch between queries or views, it will show the compose-status-line from the prior
 *      query or view until it finishes running." The status line (and the "rows from the last
 *      successful run of …" sentence, when it names the previous node) must never be shown for a
 *      DIFFERENT node than the one pending. The rows on screen were the previous node's answer, so
 *      they go with the line: the area shows the pending state instead (the choice both apps make —
 *      clear, do not caption).
 *
 *   2. "the composer's loading state has some text and a box with the dashed border … the other
 *      sections just have the spinner with no text or a box." While a run is pending the results
 *      area shows ONLY the app's standard spinner (the same `[data-testid=compose-spinner]` element
 *      the rest of the app loads with, which is `.spinner`), no sentence and no dashed box — and the
 *      results region's height does not change between the two states.
 *
 * Both journeys are fast on purpose: the pending state is the RUN'S, not a delay (there is no timer
 * anywhere), so even a 0.1 s engine answer commits the spinner and the empty line first. The whole
 * switch is recorded with a MutationObserver, so "never" means every DOM state, not a lucky sample.
 */

import { expect, test, type Page } from "@playwright/test";

const STEP_TIMEOUT = 240_000;
const EXAMPLE = "cms125-workspace";
const ENTRY = "reports_with_demographics";
const REPORTS = "MeasureReportPopulations";

/** A `patients` View over the loaded dataset — the entry Query joins the reports to it. */
const STARTER_PATIENTS = {
  kind: "view" as const,
  label: "patients",
  resource: "https://example.org/ViewDefinition/patients",
  source: "dataset" as const,
  viewDefinition: {
    name: "patients",
    resource: "Patient",
    select: [
      {
        column: [
          { name: "patient_id", path: "id", type: "string" },
          { name: "patient_ref", path: "'Patient/' + id", type: "string" },
          { name: "family", path: "name.first().family", type: "string" },
          { name: "birth_date", path: "birthDate", type: "date" },
        ],
      },
    ],
  },
};
const ENTRY_SQL = (reports: string) => `SELECT r.patient_id, r.numerator, p.family
FROM "${reports}" AS r
LEFT JOIN "patients" AS p ON p.patient_id = r.patient_id`;

/** What the DOM said at one instant: the line, the run's identities, and the pending state's own DOM. */
interface Sample {
  text: string;
  target: string | null;
  pending: string | null;
  pendingNode: string | null;
  spinner: number;
  spinnerLabel: string | null;
  /** Any dashed-box hint in the node results (the composer's old loading box, or the settled 0-row hint). */
  hint: number;
  /** The pager and the footer row that holds it with the run's statistics (owner batch 6). */
  pager: number;
  footer: number;
  /**
   * The footer's TOP BORDER, as the browser computes it (`0px none` when it draws no line; owner batch
   * 8, 2026-12-05: the divider under the spinner). "absent" when there is no footer element at all.
   */
  footerLine: string;
  /** The results console's own frame, which must not change between loading and loaded. */
  consoleHeight: number;
  rows: number;
}

const samples = (page: Page) =>
  page.evaluate(() => (window as unknown as { __pendingProbe: { samples: Sample[] } }).__pendingProbe.samples);

/** Record every DOM state (a MutationObserver, so nothing is missed between two awaits). */
async function watch(page: Page): Promise<void> {
  await page.evaluate(() => {
    const w = window as unknown as { __pendingProbe?: { samples: Sample[] } };
    w.__pendingProbe = { samples: [] };
    const read = () => {
      const list = w.__pendingProbe;
      if (!list) return;
      const line = document.querySelector('[data-testid="compose-status-line"]');
      const status = document.querySelector('[data-testid="compose-status"]');
      const consoleEl = document.querySelector('[data-testid="results-console"]');
      const spinner = document.querySelector('[data-testid="compose-spinner"]');
      const node = document.querySelector('[data-testid="console-node-results"]');
      const sample: Sample = {
        text: line?.textContent ?? "",
        target: status?.getAttribute("data-target") ?? null,
        pending: status?.getAttribute("data-pending") ?? null,
        pendingNode: status?.getAttribute("data-pending-node") ?? null,
        spinner: spinner ? 1 : 0,
        spinnerLabel: spinner?.getAttribute("aria-label") ?? null,
        hint: node ? node.querySelectorAll(".compose-empty-hint").length : 0,
        // The pager and its footer (owner batch 6): a node that has not landed has neither — nothing to
        // page and no size to state — so the pending state cannot keep the previous node's footer.
        pager: node ? node.querySelectorAll('[data-testid="output-table-pager"]').length : 0,
        footer: node ? node.querySelectorAll('[data-testid="output-table-footer"]').length : 0,
        // Owner batch 8 (2026-12-05): the divider under the spinner is the footer's top border — read it
        // as the browser computes it, so "no divider" is a fact about what is on screen.
        footerLine: (() => {
          const footer = node?.querySelector('[data-testid="output-table-footer"]');
          if (!footer) return "absent";
          const cs = getComputedStyle(footer);
          return `${cs.borderTopWidth} ${cs.borderTopStyle}`;
        })(),
        consoleHeight: consoleEl ? Math.round(consoleEl.getBoundingClientRect().height) : -1,
        rows: document.querySelectorAll('[data-testid="output-table"] tbody tr').length,
      };
      const last = list.samples[list.samples.length - 1];
      if (last && JSON.stringify(last) === JSON.stringify(sample)) return;
      list.samples.push(sample);
    };
    read();
    new MutationObserver(read).observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true,
      attributes: true,
    });
  });
}

/** Load the CMS125 example and give the canvas a second node, then open the entry Query. */
async function openTwoNodeWorkspace(page: Page): Promise<void> {
  test.setTimeout(900_000);
  await page.goto(`/?example=${EXAMPLE}`);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await expect(page.getByTestId("status-note")).toContainText(`loaded example ${EXAMPLE}`, { timeout: 300_000 });
  await page.click("[data-testid=nav-toggle-views]").catch(() => {});
  await page.getByTestId("sqlquery-add").waitFor({ timeout: 30_000 });
  // Picking a row opens the pane, which publishes its document hooks.
  await page.locator('[data-testid^="sqlquery-tab-view-"]').first().click();
  await page.getByTestId("sqlquery-pane").waitFor({ timeout: 30_000 });
  const reportsLabel = await page.evaluate(() => {
    const w = window as unknown as { __crComposeDocument?: () => string };
    if (!w.__crComposeDocument) throw new Error("the pane has not published its document hooks");
    const doc = JSON.parse(w.__crComposeDocument()) as {
      nodes: Array<{ kind: string; label: string; source?: string; viewDefinition?: { resource?: string } }>;
    };
    const reports = doc.nodes.find(
      (n) => n.kind === "view" && (n.source === "measureReports" || n.viewDefinition?.resource === "MeasureReport"),
    );
    if (!reports) throw new Error("this workspace has no View over the CQL output");
    return reports.label;
  });
  await page.evaluate(
    ({ patients, query }) => {
      const w = window as unknown as { __crComposeSetDocument?: (next: string) => void; __crComposeDocument?: () => string };
      if (!w.__crComposeSetDocument || !w.__crComposeDocument) throw new Error("the pane has not published its document hooks");
      const doc = JSON.parse(w.__crComposeDocument()) as { nodes: Array<{ label: string }> };
      if (!doc.nodes.some((n) => n.label === patients.label)) doc.nodes.push(patients as never);
      if (!doc.nodes.some((n) => n.label === query.label)) doc.nodes.push(query as never);
      w.__crComposeSetDocument(`${JSON.stringify(doc, null, 2)}\n`);
    },
    {
      patients: STARTER_PATIENTS,
      query: {
        kind: "query",
        label: ENTRY,
        resource: `https://example.org/SQLQuery/${ENTRY}`,
        sql: ENTRY_SQL(reportsLabel),
        dependsOn: [reportsLabel, STARTER_PATIENTS.label],
      },
    },
  );
  await page.getByTestId(`sqlquery-tab-query-${ENTRY}`).click();
  await expect(page.getByTestId("compose-status")).toHaveAttribute("data-target", ENTRY, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("compose-status-line")).toContainText("ran", { timeout: STEP_TIMEOUT });
  // 66 rows, PAGED (owner batch 5, 2026-12-05): page 1 shows the first 10, the pager names all 66.
  await expect(page.getByTestId("output-table").locator("tbody tr")).toHaveCount(10, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("output-table-range")).toHaveText("1–10 of 66", { timeout: STEP_TIMEOUT });
}

test("switching nodes never shows the previous node's status line", async ({ page }) => {
  await openTwoNodeWorkspace(page);
  await watch(page);
  // The switch: the Query's rows are on screen and its line names it; the View is now the pending run.
  await page.getByTestId(`sqlquery-tab-view-${REPORTS}`).click();
  await expect(page.getByTestId("compose-status")).toHaveAttribute("data-target", REPORTS, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("compose-status-line")).toContainText("ran", { timeout: STEP_TIMEOUT });
  const seen = await samples(page);
  const pending = seen.filter((s) => s.pending === "true");
  expect(pending.length, `no pending state was recorded: ${JSON.stringify(seen)}`).toBeGreaterThan(0);
  // The pending window says WHICH node is coming, and its line says nothing at all — never the Query's.
  for (const s of pending) {
    expect(s.pendingNode).toBe(REPORTS);
    expect(s.text).toBe("");
    // The previous node's rows are cleared with the line (the choice: clear, do not caption).
    expect(s.rows).toBe(0);
    // …and so is its footer's content: a run that has not landed has nothing to page and no size to
    // state. The footer ROW stays — it holds the empty line and `data-pending-node`, and since owner
    // batch 8 it draws no line either, so the pending state is the spinner alone — without a pager.
    expect(s.pager).toBe(0);
    expect(s.footer).toBe(1);
  }
  // And at no instant AFTER the switch began did the line carry the node the user left. Before the
  // click the line legitimately names the Query — that is the state being left.
  const from = seen.findIndex((s) => s.pending === "true");
  expect(from, `no pending state was recorded: ${JSON.stringify(seen)}`).toBeGreaterThanOrEqual(0);
  for (const s of seen.slice(from)) {
    if (s.pending === "true") expect(s.text).toBe("");
    else expect(s.text).not.toContain(ENTRY);
  }
  // The settled state names the node that ran.
  const settled = seen.filter((s) => s.pending === "false" && s.target === REPORTS);
  expect(settled.some((s) => s.text.startsWith(`View ${REPORTS} ·`)), JSON.stringify(seen.slice(-4))).toBe(true);
  // …and it is a row-bearing result again, so its footer carries the pager with its statistics
  // (owner batch 6: one footer row, both facts).
  const last = seen[seen.length - 1];
  expect(last.pager, `the settled footer has no pager: ${JSON.stringify(last)}`).toBe(1);
  expect(last.footer).toBe(1);
});

test("a pending run is the app's own spinner, with no sentence and no dashed box", async ({ page }) => {
  await openTwoNodeWorkspace(page);
  await watch(page);
  await page.getByTestId(`sqlquery-tab-view-${REPORTS}`).click();
  await expect(page.getByTestId("compose-status")).toHaveAttribute("data-target", REPORTS, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("compose-status-line")).toContainText("ran", { timeout: STEP_TIMEOUT });
  const seen = await samples(page);
  const pending = seen.filter((s) => s.pending === "true");
  expect(pending.length, `no pending state was recorded: ${JSON.stringify(seen)}`).toBeGreaterThan(0);
  for (const s of pending) {
    expect(s.spinner).toBe(1);
    // The spinner IS the state: it carries the run's name for assistive tech, it does not print it.
    expect(s.spinnerLabel).toBe(`Running View ${REPORTS}…`);
    expect(s.hint).toBe(0);
    // No pager and no statistics for a node that has not landed (owner batch 6 keeps that rule).
    expect(s.pager).toBe(0);
  }
  // The results region's frame is the same height loading and loaded: nothing jumps.
  const frame = new Set(seen.map((s) => s.consoleHeight));
  expect([...frame], `the results frame changed height: ${JSON.stringify(seen)}`).toHaveLength(1);
  // And the settled table is back to the settled state's own chrome (the 0-row hint is not the spinner).
  expect(seen[seen.length - 1].spinner).toBe(0);
});

/**
 * Owner batch 8 (2026-12-05): "when a view/query is loading, there is a divider that shows below the
 * spinner. can we drop the divider?" The divider WAS the shared results footer's top border, drawn in
 * the pending state with nothing in it: a run that has not answered has no pager and no statistics, so
 * the only thing its footer could put on screen was the line of an empty row.
 *
 * The pending state is now the spinner alone: the footer element is still there (it is the run signal —
 * `compose-status`, `data-run-seq`, `data-pending`, `data-pending-node` — and it holds the results
 * area's height steady), but it draws no line. The moment the run lands, the footer is back with its
 * border, the pager and the run's statistics.
 */
test("a pending run draws no divider under the spinner, and the landed footer has its line back (owner batch 8)", async ({ page }) => {
  await openTwoNodeWorkspace(page);
  await watch(page);
  // The switch makes the View the pending run: the Query's rows and line are gone the moment it starts.
  await page.getByTestId(`sqlquery-tab-view-${REPORTS}`).click();
  await expect(page.getByTestId("compose-status")).toHaveAttribute("data-target", REPORTS, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("compose-status-line")).toContainText("ran", { timeout: STEP_TIMEOUT });
  const seen = await samples(page);
  const pending = seen.filter((s) => s.pending === "true");
  expect(pending.length, `no pending state was recorded: ${JSON.stringify(seen)}`).toBeGreaterThan(0);
  for (const s of pending) {
    // NO DIVIDER: the footer, when it is there at all, draws no top border — and there is no pager.
    expect(s.footerLine, `the pending state drew a divider under the spinner: ${JSON.stringify(s)}`).toMatch(/^0(px)?\b/);
    expect(s.pager, `a pending run has nothing to page: ${JSON.stringify(s)}`).toBe(0);
    // The spinner is still the state, and its line says nothing (owner batch 4's rule is untouched).
    expect(s.spinner).toBe(1);
    expect(s.text).toBe("");
  }
  // …and it lands: the same footer element now draws its line, with the pager and the run's statistics.
  const landed = seen[seen.length - 1];
  expect(landed.pending, `the run never landed: ${JSON.stringify(seen.slice(-3))}`).toBe("false");
  expect(landed.footer, JSON.stringify(landed)).toBe(1);
  expect(landed.footerLine, `the landed footer has no line: ${JSON.stringify(landed)}`).not.toMatch(/^0(px)?\b/);
  expect(landed.pager, `the landed footer has no pager: ${JSON.stringify(landed)}`).toBe(1);
  expect(landed.text).toMatch(/^View \w+ · \d+ rows · ran [\d.]+ s$/);
  // The footer is ONE row: the pager and the statistics share it (owner batch 6's layout, still true).
  const footer = page.getByTestId("output-table-footer");
  await expect(footer.getByTestId("output-table-pager")).toHaveCount(1);
  await expect(footer.getByTestId("compose-status-line")).toHaveText(/· \d+ rows · ran [\d.]+ s$/);
});
