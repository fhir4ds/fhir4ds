"""Tier B: the real-browser audit (FEATURE_WASM_PARITY_TEST_INFRA.md §4.6).

Runs headless duckdb-wasm with the SHIPPED wasm extension bundles and the reference macros.
Skips when the web ``node_modules`` or chromium is absent (``FHIR4DS_WASM_NODE_MODULES`` may
point at another checkout); turns red under ``FHIR4DS_REQUIRE_WASM_REAL=1``.

This is the one gate that must run WITHOUT ``scripts/capped.sh``: chromium cannot start with a
capped virtual address space. It is light (a few short-lived browsers).
"""

from __future__ import annotations

import dataclasses
import json
import os
from datetime import date

import pytest

from fhir4ds.operations.tests.wasm_parity import ledger, macro_bundle, report, tier_b
from fhir4ds.operations.tests.wasm_parity.evaluators import SuiteResult, judge
from fhir4ds.operations.tests.wasm_parity.real_engine import plain as _plain_value

FAMILIES = (
    "conversion",
    "list",
    "interval",
    "string",
    "logical",
    "fhirpath_udf",
    "audit_structs",
    "viewdef",
)
_RESULTS: dict[str, object] = {}


def _check(result, entries, gate="TIER_B") -> list[str]:
    violations = judge(result, entries, today=date.today(), gate=gate)
    return [f"[{v.code}] {v.message}" + (f"\n    proposal: {v.proposal}" if v.proposal else "") for v in violations]


@pytest.fixture(scope="session")
def real_facts(wasm_real, wasm_browser, wasm_contract):
    """B1/B2 facts and the contract with the exact (wasm) notion of natively provided."""
    x86_only, wasm_only = tier_b.staleness(wasm_real, wasm_browser)
    return {
        "x86_only": x86_only,
        "wasm_only": wasm_only,
        "macros": tier_b.macro_parity(wasm_real, wasm_browser),
        "versions": tier_b.versions(wasm_real, wasm_real.node_modules),
        "contract": dataclasses.replace(
            wasm_contract, stale_wasm_functions=tuple(sorted(x86_only))
        ),
    }


def test_b1_real_catalog_matches_the_simulation(real_facts, wasm_ledger):
    # macro bodies: a hard fact, nothing to register
    assert real_facts["macros"] == {
        "real_only": [],
        "sim_only": [],
        "body_diff": [],
    }
    # the exact staleness list is registered, or it is a finding
    entries = [e for e in wasm_ledger if e.kind == tier_b.STALE_KIND]
    rec = ledger.reconcile(entries, real_facts["x86_only"], today=date.today())
    problems = []
    for target in rec.unregistered:
        problems.append(f"{target!r}: {ledger.proposal(tier_b.STALE_KIND, target)}")
    problems += [f"expired: {t} ({e})" for t, e in sorted(rec.expired.items())]
    problems += [f"no longer missing, remove: {rec.stale}"] if rec.stale else []
    assert rec.ok, "\n".join(problems)


def test_b2_version_pins(real_facts):
    versions = real_facts["versions"]
    assert versions["engine"].lstrip("v") == versions["manifest_abi"], versions
    assert versions["installed_package"] == versions["manifest_package"], versions


@pytest.mark.parametrize("family", FAMILIES)
def test_b3_curated_family_matches_desktop(
    family, real_facts, wasm_desktop, wasm_real, wasm_ledger
):
    result = tier_b.run(
        wasm_desktop, wasm_real, real_facts["contract"], families=[family]
    )
    _RESULTS[family] = result
    assert result.cases, f"{family}: no case survived the availability filter"
    problems = _check(result, wasm_ledger)
    assert problems == [], f"{family}: {result.counts()}\n" + "\n".join(problems)


def test_b3_report(real_facts, wasm_desktop, wasm_real, wasm_ledger):
    """One report for every family: tests/output/wasm-parity/real.{json,md}.

    Self-sufficient: a family whose result is not cached yet is run here, so
    the report is complete when this test is selected alone, and the test
    skips together with the family tests when the real engine is unavailable.
    """
    for family in FAMILIES:
        if family not in _RESULTS:
            _RESULTS[family] = tier_b.run(
                wasm_desktop, wasm_real, real_facts["contract"], families=[family]
            )
    results = {family: _RESULTS[family] for family in FAMILIES}
    merged = SuiteResult(
        tier_b.SUITE,
        tuple(case for family in FAMILIES for case in results[family].cases),
        0,
        sum(results[family].elapsed for family in FAMILIES),
        "real",
    )
    violations = judge(merged, wasm_ledger, today=date.today(), gate="TIER_B")
    report.write_suite(merged, violations, wasm_ledger, today=date.today(), stem="real")


def test_b4_arrow_transport_envelope(wasm_desktop, wasm_real):
    records = tier_b.transport(wasm_desktop, wasm_real)
    # the text path is exact on both engines
    for record in records:
        assert record["desktop_error"] is None, record
        assert record["browser_error"] is None, record
        assert (record["browser_text"], record["browser_type"]) == (
            record["desktop_text"],
            record["desktop_type"],
        ), record
    # the Arrow path is pinned: a change here is a change in what every app displays
    for record in records:
        assert record["arrow"] == record["expected_arrow"], record
        assert record["arrow_error"] is None, record


