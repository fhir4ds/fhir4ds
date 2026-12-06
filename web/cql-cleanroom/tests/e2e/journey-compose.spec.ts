/**
 * JOURNEY tests for composing several views in one SQLQuery — the CQL
 * Cleanroom's acceptance matrix (feature plan §8.1, CR-1 … CR-15), written
 * from the plan's promises in a user's words.
 *
 * Run on a TEMPORARY preview port (5176 belongs to another session):
 *   npx playwright test -c playwright.compose.config.ts tests/e2e/journey-compose.spec.ts
 * The default cms125 example is evaluated first: a composition that reads
 * MeasureReports needs the CQL's output, and "evaluate first" is the natural
 * order (plan §5.3). The cache is observed by COUNTERS on the
 * `compose-cache-report` line, never by a clock.
 *
 * Amendment 2 (owner feedback 2026-12-02): the tab I am on is what runs.
 * Amendment 4 ("one canvas", ported from the viewing room): every tab is a
 * View or a Query; NO Run button — a tab change or an edit runs the active
 * node by itself; the run's status is one line in the results FOOTER
 * (`compose-status`, `data-run-seq`). The steps and the counters live under the
 * SQL tab, with "How this ran" (2026-12-04: no separate tab — the steps render
 * under the SQL, exactly as the viewing room does): every read of them is
 * preceded by `reveal(page)`.
 *
 * R24 (owner clarification 2026-12-03): in the Cleanroom the composer's
 * NODE TABS live in the LEFT pane. A composition's Views and Queries are rows
 * of the Views drawer (2026-12-04: the NAME only, like every other drawer row —
 * the kind and what a View reads are the row's accessible name/tooltip, and the
 * read is the pane's `Reads` control); picking one opens the composition in the
 * MAIN area on that node, and the main area repeats no tab strip. The journeys' promise "I pick a node" is
 * the same — the node is picked in the drawer now (the rows keep the canvas's
 * test ids: `sqlquery-tab-view-<label>` / `sqlquery-tab-query-<label>`).
 * Renaming and removing a node happen in the drawer too.
 *
 * Amendment 6 (owner feedback 2026-12-03 — the viewing room's canvas, ported):
 * there is NO Diagnostics tab and no composition header; every error and
 * warning of the last run is the notice block above the table. The boundary
 * between the code and the results is resizable (drag or arrow keys); the
 * tab strip wraps instead of scrolling sideways; the Depends-on picker caps
 * its list with a "+N more" row; SQL | JSON is one editor and never shows
 * nothing.
 */

import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { readFileSync, readdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { bootDemoReady, bootTextReady } from "./bootText";
import { importBundleResources } from "./dataset";

const STEP_TIMEOUT = 120_000;
const pane = (page: Page) => page.getByTestId("sqlquery-pane");
const report = (page: Page) => page.getByTestId("compose-cache-report");
/** A step's status row lives under the SQL tab (always rendered; the tab only hides it). */
const status = (page: Page, step: "generate" | "create" | "execute") =>
  page.getByTestId(`compose-step-${step}`).getAttribute("data-status");
const runLine = (page: Page) => page.getByTestId("compose-status");
const line = (page: Page) => page.getByTestId("compose-status-line");
/** The starter's Query — the composition's entry (its last node). */
const ENTRY = "reports_with_demographics";
const entryTab = (page: Page) => page.getByTestId(`sqlquery-tab-query-${ENTRY}`);
/**
 * R30: the console has ONE output surface in four tabs (Results | SQL | CQL | AST).
 * The SQL tab shows the SQL itself (the generated CREATE VIEW statements then the
 * executed statement) AND — the owner's 2026-12-04 review — the run's three steps
 * and cache counters under it, exactly as the viewing room does.
 */
const reveal = (page: Page) => page.getByTestId("console-tab-sql").click();
/** The SQL tab (the same surface: the steps are under the SQL). */
const revealSql = (page: Page) => page.getByTestId("console-tab-sql").click();
/** The notice block above the table: every error or warning of the last run (never rendered on a clean run). */
const notice = (page: Page) => page.getByTestId("compose-notice");
/** No Diagnostics tab exists any more (Amendment 6): neither by test id, nor by name. */
const noDiagnosticsTab = (page: Page) =>
  Promise.all([
    expect(page.getByTestId("sqlquery-out-tab-diagnostics")).toHaveCount(0),
    expect(pane(page).getByRole("tab", { name: /Diagnostics/i })).toHaveCount(0),
  ]);
const tab = (page: Page, label: string) => page.getByTestId(`sqlquery-tab-view-${label}`);
/** R24: the drawer's node rows of the composition the main area shows (its id is on the pane). */
async function openCompositionRows(page: Page) {
  const id = await pane(page).getAttribute("data-composition");
  if (!id) throw new Error("the open pane is not a composition");
  return page.locator(`[data-composition="${id}"][data-testid="compose-node-row"]`);
}
/**
 * R24: rename a node in the drawer — right-click its row, Rename, type. An allowed name is
 * committed (Enter); a refused one stays at the input with its reason (nothing is committed).
 */
async function renameNode(page: Page, kind: "view" | "query", label: string, to: string): Promise<void> {
  const row = page.getByTestId(`sqlquery-tab-${kind}-${label}`);
  await row.click({ button: "right" });
  await page.getByTestId("nav-context-menu").getByRole("menuitem", { name: "Rename", exact: true }).click();
  const input = page.getByTestId("sqlquery-view-label");
  await expect(input).toBeVisible();
  await input.fill(to);
  if ((await input.getAttribute("aria-invalid")) !== "true") await input.press("Enter");
}
const renameView = (page: Page, label: string, to: string) => renameNode(page, "view", label, to);
const tableRows = (page: Page) => page.getByTestId("output-table").locator("tbody tr");

/**
 * WHAT THE TABLE SHOWS — its header and its rows, WITHOUT the results footer. The footer carries the
 * run's own timing (`… ran 0.1 s`, owner batch 6, 2026-12-05: the pager and the statistics are one row
 * under the table), which is a measurement of the run, never a property of the answer: comparing a
 * result before and after a re-run must not pass or fail on it.
 */
const resultText = (page: Page) => page.getByTestId("output-table").locator("table").innerText();

/**
 * A node's result is PAGED (owner batch 5, 2026-12-05 — "make the view/query results pagable like the
 * other section results"). The table shows ONE page (`RESULT_PAGE_SIZE` = 10, the same size the CQL and
 * measure tables page at) and the pager names the WHOLE result, so a truncated result can never read as
 * a small one: every assertion below checks both the page and the total.
 */
const RESULTS_PER_PAGE = 10;
const resultRange = (page: Page) => page.getByTestId("output-table-range");
/** How many rows the result HAS — the pager's own total, never the page's row count. */
async function resultTotal(page: Page): Promise<number> {
  const text = (await resultRange(page).textContent()) ?? "";
  const match = /of ([\d,]+)\s*$/.exec(text.trim());
  return Number((match?.[1] ?? "0").replace(/,/g, ""));
}
async function expectResultRows(page: Page, total: number): Promise<void> {
  const shown = Math.min(total, RESULTS_PER_PAGE);
  await expect(tableRows(page)).toHaveCount(shown, { timeout: STEP_TIMEOUT });
  await expect(resultRange(page)).toHaveText(`${total === 0 ? "0" : `1–${shown}`} of ${total.toLocaleString("en-US")}`, {
    timeout: STEP_TIMEOUT,
  });
}

/**
 * T4c (R21/R24): the MAIN area is the SHARED pane (`@fhir4ds/compose-ui`) — its editors are Monaco,
 * not a textarea — so a journey types through the pane's own `editorState` hooks, which the app
 * publishes: `__crComposeEditors` (keyed `node:<i>` for a node's own editor, `node:<i>:json` for a
 * Query's Library) and `__crComposeActiveEditor` (the one on screen — the SQL editor, or the JSON
 * view after SQL | JSON).
 */
async function activeEditorText(page: Page): Promise<string> {
  // The pane publishes its editors after every render: wait for the hook, then read it.
  await page.waitForFunction(() => Boolean((window as any).__crComposeActiveEditor), null, { timeout: STEP_TIMEOUT });
  return page.evaluate(() => String((window as any).__crComposeActiveEditor.getValue()));
}
async function setActiveEditorText(page: Page, next: string): Promise<void> {
  await page.waitForFunction(() => Boolean((window as any).__crComposeActiveEditor), null, { timeout: 30_000 });
  await page.evaluate((t) => (window as any).__crComposeActiveEditor.setValue(t), next);
}
/** The active editor's text as a JSON object, once it holds one (the editor re-mounts when the node changes). */
async function activeJson(page: Page): Promise<Record<string, unknown>> {
  let out: Record<string, unknown> = {};
  await expect
    .poll(async () => {
      try {
        out = JSON.parse(await activeEditorText(page)) as Record<string, unknown>;
        return true;
      } catch {
        return false;
      }
    }, { timeout: STEP_TIMEOUT })
    .toBe(true);
  return out;
}
/** A Query's Library (R19): its `relatedArtifact` `depends-on` labels, in order. */
const libraryLabels = (library: Record<string, unknown>): string[] =>
  ((library.relatedArtifact as Array<{ type?: string; label?: string }> | undefined) ?? [])
    .filter((a) => a.type === "depends-on")
    .map((a) => String(a.label));
/** The active editor's text, polled: the pane re-mounts its editor on SQL | JSON, and a disposed one reads "". */
async function expectActiveEditor(page: Page, re: RegExp): Promise<void> {
  await expect.poll(async () => activeEditorText(page), { timeout: STEP_TIMEOUT }).toMatch(re);
}
/**
 * R25: a chip's TEXT is the LABEL alone — the kind is its accessible name and its tooltip,
 * and a thin kind-coloured left edge. The chip also carries its own remove control, whose
 * "×" is that control's text (so the label span is what the journey reads).
 */
const badgeLabels = (page: Page) => page.getByTestId("compose-dep-badge").locator(".compose-dep-badge-label");

/** One diagnostic of the last run, by the code it carries (the notice block is the ONE place it shows). */
const noticeRow = (page: Page, code: string) => page.getByTestId("compose-notice-row").filter({ hasText: code });

/**
 * A workspace whose measure HAS been evaluated, so the session holds
 * MeasureReports: the demo workspace, auto-evaluated on load (the same
 * recipe the View-pane journeys use in measure.spec.ts). CR-1…CR-15 take
 * the demo workspace because its dataset is small and its population columns
 * are known. The cms125 example is journey 16 (the plan §9 demo): it loads
 * in the CELL view, where nothing evaluates, so that journey switches to the
 * text view first.
 */
async function evaluatedWorkspace(page: Page, url = "/"): Promise<void> {
  test.setTimeout(600_000);
  await bootDemoReady(page, url);
  await expect(page.locator("[data-testid=results-table]")).toBeVisible({ timeout: 300_000 });
  await expect
    .poll(async () => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null), { timeout: 120_000 })
    .not.toBe(null);
}

const reportsCount = (page: Page) => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null);
/** Hold back every whole-library evaluation from here on: the session's reports stay exactly what the last evaluation produced. */
async function holdEvaluations(page: Page): Promise<void> {
  await page.evaluate(() => {
    const original = Worker.prototype.postMessage;
    Worker.prototype.postMessage = function (msg: unknown, ...rest: unknown[]) {
      const m = msg as { type?: string; emit_sql?: boolean } | null;
      if (m?.type === "evaluate_library" && m.emit_sql !== false) return;
      return original.call(this, msg, ...(rest as []));
    };
  });
}

/** Entries in the console's run switcher: one per run, plus its fixed "latest" entry. */
const runCount = (page: Page) => page.locator("[data-testid=console-run-select] option").count();

/** After boot: the TEXT editor, not the cells view (the same switch bootTextReady makes). */
async function ensureTextView(page: Page): Promise<void> {
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  for (let i = 0; i < 30; i++) {
    const checked = await toggle.getAttribute("aria-checked").catch(() => null);
    if (checked === "true") {
      await toggle.click();
      await page.waitForTimeout(800);
      break;
    }
    if ((await page.locator("[data-testid=cql-editor]").count()) > 0) break;
    await page.waitForTimeout(500);
  }
  await page.waitForSelector("[data-testid=cql-editor]", { timeout: 30_000 });
}

async function openViewsDrawer(page: Page): Promise<void> {
  const add = page.getByTestId("sqlquery-add");
  if (!(await add.isVisible().catch(() => false))) {
    await page.click("[data-testid=nav-toggle-views]");
  }
  await expect(add).toBeVisible({ timeout: 15_000 });
}

/**
 * Owner batch 3 (2026-12-04): "+ → Query…" adds ONE Query. The composition these
 * journeys compose over therefore has to be built on purpose — a load brings its own View over the
 * CQL output (the demo workspace's `reports`, an example's `MeasureReportPopulations`), and this
 * helper adds the `patients` View and the entry Query on top of it, then opens the Query. The
 * product no longer builds three nodes from one click.
 */
export const STARTER_PATIENTS = {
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
          { name: "gender", path: "gender", type: "string" },
        ],
      },
    ],
  },
};
/** The entry Query's SQL: one row per patient in the report, joined to who they are. */
export const ENTRY_SQL = (reportsLabel: string) =>
  [
    "-- One row per patient in the report: what the measure counted, and who they are.",
    "SELECT",
    "    r.*,",
    "    p.birth_date,",
    "    p.gender",
    `FROM ${reportsLabel} r`,
    "LEFT JOIN patients p ON p.patient_ref = r.patient_id",
    "ORDER BY r.patient_id",
    "",
  ].join("\n");

/**
 * The composition these journeys compose over: the workspace's OWN View over the CQL output (the
 * demo workspace's `reports`, an example's `MeasureReportPopulations`) plus a `patients` View and the
 * entry Query over both.
 *
 * The nodes are written through the pane's own document hook — there is no second implementation of
 * "set the document" in the tests — and the Query's SQL names whichever View this workspace actually
 * has for the CQL output, read from the document rather than assumed.
 */
async function addComposition(page: Page): Promise<void> {
  await openViewsDrawer(page);
  // Picking any row opens the pane, which publishes its document hooks.
  await page.locator('[data-testid^="sqlquery-tab-view-"]').first().click();
  await expect(pane(page)).toBeVisible({ timeout: 15_000 });
  // 1) Which View of THIS workspace reads the CQL output: `source` says which TABLE, `resource` which type.
  const reportsLabel = await page.evaluate(() => {
    const w = window as unknown as { __crComposeDocument?: () => string };
    if (!w.__crComposeDocument) throw new Error("the pane has not published its document hooks");
    type Node = { kind: string; label: string; source?: string; viewDefinition?: { resource?: string } };
    const doc = JSON.parse(w.__crComposeDocument()) as { nodes: Node[] };
    const reports = doc.nodes.find(
      (n) => n.kind === "view" && (n.source === "measureReports" || n.viewDefinition?.resource === "MeasureReport"),
    );
    if (!reports) throw new Error("this workspace has no View over the CQL output to compose over");
    return reports.label;
  });
  // 2) The composition's own nodes: a `patients` View and the entry Query over both, written through
  //    the pane's document hook (there is no second implementation of "set the document" in the tests).
  const entry = {
    kind: "query",
    label: ENTRY,
    resource: `https://example.org/SQLQuery/${ENTRY}`,
    sql: ENTRY_SQL(reportsLabel),
    dependsOn: [reportsLabel, STARTER_PATIENTS.label],
  };
  await page.evaluate(
    ({ patients, query }) => {
      const w = window as unknown as { __crComposeSetDocument?: (next: string) => void; __crComposeDocument?: () => string };
      if (!w.__crComposeSetDocument || !w.__crComposeDocument) {
        throw new Error("the pane has not published its document hooks");
      }
      type Node = { label: string };
      const doc = JSON.parse(w.__crComposeDocument()) as { nodes: Node[] };
      if (!doc.nodes.some((n) => n.label === patients.label)) doc.nodes.push(patients as Node);
      if (!doc.nodes.some((n) => n.label === query.label)) doc.nodes.push(query as Node);
      w.__crComposeSetDocument(`${JSON.stringify(doc, null, 2)}\n`);
    },
    { patients: STARTER_PATIENTS, query: entry },
  );
  // Open the entry Query (the drawer row is where a node is chosen in this app).
  await expect(page.getByTestId(`sqlquery-tab-query-${ENTRY}`)).toBeVisible({ timeout: 15_000 });
  await page.getByTestId(`sqlquery-tab-query-${ENTRY}`).click();
  await expect(pane(page)).toBeVisible({ timeout: 15_000 });
}

/** The run line carries the run's sequence number: the signal a run completed, whatever tab is open. */
const runSeq = (page: Page) => runLine(page).getAttribute("data-run-seq");

/**
 * Wait for the next completed run after a trigger — the run whose footer
 * names `target` (a node's label) when given, so a run that was merely in
 * flight when the trigger landed is never mistaken for the trigger's.
 */
async function nextRun(page: Page, trigger: () => Promise<void>, target?: string): Promise<"ok" | "failed"> {
  const before = Number(await runSeq(page));
  await trigger();
  const targetNow = async () => target === undefined || (await runLine(page).getAttribute("data-target")) === target;
  await expect.poll(async () => (Number(await runSeq(page)) > before && (await targetNow())) || false, { timeout: STEP_TIMEOUT }).toBe(true);
  await expect(runLine(page)).toHaveAttribute("data-status", /^(ok|failed)$/, { timeout: STEP_TIMEOUT });
  return (await runLine(page).getAttribute("data-status")) as "ok" | "failed";
}
/** The run the canvas starts by itself when it opens: wait for it to land. */
async function firstRun(page: Page): Promise<"ok" | "failed"> {
  await expect.poll(async () => runSeq(page), { timeout: STEP_TIMEOUT }).not.toBe("0");
  await expect(runLine(page)).toHaveAttribute("data-status", /^(ok|failed)$/, { timeout: STEP_TIMEOUT });
  return (await runLine(page).getAttribute("data-status")) as "ok" | "failed";
}

/** The tab of a node: a View by label, the entry Query as "sql". */
const tabOf = (page: Page, label: "sql" | string) => (label === "sql" ? entryTab(page) : tab(page, label));

/**
 * "The tab I am on is what runs": open a tab and wait for its answer. A tab
 * that is already open does not re-run on a click (there is no Run button):
 * to run it again unchanged, step to another tab and back — two runs, the
 * second one the node's.
 */
async function runOn(page: Page, label: "sql" | string): Promise<"ok" | "failed"> {
  const t = tabOf(page, label);
  const node = label === "sql" ? ENTRY : label;
  if ((await t.getAttribute("aria-selected")) === "true") {
    const own = label === "sql" ? `sqlquery-tab-query-${ENTRY}` : `sqlquery-tab-view-${label}`;
    const other = (await openCompositionRows(page)).locator(`[role="option"]:not([data-testid="${own}"])`).first();
    const otherLabel = ((await other.getAttribute("aria-label")) ?? "").replace(/^(View|Query) /, "");
    await nextRun(page, () => other.click(), otherLabel);
  }
  return nextRun(page, () => t.click(), node);
}
/** The picker on the open Query's bar: tick or untick one dependency. */
async function pick(page: Page, label: string): Promise<void> {
  await page.getByTestId("compose-depends").click();
  await expect(page.getByTestId("compose-depends-menu")).toBeVisible();
  await page.getByTestId(`compose-depends-on-${label}`).click();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("compose-depends-menu")).toHaveCount(0);
}
const runStep = (page: Page, _step: "generate" | "create" | "execute") => runOn(page, "sql");

async function setSql(page: Page, sql: string): Promise<void> {
  await entryTab(page).click();
  await setActiveEditorText(page, sql);
}

