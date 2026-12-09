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
