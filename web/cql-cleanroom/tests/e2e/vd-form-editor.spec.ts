import { expect, test, type Page } from "@playwright/test";
import { bootDemoReady } from "./bootText";

/**
 * VD FORM EDITOR journey tests — FEATURE_VD_FORM_EDITOR.md §3.3.
 *
 * Journey-test doctrine: every test below is derived from the PLAN'S
 * OWN WORDS, not from implementation mechanics. Each block quotes the
 * promise it pins. Runs on the standalone demo (bootDemoReady), the
 * same harness as measure.spec.ts.
 */

async function boot(page: Page) {
  await bootDemoReady(page);
}

/** Open the Views tab via "+" (Joel 2026-10-31: opens DIRECTLY in the
 *  always-custom raw editor, seeded from the measure). */
async function openCustomRawEditor(page: Page) {
  await page.click("[data-testid=nav-toggle-views]");
  await page.click("[data-testid=nav-add-views]");
  await page.waitForSelector("[data-testid=vd-editor]", {
    timeout: 30_000,
  });
}

/** §2.1 (always-custom): "it should always be custom so no switch
 *  needed. we do need to be able to toggle back and forth from raw and
 *  form" — Joel 2026-10-31. */
test("journey: always-custom editor with Raw ⇄ Form presentation (no source switch)", async ({ page }) => {
  await boot(page);
  await openCustomRawEditor(page);

  // No source switch anymore; the presentation toggle is the only control.
  await expect(
    page.locator("[data-testid=vd-source-toggle]"),
  ).toHaveCount(0);
  const presentation = page.locator('[data-testid="vd-presentation-toggle"]');
  await expect(presentation).toBeVisible();
  await expect(presentation).toHaveAttribute("role", "switch");
  await expect(presentation).toContainText("Raw ⇄");

  // A simple tabular VD flips into Form mode.
  await page.fill(
    "[data-testid=vd-editor]",
    JSON.stringify(
      {
        resource: "Patient",
        name: "patients",
        status: "draft",
        select: [
          {
            column: [
              { name: "id", path: "id", type: "string" },
              { name: "gender", path: "gender", type: "code" },
            ],
          },
        ],
      },
      null,
      2,
    ),
  );
  await presentation.click();
  await expect(page.locator("[data-testid=vd-form]")).toBeVisible();
  await expect(page.locator("[data-testid=vd-editor]")).toHaveCount(0);

  // "Raw is always one click away": flip back, seeded from the form.
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  await expect(page.locator("[data-testid=vd-editor]")).toBeVisible();
  const text = await page.inputValue("[data-testid=vd-editor]");
  const parsed = JSON.parse(text) as {
    resource?: string;
    select?: Array<{ column: Array<{ name?: string }> }>;
  };
  expect(parsed.resource).toBe("Patient");
  expect(parsed.select?.[0]?.column?.length).toBe(2);
});

/** Joel 2026-11-01: the editor pane carries NO hint/spinner chrome — the
 *  toggle is self-evident and the console owns run feedback. (The former
 *  vd-form-hint and view-no-reports lines were removed on his review.) */

/** §2.2/§2.4: "name/resource/status + select/column table … the table IS
 *  select[0].column (a 1:1 projection)" */
test("journey: form fields and the column table edit the JSON", async ({ page }) => {
  await boot(page);
  await openCustomRawEditor(page);
  await page.fill(
    "[data-testid=vd-editor]",
    JSON.stringify(
      {
        resource: "Patient",
        select: [{ column: [{ name: "id", path: "id", type: "string" }] }],
      },
      null,
      2,
    ),
  );
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  await expect(page.locator("[data-testid=vd-form]")).toBeVisible();

  // Edit name → JSON updates (form edits rewrite the text, §2.5).
  await page.fill("[data-testid=vd-form-name]", "patient_view");
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  let parsed = JSON.parse(
    await page.inputValue("[data-testid=vd-editor]"),
  ) as Record<string, unknown>;
  expect(parsed.name).toBe("patient_view");

  // Add a column row, fill it, reorder it above, and re-enter the form.
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  await expect(page.locator("[data-testid=vd-form]")).toBeVisible();
  await page.click("[data-testid=vd-form-col-add]");
  await page.fill("[data-testid=vd-form-col-name-1]", "gender");
  await page.fill("[data-testid=vd-form-col-path-1]", "gender");
  await page.selectOption("[data-testid=vd-form-col-type-1]", "code");
  // Reorder arrows rewrite column order (Muse #7).
  await page.click("[data-testid=vd-form-col-up-1]");
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  const after = JSON.parse(
    await page.inputValue("[data-testid=vd-editor]"),
  ) as { select: Array<{ column: Array<{ name: string }> }> };
  expect(after.select[0].column.map((c) => c.name)).toEqual(["gender", "id"]);
});

/** §2.3: "VD with joins → Form blocked with a named reason" and
 *  "the guarded flip NEVER mutates the text" */