test.describe("SQLQuery composition — CQL Cleanroom", () => {
  /**
   * CR-1's "one click builds a starter from the workspace" is RETIRED by the owner's batch 3
   * (2026-12-04): "+" adds one node, so the composition a journey works on is built on purpose by
   * `addComposition` (the workspace's own View over the CQL output, a `patients` View, the Query over
   * both). The promise CR-1 was about — a Query that joins "who is in the gap" to "who they are" —
   * is what this journey still proves, and each drawer row still names what its View reads.
   */
  test("1: the composition joins the CQL's MeasureReports to the dataset's patients; 2: each row names its source", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);

    // 2026-12-04 review: a drawer row is the NAME only — the same box every other drawer row is —
    // because the two lists already say Views and Queries. The kind, and what a View reads, are the
    // row's accessible name and its tooltip; the read itself is the pane's own `Reads` control.
    await expect(tab(page, "reports")).toHaveText("reports");
    await expect(tab(page, "reports")).toHaveAttribute("aria-label", "View reports");
    await expect(tab(page, "reports")).toHaveAttribute("title", /reads MeasureReport/);
    expect(await tab(page, "reports").getAttribute("data-source")).toBe("measureReports");
    await expect(tab(page, "patients")).toHaveText("patients");
    await expect(tab(page, "patients")).toHaveAttribute("title", /reads Dataset resources/);
    expect(await tab(page, "patients").getAttribute("data-source")).toBe("dataset");
    // No badge, no type text inside the row, and no prose block above the pane: the control says it.
    await expect(tab(page, "patients").locator("span")).toHaveCount(1);
    // The prose block above the pane is gone: nothing tells you what a View reads — the control does.
    await expect(page.getByTestId("sqlquery-doctrine")).toHaveCount(0);
    await expectActiveEditor(page, /FROM reports r[\s\S]*LEFT JOIN patients p/);
    // Every tab is a View or a Query, and the entry Query's tab is the one that opens.
    await expect(entryTab(page)).toHaveAttribute("aria-selected", "true");
    await expect(entryTab(page)).toHaveAttribute("aria-label", `Query ${ENTRY}`);
    expect(await runOn(page, "sql")).toBe("ok");
    await revealSql(page);
    // ONE statement: the entry Query's own SQL, joining the two Views by name (owner, 2026-12-05 — the
    // `① Generated` block is gone from the SQL tab; the CREATE statements are one collapsed row each below).
    const sql = (await page.getByTestId("sql-view").innerText()).replace(/\s+/g, " ");
    expect(sql).toContain("FROM reports");
    expect(sql).toContain("LEFT JOIN patients");
    expect(sql).not.toContain("CREATE OR REPLACE VIEW");
    // The plan itself: each View's CREATE statement is one row under "How this ran", with its SQL.
    for (const label of ["reports", "patients"]) {
      await expect(page.getByTestId(`compose-create-sql-${label}`)).toHaveCount(1);
    }
    await page.getByTestId("compose-step-generate").locator("> summary").click();
    await page.getByTestId("compose-create-sql-reports").locator("> summary").click();
    const created = await page.getByTestId("compose-create-sql-reports").locator("pre").innerText();
    expect(created).toContain("'MeasureReport'");
    await page.getByTestId("compose-create-sql-patients").locator("> summary").click();
    const createdPatients = await page.getByTestId("compose-create-sql-patients").locator("pre").innerText();
    expect(createdPatients).toContain("'Patient'");
  });

  test("3: after I run, the SQL tab shows each step's own result; the table has one row per reported patient (CR-3, reworded: no Diagnostics tab)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);

    // The canvas runs the entry Query by itself when it opens: that is the first run.
    expect(await firstRun(page)).toBe("ok");
    expect(await status(page, "generate")).toBe("ok");
    const chrome = (await page.locator('[data-testid="compose-node-row"], [data-testid="compose-view-bar"]').allInnerTexts()).join(" ");
    await noDiagnosticsTab(page);
    await expect(pane(page).getByRole("heading", { name: "Composition" })).toHaveCount(0);
    expect(chrome).not.toMatch(/SQLView|SQLQuery|ViewDefinition|\bVD\b/);
    expect(await status(page, "create")).toBe("ok");
    expect(await status(page, "execute")).toBe("ok");
    await reveal(page);
    await expect(page.getByTestId("compose-step-generate")).toContainText("① Generate — ok · 0 reused · 2 regenerated + query · planner calls: 1");
    // The create step is a `<details>` (Amendment 6: the held views are detail under it), so its LINE is the summary.
    await expect(page.getByTestId("compose-step-create").locator("summary").first()).toHaveText("② Create — ok · DuckDB-WASM holds 2 views · 2 created · dropped: 0");
    await expect(page.getByTestId("compose-create-summary")).toContainText("2 views");
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · ${(await reportsCount(page))!} rows · Query ${ENTRY}`);
    await expect(line(page)).toHaveText(new RegExp(`^Query ${ENTRY} · ${(await reportsCount(page))!} rows · ran [\\d.]+ s$`));

    // A run never moves me off the tab I am reading (SQL, above): the table is one click away.
    await page.getByTestId("console-tab-results").click();
    await expect(tableRows(page).first()).toBeVisible({ timeout: STEP_TIMEOUT });
    const ids = await page.getByTestId("output-table").locator("tbody tr td:first-child").allInnerTexts();
    expect(ids.length).toBeGreaterThan(0);
    expect(new Set(ids).size).toBe(ids.length);
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    // The measure-derived view is wide-format: one count column per population.
    for (const column of ["patient_id", "initial_population", "numerator", "birth_date", "gender"]) expect(header).toContain(column);
  });

  test("4: no reports is a failure, not an empty table", async ({ page }) => {
    test.setTimeout(300_000);
    // "Before I have evaluated": no evaluation is ever allowed to complete in
    // this page (the worker's evaluate messages are dropped), so the session
    // never holds MeasureReports — whatever the example auto-loads.
    await page.addInitScript(() => {
      const original = Worker.prototype.postMessage;
      Worker.prototype.postMessage = function (msg: unknown, ...rest: unknown[]) {
        const type = (msg as { type?: string } | null)?.type;
        if (type === "evaluate_library" || type === "run_tests" || type === "explain_patient" || type === "evaluate_snippet") return;
        return original.call(this, msg, ...(rest as []));
      };
    });
    await bootTextReady(page);
    await page.waitForSelector(".version-badge", { timeout: 180000 });
    await page.waitForTimeout(4000); // any auto-evaluation would have landed by now — none can
    expect(await reportsCount(page)).toBe(null);
    await addComposition(page);

    expect(await runStep(page, "generate")).toBe("failed");
    expect(await status(page, "execute")).toBe("not_run");
    // R28: the sentence replaces the retired View pane's "waiting for the measure evaluation" —
    // it says what the View reads, that there is nothing yet, and what makes it run.
    await expect(noticeRow(page, "measure_reports_missing")).toContainText("This View reads the CQL's MeasureReports");
    await expect(noticeRow(page, "measure_reports_missing")).toContainText("evaluate the measure");
    await expect(noticeRow(page, "measure_reports_missing")).toContainText("runs by itself");
    // No table of results was fabricated: the run failed and the table carries no rows at all.
    await expect(page.getByTestId("output-table").locator("tbody tr")).toHaveCount(0);
    await expect(line(page)).toHaveText(`Query ${ENTRY} could not run`);
    await reveal(page);
    await expect(report(page)).toContainText("planner calls: 0");
  });

  test("5: stale reports are called out with the run they came from", async ({ page }) => {
    await evaluatedWorkspace(page);
    await holdEvaluations(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    await expect(noticeRow(page, "measure_reports_stale")).toHaveCount(0);

    // The dataset changes (a resource is imported) and the measure is NOT
    // re-evaluated: the reports are now older than the data — the node re-runs by itself and says so.
    await importBundleResources(page, [{ resourceType: "Patient", id: "stale-probe-patient", gender: "female", birthDate: "1970-01-01" }]);
    await page.getByTestId("sqlquery-pane").scrollIntoViewIfNeeded();
    await expect(noticeRow(page, "measure_reports_stale")).toBeVisible({ timeout: STEP_TIMEOUT });
    await expect(noticeRow(page, "measure_reports_stale")).toContainText("Re-evaluate");
    await expect(line(page)).toHaveText(new RegExp(`^Query ${ENTRY} · \\d+ rows · ran [\\d.]+ s$`));
    await expect(tableRows(page).first()).toBeVisible();
  });

  test("6: the dataset's own table name is refused, loudly", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    const rowsBefore = await tableRows(page).count();

    await renameView(page, "patients", "resources");
    await setSql(page, "SELECT r.* FROM reports r LEFT JOIN resources p ON p.patient_ref = r.patient_id");
    expect(await runStep(page, "create")).toBe("failed");
    expect(await status(page, "execute")).toBe("not_run");
    await expect(line(page)).toContainText("could not run");
    await expect(page.getByTestId("compose-notice")).toContainText("label='resources'", { timeout: 30_000 });
    // The dataset is still there: its tree in the Tests drawer is intact.
    await page.click("[data-testid=nav-toggle-tests]");
    await expect(page.locator("[data-testid=dataset-tree]")).toBeVisible({ timeout: 30_000 });
    // The nodes are rows of the Views drawer (R24): renaming one needs that drawer open — the Tests
    // drawer took its place above. (R29: there is no per-document tab to click back to; the composer
    // stays the main area's pane throughout.)
    await page.click("[data-testid=nav-toggle-views]");

    // Put it back: the composition runs again over the dataset's patients.
    await renameView(page, "resources", "patients");
    await setSql(page, "SELECT r.*, p.birth_date, p.gender FROM reports r LEFT JOIN patients p ON p.patient_ref = r.patient_id ORDER BY r.patient_id");
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(tableRows(page)).toHaveCount(rowsBefore, { timeout: STEP_TIMEOUT });
  });

  test("7: persisted and reopened after a reload", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(tableRows(page).first()).toBeVisible({ timeout: STEP_TIMEOUT });
    // Let the IndexedDB autosave land before the reload.
    await page.waitForTimeout(8000);

    await page.reload();
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await openViewsDrawer(page);
    // R29: the composition IS the workspace's one set of Views and Queries, so a reload brings the
    // same flat lists back — there is no per-document row to reopen (the promise "persisted and
    // reopened after a reload" is the same: the Views and Queries, and the pane on them, are there).
    await expect(tab(page, "reports")).toBeVisible({ timeout: 60_000 });
    await expect(tab(page, "patients")).toBeVisible();
    await entryTab(page).click();
    await expect(pane(page)).toBeVisible();
    await expect(entryTab(page)).toHaveAttribute("aria-selected", "true");
  });

  test("8: connected mode", async ({ page }) => {
    await page.route("**/api/mode", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ server: true, version: "test-server", workspace: "ws" }) }),
    );
    await page.goto("/");
    await page.waitForSelector(".version-badge", { timeout: 60_000 }).catch(() => undefined);
    await openViewsDrawer(page);
    // R26: the drawer's ONE "+" menu is the add control (the rail's + / +SQL pair is gone). Connected,
    // it is disabled and its reason — the tooltip and the description assistive technology reads —
    // says where Views and Queries run.
    await expect(page.getByTestId("sqlquery-add")).toBeDisabled();
    await expect(page.getByTestId("sqlquery-add")).toHaveAttribute("title", /in the browser/);
    await expect(page.getByTestId("sqlquery-add-reason")).toContainText("in the browser");
    // The "+" refusing IS the message: there is no Run control anywhere, and nothing was added.
    await expect(page.getByTestId("compose-run")).toHaveCount(0);
  });

  test("10: invalid SQL fails at the execute step only", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await setSql(page, "SELECT no_such_column FROM reports");
    expect(await runStep(page, "execute")).toBe("failed");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    await expect(page.getByTestId("compose-notice")).toContainText("no_such_column");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    await expect(line(page)).toHaveText(/^Query reports_with_demographics could not run(\.|$)/);
  });

  test("11: duplicate labels are refused, naming the name — at the input, so no run ever carries one", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    const seq = await runSeq(page);
    await renameView(page, "patients", "reports");
    await expect(page.getByTestId("sqlquery-view-label")).toHaveAttribute("aria-invalid", "true");
    await expect(page.getByTestId("sqlquery-label-problem")).toContainText('already called "reports"');
    // Nothing was committed and nothing ran: the row IS the input while the name is being edited
    // (R24 — the name is edited where it is shown), and cancelling puts the node back unchanged.
    await page.waitForTimeout(1_500);
    expect(await runSeq(page)).toBe(seq);
    await expect(page.getByTestId("sqlquery-view-label")).toHaveAttribute("aria-label", "Rename View patients (the table name the SQL references)");
    await page.getByTestId("sqlquery-view-label").press("Escape");
    await expect(tab(page, "patients")).toHaveCount(1);
  });

  test("12: the step panels report first run vs re-run; an unchanged re-run issues zero planner calls and zero CREATE statements", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    await expect(report(page)).toContainText("First run");
    await expect(report(page)).toContainText("2 regenerated + query");
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("CREATE statements: 2");
    const before = await resultText(page);

    expect(await runStep(page, "execute")).toBe("ok");
    await expect(report(page)).toContainText("Re-run");
    await expect(report(page)).toContainText("2 reused");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    expect(await resultText(page)).toBe(before);
  });

  test("14: renamed and removed views leave no stale table behind", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");

    await renameView(page, "patients", "people");
    await setSql(page, "SELECT r.*, p.birth_date FROM reports r LEFT JOIN people p ON p.patient_ref = r.patient_id ORDER BY r.patient_id");
    expect(await runStep(page, "execute")).toBe("ok");
    await reveal(page);
    await expect(report(page)).toContainText("dropped: 1");
    await expect(page.getByTestId("compose-create-list")).not.toContainText("patients");

    // The old name is refused by the engine afterwards.
    await setSql(page, "SELECT * FROM patients");
    expect(await runStep(page, "execute")).toBe("failed");
    expect(await status(page, "create")).toBe("ok");
    await expect(page.getByTestId("compose-notice")).toContainText("patients");
    await expect(page.getByTestId("compose-notice")).toContainText(/does not exist/i);

    // Remove the renamed view while the Query still names it: the drawer REFUSES, naming the Query
    // (R24); untick the dependency in the picker, then remove it. Its table is dropped.
    await page.getByTestId("sqlquery-remove-people").click();
    await expect(page.getByTestId("sqlquery-remove-refused")).toContainText(`Query "${ENTRY}"`);
    await expect(tab(page, "people")).toHaveCount(1);
    await pick(page, "people");
    await page.getByTestId("sqlquery-remove-people").click();
    await expect(tab(page, "people")).toHaveCount(0);
    await entryTab(page).click();
    await setSql(page, "SELECT * FROM reports");
    expect(await runOn(page, "sql")).toBe("ok");
    await expect(report(page)).toContainText("dropped: 1");
    await setSql(page, "SELECT * FROM people");
    expect(await runStep(page, "execute")).toBe("failed");
    await expect(page.getByTestId("compose-notice")).toContainText(/does not exist/i);
  });

  test("15: a View's table is re-created by the run that reads it when its definition changes under the same label", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await entryTab(page).click();
    const originalSql = await activeEditorText(page);
    await tab(page, "patients").click();
    const patients = (await activeJson(page)) as Record<string, unknown>;

    // The same label, a different definition (one column fewer). A label IS the table name a Query
    // reads, so the table must be re-created — never silently kept under the old shape — and the
    // Query that selects that column is told so loudly instead of quietly dropping rows. (R29: one
    // canvas per workspace, so this is the same canvas's View, edited; the old form of this journey
    // needed TWO compositions to hold one label twice, which the flat pane makes impossible.)
    const narrower = JSON.parse(JSON.stringify(patients)) as { select: Array<{ column: Array<Record<string, unknown>> }> };
    narrower.select[0].column = narrower.select[0].column.filter((c) => c.name !== "birth_date");
    await setActiveEditorText(page, JSON.stringify(narrower, null, 2));
    // The View is the node that is open, so ITS run is what re-creates the table under the same label.
    await expect(runLine(page)).toHaveAttribute("data-target", "patients", { timeout: STEP_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-status", "ok", { timeout: STEP_TIMEOUT });
    await reveal(page);
    await expect(report(page)).toContainText("1 regenerated");
    await expect(report(page)).toContainText("CREATE statements: 1");
    let header = await page.getByTestId("output-table").locator("thead").innerText();
    expect(header).not.toContain("birth_date");
    // The Query that reads that label then runs over the new shape — reusing what the View just created.
    await setSql(page, "SELECT r.*, p.gender FROM reports r LEFT JOIN patients p ON p.patient_ref = r.patient_id ORDER BY r.patient_id");
    expect(await runStep(page, "execute")).toBe("ok");
    await reveal(page);
    await expect(report(page)).toContainText("2 reused");
    await expect(report(page)).toContainText("CREATE statements: 0");
    header = await page.getByTestId("output-table").locator("thead").innerText();
    expect(header).not.toContain("birth_date");

    // Put the definition back: the same label is re-created again, with its column.
    await tab(page, "patients").click();
    await setActiveEditorText(page, JSON.stringify(patients, null, 2));
    await expect(runLine(page)).toHaveAttribute("data-target", "patients", { timeout: STEP_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-status", "ok", { timeout: STEP_TIMEOUT });
    await reveal(page);
    await expect(report(page)).toContainText("CREATE statements: 1");
    await setSql(page, originalSql);
    expect(await runStep(page, "execute")).toBe("ok");
    await reveal(page);
    header = await page.getByTestId("output-table").locator("thead").innerText();
    expect(header).toContain("birth_date");
  });

  test("13: re-evaluated MeasureReports change the rows with zero CREATE statements", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(tableRows(page).first()).toBeVisible({ timeout: STEP_TIMEOUT });
    const before = await resultText(page);

    // A new patient joins the dataset and the measure is RE-EVALUATED (the
    // CQL text changes by a comment, the auto-recalc runs it): the reports
    // change; nothing in the composition did.
    await importBundleResources(page, [{ resourceType: "Patient", id: "p9", gender: "female", birthDate: "1980-01-01" }]);
    await page.getByRole("tab", { name: "CleanroomDemo" }).click();
    const editor = page.locator("[data-testid=cql-editor]");
    await editor.click();
    await page.keyboard.press("Control+End");
    await page.keyboard.press("Enter");
    await page.keyboard.type("// evaluate again");
    // Back to the composition (R29: its row in the Views drawer — there is no per-document tab); the
    // new MeasureReports reach it and the node runs again. Opening the library tab pointed the drawer
    // at Libraries, so the Views drawer is opened again first.
    await openViewsDrawer(page);
    await entryTab(page).click();
    await pane(page).scrollIntoViewIfNeeded();
    await expect
      .poll(async () => resultText(page).catch(() => ""), { timeout: 400_000 })
      .not.toBe(before);
    await reveal(page);
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expect(noticeRow(page, "measure_reports_stale")).toHaveCount(0);
  });

  test("9: a wheel without the planner tells +SQL so", async ({ page }) => {
    // Build, at test time, a wheel whose sqlquery package no longer exports the planner.
    const publicDir = fileURLToPath(new URL("../../public", import.meta.url));
    const wheelName = readdirSync(publicDir).find((f) => /^fhir4ds_v2-.*\.whl$/.test(f));
    if (!wheelName) throw new Error("no wheel in public/");
    const outDir = mkdtempSync(path.join(tmpdir(), "cr-noplanner-"));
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
        "            text = data.decode('utf-8')",
        "            text = __import__('re').sub(r'\\n\\s*plan_sqlquery_parts,', '', text); text = __import__('re').sub(r'\\n\\s*\"plan_sqlquery_parts\",', '', text)",
        "            data = text.encode('utf-8')",
        "        zout.writestr(item, data)",
      ].join("\n"),
    );
    execFileSync("python3", [script, path.join(publicDir, wheelName), outWheel]);
    await page.route(/fhir4ds_v2-.*\.whl/, (route) =>
      route.fulfill({ status: 200, contentType: "application/x-wheel+zip", body: readFileSync(outWheel), headers: { "Cross-Origin-Resource-Policy": "cross-origin" } }),
    );

    await page.goto("/");
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await openViewsDrawer(page);
    // R26: one "+" menu is the add control; without the planner it is disabled and says so, in the
    // tooltip AND in the description a screen reader reads (a disabled button cannot be focused).
    await expect(page.getByTestId("sqlquery-add")).toBeDisabled();
    await expect(page.getByTestId("sqlquery-add")).toHaveAttribute("title", /plan_sqlquery_parts/);
    await expect(page.getByTestId("sqlquery-add-reason")).toContainText(/plan_sqlquery_parts/);
  });
  test("16: the cms125 showcase (plan §9): once evaluated, +SQL joins its MeasureReports with the patients, and an unchanged re-run redoes nothing", async ({ page }) => {
    test.setTimeout(600_000);
    // A fresh standalone boot auto-loads the cms125 example in the CELL view, where
    // the heartbeat is suppressed; the text view is where the whole library evaluates.
    await bootTextReady(page);
    await expect(page.locator("[data-testid=results-table]")).toBeVisible({ timeout: 300_000 });
    await expect
      .poll(async () => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null), { timeout: 120_000 })
      .toBe(66);
    await addComposition(page);

    // With auto-recalc on, the composition runs by itself when it opens:
    // that is the FIRST run (① GENERATE ② CREATE ③ EXECUTE) — every counted
    // patient with their demographics.
    await expect.poll(async () => status(page, "execute"), { timeout: STEP_TIMEOUT }).toBe("ok");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    await expectResultRows(page, 66);
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).replace(/\s+/g, " ");
    for (const column of ["patient_id", "initial_population", "denominator", "numerator", "birth_date", "gender"]) expect(header).toContain(column);
    const ids = await page.getByTestId("output-table").locator("tbody tr td:first-child").allInnerTexts();
    expect(new Set(ids).size).toBe(ids.length);
    await expect(report(page)).toContainText("First run");
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("CREATE statements: 2");
    await expect(noticeRow(page, "measure_reports_stale")).toHaveCount(0);

    // ④ RE-RUN — change nothing: the same answer, nothing regenerated, nothing created.
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(report(page)).toContainText("Re-run");
    await expect(report(page)).toContainText("2 reused");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expectResultRows(page, 66);
  });

  test("17: with auto-recalc off, the Run button publishes the measure's MeasureReports — +SQL runs instead of saying none exist", async ({ page }) => {
    test.setTimeout(600_000);
    await page.goto("/");
    // Auto-recalc OFF before the engine boots (the nav sits under the boot
    // overlay): nothing may evaluate before the Run button is pressed.
    await page.getByTestId("settings-menu").dispatchEvent("click");
    await page.getByTestId("settings-recalc-seconds").selectOption("0", { force: true });
    await page.keyboard.press("Escape");
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await ensureTextView(page);
    await page
      .waitForFunction(() => (document.querySelector(".status-note")?.textContent ?? "").includes("loaded example"), undefined, { timeout: 30_000 })
      .catch(() => undefined);
    await page.waitForTimeout(4000);
    // Nothing has evaluated: the run switcher holds only its "latest" entry,
    // and the session holds no MeasureReports.
    const runsBefore = await runCount(page);
    expect(runsBefore).toBe(1);
    expect(await reportsCount(page)).toBe(null);

    // "I press Run": the whole library evaluates — and ITS reports become the session's.
    await page.click("[data-testid=editor-run]");
    await page.waitForFunction((n) => document.querySelectorAll("[data-testid=console-run-select] option").length >= n, runsBefore + 1, { timeout: 60_000 });
    await expect
      .poll(() => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null), { timeout: 120_000 })
      .toBe(66);

    // "+SQL": a composition over those reports runs; it does not refuse.
    await addComposition(page);
    // R30: the canvas runs its node by itself the moment it opens — whatever the CQL recalc setting
    // says — so the run's steps (under the SQL tab) describe THIS run and never the placeholder.
    expect(await firstRun(page)).toBe("ok");
    await expect(page.getByTestId("compose-how-it-ran")).not.toContainText("Not run yet");
    // The canvas runs its node by itself, whatever the CQL recalc setting says.
    expect(await runStep(page, "execute")).toBe("ok");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    await expect(noticeRow(page, "measure_reports_missing")).toHaveCount(0);
    await expectResultRows(page, 66);
  });

  test("18: with auto-recalc on, the MeasureReports are the Run button's — edit CQL, Run, +SQL shows no stale banner", async ({ page }) => {
    test.setTimeout(600_000);
    // A fresh standalone boot auto-loads the cms125 example; the text view is
    // where the whole library evaluates.
    await bootTextReady(page);
    await expect(page.locator("[data-testid=results-table]")).toBeVisible({ timeout: 300_000 });
    await expect
      .poll(async () => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null), { timeout: 120_000 })
      .toBe(66);
    const firstEvaluatedAt = await page.evaluate(() => (window as any).__cleanroomReports?.().provenance?.evaluated_at as string | null | undefined);

    // The heartbeat is HELD BACK from here: the first whole-library
    // evaluation after this point is the Run button's; any later one (the
    // auto-recalc heartbeat) never reaches the worker. What the session holds
    // after Run is therefore Run's alone — the heartbeat cannot heal it.
    // (Hover evaluations carry `emit_sql: false` and are not whole-library runs.)
    await page.evaluate(() => {
      const original = Worker.prototype.postMessage;
      const gate = { evaluateLibrary: 0 };
      (window as any).__heartbeatGate = gate;
      Worker.prototype.postMessage = function (msg: unknown, ...rest: unknown[]) {
        const m = msg as { type?: string; emit_sql?: boolean } | null;
        if (m?.type === "evaluate_library" && m.emit_sql !== false) {
          gate.evaluateLibrary += 1;
          if (gate.evaluateLibrary > 1) return;
        }
        return original.call(this, msg, ...(rest as []));
      };
    });

    // "I edit the CQL and press Run".
    const marker = "// published by the Run button";
    const editor = page.locator("[data-testid=cql-editor]");
    await editor.click();
    await page.keyboard.press("Control+End");
    await page.keyboard.press("Enter");
    await page.keyboard.type(marker);
    const runsBefore = await runCount(page);
    await page.click("[data-testid=editor-run]");
    await page.waitForFunction((n) => document.querySelectorAll("[data-testid=console-run-select] option").length >= n, runsBefore + 1, { timeout: 60_000 });

    // The session's reports are the Run's: produced from the edited CQL, after
    // the first evaluation.
    await expect
      .poll(async () => page.evaluate(() => (window as any).__cleanroomReports?.().provenance?.libText as string | null | undefined), { timeout: 120_000 })
      .toContain(marker);
    const afterRun = await page.evaluate(() => (window as any).__cleanroomReports?.() as { count: number; provenance: { evaluated_at: string } });
    expect(afterRun.count).toBe(66);
    expect(afterRun.provenance.evaluated_at).not.toBe(firstEvaluatedAt);

    // "I open the composition": it runs on Run's reports; nothing says "Re-evaluate".
    await addComposition(page);
    await expect.poll(async () => status(page, "execute"), { timeout: STEP_TIMEOUT }).toBe("ok");
    await expect(noticeRow(page, "measure_reports_stale")).toHaveCount(0);
    await expect(noticeRow(page, "measure_reports_missing")).toHaveCount(0);
    await expectResultRows(page, 66);
    // The heartbeat DID ask to re-evaluate after the edit (recalc is on); it
    // was held back, so nothing but Run could have produced these reports.
    expect(await page.evaluate(() => (window as any).__heartbeatGate.evaluateLibrary as number)).toBeGreaterThanOrEqual(2);
  });

  test("19: a composition request that carries no measure_reports object is answered with a typed diagnostic — never a crash, never an empty table", async ({ page }) => {
    test.setTimeout(600_000);
    // The pane always sends the object; this journey speaks to the engine
    // worker directly, the way any other caller of the protocol would.
    await page.addInitScript(() => {
      const OriginalWorker = Worker;
      (window as any).__cleanroomWorkers = [];
      window.Worker = class extends OriginalWorker {
        constructor(...args: ConstructorParameters<typeof Worker>) {
          super(...args);
          (window as any).__cleanroomWorkers.push(this);
        }
      };
    });
    await bootTextReady(page);

    const answer = await page.evaluate(async () => {
      const id = 9_000_019;
      const doc = {
        compose: 3,
        name: "Patients only",
        nodes: [
          {
            kind: "view",
            label: "patients",
            resource: "https://example.org/ViewDefinition/patients",
            source: "dataset",
            viewDefinition: { resource: "Patient", select: [{ column: [{ name: "id", path: "id", type: "string" }] }] },
          },
          { kind: "query", label: "count_patients", resource: "https://example.org/SQLQuery/count_patients", sql: "SELECT count(*) AS n FROM patients", dependsOn: ["patients"] },
        ],
      };
      const workers = (window as any).__cleanroomWorkers as Worker[];
      return await new Promise<unknown>((resolve) => {
        const onMessage = (e: MessageEvent) => {
          if (e.data?.id !== id) return;
          workers.forEach((w) => w.removeEventListener("message", onMessage));
          resolve(e.data);
        };
        workers.forEach((w) => w.addEventListener("message", onMessage));
        workers.forEach((w) => w.postMessage({ id, type: "compose_sqlquery", compose: doc, stop_after: "execute", target: { kind: "node", index: 1 }, composition_id: "probe-without-measure-reports", measure_reports: null }));
        setTimeout(() => {
          workers.forEach((w) => w.removeEventListener("message", onMessage));
          resolve({ timeout: true });
        }, 120_000);
      });
    });

    // The worker ANSWERS (its own failure envelope), it does not throw.
    // (A thrown TypeError surfaces as `{ ok: false, error }` — the crash this journey forbids.)
    expect(answer).toEqual({ id: 9_000_019, type: "compose_sqlquery", ok: true, envelope: expect.any(String) });
    const env = JSON.parse((answer as { envelope: string }).envelope);
    expect(env.ok).toBe(false);
    expect(env.steps.generate.status).toBe("failed");
    expect(env.steps.create.status).toBe("not_run");
    expect(env.steps.execute.status).toBe("not_run");
    expect(env.cache.planner_calls).toBe(0);
    expect(env.reports).toBeUndefined();
    expect(env.diagnostics).toHaveLength(1);
    expect(env.diagnostics[0]).toMatchObject({ code: "compose_request_invalid", severity: "error" });
    expect(env.diagnostics[0].message).toContain("measure_reports");
    expect(env.diagnostics[0].message).toContain("never evaluated");
  });

  // ---- Amendment 2: the tab I am on is what runs --------------------------
  test("20: the tab I am on is what runs — the patients view's own rows, not the joined report (CR-20)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    const reported = (await reportsCount(page))!;
    // The canvas opens on the entry Query and runs it: WAIT for that run before switching, or the
    // `patients` run would be the composition's FIRST run (it regenerates its own View) instead of
    // the re-run this journey is about. A tab switch cancels a run that is still behind the debounce.
    await expect
      .poll(async () => {
        const seq = Number(await runLine(page).getAttribute("data-run-seq"));
        return seq > 0 && (await runLine(page).getAttribute("data-target")) === ENTRY;
      }, { timeout: STEP_TIMEOUT })
      .toBe(true);
    await expect(runLine(page)).toHaveAttribute("data-status", /^(ok|failed)$/, { timeout: STEP_TIMEOUT });

    expect(await runOn(page, "patients")).toBe("ok");

    // Its columns, its row count — the dataset's patients, not the report's rows.
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/).filter(Boolean);
    expect(header).toEqual(["patient_id", "patient_ref", "family", "birth_date", "gender"]);
    expect(header).not.toContain("initial_population");
    const count = await resultTotal(page);
    expect(count).toBeGreaterThan(0);
    await expect(line(page)).toHaveText(new RegExp(`^View patients · ${count} rows · ran [\\d.]+ s$`));
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runLine(page)).toHaveAttribute("data-kind", "view");
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · ${count} rows · View patients`);
    // R30: the canvas ran its entry Query the moment it opened, so the patients table already exists —
    // this run of the View reuses it (nothing regenerated, no planner call, no CREATE) and shows ITS rows.
    await expect(report(page)).toHaveText("Re-run · 1 reused · 0 regenerated · planner calls: 0 · CREATE statements: 0 · dropped: 0");

    // Back on the entry Query's tab: the joined report, one row per MeasureReport.
    expect(await runOn(page, "sql")).toBe("ok");
    await expectResultRows(page, reported);
    await expect(line(page)).toHaveText(new RegExp(`^Query ${ENTRY} · ${reported} rows · ran [\\d.]+ s$`));
  });

  test("21: the reports view, run from its tab, gives one row per MeasureReport; the stale banner still applies (CR-21)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    await expect(noticeRow(page, "measure_reports_stale")).toHaveCount(0);

    expect(await runOn(page, "reports")).toBe("ok");
    await expectResultRows(page, (await reportsCount(page))!);
    await expect(runLine(page)).toHaveAttribute("data-target", "reports");
    await expect(noticeRow(page, "measure_reports_stale")).toHaveCount(0);

    // The dataset changes and the measure is NOT re-evaluated: the banner applies to the view's run too.
    await holdEvaluations(page);
    await importBundleResources(page, [{ resourceType: "Patient", id: "stale-probe-patient", gender: "female", birthDate: "1970-01-01" }]);
    await pane(page).scrollIntoViewIfNeeded();
    await expect(noticeRow(page, "measure_reports_stale")).toBeVisible({ timeout: STEP_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-target", "reports");
  });

  test("22: there is no Diagnostics tab; the steps are hidden under the SQL tab until I open it; a clean run shows no notice block at all (CR-22, reworded)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");

    // On the surface: the nodes and the rows — no Run button, no steps, no counters.
    await expect(page.getByTestId("compose-run")).toHaveCount(0);
    await expect(page.getByTestId("compose-output-target")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-add")).toHaveAttribute("aria-label", "Add a View or a Query");
    await expect(page.getByTestId("sqlquery-add-view")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-add-sqlview")).toHaveCount(0);
    await expect(page.getByTestId("compose-how-it-ran")).toBeHidden();
    await expect(report(page)).toBeHidden();
    await expect(page.getByTestId("compose-create-list")).toBeHidden();
    // The steps are text under the SQL tab (2026-12-04: no separate tab), never buttons or tabs (R17).
    await expect(page.getByTestId("compose-how-it-ran").locator("button")).toHaveCount(0);
    await expect(runLine(page)).toBeVisible();
    await expect(notice(page)).toHaveCount(0);
    await noDiagnosticsTab(page);

    // Under the SQL tab: the three steps in order; nothing of it is a diagnostic.
    await reveal(page);
    await expect(page.getByTestId("compose-how-it-ran")).toBeVisible();
    const y = async (id: string) => (await page.getByTestId(id).boundingBox())!.y;
    expect(await y("compose-step-generate")).toBeLessThan(await y("compose-step-create"));
    expect(await y("compose-step-create")).toBeLessThan(await y("compose-step-execute"));
    await expect(report(page)).toContainText("First run · 0 reused · 2 regenerated + query · planner calls: 1 · CREATE statements: 2 · dropped: 0");
    await expect(notice(page)).toHaveCount(0);
    expect(await page.locator("body").innerText()).not.toMatch(/No diagnostics/);
  });

  test("23: a view that cannot run tells me which view and why; the last good table stays (CR-23)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    const goodRows = await resultTotal(page);

    // Break the view the tab is on: a column type FHIR does not have.
    await tab(page, "patients").click();
    const patients = JSON.parse(await activeEditorText(page)) as { select: Array<{ column: Array<Record<string, unknown>> }> };
    patients.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setActiveEditorText(page, JSON.stringify(patients, null, 2)))).toBe("failed");

    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(line(page)).toHaveText(
      `View patients could not run. The table shows ${goodRows} rows from the last successful run of Query ${ENTRY}.`,
    );
    await expect(notice(page)).toContainText("label='patients'");
    await expect(page.getByTestId("compose-notice")).toContainText(/not-a-fhir-type/);
    expect(await status(page, "generate")).toBe("failed");
    expect(await status(page, "execute")).toBe("not_run");
    // The footer says whose the rows are; the table is where it was, with its last good rows.
    await page.getByTestId("console-tab-results").click();
    await expectResultRows(page, goodRows);
  });

  test("24: a label the rules refuse is named at the input and never reaches a run — the node I am on keeps its name (CR-24, reworded for the canvas)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    const seq = await runSeq(page);

    // Clear the name of a view, renaming it in the drawer: the input says why and commits nothing.
    await tab(page, "patients").click({ button: "right" });
    await page.getByTestId("nav-context-menu").getByRole("menuitem", { name: "Rename", exact: true }).click();
    await page.getByTestId("sqlquery-view-label").fill("");
    await expect(page.getByTestId("sqlquery-view-label")).toHaveAttribute("aria-invalid", "true");
    await expect(page.getByTestId("sqlquery-label-problem")).toContainText("A label is required");
    await page.waitForTimeout(1_500);
    expect(await runSeq(page)).toBe(seq);
    // The row is the input while the name is being edited (R24): the stored node is still `patients`,
    // which the input names — and cancelling brings the row back under that name.
    await expect(page.getByTestId("sqlquery-view-label")).toHaveAttribute("aria-label", "Rename View patients (the table name the SQL references)");
    await expect(notice(page)).toHaveCount(0);
    // And the SQL-name rule itself, for a name the planner would turn into a table.
    await page.getByTestId("sqlquery-view-label").fill("9bad name");
    await expect(page.getByTestId("sqlquery-label-problem")).toContainText("starts with a letter");
    await page.getByTestId("sqlquery-view-label").fill("patients");
    await expect(page.getByTestId("sqlquery-label-problem")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-view-label")).toHaveAttribute("aria-invalid", "false");
    await page.getByTestId("sqlquery-view-label").press("Escape");
    await expect(tab(page, "patients")).toHaveCount(1);
  });

  test("25: when a run fails and the table keeps the rows of the run before it, the FOOTER says whose rows they are (CR-25, REV-104)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    const reported = (await reportsCount(page)) as number;
    await expectResultRows(page, reported);
    await expect(line(page)).not.toContainText("last successful run");

    // Break a VIEW; its run fails, and the table still shows the Query's rows.
    await tab(page, "patients").click();
    const patients = JSON.parse(await activeEditorText(page)) as { select: Array<{ column: Array<Record<string, unknown>> }> };
    patients.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setActiveEditorText(page, JSON.stringify(patients, null, 2)))).toBe("failed");
    await page.getByTestId("console-tab-results").click();
    await expectResultRows(page, reported);
    // One place, the footer: the failure, then whose the rows are.
    await expect(page.getByTestId("compose-stale-rows")).toHaveCount(0);
    await expect(line(page)).toHaveText(`View patients could not run. The table shows ${reported} rows from the last successful run of Query ${ENTRY}.`);
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");

    // A good run clears it.
    patients.select[0].column.pop();
    expect(await nextRun(page, () => setActiveEditorText(page, JSON.stringify(patients, null, 2)))).toBe("ok");
    await expect(line(page)).toHaveText(/^View patients · \d+ rows · ran [\d.]+ s$/);
  });

  test("26: when the request itself throws, How this ran describes the run that could not happen — never the previous run's Execute — ok (REV-103)", async ({ page }) => {
    // A request the worker cannot answer arrives as { ok: false, error } (a thrown handler). Make the
    // worker answer that way for ONE run — the one whose SQL body carries a marker — and normally for the rest.
    await page.addInitScript(() => {
      const original: (msg: unknown, options?: StructuredSerializeOptions) => void = Worker.prototype.postMessage;
      // lib.dom types postMessage as four overloads; a replacement is installed as a plain property.
      Object.defineProperty(Worker.prototype, "postMessage", {
        configurable: true,
        value: function (this: Worker, msg: unknown, options?: StructuredSerializeOptions) {
        const m = msg as { id?: number; type?: string; compose?: { sql?: string } };
          if (m?.type === "compose_sqlquery" && (m.compose as { nodes?: Array<{ sql?: string }> } | undefined)?.nodes?.some((n) => n.sql === "SELECT 'throw' AS marker")) {
            setTimeout(() => this.dispatchEvent(new MessageEvent("message", { data: { id: m.id, type: m.type, ok: false, error: "engine worker stopped on purpose" } })), 0);
            return;
          }
          original.call(this, msg, options);
        },
      });
    });
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    const reported = (await reportsCount(page)) as number;
    await expectResultRows(page, reported);
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText(new RegExp(`^③ Execute — ok · ${reported} rows · Query ${ENTRY}$`));

    // The run whose request throws: the line says the node could not run, and why.
    expect(await nextRun(page, () => setActiveEditorText(page, "SELECT 'throw' AS marker"))).toBe("failed");
    await expect(line(page)).toHaveText(
      `Query ${ENTRY} could not run. The table shows ${reported} rows from the last successful run of Query ${ENTRY}.`,
    );
    await expect(notice(page)).toContainText("engine worker stopped on purpose");
    // How this ran is THIS run's: no step of the previous run is left standing as ok, and the node is named.
    expect(await status(page, "generate")).toBe("failed");
    expect(await status(page, "create")).toBe("not_run");
    expect(await status(page, "execute")).toBe("failed");
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — failed · Query ${ENTRY}`);
    await expect(page.getByTestId("compose-how-it-ran")).not.toContainText("Execute — ok");
    await expect(report(page)).toContainText("planner calls: 0");
    // The last good rows stay, labelled as the previous run's.
    await page.getByTestId("console-tab-results").click();
    await expectResultRows(page, reported);
    await expect(page.getByTestId("compose-stale-rows")).toHaveCount(0);
  });

  // ---- Amendment 4: the canvas, ported from the viewing room -----------------
  /** The element at the centre of `el`'s box IS `el` (nothing covers or clips it). */
  async function hitAtCentre(page: Page, testId: string): Promise<"itself" | string> {
    return page.getByTestId(testId).evaluate((el) => {
      const r = (el as HTMLElement).getBoundingClientRect();
      const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (at === null) return "nothing";
      return at === el || el.contains(at) ? "itself" : `another element (${at.tagName}.${(at as HTMLElement).className})`;
    });
  }

  test("27: the + menu is fully visible and clickable, and adds what it says (CR-27)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await expect.poll(async () => status(page, "execute"), { timeout: STEP_TIMEOUT }).toBe("ok");
    for (const width of [1280, 720]) {
      await page.setViewportSize({ width, height: 720 });
      await page.getByTestId("sqlquery-add").click();
      await expect(page.getByTestId("sqlquery-add-menu")).toBeVisible();
      for (const item of ["sqlquery-add-view", "sqlquery-add-query"]) {
        expect(await hitAtCentre(page, item), `${item} at ${width}px`).toBe("itself");
        const box = (await page.getByTestId(item).boundingBox())!;
        expect(box.y).toBeGreaterThanOrEqual(0);
        expect(box.y + box.height).toBeLessThanOrEqual(720);
        expect(box.x + box.width).toBeLessThanOrEqual(width);
      }
      await page.keyboard.press("Escape");
      await expect(page.getByTestId("sqlquery-add-menu")).toHaveCount(0);
    }
    // A click on + closes the menu the mouse opened.
    await page.getByTestId("sqlquery-add").click();
    await expect(page.getByTestId("sqlquery-add-menu")).toBeVisible();
    await page.getByTestId("sqlquery-add").click();
    await expect(page.getByTestId("sqlquery-add-menu")).toHaveCount(0);
    // What the menu adds is what it says: a View tab, then a Query tab — each opens and runs.
    await page.getByTestId("sqlquery-add").click();
    await page.getByTestId("sqlquery-add-view").click();
    await expect(page.getByTestId("sqlquery-tab-view-view1")).toHaveAttribute("aria-selected", "true");
    await expect(line(page)).toHaveText(/^View view1 · \d+ rows · ran [\d.]+ s$/, { timeout: STEP_TIMEOUT });
    await expect(page.getByTestId("compose-depends")).toHaveCount(0);
    await page.getByTestId("sqlquery-add").click();
    await page.getByTestId("sqlquery-add-query").click();
    await expect(page.getByTestId("sqlquery-tab-query-query1")).toHaveAttribute("aria-selected", "true");
    await expect(line(page)).toHaveText(/^Query query1 · 1 row · ran [\d.]+ s$/, { timeout: STEP_TIMEOUT });
    await expect(page.getByTestId("compose-dep-badges")).toHaveText(/nothing yet/);
    // Keyboard: Enter opens, focus lands on the first item, Esc closes and returns focus.
    await page.getByTestId("sqlquery-add").scrollIntoViewIfNeeded();
    await page.getByTestId("sqlquery-add").focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("menuitem", { name: "View…" })).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByRole("menuitem", { name: /^Query…/ })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("sqlquery-add-menu")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-add")).toBeFocused();
  });

  test("28: I pick dependencies from a multi-select dropdown; the picker and the JSON view are one field (CR-28)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    await page.getByTestId("sqlquery-add").click();
    await page.getByTestId("sqlquery-add-query").click();
    await expect(page.getByTestId("sqlquery-tab-query-query1")).toHaveAttribute("aria-selected", "true");
    await renameNode(page, "query", "query1", "adults");
    await expect(page.getByTestId("sqlquery-tab-query-adults")).toHaveAttribute("aria-selected", "true");

    await page.getByTestId("compose-depends").click();
    const menu = page.getByTestId("compose-depends-menu");
    await expect(menu).toBeVisible();
    await expect(menu).toHaveAttribute("aria-multiselectable", "true");
    expect(await menu.locator('[role="option"]').count()).toBe(3);
    await expect(page.getByTestId("compose-depends-on-reports")).toHaveText(/View reports/);
    await expect(page.getByTestId("compose-depends-on-reports")).toHaveAttribute("data-kind", "view");
    await expect(page.getByTestId(`compose-depends-on-${ENTRY}`)).toHaveAttribute("data-kind", "query");
    await expect(page.getByTestId("compose-depends-on-adults")).toHaveCount(0);
    await page.getByTestId("compose-depends-on-reports").click();
    await page.getByTestId(`compose-depends-on-${ENTRY}`).click();
    await expect(page.getByTestId("compose-depends-on-reports")).toHaveAttribute("aria-selected", "true");
    await page.keyboard.press("Escape");
    await expect(menu).toHaveCount(0);
    await expect(page.getByTestId("compose-depends")).toBeFocused();
    // R22: the badges are the selection, in order, each naming its kind.
    // R25: a chip shows the LABEL only; the kind is its accessible name.
    await expect(badgeLabels(page)).toHaveText(["reports", ENTRY]);
    await expect(page.getByTestId("compose-dep-badge").nth(1)).toHaveAttribute("aria-label", `Query ${ENTRY}`);
    // The JSON view of the same node agrees — and since R19 it is the node's LIBRARY: the
    // dependencies are its `relatedArtifact` entries (one `depends-on` per label), not a `dependsOn` array.
    await page.getByTestId("compose-mode-json").click();
    expect(libraryLabels(await activeJson(page))).toEqual(["reports", ENTRY]);
    await page.getByTestId("compose-mode-sql").click();
    // Untick one: it leaves both.
    await pick(page, ENTRY);
    await expect(badgeLabels(page)).toHaveText(["reports"]);
    await page.getByTestId("compose-mode-json").click();
    expect(libraryLabels(await activeJson(page))).toEqual(["reports"]);
    await page.getByTestId("compose-mode-sql").click();
  });

  test("29: I export the node I am on — a Bundle a desktop engine runs (CR-29)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    await expect(page.getByTestId("compose-export")).toHaveText(`Export ${ENTRY}`);
    const download = page.waitForEvent("download");
    await page.getByTestId("compose-export").click();
    const file = await download;
    // R27/R29: the file is named for the workspace's one set of Views and Queries (the canvas),
    // then the node it exports — the old per-document slug named a document that no longer exists.
    expect(file.suggestedFilename()).toBe(`views-and-queries--${ENTRY}.bundle.json`);
    const bundle = JSON.parse(readFileSync((await file.path()) as string, "utf8"));
    expect(bundle.resourceType).toBe("Bundle");
    expect(bundle.entry).toHaveLength(3);
    const library = bundle.entry[0];
    expect(library.resourceType).toBe("Library");
    expect(library.type.coding[0].code).toBe("sql-query");
    expect(library.relatedArtifact.map((r: { label: string }) => r.label)).toEqual(["reports", "patients"]);
    expect(Buffer.from(library.content[0].data, "base64").toString("utf8")).toContain("FROM reports r");
    expect(bundle.entry.slice(1).map((e: { resource: string }) => e.resource)).toEqual(["MeasureReport", "Patient"]);
    for (const entry of bundle.entry.slice(1)) expect(library.relatedArtifact.some((r: { resource: string }) => r.resource === entry.url)).toBe(true);
    // On a View: one ViewDefinition, stamped with its url, and no Library.
    await tab(page, "patients").click();
    await expect(page.getByTestId("compose-export")).toHaveText("Export patients");
    const viewDownload = page.waitForEvent("download");
    await page.getByTestId("compose-export").click();
    const viewBundle = JSON.parse(readFileSync((await (await viewDownload).path()) as string, "utf8"));
    expect(viewBundle.entry).toHaveLength(1);
    expect(viewBundle.entry[0].resource).toBe("Patient");
    expect(viewBundle.entry[0].url).toBe("https://example.org/ViewDefinition/patients");
    // A resource, under the one resourceType the desktop parser accepts for a View (RV-A4-06).
    expect(viewBundle.entry[0].resourceType).toBe("https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition");
    expect(viewBundle.entry.some((e: { resourceType?: string }) => e.resourceType === "Library")).toBe(false);
  });

  test("30: a request that throws on the FIRST run is reported as that run — the footer says it could not run, How this ran never says Not run yet (RV-A3-06)", async ({ page }) => {
    // The first compose request is answered { ok: false, error } — a thrown handler.
    await page.addInitScript(() => {
      const original: (msg: unknown, options?: StructuredSerializeOptions) => void = Worker.prototype.postMessage;
      // The first few requests throw, not only the very first: the canvas is allowed to re-run once
      // it settles (a report or a document update), and a single failing request raced that re-run —
      // a successful retry then overwrote the footer this journey reads. The promise under test is
      // that a THROWN request is reported as that run, whichever run it is.
      let thrown = 0;
      Object.defineProperty(Worker.prototype, "postMessage", {
        configurable: true,
        value: function (this: Worker, msg: unknown, options?: StructuredSerializeOptions) {
          const m = msg as { id?: number; type?: string };
          if (m?.type === "compose_sqlquery" && thrown < 3) {
            thrown += 1;
            setTimeout(() => this.dispatchEvent(new MessageEvent("message", { data: { id: m.id, type: m.type, ok: false, error: "engine worker stopped on purpose" } })), 0);
            return;
          }
          original.call(this, msg, options);
        },
      });
    });
    await evaluatedWorkspace(page);
    await addComposition(page);
    await expect(line(page)).toHaveText(`Query ${ENTRY} could not run`, { timeout: STEP_TIMEOUT });
    await expect(notice(page)).toContainText("engine worker stopped on purpose");
    await reveal(page);
    await expect(page.getByTestId("compose-how-it-ran")).not.toContainText("Not run yet");
    expect(await status(page, "execute")).toBe("failed");
    // Nothing is fabricated for a run that never happened: the table has no rows.
    await expect(page.getByTestId("output-table").locator("tbody tr")).toHaveCount(0);
  });

  test("31: inside the web component the + menu takes its keys in the shadow root and Enter adds what it names (CR-31, RV-A4-04)", async ({ page }) => {
    // The Cleanroom ships no static web-component page, so this journey writes one into the
    // previewed build output (gitignored): the same <cql-cleanroom> element the site embeds,
    // mounting the app in a shadow root. (A page.route() stand-in does not survive the COI
    // service worker's self-reload.)
    const harness = fileURLToPath(new URL("../../dist/wc-probe.html", import.meta.url));
    writeFileSync(
      harness,
      `<!doctype html><html><head><meta charset="UTF-8"><script src="/coi-serviceworker.js"></script>
</head><body style="margin:0"><cql-cleanroom height="90vh"></cql-cleanroom>
<script type="module" src="/cql-cleanroom.js"></script></body></html>`,
    );
    await evaluatedWorkspace(page, "/wc-probe.html");
    const el = page.locator("cql-cleanroom");
    expect(await el.evaluate((h) => h.shadowRoot !== null)).toBe(true);
    await addComposition(page);
    await expect(page.getByTestId("sqlquery-add")).toBeVisible({ timeout: 30_000 });
    // The menu lives INSIDE the shadow tree (the component's portal host), so the app's CSS reaches it.
    await page.getByTestId("sqlquery-add").scrollIntoViewIfNeeded();
    await page.getByTestId("sqlquery-add").focus();
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("sqlquery-add-menu")).toBeVisible();
    const menuRoot = await page.getByTestId("sqlquery-add-menu").evaluate((m) => m.getRootNode() instanceof ShadowRoot);
    expect(menuRoot).toBe(true);
    const focused = () => el.evaluate((h) => (h.shadowRoot as ShadowRoot).activeElement?.getAttribute("data-testid") ?? null);
    await expect.poll(focused).toBe("sqlquery-add-view");
    await page.keyboard.press("ArrowDown");
    await expect.poll(focused).toBe("sqlquery-add-query");
    // "+" adds only: View… and Query… — the list wraps around (owner batch 2, 2026-12-04).
    await page.keyboard.press("ArrowDown");
    await expect.poll(focused).toBe("sqlquery-add-view");
    await page.keyboard.press("ArrowUp");
    await expect.poll(focused).toBe("sqlquery-add-query");
    await page.keyboard.press("ArrowUp");
    await expect.poll(focused).toBe("sqlquery-add-view");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("sqlquery-add-menu")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-tab-query-query1")).toHaveAttribute("aria-selected", "true");
    // Escape from + closes an open menu and hands the focus back.
    await page.getByTestId("sqlquery-add").focus();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByTestId("sqlquery-add-menu")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("sqlquery-add-menu")).toHaveCount(0);
    expect(await focused()).toBe("sqlquery-add");
  });

  test("32: a document I make invalid is refused BEFORE anything runs, and the refusal names MY node — the empty body from the SQL editor, a bad dependency from the Library (CR-32, RV-A4-07; T4c)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    await expect(tableRows(page).first()).toBeVisible({ timeout: STEP_TIMEOUT });

    // A shape the rules refuse is authored where it lives: the Query's SQL body (an empty one) is
    // refused before anything runs, and the refusal names MY node.
    const refuseThroughTheEditor = async (sql: string, expected: RegExp) => {
      await entryTab(page).click();
      await page.getByTestId("compose-mode-sql").click();
      const before = Number(await runSeq(page));
      await setActiveEditorText(page, sql);
      // The run lands as FAILED and names the node the tab is on — not another one.
      await expect.poll(async () => Number(await runSeq(page)), { timeout: STEP_TIMEOUT }).toBe(before + 1);
      await expect(runLine(page)).toHaveAttribute("data-status", "failed");
      await expect(runLine(page)).toHaveAttribute("data-target", ENTRY);
      await expect(line(page)).toHaveText(new RegExp(`^Query ${ENTRY} could not run\\. The table shows \\d+ rows? from the last successful run of Query ${ENTRY}\\.$`));
      // The refusal is typed (a diagnostic with its code) and it names MY node and the field.
      await expect(notice(page)).toHaveAttribute("role", "alert");
      await expect(notice(page)).toContainText(expected);
      // Refused before anything ran: no planner call, no CREATE, nothing executed — and the footer says whose
      // rows the table still shows (the last successful run of the same node).
      await reveal(page);
      expect(await status(page, "generate")).toBe("failed");
      expect(await status(page, "create")).toBe("not_run");
      expect(await status(page, "execute")).toBe("not_run");
      await expect(report(page)).toContainText("planner calls: 0");
      // The node keeps its name and what I wrote stays where I wrote it.
      await expect(entryTab(page)).toHaveCount(1);
      expect(await activeEditorText(page)).toBe("");
      await page.getByTestId("console-tab-results").click();
      expect(await tableRows(page).count()).toBeGreaterThan(0);
      await entryTab(page).click();
    };

    await refuseThroughTheEditor("", new RegExp(`the 3rd View or Query \\("${ENTRY}"\\)\\.sql must be a non-empty SQL body`));
    // Repaired in the same view: the node runs again, and what it answers is its own.
    await setActiveEditorText(page, "SELECT count(*) AS n FROM reports");
    await expect(runLine(page)).toHaveAttribute("data-status", "ok", { timeout: STEP_TIMEOUT });
    await expect(line(page)).toHaveText(/^Query reports_with_demographics · 1 row · ran [\d.]+ s$/);

    // The other authoring path — the Query's JSON view — is its LIBRARY (R19): a `depends-on` that
    // names no node of this composition is refused there, in its own words, with nothing half-applied.
    await page.getByTestId("compose-mode-json").click();
    const libraryJson = await activeJson(page);
    (libraryJson.relatedArtifact as Array<Record<string, unknown>>) = [{ type: "depends-on", label: "nowhere" }];
    await setActiveEditorText(page, JSON.stringify(libraryJson, null, 2));
    await expect(page.getByTestId("compose-json-error")).toContainText('no View or Query here is called "nowhere"');
  });
});

/* ---------- Amendment 6 (owner feedback 2026-12-03): the viewing room's canvas, ported (R14–R17) ---------- */

test.describe("SQLQuery composition — the viewing room's canvas, ported (Amendment 6)", () => {
  /** Add `n` Views with the + menu; the composition grows by `n` tabs. */
  async function addViews(page: Page, n: number): Promise<void> {
    for (let i = 0; i < n; i++) {
      await page.getByTestId("sqlquery-add").click();
      await page.getByTestId("sqlquery-add-view").click();
      await expect(page.getByTestId("sqlquery-add-menu")).toHaveCount(0);
    }
  }
  const box = (locator: ReturnType<Page["getByTestId"]>) => locator.evaluate((e) => e.getBoundingClientRect().height);
  /**
   * R30: the composer pane renders the editor ALONE (the console is the only output surface), so
   * the code-versus-results boundary is the editor column's own splitter — the console beneath it
   * is where the results are. Same promise, moved with the output.
   */
  const boundary = (page: Page) => page.getByRole("separator", { name: "Resize editor and console" });

  test("33: when a run fails I read why in the results, above the table — there is no Diagnostics tab and no header over the tabs; the steps are under SQL (R17)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    // The canvas has no composition header, and no Diagnostics tab anywhere in it.
    await expect(pane(page).getByRole("heading", { name: "Composition" })).toHaveCount(0);
    await noDiagnosticsTab(page);
    await expect(page.getByTestId("console-tab-results")).toBeVisible();
    await expect(page.getByTestId("console-tab-sql")).toBeVisible();
    // A clean run shows no notice block and never the words "No diagnostics".
    await expect(notice(page)).toHaveCount(0);
    expect(await pane(page).innerText()).not.toMatch(/No diagnostics/);

    // Break the SQL: the reason is in the results, above the table, with its severity.
    await setSql(page, "SELECT no_such_column FROM reports r");
    expect(await runOn(page, "sql")).toBe("failed");
    await expect(notice(page)).toBeVisible();
    await expect(notice(page)).toHaveJSProperty("role", "alert");
    await expect(notice(page).getByTestId("compose-notice-row").first()).toHaveAttribute("data-severity", "error");
    await expect(notice(page)).toContainText(/error/i);
    await expect(notice(page)).toContainText("no_such_column");
    // It sits above the table, in the results box; the last good rows are still there. (R30: the notice
    // is the results panel's first block, so its top IS the panel's top — "in the box, above the table".)
    expect((await notice(page).boundingBox())!.y).toBeLessThan((await page.getByTestId("output-table").boundingBox())!.y);
    expect((await notice(page).boundingBox())!.y).toBeGreaterThanOrEqual((await page.getByTestId("console-panel-results").boundingBox())!.y);
    await expect(tableRows(page).first()).toBeVisible();
    await expect(line(page)).toHaveText(new RegExp(`^Query ${ENTRY} could not run\\. The table shows \\d+ rows from the last successful run of (Query|View) [a-z_]+\\.$`));
    await noDiagnosticsTab(page);
    // The steps are under SQL: execute failed there, and nothing is styled as a diagnostic.
    await reveal(page);
    expect(await status(page, "execute")).toBe("failed");
    await expect(page.getByTestId("compose-how-it-ran")).toBeVisible();
  });

  test("34: I can resize the code versus the results — drag the boundary, or press the arrow keys on it (R14)", async ({ page }) => {
    // A window with room: the code (the composition's editor) above, the console — which holds every
    // result since R30 — below. The boundary between them is the editor column's splitter.
    await page.setViewportSize({ width: 1440, height: 900 });
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    const handle = boundary(page);
    await expect(handle).toBeVisible();
    const code = page.getByTestId("compose-editor");
    // The splitter sizes the console itself; its results tab panel scrolls inside it, so the console
    // is the box that gives room to the code (R30: the console is the results' one home).
    const output = page.getByTestId("results-console");
    // The rows of the first run take their share of the editor area, so the pane is measured from
    // THERE — a baseline taken before the table exists reads a taller pane than the drag sees.
    await expect(page.getByTestId("output-table")).toBeVisible({ timeout: STEP_TIMEOUT });
    const before = await box(code);
    const outputBefore = await box(output);
    // Drag the boundary: the code takes room and the console gives the same room up — the boundary
    // MOVED, it is not a fixed pixel table (a drag is clamped at the splitter's own 0.3–2.5 limits).
    const hb = (await handle.boundingBox())!;
    await page.mouse.move(hb.x + hb.width / 2, hb.y + hb.height / 2);
    await page.mouse.down();
    await page.mouse.move(hb.x + hb.width / 2, hb.y + 160, { steps: 8 });
    await page.mouse.up();
    const dragged = await box(code);
    const outputAfter = await box(output);
    expect(Math.abs(dragged - before)).toBeGreaterThan(10);
    // The side that grew is the one the drag moved toward, and the other side paid for it.
    expect(Math.sign(dragged - before)).toBe(-Math.sign(outputAfter - outputBefore));
    // The keys on the handle move it too, in both directions (Down gives the pane above more room).
    await handle.focus();
    await page.keyboard.press("ArrowUp");
    const keyedUp = await box(code);
    expect(Math.abs(keyedUp - dragged)).toBeGreaterThan(5);
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowDown");
    const keyedDown = await box(code);
    expect(Math.abs(keyedDown - keyedUp)).toBeGreaterThan(5);
    expect(Math.sign(keyedDown - keyedUp)).toBe(-Math.sign(keyedUp - dragged));
    // Sane limits: the results never vanish.
    for (let i = 0; i < 60; i++) await page.keyboard.press("ArrowDown");
    expect(await box(output)).toBeGreaterThanOrEqual(100);
    await expect(page.getByTestId("output-table")).toBeVisible();
  });

  test("35: with ten nodes the Views drawer lists every one — none hidden, the open node still reads as open, and + opens its menu right there (R15, reworded for R24: the nodes are rows of the drawer)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await addViews(page, 7);
    const rows = await openCompositionRows(page);
    await expect(rows).toHaveCount(10);
    // Every node row lies inside the Views drawer, across its full width; the drawer does not scroll sideways.
    const layout = await page.getByTestId("nav-list-views").evaluate((list) => {
      const box = list.getBoundingClientRect();
      const tabs = Array.from(list.querySelectorAll('[data-testid="compose-node-row"] [role="option"]'));
      return {
        scroll: list.scrollWidth <= list.clientWidth + 1,
        count: tabs.length,
        inside: tabs.every((t) => {
          const r = t.getBoundingClientRect();
          return r.width > 0 && r.left >= box.left - 1 && r.right <= box.right + 1;
        }),
      };
    });
    expect(layout.count, "ten nodes are listed").toBe(10);
    expect(layout.scroll, "the drawer does not scroll sideways").toBe(true);
    expect(layout.inside, "every node row lies inside the drawer").toBe(true);
    // The open node reads as the open node: filled and bordered, wherever it sits in the list.
    for (const label of ["view6", ENTRY]) {
      await page.getByTestId(`sqlquery-tab-${label === ENTRY ? "query" : "view"}-${label}`).click();
      await expect(runLine(page)).toHaveAttribute("data-target", label, { timeout: STEP_TIMEOUT });
      const open = await page.getByTestId(`sqlquery-tab-${label === ENTRY ? "query" : "view"}-${label}`).evaluate((t) => {
        const cs = getComputedStyle(t);
        return { selected: t.getAttribute("aria-selected"), border: cs.borderTopColor, bg: cs.backgroundColor };
      });
      expect(open.selected).toBe("true");
      expect(open.border).not.toBe("rgba(0, 0, 0, 0)");
      expect(open.bg).not.toBe("rgba(0, 0, 0, 0)");
    }
    // + (in the drawer's toolbar) still opens its menu below it, whole on screen; the keys add what they name.
    const add = page.getByTestId("sqlquery-add");
    const ab = (await add.boundingBox())!;
    await add.click();
    const menu = page.getByTestId("sqlquery-add-menu");
    await expect(menu).toBeVisible();
    const mb = (await menu.boundingBox())!;
    expect(mb.y).toBeGreaterThanOrEqual(ab.y + ab.height - 1);
    expect(mb.x + mb.width).toBeLessThanOrEqual(page.viewportSize()!.width);
    await expect(page.getByTestId("sqlquery-add-view")).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByTestId("sqlquery-add-query")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(rows).toHaveCount(11);
    await expect(page.getByTestId("sqlquery-tab-query-query1")).toBeVisible();
  });

  test("36: a Query with nine other nodes caps its Depends-on list at five and offers '+4 more'; every name is there once I expand it (R15; the cap is the owner's 5, 2026-12-03)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await addViews(page, 7);
    await entryTab(page).click();
    await expect(runLine(page)).toHaveAttribute("data-target", ENTRY, { timeout: STEP_TIMEOUT });
    await page.getByTestId("compose-depends").click();
    const picker = page.getByTestId("compose-depends-menu");
    await expect(picker).toBeVisible();
    await expect(picker.locator('[role="option"][data-kind]')).toHaveCount(5);
    const more = page.getByTestId("compose-depends-more");
    await expect(more).toHaveText("+4 more");
    await expect(more).toHaveAccessibleName("+4 more");
    // The list fits the window.
    const pb = (await picker.boundingBox())!;
    expect(pb.y + pb.height).toBeLessThanOrEqual(page.viewportSize()!.height);
    // Enter expands it: nine options, the row is gone, and the names I know are intact.
    await more.focus();
    await page.keyboard.press("Enter");
    await expect(picker.locator('[role="option"][data-kind]')).toHaveCount(9);
    await expect(more).toHaveCount(0);
    for (const label of ["reports", "patients", "view1", "view6", "view7"]) await expect(page.getByTestId(`compose-depends-on-${label}`)).toBeVisible();
    await expect(page.getByTestId("compose-depends-on-patients")).toContainText("View patients");
    // Tick one: the bar says so, under the same name.
    await page.getByTestId("compose-depends-on-view6").click();
    await expect(page.getByTestId("compose-dep-badges")).toContainText("view6");
  });

  test("37: SQL | JSON is one editor, and JSON always shows the Query's definition; my JSON edit and my unfinished JSON both survive the switch (R16, R17)", async ({ page }) => {
    // A window with room: at 1440x900 the editor area holds the code and the results above the console.
    await page.setViewportSize({ width: 1440, height: 900 });
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    const editors = pane(page).locator('[data-testid^="compose-pane-"]:not([hidden])');
    await expect(editors).toHaveCount(1);
    await expect(editors.locator(".monaco-editor")).toBeVisible();
    // JSON: still exactly one editor, visible, and holding the Query's Library (R19: `content.data` is the SQL).
    await page.getByTestId("compose-mode-json").click();
    await expect(editors).toHaveCount(1);
    await expect(editors.locator(".monaco-editor")).toBeVisible();
    // R16: the JSON view is a full-size box — Monaco lays itself out absolutely, so a wrapper with
    // no height gives it a 5 px strip. Wait for the layout, then measure it (a strip never grows).
    await expect.poll(async () => (await editors.locator(".monaco-editor").boundingBox())!.height, { timeout: 30_000 }).toBeGreaterThan(100);
    await expect.poll(async () => (await activeJson(page)).resourceType).toBe("Library");
    await expectActiveEditor(page, /"data"/);
    // An edit in JSON is in the SQL when I switch back, and still in the JSON after that.
    const doc = (await activeJson(page)) as unknown as { content: Array<{ data: string }> };
    const sql = Buffer.from(doc.content[0].data, "base64").toString("utf8");
    const nextLibrary = JSON.parse(await activeEditorText(page)) as Record<string, unknown>;
    (nextLibrary.content as Array<{ data: string }>)[0].data = Buffer.from(`${sql}\n-- edited in JSON\n`, "utf8").toString("base64");
    await setActiveEditorText(page, JSON.stringify(nextLibrary, null, 2));
    await expect(runLine(page)).toHaveAttribute("data-status", "ok", { timeout: STEP_TIMEOUT });
    await page.getByTestId("compose-mode-sql").click();
    await expect(editors).toHaveCount(1);
    await expectActiveEditor(page, /-- edited in JSON/);
    // Back in JSON, the same edit is the Library's `content[0].data` (R19: it travels base64).
    await page.getByTestId("compose-mode-json").click();
    await expect
      .poll(async () => Buffer.from(((await activeJson(page)) as unknown as { content: Array<{ data: string }> }).content[0].data, "base64").toString("utf8"))
      .toMatch(/-- edited in JSON/);
    // JSON I have not finished is not thrown away by the switch: it waits, with the reason.
    await setActiveEditorText(page, '{\n  "kind": "query",\n  "sql": "SELECT 1');
    await expect(page.getByTestId("compose-json-error")).toBeVisible();
    await page.getByTestId("compose-mode-sql").click();
    await expectActiveEditor(page, /-- edited in JSON/);
    await page.getByTestId("compose-mode-json").click();
    await expectActiveEditor(page, /"sql": "SELECT 1$/);
    await expect(page.getByTestId("compose-json-error")).toBeVisible();
  });
});

/* ---------- R24 (owner clarification 2026-12-03): the composer's node tabs live in the LEFT pane ---------- */

test.describe("SQLQuery composition — the nodes are rows of the Views drawer (R24)", () => {
  /** A `sql-query` Library in R19's shape: the SQL base64 in `content[0].data`, one `depends-on` entry per dependency. */
  const library = (name: string, sql: string, dependsOn: Array<{ label: string }>) => ({
    resourceType: "Library",
    status: "active",
    name,
    type: { coding: [{ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: "sql-query" }] },
    meta: { profile: ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"] },
    content: [{ contentType: "application/sql;dialect=duckdb", data: Buffer.from(sql, "utf8").toString("base64") }],
    relatedArtifact: dependsOn.map((d) => ({ type: "depends-on", ...d })),
  });

  test("38: the Views drawer lists a composition's Views and Queries by name; I pick one and the main area shows it; there is no second tab strip in the main area (R24)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    const rows = await openCompositionRows(page);
    await expect(rows).toHaveCount(3);
    // In the LEFT pane: every node row is inside the nav rail, under its composition's row.
    expect(await rows.evaluateAll((els) => els.every((el) => el.closest('[data-testid="nav-rail"]') !== null))).toBe(true);
    // 2026-12-04 review: each row is the NAME only — no badge, no type text (the two lists say
    // Views and Queries). The kind and what a View reads are the row's accessible name and its
    // tooltip, and the read itself is the pane's own `Reads` control.
    await expect(rows.nth(0).locator(".nav-item-label")).toHaveText("reports");
    await expect(rows.nth(1).locator(".nav-item-label")).toHaveText("patients");
    await expect(rows.nth(2).locator(".nav-item-label")).toHaveText(ENTRY);
    await expect(rows.nth(0)).toHaveAttribute("data-kind", "view");
    await expect(rows.nth(2)).toHaveAttribute("data-kind", "query");
    await expect(tab(page, "reports")).toHaveAttribute("aria-label", "View reports");
    await expect(tab(page, "reports")).toHaveAttribute("title", /reads MeasureReport/);
    await expect(tab(page, "patients")).toHaveAttribute("title", /reads Dataset resources/);
    await expect(entryTab(page)).toHaveText(ENTRY);
    await expect(entryTab(page)).toHaveAttribute("aria-label", `Query ${ENTRY}`);
    // The main area repeats no node tab strip: no strip, no node tabs, no "+" of its own.
    await expect(page.getByTestId("compose-tabs")).toHaveCount(0);
    await expect(pane(page).getByRole("tablist", { name: /views and queries/i })).toHaveCount(0);
    await expect(pane(page).locator('[data-testid^="sqlquery-tab-view-"], [data-testid^="sqlquery-tab-query-"]')).toHaveCount(0);
    await expect(pane(page).getByTestId("sqlquery-add")).toHaveCount(0);
    await expect(page.getByTestId("nav-rail").getByTestId("sqlquery-add")).toHaveCount(1);
    // I pick a node in the drawer: it runs, its row is the open one, and the main area shows THAT node.
    expect(await nextRun(page, () => tab(page, "patients").click(), "patients")).toBe("ok");
    await expect(tab(page, "patients")).toHaveAttribute("aria-selected", "true");
    await expect(tab(page, "reports")).toHaveAttribute("aria-selected", "false");
    await expect(entryTab(page)).toHaveAttribute("aria-selected", "false");
    await expect(page.getByTestId("compose-view-label")).toHaveValue("patients");
    await expect(runLine(page)).toHaveAttribute("data-kind", "view");
    // The composition is the main area's open editor tab (R29: one canvas per workspace). Owner
    // batch 3 (2026-12-04): that tab is named after the NODE it shows, exactly — here the `patients`
    // View, which is what the main area has just been switched to.
    await expect(page.getByRole("tab", { name: "View patients" })).toHaveAttribute("aria-selected", "true");
    // And back: the entry Query is one click away, in the same place.
    expect(await nextRun(page, () => entryTab(page).click(), ENTRY)).toBe("ok");
    await expect(page.getByTestId("compose-view-label")).toHaveValue(ENTRY);
  });

  test("39: I add a Query from a Library behind the drawer's import caret — it opens on its JSON, and the Library I paste there becomes the Query (R24, R19's codec; caret: owner batch 2)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await expect.poll(async () => status(page, "execute"), { timeout: STEP_TIMEOUT }).toBe("ok");
    // The controls sit in the Views drawer (R26: the old rail's + / +SQL pair is gone; owner
    // batch 2 split what is left into "+ adds" and "▾ imports").
    await expect(page.getByTestId("nav-add-views")).toHaveCount(0);
    await expect(page.getByTestId("nav-add-sqlquery")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-add")).toBeVisible();
    await page.getByTestId("sqlquery-add").click();
    await expect(page.getByTestId("sqlquery-add-view")).toBeVisible();
    await expect(page.getByTestId("sqlquery-add-query")).toBeVisible();
    // "Add Query from Library…" is an import now: it lives behind the caret beside "+" (owner batch 2).
    await expect(page.getByTestId("sqlquery-add-query-library")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await page.getByTestId("sqlquery-import").click();
    await page.getByTestId("sqlquery-add-query-library").click();
    await expect(page.getByTestId("sqlquery-import-menu")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-tab-query-query1")).toHaveAttribute("aria-selected", "true");
    // … opened on its JSON view.
    await expect(page.getByTestId("compose-mode-json")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("compose-json-hint")).toBeVisible();
    await expect.poll(async () => (await activeJson(page)).resourceType).toBe("Library");
    // A Library naming its SQL and its dependency: the node takes the SQL, the dependency, and the Library's name.
    const pasted = library("adult_patients", "SELECT p.patient_id FROM patients p WHERE p.birth_date < '2000-01-01'", [{ label: "patients" }]);
    expect(await nextRun(page, () => setActiveEditorText(page, JSON.stringify(pasted, null, 2)), "adult_patients")).toBe("ok");
    await expect(page.getByTestId("sqlquery-tab-query-adult_patients")).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("sqlquery-tab-query-query1")).toHaveCount(0);
    await expect(line(page)).toHaveText(/^Query adult_patients · \d+ rows · ran [\d.]+ s$/);
    // The SQL view shows the pasted SQL; the bar names the dependency.
    await page.getByTestId("compose-mode-sql").click();
    await expectActiveEditor(page, /FROM patients p/);
    await expect(page.getByTestId("compose-dep-badges")).toHaveText(/patients/);
    // A Library that names a node this composition does not have is refused with the reason and kept as my draft.
    await page.getByTestId("compose-mode-json").click();
    const unknown = library("grown_patients", "SELECT p.patient_id FROM patients p", [{ label: "nope" }]);
    await setActiveEditorText(page, JSON.stringify(unknown, null, 2));
    await expect(page.getByTestId("compose-json-error")).toContainText('no View or Query here is called "nope"');
    await expect(page.getByTestId("sqlquery-tab-query-adult_patients")).toHaveCount(1);
    await expect(page.getByTestId("sqlquery-tab-query-grown_patients")).toHaveCount(0);
    // Refused, the draft stays where I wrote it (nothing is half-applied).
    await expectActiveEditor(page, /grown_patients/);
  });

  test("40: I rename a node in the drawer and the nodes that depend on it follow (R24)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    const seq = await runSeq(page);
    await renameView(page, "patients", "people");
    await expect(tab(page, "patients")).toHaveCount(0);
    await expect(tab(page, "people")).toHaveCount(1);
    // The node I am on is unchanged, and nothing ran for the rename alone.
    await expect(entryTab(page)).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("sqlquery-view-label")).toHaveCount(0);
    expect(await runSeq(page)).toBe(seq);
    // The Query that depends on the renamed View follows — in its bar and in its JSON. The rename
    // carries `dependsOn` (R24: the same rename rule as the viewing room); it does NOT rewrite the
    // author's SQL text, which names the old table until its author updates it — and the run then
    // says so, loudly, instead of a table quietly disappearing.
    await expect(badgeLabels(page)).toHaveText(["reports", "people"]);
    await page.getByTestId("compose-mode-json").click();
    // R19: the JSON is the node's Library — the rename carried its `depends-on` labels with it.
    expect(libraryLabels(await activeJson(page))).toEqual(["reports", "people"]);
    await page.getByTestId("compose-mode-sql").click();
    expect(await runOn(page, "sql")).toBe("failed");
    await expect(page.getByTestId("compose-notice")).toContainText("patients");
    await setSql(page, "SELECT r.*, p.birth_date, p.gender FROM reports r LEFT JOIN people p ON p.patient_ref = r.patient_id ORDER BY r.patient_id");
    expect(await runOn(page, "sql")).toBe("ok");
    // A name the rules refuse is named at the input and commits nothing.
    await renameView(page, "people", "reports");
    const input = page.getByTestId("sqlquery-view-label");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(page.getByTestId("sqlquery-label-problem")).toContainText('already called "reports"');
    await input.press("Escape");
    await expect(input).toHaveCount(0);
    await expect(tab(page, "people")).toHaveCount(1);
    await expect(tab(page, "patients")).toHaveCount(0);
  });

  test("41: I remove a node another node depends on and am told which one; once nothing depends on it, it goes (R24)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    const seq = await runSeq(page);
    await page.getByTestId("sqlquery-remove-patients").click();
    const refusal = page.getByTestId("sqlquery-remove-refused");
    await expect(refusal).toBeVisible();
    await expect(refusal).toHaveAttribute("role", "alert");
    await expect(refusal).toContainText(`Cannot remove View "patients": Query "${ENTRY}" depends on it`);
    // Nothing was removed and nothing ran.
    await expect(tab(page, "patients")).toHaveCount(1);
    expect(await runSeq(page)).toBe(seq);
    // Untick the dependency, then remove: the node is gone, the refusal with it.
    await pick(page, "patients");
    // R22: the trigger just says "Depends on" — the selection is the badges on the bar.
    await expect(page.getByTestId("compose-dep-badges")).toHaveText(/reports/);
    await expect(page.getByTestId("compose-dep-badge")).toHaveCount(1);
    await page.getByTestId("sqlquery-remove-patients").click();
    await expect(tab(page, "patients")).toHaveCount(0);
    await expect(refusal).toHaveCount(0);
    await expect(page.getByTestId("compose-node-row")).toHaveCount(2);
    // Its table is gone with it; the entry Query still names it, and the run says so. What is left
    // runs: the View the Query does depend on still creates its table.
    expect(await runOn(page, "sql")).toBe("failed");
    await setSql(page, "SELECT * FROM reports");
    expect(await runOn(page, "sql")).toBe("ok");
  });

  test("42: the composition's nodes are ONE list of selectable items — a listbox of options with the open one selected, never tabs without a tablist (T4c a11y)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    // The rows are options of a list named for what it is: this composition's nodes.
    const list = page.getByRole("listbox", { name: "Views and Queries" });
    await expect(list).toBeVisible();
    await expect(list.getByRole("option")).toHaveCount(3);
    // The open node is the SELECTED option (one at a time), and it is the one the main area shows.
    await expect(list.getByRole("option", { name: `Query ${ENTRY}` })).toHaveAttribute("aria-selected", "true");
    await expect(list.getByRole("option", { name: "View patients" })).toHaveAttribute("aria-selected", "false");
    // Invalid ARIA before T4c: `role="tab"` with no tablist anywhere. It is gone from the drawer.
    await expect(page.locator('[data-testid="nav-rail"] [role="tab"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="compose-node-row"][role="tab"]')).toHaveCount(0);
    // Picking an option opens that node in the main area (the same promise as a click, by keyboard).
    await list.getByRole("option", { name: "View patients" }).focus();
    await page.keyboard.press("Enter");
    await expect(list.getByRole("option", { name: "View patients" })).toHaveAttribute("aria-selected", "true");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients", { timeout: STEP_TIMEOUT });
    // ArrowDown/ArrowUp walk the list without changing what the main area shows.
    await list.getByRole("option", { name: "View patients" }).focus();
    await page.keyboard.press("ArrowDown");
    await expect(list.getByRole("option", { name: `Query ${ENTRY}` })).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(list.getByRole("option", { name: "View patients" })).toBeFocused();
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
  });

  /**
   * R28 (0.0.28): the retired View pane's two promises, kept on the shared
   * surface. The rows of a View now land in the console's Results tab (R30) and
   * an absent MeasureReports session is the composer's OWN notice — the same
   * "waiting for the measure evaluation" behaviour, in the shared words.
   */
  test("43: a View over MeasureReports, opened before the measure has evaluated, says what it waits for and its rows appear by themselves when the evaluation finishes (R20, R28)", async ({ page }) => {
    test.setTimeout(600_000);
    await page.setViewportSize({ width: 1280, height: 720 });
    // Hold every whole-library evaluation until the View is open: the session then has no MeasureReports.
    await page.addInitScript(() => {
      const w = window as any;
      const original = Worker.prototype.postMessage;
      w.__heldEvaluations = [];
      w.__releaseEvaluations = () => {
        for (const h of w.__heldEvaluations.splice(0)) original.call(h.worker, h.msg);
      };
      Worker.prototype.postMessage = function (this: Worker, msg: any, ...rest: any[]) {
        if (msg && msg.type === "evaluate_library" && msg.emit_sql !== false) {
          w.__heldEvaluations.push({ worker: this, msg });
          return;
        }
        return original.call(this, msg, ...rest);
      } as typeof Worker.prototype.postMessage;
    });
    await page.goto("/?example=cms125-workspace");
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await page.locator("[data-testid=nav-toggle-views]").click();
    const row = page.getByTestId("sqlquery-tab-view-MeasureReportPopulations");
    await expect(row).toBeVisible({ timeout: 60_000 });
    const openedAt = Date.now();
    await row.click();
    await expect(pane(page)).toBeVisible({ timeout: 30_000 });
    // Before the evaluation: the results SAY so, in plain words — no bare spinner, no rows.
    await expect(page.getByTestId("compose-status")).toHaveAttribute("data-status", "failed", { timeout: STEP_TIMEOUT });
    await expect(page.getByTestId("compose-notice-row").filter({ hasText: "measure_reports_missing" })).toBeVisible();
    await expect(page.getByTestId("compose-notice")).toHaveAttribute("role", "alert");
    await expect(page.getByTestId("compose-notice")).toContainText(/MeasureReports/);
    await expect(page.getByTestId("compose-notice")).toContainText(/evaluate the measure/i);
    await expect(page.getByTestId("compose-status-line")).toContainText(/could not run/);
    await expect(page.locator('[data-testid="console-panel-results"] [data-testid="output-table"] tbody tr')).toHaveCount(0);
    // The app asks for the evaluation (held, so the session still has no reports): still the words.
    await expect.poll(() => page.evaluate(() => (window as unknown as { __heldEvaluations: unknown[] }).__heldEvaluations.length), { timeout: 180_000 }).toBeGreaterThan(0);
    await expect(page.getByTestId("compose-status")).toHaveAttribute("data-status", "failed");
    // Released: the rows appear by themselves (no click of mine) and the notice goes.
    await page.evaluate(() => (window as unknown as { __releaseEvaluations: () => void }).__releaseEvaluations());
    const rows = page.locator('[data-testid="console-panel-results"] [data-testid="output-table"] tbody tr');
    await expect(rows.first()).toBeVisible({ timeout: 300_000 });
    await expect(page.getByTestId("compose-notice")).toHaveCount(0);
    await expect(page.getByTestId("compose-status")).toHaveAttribute("data-status", "ok");
    const msToRows = Date.now() - openedAt;
    // It completes at 1280×720: the table's first rows are on screen.
    const table = page.locator('[data-testid="console-panel-results"] [data-testid="output-table"]');
    const firstOnScreen = await table.locator("tbody tr").evaluateAll((trs) => trs.filter((r) => r.getBoundingClientRect().bottom <= window.innerHeight && r.getBoundingClientRect().top >= 0).length);
    console.log(`R20 at 1280x720: rows on screen ${firstOnScreen}; opened to rows ${msToRows} ms`);
    expect(firstOnScreen).toBeGreaterThanOrEqual(1);
  });

  test("44: a View I add is seeded from the measure once, and its JSON is what runs (R28, the retired pane's copy-from-measure promise)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await openViewsDrawer(page);
    await page.getByTestId("sqlquery-add").click();
    await page.getByTestId("sqlquery-add-view").click();
    await expect(page.getByTestId("compose-view-bar")).toBeVisible({ timeout: 30_000 });
    // The new View starts from the measure's derived ViewDefinition — runnable at once, over the MeasureReports.
    const seeded = JSON.parse(await activeEditorText(page)) as Record<string, unknown>;
    expect(seeded.resource).toBe("MeasureReport");
    expect(JSON.stringify(seeded.select)).toContain("patient_id");
    await expect(page.getByTestId("compose-status")).toHaveAttribute("data-status", "ok", { timeout: STEP_TIMEOUT });
    // Editing the JSON is the edit: the rows follow the View's own definition.
    await setActiveEditorText(
      page,
      JSON.stringify({ resource: "MeasureReport", name: "id_only", select: [{ column: [{ name: "patient_id", path: "%resource.subject.reference", type: "string" }] }] }, null, 2),
    );
    await expect
      .poll(async () => (await page.locator('[data-testid="console-panel-results"] [data-testid="output-table"] thead').innerText().catch(() => "")).replace(/\s+/g, " ").trim(), { timeout: STEP_TIMEOUT })
      .toBe("patient_id");
  });

  /**
   * R30/RV-R31-01 (0.0.28): the SQL tab shows the SQL THAT PRODUCED THE ROWS ON
   * SCREEN — and when a run failed, it says whose SQL the statement is instead of
   * presenting the last successful run's statement as this run's.
   *
   * Owner batch 9 (2026-12-05): the provenance HEADER is gone (`console-sql-what`),
   * because it repeated the line the results footer and the run selector already
   * state. The test's promise is unchanged and is now kept by the two surfaces that
   * carry the facts: the footer's own line (the same sentence) and the stale note
   * over the statement. The header's ABSENCE is asserted here too, so it cannot
   * come back unnoticed.
   */
  test("45: a failed run never puts its heading over the last successful run's SQL — the SQL tab says whose statement it is (RV-R31-01)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    const reported = (await reportsCount(page)) as number;
    await expectResultRows(page, reported);

    // A SUCCESSFUL run: the footer names this run, the statement is this run's, and the
    // SQL tab carries no second header (owner batch 9).
    await revealSql(page);
    await expect(page.getByTestId("console-sql-what")).toHaveCount(0);
    await expect(page.getByTestId("output-table-footer").getByTestId("compose-status-line")).toContainText(
      `Query ${ENTRY} · ${reported} rows · ran `,
    );
    // EXACTLY ONE statement, and it is what ran (owner, 2026-12-05): no `① Generated` block above it and no
    // `③ Executed` marker — the plan's per-view CREATE statements are one collapsed row each in "How this ran".
    const goodSql = await page.getByTestId("sql-view").innerText();
    expect(goodSql).not.toContain("-- ① Generated");
    expect(goodSql).not.toContain("-- ③ Executed");
    expect(goodSql).not.toContain("CREATE OR REPLACE VIEW");
    await expect(page.getByTestId("compose-create-sql-reports")).toHaveCount(1);
    await expect(page.getByTestId("console-sql-stale")).toHaveCount(0);

    // Break a VIEW: its run fails and the last good rows stay (CR-25's state).
    await tab(page, "patients").click();
    const patients = JSON.parse(await activeEditorText(page)) as { select: Array<{ column: Array<Record<string, unknown>> }> };
    patients.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setActiveEditorText(page, JSON.stringify(patients, null, 2)))).toBe("failed");

    // The SQL tab now: the failure, whose rows AND whose SQL are on screen. The stale note
    // says whose statement is below — never the broken View's heading over it, and never a new
    // `③ Executed`; and no header at all (owner batch 9).
    await revealSql(page);
    await expect(page.getByTestId("console-sql-what")).toHaveCount(0);
    // …and the results' OWN footer says the same sentence (owner batch 6, 2026-12-05): it is the footer's
    // statistics slot, in the same row as the pager — which still pages the rows the sentence names.
    const failedFooter = page.getByTestId("output-table-footer");
    await expect(failedFooter.getByTestId("compose-status-line")).toHaveText(
      `View patients could not run. The table shows ${reported} rows from the last successful run of Query ${ENTRY}.`,
    );
    await expect(failedFooter.getByTestId("output-table-pager")).toHaveCount(1);
    await expect(page.getByTestId("console-sql-stale")).toHaveText(
      `The SQL below is from the last successful run of Query ${ENTRY}.`,
    );
    const staleSql = await page.getByTestId("sql-view").innerText();
    // It IS the successful run's statement (the same one statement), not this run's.
    expect(goodSql).toContain(staleSql);
    expect(staleSql).not.toContain("not-a-fhir-type");
    await expect(page.getByTestId("sql-view")).not.toContainText("not-a-fhir-type");

    // A good run clears the sentence, and the View that ran is the footer's line.
    patients.select[0].column.pop();
    expect(await nextRun(page, () => setActiveEditorText(page, JSON.stringify(patients, null, 2)))).toBe("ok");
    await revealSql(page);
    await expect(page.getByTestId("output-table-footer").getByTestId("compose-status-line")).toContainText("View patients · ");
    await expect(page.getByTestId("console-sql-what")).toHaveCount(0);
    await expect(page.getByTestId("console-sql-stale")).toHaveCount(0);
    await expect(page.getByTestId("sql-view")).not.toContainText("-- ③ Executed");
  });

  test("46: the SQL tab follows a successful run — the statement of the View or Query that just ran (R30, RV-R31-01)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    // The entry Query: the generated CREATE VIEWs, then the statement that produced the rows.
    // Owner batch 9: the run is named by the footer beside the pager, not by a header over the SQL.
    await revealSql(page);
    await expect(page.getByTestId("console-sql-what")).toHaveCount(0);
    await expect(page.getByTestId("output-table-footer").getByTestId("compose-status-line")).toContainText(`Query ${ENTRY} · `);
    // ONE statement: the Query's own body. The `CREATE OR REPLACE VIEW "reports"` it built on is one
    // collapsed row under "How this ran" — never a prefix on the statement that answered.
    const querySql = await page.getByTestId("sql-view").innerText();
    expect(querySql).not.toContain("CREATE OR REPLACE VIEW");
    expect(querySql).toContain("FROM reports");
    await expect(page.getByTestId("compose-create-sql-reports")).toHaveCount(1);
    // A different node replaces the statement: the SQL follows what ran, not what was there before.
    expect(await runOn(page, "patients")).toBe("ok");
    await revealSql(page);
    await expect(page.getByTestId("output-table-footer").getByTestId("compose-status-line")).toContainText("View patients · ");
    const viewSql = await page.getByTestId("sql-view").innerText();
    expect(viewSql).not.toBe(querySql);
    expect(viewSql).not.toContain("-- ③ Executed");
    expect(viewSql).not.toContain("could not run");
  });

  /**
   * R30/RV-R31-03 (0.0.28): the console shows WHICHEVER RAN LAST. The node → CQL
   * direction was broken for a whole session during the round (a CQL evaluation
   * never took the console back) and was fixed by code reading only — no test
   * pinned it. This journey pins both directions.
   */
  test("47: the console shows whichever ran last — a CQL evaluation takes it back from a View/Query run, and a run takes it back again (R30, RV-R31-03)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    // A View/Query run is what the console shows.
    await expect(page.getByTestId("console-node-results")).toBeVisible();
    await expect(page.getByTestId("compose-status")).toBeVisible();
    await expect(page.getByTestId("results-table")).toHaveCount(0);

    // Evaluate the library: its rows replace the node's rows, in the same Results tab.
    await page.locator("[data-testid^=editor-tab-library-]").first().click();
    await expect(page.getByTestId("cql-editor")).toBeVisible({ timeout: 60_000 });
    await page.getByTestId("editor-run").click();
    await expect(page.getByTestId("results-table")).toBeVisible({ timeout: STEP_TIMEOUT });
    await expect(page.getByTestId("compose-status")).toHaveCount(0);
    await expect(page.getByTestId("console-node-results")).toHaveCount(0);
    // The SQL tab follows the evaluation and says so; a CQL run has no composer steps, so
    // nothing about "how this ran" appears under its SQL (2026-12-04: one tab, not two).
    await revealSql(page);
    // Owner batch 9: no provenance header — the library the SQL came from is the results footer's first
    // fact (`<library> · N rows · M columns · …`), which is where the header's one unique datum moved.
    await expect(page.getByTestId("console-sql-what")).toHaveCount(0);
    // The library the statement came from is the footer's first fact: `<library> · N rows · M columns · …`.
    await expect(page.getByTestId("results-table-stats")).toContainText(/^CleanroomDemo · \d+ rows · \d+ columns/);
    await expect(page.getByTestId("sql-viewer")).toBeVisible();
    await expect(page.getByTestId("console-sql-stale")).toHaveCount(0);
    await expect(page.getByTestId("compose-how-it-ran")).toHaveCount(0);
    await expect(page.getByTestId("console-tab-how")).toHaveCount(0);

    // And back: a View/Query run takes the console again.
    await page.getByTestId("sqlquery-tab-view-patients").click();
    await expect(page.getByTestId("compose-status")).toHaveAttribute("data-target", "patients", { timeout: STEP_TIMEOUT });
    await page.getByTestId("console-tab-results").click();
    await expect(page.getByTestId("console-node-results")).toBeVisible({ timeout: STEP_TIMEOUT });
    await expect(page.getByTestId("results-table")).toHaveCount(0);
    await revealSql(page);
    await expect(page.getByTestId("sql-view")).toBeVisible();
    await expect(page.getByTestId("output-table-footer").getByTestId("compose-status-line")).toContainText("View patients · ");
    await reveal(page);
    await expect(page.getByTestId("compose-how-it-ran")).toBeVisible();
  });

  /**
   * RV-R31-12 (was RV-T4C-05): the shared 0-row hint names the resource the View
   * reads. It was fixed in the pane and lost again when node rows moved into the
   * console (the console passed `null`), so the two apps disagreed about the same
   * state. Both now call one rule (`lib/canvas.ts:viewResourceOfNode`).
   *
   * 2026-12-04 (owner: "im getting 0 rows from any of the omop views/queries"):
   * the hint is no longer a HEDGE. The Cleanroom knows the loaded dataset's
   * resource-type counts (the Reads control shows them), so it says which resource
   * is absent and how many it loaded (`lib/emptyResult.ts`).
   */
  test("48: a 0-row View result names the resource it reads — in the console, where the rows are (RV-R31-12)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await openViewsDrawer(page);
    await page.getByTestId("sqlquery-add").click();
    await page.getByTestId("sqlquery-add-view").click();
    await expect(page.getByTestId("compose-status")).toHaveAttribute("data-status", "ok", { timeout: STEP_TIMEOUT });

    // Point the View at a resource this dataset does not hold: a real run, honestly zero rows.
    await setActiveEditorText(
      page,
      JSON.stringify({ resource: "Specimen", name: "specimen_ids", select: [{ column: [{ name: "id", path: "id", type: "string" }] }] }, null, 2),
    );
    await expect(page.getByTestId("empty-hint")).toHaveCount(1, { timeout: STEP_TIMEOUT });
    await expect(page.getByTestId("compose-status")).toHaveAttribute("data-status", "ok");
    // The dataset holds no Specimen, and the line says exactly that — ONE short sentence in the owner's
    // vocabulary (batch 8, 2026-12-05), with no type name, no count and no parentheses.
    await expect(page.getByTestId("empty-result-reason")).toHaveText("No Specimen records in this dataset.");
  });

  /**
   * RV-R31-04 (was RV-T4C-07): the drawer's Views and Queries are a single-select
   * listbox with ONE tab stop. The roving tabindex was implemented and unasserted —
   * a regression that made every option tabbable would have passed the whole suite.
   */
  test("49: the Views and Queries are one tab stop, and the arrow keys move the focus without adding another (RV-R31-04)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");
    const list = page.getByRole("listbox", { name: "Views and Queries" });
    const options = list.getByRole("option");
    await expect(options).toHaveCount(3);
    const stops = list.locator('[role="option"][tabindex="0"]');
    const notStops = list.locator('[role="option"][tabindex="-1"]');
    // Exactly one tab stop, and it is the OPEN node.
    await expect(stops).toHaveCount(1);
    await expect(notStops).toHaveCount(2);
    await expect(stops).toHaveAccessibleName(`Query ${ENTRY}`);

    // Walking the list moves the FOCUS only; the tab stop stays the open node.
    const reports = list.getByRole("option", { name: "View reports" });
    const patients = list.getByRole("option", { name: "View patients" });
    const entry = list.getByRole("option", { name: `Query ${ENTRY}` });
    await reports.focus();
    await page.keyboard.press("End");
    await expect(entry).toBeFocused();
    await page.keyboard.press("Home");
    await expect(reports).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(patients).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(reports).toBeFocused();
    await expect(stops).toHaveCount(1);
    await expect(notStops).toHaveCount(2);
    // Escape puts focus back on the list's own tab stop.
    await page.keyboard.press("Escape");
    await expect(entry).toBeFocused();
    // Opening another node moves the single tab stop with the selection (never two).
    await patients.focus();
    await page.keyboard.press("Enter");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients", { timeout: STEP_TIMEOUT });
    await expect(stops).toHaveCount(1);
    await expect(stops).toHaveAccessibleName("View patients");
    await expect(notStops).toHaveCount(2);
  });

  /**
   * RV-R31-02 / RV-R31-06 (0.0.28): the v8 → v9 fold keeps what it cannot merge.
   *
   * An older workspace can hold two saved documents that share a label (a label is
   * the table name a Query reads). The fold keeps the first and, before this fix,
   * DELETED the second — disclosed in one dismissible notice and gone after the
   * first autosave. Now the second is kept aside verbatim, listed in the notice
   * (and announced once in the status bar), and still there after a reload.
   */
  test("50: a document the fold cannot merge is kept aside, named once wherever I am, and still there after a reload (RV-R31-02, RV-R31-06)", async ({ page }) => {
    test.setTimeout(600_000);
    const viewNode = (label: string) => ({
      kind: "view",
      label,
      resource: `https://example.org/ViewDefinition/${label}`,
      source: "dataset",
      viewDefinition: { resource: "Patient", select: [{ column: [{ name: "id", path: "id", type: "string" }] }] },
    });
    const record = {
      schemaVersion: 8,
      libraries: [
        {
          id: "lib_0",
          name: "CleanroomDemo",
          text: 'library CleanroomDemo version \'1.0.0\'\nusing FHIR version \'4.0.1\'\ncontext Patient\n\ndefine "Initial Population":\n  exists([Patient])\n',
        },
      ],
      dataset: null,
      cases: null,
      prefs: {},
      measures: [],
      activeMeasureId: null,
      expectedReports: {},
      viewDefs: [
        { id: "vd_a", name: "A", kind: "sqlquery", resource: { compose: 3, name: "A", nodes: [viewNode("reports")] } },
        { id: "vd_b", name: "B", kind: "sqlquery", resource: { compose: 3, name: "B", nodes: [viewNode("reports"), viewNode("other")] } },
      ],
      paramValues: {},
      runHistory: [],
      activeTabPref: "cql",
      terminology: { valuesets: [] },
      viewConfig: null,
      postReset: true,
      savedAt: Date.now(),
    };
    // 1. Establish the origin, then seed a v8 workspace (the shape 0.0.27 wrote).
    await page.goto("/", { waitUntil: "domcontentloaded", timeout: 60_000 });
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await page.evaluate(async (seed: unknown) => {
      const db: IDBDatabase = await new Promise((resolve, reject) => {
        const req = indexedDB.open("cql-cleanroom", 1);
        req.onupgradeneeded = () => {
          if (!req.result.objectStoreNames.contains("workspace")) req.result.createObjectStore("workspace");
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction("workspace", "readwrite");
        tx.objectStore("workspace").put(seed, "current");
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
      db.close();
    }, record);

    // 2. The upgrade: one canvas, the second document kept aside (not deleted).
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await openViewsDrawer(page);
    const noticeEl = page.getByTestId("compose-views-notice");
    await expect(noticeEl).toBeVisible({ timeout: 60_000 });
    await expect(noticeEl).toContainText('"B"');
    await expect(noticeEl).toContainText("kept aside");
    // RV-R31-06: the disclosure reaches a user who never opens the drawer.
    await expect(page.getByTestId("status-note")).toContainText("kept aside", { timeout: 30_000 });

    // What was set aside is RETRIEVABLE: its own JSON, verbatim, under one control.
    const retired = page.getByTestId("compose-retired");
    await expect(retired).toBeVisible();
    await page.getByTestId("compose-retired-summary").click();
    const keptJson = page.getByTestId("compose-retired-json-B");
    await expect(keptJson).toBeVisible();
    // The content the canvas did not keep: the View that collided and the one that only B had.
    await expect(keptJson).toContainText('"other"');
    await expect(page.getByTestId("compose-retired-copy-B")).toBeVisible();

    // Dismissing the one-time notice does not remove the documents: they stay for the user.
    await page.getByTestId("compose-views-notice-dismiss").click();
    await expect(page.getByTestId("compose-views-notice")).toHaveCount(0);
    await expect(page.getByTestId("compose-retired-summary")).toBeVisible();

    // 3. A reload does not lose it: the kept-aside document rides the workspace record.
    await page.waitForTimeout(2_500);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await openViewsDrawer(page);
    await expect(page.getByTestId("compose-views-notice")).toHaveCount(0);
    await expect(page.getByTestId("compose-retired-summary")).toBeVisible({ timeout: 60_000 });
    await page.getByTestId("compose-retired-summary").click();
    await expect(page.getByTestId("compose-retired-json-B")).toContainText('"other"');
  });

  /**
   * R31 as the owner re-cut it (2026-12-04): "why would we add resources via the + button? we just
   * need them listed under the reads/depends on dropdowns, right?"
   *
   * So the resource types live in the View's OWN read control: one choice per resource type the
   * loaded data holds (with its count) plus ONE MeasureReport choice (owner batch 2). Choosing one
   * makes the View read it — `source` says WHICH TABLE, the ViewDefinition's `resource` says WHICH
   * TYPE. A Query's "Depends on" keeps listing Views and Queries only: a resource type is not a
   * dependency. And the drawer itself lists Views and Queries only — the R31 Resources section is gone.
   */
  test("51: a View's Reads dropdown lists the loaded resource types with their counts, and choosing one makes the View read it; a Query's Depends on never shows a resource type (owner, 2026-12-04)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");

    // The drawer has no Resources section any more: the types are in the read control.
    await expect(page.getByTestId("nav-toggle-resources")).toHaveCount(0);
    await expect(page.getByTestId("nav-sec-resources")).toHaveCount(0);

    // The starter's `patients` View reads the dataset's Patients — and the control says so, with counts.
    await tab(page, "patients").click();
    const reads = page.getByTestId("sqlquery-view-source");
    await expect(reads).toBeVisible({ timeout: 30_000 });
    await expect(reads).toHaveValue("dataset:Patient");
    // Every resource type the loaded demo data holds, with its count, then the CQL's MeasureReports.
    const options = await reads.locator("option").allInnerTexts();
    expect(options).toContain("Patient · 3 resources");
    // ONE MeasureReport choice (owner batch 2), and its label says which source it will use.
    expect(options.filter((o) => o.startsWith("MeasureReport"))).toEqual([
      "MeasureReport · 3 reports (from the CQL evaluation)",
    ]);

    // Choosing the CQL's output makes the View read the MeasureReports (the other choice).
    await reads.selectOption("measureReport");
    expect(await tab(page, "patients").getAttribute("data-source")).toBe("measureReports");
    await expect
      .poll(async () => JSON.parse(await activeEditorText(page)).resource as string, { timeout: STEP_TIMEOUT })
      .toBe("MeasureReport");
    await expect(reads).toHaveValue("measureReport");

    // And a resource type puts it back on the dataset, reading THAT type.
    await reads.selectOption("dataset:Patient");
    expect(await tab(page, "patients").getAttribute("data-source")).toBe("dataset");
    await expect
      .poll(async () => JSON.parse(await activeEditorText(page)).resource as string, { timeout: STEP_TIMEOUT })
      .toBe("Patient");

    // The starter's Query: its dependencies are Views and Queries, never a resource type.
    await entryTab(page).click();
    await expect(page.getByTestId("compose-depends")).toBeVisible({ timeout: 30_000 });
    await page.getByTestId("compose-depends").click();
    const depOptions = page.getByTestId("compose-depends-menu").locator('[role="option"]');
    await expect(depOptions.first()).toBeVisible();
    const deps = await depOptions.evaluateAll((els) =>
      els.map((e) => ({ label: (e.getAttribute("data-testid") ?? "").replace("compose-depends-on-", ""), kind: e.getAttribute("data-kind") })),
    );
    expect(deps).toEqual([
      { label: "reports", kind: "view" },
      { label: "patients", kind: "view" },
    ]);
    // A resource type is not a dependency: "Patient" (a type the data holds, and one this
    // dropdown's View reads) is not in the list.
    expect(deps.map((d) => d.label)).not.toContain("Patient");
    await page.keyboard.press("Escape");
  });

  /**
   * Owner batch 2, fix 1 (2026-12-04): "It currently lists both a dataset resource type MeasureReport
   * and MeasureReports (CQL output). That is one concept to the user."
   *
   * One `MeasureReport` choice: the CQL evaluation's reports when they exist, the dataset's own
   * MeasureReport resources only when the CQL output is absent — and the option says which.
   */
  test("52: the Reads control offers MeasureReport exactly once, and choosing it on the cms125 example shows the evaluated reports' rows (owner batch 2, 2026-12-04)", async ({ page }) => {
    test.setTimeout(600_000);
    // The featured example, evaluated: its View reads the CQL output, so the session holds reports.
    await bootTextReady(page);
    await expect(page.locator("[data-testid=results-table]")).toBeVisible({ timeout: 300_000 });
    await expect.poll(async () => reportsCount(page), { timeout: 120_000 }).toBe(66);
    await openViewsDrawer(page);
    await tab(page, "MeasureReportPopulations").click();
    const reads = page.getByTestId("sqlquery-view-source");
    await expect(reads).toBeVisible({ timeout: 30_000 });

    // The list holds ONE MeasureReport row, and it names the source it will read.
    const options = await reads.locator("option").allInnerTexts();
    expect(options.filter((o) => o.startsWith("MeasureReport"))).toEqual([
      "MeasureReport · 66 reports (from the CQL evaluation)",
    ]);
    // The dataset has no MeasureReport resources of its own here, so no second row exists either.
    await expect(page.getByTestId("sqlquery-view-source-MeasureReport")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-view-source-measure-report")).toHaveCount(1);

    // Read the dataset instead, then come back: choosing MeasureReport makes the View read the CQL
    // output, and the rows are the evaluated reports' — patient_id = Patient/<id>. (This example's
    // canvas holds ONE View, so the change itself is what runs it — there is no second row to step to.)
    const before = Number(await runSeq(page)) || 0;
    await reads.selectOption("dataset:Patient");
    await expect.poll(async () => JSON.parse(await activeEditorText(page)).resource as string, { timeout: STEP_TIMEOUT }).toBe("Patient");
    await expect(reads).toHaveValue("dataset:Patient");
    await expect.poll(async () => Number(await runSeq(page)), { timeout: STEP_TIMEOUT }).toBeGreaterThan(before);
    await expect(runLine(page)).toHaveAttribute("data-status", /^(ok|failed)$/, { timeout: STEP_TIMEOUT });
    await reads.selectOption("measureReport");
    await expect(reads).toHaveValue("measureReport");
    await expect.poll(async () => JSON.parse(await activeEditorText(page)).resource as string, { timeout: STEP_TIMEOUT }).toBe("MeasureReport");
    await expect(tab(page, "MeasureReportPopulations")).toHaveAttribute("data-source", "measureReports");
    // The rows are the evaluated reports' — a row count alone is not evidence (a View over the
    // dataset also yields 66 rows here, with NULL columns), so the patient id is the assertion.
    // Poll the CONTENT: a View over the dataset also yields 66 rows here (NULL columns), so the
    // patient id — not the count — is what proves the rows came from the CQL's reports.
    await expect
      .poll(
        async () => {
          const ids = await page.getByTestId("output-table").locator("tbody tr td:first-child").allInnerTexts();
          const range = await page.getByTestId("output-table-range").textContent();
          return ids.length > 0 && ids.every((id) => /^Patient\//.test(id)) && /of 66$/.test((range ?? "").trim());
        },
        { timeout: STEP_TIMEOUT },
      )
      .toBe(true);
    await expect(runLine(page)).toHaveAttribute("data-status", "ok", { timeout: STEP_TIMEOUT });
  });

  /**
   * Owner batch 2, fix 2 (2026-12-04): "for the + button, this should be to add views/queries. there
   * should be a carat button like the other sections for importing."
   */
  test("53: '+' adds Views and Queries only, and the caret beside it imports — each with its own menu, keyboard and one tab stop (owner batch 2, 2026-12-04)", async ({ page }) => {
    test.setTimeout(600_000);
    await evaluatedWorkspace(page);
    await addComposition(page);
    await expect.poll(async () => status(page, "execute"), { timeout: STEP_TIMEOUT }).toBe("ok");
    const add = page.getByTestId("sqlquery-add");
    const caret = page.getByTestId("sqlquery-import");
    await expect(add).toBeVisible();
    // Both controls sit on ONE line in the drawer's toolbar, and the caret looks like the other
    // sections' import carets (24×24, the same border, the same ▾).
    const boxes = await Promise.all([add.boundingBox(), caret.boundingBox()]);
    expect(Math.abs((boxes[0] as { y: number }).y - (boxes[1] as { y: number }).y)).toBeLessThan(2);
    await expect(caret).toHaveText("▾");
    const measured = await caret.evaluate((el) => {
      const s = getComputedStyle(el);
      return { w: s.width, h: s.height, border: s.borderTopColor };
    });
    expect(measured).toMatchObject({ w: "24px", h: "24px", border: "rgb(35, 42, 53)" });
    // One tab stop each: both are real, enabled buttons; the "+" keeps its accessible name.
    await expect(add).toHaveAttribute("aria-label", "Add a View or a Query");
    await expect(caret).toHaveAttribute("aria-label", "Import a View, or add a Query from a Library");

    // "+" opens EXACTLY two items — View… and Query… (no import, no Library).
    await add.click();
    const addMenu = page.getByTestId("sqlquery-add-menu");
    await expect(addMenu).toBeVisible();
    await expect(addMenu.getByRole("menuitem")).toHaveCount(2);
    // The two items, by accessible name (the hint is a second line of the same item).
    await expect(addMenu.getByRole("menuitem", { name: /^View…/ })).toHaveCount(1);
    await expect(addMenu.getByRole("menuitem", { name: /^Query…/ })).toHaveCount(1);
    await expect(page.getByTestId("sqlquery-add-query-library")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-add-view-import")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(addMenu).toHaveCount(0);

    // The caret opens the imports.
    await caret.click();
    const importMenu = page.getByTestId("sqlquery-import-menu");
    await expect(importMenu).toBeVisible();
    await expect(importMenu.getByRole("menuitem")).toHaveCount(2);
    await expect(importMenu.getByRole("menuitem", { name: /^Import View \.json…/ })).toHaveCount(1);
    await expect(importMenu.getByRole("menuitem", { name: /^Add Query from Library…/ })).toHaveCount(1);
    // The menu is a portal beside its own anchor (the caret), not inside the drawer's clip.
    const cb = (await caret.boundingBox())!;
    const mb = (await importMenu.boundingBox())!;
    expect(mb.y).toBeGreaterThanOrEqual(cb.y + cb.height - 1);
    await page.keyboard.press("Escape");
    await expect(importMenu).toHaveCount(0);
    await expect(caret).toBeFocused();

    // Keyboard, both paths: Enter opens, focus lands on the first item, arrows cycle, Esc returns.
    await add.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("sqlquery-add-view")).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByTestId("sqlquery-add-query")).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByTestId("sqlquery-add-view")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(add).toBeFocused();
    await caret.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("sqlquery-add-view-import")).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByTestId("sqlquery-add-query-library")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(caret).toBeFocused();
    // Enter on an item does what it says: "Add Query from Library…" adds a Query on its JSON view.
    await caret.focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("sqlquery-import-menu")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-tab-query-query1")).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("compose-mode-json")).toHaveAttribute("aria-pressed", "true");
  });

  /**
   * Owner batch 2, fix 3 (2026-12-04): "the results area briefly flashes an error, then some rows,
   * then the final rows."
   *
   * Two root causes, both fixed at the source: a View over the CQL's MeasureReports was scheduled
   * (and queued BEHIND the evaluation) before the evaluation could publish them — the false
   * `measure_reports_missing`; and an example load kept the previous inputs' reports and the
   * previous run's rows, so the table showed them and then re-ran. This journey watches every DOM
   * mutation of the load: no error text at any point, and exactly ONE settled run.
   */
  test("54: loading the cms125 example shows no error and exactly one settled run — the rows never appear twice (owner batch 2, 2026-12-04)", async ({ page }) => {
    test.setTimeout(600_000);
    // Record EVERY state the results area takes during the load, from before the app boots.
    await page.addInitScript(() => {
      const w = window as unknown as { __loadFlash: { alerts: string[]; notices: string[]; seqs: string[]; rowCounts: number[] } };
      w.__loadFlash = { alerts: [], notices: [], seqs: [], rowCounts: [] };
      const once = (list: string[], value: string) => {
        if (value && !list.includes(value)) list.push(value);
      };
      const record = () => {
        const flash = w.__loadFlash;
        for (const el of document.querySelectorAll('[role="alert"]')) {
          once(flash.alerts, (el.textContent ?? "").replace(/\s+/g, " ").trim());
        }
        for (const el of document.querySelectorAll('[data-testid="compose-notice"]')) {
          once(flash.notices, (el.textContent ?? "").replace(/\s+/g, " ").trim());
        }
        const status = document.querySelector('[data-testid="compose-status"]');
        once(flash.seqs, status?.getAttribute("data-run-seq") ?? "");
        // The result's SIZE is the pager's total (owner batch 5, 2026-12-05: the table shows ONE page,
        // `1–10 of 66`); reading `tbody tr` would measure the page, not the answer.
        const range = document.querySelector('[data-testid="output-table-range"]')?.textContent ?? "";
        const rows = Number(/of ([\d,]+)\s*$/.exec(range.trim())?.[1]?.replace(/,/g, "") ?? 0);
        if (flash.rowCounts.at(-1) !== rows) flash.rowCounts.push(rows);
      };
      const start = () => {
        record();
        new MutationObserver(record).observe(document.documentElement, { childList: true, subtree: true, characterData: true });
      };
      if (document.documentElement) start();
      else document.addEventListener("DOMContentLoaded", start, { once: true });
    });
    await page.goto("/?example=cms125-workspace");
    await page.waitForSelector(".version-badge", { timeout: 240_000 });
    await page.waitForFunction(() => (document.querySelector(".status-note")?.textContent ?? "").includes("loaded example"), undefined, { timeout: 60_000 });
    // The CQL heartbeat runs the library (text view), the View opens alongside it, and the View's
    // first run must wait for those reports instead of reporting them missing.
    await page.click('[data-testid="cell-view-toggle"]');
    await openViewsDrawer(page);
    await tab(page, "MeasureReportPopulations").click();
    await expectResultRows(page, 66);
    await page.waitForTimeout(3_000);

    const flash = await page.evaluate(() => (window as unknown as { __loadFlash: { alerts: string[]; notices: string[]; seqs: string[]; rowCounts: number[] } }).__loadFlash);
    // No error text at any point in the load window — not in the composer's notice block, and not
    // in any live region.
    expect(flash.notices).toEqual([]);
    expect(flash.alerts.filter((t) => /error|failed|could not|not available|missing/i.test(t))).toEqual([]);
    // ONE run: the View ran exactly once (seq 1) and never ran again over a different row count.
    expect(flash.seqs.filter((s) => s && s !== "0")).toEqual(["1"]);
    expect(flash.rowCounts[flash.rowCounts.length - 1]).toBe(66);
    expect(flash.rowCounts.filter((n) => n === 66)).toHaveLength(1);
  });
});

