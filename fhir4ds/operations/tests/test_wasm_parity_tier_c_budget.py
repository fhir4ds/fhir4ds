"""Tier C's hard budget fits the suite's one execution-bound outlier, and a
hard-timeout death is legible and classified as TIMEOUT (FHIR4-196).

CMS1218 (qi-core-2025) intermittently failed the scheduled Tier C on CI with
"real engine boot failed (exit 3): " — an empty message, an ERROR, and not a
boot failure at all: exit 3 is ``real/run.mjs``'s own hard timer firing during
statement execution. The measured costs: 751 KB of SQL, 119 s locally,
167.1 s on the passing CI attempt, 180.4/180.5 s on the two failing ones —
against the old budget's 180 s floor, which prices TRANSPORT (~6 s/MB), not
the wasm engine EXECUTING the measure (every other measure runs in <= 18 s).
The floor now leaves margin, and a hard-timeout death names its budget and
reports as TIMEOUT instead of ERROR "boot failed".
"""

from __future__ import annotations

from fhir4ds.operations.tests.wasm_parity import tier_c
from fhir4ds.operations.tests.wasm_parity.real_engine import RealEngineError

# -- the budget floor (pure) ------------------------------------------------------


def test_the_budget_floor_covers_the_execution_bound_outlier():
    """CMS1218's 751 KB payload prices to the 360 s floor, not the formula's
    transport term (60 + 0.75 * 6 = 64.5 s)."""
    payload_mb = 751_000 / 1e6
    assert tier_c.budget_s(payload_mb) == 360


def test_the_budget_formula_is_unchanged_above_the_floor():
    """Above the floor the transport pricing still governs, and the 900 s cap
    still applies: the floor raise changed the minimum only."""
    assert tier_c.budget_s(100.0) == 660  # 60 + 100 MB * 6, above the floor
    assert tier_c.budget_s(200.0) == 900  # the cap
    assert tier_c.budget_s(0.01) == 360  # a small payload: the floor dominates


def test_run_measure_passes_the_floor_to_the_engine(monkeypatch):
    """run_measure hands the floored budget to the engine as milliseconds."""
    seen = {}

    class Fake:
        def job(self, *, statements, hard_timeout_ms, macros=None):
            seen["hard_timeout_ms"] = hard_timeout_ms
            return {"results": []}

    stmts = [("ddl resources", "CREATE TABLE t (i INT)")]
    monkeypatch.setattr(tier_c, "statements", lambda dump: stmts)
    dump = {"measure": "M", "suite": "s", "columns": ["patient_id"],
            "desktop_rows": [], "tables": {}, "sql": ""}
    tier_c.run_measure(Fake(), dump)
    assert seen["hard_timeout_ms"] == 360_000


# -- the hard-timeout classification (pure) --------------------------------------


def _fake_dump() -> dict:
    stmts = [("ddl resources", "CREATE TABLE t (i INT)")]
    return stmts


class _TimeoutEngine:
    def job(self, *, statements, hard_timeout_ms, macros=None):
        raise RealEngineError(f"the real engine job exceeded its hard budget of {hard_timeout_ms} ms")


def test_a_hard_timeout_reports_as_timeout_with_the_budget(monkeypatch):
    """The exit-3 path is a TIMEOUT carrying the budget, not an ERROR whose
    message is empty (the pre-fix CI signature: 'boot failed (exit 3): ')."""
    stmts = _fake_dump()
    monkeypatch.setattr(tier_c, "statements", lambda dump: stmts)
    dump = {"measure": "CMS1218", "suite": "qi-core-2025", "columns": ["patient_id"],
            "desktop_rows": [], "tables": {}, "sql": "x" * 751_000}
    outcome = tier_c.run_measure(_TimeoutEngine(), dump)
    assert outcome.status == "TIMEOUT", outcome
    assert "360000 ms" in outcome.detail, outcome.detail


def test_every_other_engine_error_stays_an_error(monkeypatch):
    """Only the hard-timeout path is TIMEOUT: an ordinary engine failure keeps
    its ERROR classification, and the chromium-launch environment error keeps
    being raised as the environment input it is."""
    class _Broken:
        def job(self, **kwargs):
            raise RealEngineError("engine returned 0 results for 1 statements")

    stmts = _fake_dump()
    monkeypatch.setattr(tier_c, "statements", lambda dump: stmts)
    dump = {"measure": "M", "suite": "s", "columns": ["patient_id"],
            "desktop_rows": [], "tables": {}, "sql": ""}
    outcome = tier_c.run_measure(_Broken(), dump)
    assert outcome.status == "ERROR", outcome