test("journey: joins VD blocks Form entry with a named reason, text intact", async ({ page }) => {
  await boot(page);
  await openCustomRawEditor(page);
  const joinedVd = JSON.stringify(
    {
      resource: "Patient",
      select: [{ column: [{ name: "id", path: "id" }] }],
      joins: [{ name: "enc", resource: "Encounter" }],
    },
    null,
    2,
  );
  await page.fill("[data-testid=vd-editor]", joinedVd);
  await page.locator('[data-testid="vd-presentation-toggle"]').click();

  // BLOCKED: the form never mounts; the error names joins.
  await expect(page.locator("[data-testid=vd-form]")).toHaveCount(0);
  await expect(page.locator("[data-testid=vd-flip-error]")).toContainText(
    /joins/i,
  );
  // "Raw is always available and the guarded flip NEVER mutates the text."
  expect(await page.inputValue("[data-testid=vd-editor]")).toBe(joinedVd);
});

/** §2.2 blocking list: "multi-select ViewDefinitions must be edited in Raw mode" */
test("journey: multi-select VD blocks Form entry", async ({ page }) => {
  await boot(page);
  await openCustomRawEditor(page);
  await page.fill(
    "[data-testid=vd-editor]",
    JSON.stringify(
      {
        resource: "Patient",
        select: [
          { column: [{ name: "a", path: "id" }] },
          { column: [{ name: "b", path: "id" }] },
        ],
      },
      null,
      2,
    ),
  );
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  await expect(page.locator("[data-testid=vd-form]")).toHaveCount(0);
  await expect(page.locator("[data-testid=vd-flip-error]")).toContainText(
    /multi-select/i,
  );
});

/** §2.3.1: "Columns (evaluated per item in: <expr>)" scope pill for a
 *  forEach VD (which does NOT block) + the preserved pill. */
test("journey: forEach VD enters Form with the scope pill and preserved pill", async ({ page }) => {
  await boot(page);
  await openCustomRawEditor(page);
  await page.fill(
    "[data-testid=vd-editor]",
    JSON.stringify(
      {
        resource: "Patient",
        select: [
          {
            forEach: "contact",
            column: [{ name: "system", path: "system" }],
          },
        ],
        constants: [{ name: "k", valueString: "v" }],
      },
      null,
      2,
    ),
  );
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  await expect(page.locator("[data-testid=vd-form]")).toBeVisible();
  const pill = page.locator("[data-testid=vd-form-scope-pill]");
  await expect(pill).toBeVisible();
  await expect(pill).toContainText("contact");
  // Calm preserved pill counts the constant.
  await expect(page.locator("[data-testid=vd-form-preserved]")).toContainText(
    /1 constant/i,
  );
});

/** §2.4: "an untouched explicit `"collection": false` in raw survives
 *  round-trip verbatim" */
test("journey: explicit collection:false survives the form round-trip", async ({ page }) => {
  await boot(page);
  await openCustomRawEditor(page);
  await page.fill(
    "[data-testid=vd-editor]",
    JSON.stringify(
      {
        resource: "Patient",
        select: [
          {
            column: [
              { name: "id", path: "id", collection: false },
            ],
          },
        ],
      },
      null,
      2,
    ),
  );
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  await expect(page.locator("[data-testid=vd-form]")).toBeVisible();
  // Checkbox unchecked (binary), explicit false preserved in state.
  await expect(page.locator("[data-testid=vd-form-col-collection-0]")).not.toBeChecked();
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  const parsed = JSON.parse(await page.inputValue("[data-testid=vd-editor]")) as {
    select: Array<{ column: Array<{ collection?: boolean }> }>;
  };
  expect(parsed.select[0].column[0].collection).toBe(false);
});

/** §2.4: per-row "extra fields preserved" badge carries description/tag. */
test("journey: columns with description/tag carry them verbatim", async ({ page }) => {
  await boot(page);
  await openCustomRawEditor(page);
  await page.fill(
    "[data-testid=vd-editor]",
    JSON.stringify(
      {
        resource: "Patient",
        select: [
          {
            column: [
              {
                name: "id",
                path: "id",
                description: "the id",
                tag: [{ name: "core", value: "true" }],
              },
            ],
          },
        ],
      },
      null,
      2,
    ),
  );
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  await expect(page.locator("[data-testid=vd-form]")).toBeVisible();
  await expect(page.locator("[data-testid=vd-form-col-extras-0]")).toContainText(
    /2 preserved/i,
  );
  await page.locator('[data-testid="vd-presentation-toggle"]').click();
  const parsed = JSON.parse(await page.inputValue("[data-testid=vd-editor]")) as {
    select: Array<{ column: Array<{ description?: string }> }>;
  };
  expect(parsed.select[0].column[0].description).toBe("the id");
});

/** §2.6 (always-custom): an EMPTY draft is seeded from the derived view
 *  on open — and the user's text is the single source of truth after
 *  that (seed never overwrites; the guarded flip preserves text). */