/* ---------- Owner batch 3 (2026-12-04): "+" adds ONE node; the tab names the node; one settled result ---------- */

/**
 * 55. Owner batch 3, defect 3 — "why does adding a query automatically add reports and patients views?".
 *
 * Adding a Query used to seed the whole starter composition (a `reports` View, a `patients` View and
 * the Query over them) as a side effect of the first "+ → Query…", so one click grew the canvas by
 * three nodes. Now a manual add adds EXACTLY the one node it says, and a load still brings whatever
 * that load ships (the promise "the starter appears as before" stays — the example's own View).
 */
test("55: '+' adds exactly one node — no reports, no patients — and a load still brings its own Views (owner batch 3, 2026-12-04)", async ({ page }) => {
  test.setTimeout(600_000);
  await bootDemoReady(page, "/");
  await openViewsDrawer(page);
  const nodes = page.locator('[data-testid="compose-node-row"]');
  // The demo workspace ships its own `reports` View over the CQL output. That one is the LOAD's.
  await expect(nodes).toHaveCount(1);
  const before = await nodes.count();

  // + → View… : one more node, and it is the View that was asked for.
  await page.getByTestId("sqlquery-add").click();
  await page.getByTestId("sqlquery-add-view").click();
  await expect(nodes).toHaveCount(before + 1);
  await expect(page.getByTestId("sqlquery-tab-view-view1")).toHaveAttribute("aria-selected", "true");
  // R28's promise for a new View is unchanged: it is seeded from the measure and reads the CQL
  // output (one View, the derived ViewDefinition — not a second, empty one beside it).
  await expect(page.getByTestId("sqlquery-view-source")).toHaveValue("measureReport");

  // + → Query… : one more node, and only that.
  await page.getByTestId("sqlquery-add").click();
  await page.getByTestId("sqlquery-add-query").click();
  await expect(nodes).toHaveCount(before + 2);
  await expect(page.getByTestId("sqlquery-tab-query-query1")).toHaveAttribute("aria-selected", "true");
  // The seeded pair the owner asked about is GONE: no `patients` View, and the only `reports` is the
  // workspace's own (it was there before the click and was not added by it).
  await expect(page.getByTestId("sqlquery-tab-view-patients")).toHaveCount(0);
  await expect(page.getByTestId("sqlquery-tab-view-reports")).toHaveCount(1);
  // A Query over nothing yet: it runs, on its own, with no dependencies — SELECT 1 AS one.
  await expect(page.getByTestId("compose-dep-badges")).toHaveText(/nothing yet/);
  await expect.poll(async () => line(page).textContent(), { timeout: STEP_TIMEOUT }).toMatch(/^Query query1 · 1 row · ran [\d.]+ s$/);
  expect(await activeEditorText(page)).toContain("SELECT 1 AS one");

  // Loading an example still brings what the example ships (as before): its own View, and nothing
  // seeded on top of it.
  await page.click('[data-testid="file-menu"]');
  await page.hover('[data-testid="file-recent"]');
  await page.click('[data-testid="example-workspace-cms125-workspace"]');
  await expect(page.getByTestId("sqlquery-tab-view-MeasureReportPopulations")).toBeVisible({ timeout: 120_000 });
  await expect(nodes).toHaveCount(1);
});

