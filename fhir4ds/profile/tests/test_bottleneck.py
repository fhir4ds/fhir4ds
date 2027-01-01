"""The known bottleneck made visible (plan section 8; AC1, AC2, AC5).

CMS0334's ``Delivery Encounter With Estimated Gestational Age Greater Than
Or Equal To 37 Weeks`` CTE grows to about 1.6 MB when the function
``lastEstimatedGestationalAge`` is not promoted to a CTE of its own (the
PERF-01 case in the root AGENTS.md). The "before" state is produced WITHOUT
editing production code: the test adds the function to the translator's
promotion denylist with ``monkeypatch.setattr``. Neither state is executed
(the before state did not finish in 380 s on three patients during the
design), and neither is PLANNED: measured on 2026-12-21, ``PREPARE`` of the
before statement was still running after 8.5 minutes (the current statement
plans in about a second), so ``repeats=0`` cannot be the test's mode. Both are
captured translate-only (``plan=False``), and the test reads the two artifacts
and the report. The CTE sizes that name the bottleneck are bytes of the
statement text and need no plan.
"""

from __future__ import annotations

import json
import subprocess
import sys
import typing as _t
from pathlib import Path

import pytest

from fhir4ds.profile import bindings
from fhir4ds.profile.compare import EXIT_OK, compare_profiles
from fhir4ds.profile.compare import render_markdown as render_compare_markdown
from fhir4ds.profile.report import CTE_SIZE_LIMIT, render_html, render_markdown, render_reports
from fhir4ds.profile.schema import ATTRIBUTION_STATUSES, MEASURED, UNAVAILABLE, Profile

from .test_capture import HEAVY, LIGHT, _inputs

FIXTURE = Path(__file__).resolve().parents[3] / "tests" / "data" / "ecqm-content-qicore-2025"
pytestmark = pytest.mark.skipif(not FIXTURE.is_dir(), reason="tests/data/ecqm-content-qicore-2025 is absent")

BOTTLENECK = "Delivery Encounter With Estimated Gestational Age Greater Than Or Equal To 37 Weeks"
FUNCTION = "lastEstimatedGestationalAge"


@pytest.fixture(scope="module")
def heavy() -> tuple[_t.Any, dict[str, _t.Any]]:
    """The fixture database holding CMS0334, and the harness's inputs of the
    measure, both read ONCE: the two captures differ only in the translator's
    promotion denylist."""
    from fhir4ds.dqm.tests.conformance.cli import _discover_measures
    from fhir4ds.dqm.tests.conformance.database import BenchmarkDatabase

    configs = [c for c in _discover_measures("qi-core-2025") if c.id == HEAVY]
    db = BenchmarkDatabase()
    db.load_all_test_data(configs)
    db.load_all_valuesets([p for c in configs for p in c.valueset_paths])
    db.scope_to_measure(HEAVY)
    inputs = _inputs(HEAVY)
    inputs.pop("config")
    yield db, inputs
    db.conn.close()


def _capture_planned(heavy: tuple[_t.Any, dict[str, _t.Any]]) -> Profile:
    from fhir4ds.profile.capture import capture_profile

    database, inputs = heavy
    profile = capture_profile(database.conn, **inputs, repeats=0, plan=False)
    assert profile.error is None
    assert profile.stages.generate_sql_ms.status == MEASURED
    # translate-only: nothing was planned or executed, so no figure pretends either ran
    assert profile.stages.plan_ms.status == UNAVAILABLE and "translate-only" in profile.stages.plan_ms.reason
    assert profile.stages.execute_ms.median.status == UNAVAILABLE
    assert profile.operators.node_count.status == UNAVAILABLE
    assert all(row.attribution_status == "unavailable" for row in profile.definitions)
    return profile