test("journey: Copy from Measure seeds an empty draft once, then text is authoritative", async ({ page }) => {
  await boot(page);
  // Open the Views drawer FIRST (the + lives there), create a fresh VD.
  await page.click("[data-testid=nav-toggle-views]");
  await page.click("[data-testid=nav-add-views]");
  const ed = page.locator("[data-testid=vd-editor]");
  await ed.waitFor({ timeout: 30_000 });
  // The seed fires on mount when the draft is empty.
  await expect
    .poll(async () => await ed.inputValue(), { timeout: 10_000 })
    .not.toBe("");
  const seeded = await ed.inputValue();
  expect(() => JSON.parse(seeded)).not.toThrow();
  // Typed text replaces the seed and survives a Form ⇄ Raw round trip
  // (the text stays the single source of truth, §2.5).
  const mine = '{"resource":"Patient","select":[{"column":[{"name":"id","path":"id"}]}]}';
  await ed.fill(mine);
  await page.click('[data-testid="vd-presentation-toggle"]');
  await expect(page.locator("[data-testid=vd-form]")).toBeVisible();
  await page.click('[data-testid="vd-presentation-toggle"]');
  await expect(page.locator("[data-testid=vd-editor]")).toBeVisible();
  const after = JSON.parse(await ed.inputValue()) as {
    resource?: string;
  };
  expect(after.resource).toBe("Patient");
});

/**
 * R20 (owner, 2026-12-03: "still don't see anything in the cql cleanroom when i
 * click on the view for MeasureReportPopulations"). The classic ViewPane's
 * Results area must SAY it is waiting for the measure evaluation — a bare
 * spinner is not an explanation — and the table must appear by itself when the
 * evaluation finishes.
 */
test("journey: I open a View before the measure has evaluated: the results say they are waiting for it, and the table appears when the evaluation finishes (R20)", async ({ page }) => {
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
    const patched = function (this: Worker, msg: any, ...rest: any[]) {
      if (msg && msg.type === "evaluate_library" && msg.emit_sql !== false) {
        w.__heldEvaluations.push({ worker: this, msg });
        return;
      }
      return original.call(this, msg, ...rest);
    };
    Worker.prototype.postMessage = patched as any;
  });
  await page.goto("/?example=cms125-workspace");
  await page.waitForSelector(".version-badge", { timeout: 180_000 });
  await page.click("[data-testid=nav-toggle-views]");
  const item = page.locator("[data-testid^=nav-item-view-]").filter({ hasText: "MeasureReportPopulations" }).first();
  await expect(item).toBeVisible({ timeout: 60_000 });
  const openedAt = Date.now();
  await item.click();
  await expect(page.locator("[data-testid=vd-editor]")).toBeVisible({ timeout: 30_000 });
  // Before the evaluation: the results SAY so, in plain words — no bare spinner.
  const waiting = page.locator("[data-testid=view-output-waiting]");
  await expect(waiting).toBeVisible({ timeout: 15_000 });
  await expect(waiting).toContainText(/waiting for the measure evaluation/i);
  await expect(waiting).toHaveAttribute("role", "status");
  await expect(page.locator('[data-testid="console-panel-view"] [data-testid="spinner"]')).toHaveCount(0);
  await expect(page.locator("[data-testid=view-table]")).toHaveCount(0);
  // The evaluation finishes: the table appears by itself (no click of mine).
  // The app asks for the evaluation (held, so the session still has no reports): still the words, not a spinner.
  await expect.poll(() => page.evaluate(() => (window as unknown as { __heldEvaluations: unknown[] }).__heldEvaluations.length), { timeout: 180_000 }).toBeGreaterThan(0);
  await expect(waiting).toBeVisible();
  await expect(page.locator('[data-testid="console-panel-view"] [data-testid="spinner"]')).toHaveCount(0);
  // The evaluation finishes: the table appears by itself (no click of mine).
  await page.evaluate(() => (window as unknown as { __releaseEvaluations: () => void }).__releaseEvaluations());
  const table = page.locator("[data-testid=view-table]");
  await expect(table).toBeVisible({ timeout: 300_000 });
  await expect(table.locator("tbody tr").first()).toBeVisible();
  const msToTable = Date.now() - openedAt;
  await expect(waiting).toHaveCount(0);
  // It completes at 1280×720: the header and the first rows are on screen, inside the window.
  const box = (await table.boundingBox())!;
  const firstRows = await table.locator("tbody tr").evaluateAll((rows) => rows.filter((r) => r.getBoundingClientRect().bottom <= window.innerHeight).length);
  console.log(`R20 at 1280x720: table top ${Math.round(box.y)} px, height ${Math.round(box.height)} px, rows on screen ${firstRows}`);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(firstRows).toBeGreaterThanOrEqual(3);
  console.log(`R20 time from opening the View to a rendered table: ${msToTable} ms`);
});