/**
 * 56. Owner batch 3, defect 2 — "why does the tab name not match the view name?".
 *
 * The main area's tab showed the stored canvas name ("Views and Queries" / a saved document name)
 * while the main area showed one node of it. The tab is the ACTIVE node's label, exactly, and follows
 * a rename (from the drawer, where renaming happens) and a node switch.
 */
test("56: the main area's tab is named after the node it shows, and follows a rename and a node switch (owner batch 3, 2026-12-04)", async ({ page }) => {
  await evaluatedWorkspace(page);
  await addComposition(page);
  expect(await firstRun(page)).toBe("ok");
  const canvasTab = page.locator('[data-testid^="editor-tab-view-"]');
  const tabName = canvasTab.locator(".editor-tab-label");
  const tabButton = canvasTab.locator(".editor-tab-btn");

  // Opened on the composition's entry Query: the tab says so, not "Views and Queries".
  await expect(tabName).toHaveText(ENTRY);
  await expect(tabButton).toHaveAttribute("aria-label", `Query ${ENTRY}`);

  // I pick a View in the drawer: the tab follows the node the main area shows.
  expect(await nextRun(page, () => tab(page, "patients").click(), "patients")).toBe("ok");
  await expect(tabName).toHaveText("patients");
  await expect(tabButton).toHaveAttribute("aria-label", "View patients");

  // I rename it in the rail (the drawer): the tab follows immediately, with no reload.
  await renameView(page, "patients", "people");
  await expect(tabName).toHaveText("people");
  await expect(tabButton).toHaveAttribute("aria-label", "View people");

  // And switching nodes again follows again — both directions.
  await tab(page, "reports").click();
  await expect(tabName).toHaveText("reports");
  await entryTab(page).click();
  await expect(tabName).toHaveText(ENTRY);
});