def test_the_bottleneck_cte_is_named_sized_and_put_first(heavy, monkeypatch: pytest.MonkeyPatch) -> None:
    from fhir4ds.cql import CQLToSQLTranslator

    denylist = set(CQLToSQLTranslator._FUNCTION_CTE_PROMOTION_DENYLIST)
    assert FUNCTION not in denylist  # the current state promotes it
    monkeypatch.setattr(CQLToSQLTranslator, "_FUNCTION_CTE_PROMOTION_DENYLIST", denylist | {FUNCTION})
    before = _capture_planned(heavy)
    monkeypatch.undo()
    after = _capture_planned(heavy)

    # the oversized CTE of the "before" translation
    largest = max(before.ctes, key=lambda c: int(c.bytes.value))
    assert largest.name == BOTTLENECK
    assert largest.bytes.value > 1_000_000, largest.bytes
    # the whole current statement is far smaller than that one CTE
    assert after.identity.sql.bytes.value < 200_000
    assert max(int(c.bytes.value) for c in after.ctes) < 200_000
    after_same = next(c for c in after.ctes if c.name == BOTTLENECK)  # the definition stays, small
    assert after_same.bytes.value < 200_000 and largest.bytes.value > 5 * after_same.bytes.value
    assert before.identity.run.repeats == 0 and after.identity.run.repeats == 0
    assert before.identity.sql.bytes.value > 1_500_000 and after.identity.sql.bytes.value < 200_000
    # SQL-length pin (v0.0.33): the statement was 127,810 bytes on dev; a lowering that
    # makes an ordered lookup ineligible for the rank join inlines it per use (one CTE
    # grew to 524 kB, the statement to 631,461). The rank lookups must be present and the
    # statement within 10% of its dev size.
    assert any(c.name.startswith("_ordered_lookup_") for c in after.ctes)
    assert after.identity.sql.bytes.value < 141_000, after.identity.sql.bytes
    for profile in (before, after):
        assert profile.definitions
        for row in profile.definitions:
            assert row.name and row.attribution_status in ATTRIBUTION_STATUSES and row.reason
            assert row.cpu_ms.status == UNAVAILABLE and row.cpu_share.status == UNAVAILABLE  # no plan: no share is guessed
            assert row.bytes.status == (MEASURED if row.ctes else UNAVAILABLE)

    # the report puts that CTE first in the by-size table
    markdown, html = render_reports(before)
    table = markdown[markdown.index("CTEs by size") :].splitlines()
    header_at = next(i for i, line in enumerate(table) if line.startswith("| rank"))
    first = table[header_at + 2]
    assert first.startswith("| 1 | " + BOTTLENECK + " |")
    assert "MiB" in first or "KiB" in first  # the size stands beside the name
    assert CTE_SIZE_LIMIT >= 1 and f"the {CTE_SIZE_LIMIT} largest" in markdown
    assert "unavailable (translate-only capture" in markdown and "repeats 0" in markdown
    assert BOTTLENECK.replace("Greater Than Or Equal To", "&gt;") not in html  # names are escaped, never re-worded
    assert BOTTLENECK in html
    # the after report does not carry it as its largest CTE
    after_markdown, _ = render_reports(after)
    after_table = after_markdown[after_markdown.index("CTEs by size") :].splitlines()
    after_first = after_table[next(i for i, line in enumerate(after_table) if line.startswith("| rank")) + 2]
    assert not after_first.startswith("| 1 | " + BOTTLENECK)


def test_translate_only_is_refused_with_repeats_and_kept_everything_labelled() -> None:
    import duckdb

    from fhir4ds.profile.capture import CaptureInputError, capture_profile

    from .test_capture import _TINY_IDENTITY, TRIVIAL_CQL
    from .test_schema import assert_every_number_is_labelled

    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        with pytest.raises(CaptureInputError, match="repeats=0"):
            capture_profile(connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
                            populations={"IP": "IP"}, repeats=1, plan=False)
        connection.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
        profile = capture_profile(connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
                                  populations={"IP": "IP"}, patient_ids=["p1"], repeats=0, plan=False)
    finally:
        connection.close()
    assert profile.error is None and profile.sql
    assert profile.results.content is None and profile.ctes
    assert_every_number_is_labelled(profile)
    assert Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True))) == profile


# -- the unexpected backend: fallback in a SECOND process, compared with native (AC5) ------------


