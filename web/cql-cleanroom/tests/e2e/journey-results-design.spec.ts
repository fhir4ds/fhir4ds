/**
 * OWNER BATCH 8, 2026-12-05 — two owner rulings about how a result LOOKS, across every section:
 *
 *   A. "for the results, across all sections, what should happen when there are 0 rows? i think it
 *      should be simple. we don't need any boxes with a dashed border. and the text should be simple."
 *      → an empty result is ONE short muted line where the table would be, in one vocabulary:
 *        `Not run yet.` · `No <ResourceType> records in this dataset.` · `No matching rows.` ·
 *        `No patients in this evaluation.` The footer still states the run (`… · 0 rows · ran …`) with
 *        no pager, so an empty result looks like a result.
 *
 *   B. "i feel like the font for the view/query output is different from the other sections. can we
 *      align them?" → the node results table ADOPTS the console's own table typography (the console is
 *      unchanged). This journey compares the COMPUTED styles of a cell and a header cell in each, so
 *      "aligned" is a fact about the browser, not about a stylesheet.
 *
 * Both use the "Analytics on FHIR Demo" workspace: it carries the console's own CQL/MeasureReport tables
 * AND the canvas's node results in one page, and it answers two different zero-row states without any
 * network (no `remoteData`; `device_exposure` and `measurement` read no concept map).
 */

import { expect, test, type Page } from "@playwright/test";
import { relayTerminologyMap } from "./terminologyServer";

const STEP_TIMEOUT = 240_000;
const EXAMPLE = "analytics-on-fhir-demo";
/** The node the workspace opens on: 66 rows, no concept map, no network. */
const DEFAULT_NODE = "MeasureReportPopulations";
// No node this journey runs needs the pinned concept map; the relay installs nothing unless asked.
test.beforeEach(async ({ page }) => {
  await relayTerminologyMap(page);
});

const status = (page: Page) => page.getByTestId("compose-status");
const line = (page: Page) => page.getByTestId("compose-status-line");
const note = (page: Page) => page.getByTestId("status-note");
const row = (page: Page, kind: "view" | "query", label: string) => page.getByTestId(`sqlquery-tab-${kind}-${label}`);

async function openDrawer(page: Page, section: string): Promise<void> {
  await page.click(`[data-testid=nav-toggle-${section}]`);
  await expect(page.getByTestId("nav-rail")).toBeVisible();
}

async function openExample(page: Page, url = `/?example=${EXAMPLE}`): Promise<void> {
  test.setTimeout(900_000);
  await page.goto(url);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await expect(note(page)).toContainText(`loaded example ${EXAMPLE}`, { timeout: 300_000 });
}

async function runNode(page: Page, kind: "view" | "query", label: string): Promise<string | null> {
  await openDrawer(page, "views");
  await row(page, kind, label).click();
  await expect(status(page)).toHaveAttribute("data-target", label, { timeout: STEP_TIMEOUT });
  await expect(status(page)).toHaveAttribute("data-running", "false", { timeout: STEP_TIMEOUT });
  return status(page).getAttribute("data-status");
}

/**
 * Every element of the results area whose computed border is DASHED, by class — the owner's "no boxes
 * with a dashed border" read off the DOM instead of trusted from a stylesheet.
 */
async function dashedElements(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const root = document.querySelector('[data-testid="console-node-results"]') ?? document.body;
    const out: string[] = [];
    for (const el of [root, ...root.querySelectorAll("*")]) {
      const cs = getComputedStyle(el as Element);
      for (const side of ["Top", "Right", "Bottom", "Left"] as const) {
        if (cs[`border${side}Style`] === "dashed" && parseFloat(cs[`border${side}Width`]) > 0) {
          out.push(`${(el as Element).tagName.toLowerCase()}.${(el as Element).className}`);
          break;
        }
      }
    }
    return out;
  });
}

/** A cell's typography, as the browser computes it (`missing` names the selector when it is absent). */
async function cellStyle(page: Page, selector: string): Promise<{ missing: string | null; values: Record<string, string> }> {
  return page.evaluate((sel): { missing: string | null; values: Record<string, string> } => {
    const cell = document.querySelector(sel);
    if (!cell) return { missing: sel, values: {} };
    const cs = getComputedStyle(cell);
    return { missing: null, values: {
      fontFamily: cs.fontFamily,
      fontSize: cs.fontSize,
      fontStyle: cs.fontStyle,
      fontWeight: cs.fontWeight,
      lineHeight: cs.lineHeight,
      paddingTop: cs.paddingTop,
      paddingRight: cs.paddingRight,
      paddingBottom: cs.paddingBottom,
      paddingLeft: cs.paddingLeft,
      textAlign: cs.textAlign,
      whiteSpace: cs.whiteSpace,
      borderTopWidth: cs.borderTopWidth,
      borderTopStyle: cs.borderTopStyle,
    } };
  }, selector);
}