/**
 * 57. Owner batch 3, defect 1 — "why does it flash the measure results still?".
 *
 * Measured before the fix (a load with a View already open): the CQL evaluation's rows painted at
 * 25803 ms (a 10-row measure table), and the View's 62 rows replaced them at 27949 ms — two visible
 * states. The console now shows the node for the whole wait (queued, waiting for the reports, in
 * flight), so one load settles ONE result. A MutatationObserver records every state of the console's
 * Results area through the load, with timestamps, so the assertion can NAME what was seen.
 */
test("57: a load settles ONE result — the console never shows the measure's rows first, then the View's (owner batch 3, 2026-12-04)", async ({ page }) => {
  test.setTimeout(600_000);
  await page.addInitScript(() => {
    const w = window as unknown as {
      __loadStates?: Array<{ at: number; evalRows: number | null; nodeRows: number | null; line: string | null; note: string | null }>;
      __loadMark?: number;
    };
    w.__loadStates = [];
    const t0 = performance.now();
    const state = () => {
      const panel = document.querySelector('[data-testid="console-panel-results"]');
      const evalTable = panel?.querySelector('[data-testid="results-table"]') ?? null;
      const nodeTable = document.querySelector('[data-testid="console-node-results"] [data-testid="output-table"]') ?? null;
      // A node's result PAGES (owner batch 5, 2026-12-05): its SIZE is the pager's total (`1–10 of 62`),
      // never the page's row count. The CQL results table has no such pager here, so it falls back.
      const rows = (el: Element | null) => {
        if (!el) return null;
        const range = el.querySelector('[data-testid="output-table-range"]')?.textContent ?? "";
        const total = /of ([\d,]+)\s*$/.exec(range.trim())?.[1];
        return total ? Number(total.replace(/,/g, "")) : el.querySelectorAll("tbody tr").length;
      };
      const record = {
        at: Math.round(performance.now() - t0),
        evalRows: rows(evalTable),
        nodeRows: rows(nodeTable),
        line: document.querySelector('[data-testid="compose-status-line"]')?.textContent ?? null,
        note: document.querySelector(".status-note")?.textContent ?? null,
      };
      const last = w.__loadStates![w.__loadStates!.length - 1];
      if (last && last.evalRows === record.evalRows && last.nodeRows === record.nodeRows && last.line === record.line && last.note === record.note) return;
      w.__loadStates!.push(record);
    };
    const start = () => {
      state();
      new MutationObserver(state).observe(document.documentElement, { childList: true, subtree: true, characterData: true, attributes: true });
      setInterval(state, 25);
    };
    if (document.documentElement) start();
    else document.addEventListener("DOMContentLoaded", start, { once: true });
  });
  await page.goto("/?example=cms125-workspace");
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await page.waitForFunction(() => (document.querySelector(".status-note")?.textContent ?? "").includes("loaded example"), undefined, { timeout: 90_000 });
  await openViewsDrawer(page);
  await tab(page, "MeasureReportPopulations").click();
  await expectResultRows(page, 66);
  await page.waitForTimeout(1_000);
  // Everything from HERE on is the load under test: a second example, with the View open.
  await page.evaluate(() => {
    (window as unknown as { __loadMark: number }).__loadMark = Math.round(performance.now());
  });
  await page.click('[data-testid="file-menu"]');
  await page.hover('[data-testid="file-recent"]');
  await page.click('[data-testid="example-workspace-cms69-workspace"]');
  await expectResultRows(page, 62);
  await page.waitForTimeout(3_000);

  type LoadState = { at: number; evalRows: number | null; nodeRows: number | null; line: string | null; note: string | null };
  const { states, mark } = await page.evaluate(() => {
    const w = window as unknown as { __loadStates: Array<{ at: number }>; __loadMark: number };
    return { states: w.__loadStates, mark: w.__loadMark };
  }) as unknown as { states: LoadState[]; mark: number };
  const timeline = states
    .map((s) => `${s.at}ms eval=${s.evalRows ?? "-"} node=${s.nodeRows ?? "-"} ${s.line ? `"${s.line}"` : ""}`)
    .join("\n");
  // 1) The measure table is never on screen while this composition is open — not before the load,
  //    not during it (the flash the owner reported).
  const evalStates = states.filter((s) => s.evalRows !== null);
  expect(evalStates, `the console rendered the evaluation's table:\n${timeline}`).toEqual([]);
  // 2) After the load begins, exactly ONE settled populated result — the new measure's rows.
  const settled = states.filter((s) => s.at >= mark && s.nodeRows !== null && s.nodeRows > 0);
  const settlements = states.filter((s, i) => s.at >= mark && s.nodeRows !== null && s.nodeRows > 0 && (states[i - 1]?.nodeRows ?? 0) === 0);
  expect(settled.map((s) => s.nodeRows), `the console's populated states after the load:\n${timeline}`).toContain(62);
  expect(settlements.length, `more than one settled result after the load (${settlements.map((s) => `${s.at}ms:${s.nodeRows}`).join(", ")}):\n${timeline}`).toBe(1);
  // 3) And the node owns the console, named by its own status line.
  expect(settled[settled.length - 1].line, `the settled status line:\n${timeline}`).toMatch(/^View MeasureReportPopulations · 62 rows · ran [\d.]+ s$/);
});