def _run_cli(engine: str, out: Path) -> int:
    code = "import sys; from fhir4ds.cli.main import main; sys.exit(main(sys.argv[1:]))"
    done = subprocess.run(
        [sys.executable, "-c", code, "profile", "run", "--suite", "qi-core-2025", "--measure", LIGHT[0],
         "--engine", engine, "--repeats", "1", "--output", str(out)],
        capture_output=True, text=True, check=False, cwd=str(Path(__file__).resolve().parents[3]),
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return done.returncode


def test_a_fallback_profile_says_so_and_compares_with_the_native_one(tmp_path: Path) -> None:
    """Two engine profiles are two processes (a LOADed extension is permanent):
    both come from the command line here, one per process."""
    native, fallback = tmp_path / "native.json", tmp_path / "fallback.json"
    _run_cli("native", native)
    _run_cli("fallback", fallback)
    before = Profile.from_dict(json.loads(native.read_text()))
    after = Profile.from_dict(json.loads(fallback.read_text()))
    assert before.identity.engine.mode == "native" and after.identity.engine.mode == "fallback"
    assert after.identity.engine.native.to_dict() == {"fhirpath_cpp": False, "cql_cpp": False}
    # AC5: the first line of the report says fallback (in both renderers), and identity.engine says so
    assert render_markdown(after).splitlines()[0].startswith("Profile of 'CMS50'") and "FALLBACK engine" in render_markdown(after).splitlines()[0]
    assert "FALLBACK engine" in render_html(after)
    assert before.identity.workload == after.identity.workload
    # python_only is non-empty on the fallback; measured 2026-12-21 on CMS50 it holds MACROS only
    # (and, coalesce, cqllistcontainseq, not, or): the functions the Python registration provides
    # under their C++ names (fhirpath_text, coding_matches) classify native_or_builtin because the
    # classifier asks presence in a bundles-only connection. The artifact says so (limitations).
    python_only = [b for b in after.function_backends if b.backend == "python_only"]
    assert python_only and "coalesce" in {b.name for b in python_only}
    assert any("What RUNS on the engine the profile ran on is each row's 'execution'" in text for text in after.limitations)
    # the report is true for the engine: those rows say the Python fallback ran (PR124-R06)
    from fhir4ds.profile.compare import COST
    from fhir4ds.profile.report import FALLBACK_NOTE, FALLBACK_ROW

    both = [b for b in after.function_backends if b.backend == "native_or_builtin" and b.name in {"fhirpath_text", "coding_matches"}]
    assert {b.name for b in both} == {"fhirpath_text", "coding_matches"}
    for text in (render_markdown(after), render_html(after)):
        for row in both:
            assert any(row.name in line and FALLBACK_ROW in line for line in text.splitlines()), row.name
        assert "native C++ or DuckDB builtin" not in text
    assert FALLBACK_NOTE in render_markdown(after) and "In a fallback profile" in render_html(after)  # HTML escapes quotes
    native_text = render_markdown(before) + render_html(before)
    assert "In a fallback profile" not in native_text and "native C++ or DuckDB builtin" not in native_text
    assert all(any(row.name in line and "C++ extension function (measured)" in line for line in native_text.splitlines()) for row in both)
    # PR124-R06: the DuckDB built-ins of the statement stay DuckDB on the fallback engine
    builtins = [b for b in after.function_backends if b.execution.value == "DuckDB built-in"]
    assert builtins, [b.name for b in after.function_backends]
    assert all(b.execution.value == "DuckDB built-in" for b in builtins)
    for row in builtins:
        line = next(line for line in render_markdown(after).splitlines() if f"| {row.name} |" in line)
        assert "DuckDB built-in (measured)" in line and FALLBACK_ROW not in line, line
        part = next(part for part in render_html(after).split("<tr>") if part.startswith(f"<td>{row.name}</td>"))
        assert "<td>DuckDB built-in (measured)</td>" in part and FALLBACK_ROW not in part
    # compare warns about the engine and goes on: same identity
    comparison = compare_profiles(before, after, classify=bindings.classify_results, verify_field=bindings.verify_identity_field)
    assert comparison.refusal is None and comparison.exit_code == EXIT_OK
    engine = [d for d in comparison.warnings if d.area == "engine"]
    # PR124-R07: the flags, the mode, and whatever the two registrations load or shadow differently
    assert [d.field for d in engine][:2] == ["native.fhirpath_cpp", "native.cql_cpp"] and engine[-1].field == "mode"
    assert {d.field for d in engine} <= {"native.fhirpath_cpp", "native.cql_cpp", "mode", "extensions_loaded", "python_preferred_functions"}
    assert all(d.kind == COST for d in engine) and comparison.settings_differ is True
    markdown = render_compare_markdown(comparison)
    assert "WARNING, engine [cost_comparability]: mode differs" in markdown and "|---" in markdown
