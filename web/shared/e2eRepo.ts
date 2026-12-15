/**
 * Where the web e2e suites find the REPO they are testing — SHARED across apps.
 *
 * Specs that start a backend (`python -m fhir4ds.cli dev …`, the dev server) must run
 * it from the tree under test. They used to name a checkout by hand
 * (`/mnt/d/fhir4ds`, `/mnt/d/fhir4ds-hotfix-qa002`, `/home/jmontavon/src/fhir4ds`,
 * …), so a run from a worktree graded one tree's frontend against ANOTHER tree's
 * backend, and most of those paths exist on one machine only (WP-60).
 *
 * The default is derived from this file's location, so it is the tree the spec
 * was loaded from. `REPO_DIR` overrides it (for a wheel installed from elsewhere).
 */

import { existsSync } from "node:fs";
import path from "node:path";

// The repo is found from the WORKING DIRECTORY, not from this module's location.
// Playwright runs the suite from the app directory (`web/<app>`). A file in
// `web/shared` cannot use `import.meta.url` to locate itself: the directory has
// no package.json, so Node loads the file as CommonJS, where `import.meta` is a
// syntax error (measured). Walking up from the working directory needs no
// module-format assumption at all, and `REPO_DIR` overrides it.
function locateRepo(start: string): string {
  for (let dir = path.resolve(start); ; dir = path.dirname(dir)) {
    if (existsSync(path.join(dir, "shared", "e2eRepo.ts"))) return path.dirname(dir);
    if (existsSync(path.join(dir, "web", "shared", "e2eRepo.ts"))) return dir;
    if (path.dirname(dir) === dir) {
      throw new Error(
        `cannot find the repository from ${path.resolve(start)}: run the suite from inside web/<app> or set REPO_DIR`,
      );
    }
  }
}

/** The repository root of the tree under test. */
export const REPO_DIR: string = process.env.REPO_DIR ?? locateRepo(process.cwd());

/** The example workspaces tracked in the repo (`examples/*-workspace`). */
export const EXAMPLES_DIR: string = path.join(REPO_DIR, "examples");

/** Arguments for the Python backend dev server on `workspaceDir`, listening on `port`. */
export function backendDevArgs(workspaceDir: string, port: number | string): string[] {
  return ["-m", "fhir4ds.cli", "dev", workspaceDir, "--port", String(port), "--no-open"];
}

/** Spawn options for a Python process that must import the tree under test. */
export function backendSpawnOptions(cwd: string = REPO_DIR): {
  cwd: string;
  env: NodeJS.ProcessEnv;
} {
  return { cwd, env: { ...process.env, PYTHONPATH: REPO_DIR, PATH: process.env.PATH ?? "" } };
}

/**
 * Every row of a PAGED results table, in order.
 *
 * Results tables show RESULT_PAGE_SIZE rows at a time (a 0.0.28 highlight: "paging and run
 * statistics in the footer"), with a pager `${tableTestId}-pager` whose info line reads
 * "1–10 of 66" and whose controls are `${tableTestId}-first|prev|next|last`
 * (`PaginatedTable.tsx` in the cleanroom, `PagingBar.tsx` in compose-ui). A test that
 * counts `tbody tr` therefore sees one page, not the result (WP-60).
 *
 * Returns the rows' texts and the total the pager states.
 */
export async function allResultRows(
  page: { locator: (selector: string) => any },
  tableTestId: string,
): Promise<{ rows: string[]; total: number | null; pages: number }> {
  const pager = page.locator(`[data-testid="${tableTestId}-pager"]`);
  const rowsOf = () => page.locator(`[data-testid="${tableTestId}"] tbody tr`).allInnerTexts() as Promise<string[]>;
  const infoText = async () =>
    (await pager.locator(".table-pager-info").first().innerText().catch(() => "")) as string;
  const rows: string[] = [];
  let pages = 0;
  for (;;) {
    const info = await infoText();
    rows.push(...(await rowsOf()));
    pages += 1;
    const next = pager.locator(`[data-testid="${tableTestId}-next"]`);
    if ((await next.count()) === 0 || (await next.first().isDisabled())) {
      const total = /of\s+(\d+)/.exec(info);
      return { rows, total: total ? Number(total[1]) : rows.length, pages };
    }
    await next.first().click();
    // Wait for the page to actually change before reading rows again.
    for (let i = 0; i < 200 && (await infoText()) === info; i += 1) await new Promise((r) => setTimeout(r, 50));
  }
}