/* ---------------------------------------------------------------- paging (owner batch 5, 2026-12-05) -- */

/**
 * Owner, 2026-12-05: "can you make the view/query results pagable like the other section results?"
 *
 * A node's result used to show every row it returned (up to the composer's 5,000-row cap) in one table,
 * while the CQL evaluation and the measure tables paged at `RESULT_PAGE_SIZE`. It pages now: the SAME
 * control, the same page size (one const, `web/shared/compose/paging.ts`), prev/next AND first/last,
 * the keyboard, and a pager line that names the whole result (`1–10 of 1,461` · `page 1 of 147`).
 *
 * The rows are the QUERY's own (`SELECT … FROM range(1461)`), so these journeys need no dataset, no
 * concept map and no network: what is under test is the pager, not the mapping.
 */
test.describe("SQLQuery composition — a node's results page like every other table", () => {
  const LARGE = "many_rows";
  /** A Query of exactly `n` rows, added through the pane's document hook (no dependency to build). */
  /**
   * Open one of the added Queries and WAIT for its own settled run (the status element names the node,
   * says no run is pending, and carries the settled status) — a run that was in flight when the click
   * landed is never mistaken for this node's answer.
   */
  async function openQuery(page: Page, label: string): Promise<void> {
    await page.getByTestId(`sqlquery-tab-query-${label}`).click();
    await expect
      .poll(
        async () => {
          const el = page.getByTestId("compose-status");
          return [await el.getAttribute("data-target"), await el.getAttribute("data-pending"), await el.getAttribute("data-status")].join("|");
        },
        { timeout: STEP_TIMEOUT },
      )
      .toBe(`${label}|false|ok`);
  }

  async function addRowQuery(page: Page, label: string, n: number): Promise<void> {
    await page.evaluate(
      ({ label, n }) => {
        const w = window as unknown as { __crComposeDocument?: () => string; __crComposeSetDocument?: (next: string) => void };
        if (!w.__crComposeDocument || !w.__crComposeSetDocument) throw new Error("the pane has not published its document hooks");
        type Node = { kind: string; label: string };
        const doc = JSON.parse(w.__crComposeDocument()) as { nodes: Node[] };
        if (!doc.nodes.some((node) => node.label === label)) {
          doc.nodes.push({
            kind: "query",
            label,
            resource: `https://example.org/SQLQuery/${label}`,
            sql: `SELECT i AS n, 'row ' || i AS label FROM range(1, ${n + 1}) AS t(i)`,
            dependsOn: [],
          } as Node);
        }
        w.__crComposeSetDocument(`${JSON.stringify(doc, null, 2)}\n`);
      },
      { label, n },
    );
    await expect(page.getByTestId(`sqlquery-tab-query-${label}`)).toBeVisible({ timeout: 15_000 });
    await openQuery(page, label);
  }

  test("58: a 1,461-row result pages — page 1 → next → last, with the pager naming the whole result", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await addRowQuery(page, LARGE, 1461);

    // Page 1: ten rows, and the pager names all 1,461 (the row COUNT is never the page's).
    await expect(tableRows(page)).toHaveCount(RESULTS_PER_PAGE, { timeout: STEP_TIMEOUT });
    await expect(resultRange(page)).toHaveText("1–10 of 1,461");
    await expect(page.getByTestId("output-table-page")).toHaveText("page 1 of 147");
    await expect(page.getByTestId("output-table-prev")).toBeDisabled();
    await expect(page.getByTestId("output-table-first")).toBeDisabled();
    await expect(page.getByTestId("output-table-next")).toBeEnabled();

    // NEXT: the second page's rows, in order.
    await page.getByTestId("output-table-next").click();
    await expect(resultRange(page)).toHaveText("11–20 of 1,461");
    await expect(page.getByTestId("output-table-page")).toHaveText("page 2 of 147");
    await expect(page.getByTestId("output-table").locator("tbody tr td:first-child").first()).toHaveText("11");
    await expect(page.getByTestId("output-table-prev")).toBeEnabled();

    // LAST: the partial final page, and next/last are disabled there.
    await page.getByTestId("output-table-last").click();
    // 147 pages: the last one holds the single remaining row (146 pages of ten, then row 1,461).
    await expect(resultRange(page)).toHaveText("1,461–1,461 of 1,461");
    await expect(page.getByTestId("output-table-page")).toHaveText("page 147 of 147");
    await expect(tableRows(page)).toHaveCount(1, { timeout: STEP_TIMEOUT });
    await expect(page.getByTestId("output-table-next")).toBeDisabled();
    await expect(page.getByTestId("output-table-last")).toBeDisabled();

    // …and back to the first page.
    await page.getByTestId("output-table-first").click();
    await expect(resultRange(page)).toHaveText("1–10 of 1,461");
    await expect(page.getByTestId("output-table-first")).toBeDisabled();
  });

  test("59: the pager is keyboard operable — End, Home and the arrows move the page from the pager itself", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await addRowQuery(page, LARGE, 1461);

    await page.getByTestId("output-table-next").focus();
    await page.keyboard.press("End");
    await expect(resultRange(page)).toHaveText("1,461–1,461 of 1,461");
    await page.keyboard.press("Home");
    await expect(resultRange(page)).toHaveText("1–10 of 1,461");
    await page.keyboard.press("ArrowRight");
    await expect(resultRange(page)).toHaveText("11–20 of 1,461");
    await page.keyboard.press("ArrowLeft");
    await expect(resultRange(page)).toHaveText("1–10 of 1,461");
    // The buttons are ordinary buttons: focus + Enter/Space page too.
    await page.getByTestId("output-table-next").focus();
    await page.keyboard.press("Enter");
    await expect(resultRange(page)).toHaveText("11–20 of 1,461");
    await page.keyboard.press("Space");
    await expect(resultRange(page)).toHaveText("21–30 of 1,461");
  });

  test("60: a small result is ONE page, and the pager says so with every control disabled", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await addRowQuery(page, "few_rows", 8);

    await expect(tableRows(page)).toHaveCount(8, { timeout: STEP_TIMEOUT });
    await expect(resultRange(page)).toHaveText("1–8 of 8");
    await expect(page.getByTestId("output-table-page")).toHaveText("page 1 of 1");
    for (const control of ["first", "prev", "next", "last"]) {
      await expect(page.getByTestId(`output-table-${control}`)).toBeDisabled();
    }
    // The SIZE is the result's, not the page's — stated in the footer's statistics (owner batch 6,
    // 2026-12-05: the row count rides the pager row, it is not a second line above the table).
    await expect(page.getByTestId("compose-status-line")).toHaveText(/^Query few_rows · 8 rows · ran \d+\.\d s$/);
    await expect(page.locator(".compose-row-count")).toHaveCount(0);
    // A new run starts at page 1: page through the big result, switch back to the small one.
    await addRowQuery(page, LARGE, 1461);
    await page.getByTestId("output-table-last").click();
    await expect(resultRange(page)).toHaveText("1,461–1,461 of 1,461");
    await openQuery(page, "few_rows");
    await expect(resultRange(page)).toHaveText("1–8 of 8");
  });

  /**
   * Owner batch 6, 2026-12-05: "can we put the number of rows and run stats (e.g. `Query person · 66
   * rows · ran 2.3 s`) in the table footer along with the pager like the results for the other
   * sections?" The other sections state a result's size in their pager row (the console's CQL and
   * measure tables: `‹ prev · 1–10 of 66 · next ›` with the stats right-aligned on the same line). A
   * View or Query's results are the same row, so both things are in ONE footer container — and the
   * statistics name the run whose rows are on screen, which is the run the pager pages.
   */
  test("61: the pager and the run's statistics share ONE footer row — for a Query and for a View", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await expect(runLine(page)).toHaveAttribute("data-target", ENTRY, { timeout: STEP_TIMEOUT });
    await expect(tableRows(page).first()).toBeVisible({ timeout: STEP_TIMEOUT });

    const footer = page.getByTestId("output-table-footer");
    // ONE footer container under the table (inside the node's result block), carrying BOTH.
    await expect(footer).toHaveCount(1);
    await expect(page.getByTestId("output-table").getByTestId("output-table-footer")).toHaveCount(1);
    await expect(footer.getByTestId("output-table-pager")).toHaveCount(1);
    await expect(footer.getByTestId("compose-status")).toHaveCount(1);
    const reported = await resultTotal(page);
    const queryLine = `Query ${ENTRY} · ${reported} rows · ran`;
    await expect(footer.getByTestId("compose-status-line")).toContainText(queryLine);

    // They sit on ONE line: the pager on the left, the statistics to its right, vertically aligned.
    const pager = await footer.getByTestId("output-table-pager").boundingBox();
    const stats = await footer.getByTestId("compose-status").boundingBox();
    const row = await footer.boundingBox();
    expect(pager && stats && row, "the footer, its pager and its statistics are on screen").toBeTruthy();
    if (!pager || !stats || !row) return;
    expect(Math.abs(pager.y - stats.y), "pager and statistics share a row").toBeLessThan(pager.height);
    expect(stats.x, "the statistics are to the RIGHT of the pager").toBeGreaterThan(pager.x + pager.width - 1);
    expect(stats.x + stats.width, "…inside the footer").toBeLessThanOrEqual(row.x + row.width + 1);

    // Paging still works, in this footer, and the statistics keep naming the run the pages belong to
    // (a result this workspace has is only 3 rows, so the pager starts on its one page…).
    await expect(page.getByTestId("output-table-next")).toBeDisabled();
    // …so page a result that HAS more than one page, in the same footer.
    await addRowQuery(page, LARGE, 1461);
    await expect(runLine(page)).toHaveAttribute("data-target", LARGE, { timeout: STEP_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-pending", "false", { timeout: STEP_TIMEOUT });
    await expect(footer.getByTestId("compose-status-line")).toHaveText(/^Query many_rows · 1461 rows · ran \d+\.\d s$/);
    await expect(resultRange(page)).toHaveText("1–10 of 1,461");
    await page.getByTestId("output-table-next").click();
    await expect(resultRange(page)).toHaveText("11–20 of 1,461");
    // The same run's statistics — paging is a view of it, not a new run.
    await expect(footer.getByTestId("compose-status-line")).toHaveText(/^Query many_rows · 1461 rows · ran \d+\.\d s$/);

    // A VIEW says its own kind, its size and its run time, in the same one footer row.
    await tab(page, "patients").click();
    await expect(runLine(page)).toHaveAttribute("data-target", "patients", { timeout: STEP_TIMEOUT });
    await expect(footer.getByTestId("compose-status-line")).toHaveText(/^View patients · \d+ rows · ran \d+\.\d s$/);
    await expect(footer.getByTestId("output-table-pager")).toHaveCount(1);
    await expect(footer.getByTestId("output-table-range")).toContainText("of ");
  });
});