@pytest.mark.skipif(
    os.environ.get(tier_b.FULL_CORPUS_ENV) != "1",
    reason=f"set {tier_b.FULL_CORPUS_ENV}=1 (scheduled job only) to run the whole CQL corpus "
    "on the real engine",
)
def test_b5_whole_cql_corpus_on_the_real_engine(real_facts, wasm_desktop, wasm_real, wasm_ledger):
    result = tier_b.full_corpus(wasm_desktop, wasm_real, real_facts["contract"])
    violations = judge(result, wasm_ledger, today=date.today(), gate="TIER_B")
    report.write_suite(result, violations, wasm_ledger, today=date.today(), stem="real_cql")
    problems = _check(result, wasm_ledger)
    assert problems == [], f"{result.counts()}\n" + "\n".join(problems)


def test_b6_fhirpath_corpus_matches_desktop_on_the_real_engine(wasm_desktop, wasm_real, wasm_ledger):
    """Every evaluable official FHIRPath R4 test: the real engine's UDF result is desktop's."""
    result = tier_b.fhirpath_corpus(wasm_desktop, wasm_real)
    assert len(result.cases) > 900, result.counts()
    violations = judge(result, wasm_ledger, today=date.today(), gate="TIER_B")
    report.write_suite(
        result, violations, wasm_ledger, today=date.today(), stem="real_fhirpath"
    )
    assert not violations, "\n".join(
        f"[{v.code}] {v.message}" for v in violations
    )


def test_b7_browser_catalog_describes_the_real_engine(wasm_real):
    """The macro generator's portability oracle is the real engine as it is today.

    ``browser_catalog.json`` says which names a generated macro may call. It is a capture,
    so it goes stale when the wasm bundles or duckdb-wasm change; Step 0 can only compare
    bundle hashes, this test compares the live catalog.
    """
    live = macro_bundle.capture_browser_catalog(wasm_real)
    committed = json.loads(macro_bundle.BROWSER_CATALOG_FILE.read_text())
    assert live["engine_version"] == committed["engine_version"], (
        f"duckdb-wasm core is {live['engine_version']}, browser_catalog.json was captured "
        f"from {committed['engine_version']}"
    )
    assert live["extensions"] == committed["extensions"], (
        f"statically linked extensions are {live['extensions']}, browser_catalog.json "
        f"records {committed['extensions']}"
    )
    only_live = sorted(set(live["names"]) - set(committed["names"]))
    only_committed = sorted(set(committed["names"]) - set(live["names"]))
    assert not only_live and not only_committed, (
        "browser_catalog.json no longer describes the shipped wasm bundles: "
        f"only live {only_live[:12]}, only committed {only_committed[:12]}. Re-capture with "
        "`python -m fhir4ds.operations.tests.wasm_parity.macro_bundle --capture-browser` "
        "(needs node_modules and chromium), then regenerate with `--write`"
    )


def _plain_row(result: dict) -> dict:
    """``{column: plain value}`` of the first row of one harness result."""
    return {key: _plain_value(value) for key, value in result["rows"][0].items()}


def test_b8_evaluation_request_reaches_the_now_family_on_the_real_engine(wasm_real):
    """FHIR4-167: the Now family and ToString answer from the evaluation request, in a browser.

    CQL 1.5.3 8.9 / 8.17 / 8.18: Now, TimeOfDay and Today return the start timestamp of the
    evaluation request. The browser has no Python, so the request reaches it only through
    ``cql_set_evaluation_offset`` / ``cql_set_evaluation_timestamp`` on the WASM bundle; the
    ``Now()`` / ``Today()`` / ``TimeOfDay()`` / ``ToString`` macros (the generated reference
    bundle) must read it from the engine rather than embed the clock, exactly as the native
    ``DateTimeNowFunc`` does. Each label runs in ONE browser, in order.
    """
    results = {
        result["label"]: result
        for result in wasm_real.run(
            [
                ("default", "SELECT Now() AS now, TimeOfDay() AS tod"),
                # 1893558840000 ms = 2030-01-02T04:34:00Z; the request offset is +05:30.
                ("set", "SELECT cql_set_evaluation_timestamp(1893558840000) AS t, cql_set_evaluation_offset(330) AS o"),
                ("fixed", "SELECT Now() AS now, CAST(Today() AS VARCHAR) AS today, TimeOfDay() AS tod, "
                          "ToString('2024-01-01T10:00') AS text, typeof(Today()) AS today_type, "
                          "dateTimeNow() AS udf_now"),
                ("offset_only", "SELECT cql_set_evaluation_timestamp(0) AS t, cql_set_evaluation_offset(-210) AS o"),
                ("live", "SELECT Now() AS now, TimeOfDay() AS tod"),
            ]
        )
    }
    assert all(result["ok"] for result in results.values()), results
    plain = _plain_row
    assert plain(results["default"])["now"].endswith("+00:00"), "the default evaluation is UTC"
    fixed = plain(results["fixed"])
    assert fixed == {
        "now": "2030-01-02T10:04:00.000+05:30",
        "today": "2030-01-02",
        "tod": "T10:04:00",
        "text": "2024-01-01T10:00+05:30",
        "today_type": "DATE",
        "udf_now": "2030-01-02T10:04:00.000+05:30",
    }
    live = plain(results["live"])
    assert live["now"].endswith("-03:30") and live["tod"] == "T" + live["now"][11:19]
