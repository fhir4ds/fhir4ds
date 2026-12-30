# Rules — CQL Cleanroom web app

Rules a maintainer must keep, moved VERBATIM from `web/cql-cleanroom/AGENTS.md`. Each entry keeps its id
(`WC###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| WC002 | Commands | web/cql-cleanroom/AGENTS.md |

<a id="WC002"></a>

## Commands

```bash
npm install
npm run build      # bundles wheel + wasm extensions into dist/assets
npx vitest run     # unit tests (tests/unit only — vitest.config.ts scoped)
npx playwright test        # e2e (needs vite preview on :5176, see below)
```


