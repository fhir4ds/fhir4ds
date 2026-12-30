# Playwright-First Doctrine (standing rule, 2026-10-17)

Moved verbatim from the repository root `AGENTS.md` (section S095).
Edit here when the rule changes; the root file links to this page.

<a id="S095"></a>

## Playwright-First Doctrine (standing rule, 2026-10-17)

Every identified UI/UX issue in the web surfaces gets confirmed via
Playwright BEFORE the fix lands: write the failing repro test first
(red), then fix, then confirm the SAME test green. Every handoff report
states 'repro'd via Playwright: <test name>' for each fixed item.

