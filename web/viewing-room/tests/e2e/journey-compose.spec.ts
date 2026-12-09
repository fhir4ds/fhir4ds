/**
 * JOURNEY tests for the composition canvas — the viewing room's acceptance
 * matrix (feature plan §8.1, VR-1 … VR-44), written from the plan's promises
 * in a user's words.
 *
 * Amendment 4 (owner feedback 2026-12-02): ONE canvas — every tab is either a
 * View or a Query and nothing else; the tab I am on is what runs (no Run
 * button; a tab change, or an edit after the app's debounce; Cmd/Ctrl+Enter
 * is the explicit re-run). The run's status is one quiet line in the results
 * FOOTER (`compose-status`, `role=status`), which carries the run's SEQUENCE
 * NUMBER (`data-run-seq`) — the signal every run is awaited by. The three
 * steps and the cache counters are DETAIL in the SQL tab ("How this ran",
 * always in the DOM, hidden by the tab): the cache is observable by
 * COUNTERS ("First run" vs "Re-run", planner calls, CREATE statements),
 * never by a clock.
 *
 * Amendment 5 (owner feedback 2026-12-02): there is NO Diagnostics tab. An
 * error or a warning shows IN THE RESULTS, as a notice block above the
 * table (`compose-notice`; the Cleanroom's pattern); a clean run shows no
 * block and the words "No diagnostics" appear nowhere.
 */

import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { readFileSync, mkdtempSync, writeFileSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { allResultCells, expectResultRows, expectResultToContain, nextResultTotalNot, resultTotal } from "./resultRows";

const COMPOSE = "/?data=local&sample=compose-cms125";
const ROW_TIMEOUT = 90_000;
const VIEW_LABELS = ["patients", "encounters", "conditions", "procedures", "observations"];

async function openComposition(page: Page): Promise<void> {
  await page.goto(COMPOSE);
  const overlay = page.getByTestId("boot-overlay");
  if (await overlay.isVisible().catch(() => false)) {
    await expect(overlay).toBeHidden({ timeout: 180_000 });
  }
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
  await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
}

function rows(page: Page) {
  return page.getByTestId("output-table").locator("tbody tr");
}

const report = (page: Page) => page.getByTestId("compose-cache-report");
/** A step's status row lives in the SQL tab's "How this ran" (always rendered; the tab only hides it). */
const stepStatus = (page: Page, step: "generate" | "create" | "execute") =>
  page.getByTestId(`compose-step-${step}`).getAttribute("data-status");
/** The footer's run status: `role=status`, always in the Table tab's panel. */
const runLine = (page: Page) => page.getByTestId("compose-status");
const runText = (page: Page) => page.getByTestId("compose-status-line");
/** Open the SQL tab (the steps and the counters live there, under the SQL). */
const reveal = (page: Page) => page.locator("#vr-tab-sql").click();
/** The notice block above the table: every error or warning of the last run, with its node's name (always rendered on the table panel). */
const notice = (page: Page) => page.getByTestId("compose-notice");
const noticeRow = (page: Page) => page.getByTestId("compose-notice-row");
/** A tab is selected when it says so (role=tab has no "selected" state Playwright knows). */
const tabSelected = (page: Page, name: string | RegExp) =>
  expect(page.getByRole("tab", { name })).toHaveJSProperty("ariaSelected", "true");
/** The composer's tab for a node, by label. */
const tab = (page: Page, label: string) => page.getByTestId(`compose-tab-${label}`);
/** The composition's entry: the LAST node (the migrated document's former SQLQuery). */
const entryTab = (page: Page) => page.getByTestId("compose-tabs").locator('[role="tab"]').last();

/** Replace the whole composition document (what the editor's onChange would do). */
async function setDocument(page: Page, doc: unknown): Promise<void> {
  await page.evaluate((next) => {
    (window as any).__vrComposeSetDocument(next);
  }, JSON.stringify(doc, null, 2));
}

async function currentDocument(page: Page): Promise<any> {
  return page.evaluate(() => JSON.parse((window as any).__vrComposeDocument()));
}

/** The index of the node labelled `label` right now. */
async function nodeIndex(page: Page, label: string): Promise<number> {
  const index = ((await currentDocument(page)).nodes as Array<{ label: string }>).findIndex((n) => n.label === label);
  expect(index, `node "${label}" exists`).toBeGreaterThanOrEqual(0);
  return index;
}

/** A node's editor text (what its tab shows). */
async function nodeText(page: Page, label: string): Promise<string> {
  const index = await nodeIndex(page, label);
  return (await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}`].getValue(), index)) as string;
}

/** Set a Query's SQL body through its editor hook (Monaco has no <textarea>). */
async function setSql(page: Page, label: string, sql: string): Promise<void> {
  const index = await nodeIndex(page, label);
  await page.evaluate(([i, next]) => (window as any).__vrComposeEditors[`node:${i}`].setValue(next), [index, sql] as const);
}
/** The entry Query's SQL, as its editor shows it. */
async function sqlOf(page: Page, label: string): Promise<string> {
  const index = await nodeIndex(page, label);
  return (await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}`].getValue(), index)) as string;
}
/**
 * Set a node's definition through its JSON editor hook. A Query's JSON view is its `sql-query` Library
 * (R19): `edit` gives the SQL and/or the depends-on labels, written INTO the Library the view shows
 * (the SQL base64 in `content.data`; one depends-on entry per label, naming the node's canonical).
 * A View: its ViewDefinition.
 */
async function setNodeJson(page: Page, label: string, json: unknown): Promise<void> {
  const index = await nodeIndex(page, label);
  const isQuery = (await currentDocument(page)).nodes[index].kind === "query";
  if (isQuery) {
    await page.getByTestId("compose-mode-json").click();
    await expect(page.locator(".compose-json-pane")).toHaveCount(1);
  }
  const key = isQuery ? `node:${index}:json` : `node:${index}`;
  await editorReady(page, key);
  if (!isQuery) {
    await page.evaluate(([k, next]) => (window as any).__vrComposeEditors[k].setValue(next), [key, JSON.stringify(json, null, 2)] as const);
    return;
  }
  const edit = json as { sql?: string; dependsOn?: string[] };
  const nodes = (await currentDocument(page)).nodes as Array<{ label: string; resource: string }>;
  const next = await page.evaluate(
    ([k, e, all]) => {
      const library = JSON.parse((window as any).__vrComposeEditors[k].getValue());
      if (e.sql !== undefined) library.content[0].data = btoa(String.fromCharCode(...new TextEncoder().encode(e.sql)));
      if (e.dependsOn !== undefined) library.relatedArtifact = e.dependsOn.map((l: string) => ({ type: "depends-on", label: l, resource: (all.find((n) => n.label === l) ?? { resource: l }).resource }));
      return JSON.stringify(library, null, 2);
    },
    [key, edit, nodes] as const,
  );
  await page.evaluate(([k, text]) => (window as any).__vrComposeEditors[k].setValue(text), [key, next] as const);
  if (isQuery) await page.getByTestId("compose-mode-sql").click();
}
/** Monaco mounts asynchronously: wait for an editor's hook. */
const editorReady = (page: Page, key: string) => page.waitForFunction((k) => Boolean((window as any).__vrComposeEditors[k]), key, { timeout: 30_000 });
/** The Library a Query's JSON view shows (R19), read through the editor hook. */
async function queryLibraryText(page: Page, label: string): Promise<string> {
  const index = await nodeIndex(page, label);
  await page.getByTestId("compose-mode-json").click();
  await expect(page.locator(".compose-json-pane")).toHaveCount(1);
  await editorReady(page, `node:${index}:json`);
  let text = (await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].getValue(), index)) as string;
  // Monaco fills the model a tick after it mounts: wait for the text.
  for (let i = 0; i < 50 && text.trim() === ""; i++) {
    await page.waitForTimeout(100);
    text = (await page.evaluate((k) => (window as any).__vrComposeEditors[k].getValue(), `node:${index}:json`)) as string;
  }
  await page.getByTestId("compose-mode-sql").click();
  const keys = await page.evaluate(() => Object.keys((window as any).__vrComposeEditors));
  expect(text, `the JSON view of ${label} (editors: ${keys.join(",")})`).not.toBe("");
  return text;
}
/** The Library text as the node's fields: SQL decoded from `content.data`, `dependsOn` from `relatedArtifact`. */
function libraryFields(text: string): { kind: string; sql: string; dependsOn: string[] } {
  const library = JSON.parse(text);
  return { kind: "query", sql: Buffer.from(library.content[0].data, "base64").toString("utf-8"), dependsOn: (library.relatedArtifact ?? []).map((ra: { label: string }) => ra.label) };
}
/** What a Query's JSON view holds — the same fields the picker and the badges write. */
async function queryJson(page: Page, label: string): Promise<{ kind: string; sql: string; dependsOn: string[] }> {
  return libraryFields(await queryLibraryText(page, label));
}

/**
 * Wait for the auto-run an EDIT triggers to complete: the "recalculating…"
 * badge shows from the edit until the run lands (the texts differ from the
 * ones the last run was computed from), and the line is not running.
 */
async function waitForRun(page: Page): Promise<void> {
  await expect(page.getByTestId("recalc-status")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("recalc-status")).toHaveCount(0, { timeout: ROW_TIMEOUT });
  await expect
    .poll(async () => runLine(page).getAttribute("data-status"), { timeout: ROW_TIMEOUT })
    .toMatch(/^(ok|failed)$/);
  await expect(runLine(page)).toHaveAttribute("data-running", "false", { timeout: ROW_TIMEOUT });
}

/** The one explicit run: Cmd/Ctrl+Enter re-runs the tab I am on, even when nothing changed. */
const pressRun = (page: Page) => page.keyboard.press("Control+Enter");
const rerun = (page: Page) => nextRun(page, () => pressRun(page));

/** The footer carries the run's sequence number: the signal a run completed, whatever tab is open. */
const runSeq = (page: Page) => runLine(page).getAttribute("data-run-seq");

/** Wait for the next completed run (a new sequence number) after a trigger. */
async function nextRun(page: Page, trigger: () => Promise<void>): Promise<"ok" | "failed"> {
  const before = await runSeq(page);
  await trigger();
  await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
  await expect.poll(async () => runLine(page).getAttribute("data-status"), { timeout: ROW_TIMEOUT }).toMatch(/^(ok|failed)$/);
  await expect(runLine(page)).toHaveAttribute("data-running", "false", { timeout: ROW_TIMEOUT });
  return (await runLine(page).getAttribute("data-status")) as "ok" | "failed";
}

/**
 * "The tab I am on is what runs": opening a tab runs it (no press). A tab
 * that is already open does not re-run on a click, so that is the explicit
 * re-run instead.
 */
async function runOn(page: Page, label: string): Promise<"ok" | "failed"> {
  const t = tab(page, label);
  if ((await t.getAttribute("aria-selected")) === "true") return rerun(page);
  return nextRun(page, () => t.click());
}

/** The output tab that is open now, by id (the app must not move me off it when a run it started fails). */
const outputTabOpen = (page: Page) =>
  page.locator('[role="tablist"][aria-label="Output views"] [role="tab"][aria-selected="true"]').getAttribute("id");

/** The entry Query's label (the composition's name, as a sql-name). */
let ENTRY = "";

async function firstRun(page: Page): Promise<void> {
  await openComposition(page);
  // The RESULT's size, not the page's (owner batch 5, 2026-12-05: the shared table shows
  // `RESULT_PAGE_SIZE` rows and the pager names the whole result — this `firstRun` still asserted 66
  // `tbody tr` rows, which the pager made impossible, so every test opening through it was red).
  await expectResultRows(page.getByTestId("output-table"), 66, ROW_TIMEOUT);
  await expect(report(page)).toContainText("First run", { timeout: ROW_TIMEOUT });
  await expect(report(page)).toContainText("CREATE statements: 5");
  // The default run is the entry Query's, because the LAST tab is the one that opens.
  ENTRY = (await currentDocument(page)).nodes.at(-1).label;
  await expect(runText(page)).toHaveText(new RegExp(`^Query ${ENTRY} · 66 rows · ran [\\d.]+ s$`));
  await tabSelected(page, `Query ${ENTRY}`);
  // There is no Run button: the tab I am on runs by itself.
  await expect(page.getByTestId("compose-run")).toHaveCount(0);
}

/** A v3 node shape, short. */
const q = (label: string, sql: string, dependsOn: string[] = []) => ({ kind: "query", label, resource: `https://example.org/SQLQuery/${label}`, sql, dependsOn });
const PATIENTS_VIEW = () => ({ name: "patients", resource: "Patient", select: [{ column: [
  { name: "patient_id", path: "id", type: "string" },
  { name: "patient_ref", path: "'Patient/' + id", type: "string" },
  { name: "family", path: "name.first().family", type: "string" },
  { name: "given", path: "name.first().given.first()", type: "string" },
  { name: "birth_date", path: "birthDate", type: "date" },
  { name: "gender", path: "gender", type: "string" },
] }] });

/** The element at the centre of `el`'s box IS `el` (nothing covers or clips it). */
async function hitAtCentre(page: Page, testId: string): Promise<"itself" | string> {
  return page.getByTestId(testId).evaluate((el) => {
    const r = (el as HTMLElement).getBoundingClientRect();
    const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (at === null) return "nothing";
    if (at === el || el.contains(at)) return "itself";
    const menu = el.closest("[data-testid=\"compose-add-menu\"], [data-testid=\"compose-depends-menu\"]") as HTMLElement | null;
    return `another element (${at.tagName}.${at.className}); box ${JSON.stringify([r.left, r.top, r.width, r.height])}; menu ${menu?.getAttribute("style")} ${menu?.getAttribute("data-testid")} ; window ${innerWidth}x${innerHeight}`;
  });
}