/**
 * Owner batch 9 (2026-12-05): ONE SQL viewer everywhere, no provenance header, and the SQL a run actually
 * executed by default. Written from the owner's words:
 *
 *   - "the sql renders through the shared SqlView while the CQL tab renders through the console's
 *      sql-viewer/sql-pre — different framing. Make every SQL surface use the console's viewer";
 *   - "drop the provenance header on the SQL tab (CMS125… · CQL evaluation · 2026-12-05 22:05:26). The
 *      footer already names what ran and when";
 *   - "show the EXECUTED SQL by default … keep the authored form reachable with a small toggle … if the
 *      authored and executed forms are identical, show one form and no toggle".
 */
test.describe("the SQL surface (owner batch 9)", () => {
  /** Every style that makes the viewer what it is — read off the element the statement lives in. */
  const viewerLook = (page: Page, testId: string) =>
    page.getByTestId(testId).evaluate((el) => {
      const cs = getComputedStyle(el);
      return {
        tag: el.tagName,
        className: el.className,
        fontFamily: cs.fontFamily,
        fontSize: cs.fontSize,
        padding: cs.padding,
        background: cs.backgroundColor,
        borderTop: cs.borderTopWidth + " " + cs.borderTopStyle + " " + cs.borderTopColor,
        borderRadius: cs.borderRadius,
        maxHeight: cs.maxHeight,
        overflowY: cs.overflowY,
        whiteSpace: cs.whiteSpace,
        wordBreak: cs.wordBreak,
        color: cs.color,
      };
    });

  test("63: a node's SQL and a CQL evaluation's SQL are the SAME viewer — same frame, padding, monospace, scrolling (owner batch 9)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");

    await revealSql(page);
    const nodeLook = await viewerLook(page, "sql-view");
    // The console's viewer: a frame, the code plate, its own scroll region.
    expect(nodeLook.tag).toBe("PRE");
    expect(nodeLook.className).toContain("sql-pre");
    const nodeFrame = page.getByTestId("sql-view-frame");
    await expect(nodeFrame).toHaveClass(/sql-viewer/);
    // The frame is the console's: it owns the statement (`.sql-viewer` wraps exactly one `.sql-pre`).
    await expect(nodeFrame.locator(".sql-pre")).toHaveCount(1);

    // A CQL evaluation's SQL, in the same tab of the same console.
    await page.locator("[data-testid^=editor-tab-library-]").first().click();
    await expect(page.getByTestId("cql-editor")).toBeVisible({ timeout: 60_000 });
    await page.getByTestId("editor-run").click();
    await expect(page.getByTestId("results-table")).toBeVisible({ timeout: STEP_TIMEOUT });
    await revealSql(page);
    const cqlLook = await viewerLook(page, "sql-viewer");
    expect(await page.getByTestId("sql-viewer-frame").getAttribute("class")).toContain("sql-viewer");
    await expect(page.getByTestId("sql-viewer-frame").locator(".sql-pre")).toHaveCount(1);

    // ONE viewer: every computed property that makes the framing is identical, and so is the markup.
    expect(cqlLook).toEqual(nodeLook);
    // …and the framing is the console's own: a plate with a border, monospace, 11 px, its own scrollbar.
    expect(nodeLook.fontFamily).toMatch(/monospace/i);
    expect(nodeLook.fontSize).toBe("11px");
    expect(nodeLook.padding).toBe("10px");
    expect(nodeLook.overflowY).toBe("auto");
    expect(nodeLook.maxHeight).toBe("260px");
    expect(nodeLook.borderTop).toMatch(/^1px solid /);
    expect(nodeLook.borderRadius).toBe("6px");
  });

  test("64: the SQL tab carries NO provenance header — the footer names the run, and for a CQL evaluation it names the library too (owner batch 9)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await firstRun(page)).toBe("ok");

    // A node run: the statement, and no header over it. The run's identity is the results footer's line.
    await revealSql(page);
    await expect(page.getByTestId("console-sql-what")).toHaveCount(0);
    await expect(page.getByTestId("console-panel-sql").locator("p.console-run-line")).toHaveCount(0);
    await expect(page.getByTestId("output-table-footer").getByTestId("compose-status-line")).toContainText(/^(Query|View) \S+ · /);

    // A CQL evaluation: no header either, and the ONE fact the header carried that the footer did not —
    // WHICH library the SQL came from — is now the footer's first fact.
    await page.locator("[data-testid^=editor-tab-library-]").first().click();
    await expect(page.getByTestId("cql-editor")).toBeVisible({ timeout: 60_000 });
    await page.getByTestId("editor-run").click();
    await expect(page.getByTestId("results-table")).toBeVisible({ timeout: STEP_TIMEOUT });
    await revealSql(page);
    await expect(page.getByTestId("console-sql-what")).toHaveCount(0);
    await expect(page.getByTestId("console-panel-sql").locator("p.console-run-line")).toHaveCount(0);
    await expect(page.getByTestId("results-table-stats")).toContainText(/^CleanroomDemo · \d+ rows · \d+ columns · /);
  });
});
