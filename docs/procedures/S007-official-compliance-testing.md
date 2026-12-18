# Official Compliance Testing

Moved verbatim from the repository root `AGENTS.md` (section S007).
Edit here when the rule changes; the root file links to this page.

> **Superseded in part on 2026-12-18 by PR #106-era dev tip `ddaa512a879` (recorded 2026-12-18): `conformance/scripts/run_all.py` now also runs the IPS Patient Summary suite (`run_ips.py`, 2026-12-11) and two DQM bind-only sweeps (`run_dqm_bind.py`, FHIR4-64, 2026-11-26) that write no report and add no test counts. The command and the report directory are unchanged.**

<a id="S007"></a>

## Official Compliance Testing

The project maintains a unified conformance suite for validating against official standards.

```bash

