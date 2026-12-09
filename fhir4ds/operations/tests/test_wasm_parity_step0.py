"""Step 0: the browser contract is pinned and every gap is registered.

T1  the reference bundle parses and matches its own ``REGISTERED_MACRO_NAMES``
T2  the simulated browser surface is exactly bare + bundles + reference statements
T3  no wasm-only macros (the principle: no macros in WASM that desktop lacks)
T4  same-name macros carry the same body
T5  every desktop macro is in the reference or natively provided
T6  every app's ``cql-macros.ts`` is byte-identical to the reference
T7  the shipped wasm bundles are one known set
T8  the reference file is exactly the generator's output, and every desktop macro the
    generator cannot emit is hand-written in the overlay or registered as missing
T9  every deployed snapshot is ONE DuckDB release: engine, side modules and JavaScript
T10 the 2.x session settings have one source, and every connection applies them
T11 every lockfile installs the core the manifest names; the browser catalog was captured on it

Plan: FEATURE_WASM_PARITY_TEST_INFRA.md section 4.3. A gap may be accepted only
by a ledger entry with a reason, an owner and an expiry (section 4.5). The
report is written to ``tests/output/wasm-parity/step0.{json,md}``.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from fhir4ds.operations.tests.wasm_parity import (
    contract,
    ledger,
    macro_bundle,
    report,
    shipped_bundles,
    snapshots,
    surfaces,
)

GATE = "Step 0 (browser contract vs desktop)"


def test_t1_t2_reference_and_simulator_are_faithful(wasm_reference, wasm_contract):
    """T1 + T2 hold with no registered exception."""
    violations = contract.check_reference(wasm_contract) + contract.check_simulator(wasm_reference)
    assert not violations, report.failure_text(GATE, violations)
    assert wasm_contract.reference_statement_count == len(wasm_reference.statements) > 0


def test_t3_t6_contract_gaps_are_registered(wasm_reference, wasm_contract, wasm_ledger):
    """T3-T6: every contract gap has a live ledger entry; none is stale or expired."""
    violations = contract.evaluate(wasm_contract, wasm_ledger, today=date.today())
    report.write_contract(
        wasm_contract,
        surfaces.simulator_fidelity(wasm_reference),
        violations,
        wasm_ledger,
        today=date.today(),
    )
    assert not violations, report.failure_text(GATE, violations)


def test_t7_shipped_wasm_bundles_are_one_known_set(wasm_ledger):
    """T7: every shipped copy matches the manifest, one core pin, provenance recorded."""
    observed = shipped_bundles.observe(shipped_bundles.load_manifest())
    violations = contract.evaluate_files(wasm_ledger, observed, today=date.today())
    report.write_files(observed, violations, wasm_ledger, today=date.today())
    assert not violations, report.failure_text("Step 0, T7 (shipped WASM bundles)", violations)

def test_t7_untracked_build_output_is_not_a_shipped_copy(tmp_path: Path) -> None:
    """A developer's gitignored build output must not register as drift.

    ``web/website/build/`` is gitignored docusaurus output that carries copies
    of the wasm bundles and cql-macros.ts. Walking it made every dev who had
    built the site see ~18 phantom WASM_COPY_DRIFT entries, so the scan is
    scoped to git-tracked files; this pins that scope.
    """
    repo = tmp_path / "repo"
    (repo / "web" / "app" / "dist").mkdir(parents=True)
    (repo / "web" / "website" / "build" / "assets").mkdir(parents=True)
    tracked = repo / "web" / "app" / "dist" / "cql.duckdb_extension.wasm"
    untracked = repo / "web" / "website" / "build" / "assets" / "cql.duckdb_extension.wasm"
    tracked.write_bytes(b"tracked")
    untracked.write_bytes(b"untracked")

    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "web/app/dist/cql.duckdb_extension.wasm"], cwd=repo, check=True)

    found = shipped_bundles._tracked_bundles(repo)

    assert tracked in found
    assert untracked not in found


def test_t8_reference_bundle_is_generated(wasm_ledger):
    """T8: the reference bundle is generated, never hand-maintained.

    The committed file must equal what ``macro_bundle`` produces from the desktop
    catalog, the real-browser catalog and the overlay, and the overlay may only carry
    bodies for macros the generator cannot emit (each registered) or Joel's approved
    browser-only macro.
    """
    generated = macro_bundle.generate()
    found = macro_bundle.problems(generated)
    hand_written = {macro_bundle.statement_name(s).lower() for s in macro_bundle.load_overlay()}
    registered = {
        target.lower()
        for entry in wasm_ledger
        if entry.kind == "MISSING_IN_BROWSER"
        for target in ((entry.items,) if isinstance(entry.items, str) else entry.items)
    }
    unaccounted = sorted(set(generated.classification.blocked) - hand_written - registered)
    if unaccounted:
        found.append(
            "desktop macros the generator cannot emit and nothing accounts for: "
            f"{unaccounted}; hand-write them in cql-macros.overlay.ts or register them as "
            "MISSING_IN_BROWSER in known_gaps.json"
        )
    stale = macro_bundle.browser_catalog_stale()
    if stale:
        found.append(stale)
    assert not found, report.failure_text(
        GATE, [ledger.Violation(GATE, "GENERATED_BUNDLE", text) for text in found]
    )


def test_t9_every_snapshot_is_one_duckdb_release(wasm_ledger):
    """T9: no committed snapshot mixes a new engine or new side modules with old files.

    PR #57 rebuilt the side modules into snapshots whose engine and JavaScript were
    still 1.5.5, and T7 stayed green because each side module matched its SOURCE copy.
    """
    observed = snapshots.observe_snapshots()
    violations = contract.evaluate_files(wasm_ledger, observed, today=date.today())
    report.write_files(observed, violations, wasm_ledger, today=date.today())
    assert not violations, report.failure_text("Step 0, T9 (one DuckDB release per snapshot)", violations)


def test_t9_reads_a_release_the_way_duckdb_writes_it(tmp_path: Path) -> None:
    """The release is the highest KNOWN one in a NUL-delimited string, never just any version.

    A core embeds third-party versions (a library's ``v1.4.0``) and a table of OLDER
    storage versions; a file naming none of the repo's releases is unknown, not a pass.
    """
    known = frozenset({"v1.5.5", "v2.0.0", "v2.0.1"})
    core = tmp_path / "core.wasm"
    core.write_bytes(b"libv3.9.9\x00v0.3.2\x00" + b"\x00v2.0.0\x00" * 10 + b"\x00v2.0.1\x00tail")
    side = tmp_path / "cql.duckdb_extension.wasm"
    side.write_bytes(b"\x00v2.0.1\x00")
    other = tmp_path / "other.wasm"
    other.write_bytes(b"v3.9.9")
    assert snapshots.release_of(core, known) == "v2.0.1"
    assert snapshots.release_of(side, known) == "v2.0.1"
    assert snapshots.release_of(other, known) is None


def test_t9_a_snapshot_with_a_newer_side_module_than_its_engine_is_a_violation(tmp_path: Path) -> None:
    """The exact shape PR #57 committed: 2.0.1 side modules beside a 1.5.5 engine and old JavaScript."""
    from fhir4ds.operations.tests.wasm_parity import snapshots as mod

    repo = tmp_path
    manifest = {"duckdb_abi": "2.0.1", "bundles": [{"extension": "cql", "install": ["web/site/static/app/assets"]}]}
    (repo / "web/site/static/app/assets").mkdir(parents=True)
    (repo / "web/site/static/app/assets/duckdb-eh-old.wasm").write_bytes(b"\x00v1.5.5\x00")
    (repo / "web/site/static/app/assets/cql.duckdb_extension.wasm").write_bytes(b"\x00v2.0.1\x00")
    (repo / "web/site/static/app/assets/main.js").write_text("new Worker('duckdb-browser-eh.worker.js')")
    (repo / "web/site/static/app/index.html").write_text("<html></html>")
    (repo / "web/shared").mkdir()
    (repo / "fhir4ds").mkdir()
    (repo / "fhir4ds/extension_bundles.json").write_text(
        '{"slots": [{"suffix": ".duckdb_extension", "abi": "1.5.5"}]}'
    )
    (repo / "web/shared/duckdbSession.ts").write_text(
        'export const DUCKDB_WASM_CORE_FILENAME = "duckdb-base.wasm";\n'
        'export const DUCKDB_WASM_WORKER_FILENAME = "duckdb-browser-base.worker.js";\n'
    )
    original_root = mod.REPO_ROOT
    original_manifest = mod.shipped_bundles.load_manifest
    try:
        mod.REPO_ROOT = repo
        mod.shipped_bundles.load_manifest = lambda path=None: manifest
        observed = mod.observe_snapshots(manifest, repo)
    finally:
        mod.REPO_ROOT = original_root
        mod.shipped_bundles.load_manifest = original_manifest

    assert [t.split(" is ")[1][:6] for t in observed["SNAPSHOT_STALE_ENGINE"]] == ["v1.5.5"]
    assert "cql.duckdb_extension.wasm is built for v2.0.1; the engine in web/site/static/app is v1.5.5" in str(
        observed["SNAPSHOT_MIXED_RELEASE"]
    )

    # Old JavaScript beside an OLD engine is consistent, so it is not reported as stale.
    assert "SNAPSHOT_STALE_JAVASCRIPT" not in observed

    # The other half of what PR #57 committed: a NEW engine, old JavaScript, and no
    # session settings in the bundle.
    (repo / "web/site/static/app/assets/duckdb-eh-old.wasm").write_bytes(b"\x00v2.0.1\x00")
    (repo / "web/site/static/app/assets/cql.duckdb_extension.wasm").write_bytes(b"\x00v2.0.1\x00")
    try:
        mod.REPO_ROOT = repo
        mod.shipped_bundles.load_manifest = lambda path=None: manifest
        observed = mod.observe_snapshots(manifest, repo)
    finally:
        mod.REPO_ROOT = original_root
        mod.shipped_bundles.load_manifest = original_manifest
    assert observed["SNAPSHOT_STALE_JAVASCRIPT"] == ["web/site/static/app/assets/main.js"]
    assert observed["SNAPSHOT_WITHOUT_SESSION_SETTINGS"] == ["web/site/static/app"]
    assert "SNAPSHOT_MIXED_RELEASE" not in observed


def test_t10_session_settings_have_one_source(wasm_ledger):
    """T10: one shared module; no app carries its own copy; every connection applies it."""
    observed = snapshots.observe_session_settings()
    violations = contract.evaluate_files(wasm_ledger, observed, today=date.today())
    report.write_files(observed, violations, wasm_ledger, today=date.today())
    assert not violations, report.failure_text("Step 0, T10 (one source for the session settings)", violations)


def test_t11_every_pin_is_the_manifest_core(wasm_ledger):
    """T11: the five package.json (T7), their lockfiles and the browser catalog name one core."""
    observed = snapshots.observe_pins()
    violations = contract.evaluate_files(wasm_ledger, observed, today=date.today())
    report.write_files(observed, violations, wasm_ledger, today=date.today())
    assert not violations, report.failure_text("Step 0, T11 (one duckdb-wasm pin)", violations)


def test_t11_a_lockfile_on_another_core_is_a_violation(tmp_path: Path) -> None:
    manifest = {"duckdb_wasm_version": "1.33.1-dev128.0", "bundles": []}
    (tmp_path / "web/site").mkdir(parents=True)
    (tmp_path / "fhir4ds/operations/tests/wasm_parity").mkdir(parents=True)
    lock = {"packages": {"": {"dependencies": {"@duckdb/duckdb-wasm": "1.33.1-dev128.0"}},
                         "node_modules/@duckdb/duckdb-wasm": {"version": "1.33.1-dev128.0"}}}
    (tmp_path / "web/site/package-lock.json").write_text(json.dumps(lock))
    (tmp_path / "fhir4ds/operations/tests/wasm_parity/browser_catalog.json").write_text(
        json.dumps({"duckdb_wasm_version": "1.33.1-dev128.0"})
    )
    (tmp_path / "web/site/package.json").write_text(json.dumps({"dependencies": {"@duckdb/duckdb-wasm": "1.33.1-dev128.0"}}))
    assert snapshots.observe_pins(manifest, tmp_path) == {"DUCKDB_WASM_PIN_DRIFT": []}
    # An app that does not use duckdb-wasm is not judged.
    (tmp_path / "web/other").mkdir()
    (tmp_path / "web/other/package.json").write_text(json.dumps({"dependencies": {}}))
    (tmp_path / "web/other/package-lock.json").write_text(json.dumps({"packages": {}}))
    assert snapshots.observe_pins(manifest, tmp_path) == {"DUCKDB_WASM_PIN_DRIFT": []}
    lock["packages"]["node_modules/@duckdb/duckdb-wasm"]["version"] = "1.33.1-dev57.0"
    (tmp_path / "web/site/package-lock.json").write_text(json.dumps(lock))
    observed = snapshots.observe_pins(manifest, tmp_path)
    assert len(observed["DUCKDB_WASM_PIN_DRIFT"]) == 1
    assert "installs 1.33.1-dev57.0" in observed["DUCKDB_WASM_PIN_DRIFT"][0]