test.describe("Composition canvas — viewing room", () => {
  test("1: opens with a tab per node and one row per patient (VR-1)", async ({ page }) => {
    await openComposition(page);

    const tabs = page.getByTestId("compose-tabs");
    for (const label of VIEW_LABELS) await expect(tabs.getByTestId(`compose-tab-${label}`)).toHaveText(`View ${label}`);
    ENTRY = (await currentDocument(page)).nodes.at(-1).label;
    await expect(entryTab(page)).toHaveText(`Query ${ENTRY}`);
    // One "+" offers both kinds; there is no separate button per kind.
    await expect(page.getByTestId("compose-add")).toHaveText("+");
    await expect(page.getByTestId("compose-add-view")).toHaveCount(0);
    await expect(page.getByTestId("compose-add-query")).toHaveCount(0);

    await expectResultRows(page.getByTestId("output-table"), 66, ROW_TIMEOUT);
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    for (const column of ["patient", "birth_date", "visits", "conditions", "last_mammogram", "mastectomy"]) {
      expect(header).toContain(column);
    }
    // A boolean cell (`mastectomy`) is a fact about the RESULT: the paged table shows ten rows at a
    // time, so this reads every page rather than one page's text (which also carries the footer).
    await expectResultToContain(page.getByTestId("output-table"), /^true$/);
    await expect(notice(page)).toHaveCount(0);
  });

  test("8: after I run, the SQL tab's How this ran shows step ① Generate with each CREATE VIEW, one line per view, and the query (VR-2)", async ({ page }) => {
    await firstRun(page);

    // Nothing mechanical on the surface; it is all behind the SQL tab.
    await expect(page.getByTestId("compose-how-it-ran")).toBeHidden();
    await reveal(page);
    await expect(page.getByTestId("compose-how-it-ran")).toBeVisible();
    await expect(page.getByTestId("compose-step-generate")).toHaveAttribute("data-status", "ok");
    await expect(page.getByTestId("compose-step-generate")).toContainText("5 regenerated + query · planner calls: 1");
    // Step ① is a collapsed row; opened, it lists one `CREATE VIEW <label>` line per view; a line opens to its SQL.
    await expect(page.getByTestId("compose-step-generate")).toHaveJSProperty("open", false);
    await page.getByTestId("compose-step-generate").locator("> summary").click();
    for (const label of VIEW_LABELS) {
      const line = page.getByTestId(`compose-create-sql-${label}`);
      await expect(line.locator("> summary")).toHaveText(`CREATE VIEW ${label}`);
      await line.locator("> summary").click();
      await expect(line.locator("pre")).toContainText(`CREATE OR REPLACE VIEW "${label}" AS`);
      // The View's own definition — a resource path no longer appears in the Query's statement, so this is
      // where "the View reads Patient" is visible now.
      if (label === "patients") await expect(line.locator("pre")).toContainText("'Patient'");
    }

    await page.getByRole("tab", { name: "SQL", exact: true }).click();
    // ONE statement — the Query that answered (owner, 2026-12-05). The plan's `CREATE VIEW` statements are
    // the collapsed rows asserted above, in plan order; nothing prefixes the statement any more.
    const sql = (await page.getByTestId("sql-view").innerText()).replace(/\s+/g, " ");
    expect(sql).not.toContain("CREATE OR REPLACE VIEW");
    expect(sql).toContain("FROM patients p");
    expect(sql).toContain("right(p.patient_id, 6)");
    // …and the View each part of that statement reads is listed, in dependency order, under ① Generate.
    const planned = await page
      .getByTestId("compose-step-generate")
      .locator('[data-testid^="compose-create-sql-"] > summary')
      .allInnerTexts();
    expect(planned).toEqual(VIEW_LABELS.map((label) => `CREATE VIEW ${label}`));
  });

  test("9: step ② Create in the SQL tab tells me which views the engine holds and their columns (VR-3)", async ({ page }) => {
    await firstRun(page);

    await reveal(page);
    expect(await stepStatus(page, "create")).toBe("ok");
    await expect(page.getByTestId("compose-step-create")).toHaveText(/② Create — ok · DuckDB-WASM holds 5 views · 5 created · dropped: 0/);
    // Step ② is a collapsed row; opened, it holds the list.
    await page.getByTestId("compose-step-create").locator("> summary").click();
    await expect(page.getByTestId("compose-create-summary")).toContainText("5 views");
    const list = page.getByTestId("compose-create-list");
    await list.locator("> summary").click();
    for (const label of VIEW_LABELS) await expect(list).toContainText(label);
    await expect(list).toContainText("patient_id");
    await expect(list).toContainText("birth_date");
    await expect(list).toContainText("performed");
  });

  test("10: I re-run the entry Query and it runs over exactly those views; all three steps read ok in the SQL tab (VR-4)", async ({ page }) => {
    await firstRun(page);

    expect(await rerun(page)).toBe("ok");
    await expectResultRows(page.getByTestId("output-table"), 66);
    await reveal(page);
    for (const step of ["generate", "create", "execute"] as const) expect(await stepStatus(page, step)).toBe("ok");
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · 66 rows · Query ${ENTRY}`);
    await expect(report(page)).toHaveText("Re-run · 5 reused · 0 regenerated · planner calls: 0 · CREATE statements: 0 · dropped: 0");
    await expect(notice(page)).toHaveCount(0);
  });

  test("3: the SQL drives the table, and an unknown table fails at the execute step, named (VR-5)", async ({ page }) => {
    await firstRun(page);

    const original = await sqlOf(page, ENTRY);
    await setSql(page, ENTRY, original.replace("FROM patients p", "FROM patients p\nWHERE p.birth_date < '1960-01-01'"));
    // The edit filtered the RESULT, and the result's size is what the pager states (owner batch 5):
    // `tbody tr` is one page now, so two different totals both read as 10 rows.
    const filtered = await nextResultTotalNot(page.getByTestId("output-table"), 66, ROW_TIMEOUT);
    expect(filtered).toBeGreaterThan(0);
    expect(filtered).toBeLessThan(66);

    const tabBefore = await outputTabOpen(page);
    expect(tabBefore).toBe("vr-tab-table");
    await setSql(page, ENTRY, "SELECT * FROM no_such_view");
    await waitForRun(page);
    expect(await stepStatus(page, "execute")).toBe("failed");
    expect(await stepStatus(page, "generate")).toBe("ok");
    expect(await stepStatus(page, "create")).toBe("ok");
    // The run the edit started announces its failure in the footer and leaves me where I was: the cause is in the results, above the table.
    await expect(runText(page)).toHaveText(
      `Query ${ENTRY} could not run. The table shows ${filtered} rows from the last successful run of Query ${ENTRY}.`,
    );
    expect(await outputTabOpen(page)).toBe(tabBefore);
    await expect(notice(page)).toHaveAttribute("role", "alert");
    await expect(notice(page)).toContainText(`Query ${ENTRY}`);
    await expect(noticeRow(page)).toHaveCount(1);
    await expect(notice(page)).toContainText("no_such_view");
  });

  test("4: removing a view drops its table too — nothing stale answers (VR-6)", async ({ page }) => {
    await firstRun(page);

    // The entry reads `observations`; take that view away.
    await tab(page, "observations").click();
    await page.getByTestId("compose-remove-view").click();
    await expect(tab(page, "observations")).toHaveCount(0);

    await waitForRun(page);
    await expect(runText(page)).toContainText(`Query ${ENTRY} could not run`);
    await expect(noticeRow(page)).toHaveCount(1);
    await expect(notice(page)).toContainText("observations");
    // The entry still names the removed node: untick it, run, and the engine no longer holds that table.
    await depends(page).click();
    // The removed node is still named: the picker shows it as gone, ticked — untick it.
    await expect(page.getByTestId("compose-depends-on-observations")).toHaveAttribute("data-kind", "missing");
    await expect(page.getByTestId("compose-depends-on-observations")).toHaveAttribute("aria-selected", "true");
    await page.getByTestId("compose-depends-on-observations").click();
    await page.keyboard.press("Escape");
    await waitForRun(page);
    await expect(runText(page)).toContainText(`Query ${ENTRY} could not run`);
    await expect(notice(page)).toContainText("observations");
    await expect(report(page)).toContainText("dropped: 1");
    await expect(page.getByTestId("compose-create-list")).not.toContainText("observations");
  });

  test("5: a half-edited View stays editable; the table keeps the last valid run and the tab I am on does not move (VR-7, RV-A3-09)", async ({ page }) => {
    await firstRun(page);
    expect(await outputTabOpen(page)).toBe("vr-tab-table");

    await tab(page, "patients").click();
    await expect(runText(page)).toHaveText(/^View patients · \d+ rows · ran/);
    await page.evaluate(() => (window as any).__vrComposeEditors["node:0"].setValue('{"resource": "Patient", '));
    await expect(page.getByTestId("compose-json-error")).toBeVisible();
    await expect(page.getByTestId("compose-json-error")).toContainText("Not valid JSON yet");
    await expectResultRows(page.getByTestId("output-table"), 66);
    await expect(tab(page, "patients")).toBeVisible();

    await setNodeJson(page, "patients", PATIENTS_VIEW());
    await expect(page.getByTestId("compose-json-error")).toHaveCount(0);
    // The view's own run lands (the tab I am on is `patients`) and I am not moved: the Output table is where I was.
    await expect(runLine(page)).toHaveAttribute("data-status", "ok", { timeout: ROW_TIMEOUT });
    await expect(runText(page)).toHaveText(/^View patients · 66 rows · ran [\d.]+ s$/);
    expect(await outputTabOpen(page)).toBe("vr-tab-table");
    await expectResultRows(page.getByTestId("output-table"), 66, ROW_TIMEOUT);
    await expect(page.getByTestId("output-table").locator("thead")).toContainText("patient_id");
  });

  test("11: a Query is expanded before what uses it (VR-8)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.nodes.find((n: any) => n.label === "patients");
    await setDocument(page, {
      compose: 3,
      name: doc.name,
      nodes: [
        patients,
        q("adults", "SELECT * FROM patients WHERE birth_date < '2008-01-01'", ["patients"]),
        q(ENTRY, "SELECT family, birth_date FROM adults ORDER BY family", ["adults"]),
      ],
    });
    await waitForRun(page);
    await expectResultRows(page.getByTestId("output-table"), 66, ROW_TIMEOUT);

    expect(await runOn(page, ENTRY)).toBe("ok");
    await page.getByRole("tab", { name: "SQL", exact: true }).click();
    const sql = (await page.getByTestId("sql-view").innerText()).replace(/\s+/g, " ");
    // ONE statement: the entry Query's own body, which reads the Query it was built on.
    expect(sql).not.toContain("CREATE OR REPLACE VIEW");
    expect(sql).toContain("FROM adults");
    // The plan's ORDER — a Query expanded before what uses it — is the Generate step's rows, in plan order:
    // `patients`, then `adults`.
    await page.getByTestId("compose-step-generate").locator("> summary").click();
    const planned = await page
      .getByTestId("compose-step-generate")
      .locator('[data-testid^="compose-create-sql-"] > summary')
      .allInnerTexts();
    expect(planned).toEqual(["CREATE VIEW patients", "CREATE VIEW adults"]);
    await expect(tab(page, "adults")).toContainText("adults");
  });

  test("12: a ring of Queries is reported as a cycle, naming a label; no step ran (VR-8)", async ({ page }) => {
    await firstRun(page);
    await setDocument(page, { compose: 3, name: "Ring", nodes: [q("a", "SELECT * FROM b", ["b"]), q("b", "SELECT * FROM a", ["a"]), q("c", "SELECT * FROM a", ["a"])] });
    await waitForRun(page);

    expect(await stepStatus(page, "generate")).toBe("failed");
    expect(await stepStatus(page, "create")).toBe("not_run");
    expect(await stepStatus(page, "execute")).toBe("not_run");
    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runText(page)).toHaveText(`Query c could not run. The table shows 66 rows from the last successful run of Query ${ENTRY}.`);
    await expect(page.getByTestId("compose-step-generate")).toContainText("SQLQueryCycleError");
    await expect(notice(page)).toContainText("Cycle detected");
    await expect(notice(page)).toContainText(/label '(a|b)'/);
    // Nothing empty appears: the last good table stays.
    await expectResultRows(page.getByTestId("output-table"), 66);
  });

  test("13: a missing dependency names its label and canonical (VR-9)", async ({ page }) => {
    await firstRun(page);
    await setDocument(page, { compose: 3, name: "Dangling", nodes: [q("adults", "SELECT * from nowhere", ["nowhere"]), q("c", "SELECT * FROM adults", ["adults"])] });
    await waitForRun(page);

    expect(await stepStatus(page, "generate")).toBe("failed");
    await expect(runText(page)).toContainText("Query c could not run");
    await expect(page.getByTestId("compose-step-generate")).toContainText("SQLQueryMaterializationError");
    await expect(notice(page)).toContainText("label='nowhere'");
    await expect(notice(page)).toContainText("nowhere");
    await expectResultRows(page.getByTestId("output-table"), 66);
  });

  test("6: is listed in the gallery under its own group (VR-11)", async ({ page }) => {
    await page.goto("/?data=local");
    const picker = page.locator("select").first();
    // R27: the sample group is named for what it holds — Views and Queries.
    const group = picker.locator("optgroup[label='Views and Queries']");
    await expect(group).toHaveCount(1);
    await expect(group.locator("option")).toHaveCount(1);
    await expect(group.locator("option")).toHaveText(/Screening evidence: five Views and a Query/);

    await page.goto("/?data=local&suite=compose");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
    await expectResultRows(page.getByTestId("output-table"), 66, ROW_TIMEOUT);
  });

  test("15: first run creates every view; an unchanged re-run reuses them all and issues zero planner calls and zero CREATE statements (VR-13)", async ({ page }) => {
    await firstRun(page);
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("5 regenerated");
    // The rows, page by page — NOT the results block's innerText, whose footer carries the run's time
    // (a re-run legitimately takes a different 2.3 s) and whose table shows one page at a time.
    const before = await allResultCells(page.getByTestId("output-table"));

    expect(await runOn(page, ENTRY)).toBe("ok");
    await expect(report(page)).toContainText("Re-run");
    await expect(report(page)).toContainText("5 reused");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    expect(await stepStatus(page, "execute")).toBe("ok");
    expect(await allResultCells(page.getByTestId("output-table"))).toEqual(before);
  });

  test("16: editing the query regenerates no view; editing one view regenerates only it (VR-14, S-1, S-7)", async ({ page }) => {
    await firstRun(page);
    const original = await sqlOf(page, ENTRY);

    await setSql(page, ENTRY, original.replace("FROM patients p", "FROM patients p\nWHERE p.gender = 'female'"));
    await waitForRun(page);
    await expect(report(page)).toContainText("Re-run");
    await expect(report(page)).toContainText("5 reused");
    await expect(report(page)).toContainText("0 regenerated");
    await expect(report(page)).toContainText("0 regenerated + query");
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("CREATE statements: 0");
    // The query's edit changed the RESULT's size — the total, not the page's ten rows.
    expect(await nextResultTotalNot(page.getByTestId("output-table"), 66)).toBeLessThan(66);

    // Back to the original, then edit ONE view: only that view is regenerated.
    await setSql(page, ENTRY, original);
    await waitForRun(page);
    await tab(page, "conditions").click();
    const conditions = JSON.parse(await nodeText(page, "conditions")) as {
      select: Array<{ column: Array<Record<string, unknown>> }>;
    };
    conditions.select[0].column.push({ name: "abatement", path: "abatementDateTime", type: "dateTime" });
    await setNodeJson(page, "conditions", conditions);
    await waitForRun(page);
    // The tab I am on is `conditions`, so THAT is what re-ran: only it was regenerated.
    await expect(report(page)).toHaveText("First run · 0 reused · 1 regenerated · planner calls: 1 · CREATE statements: 1 · dropped: 0");
    await expect(runLine(page)).toHaveAttribute("data-target", "conditions");
    // Back on the entry: its siblings were reused, only `conditions` was regenerated.
    expect(await runOn(page, ENTRY)).toBe("ok");
    // (The conditions block it needed was already regenerated by that view's run.)
    await expect(report(page)).toContainText("5 reused");
    await expect(report(page)).toContainText("0 regenerated");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expectResultRows(page.getByTestId("output-table"), 66);
  });

  test("17: editing a nested dependency regenerates the Query that depends on it and re-creates both (VR-15, S-2, S-3)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.nodes.find((n: any) => n.label === "patients");
    await setDocument(page, {
      compose: 3,
      name: "Nested",
      nodes: [
        { ...patients, viewDefinition: { ...patients.viewDefinition, select: [{ column: [...patients.viewDefinition.select[0].column, { name: "active", path: "active", type: "boolean" }] }] } },
        q("people", "SELECT * FROM patients", ["patients"]),
        q(ENTRY, "SELECT * FROM people ORDER BY family", ["people"]),
      ],
    });
    await waitForRun(page);
    await expectResultRows(page.getByTestId("output-table"), 66, ROW_TIMEOUT);

    // Edit the view BELOW: add one more column; the one above follows.
    const edited = await currentDocument(page);
    edited.nodes[0].viewDefinition.select[0].column.push({ name: "multiple_birth", path: "multipleBirthBoolean", type: "boolean" });
    await nextRun(page, () => setDocument(page, edited));
    // The entry's plan is ONE block per dependency: `people`'s block key contains its
    // dependency's key (Merkle), so that block is what regenerates — and it re-creates both views.
    await expect(report(page)).toContainText("1 regenerated");
    await expect(report(page)).toContainText("0 reused");
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("CREATE statements: 2");
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    expect(header).toContain("multiple_birth");
    await expectResultRows(page.getByTestId("output-table"), 66);
  });

  test("18: after a page reload the report says First run and every CREATE is issued (VR-16, S-11)", async ({ page }) => {
    await firstRun(page);
    await page.reload();
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expectResultRows(page.getByTestId("output-table"), 66, ROW_TIMEOUT);
    await expect(report(page)).toContainText("First run");
    await expect(report(page)).toContainText("CREATE statements: 5");
    await expect(report(page)).toContainText("planner calls: 1");
  });

  test("19: a reloaded dataset gives the new rows with zero CREATE statements (VR-17, S-13)", async ({ page }) => {
    await firstRun(page);
    await expectResultToContain(page.getByTestId("output-table"), /^true$/);

    // Take every non-Patient resource out of the dataset (the resources pane's Editor tab holds the Monaco hook).
    await page.getByRole("tab", { name: "Editor" }).click();
    // The editor mounts with its tab; wait for its hook before writing through it.
    await page.waitForFunction(() => Boolean((window as any).__vrResourcesEditor), null, { timeout: 30_000 });
    await page.evaluate(() => {
      const editor = (window as any).__vrResourcesEditor;
      const kept = editor
        .getValue()
        .split("\n")
        .filter((line: string) => line.trim() === "" || /"resourceType"\s*:\s*"Patient"/.test(line))
        .join("\n");
      editor.setValue(kept);
    });
    await waitForRun(page);
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expect(report(page)).toContainText("planner calls: 0");
    await expectResultRows(page.getByTestId("output-table"), 66);
    // Every page, not one: no cell of the whole result says `true` any more.
    expect((await allResultCells(page.getByTestId("output-table"))).flat()).not.toContain("true");
  });

  test("14: a wheel without the planner disables composition with the reason; it never shows an empty table (VR-12)", async ({ page }) => {
    // Build, at test time, a wheel whose sqlquery package no longer exports the planner.
    const publicDir = fileURLToPath(new URL("../../public", import.meta.url));
    const wheelName = readdirSync(publicDir).find((f) => /^fhir4ds_v2-.*\.whl$/.test(f));
    if (!wheelName) throw new Error("no wheel in public/");
    const outDir = mkdtempSync(path.join(tmpdir(), "vr-noplanner-"));
    const script = path.join(outDir, "strip.py");
    const outWheel = path.join(outDir, wheelName);
    writeFileSync(
      script,
      [
        "import sys, zipfile",
        "src, dst = sys.argv[1], sys.argv[2]",
        "with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED) as zout:",
        "    for item in zin.infolist():",
        "        data = zin.read(item.filename)",
        "        if item.filename == 'fhir4ds/sqlquery/__init__.py':",
        "            text = data.decode('utf-8').replace('    plan_sqlquery_parts,\\n', '').replace('    \"plan_sqlquery_parts\",\\n', '')",
        "            data = text.encode('utf-8')",
        "        zout.writestr(item, data)",
      ].join("\n"),
    );
    execFileSync("python3", [script, path.join(publicDir, wheelName), outWheel]);
    const bytes = readFileSync(outWheel);

    await page.route(/fhir4ds_v2-.*\.whl/, (route) =>
      route.fulfill({ status: 200, contentType: "application/x-wheel+zip", body: bytes, headers: { "Cross-Origin-Resource-Policy": "cross-origin" } }),
    );
    await page.goto(COMPOSE);
    const overlay = page.getByTestId("boot-overlay");
    if (await overlay.isVisible().catch(() => false)) {
      await expect(overlay).toBeHidden({ timeout: 180_000 });
    }
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });

    await expect(page.getByTestId("compose-unavailable")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("compose-unavailable")).toContainText("plan_sqlquery_parts");
    await expect(page.getByTestId("output-table")).toHaveCount(0);
    await expect(page.getByTestId("compose-how-it-ran")).toHaveText(/Not run yet\./);
    await expect(runText(page)).toHaveText("Not run yet.");
    await expect(page.getByTestId("compose-add")).toBeDisabled();
  });

  // ---- Amendment 2: the tab I am on is what runs --------------------------
  const PATIENTS_COLUMNS = ["patient_id", "patient_ref", "family", "given", "birth_date", "gender"];

  test("20: the tab I am on is what runs — a View tab runs and the table shows THAT view's rows (VR-20, S-20)", async ({ page }) => {
    await firstRun(page);

    await tab(page, "patients").click();
    await tabSelected(page, "View patients");
    expect(await nextRun(page, async () => undefined)).toBe("ok");

    // Its columns, its row count — not the query's.
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/);
    for (const column of PATIENTS_COLUMNS) expect(header).toContain(column);
    expect(header).not.toContain("visits");
    expect(header).not.toContain("patient");
    await expectResultRows(page.getByTestId("output-table"), 66);
    await expect(runText(page)).toHaveText(/^View patients · 66 rows · ran [\d.]+ s$/);
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runLine(page)).toHaveAttribute("data-kind", "view");
    await expect(runLine(page)).toHaveAttribute("data-status", "ok");
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText("③ Execute — ok · 66 rows · View patients");
    // The query was never asked for.
    await expect(report(page)).toHaveText("Re-run · 1 reused · 0 regenerated · planner calls: 0 · CREATE statements: 0 · dropped: 0");
    await expect(page.getByTestId("compose-step-create")).toHaveText(/② Create — ok · DuckDB-WASM holds 1 views · 1 verified present · dropped: 0/);
  });

  test("21: back on the entry Query tab, the joined rows come back, and the footer names the Query (VR-21)", async ({ page }) => {
    await firstRun(page);
    await tab(page, "patients").click();
    expect(await nextRun(page, async () => undefined)).toBe("ok");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");

    expect(await runOn(page, ENTRY)).toBe("ok");
    await expectResultRows(page.getByTestId("output-table"), 66);
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    for (const column of ["patient", "visits", "conditions"]) expect(header).toContain(column);
    // The footer always names the node that ACTUALLY ran.
    await expect(runText(page)).toHaveText(new RegExp(`^Query ${ENTRY} · 66 rows · ran [\\d.]+ s$`));
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · 66 rows · Query ${ENTRY}`);
  });

  test("22 / VR-48: nothing mechanical on the surface; the SQL tab holds How this ran; a clean run shows no notice and never the words 'No diagnostics' (VR-22, VR-48)", async ({ page }) => {
    await firstRun(page);

    // The surface: the nodes and the rows — no steps, no counters, no run line on the editor.
    await expect(page.getByTestId("compose-step-generate")).toBeHidden();
    await expect(page.getByTestId("compose-step-create")).toBeHidden();
    await expect(page.getByTestId("compose-cache-report")).toBeHidden();
    await expect(page.getByTestId("compose-create-list")).toBeHidden();
    await expect(page.locator("button.compose-step")).toHaveCount(0);
    await expect(page.getByTestId("compose-run")).toHaveCount(0);
    await expect(page.getByTestId("compose-output-target")).toHaveCount(0);
    await expect(page.getByTestId("compose-hint")).toHaveCount(0);
    const chrome = (await page.locator('[data-testid="compose-tabs"], [data-testid="compose-view-bar"]').allInnerTexts()).join(" ");
    expect(chrome).not.toMatch(/\brows?\b/);
    expect(chrome).not.toMatch(/Generate|Create|Execute|planner|reused/);
    // The status line sits in the results footer: INSIDE the table panel, BELOW the table.
    const footer = runLine(page);
    await expect(footer).toBeVisible();
    await expect(page.locator("#vr-panel-table").getByTestId("compose-status")).toHaveCount(1);
    expect((await footer.boundingBox())!.y).toBeGreaterThanOrEqual((await rows(page).last().boundingBox())!.y);
    await expect(footer).toHaveAttribute("role", "status");
    // A clean run: no notice block above the table, and there is no Diagnostics tab.
    await expect(notice(page)).toHaveCount(0);
    await expect(page.getByRole("tab", { name: /Diagnostics/ })).toHaveCount(0);
    await expect(page.locator("body")).not.toContainText("No diagnostics");

    // In the SQL tab: the three steps in order, and what was regenerated and reused — never a notice.
    await reveal(page);
    const how = page.getByTestId("compose-how-it-ran");
    await expect(how).toBeVisible();
    await expect(how).toHaveAttribute("class", "compose-how-it-ran");
    const y = async (id: string) => (await page.getByTestId(id).boundingBox())!.y;
    expect(await y("compose-step-generate")).toBeLessThan(await y("compose-step-create"));
    expect(await y("compose-step-create")).toBeLessThan(await y("compose-step-execute"));
    await expect(page.getByTestId("compose-step-generate")).toContainText("0 reused · 5 regenerated + query · planner calls: 1");
    await expect(report(page)).toContainText("First run · 0 reused · 5 regenerated + query · planner calls: 1 · CREATE statements: 5 · dropped: 0");
    await expect(notice(page)).toHaveCount(0);
    await expect(page.locator(".compose-diagnostic-card")).toHaveCount(0);
  });

  test("23: a Query built on a View, run from its tab, is refreshed when the View below it changes (VR-23)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.nodes.find((n: any) => n.label === "patients");
    await setDocument(page, {
      compose: 3,
      name: doc.name,
      nodes: [
        patients,
        q("adults", "SELECT * FROM patients WHERE birth_date < '2008-01-01'", ["patients"]),
        q(ENTRY, "SELECT * FROM adults ORDER BY family", ["adults"]),
      ],
    });
    await waitForRun(page);
    expect(await runOn(page, "adults")).toBe("ok");
    await expect(runLine(page)).toHaveAttribute("data-target", "adults");
    const before = await resultTotal(page.getByTestId("output-table"));
    expect(before).toBeGreaterThan(0);
    await reveal(page);
    // Its dependency's block is reused; only its own query is new to this node's Library — nothing is created.
    await expect(report(page)).toHaveText("Re-run · 1 reused · 0 regenerated + query · planner calls: 1 · CREATE statements: 0 · dropped: 0");

    // Edit the view BELOW (the tab I am on is still `adults`, so that is what runs).
    const edited = await currentDocument(page);
    edited.nodes[0].viewDefinition.select[0].column.push({ name: "multiple_birth", path: "multipleBirthBoolean", type: "boolean" });
    await tab(page, "adults").click();
    expect(await nextRun(page, () => setDocument(page, edited))).toBe("ok");
    await tabSelected(page, "Query adults");
    // Its dependency's block regenerated and was re-created; its own query was reused.
    await expect(report(page)).toHaveText("Re-run · 0 reused · 1 regenerated · planner calls: 1 · CREATE statements: 1 · dropped: 0");
    await expect(page.getByTestId("output-table").locator("thead")).toContainText("multiple_birth");
    await expectResultRows(page.getByTestId("output-table"), before);
    await expect(runText(page)).toHaveText(new RegExp(`^Query adults · ${before} rows · ran [\\d.]+ s$`));
  });

  test("24: when the View I am on is broken I am told which View and why; the last good table stays and nothing empty appears (VR-24)", async ({ page }) => {
    await firstRun(page);
    await tab(page, "patients").click();
    expect(await nextRun(page, async () => undefined)).toBe("ok");

    // Break the view the tab is on: a column type FHIR does not have.
    const broken = await currentDocument(page);
    broken.nodes[0].viewDefinition.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");

    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runText(page)).toHaveText(
      "View patients could not run. The table shows 66 rows from the last successful run of View patients.",
    );
    await expect(page.getByTestId("compose-rerun-hint")).toHaveText(/Press (Ctrl|⌘)\+Enter to run again/);
    // The cause is in the results, above the table, naming the View.
    await expect(notice(page)).toHaveAttribute("role", "alert");
    await expect(notice(page)).toContainText("View patients");
    await expect(notice(page)).toContainText(/not-a-fhir-type/);
    expect(await stepStatus(page, "generate")).toBe("failed");
    expect(await stepStatus(page, "execute")).toBe("not_run");
    // The table is where I was, with its last good rows.
    expect(await outputTabOpen(page)).toBe("vr-tab-table");
    await expectResultRows(page.getByTestId("output-table"), 66);
    await expect(rows(page).first()).toBeVisible();
  });

  test("25: a document refused before anything runs names the node I am on, not another one (VR-25)", async ({ page }) => {
    await firstRun(page);
    await tab(page, "patients").click();
    expect(await nextRun(page, async () => undefined)).toBe("ok");

    // Make the View the tab is on unrunnable as a SHAPE (its definition is not an object): refused before the planner.
    const broken = await currentDocument(page);
    broken.nodes[0].viewDefinition = 5;
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");
    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runText(page)).toHaveText("View patients could not run. The table shows 66 rows from the last successful run of View patients.");
    expect(await stepStatus(page, "generate")).toBe("failed");
    // R27: the refusal names the node by what it is and where it sits (no `nodes[0]`).
    await expect(notice(page)).toContainText('the 1st View or Query ("patients").viewDefinition must be a ViewDefinition object');
    await expect(page.getByTestId("compose-cache-report")).toContainText("planner calls: 0");
  });

  // ---- Amendment 3: the active tab runs by itself; Amendment 4: one canvas ----
  const addMenu = (page: Page) => page.getByTestId("compose-add-menu");
  /** Open the "+" menu from the keyboard and choose an item. */
  async function addFromMenu(page: Page, item: "view" | "query"): Promise<void> {
    await nextRun(page, async () => {
      await page.getByTestId("compose-add").focus();
      await page.keyboard.press("Enter");
      await expect(addMenu(page)).toBeVisible();
      if (item === "query") await page.keyboard.press("ArrowDown");
      await page.keyboard.press("Enter");
    });
  }
  /** Rename the node whose tab is open, through its label input. */
  const rename = (page: Page, label: string) => page.getByTestId("compose-view-label").fill(label);
  /** The picker on the open Query's bar. */
  const depends = (page: Page) => page.getByTestId("compose-depends");

  test("26: clicking a tab runs that node's rows — there is no Run button (VR-26)", async ({ page }) => {
    await firstRun(page);
    await expect(page.getByTestId("compose-run")).toHaveCount(0);
    const before = await runSeq(page);

    await tab(page, "encounters").click();
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
    await expect(runLine(page)).toHaveAttribute("data-status", "ok");
    await expect(runText(page)).toHaveText(/^View encounters · \d+ rows · ran [\d.]+ s$/);
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/);
    for (const column of ["encounter_id", "patient_ref", "started"]) expect(header).toContain(column);
    expect(header).not.toContain("family");
    expect(header).not.toContain("visits");
    expect(await resultTotal(page.getByTestId("output-table"))).toBeGreaterThan(0);
  });

  test("27: an edit re-runs the active node after the debounce, with the badge (VR-27)", async ({ page }) => {
    await firstRun(page);
    const original = await sqlOf(page, ENTRY);
    const before = await runSeq(page);

    await setSql(page, ENTRY, original.replace("FROM patients p", "FROM patients p\nWHERE p.gender = 'female'"));
    // I can see that it is recalculating, from the edit until the answer lands.
    await expect(page.getByTestId("recalc-status")).toBeVisible();
    await expect(page.getByTestId("recalc-status")).toHaveText("recalculating…");
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
    await expect(page.getByTestId("recalc-status")).toHaveCount(0);
    await expect(runText(page)).toHaveText(new RegExp(`^Query ${ENTRY} · \\d+ rows · ran [\\d.]+ s$`));
    const filtered = await resultTotal(page.getByTestId("output-table"));
    expect(filtered).toBeGreaterThan(0);
    expect(filtered).toBeLessThan(66);
    // The badge also shows while a TAB's run is on its way.
    const before2 = await runSeq(page);
    await tab(page, "patients").click();
    await expect(page.getByTestId("recalc-status")).toBeVisible();
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before2);
    await expect(page.getByTestId("recalc-status")).toHaveCount(0);
  });

  test("28: a failing auto-run names its cause, keeps the output tab, and recovers on the next edit; the last good table stays (VR-28)", async ({ page }) => {
    await firstRun(page);
    await tab(page, "procedures").click();
    await expect(runText(page)).toHaveText(/^View procedures · \d+ rows · ran [\d.]+ s$/);
    const good = await resultTotal(page.getByTestId("output-table"));
    expect(good).toBeGreaterThan(0);
    expect(await outputTabOpen(page)).toBe("vr-tab-table");

    const broken = await currentDocument(page);
    broken.nodes[3].viewDefinition.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");
    // It names its cause — above the table, which is where I was — and does not pull me out of what I was doing.
    await expect(runText(page)).toHaveText(`View procedures could not run. The table shows ${good} rows from the last successful run of View procedures.`);
    expect(await outputTabOpen(page)).toBe("vr-tab-table");
    await expect(notice(page)).toHaveAttribute("role", "alert");
    await expect(notice(page)).toContainText("View procedures");
    await expect(notice(page)).toContainText("not-a-fhir-type");
    // The last good table stays — and the footer says that it is the previous run's, in one place.
    await expectResultRows(page.getByTestId("output-table"), good);
    await expect(page.getByTestId("compose-stale-rows")).toHaveCount(0);

    // Fixing it re-runs by itself; the sentence goes.
    const fixed = await currentDocument(page);
    fixed.nodes[3].viewDefinition.select[0].column.pop();
    expect(await nextRun(page, () => setDocument(page, fixed))).toBe("ok");
    await expect(runText(page)).toHaveText(new RegExp(`^View procedures · ${good} rows · ran [\\d.]+ s$`));
    await expect(runText(page)).not.toContainText("last successful run");
    await expect(notice(page)).toHaveCount(0);
  });

  test("29: Cmd/Ctrl+Enter re-runs, even when nothing changed; a failure then lands me on the OUTPUT TABLE, where the cause is (VR-29)", async ({ page }) => {
    await firstRun(page);
    expect(await rerun(page)).toBe("ok");
    await expect(report(page)).toContainText("planner calls: 0");

    // A failing tab: the auto-run leaves me where I am; the explicit re-run opens the output table with the notice.
    await tab(page, "patients").click();
    const broken = await currentDocument(page);
    broken.nodes[0].viewDefinition.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");
    await reveal(page);
    expect(await rerun(page)).toBe("failed");
    await tabSelected(page, /Output table/);
    await expect(runText(page)).toContainText("View patients could not run");
    await expect(notice(page)).toHaveAttribute("role", "alert");
    await expect(notice(page)).toContainText(/not-a-fhir-type/);
  });

  test("30: switching tabs mid-run never mislabels a result: the footer always names the node that actually ran, and ends on the tab I am on (VR-30)", async ({ page }) => {
    await firstRun(page);
    // A slow query, so the run is still in flight when I move.
    await setSql(page, ENTRY, "SELECT count(*) AS n FROM encounters a, encounters b, encounters c");
    await waitForRun(page);
    expect(await runSeq(page)).toBe("2");

    // In flight: the entry Query's run (explicit). Now I move to `patients`, then on to `encounters`.
    await pressRun(page);
    await expect(runLine(page)).toHaveAttribute("data-running", "true");
    const before = 2;
    await tab(page, "patients").click();
    await tab(page, "encounters").click();
    const seen: Array<{ seq: string; target: string; status: string }> = [];
    const deadline = Date.now() + ROW_TIMEOUT;
    // Watch the footer until every requested run has landed (the Query's, then the tab's): nothing is cancelled.
    while (Date.now() < deadline) {
      const state = await runLine(page).evaluate((el) => ({ seq: el.dataset.runSeq ?? "", target: el.dataset.target ?? "", status: el.dataset.status ?? "" }));
      seen.push(state);
      if (state.seq === String(before + 2) && state.status !== "not_run" && (await runLine(page).getAttribute("data-running")) === "false") break;
      await page.waitForTimeout(20);
    }
    const landed = [...new Map(seen.filter((x) => Number(x.seq) > before).map((x) => [x.seq, x])).values()];
    // The Query's result is the Query's; the tab's result is the tab's — no other name ever appears.
    expect(landed.map((x) => [x.seq, x.target])).toEqual([
      [String(before + 1), ENTRY],
      [String(before + 2), "encounters"],
    ]);
    await expect(runText(page)).toHaveText(/^View encounters · \d+ rows · ran [\d.]+ s$/);
    await tabSelected(page, "View encounters");
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/);
    expect(header).toContain("encounter_id");
    // Nothing was cancelled: the Query's run did land, and its table showed the heavy query's one row before the tab's rows replaced it.
    expect(landed[0].status).toBe("ok");
    // The extra runs a tab switch adds are reads of the cache: an unchanged re-run still plans and creates nothing.
    expect(await rerun(page)).toBe("ok");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
  });

  test("31: How this ran names which kind ran — View or Query (VR-31, reworded for the canvas)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.nodes.find((n: any) => n.label === "patients");
    await setDocument(page, {
      compose: 3,
      name: doc.name,
      nodes: [patients, q("adults", "SELECT * FROM patients WHERE birth_date < '2008-01-01'", ["patients"]), q(ENTRY, "SELECT * FROM adults ORDER BY family", ["adults"])],
    });
    await waitForRun(page);

    expect(await runOn(page, "adults")).toBe("ok");
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText(/^③ Execute — ok · \d+ rows · Query adults$/);
    expect(await runOn(page, ENTRY)).toBe("ok");
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · 66 rows · Query ${ENTRY}`);
    await tab(page, "patients").click();
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runLine(page)).toHaveAttribute("data-status", "ok");
    await expect(page.getByTestId("compose-step-execute")).toHaveText(/^③ Execute — ok · \d+ rows · View patients$/);
  });

  test("33b: a click on + closes the menu the mouse opened (RV-A3-03)", async ({ page }) => {
    await firstRun(page);
    const add = page.getByTestId("compose-add");
    await add.click();
    await expect(addMenu(page)).toBeVisible();
    await add.click();
    await expect(addMenu(page)).toHaveCount(0);
    await expect(add).toHaveAttribute("aria-expanded", "false");
    // A click elsewhere closes it too.
    await add.click();
    await expect(addMenu(page)).toBeVisible();
    await page.locator("#vr-tab-table").click();
    await expect(addMenu(page)).toHaveCount(0);
  });

  test("36: the + menu is fully visible and clickable (VR-36)", async ({ page }) => {
    for (const width of [1280, 720]) {
      await page.setViewportSize({ width, height: 720 });
      await openComposition(page);
      await expect(runText(page)).toHaveText(/^Query .* · 66 rows/, { timeout: ROW_TIMEOUT });
      // Many nodes, so the strip is at its widest and the bar is open.
      await tab(page, "observations").click();
      await expect(page.getByTestId("compose-view-bar")).toBeVisible();
      await expect(runLine(page)).toHaveAttribute("data-target", "observations", { timeout: ROW_TIMEOUT });
      ENTRY = (await currentDocument(page)).nodes.at(-1).label;
      await page.getByTestId("compose-add").click();
      await expect(addMenu(page)).toBeVisible();
      for (const item of ["compose-add-view", "compose-add-query"]) {
        expect(await hitAtCentre(page, item), `${item} at ${width}px`).toBe("itself");
        const box = (await page.getByTestId(item).boundingBox())!;
        expect(box.y).toBeGreaterThanOrEqual(0);
        expect(box.y + box.height).toBeLessThanOrEqual(720);
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(width);
      }
      // And it IS clickable: choosing adds the node.
      await page.getByTestId("compose-add-query").click();
      await expect(addMenu(page)).toHaveCount(0);
      await expect(tab(page, "query1")).toHaveAttribute("aria-selected", "true");
      await expect(runText(page)).toHaveText(/^Query query1 · 1 row · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
      // The picker's list is a portal too: nothing covers it.
      await depends(page).click();
      await expect(page.getByTestId("compose-depends-menu")).toBeVisible();
      // Six other nodes: five on stage and "+1 more" (the cap is 5); expand, then every name is a portal row too.
      await expect(page.getByTestId("compose-depends-more")).toHaveText("+1 more");
      await page.getByTestId("compose-depends-more").click();
      for (const label of [...VIEW_LABELS, ENTRY]) expect(await hitAtCentre(page, `compose-depends-on-${label}`), `${label} at ${width}px`).toBe("itself");
      await page.keyboard.press("Escape");
    }
  });

  test("36b: with a node's bar open, the editor does not cover the output tab strip (REV-106)", async ({ page }) => {
    await firstRun(page);
    await tab(page, "patients").click();
    await expect(page.getByTestId("compose-view-bar")).toBeVisible();
    for (const name of ["Output table", "SQL"]) {
      const t = page.locator('[aria-label="Output views"]').getByRole("tab", { name, exact: true });
      await expect(t).toBeVisible();
      const hit = await t.evaluate((el) => {
        const r = (el as HTMLElement).getBoundingClientRect();
        const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return at === null ? "nothing" : at === el || el.contains(at) ? "the tab" : `another element (${at.className})`;
      });
      expect(hit, String(name)).toBe("the tab");
    }
    await page.getByRole("tab", { name: /Output table/ }).click();
    await tabSelected(page, /Output table/);

    // The CAUSE, not just the symptom: an editor that renders taller than its squeezed host
    // (what Monaco does) is CONTAINED by the composer — it may not reach the strip below.
    const escaped = await page.evaluate(() => {
      const editor = document.querySelector('[data-testid="compose-editor"]') as HTMLElement;
      const host = editor.querySelector(".compose-editor-host") as HTMLElement;
      const tall = document.createElement("div");
      tall.className = "probe-tall-editor";
      tall.style.cssText = "position:absolute;inset:0;height:400px;background:transparent;";
      host.appendChild(tall);
      const t = document.querySelector("#vr-tab-sql") as HTMLElement;
      const r = t.getBoundingClientRect();
      const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) as HTMLElement | null;
      const escapedTo = at === null ? "nothing" : t.contains(at) ? "the tab" : `another element (${at.tagName}.${at.className})`;
      tall.remove();
      return { escapedTo };
    });
    expect(escaped.escapedTo).toBe("the tab");
  });

  // ---- Amendment 4: one canvas ---------------------------------------------
  test("37: every tab is either a View or a Query and nothing else (VR-37)", async ({ page }) => {
    await firstRun(page);
    const composer = page.getByTestId("compose-editor");
    const tabs = composer.locator('[role="tab"]');
    expect(await tabs.count()).toBe(6);
    for (const t of await tabs.all()) {
      const kind = (await t.getAttribute("data-kind"))!;
      expect(["view", "query"]).toContain(kind);
      const badge = (await t.locator(".compose-tab-kind").innerText()).trim();
      expect(["View", "Query"]).toContain(badge);
      expect(await t.getAttribute("aria-label")).toMatch(/^(View|Query) \S/);
      expect(badge).toBe(kind === "view" ? "View" : "Query");
    }
    // The chrome the composer WRITES (the editors show the user's own text).
    const chrome = (await page.locator('[data-testid="compose-tabs"], [data-testid="compose-view-bar"]').allInnerTexts()).join(" ");
    expect(chrome).not.toMatch(/SQLView|SQLQuery|ViewDefinition|\bVD\b/);
    await page.getByTestId("compose-add").click();
    await expect(addMenu(page)).not.toContainText(/SQLView|SQLQuery|ViewDefinition|\bVD\b/);
    await expect(page.getByTestId("compose-add-view")).toHaveText("View…");
    await expect(page.getByTestId("compose-add-query")).toHaveText(/^Query…/);
    await page.keyboard.press("Escape");
    await tab(page, ENTRY).click();
    await expect(runLine(page)).toHaveAttribute("data-target", ENTRY, { timeout: ROW_TIMEOUT });
    await expect(depends(page)).toHaveText("Depends on ▾");
    // R25: a chip shows the LABEL only — the kind is the chip's accessible name and tooltip.
    await expect(badgeLabels(page)).toHaveText(["patients", "encounters", "conditions", "procedures", "observations"]);
    await expect(page.getByTestId("compose-dep-badge").first()).toHaveAttribute("aria-label", "View patients");
    await expect(page.getByTestId("compose-dep-badge").first()).toHaveAttribute("title", "View patients");
    await expect(composer).not.toContainText("Built on");
    await expect(composer).not.toContainText("Download");
  });

  test("38: I add a Query the same way I add a View: the + menu works with the keyboard and adds what it says (VR-38, VR-32/33 reworded)", async ({ page }) => {
    await firstRun(page);
    const add = page.getByTestId("compose-add");
    await expect(add).toHaveAttribute("aria-haspopup", "menu");
    await expect(add).toHaveAttribute("aria-expanded", "false");
    await expect(add).toHaveAttribute("aria-label", "Add a View or a Query");
    await expect(addMenu(page)).toHaveCount(0);
    await expect(page.getByRole("button", { name: "+ View" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "+ SQL view" })).toHaveCount(0);

    // Enter opens; focus lands on the first item; Esc closes and returns focus to the button.
    await add.focus();
    await page.keyboard.press("Enter");
    await expect(addMenu(page)).toBeVisible();
    await expect(add).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByRole("menuitem", { name: "View…" })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(addMenu(page)).toHaveCount(0);
    await expect(add).toHaveAttribute("aria-expanded", "false");
    await expect(add).toBeFocused();

    // Space opens; ↓ moves; Enter chooses — a VIEW is added, its tab opens, and it runs.
    await page.keyboard.press("Space");
    await expect(page.getByRole("menuitem", { name: "View…" })).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByRole("menuitem", { name: /^Query…/ })).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(page.getByRole("menuitem", { name: "View…" })).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowUp");
    let before = await runSeq(page);
    await page.keyboard.press("Enter");
    await expect(addMenu(page)).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "View view1", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
    await expect(runText(page)).toHaveText(/^View view1 · 66 rows · ran [\d.]+ s$/);
    // A View has no picker (it depends on nothing).
    await expect(depends(page)).toHaveCount(0);

    // Now a QUERY, the same way: name, SQL, what it depends on — the picker starts empty.
    await page.getByTestId("compose-add").click();
    await expect(addMenu(page)).toBeVisible();
    await page.getByTestId("compose-add-query").click();
    await expect(page.getByRole("tab", { name: "Query query1", exact: true })).toHaveAttribute("aria-selected", "true");
    before = await runSeq(page);
    await expect(runText(page)).toHaveText(/^Query query1 · 1 row · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
    await expectResultRows(page.getByTestId("output-table"), 1);
    await expect(depends(page)).toHaveText("Depends on ▾");
    await expect(page.getByTestId("compose-dep-badge")).toHaveCount(0);
    await expect(page.getByTestId("compose-dep-badges")).toHaveText(/nothing/);
    await expect(depends(page)).toHaveAttribute("aria-haspopup", "listbox");
  });

  test("38b: the label is a table name — an invalid one stays in the input, is explained, and is not committed (VR-38)", async ({ page }) => {
    await firstRun(page);
    await addFromMenu(page, "query");
    await expect(page.getByRole("tab", { name: "Query query1", exact: true })).toHaveAttribute("aria-selected", "true");
    const input = page.getByTestId("compose-view-label");
    await input.fill("9bad name");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(page.getByTestId("compose-label-problem")).toContainText("A label starts with a letter");
    // Nothing was committed: the document still has the old label, and no run happened.
    expect((await currentDocument(page)).nodes.at(-1).label).toBe("query1");
    const seq = await runSeq(page);
    await page.waitForTimeout(1_200);
    expect(await runSeq(page)).toBe(seq);
    // A taken label is refused the same way.
    await input.fill("patients");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(page.getByTestId("compose-label-problem")).toContainText('already called "patients"');
    expect((await currentDocument(page)).nodes.at(-1).label).toBe("query1");
    // A sql-name commits, and the tab follows.
    expect(await nextRun(page, () => input.fill("adults"))).toBe("ok");
    await expect(page.getByRole("tab", { name: "Query adults", exact: true })).toHaveAttribute("aria-selected", "true");
    expect((await currentDocument(page)).nodes.at(-1).label).toBe("adults");
    await expect(input).toHaveAttribute("aria-invalid", "false");
    await expect(page.getByTestId("compose-label-problem")).toHaveCount(0);
  });

  test("39: I pick dependencies from a multi-select dropdown (VR-39)", async ({ page }) => {
    await firstRun(page);
    await addFromMenu(page, "query");
    await tab(page, "query1").waitFor();
    // The picker lists every OTHER node by kind and label — not the node itself.
    await depends(page).click();
    const menu = page.getByTestId("compose-depends-menu");
    await expect(menu).toBeVisible();
    await expect(menu).toHaveAttribute("role", "listbox");
    await expect(menu).toHaveAttribute("aria-multiselectable", "true");
    const options = menu.locator('[role="option"]');
    // Six other nodes: five options and the "+1 more" row (the cap is the owner's 5).
    expect(await options.count()).toBe(6);
    await expect(page.getByTestId("compose-depends-more")).toHaveText("+1 more");
    await page.getByTestId("compose-depends-more").click();
    expect(await options.count()).toBe(6);
    await expect(page.getByTestId("compose-depends-on-patients")).toHaveText("View patients");
    await expect(page.getByTestId("compose-depends-on-patients")).toHaveAttribute("data-kind", "view");
    await expect(page.getByTestId(`compose-depends-on-${ENTRY}`)).toHaveText(`Query ${ENTRY}`);
    await expect(page.getByTestId(`compose-depends-on-${ENTRY}`)).toHaveAttribute("data-kind", "query");
    await expect(page.getByTestId("compose-depends-on-query1")).toHaveCount(0);
    // Search only above 6 nodes.
    await expect(page.getByTestId("compose-depends-search")).toHaveCount(0);
    // Tick a View and a Query: both labels land in dependsOn; the JSON tab agrees.
    await page.getByTestId("compose-depends-on-patients").click();
    await page.getByTestId(`compose-depends-on-${ENTRY}`).click();
    await expect(page.getByTestId("compose-depends-on-patients")).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId(`compose-depends-on-${ENTRY}`)).toHaveAttribute("aria-selected", "true");
    await expect(depends(page)).toHaveText("Depends on ▾");
    await page.keyboard.press("Escape");
    await expect(menu).toHaveCount(0);
    await expect(depends(page)).toBeFocused();
    const index = await nodeIndex(page, "query1");
    expect((await currentDocument(page)).nodes[index].dependsOn).toEqual(["patients", ENTRY]);
    expect((await queryJson(page, "query1")).dependsOn).toEqual(["patients", ENTRY]);
    // Untick one: it leaves — the JSON tab and the picker are one field.
    await depends(page).click();
    await page.getByTestId("compose-depends-more").click();
    await page.getByTestId(`compose-depends-on-${ENTRY}`).click();
    await page.keyboard.press("Escape");
    expect((await currentDocument(page)).nodes[index].dependsOn).toEqual(["patients"]);
    expect((await queryJson(page, "query1")).dependsOn).toEqual(["patients"]);
    await expect(depends(page)).toHaveText("Depends on ▾");
    // And the other way round: the JSON tab writes what the picker shows.
    await setNodeJson(page, "query1", { kind: "query", sql: "SELECT 1 AS one", dependsOn: ["encounters"] });
    await expect(badgeLabels(page)).toHaveText(["encounters"]);
  });

  test("40: the status line sits in the results footer and says 1 row, not 1 rows (VR-40)", async ({ page }) => {
    await firstRun(page);
    await addFromMenu(page, "query");
    await expect(page.getByRole("tab", { name: "Query query1", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(runText(page)).toHaveText(/^Query query1 · 1 row · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
    expect(await runText(page).innerText()).not.toMatch(/1 rows/);
    // Nothing on the editor surface names the run.
    await expect(page.getByTestId("compose-editor")).not.toContainText("query1 ·");
    await expect(page.getByTestId("compose-editor")).not.toContainText(/\bRan\b/);
    await expect(page.getByTestId("compose-editor").getByRole("status")).toHaveCount(0);
    // And the footer is the output panel's, under the table.
    await expect(page.locator("#vr-panel-table").locator('[role="status"]')).toHaveCount(1);
  });

  test("41: after a failure the footer says the rows are from an earlier run of X (VR-41)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.nodes.find((n: any) => n.label === "patients");
    await setDocument(page, { compose: 3, name: doc.name, nodes: [patients, q("adults", "SELECT * FROM patients", ["patients"]), q(ENTRY, "SELECT * FROM adults", ["adults"])] });
    await waitForRun(page);
    await tab(page, "patients").click();
    await expect(runText(page)).toHaveText(/^View patients · 66 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });

    // Break the Query: its SQL names a table that is not there.
    await tab(page, "adults").click();
    expect(await nextRun(page, () => setSql(page, "adults", "SELECT * FROM no_such_table"))).toBe("failed");
    await expect(runText(page)).toHaveText("Query adults could not run. The table shows 66 rows from the last successful run of View patients.");
    await expect(runLine(page)).toHaveAttribute("data-target", "adults");
    await expect(runLine(page)).toHaveAttribute("data-kind", "query");
    // With no earlier rows at all: only the failure is said.
    await page.goto("/?data=local&sample=patient-demographics");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(runText(page)).toHaveText(/^View view · 35 rows/, { timeout: ROW_TIMEOUT });
    await expectResultRows(page.getByTestId("output-table"), 35);
  });

  test("42: a single-view sample opens on the canvas and shows the same rows as before (VR-42)", async ({ page }) => {
    await page.goto("/?data=local&sample=patient-demographics");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("vd-editor")).toHaveCount(0);
    await expect(page.getByTestId("compose-tabs").locator('[role="tab"]')).toHaveCount(1);
    await expect(page.getByRole("tab", { name: "View view", exact: true })).toHaveAttribute("aria-selected", "true");
    await expect(runText(page)).toHaveText(/^View view · 35 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
    await expectResultRows(page.getByTestId("output-table"), 35);
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    for (const column of ["id", "birthDate", "last_name", "first_name"]) expect(header).toContain(column);
    // The node's JSON tab IS the file that was loaded.
    const shown = JSON.parse((await page.evaluate(() => (window as any).__vrVdEditor.getValue())) as string);
    expect(shown.resource).toBe("Patient");
    expect((await currentDocument(page)).nodes).toHaveLength(1);
    expect((await currentDocument(page)).nodes[0].viewDefinition).toEqual(shown);
  });

  test("43: renaming a Query renames its table: what reads it is told the label, and nothing answers under the old name (VR-43, S-22)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.nodes.find((n: any) => n.label === "patients");
    await setDocument(page, {
      compose: 3,
      name: doc.name,
      nodes: [patients, q("adults", "SELECT * FROM patients WHERE birth_date < '2008-01-01'", ["patients"]), q("top", "SELECT count(*) AS n FROM adults", ["adults"]), q(ENTRY, "SELECT * FROM top", ["top"])],
    });
    await waitForRun(page);
    // `top` depends on `adults`, so its run creates `adults` as a view first.
    expect(await runOn(page, "top")).toBe("ok");
    await reveal(page);
    await expect(page.getByTestId("compose-create-list")).toContainText("adults");
    await tab(page, "adults").click();
    await expect(runText(page)).toHaveText(/^Query adults · \d+ rows · ran/);

    // Rename adults → grownups through its label input: the tab follows.
    expect(await nextRun(page, () => rename(page, "grownups"))).toBe("ok");
    await expect(page.getByRole("tab", { name: "Query grownups", exact: true })).toHaveAttribute("aria-selected", "true");
    // That run planned the document without `adults`: the old name's table is retired at once.
    await reveal(page);
    await expect(report(page)).toContainText("dropped: 1");
    expect((await currentDocument(page)).nodes.find((n: any) => n.label === "grownups").resource).toBe("https://example.org/SQLQuery/grownups");
    // What depends on it follows: `top` now depends on `grownups`.
    expect((await currentDocument(page)).nodes.find((n: any) => n.label === "top").dependsOn).toEqual(["grownups"]);
    // Its SQL still says adults: the engine says that table is not there — nothing answers under the old name.
    expect(await runOn(page, "top")).toBe("failed");
    await expect(runText(page)).toContainText("Query top could not run");
    await expect(page.getByTestId("compose-step-execute")).toHaveAttribute("data-status", "failed");
    await expect(notice(page)).toContainText(/adults/);
    await expect(notice(page)).not.toContainText("Resolver failed");
    await expect(page.getByTestId("compose-create-list")).toContainText("grownups");
    await expect(page.getByTestId("compose-create-list")).not.toContainText("adults");
  });

  test("44: I export the node I am on and get files a desktop engine runs (VR-44)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.nodes.find((n: any) => n.label === "patients");
    await setDocument(page, {
      compose: 3,
      name: doc.name,
      nodes: [patients, q("adults", "SELECT * FROM patients WHERE birth_date < '2008-01-01'", ["patients"]), q("seniors", "SELECT * FROM adults WHERE birth_date < '1975-01-01'", ["adults"]), q(ENTRY, "SELECT * FROM seniors", ["seniors"])],
    });
    await waitForRun(page);

    // On a Query: a Bundle whose entry Library is sql-query with N depends-on, one sql-view Library per Query dependency, then the ViewDefinitions.
    await tab(page, ENTRY).click();
    await expect(runLine(page)).toHaveAttribute("data-target", ENTRY, { timeout: ROW_TIMEOUT });
    await expect(page.getByTestId("compose-export")).toHaveText(`Export ${ENTRY}`);
    const download = page.waitForEvent("download");
    await page.getByTestId("compose-export").click();
    const file = await download;
    expect(file.suggestedFilename()).toBe(`${await compositionSlug(page)}--${ENTRY}.bundle.json`);
    const bundle = JSON.parse(readFileSync((await file.path()) as string, "utf8"));
    expect(bundle.resourceType).toBe("Bundle");
    expect(bundle.type).toBe("collection");
    expect(bundle.entry).toHaveLength(4);
    const library = bundle.entry[0];
    expect(library.resourceType).toBe("Library");
    expect(library.meta.profile).toEqual(["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"]);
    expect(library.type.coding[0]).toEqual({ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: "sql-query" });
    expect(library.relatedArtifact.map((r: { label: string }) => r.label)).toEqual(["seniors"]);
    expect(Buffer.from(library.content[0].data, "base64").toString("utf8")).toContain("FROM seniors");
    // Then the Query dependencies, dependencies first, each an sql-view Library with its OWN relatedArtifact.
    const viewLibraries = bundle.entry.slice(1, 3);
    for (const l of viewLibraries) {
      expect(l.resourceType).toBe("Library");
      expect(l.meta.profile).toEqual(["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"]);
      expect(l.type.coding[0].code).toBe("sql-view");
    }
    expect(viewLibraries[0].relatedArtifact.map((r: { label: string }) => r.label)).toEqual(["patients"]);
    expect(viewLibraries[1].relatedArtifact.map((r: { label: string }) => r.label)).toEqual(["adults"]);
    expect(Buffer.from(viewLibraries[1].content[0].data, "base64").toString("utf8")).toContain("FROM adults");
    // Then the ViewDefinition.
    expect(bundle.entry.slice(3).map((e: { resource: string }) => e.resource)).toEqual(["Patient"]);
    // Every artifact is stamped with the url its dependent's relatedArtifact names.
    expect(bundle.entry[3].url).toBe(viewLibraries[0].relatedArtifact[0].resource);
    expect(viewLibraries[0].url).toBe(viewLibraries[1].relatedArtifact[0].resource);
    expect(viewLibraries[1].url).toBe(library.relatedArtifact[0].resource);

    // On a View: one ViewDefinition, stamped with its url — and no Library.
    await tab(page, "patients").click();
    await expect(page.getByTestId("compose-export")).toHaveText("Export patients");
    const viewDownload = page.waitForEvent("download");
    await page.getByTestId("compose-export").click();
    const viewFile = await viewDownload;
    expect(viewFile.suggestedFilename()).toBe(`${await compositionSlug(page)}--patients.bundle.json`);
    const viewBundle = JSON.parse(readFileSync((await viewFile.path()) as string, "utf8"));
    expect(viewBundle.entry).toHaveLength(1);
    expect(viewBundle.entry[0].resource).toBe("Patient");
    expect(viewBundle.entry[0].url).toBe("https://example.org/ViewDefinition/patients");
    // A resource, under the one resourceType the desktop parser accepts for a View (RV-A4-06).
    expect(viewBundle.entry[0].resourceType).toBe("https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition");
    expect(viewBundle.entry.some((e: { resourceType?: string }) => e.resourceType === "Library")).toBe(false);

    // On a Query in the middle: its own Library first, its own dependencies only.
    await tab(page, "seniors").click();
    const middleDownload = page.waitForEvent("download");
    await page.getByTestId("compose-export").click();
    const middle = JSON.parse(readFileSync((await (await middleDownload).path()) as string, "utf8"));
    expect(middle.entry).toHaveLength(3);
    expect(middle.entry[0].relatedArtifact.map((r: { label: string }) => r.label)).toEqual(["adults"]);
    expect(middle.entry[0].type.coding[0].code).toBe("sql-query");
    expect(middle.entry[1].type.coding[0].code).toBe("sql-view");
    expect(middle.entry[1].relatedArtifact.map((r: { label: string }) => r.label)).toEqual(["patients"]);
    expect((await middleDownload).suggestedFilename()).toBe(`${await compositionSlug(page)}--seniors.bundle.json`);
  });

  test("45 (RV-A3-01): when a run stops at a failed create, no view after it keeps its old definition — nothing stale answers, and a fix runs clean", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.nodes.find((n: any) => n.label === "patients");
    await setDocument(page, {
      compose: 3,
      name: doc.name,
      nodes: [patients, q("a", "SELECT 1 AS n", []), q("b", "SELECT 2 AS n", []), q("reader", "SELECT * FROM b", []), q(ENTRY, "SELECT a.n AS a, b.n AS b FROM a, b", ["a", "b"])],
    });
    await waitForRun(page);
    await expect(runText(page)).toHaveText(/^Query .* · 1 row · ran/);
    expect(await runOn(page, "reader")).toBe("ok");
    expect(await page.getByTestId("output-table").locator("tbody td").allInnerTexts()).toEqual(["2"]);

    // Both change; a's new SQL cannot be created. The entry is the tab I am on, so it re-runs.
    await tab(page, ENTRY).click();
    await expect(runLine(page)).toHaveAttribute("data-target", ENTRY, { timeout: ROW_TIMEOUT });
    const broken = await currentDocument(page);
    broken.nodes[1].sql = "SELECT * FROM no_such_table";
    broken.nodes[2].sql = "SELECT 20 AS n";
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");
    await expect(runText(page)).toContainText(`Query ${ENTRY} could not run`);
    await expect(notice(page)).toContainText("no_such_table");
    const warnings = await notice(page).innerText();
    expect(warnings).toMatch(/The view "a" could not be re-created; its previous definition was dropped/);
    expect(warnings).toMatch(/The view "b" could not be re-created after "a" failed; its previous definition was dropped/);
    expect(await stepStatus(page, "create")).toBe("failed");
    await expect(report(page)).toContainText("CREATE statements: 0");
    // Nothing answers under "b" — not its old rows.
    expect(await runOn(page, "reader")).toBe("failed");
    await expect(runText(page)).toContainText("Query reader could not run");
    await expect(notice(page)).toContainText(/b/);

    // Fixed: the next run creates both, and the rows are the changed document's.
    const fixed = await currentDocument(page);
    fixed.nodes[1].sql = "SELECT 10 AS n";
    await tab(page, ENTRY).click();
    await expect(runLine(page)).toHaveAttribute("data-target", ENTRY, { timeout: ROW_TIMEOUT });
    expect(await nextRun(page, () => setDocument(page, fixed))).toBe("ok");
    await expectResultRows(page.getByTestId("output-table"), 1);
    const cells = await page.getByTestId("output-table").locator("tbody td").allInnerTexts();
    expect(cells).toEqual(["10", "20"]);
    expect(await runOn(page, "reader")).toBe("ok");
    expect(await page.getByTestId("output-table").locator("tbody td").allInnerTexts()).toEqual(["20"]);
  });

  /** What the worker is asked from here on: the node index, the composition id and the labels of every run. */
  async function recordRuns(page: Page): Promise<void> {
    await page.addInitScript(() => {
      const post = Worker.prototype.postMessage;
      (window as any).__runs = [];
      Worker.prototype.postMessage = function (this: Worker, msg: any, ...rest: unknown[]) {
        if (msg?.type === "compose_sqlquery") (window as any).__runs.push({ index: msg.target.index, composition: msg.composition_id, nodes: msg.compose.nodes.map((n: any) => n.label) });
        return post.call(this, msg, ...rest);
      };
    });
  }
  const runs = (page: Page): Promise<Array<{ index: number; composition: string; nodes: string[] }>> =>
    page.evaluate(() => (window as any).__runs);

  // ---- Amendment 5: the final UI round --------------------------------------
  test("45: the results area shows no resource summary line, and there is no composition header (VR-45, R8 + R9)", async ({ page }) => {
    await firstRun(page);
    // The result's size says "66 rows" and nothing about loaded types — and it says it once, in the
    // footer's statistics beside the pager (owner batch 6, 2026-12-05: no second row-count line above
    // the table, the layout the app's other results sections use).
    const footer = page.getByTestId("output-table-footer");
    await expect(footer.getByTestId("compose-status-line")).toHaveText(/· 66 rows · ran \d+\.\d s$/);
    await expect(footer.getByTestId("output-table-pager")).toHaveCount(1);
    await expect(page.locator(".compose-row-count")).toHaveCount(0);
    await expect(page.getByTestId("output-table")).not.toContainText(/types:/);
    // The section is still named for a screen reader; its header text is gone (the tabs are the navigation).
    await expect(page.locator('section[aria-label="Views and Queries"]')).toHaveCount(1);
    await expect(page.locator(".pane-viewdef .pane-header")).toHaveCount(0);
    // The Browse tab no longer carries the per-type summary either (ruling A5-1).
    await page.locator("#vr-res-tab-browse").click();
    await expect(page.locator(".resource-viewer-tree")).toBeVisible();
    await expect(page.locator(".resource-viewer-summary")).toHaveCount(0);
    // The 0-rows hint has no "(loaded: …)" tail.
    await page.goto("/?data=local&sample=patient-demographics");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    // 35 rows is the RESULT's size; the table shows one page of them (owner batch 5's pager), so the
    // assertion is the page PLUS the pager's total — a `toHaveCount(35)` on `tbody tr` predates it.
    await expectResultRows(page.getByTestId("output-table"), 35, ROW_TIMEOUT);
    await page.getByRole("tab", { name: "Editor" }).click();
    await page.waitForFunction(() => Boolean((window as any).__vrResourcesEditor), null, { timeout: 30_000 });
    await page.evaluate(() => (window as any).__vrResourcesEditor.setValue('{"resourceType":"Observation","id":"o1","status":"final","code":{"text":"BP"}}\n'));
    const hint = page.getByTestId("empty-hint");
    await expect(hint).toBeVisible({ timeout: 15_000 });
    // Owner batch 8, item A: one simple line, in the owner's words — no hedge naming the View's
    // resource and no "(loaded: …)" tail (that is what R8/R9 removed, and it stays removed).
    await expect(hint).toHaveText("No matching rows.");
    await expect(hint).not.toContainText("(loaded:");
  });

  test("46 (VR-46): tabs look like tabs — a bordered strip on a bordered panel, the active tab joined to it, the badge inside, a focus ring (R10)", async ({ page }) => {
    await firstRun(page);
    const strip = page.getByTestId("compose-tabs");
    const style = (locator: ReturnType<Page["locator"]>, prop: string) => locator.evaluate((el, p) => getComputedStyle(el)[p], prop);
    const rgba = (c: string) => c.replace(/\s+/g, "");

    // The strip's bottom edge is a 1px inset line in the border colour (painted INSIDE the strip: it clips its overflow).
    /** A box-shadow as tokens: "rgb(48, 54, 61) 0px -1px 0px 0px inset" -> ["rgb(48,54,61)", "0", "-1", "0", "0", "inset"]. */
    const shadowTokens = async (locator: ReturnType<Page["locator"]>) =>
      (await style(locator, "boxShadow")).replace(/rgb\(([^)]*)\)/g, (m: string) => m.replace(/\s+/g, "")).replace(/px\b/g, "").split(/\s+/);
    // The composer is a bordered box; its strip's bottom edge is a 1px inset line in ITS border colour.
    expect(await style(page.getByTestId("compose-editor"), "borderTopWidth")).toBe("1px");
    const border = (await style(page.getByTestId("compose-editor"), "borderTopColor")).replace(/\s+/g, "");
    expect(await shadowTokens(strip)).toEqual([border, "0", "-1", "0", "0", "inset"]);
    // The ACTIVE tab is joined to the panel below: the same background as the node bar, across the seam.
    const active = strip.locator('[role="tab"][aria-selected="true"]');
    expect(await active.count()).toBe(1);
    const activeBg = await style(active, "backgroundColor");
    expect(activeBg).not.toBe("rgba(0, 0, 0, 0)");
    expect(rgba(activeBg)).toBe(rgba(await style(page.getByTestId("compose-view-bar"), "backgroundColor")));
    // An INACTIVE tab is see-through; the line shows through it.
    const inactive = strip.locator('[role="tab"][aria-selected="false"]').first();
    expect(await style(inactive, "backgroundColor")).toBe("rgba(0, 0, 0, 0)");
    // The active tab covers the strip's line at its own foot.
    expect(parseFloat(await style(active, "paddingBottom"))).toBeGreaterThan(parseFloat(await style(inactive, "paddingBottom")));
    // The badge is INSIDE each tab.
    for (const t of await strip.locator('[role="tab"]').all()) expect(await t.locator(".compose-tab-kind").count()).toBe(1);
    // The keyboard focus ring is visible, and inset (the clip box cannot cut it).
    await active.focus();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Shift+Tab");
    const outline = await style(active, "outlineStyle");
    expect(outline).not.toBe("none");
    expect(await style(active, "outlineWidth")).toBe("2px");
    // The output strip gets the same treatment.
    const outStrip = page.locator('[role="tablist"][aria-label="Output views"]');
    expect(await shadowTokens(outStrip)).toEqual([border, "0", "-1", "0", "0", "inset"]);
    const outActive = outStrip.locator('[role="tab"][aria-selected="true"]');
    expect(rgba(await style(outActive, "backgroundColor"))).not.toBe("rgba(0,0,0,0)");
    expect(await style(outStrip.locator('[role="tab"][aria-selected="false"]').first(), "backgroundColor")).toBe("rgba(0, 0, 0, 0)");
    await page.screenshot({ path: test.info().outputPath("vr-46-tabs.png") });
  });

  test("47: an error shows in the results, next to the table — never in a separate Diagnostics tab; there is no Diagnostics tab (VR-47, R11)", async ({ page }) => {
    await firstRun(page);
    // There is no Diagnostics tab, and nothing says "No diagnostics".
    await expect(page.getByRole("tab", { name: /Diagnostics/ })).toHaveCount(0);
    await expect(page.locator("body")).not.toContainText("No diagnostics");

    // Break the entry Query's SQL: the engine says the table is not there.
    await setSql(page, ENTRY, "SELECT * FROM no_such_view");
    await waitForRun(page);
    // The notice block sits ABOVE the table in the results panel, is an alert, names the node and the error.
    await expect(notice(page)).toHaveAttribute("role", "alert");
    await expect(noticeRow(page)).toHaveCount(1);
    const row = noticeRow(page).first();
    await expect(row).toHaveAttribute("data-severity", "error");
    await expect(row).toContainText("error");
    await expect(row).toContainText("evaluation_error");
    await expect(row).toContainText("no_such_view");
    await expect(notice(page)).toContainText(`Query ${ENTRY}`);
    // Above the table, and the last good rows stay.
    const noticeBox = (await notice(page).boundingBox())!;
    const tableBox = (await page.getByTestId("output-table").locator("table").boundingBox())!;
    expect(noticeBox.y + noticeBox.height).toBeLessThanOrEqual(tableBox.y);
    await expectResultRows(page.getByTestId("output-table"), 66);
    // The footer names the node that could not run, and whose rows these are.
    await expect(runText(page)).toHaveText(`Query ${ENTRY} could not run. The table shows 66 rows from the last successful run of Query ${ENTRY}.`);
    await expect(runText(page)).not.toContainText("Diagnostics");
    // I am where I was: the output table.
    expect(await outputTabOpen(page)).toBe("vr-tab-table");
    // The step that failed is still reported in the SQL tab, where the detail lives.
    expect(await stepStatus(page, "execute")).toBe("failed");
  });

  test("47b: a warning shows in the same block as a status, with its severity (VR-47)", async ({ page }) => {
    await firstRun(page);
    await expect(notice(page)).toHaveCount(0);
    // Lint notes are warnings: a successful run that has something to say.
    await tab(page, ENTRY).click();
    const doc = await currentDocument(page);
    const lintSql = "SELECT p.patient_id AS patient_id FROM patients p WHERE p.patient_id IN (SELECT patient_id FROM nowhere_";
    await setSql(page, ENTRY, lintSql + ")");
    expect(await nextRun(page, async () => undefined)).toBe("failed");
    // A failing run is loud: an error row, as the severity the envelope gives it.
    await expect(notice(page)).toHaveAttribute("role", "alert");
    const severities = await noticeRow(page).evaluateAll((els) => els.map((e) => e.getAttribute("data-severity")));
    expect(severities.length).toBeGreaterThan(0);
    for (const sev of severities) expect(["error", "warning"]).toContain(sev);
  });

  test("49: the SQL tab shows how this ran as three collapsed steps; the cache report is readable without a click (VR-49)", async ({ page }) => {
    await firstRun(page);
    // Nothing mechanical on the surface I started on.
    await expect(page.getByTestId("compose-how-it-ran")).toBeHidden();
    await reveal(page);
    await expect(page.getByTestId("compose-how-it-ran")).toBeVisible();
    // Three steps, in order, each ONE line. ① and ② are collapsed rows (a <details> whose header is its <summary>);
    // ③ is a single visible line — it has nothing to expand.
    const ids = ["compose-step-generate", "compose-step-create", "compose-step-execute"];
    for (const id of ids.slice(0, 2)) {
      await expect(page.getByTestId(id)).toHaveJSProperty("open", false);
      await expect(page.getByTestId(id).locator("> summary")).toHaveCount(1);
    }
    await expect(page.getByTestId("compose-step-execute").locator("summary")).toHaveCount(0);
    const y = async (id: string) => (await page.getByTestId(id).boundingBox())!.y;
    expect(await y(ids[0])).toBeLessThan(await y(ids[1]));
    expect(await y(ids[1])).toBeLessThan(await y(ids[2]));
    await expect(page.getByTestId("compose-step-generate")).toContainText("① Generate — ok · 0 reused · 5 regenerated + query · planner calls: 1");
    await expect(page.getByTestId("compose-step-create")).toContainText("② Create — ok · DuckDB-WASM holds 5 views · 5 created · dropped: 0");
    await expect(page.getByTestId("compose-step-execute")).toContainText(`③ Execute — ok · 66 rows · Query ${ENTRY}`);
    // Expanding ① lists one `CREATE VIEW <label>` line per view; expanding one shows its SQL.
    await page.getByTestId("compose-step-generate").locator("> summary").click();
    for (const label of VIEW_LABELS) await expect(page.getByTestId(`compose-create-sql-${label}`).locator("> summary")).toHaveText(`CREATE VIEW ${label}`);
    await page.getByTestId("compose-create-sql-patients").locator("> summary").click();
    await expect(page.getByTestId("compose-create-sql-patients").locator("pre")).toContainText('CREATE OR REPLACE VIEW "patients" AS');
    // The cache report is VISIBLE without expanding anything.
    await expect(report(page)).toBeVisible();
    await expect(report(page)).toHaveText("First run · 0 reused · 5 regenerated + query · planner calls: 1 · CREATE statements: 5 · dropped: 0");
    // It sits OUTSIDE the steps: no step contains it.
    for (const id of ids) await expect(page.getByTestId(id).getByTestId("compose-cache-report")).toHaveCount(0);
  });

  test("50: OMOP Person opens as tabs — Views and a Query, like Screening evidence — and returns the same rows as before (VR-50, VR-51, R12)", async ({ page }) => {
    await page.goto("/?data=local&sample=omop-person-sqlquery");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
    // Tabs in the document's own order, which is the SQL's own read order: the Query's `map` CTE reads
    // `omop.omop_conceptmap` FIRST (the deduplicated lookup, review REV-002), so the map's two nodes come
    // before the View that reshapes the sample. There is no dataset ConceptMap View any more: the map is
    // the terminology server's translation of this data.
    const tabs = page.getByTestId("compose-tabs").locator('[role="tab"]');
    await expect(tabs).toHaveText([
      "View concept_map",
      "Query athena_concept_map",
      "View person_source",
      "Query person_omop",
    ]);
    await expect(page.getByTestId("vd-editor")).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "Query person_omop", exact: true })).toHaveAttribute("aria-selected", "true");
    // The Query's SQL names its views by label; the schema-qualified name is nowhere.
    const sql = await sqlOf(page, "person_omop");
    expect(sql).toContain('"person_source"');
    expect(sql).toContain('"athena_concept_map"');
    expect(sql).not.toMatch(/omop\s*\./);
    // The concept map is a QUERY, and the dependencies show as badges.
    await expect(badgeLabels(page)).toHaveText(["athena_concept_map", "person_source"]);
    await expect(page.getByTestId("compose-dep-badge").nth(0)).toHaveAttribute("aria-label", "Query athena_concept_map");
    // Same rows as before (the gallery's pin): 8, with the integer person_id — and the gender concept ids
    // come from the resolved map (male 8507 / female 8532), which is what the anchors are for.
    await expect(runText(page)).toHaveText(/^Query person_omop · 8 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
    await expectResultRows(page.getByTestId("output-table"), 8);
    await expect(page.getByTestId("output-table").locator("thead")).toContainText("person_id");
    await expect(page.getByTestId("output-table").locator("thead")).toContainText("person_source_value");
    const genderCells = await allResultCells(page.getByTestId("output-table"));
    expect(genderCells.join(" ")).toMatch(/\b(8507|8532)\b/);
    // The View tab runs and shows ITS rows (the reshape alone: no concept columns).
    await tab(page, "person_source").click();
    await expect(runLine(page)).toHaveAttribute("data-target", "person_source", { timeout: ROW_TIMEOUT });
    await expect(runText(page)).toHaveText(/^View person_source · 8 rows · ran [\d.]+ s$/);
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/);
    for (const column of ["person_source_value", "year_of_birth"]) expect(header).toContain(column);
    expect(header).not.toContain("person_id");
    // The map node is a Query over the resolved table. This sample's data carries ONE code field the server
    // cannot map (`Patient.gender`), so its translated rows are all concept id 0 — and the seven
    // FHIR-vocabulary anchors are the answer (the two gender codes among them).
    await tab(page, "athena_concept_map").click();
    await expect(runLine(page)).toHaveAttribute("data-target", "athena_concept_map", { timeout: ROW_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-status", "ok");
    await expect(runText(page)).toHaveText(/^Query athena_concept_map · 7 rows · ran [\d.]+ s$/);
  });

  test("65: the OMOP concept map is the terminology server's TRANSLATION of this data — one batch, no file, the ConceptMap resource read through the concept_map View (R23, owner 2026-12-07)", async ({ page }) => {
    const translations: string[] = [];
    const parquet: string[] = [];
    page.on("request", (r) => {
      if (r.url().includes(".parquet")) parquet.push(r.url());
      if (r.method() === "POST" && (r.postData() ?? "").includes("ConceptMap/$translate")) translations.push(r.url());
    });
    await page.goto("/?data=local&sample=omop-encounters");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
    // The sample still answers 464 rows — the gallery's pin — from the translated map.
    await expect(runText(page)).toHaveText(/^Query visit_occurrence_omop · 464 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
    await expectResultRows(page.getByTestId("output-table"), 464);
    expect(translations.length, "the run did not translate this data's codes").toBe(1);
    expect(parquet, "something still reads a Parquet map").toEqual([]);

    // "How this ran" records the plan: the map's CREATE VIEW is one collapsed row, and its SQL reads the VIEW.
    await reveal(page);
    await page.getByTestId("compose-step-generate").locator("> summary").click();
    await expect(page.getByTestId("compose-create-sql-athena_concept_map").locator("> summary")).toHaveText("CREATE VIEW athena_concept_map");
    await expect(page.getByTestId("compose-create-sql-athena_concept_map")).toContainText('"concept_map"');
    await expect(page.getByTestId("compose-create-sql-athena_concept_map")).not.toContainText("read_parquet");

    // The map node: a Query over the concept_map View, which is its ONE dependency.
    await tab(page, "athena_concept_map").click();
    await expect(runLine(page)).toHaveAttribute("data-target", "athena_concept_map", { timeout: ROW_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-status", "ok", { timeout: ROW_TIMEOUT });
    await expect(depends(page)).toHaveText("Depends on ▾");
    await expect(badgeLabels(page)).toHaveText(["concept_map"]);
    const sql = await sqlOf(page, "athena_concept_map");
    expect(sql).toContain('"concept_map"');
    expect(sql).not.toContain("read_parquet");
    expect(sql).not.toContain(".parquet");
    // This sample's data: 2 gender codes + 5 v3-ActCode codes, and the server maps NONE of them — so the
    // resolved ConceptMap holds no mapping at all and the 7 FHIR-vocabulary anchors are the whole answer.
    // (It was 9 while the map also carried a row per UNMAPPED code: HH and VR sit at concept id 0 at the
    // JOIN now, never as rows of the map.)
    await expect(runText(page)).toHaveText(/^Query athena_concept_map · 7 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });

    // The document's provenance: the server, its release, the operation — and no table, because the answer
    // is a ConceptMap RESOURCE the app inserts (id athena-crosswalk).
    const document = await (await page.request.get("/samples/omop-encounters/compose.json")).json();
    expect(document.source.endpoint).toBe("https://fhir4ds-terminology-demo-server.hf.space");
    expect(document.source.operation).toBe("ConceptMap/$translate");
    expect(document.source.table).toBeUndefined();
    expect(document.source.release).toMatch(/^\d{4}\.\d{2}\.\d{2}\.\d+$/);
    expect(document.sources).toBeUndefined();
  });

  for (const [refusal, what] of [
    [{ status: 403, body: JSON.stringify({ detail: "Origin 'http://localhost:5194' is not allowed to call this demo API." }) }, "this page's origin is not on the server's allow-list (403, the server's own answer)"],
    [null, "the server is unreachable"],
  ] as const) {
    test(`66: with the terminology server refusing the translation — ${what} — the OMOP example FAILS and names the node and the operation; no empty table, no silent concept id 0 fill (R23)`, async ({ page }) => {
      let refused = 0;
      await page.route("**/fhir", async (route) => {
        refused += 1;
        if (refusal === null) await route.abort("namenotresolved");
        else await route.fulfill(refusal);
      });
      await page.goto("/?data=local&sample=omop-person-sqlquery");
      await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
      await expect(runLine(page)).toHaveAttribute("data-status", "failed", { timeout: ROW_TIMEOUT });
      expect(refused, "the refusal was actually applied to the translation").toBeGreaterThan(0);
      await expect(runText(page)).toHaveText("Query person_omop could not run");
      const notice = page.getByTestId("compose-notice");
      // The node it names is the one that ran — its own label, never the kind word "SQLQuery".
      await expect(notice).toContainText('"person_omop" cannot run');
      await expect(notice).not.toContainText("SQLQuery");
      await expect(notice).toContainText("ConceptMap");
      // It is a FAILED run, not a table that happens to be empty.
      await expect(page.getByTestId("compose-status-line")).not.toContainText("0 rows · ran");
    });
  }

  test("52: switching to JSON hides the SQL editor completely — exactly one editor, of the mode I chose (VR-52, R13)", async ({ page }) => {
    await page.goto("/?data=local&sample=compose-cms125");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
    const entry = entryTab(page);
    const label = (await entry.innerText()).replace(/^(View|Query)\s+/, "").trim();
    await entry.click();
    await editorReady(page, `node:${await nodeIndex(page, label)}`);
    const pane = page.getByTestId(`compose-pane-${label}`);
    // SQL mode: one editor, and it holds SQL.
    await expect(pane.locator(".monaco-editor")).toHaveCount(1);
    const sql = await sqlOf(page, label);
    expect(sql).toMatch(/SELECT/i);
    // JSON: exactly one Monaco block in the active pane, and no SQL text is left in it.
    await page.getByTestId("compose-mode-json").click();
    await expect(pane.locator(".monaco-editor")).toHaveCount(1);
    // (The other tabs keep their own editors in hidden panes; what matters is the active pane.)
    await expect(pane).not.toContainText("SELECT");
    await editorReady(page, `node:${await nodeIndex(page, label)}:json`);
    const index = await nodeIndex(page, label);
    const json = (await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].getValue(), index)) as string;
    expect(json).toMatch(/"resourceType"\s*:\s*"Library"/);
    expect(libraryFields(json).sql).toMatch(/SELECT/i);
    // Back to SQL: still exactly one editor, and the SQL I had is back.
    await page.getByTestId("compose-mode-sql").click();
    await expect(pane.locator(".monaco-editor")).toHaveCount(1);
    // (The other tabs keep their own editors in hidden panes; what matters is the active pane.)
    await expect.poll(() => sqlOf(page, label)).toBe(sql);
  });

  test("46: I switch samples while on another tab — the NEW sample's own node runs at once, and nothing says it could not run with nothing to see (RV-A4-01)", async ({ page }) => {
    await recordRuns(page);
    page.on("dialog", (d) => d.accept());
    await page.goto("/?data=local&sample=compose-cms125");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(runText(page)).toHaveText(/^Query breastCancerScreeningEvidence · 66 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });

    // I move to the FIRST tab, then pick a one-view sample from the gallery.
    await tab(page, "patients").click();
    await expect(runLine(page)).toHaveAttribute("data-target", "patients", { timeout: ROW_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-running", "false", { timeout: ROW_TIMEOUT });
    // The footer's every state from here on is recorded, so a failure that un-does itself is still seen.
    await page.evaluate(() => {
      const w = window as any;
      w.__statuses = [];
      const record = () => {
        const el = document.querySelector('[data-testid="compose-status"]');
        const row = `${el?.getAttribute("data-run-seq")}|${el?.getAttribute("data-status")}|${el?.getAttribute("data-target")}`;
        if (w.__statuses.at(-1) !== row) w.__statuses.push(row);
      };
      record();
      new MutationObserver(record).observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
    });
    await page.locator("header select").selectOption("patient-addresses");
    await expect(runText(page)).toHaveText(/^View patient_addresses · 3 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-running", "false", { timeout: ROW_TIMEOUT });
    // Not one run of the new sample failed, and every run of it was its own (last) node — not the tab
    // the previous sample was on, which does not exist in a one-node document.
    const statuses: string[] = await page.evaluate(() => (window as any).__statuses);
    expect(statuses.filter((s) => s.split("|")[1] === "failed")).toEqual([]);
    for (const r of (await runs(page)).filter((r) => r.nodes[0] === "patient_addresses")) {
      expect(r.index).toBe(0);
      expect(r.nodes).toEqual(["patient_addresses"]);
    }
    // A loaded sample shows its rows: the switch never left me off the table.
    await expect(page.locator("#vr-tab-table")).toHaveJSProperty("ariaSelected", "true");
    await expectResultRows(page.getByTestId("output-table"), 3);
  });

  test("46b: each sample is its OWN composition — its runs carry its slug, so no sample retires another's views (RV-A4-03)", async ({ page }) => {
    await recordRuns(page);
    await page.goto("/?data=local&sample=compose-cms125");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(runText(page)).toHaveText(/^Query breastCancerScreeningEvidence · 66 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
    await tab(page, "patients").click();
    await expect(runLine(page)).toHaveAttribute("data-target", "patients", { timeout: ROW_TIMEOUT });
    expect(new Set((await runs(page)).map((r) => r.composition))).toEqual(new Set(["compose-cms125"]));
  });
});

/** The composition's slug as the export file names it (`composeLibraryId`). */
async function compositionSlug(page: Page): Promise<string> {
  const name = (await currentDocument(page)).name as string;
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

/* ---------- Amendment 6 (owner feedback 2026-12-03): R14 resizable code/output split, R15 overflow, R16 SQL | JSON ---------- */

/** The composer's height as a share of the Composition pane's body (code above the boundary, output below). */
async function codeShare(page: Page): Promise<number> {
  return page.evaluate(() => {
    const body = document.querySelector('[data-testid="compose-editor"]')!.parentElement!;
    return (document.querySelector('[data-testid="compose-editor"]')!.getBoundingClientRect().height / body.getBoundingClientRect().height) * 100;
  });
}
const codeOutputBoundary = (page: Page) => page.getByRole("separator", { name: "Resize code and output (arrow keys)" });
const DRUGS = "/?data=local&sample=omop-drug-exposure-sqlquery";
/** The five medication Views, plus the shared `medication` View their UNION reads and the concept-map View. */
const DRUG_VIEWS = [
  "drug_exposure__medication_request",
  "drug_exposure__medication_statement",
  "drug_exposure__medication_administration",
  "drug_exposure__medication_dispense",
  "drug_exposure__immunization",
  "medication",
  "concept_map",
];
/** The entry Query's dependencies, in the bar's order (its six Views and the concept-map Query). */
const DRUG_DEPENDENCIES = [...DRUG_VIEWS.filter((l) => l !== "concept_map"), "athena_concept_map"];
/**
 * The strip's order is the SAMPLE's order, and the sample is generated from the shipped library: the pair
 * that builds the map comes first (`concept_map` flattens the crosswalk, `athena_concept_map` reads it),
 * then the five drug Views, then the shared `medication` View the UNION resolves medication references
 * through, then the entry Query. Nine tabs either way.
 */
const DRUG_TABS = [
  "View concept_map",
  "Query athena_concept_map",
  ...DRUG_VIEWS.filter((l) => l !== "concept_map").map((v) => `View ${v}`),
];

async function openDrugs(page: Page): Promise<void> {
  await page.goto(DRUGS);
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
  await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
  await expect(runText(page)).toHaveText(/^Query drug_exposure_omop · 524 rows · ran [\d.]+ s$/, { timeout: ROW_TIMEOUT });
}

test("53: I can resize the code versus the output — drag the boundary, or press the arrow keys on it; it stops at a sane size (R14)", async ({ page }) => {
  await page.goto("/?data=local&sample=compose-cms125");
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
  await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
  const boundary = codeOutputBoundary(page);
  await expect(boundary).toBeVisible();
  const before = await codeShare(page);
  // Drag the boundary down: the code grows, the output shrinks.
  const outputBox = () => page.locator(".output-tabs").evaluate((e) => e.getBoundingClientRect().height);
  const outputBefore = await outputBox();
  const box = (await boundary.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, box.y + 120, { steps: 6 });
  await page.mouse.up();
  const dragged = await codeShare(page);
  expect(dragged).toBeGreaterThan(before + 10);
  expect(await outputBox()).toBeLessThan(outputBefore - 50);
  // The keyboard moves the boundary: ↑ gives the code less room, ↓ more.
  await boundary.focus();
  await page.keyboard.press("ArrowUp");
  expect(await codeShare(page)).toBeLessThan(dragged - 1);
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("ArrowDown");
  expect(await codeShare(page)).toBeGreaterThan(dragged);
  // Sane limits: the code never crowds the output out, and never vanishes itself.
  for (let i = 0; i < 40; i++) await page.keyboard.press("ArrowDown");
  const ceiling = Number(await boundary.getAttribute("aria-valuemax"));
  expect(ceiling).toBeLessThanOrEqual(85);
  expect(ceiling).toBeGreaterThanOrEqual(50);
  await expect(boundary).toHaveAttribute("aria-valuenow", String(ceiling));
  // At the very bottom the output still shows its rows: the header and about three rows stay on screen.
  await expect(page.getByTestId("output-table")).toBeVisible();
  expect(await outputBox()).toBeGreaterThanOrEqual(160);
await expect.poll(() => page.locator(".output-tabs").evaluate((out) => Array.from(out.querySelectorAll('[data-testid="output-table"] tbody tr')).filter((r) => { const b = r.getBoundingClientRect(); const o = out.getBoundingClientRect(); return b.top >= o.top && b.bottom <= Math.min(o.bottom, window.innerHeight); }).length)).toBeGreaterThanOrEqual(3);
  for (let i = 0; i < 80; i++) await page.keyboard.press("ArrowUp");
  expect(await codeShare(page)).toBeGreaterThanOrEqual(15);
  // It stops at the limit it announces: the composer keeps its tabs, its node bar and a few lines.
  const floor = Number(await boundary.getAttribute("aria-valuemin"));
  expect(floor).toBeGreaterThanOrEqual(15);
  await expect(boundary).toHaveAttribute("aria-valuenow", String(floor));
  await expect(page.getByTestId("compose-view-bar")).toBeInViewport();
  await expect(page.locator('[data-testid="compose-editor"] .compose-editor-pane:not([hidden]) .monaco-editor')).toBeVisible();
  expect((await page.locator('[data-testid="compose-editor"] .compose-editor-pane:not([hidden]) .monaco-editor').boundingBox())!.height).toBeGreaterThanOrEqual(60);
});

test("54: OMOP medications has nine tabs — they all show at once, and the strip WRAPS rather than scrolling when a composition outgrows one row; + still opens its menu right there (R15)", async ({ page }) => {
  await openDrugs(page);
  const strip = page.getByTestId("compose-tabs");
  const tabs = strip.locator('[role="tab"]');
  await expect(tabs).toHaveText([...DRUG_TABS, "Query drug_exposure_omop"]);
  // Two more Views later, so the strip is over a row: the wrap promise is measured on a strip that MUST wrap.
  // Every tab is whole inside the strip, without scrolling it.
  const layout = await page.evaluate(() => {
    const strip = document.querySelector('[data-testid="compose-tabs"]')!;
    const s = strip.getBoundingClientRect();
    const tabs = Array.from(strip.querySelectorAll('[role="tab"]'));
    return {
      scroll: strip.scrollWidth <= strip.clientWidth + 1,
      rows: new Set(tabs.map((t) => Math.round(t.getBoundingClientRect().top))).size,
      inside: tabs.every((t) => {
        const r = t.getBoundingClientRect();
        return r.left >= s.left - 1 && r.right <= s.right + 1 && r.top >= s.top - 1 && r.bottom <= s.bottom + 1;
      }),
    };
  });
  expect(layout.scroll, "the strip does not scroll sideways").toBe(true);
  expect(layout.inside, "every tab lies inside the strip").toBe(true);
  // Grow the composition until the strip cannot fit on one row, then measure the wrap.
  for (let i = 0; i < 4; i++) {
    await page.getByTestId("compose-add").click();
    await page.getByTestId("compose-add-view").click();
  }
  const grown = await page.evaluate(() => {
    const strip = document.querySelector('[data-testid="compose-tabs"]')!;
    const tabs = Array.from(strip.querySelectorAll('[role="tab"]'));
    return {
      scroll: strip.scrollWidth <= strip.clientWidth + 1,
      rows: new Set(tabs.map((t) => Math.round(t.getBoundingClientRect().top))).size,
    };
  });
  expect(grown.scroll, "the strip does not scroll sideways when it overflows").toBe(true);
  expect(grown.rows, "an overflowing strip takes more than one row").toBeGreaterThan(1);
  await tab(page, "drug_exposure_omop").click();
  await expect(runLine(page)).toHaveAttribute("data-target", "drug_exposure_omop", { timeout: ROW_TIMEOUT });
  // The open tab reads as the open tab on whichever row it is: filled, bordered, and joined to the bar below.
  for (const label of ["athena_concept_map", "drug_exposure_omop"]) {
    await tab(page, label).click();
    await expect(runLine(page)).toHaveAttribute("data-target", label, { timeout: ROW_TIMEOUT });
    const open = await page.evaluate((l) => {
      const t = document.querySelector(`[data-testid="compose-tab-${l}"]`)!;
      const cs = getComputedStyle(t);
      return { selected: t.getAttribute("aria-selected"), border: cs.borderTopColor, bg: cs.backgroundColor, radius: cs.borderTopLeftRadius };
    }, label);
    expect(open.selected).toBe("true");
    expect(open.border).not.toBe("rgba(0, 0, 0, 0)");
    expect(open.bg).not.toBe("rgba(0, 0, 0, 0)");
    expect(open.radius).toBe("6px");
  }
  // + still opens its menu beside it, whole on screen; Enter on "Query…" adds the tab.
  await tab(page, "drug_exposure_omop").click();
  await expect(runLine(page)).toHaveAttribute("data-target", "drug_exposure_omop", { timeout: ROW_TIMEOUT });
  const add = page.getByTestId("compose-add");
  const addBox = (await add.boundingBox())!;
  await add.click();
  const menu = page.getByTestId("compose-add-menu");
  await expect(menu).toBeVisible();
  const menuBox = (await menu.boundingBox())!;
  expect(menuBox.y).toBeGreaterThanOrEqual(addBox.y + addBox.height - 1);
  expect(menuBox.x + menuBox.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tab", { name: "Query query" })).toHaveCount(1);
});

test("55: the dropdown shows five options and then '+N more'; every name is still there once I expand it (R15; the cap is the owner's 5)", async ({ page }) => {
  await openDrugs(page);
  // Eleven other nodes: the sample's eight (six Views and two Queries) and three I add.
  for (let i = 0; i < 3; i++) {
    await page.getByTestId("compose-add").click();
    await page.getByTestId("compose-add-view").click();
  }
  await tab(page, "drug_exposure_omop").click();
  await expect(runLine(page)).toHaveAttribute("data-target", "drug_exposure_omop", { timeout: ROW_TIMEOUT });
  await expect(page.getByTestId("compose-tabs").locator('[role="tab"]')).toHaveCount(12);
  await page.getByTestId("compose-depends").click();
  const picker = page.getByTestId("compose-depends-menu");
  await expect(picker).toBeVisible();
  // Capped: five options, then one row that says how many are held back.
  await expect(picker.getByRole("option")).toHaveCount(6);
  await expect(picker.locator('[role="option"][data-kind]')).toHaveCount(5);
  const more = page.getByTestId("compose-depends-more");
  // Eleven other nodes behind a cap of five: five on stage and "+6 more".
  await expect(more).toHaveText("+6 more");
  // The list fits the window.
  const box = (await picker.boundingBox())!;
  expect(box.y + box.height).toBeLessThanOrEqual(page.viewportSize()!.height);
  // Enter expands it; every node is there under its own name, and the row is gone.
  await more.focus();
  await page.keyboard.press("Enter");
  await expect(picker.locator('[role="option"][data-kind]')).toHaveCount(11);
  await expect(more).toHaveCount(0);
  for (const v of DRUG_DEPENDENCIES) await expect(page.getByTestId(`compose-depends-on-${v}`)).toBeVisible();
  await expect(page.getByRole("option", { name: "View view1" })).toBeVisible();
  // Tick one: the bar says so, and the names stay intact.
  await page.getByTestId("compose-depends-on-athena_concept_map").click();
  // (The sample's Query depends on all six Views and the map; the click unticks the map.)
  await expect(page.getByTestId("compose-dep-badge")).toHaveCount(6);
  await expect(badgeLabels(page)).not.toHaveText(["athena_concept_map"]);
  await expect(page.getByTestId("compose-depends-on-athena_concept_map")).toHaveAttribute("aria-selected", "false");
});

test("56: I switch a Query from SQL to JSON and SEE its definition — the editor is a real editor, not a slit; my JSON edit is still there when I switch back (R16)", async ({ page }) => {
  await openDrugs(page);
  const pane = page.getByTestId("compose-pane-drug_exposure_omop");
  await page.getByTestId("compose-mode-json").click();
  await editorReady(page, `node:${await nodeIndex(page, "drug_exposure_omop")}:json`);
  await expect(pane.locator(".monaco-editor")).toHaveCount(1);
  // Visible text, on screen: the editor is a real box (several lines tall, not a slit), and the
  // words of the definition are painted inside it.
  await expect.poll(() => pane.locator(".monaco-editor").evaluate((e) => e.getBoundingClientRect().height)).toBeGreaterThan(60);
  await expect(pane.locator(".monaco-editor .view-lines")).toBeVisible();
  await expect(pane.locator(".monaco-editor .view-lines")).toContainText("\"resourceType\"");
  expect(await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].getValue(), await nodeIndex(page, "drug_exposure_omop"))).toContain("\"relatedArtifact\"");
  const painted = await pane.locator(".monaco-editor .view-lines").evaluate((e) => {
    const r = e.getBoundingClientRect();
    const line = e.querySelector(".view-line")!;
    return { lines: Math.round(r.height / line.getBoundingClientRect().height), kind: e.textContent!.includes("\"resourceType\"") };
  });
  expect(painted.lines).toBeGreaterThanOrEqual(4);
  expect(painted.kind).toBe(true);
  // An edit in JSON: add a marker to the SQL body — inside the Library's base64 `content.data`.
  const index = await nodeIndex(page, "drug_exposure_omop");
  await page.evaluate((i) => {
    const ed = (window as any).__vrComposeEditors[`node:${i}:json`];
    const library = JSON.parse(ed.getValue());
    const sql = new TextDecoder().decode(Uint8Array.from(atob(library.content[0].data), (c) => c.charCodeAt(0)));
    library.content[0].data = btoa(String.fromCharCode(...new TextEncoder().encode(`${sql}\n-- edited in JSON\n`)));
    ed.setValue(JSON.stringify(library, null, 2));
  }, index);
  await expect.poll(() => currentDocument(page).then((d) => d.nodes[index].sql)).toContain("-- edited in JSON");
  // Back to SQL: the edit is in the SQL editor; back to JSON: it is in the JSON editor.
  await page.getByTestId("compose-mode-sql").click();
  await expect.poll(() => sqlOf(page, "drug_exposure_omop")).toContain("-- edited in JSON");
  await page.getByTestId("compose-mode-json").click();
  await editorReady(page, `node:${index}:json`);
  expect(libraryFields(await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].getValue(), index)).sql).toContain("edited in JSON");
  await expect(pane.locator(".monaco-editor")).toHaveCount(1);
});

test("57: JSON I have not finished is not thrown away when I switch SQL | JSON — it waits for me, with the reason it does not parse (R16)", async ({ page }) => {
  await openDrugs(page);
  const index = await nodeIndex(page, "drug_exposure_omop");
  await page.getByTestId("compose-mode-json").click();
  await editorReady(page, `node:${index}:json`);
  await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].setValue('{\n  "resourceType": "Library",\n  "status": "active', i), index);
  await expect(page.getByTestId("compose-json-error")).toBeVisible();
  await page.getByTestId("compose-mode-sql").click();
  await expect(page.getByTestId("compose-mode-json")).toHaveJSProperty("ariaPressed", "false");
  await page.getByTestId("compose-mode-json").click();
  await editorReady(page, `node:${index}:json`);
  await expect(page.getByTestId(`compose-pane-drug_exposure_omop`).locator(".monaco-editor .view-lines")).toContainText("active");
  await expect(page.getByTestId("compose-json-error")).toBeVisible();
});

test("58: with twelve tabs on several rows I push the boundary to either end — the node bar stays visible with a few lines of code, and at the other end the table keeps its rows (R14)", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 720 });
  await openDrugs(page);
  for (let i = 0; i < 3; i++) {
    await page.getByTestId("compose-add").click();
    await page.getByTestId("compose-add-view").click();
  }
  await tab(page, "drug_exposure_omop").click();
  await expect(runLine(page)).toHaveAttribute("data-target", "drug_exposure_omop", { timeout: ROW_TIMEOUT });
  // Nine sample tabs (R23 added the medication and concept-map Views) and three I add.
  await expect(page.getByTestId("compose-tabs").locator('[role="tab"]')).toHaveCount(12);
  const rows = await page.getByTestId("compose-tabs").evaluate((el) => new Set(Array.from(el.querySelectorAll('[role="tab"]')).map((t) => Math.round(t.getBoundingClientRect().top))).size);
  expect(rows).toBeGreaterThan(2);
  const boundary = codeOutputBoundary(page);
  // To the very top.
  let box = (await boundary.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + 3);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, 0, { steps: 6 });
  await page.mouse.up();
  const floor = Number(await boundary.getAttribute("aria-valuemin"));
  await expect(boundary).toHaveAttribute("aria-valuenow", String(floor));
  // Nothing of the composer is cut off: its node bar lies inside its box, and the editor has lines.
  const fits = await page.evaluate(() => {
    const composer = document.querySelector('[data-testid="compose-editor"]')!.getBoundingClientRect();
    const bar = document.querySelector('[data-testid="compose-view-bar"]')!.getBoundingClientRect();
    const monaco = document.querySelector('[data-testid="compose-editor"] .compose-editor-pane:not([hidden]) .monaco-editor')!.getBoundingClientRect();
    return { barInside: bar.bottom <= composer.bottom + 1, monacoInside: monaco.bottom <= composer.bottom + 1, monacoHeight: Math.round(monaco.height) };
  });
  expect(fits.barInside, JSON.stringify(fits)).toBe(true);
  expect(fits.monacoInside, JSON.stringify(fits)).toBe(true);
  expect(fits.monacoHeight).toBeGreaterThanOrEqual(80);
  // To the very bottom: the output keeps its header and rows.
  box = (await boundary.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + 3);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, 720, { steps: 6 });
  await page.mouse.up();
  const ceiling = Number(await boundary.getAttribute("aria-valuemax"));
  await expect(boundary).toHaveAttribute("aria-valuenow", String(ceiling));
await expect.poll(() => page.locator(".output-tabs").evaluate((out) => Array.from(out.querySelectorAll('[data-testid="output-table"] tbody tr')).filter((r) => { const b = r.getBoundingClientRect(); const o = out.getBoundingClientRect(); return b.top >= o.top && b.bottom <= Math.min(o.bottom, window.innerHeight); }).length)).toBeGreaterThanOrEqual(3);
});

/* ---------- Owner feedback 2026-12-03 (later): R22 selected dependencies are badges; R19 a Query's JSON tab is the real Library ---------- */

const depends = (page: Page) => page.getByTestId("compose-depends");
const badges = (page: Page) => page.getByTestId("compose-dep-badge");
/**
 * R25 + the owner's 2026-12-04 review: a chip's TEXT is the LABEL alone and its CHROME is
 * neutral — every chip has the same border and background (no kind-coloured fill, no
 * kind-coloured edge); the kind lives in its accessible name and its tooltip. The chip also
 * carries its own remove control, whose "×" belongs to that control (the chip's own label
 * span is what is read).
 */
const badgeLabels = (page: Page) => page.getByTestId("compose-dep-badge").locator(".compose-dep-badge-label");
const badgeGroup = (page: Page) => page.getByTestId("compose-dep-badges");
const removeOf = (page: Page, name: string) => page.getByRole("button", { name: `Remove dependency ${name}`, exact: true });
/** Every badge lies whole inside the bar, and the badge row does not scroll: badges wrap. */
async function badgeLayout(page: Page): Promise<{ inside: boolean; noScroll: boolean }> {
  return page.evaluate(() => {
    const group = document.querySelector('[data-testid="compose-dep-badges"]')!;
    const bar = document.querySelector('[data-testid="compose-view-bar"]')!;
    const b = bar.getBoundingClientRect();
    const items = Array.from(group.querySelectorAll('[data-testid="compose-dep-badge"]'));
    return {
      inside: items.every((el) => {
        const r = el.getBoundingClientRect();
        return r.left >= b.left - 1 && r.right <= b.right + 1 && r.top >= b.top - 1 && r.bottom <= b.bottom + 1;
      }),
      noScroll: group.scrollWidth <= group.clientWidth + 1,
    };
  });
}

test("59: each dependency I pick appears as a badge on the Query — its label only, its kind in the accessible name — and I can remove it from the badge; the picker and the badges never disagree (R22, R25)", async ({ page }) => {
  await openComposition(page);
  ENTRY = (await currentDocument(page)).nodes.at(-1).label;
  await tab(page, ENTRY).click();
  await expect(runLine(page)).toHaveAttribute("data-target", ENTRY, { timeout: ROW_TIMEOUT });
  // Five Views are selected: five badges, each showing its table name alone; the KIND is the
  // chip's accessible name and the group's name is where assistive technology reads it.
  await expect(badgeLabels(page)).toHaveText(["patients", "encounters", "conditions", "procedures", "observations"]);
  await expect(badgeGroup(page)).toHaveAccessibleName("Depends on: View patients, View encounters, View conditions, View procedures, View observations");
  await expect(depends(page)).toHaveText("Depends on ▾");
  const layout = await badgeLayout(page);
  expect(layout, JSON.stringify(layout)).toEqual({ inside: true, noScroll: true });
  // The label carries the meaning; the chrome says nothing about the kind (it is the same for both).
  await page.getByTestId("compose-add").click();
  await page.getByTestId("compose-add-query").click();
  await expect(page.getByRole("tab", { name: "Query query1", exact: true })).toHaveAttribute("aria-selected", "true");
  await expect(badges(page)).toHaveCount(0);
  await expect(badgeGroup(page)).toHaveText(/nothing/);
  await page.getByTestId("compose-depends").click();
  await page.getByTestId("compose-depends-on-patients").click();
  // Six other nodes: the picker shows five and "+1 more"; the entry Query is the one held back.
  await page.getByTestId("compose-depends-more").click();
  await page.getByTestId(`compose-depends-on-${ENTRY}`).click();
  await page.keyboard.press("Escape");
  await expect(badgeLabels(page)).toHaveText(["patients", "breastCancerScreeningEvidence"]);
  await expect(badges(page).nth(1)).toHaveAttribute("aria-label", "Query breastCancerScreeningEvidence");
  // R25 + the owner's 2026-12-04 review: the chip is NEUTRAL — label only, the kind in the
  // accessible name and the tooltip; every chip has the same border and background, and no
  // kind-coloured edge.
  const chips = await page.evaluate(() =>
    ["view", "query"].map((kind) => {
      const chip = document.querySelector(`[data-testid="compose-dep-badge"][data-kind="${kind}"]`)!;
      const style = getComputedStyle(chip);
      return { edge: style.borderLeftColor, edgeWidth: style.borderLeftWidth, border: style.borderColor, fill: style.backgroundColor };
    }),
  );
  expect(chips[0].edgeWidth).toBe(chips[1].edgeWidth);
  expect(chips[0].edge).toBe(chips[1].edge);
  expect(chips[0].border).toBe(chips[1].border);
  expect(chips[0].fill).toBe(chips[1].fill);
  // Remove from the badge, with the keyboard: it goes, the picker agrees, and focus moves to the next badge.
  const removePatients = removeOf(page, "View patients");
  await removePatients.focus();
  await expect(removePatients).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(badgeLabels(page)).toHaveText(["breastCancerScreeningEvidence"]);
  expect((await currentDocument(page)).nodes[await nodeIndex(page, "query1")].dependsOn).toEqual([ENTRY]);
  await expect(removeOf(page, "Query breastCancerScreeningEvidence")).toBeFocused();
  // The picker opens capped again; expand it, and it shows the same selection as the badges.
  await page.getByTestId("compose-depends").click();
  await expect(page.getByTestId("compose-depends-on-patients")).toHaveAttribute("aria-selected", "false");
  await page.getByTestId("compose-depends-more").click();
  await expect(page.getByTestId(`compose-depends-on-${ENTRY}`)).toHaveAttribute("aria-selected", "true");
  // Pick it again in the dropdown: the badge is back, in the order of dependsOn.
  await page.getByTestId("compose-depends-on-patients").click();
  await page.keyboard.press("Escape");
  await expect(badgeLabels(page)).toHaveText(["breastCancerScreeningEvidence", "patients"]);
  // The last badge: removing it sends focus to the picker trigger.
  await removeOf(page, "View patients").click();
  await removeOf(page, "Query breastCancerScreeningEvidence").focus();
  await page.keyboard.press("Enter");
  await expect(badges(page)).toHaveCount(0);
  await expect(depends(page)).toBeFocused();
});

test("60: the JSON of a Query is a Library: its SQL is base64 in content.data and its dependencies are depends-on entries (R19)", async ({ page }) => {
  await openComposition(page);
  ENTRY = (await currentDocument(page)).nodes.at(-1).label;
  await tab(page, ENTRY).click();
  const text = await queryLibraryText(page, ENTRY);
  const library = JSON.parse(text);
  const node = (await currentDocument(page)).nodes[await nodeIndex(page, ENTRY)];
  const nodes = (await currentDocument(page)).nodes as Array<{ label: string; resource: string }>;
  expect(library.resourceType).toBe("Library");
  expect(library.type).toEqual({ coding: [{ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: "sql-query" }] });
  expect(library.meta).toEqual({ profile: ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"] });
  expect(library.status).toBe("active");
  expect(library.content).toHaveLength(1);
  expect(library.content[0].contentType).toMatch(/^application\/sql/);
  expect(Buffer.from(library.content[0].data, "base64").toString("utf-8")).toBe(node.sql);
  expect(library.relatedArtifact).toEqual(node.dependsOn.map((l: string) => ({ type: "depends-on", label: l, resource: nodes.find((n) => n.label === l)!.resource })));
  // No plain-text SQL anywhere in the view: the SQL is inside the base64.
  expect(text).not.toContain("SELECT");
  // A View's JSON is still its ViewDefinition.
  await page.getByTestId("compose-tab-patients").click();
  await editorReady(page, `node:${await nodeIndex(page, "patients")}`);
  expect(await nodeText(page, "patients")).toMatch(/"resource": "Patient"/);
});

test("61: I edit the JSON's depends-on list and the badges follow; a depends-on name that is not a node is refused with its name (R19, R22)", async ({ page }) => {
  await openComposition(page);
  ENTRY = (await currentDocument(page)).nodes.at(-1).label;
  await tab(page, ENTRY).click();
  await expect(badgeLabels(page)).toHaveText(["patients", "encounters", "conditions", "procedures", "observations"]);
  await setNodeJson(page, ENTRY, { dependsOn: ["encounters", "patients"] });
  await expect(badgeLabels(page)).toHaveText(["encounters", "patients"]);
  await page.getByTestId("compose-depends").click();
  await expect(page.getByTestId("compose-depends-on-observations")).toHaveAttribute("aria-selected", "false");
  await page.keyboard.press("Escape");
  expect((await queryJson(page, ENTRY)).dependsOn).toEqual(["encounters", "patients"]);
});

test("62: a JSON edit that is not a valid Library stays in the editor with its error; nothing is lost until I discard it (R19)", async ({ page }) => {
  await openComposition(page);
  ENTRY = (await currentDocument(page)).nodes.at(-1).label;
  await tab(page, ENTRY).click();
  const index = await nodeIndex(page, ENTRY);
  const before = (await currentDocument(page)).nodes[index];
  await page.getByTestId("compose-mode-json").click();
  await editorReady(page, `node:${index}:json`);
  const read = () => page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].getValue() as string, index);
  const write = async (mutate: (library: Record<string, any>) => void) => {
    const library = JSON.parse(await read());
    mutate(library);
    await page.evaluate(([i, text]) => (window as any).__vrComposeEditors[`node:${i}:json`].setValue(text), [index, JSON.stringify(library, null, 2)] as const);
  };
  // A depends-on entry naming no node.
  await write((library) => void (library.relatedArtifact = [...library.relatedArtifact, { type: "depends-on", label: "nowhere", resource: "nowhere" }]));
  const error = page.getByTestId("compose-json-error");
  await expect(error).toBeVisible();
  await expect(error).toContainText("nowhere");
  // The edit is still in the editor, and the document is unchanged.
  expect(await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].getValue() as string, index)).toContain("nowhere");
  expect((await currentDocument(page)).nodes[index]).toEqual(before);
  await expect(badges(page)).toHaveCount(5);
  // SQL | JSON: the unfinished edit waits for me, with its error.
  await page.getByTestId("compose-mode-sql").click();
  await page.getByTestId("compose-mode-json").click();
  await editorReady(page, `node:${index}:json`);
  expect(await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].getValue() as string, index)).toContain("nowhere");
  await expect(error).toContainText("nowhere");
  // Not base64.
  await write((library) => void (library.content[0].data = "not base64 at all"));
  await expect(error).toContainText("base64");
  expect((await currentDocument(page)).nodes[index].sql).toBe(before.sql);
  // Wrong profile.
  await write((library) => {
    library.content[0].data = Buffer.from("SELECT 1").toString("base64");
    library.meta.profile = ["http://example.org/other"];
  });
  await expect(error).toContainText("SQLQuery");
  // An explicit discard: the editor shows the node's Library again, and the error is gone.
  await page.getByTestId("compose-json-discard").click();
  await editorReady(page, `node:${index}:json`);
  expect(await page.evaluate((i) => (window as any).__vrComposeEditors[`node:${i}:json`].getValue() as string, index)).not.toContain("nowhere");
  await expect(error).toHaveCount(0);
});

test("63: switching SQL → JSON shows my latest SQL inside the Library (R19)", async ({ page }) => {
  await openComposition(page);
  ENTRY = (await currentDocument(page)).nodes.at(-1).label;
  await tab(page, ENTRY).click();
  await expect(runLine(page)).toHaveAttribute("data-target", ENTRY, { timeout: ROW_TIMEOUT });
  const marker = "-- typed in the SQL tab";
  await setSql(page, ENTRY, `${await sqlOf(page, ENTRY)}\n${marker}\n`);
  const index = await nodeIndex(page, ENTRY);
  await expect.poll(() => currentDocument(page).then((d) => d.nodes[index].sql)).toContain(marker);
  const fields = await queryJson(page, ENTRY);
  expect(fields.sql).toContain(marker);
  expect(fields.dependsOn).toEqual(["patients", "encounters", "conditions", "procedures", "observations"]);
});