test("A: a zero-row answer is ONE simple line, and the run still states 0 rows with no pager", async ({ page }) => {
  await openExample(page);
  await expect(line(page)).toContainText("ran", { timeout: STEP_TIMEOUT });

  // (1) The dataset genuinely lacks the data the node reads: the line names the missing type, once.
  expect(await runNode(page, "query", "device_exposure")).toBe("ok");
  await expect(line(page)).toHaveText(/^Query device_exposure · 0 rows · ran [\d.]+ s$/, { timeout: STEP_TIMEOUT });
  const reason = page.getByTestId("empty-result-reason");
  await expect(reason).toHaveText("No DeviceUsage records in this dataset.");
  // The footer is still a footer: the run's statistics, and NO pager (nothing to page).
  const footer = page.getByTestId("output-table-footer");
  await expect(footer.getByTestId("compose-status-line")).toContainText("Query device_exposure · 0 rows · ran");
  await expect(footer.getByTestId("output-table-pager")).toHaveCount(0);
  // An empty answer is not a complaint and not a box.
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);
  await expect(page.getByTestId("empty-hint")).toHaveCSS("border-top-style", "none");
  await expect(page.getByTestId("empty-hint")).toHaveCSS("border-bottom-style", "none");
  expect(await dashedElements(page), "a dashed border is rendered in the results area").toEqual([]);

  // (2) The inputs are there and nothing matched: the line says exactly that. `death` reads Patient (66
  // rows loaded) and joins nothing that matches — no concept map, so no network.
  expect(await runNode(page, "query", "death")).toBe("ok");
  await expect(line(page)).toHaveText(/^Query death · 0 rows · ran [\d.]+ s$/, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("empty-result-reason")).toHaveText("No matching rows.");
  await expect(page.getByTestId("empty-hint")).toHaveCSS("border-top-width", "0px");
  expect(await dashedElements(page)).toEqual([]);

  // (3) A populated node shows rows and therefore NO empty line at all.
  expect(await runNode(page, "view", DEFAULT_NODE)).toBe("ok");
  await expect(page.getByTestId("empty-hint")).toHaveCount(0);
  await expect(page.getByTestId("output-table-pager")).toHaveCount(1);
});

test("B: the node results table is the console's table typography, cell for cell", async ({ page }) => {
  // Both tables in ONE page: the demo opens on a node whose 66 rows are on screen (the node results
  // table), and the CQL side has a Measure whose own console tab draws the measure table
  // (`.results-table`, the table this app has always rendered).
  await openExample(page);
  await expect(line(page)).toContainText(`View ${DEFAULT_NODE} · 66 rows · ran`, { timeout: STEP_TIMEOUT });
  await page.waitForSelector('[data-testid="output-table"] tbody td', { timeout: STEP_TIMEOUT });
  const nodeCell = await cellStyle(page, '[data-testid="output-table"] tbody td');
  const nodeHead = await cellStyle(page, '[data-testid="output-table"] thead th');

  await page.click("[data-testid=nav-toggle-config]");
  await page.locator("[data-testid^=nav-item-measure-]").first().click();
  await page.waitForSelector("[data-testid=console-tab-mr]", { timeout: STEP_TIMEOUT });
  await page.click("[data-testid=console-tab-mr]");
  await page.waitForSelector('[data-testid="mr-table"] tbody td', { timeout: STEP_TIMEOUT });
  const consoleCell = await cellStyle(page, '[data-testid="mr-table"] tbody td');
  const consoleHead = await cellStyle(page, '[data-testid="mr-table"] thead th');

  expect(nodeCell.missing, "the node results table has no cells").toBeNull();
  expect(consoleCell.missing, "the console's own table has no cells").toBeNull();
  const keys = ["fontFamily", "fontSize", "fontStyle", "fontWeight", "lineHeight", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft", "textAlign", "whiteSpace", "borderTopWidth", "borderTopStyle"];
  expect(Object.keys(nodeCell.values).sort()).toEqual(keys.slice().sort());
  for (const key of keys) {
    expect(nodeCell.values[key], `cell ${key}: node "${nodeCell.values[key]}" vs console "${consoleCell.values[key]}"`).toBe(consoleCell.values[key]);
  }
  expect(nodeHead.missing, "the node results table has no header").toBeNull();
  expect(consoleHead.missing, "the console's own table has no header").toBeNull();
  for (const key of keys) {
    expect(nodeHead.values[key], `header ${key}: node "${nodeHead.values[key]}" vs console "${consoleHead.values[key]}"`).toBe(consoleHead.values[key]);
  }
});
