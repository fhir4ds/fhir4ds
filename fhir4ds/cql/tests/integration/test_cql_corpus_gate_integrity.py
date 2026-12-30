"""Gate-integrity tests for the official CQL conformance runner (FHIR4-45).

The CQL gate could report a PASS while testing NOTHING. Three defects stacked:

1. ``fhir4ds/cql/tests/official/cql-tests`` was a gitlink with no
   ``.gitmodules`` entry, so a fresh CI checkout or ``git worktree add``
   materialised an EMPTY directory.
2. ``run_cql.py::main`` printed "Error: CQL tests directory not found" and
   then ``return``-ed, i.e. exited **0**, leaving the previously committed
   ``conformance/reports/cql_report.json`` untouched.
3. ``run_all.py`` discarded the child's exit status and summarised whatever
   report was on disk, so those stale numbers were reported as a pass.

These tests pin the corrected contract at both layers:

* ``run_cql.main()`` returns a NON-ZERO exit code when the corpus is absent,
  empty, or materially incomplete, and the stale report can no longer be read
  as a pass (it is replaced by an explicit integrity-failure report).
* ``run_all.run_script()`` reports a child that failed, and also a child that
  exited 0 *without rewriting its report* (the stale-read pattern that
  AGENTS.md records once reporting a stale DQM report as 47/47).

Every test here is fast: the failure paths return before DuckDB is touched,
and the single success path runs a one-test synthetic corpus.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "conformance" / "scripts"
RUN_CQL_PATH = SCRIPTS_DIR / "run_cql.py"
RUN_ALL_PATH = SCRIPTS_DIR / "run_all.py"


def _load(path: Path, name: str):
    """Import a conformance script by path (they are not a package)."""
    if str(SCRIPTS_DIR) not in sys.path:
        # Appended, not inserted: the runners import their sibling
        # conformance_log module and appending cannot shadow anything.
        sys.path.append(str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_cql = _load(RUN_CQL_PATH, "fhir4ds_conformance_run_cql_fhir4_45")
run_all = _load(RUN_ALL_PATH, "fhir4ds_conformance_run_all_fhir4_45")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

ONE_TEST_XML = """<?xml version="1.0" encoding="UTF-8"?>
<tests xmlns="http://hl7.org/fhirpath/tests" name="Synthetic" version="1.0">
    <group name="Arithmetic">
        <test name="OnePlusOne">
            <expression>1 + 1</expression>
            <output>2</output>
        </test>
    </group>
</tests>
"""


def _write_corpus(corpus_dir: Path, files: int = 1) -> Path:
    corpus_dir.mkdir(parents=True, exist_ok=True)
    for index in range(files):
        (corpus_dir / f"Synthetic{index}.xml").write_text(ONE_TEST_XML, encoding="utf-8")
    return corpus_dir


def _write_manifest(path: Path, xml_files: int, tests: int, pin: str = "0" * 40) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "upstream": "https://github.com/cqframework/cql-tests",
                "pin": pin,
                "xml_file_count": xml_files,
                "test_count": tests,
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture()
def cql_env(tmp_path, monkeypatch):
    """Point the CQL runner at temp corpus/report/manifest paths."""
    corpus = tmp_path / "corpus"
    report = tmp_path / "reports" / "cql_report.json"
    manifest = tmp_path / "corpus_manifest.json"
    monkeypatch.setenv("FHIR4DS_CQL_TESTS_DIR", str(corpus))
    monkeypatch.setenv("FHIR4DS_CQL_REPORT", str(report))
    monkeypatch.setenv("FHIR4DS_CQL_MANIFEST", str(manifest))
    # The shared conformance log must never be touched by a unit test.
    monkeypatch.setenv("FHIR4DS_CONFORMANCE_LOG", str(tmp_path / "conformance.log"))
    return corpus, report, manifest


def _seed_stale_pass(report: Path) -> None:
    """Write a report that looks like a 100% pass from a previous run."""
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps(
            {
                "CqlArithmeticFunctionsTest.xml": {
                    "tests": [{"name": "StaleCell", "result": {"passed": True}}]
                }
            }
        ),
        encoding="utf-8",
    )


def _passed_through(report: Path) -> tuple[int, int]:
    """(passed, total) as run_all.get_summary would count them."""
    data = json.loads(report.read_text(encoding="utf-8"))
    passed = total = 0
    for suite in data.values():
        for test in suite.get("tests", []):
            total += 1
            if test.get("result", {}).get("passed"):
                passed += 1
    return passed, total


# ---------------------------------------------------------------------------
# run_cql: corpus absent / empty / partial / normal
# ---------------------------------------------------------------------------


def test_absent_corpus_exits_nonzero_and_cannot_leave_stale_pass(cql_env):
    """FHIR4-45 (a): a missing corpus is a loud failure, not exit 0."""
    _corpus, report, manifest = cql_env
    _write_manifest(manifest, xml_files=16, tests=2043)
    _seed_stale_pass(report)

    exit_code = run_cql.main([])

    assert exit_code != 0, "absent corpus must not exit 0 (silent pass)"
    assert report.exists(), "the stale report must be replaced, not left in place"
    passed, total = _passed_through(report)
    assert passed == 0, f"stale passing cells survived: {passed}/{total}"
    assert total > 0, "an explicit failure report must be readable by run_all"


def test_absent_corpus_message_names_the_remedy(cql_env, capsys):
    """The error must say what to do, not just that something is missing."""
    corpus, _report, manifest = cql_env
    _write_manifest(manifest, xml_files=16, tests=2043)

    run_cql.main([])

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert str(corpus) in output, "the message must name the corpus path"
    lowered = output.lower()
    assert any(
        token in lowered for token in ("git checkout", "git submodule", "re-clone", "clone")
    ), f"the message must name an actionable remedy; got: {output}"


def test_empty_corpus_is_a_failure_not_a_zero_test_pass(cql_env):
    """A present-but-empty corpus silently tests nothing; it must fail too."""
    corpus, report, manifest = cql_env
    corpus.mkdir(parents=True, exist_ok=True)
    _write_manifest(manifest, xml_files=16, tests=2043)
    _seed_stale_pass(report)

    exit_code = run_cql.main([])

    assert exit_code != 0, "an empty corpus must not report a pass"
    passed, total = _passed_through(report)
    assert passed == 0 and total > 0


def test_materially_partial_corpus_is_a_failure(cql_env, capsys):
    """1 of 16 expected files is a partial corpus, not a smaller green gate."""
    corpus, report, manifest = cql_env
    _write_corpus(corpus, files=1)
    _write_manifest(manifest, xml_files=16, tests=2043)
    _seed_stale_pass(report)

    exit_code = run_cql.main([])

    assert exit_code != 0, "a partial corpus must fail rather than shrink the gate"
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "16" in output and "1" in output, f"message must name expected vs found: {output}"
    passed, _total = _passed_through(report)
    assert passed == 0


def test_present_corpus_still_runs_and_rewrites_the_report(cql_env):
    """The normal path keeps working and reports real numbers."""
    corpus, report, manifest = cql_env
    _write_corpus(corpus, files=1)
    _write_manifest(manifest, xml_files=1, tests=1)
    _seed_stale_pass(report)

    exit_code = run_cql.main([])

    assert exit_code == 0, "a present, complete corpus must pass the integrity gate"
    passed, total = _passed_through(report)
    assert (passed, total) == (1, 1), f"expected the synthetic cell to run: {passed}/{total}"
    assert "StaleCell" not in report.read_text(encoding="utf-8")


def test_corpus_manifest_is_the_single_source_of_truth():
    """The shipped manifest must match the shipped vendored corpus."""
    manifest = run_cql.load_manifest()
    assert manifest is not None, "the shipped corpus manifest must exist and parse"
    corpus = run_cql.default_corpus_dir()
    files = sorted(corpus.glob("*.xml"))
    assert files, f"vendored corpus is missing from this checkout: {corpus}"
    assert len(files) == manifest["xml_file_count"], (
        f"manifest pins {manifest['xml_file_count']} XML files, corpus has {len(files)}; "
        "refresh the manifest with the pin"
    )
    # The case count is what the rate is measured over, so a stale count makes
    # the gate's denominator a fiction. Count the way the gate counts (parsed
    # elements only - a `<test>` inside an XML comment is not a test).
    collected = sum(1 for _ in run_cql.iter_corpus_tests(corpus))
    assert collected == manifest["test_count"], (
        f"manifest pins {manifest['test_count']} tests, the gate collects {collected}; "
        "refresh the manifest and CQL_TESTS_README.md with the pin"
    )


# ---------------------------------------------------------------------------
# run_cql: version gating (FHIR4-135 - the versionTo pairing trap)
# ---------------------------------------------------------------------------

_VERSIONED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<tests xmlns="http://hl7.org/fhirpath/tests" name="Synthetic" version="1.0">
    <group name="G">
{cases}
    </group>
</tests>
"""


def _test_cell(name: str, expression: str, output: str, **attrs) -> str:
    rendered = " ".join(f'{k}="{v}"' for k, v in attrs.items())
    prefix = f" {rendered}" if rendered else ""
    return (
        f'        <test name="{name}"{prefix}>\n'
        f"            <expression>{expression}</expression>\n"
        f"            <output>{output}</output>\n"
        f"        </test>"
    )


def _superseded(tmp_path: Path, cells: list[str]) -> dict[str, bool]:
    corpus = tmp_path / "versioned"
    corpus.mkdir()
    (corpus / "Synthetic.xml").write_text(
        _VERSIONED_XML.format(cases="\n".join(cells)), encoding="utf-8"
    )
    return {test.name: test.superseded for test in run_cql.iter_file_tests(corpus / "Synthetic.xml")}


def test_version_to_cap_is_superseded_by_any_later_pin(tmp_path):
    """A cap is superseded by the corpus's replacement, whatever its version.

    FHIR4-135. The corpus declares "this pin is replaced" in TWO spellings:
    ``versionTo="1.5.3"`` + ``version="2.0"`` (upstream #187) and
    ``versionTo="1.5.2"`` + ``version="1.5.3"`` (upstream #184). The gate used
    to accept only a ``2.0`` sibling, so the second pairing left the capped
    cell RUNNING and FAILING forever - a correction upstream shipped reading as
    a permanent red cell here.
    """
    cells = [
        _test_cell("CappedBy2_0", "1 + 1", "2", version="1.0", versionTo="1.5.3"),
        _test_cell("CappedBy2_0Precision", "1 + 1", "2", version="2.0"),
        _test_cell("CappedBy1_5_3", "null !~ null", "false", version="1.0", versionTo="1.5.2"),
        _test_cell("CappedBy1_5_3Now", "null !~ null", "false", version="1.5.3"),
        # A cap whose replacement asserts a DIFFERENT expression is NOT a
        # replacement: the capped cell must keep running.
        _test_cell("UnrelatedCap", "2 + 2", "4", version="1.0", versionTo="1.5.2"),
        _test_cell("SomethingElse", "3 + 3", "6", version="1.5.3"),
        # A cap with no sibling at all keeps running (nothing replaced it).
        _test_cell("LonelyCap", "4 + 4", "8", versionTo="1.3"),
    ]
    superseded = _superseded(tmp_path, cells)

    assert superseded["CappedBy2_0"] is True, "a 2.0 sibling still supersedes (unchanged)"
    assert superseded["CappedBy1_5_3"] is True, (
        "a 1.5.3 sibling supersedes a 1.5.2 cap (upstream #184 pairing)"
    )
    assert superseded["CappedBy2_0Precision"] is False, "the replacement itself always runs"
    assert superseded["CappedBy1_5_3Now"] is False
    assert superseded["UnrelatedCap"] is False, (
        "only a BYTE-IDENTICAL expression counts as a replacement"
    )
    assert superseded["LonelyCap"] is False, "a cap with no sibling has not been replaced"


def test_a_cap_at_or_above_2_0_is_never_superseded_by_a_later_pin(tmp_path):
    """Capping at 2.0+ is "still current", not "replaced"."""
    cells = [
        _test_cell("CappedAt2_0", "1 + 1", "2", version="2.0", versionTo="2.0"),
        _test_cell("CappedAt2_0Future", "1 + 1", "2", version="2.1"),
    ]
    superseded = _superseded(tmp_path, cells)
    assert superseded["CappedAt2_0"] is False
    assert superseded["CappedAt2_0Future"] is False


# ---------------------------------------------------------------------------
# run_cql: the library-shaped cell (tests/testSchema.xsd ``Test``: exactly one of
# <expression> / <library>, results matched by <output name="...">)
# ---------------------------------------------------------------------------

_LIBRARY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<tests xmlns="http://hl7.org/fhirpath/tests" name="SyntheticLib" version="1.0">
    <capability code="arithmetic-operators"/>
    <group name="Overloads" version="1.0">
        <capability code="decimal-precision-and-scale" value="28,8"/>
        <test name="PicksTheDecimalOverload" version="1.0">
            <capability code="system.long"/>
            <library>
                library PicksTheDecimalOverload version '1.0.0'

                define function A(foo Decimal): 'DecimalOverload'

                define output: A(1)
            </library>
            <output name="output">'DecimalOverload'</output>
        </test>
        <test name="RejectsAmbiguousCall" version="1.5">
            <capability code="system.long" value="1"/>
            <library invalid="semantic">
                library RejectsAmbiguousCall version '1.0.0'

                define function A(foo Long): 'LongOverload'
                define function A(foo Decimal): 'DecimalOverload'

                define output: A(1)
            </library>
        </test>
        <test name="TranslatesDespiteSemanticMarker" version="1.0">
            <library invalid="semantic">
                library TranslatesDespiteSemanticMarker version '1.0.0'

                define output: 1 + 1
            </library>
        </test>
    </group>
</tests>
"""


def _library_corpus(corpus_dir: Path) -> Path:
    corpus_dir.mkdir(parents=True, exist_ok=True)
    (corpus_dir / "SyntheticLib.xml").write_text(_LIBRARY_XML, encoding="utf-8")
    return corpus_dir


def test_library_cell_is_translated_whole_and_scored_on_its_named_output(cql_env, capsys):
    """BUGFIX-001. A ``<library>`` cell carries the WHOLE library, not an expression.

    ``testSchema.xsd`` (``Test``): "Use 'library' instead of 'expression' when the
    test requires library-level declarations (e.g. function overloads ...); the
    expected results are then matched to the library's defines via the 'name'
    attribute on 'output'". The gate used to read only ``<expression>`` and
    scored every such cell ``"No expression found"`` before asking the engine.
    """
    corpus, report, manifest = cql_env
    _library_corpus(corpus)
    _write_manifest(manifest, xml_files=1, tests=3)

    assert run_cql.main([]) == 0

    cells = {
        t["name"]: t["result"]
        for t in json.loads(report.read_text(encoding="utf-8"))["SyntheticLib.xml"]["tests"]
    }
    assert cells["PicksTheDecimalOverload"]["passed"] is True, cells
    assert cells["PicksTheDecimalOverload"]["shape"] == "library"
    assert cells["PicksTheDecimalOverload"]["output_name"] == "output"
    # <capability> is declared metadata: recorded on the cell, never a skip.
    assert cells["PicksTheDecimalOverload"]["capabilities"] == [
        {"code": "arithmetic-operators", "value": None},
        {"code": "decimal-precision-and-scale", "value": "28,8"},
        {"code": "system.long", "value": None},
    ]
    # ``invalid="semantic"`` on <library> is "translation error expected", exactly
    # as it is on <expression> (xsd ``Library``/``InvalidType``): the translator
    # rejects the ambiguous call (CQL Developers Guide §Conversion Precedence),
    # so this cell scores a pass on the translation error, with no <output>.
    assert cells["RejectsAmbiguousCall"] == {
        "passed": True,
        "shape": "library",
        "output_name": None,
        "capabilities": [
            {"code": "arithmetic-operators", "value": None},
            {"code": "decimal-precision-and-scale", "value": "28,8"},
            {"code": "system.long", "value": "1"},
        ],
    }
    assert "No expression found" not in capsys.readouterr().out


def test_a_library_marked_semantic_that_translates_is_a_failure(cql_env):
    """``invalid`` is an assertion, not a skip: a library the gate accepts although
    the fixture says it must not translate has to be a red cell."""
    corpus, report, manifest = cql_env
    _library_corpus(corpus)
    _write_manifest(manifest, xml_files=1, tests=3)

    run_cql.main([])

    cells = {
        t["name"]: t["result"]
        for t in json.loads(report.read_text(encoding="utf-8"))["SyntheticLib.xml"]["tests"]
    }
    bad = cells["TranslatesDespiteSemanticMarker"]
    assert bad["passed"] is False
    assert "translation error" in bad["error"]
    assert bad["failure_class"] == run_cql.FAILURE_ASSERTS_STATIC_ERROR


_UNRESOLVED_OUTPUT_LIBRARY = """
                library {name} version '1.0.0'

                define output: 1 + 1
            </library>
            <output name="{output}">2</output>
        </test>
    </group>
</tests>
"""

#: A library that translates; the cell scores the define its ``<output name>``
#: names. With ``output="No such define"`` the fixture is broken (it names a
#: define the library does not have); with ``output="output"`` it is a cell.
_UNRESOLVED_OUTPUT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<tests xmlns="http://hl7.org/fhirpath/tests" name="SyntheticOutput" version="1.0">
    <group name="Outputs">
        <test name="{name}" version="1.0">
            <library{invalid}>""" + _UNRESOLVED_OUTPUT_LIBRARY


def _unresolved_output_corpus(corpus_dir: Path, *, invalid: str, output: str) -> Path:
    name = "SemanticNamesMissingDefine" if invalid else "NamesMissingDefine"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    (corpus_dir / "SyntheticOutput.xml").write_text(
        _UNRESOLVED_OUTPUT_XML.format(name=name, invalid=invalid, output=output),
        encoding="utf-8",
    )
    return corpus_dir


def _only_cell(report: Path) -> dict:
    (body,) = json.loads(report.read_text(encoding="utf-8")).values()
    return body["tests"][0]["result"]


@pytest.mark.parametrize("invalid", ["", ' invalid="semantic"'])
def test_an_output_name_that_names_no_define_is_a_harness_failure(cql_env, invalid):
    """REV-003. ``<output name="...">`` must name a define of the library.

    A name with no matching define is a broken FIXTURE, not a translation error:
    it used to be raised as ``KeyError`` inside the "any error means the expected
    translation error" path, so an ``invalid="semantic"`` library with a typo'd
    output name passed vacuously. Both paths must score it a red cell with its
    own class, whatever ``invalid`` says.
    """
    corpus, report, manifest = cql_env
    _unresolved_output_corpus(corpus, invalid=invalid, output="No such define")
    _write_manifest(manifest, xml_files=1, tests=1)

    run_cql.main([])

    cell = _only_cell(report)
    assert cell["passed"] is False, cell
    assert "No such define" in cell["error"] and "defines: output" in cell["error"]
    assert cell["failure_class"] == run_cql.FAILURE_HARNESS


@pytest.mark.parametrize("invalid", ["", ' invalid="semantic"'])
def test_the_same_library_with_a_resolved_output_name_scores_normally(cql_env, invalid):
    """The control for REV-003: only the output name differs."""
    corpus, report, manifest = cql_env
    _unresolved_output_corpus(corpus, invalid=invalid, output="output")
    _write_manifest(manifest, xml_files=1, tests=1)

    run_cql.main([])

    cell = _only_cell(report)
    if invalid:
        # invalid="semantic" is an assertion: this library translates, so the cell
        # fails on THAT (the fixture's claim), never on the output name.
        assert cell["passed"] is False
        assert cell["failure_class"] == run_cql.FAILURE_ASSERTS_STATIC_ERROR
        assert "No such define" not in cell["error"]
    else:
        assert cell == {"passed": True, "shape": "library", "output_name": "output"}


def test_library_cell_attributes_reach_the_corpus_test(tmp_path):
    """``invalid`` is read from ``<library>`` too, and ``<capability>`` is
    declared metadata recorded on the cell (suite -> group -> test, a later
    ``code`` overriding an earlier one)."""
    tests = {t.name: t for t in run_cql.iter_corpus_tests(_library_corpus(tmp_path / "lib"))}
    picks = tests["PicksTheDecimalOverload"]
    assert picks.is_library is True
    assert picks.output_name == "output"
    assert picks.invalid_kind is None
    assert picks.capabilities == (
        ("arithmetic-operators", None),
        ("decimal-precision-and-scale", "28,8"),
        ("system.long", None),
    )
    rejects = tests["RejectsAmbiguousCall"]
    assert rejects.is_library is True and rejects.output_name is None
    assert rejects.invalid_kind == "semantic"
    assert ("system.long", "1") in rejects.capabilities
    assert tests["TranslatesDespiteSemanticMarker"].invalid_kind == "semantic"
    # The expression shape is unchanged.
    plain = {t.name: t for t in run_cql.iter_corpus_tests(_write_corpus(tmp_path / "expr"))}
    assert plain["OnePlusOne"].is_library is False
    assert plain["OnePlusOne"].output_name is None
    assert plain["OnePlusOne"].capabilities == ()


def test_version_to_superseding_compares_the_item_under_test(tmp_path):
    """For a library-shaped cell the analogue of expression text is the library
    text: a capped library is superseded only by a sibling carrying the SAME
    library at a later version - never by an expression nor by another library."""
    lib = "library X version '1.0' define output: 1 + 1"
    other = "library Y version '1.0' define output: 2 + 2"
    cells = [
        f'<test name="CappedLib" version="1.0" versionTo="1.5.3"><library>{lib}</library></test>',
        f'<test name="ReplacementLib" version="2.0"><library>{lib}</library></test>',
        f'<test name="OtherLib" version="1.0" versionTo="1.5.2"><library>{other} </library>'
        '<output name="output">4</output></test>',
        f'<test name="ExpressionLookalike" version="2.0"><expression>{other}</expression></test>',
    ]
    superseded = _superseded(tmp_path, cells)
    assert superseded["CappedLib"] is True, "the same library at a later version supersedes"
    assert superseded["ReplacementLib"] is False
    assert superseded["OtherLib"] is False, "an expression is not a library's replacement"


# ---------------------------------------------------------------------------
# run_all: child failures and stale reports must reach the master status
# ---------------------------------------------------------------------------

_FAKE_CHILD = """\
import json
import sys
from pathlib import Path

mode = sys.argv[1]
report = Path(sys.argv[2])

if mode == "exit_nonzero":
    print("child exploded")
    sys.exit(3)
elif mode == "stale":
    # Exits 0 without rewriting the report: the stale-read pattern.
    sys.exit(0)
elif mode == "empty":
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({}), encoding="utf-8")
elif mode == "good":
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps({"f.xml": {"tests": [{"name": "c", "result": {"passed": True}}]}}),
        encoding="utf-8",
    )
"""


@pytest.fixture()
def fake_child(tmp_path):
    script = tmp_path / "fake_child.py"
    script.write_text(_FAKE_CHILD, encoding="utf-8")
    return script


def test_run_all_reports_a_child_that_exits_nonzero(fake_child, tmp_path):
    """A crashing child cannot be swallowed into a green summary."""
    report = tmp_path / "report.json"
    outcome = run_all.run_script("Fake", fake_child, report, ("exit_nonzero", str(report)))
    assert outcome.ok is False
    assert "3" in (outcome.reason or ""), outcome.reason


def test_run_all_detects_a_child_that_left_a_stale_report(fake_child, tmp_path):
    """Exit 0 + untouched report is the stale-read bug; it must fail."""
    report = tmp_path / "report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps({"old.xml": {"tests": [{"name": "old", "result": {"passed": True}}]}}),
        encoding="utf-8",
    )

    outcome = run_all.run_script("Fake", fake_child, report, ("stale", str(report)))

    assert outcome.ok is False, "a child that did not rewrite its report must not count as a pass"
    assert "stale" in (outcome.reason or "").lower(), outcome.reason


def test_run_all_rejects_a_suite_that_collected_zero_tests(fake_child, tmp_path):
    """A suite that ran nothing is an infrastructure failure, not 0/0 pass."""
    report = tmp_path / "report.json"
    outcome = run_all.run_script("Fake", fake_child, report, ("empty", str(report)))
    assert outcome.ok is False
    assert "0" in (outcome.reason or "") or "no tests" in (outcome.reason or "").lower()


def test_run_all_accepts_a_healthy_suite(fake_child, tmp_path):
    """The freshness/aggregation guards must not fire on a normal child."""
    report = tmp_path / "report.json"
    outcome = run_all.run_script("Fake", fake_child, report, ("good", str(report)))
    assert outcome.ok is True, outcome.reason


# ---------------------------------------------------------------------------
# Failure attribution: the pass rate must travel with its composition
# ---------------------------------------------------------------------------
# A rate like "2036/2043" says nothing on its own, and the seven cells behind it
# are NOT engine regressions: four are pre-2.0 fixtures run against an engine
# configured for CQL 2.0 semantics, and three carry ``invalid=`` because they
# demand the translator REJECT the call. The runner now derives that attribution
# from the corpus XML (never from a list of test names in code) and prints it
# under the summary. These tests pin both halves: the classifier's rules, and
# that the shipped corpus leaves NOTHING in the unexplained class.


def _corpus_test(**kwargs):
    """A CorpusTest with the classifier's inputs; the XML element is unused."""
    defaults = dict(filename="Synthetic.xml", name="Cell", test_elem=None, superseded=False)
    defaults.update(kwargs)
    return run_cql.CorpusTest(**defaults)


def test_failure_attribution_reads_the_fixture_never_the_test_name():
    """invalid= wins over the version gate; only an explained cell is not a regression."""
    static_error = _corpus_test(invalid_kind="true", fixture_version="1.5")
    semantic = _corpus_test(invalid_kind="semantic", fixture_version="1.0")
    pre_2_0 = _corpus_test(fixture_version="1.4")
    pre_2_0_old = _corpus_test(fixture_version="1.0")
    current = _corpus_test(fixture_version="2.0")
    undeclared = _corpus_test()

    assert run_cql.classify_failure(static_error) == run_cql.FAILURE_ASSERTS_STATIC_ERROR
    assert run_cql.classify_failure(semantic) == run_cql.FAILURE_ASSERTS_STATIC_ERROR
    assert run_cql.classify_failure(pre_2_0) == run_cql.FAILURE_PRE_2_0_FIXTURE
    assert run_cql.classify_failure(pre_2_0_old) == run_cql.FAILURE_PRE_2_0_FIXTURE
    # A 2.0 fixture (or one with no version declaration) has no fixture-level
    # explanation, so it stays loud.
    assert run_cql.classify_failure(current) == run_cql.FAILURE_ORACLE_MISMATCH
    assert run_cql.classify_failure(undeclared) == run_cql.FAILURE_ORACLE_MISMATCH


def test_expression_invalid_marker_reaches_the_corpus_test(tmp_path):
    """The ``invalid=`` attribute lives on <expression>, not on <test>."""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "Synthetic.xml").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<tests xmlns="http://hl7.org/fhirpath/tests" name="Synthetic" version="1.0">
    <group name="Comparison">
        <test name="RejectedCall" version="1.5">
            <expression invalid="true">Tuple { Id : 1 } ~ Tuple { Id : 1, Name : 'John' }</expression>
        </test>
        <test name="VersionedCell" version="1.4">
            <expression>1 + 1</expression>
            <output>2</output>
        </test>
    </group>
</tests>
""",
        encoding="utf-8",
    )
    tests = list(run_cql.iter_corpus_tests(corpus))
    by_name = {t.name: t for t in tests}
    assert by_name["RejectedCall"].invalid_kind == "true"
    assert by_name["RejectedCall"].fixture_version == "1.5"
    assert by_name["VersionedCell"].invalid_kind is None
    assert by_name["VersionedCell"].fixture_version == "1.4"


def test_the_shipped_corpus_has_no_unexplained_failing_cell():
    """The real report's failures must all be attributable to their fixtures.

    This is the guard that keeps the rate honest: a NEW failure (an engine
    regression) would land in ``UNEXPLAINED oracle mismatch`` and fail here
    instead of hiding inside "2036/2043".

    Zero failing cells is the good state and passes; the rule is per cell, so
    it holds whatever the count is.
    """
    report_path = Path("conformance/reports/cql_report.json")
    if not report_path.exists():  # pragma: no cover - env without a gate run
        pytest.skip("no CQL conformance report on disk")
    report = json.loads(report_path.read_text())
    failures = []
    scored = 0
    for filename, body in report.items():
        if filename.startswith("__"):  # corpus-integrity sentinel
            continue
        for test in body.get("tests", []):
            result = test.get("result") or {}
            if result.get("passed") is False:
                failures.append((filename, test["name"], result))
            elif result.get("skipped") is None:
                scored += 1
    # The report must be a real gate run, or the per-cell rule below is vacuous.
    assert scored > 0, "the report holds no scored cell; it is not a gate run"
    for filename, name, result in failures:
        assert result.get("failure_class"), f"{filename}::{name} carries no failure_class"
        assert result["failure_class"] != run_cql.FAILURE_ORACLE_MISMATCH, (
            f"{filename}::{name} is an unexplained failure: {result.get('error')}"
        )


# ---------------------------------------------------------------------------
# run_cql: the upstream-pending ledger (FHIR4-135)
# ---------------------------------------------------------------------------

_FAILING_XML = """<?xml version="1.0" encoding="UTF-8"?>
<tests xmlns="http://hl7.org/fhirpath/tests" name="Synthetic" version="1.0">
    <group name="G">
        <test name="AwaitingUpstream" version="1.0">
            <expression>1 + 1</expression>
            <output>999</output>
        </test>
    </group>
</tests>
"""


def _write_failing_corpus(corpus_dir: Path) -> Path:
    corpus_dir.mkdir(parents=True, exist_ok=True)
    (corpus_dir / "SyntheticPending.xml").write_text(_FAILING_XML, encoding="utf-8")
    return corpus_dir


def test_a_cell_awaiting_an_upstream_fix_is_not_counted_as_an_engine_failure(
    cql_env, monkeypatch, capsys
):
    """The ledger moves a cell out of the rate and says which PR owes the fix.

    The engine answers the CORRECTED value, so the cell cannot pass until the
    fixture is corrected upstream. It is reported, attributed and counted
    separately - the engine's own compliance rate is then over the cells the
    engine owes.
    """
    corpus, report, manifest = cql_env
    _write_failing_corpus(corpus)
    _write_manifest(manifest, xml_files=1, tests=1)
    monkeypatch.setattr(
        run_cql, "UPSTREAM_PENDING_FIXTURES", {("SyntheticPending.xml", "AwaitingUpstream"): "999"}
    )

    assert run_cql.main([]) == 0

    data = json.loads(report.read_text(encoding="utf-8"))
    cell = data["SyntheticPending.xml"]["tests"][0]["result"]
    assert cell["passed"] is False, "the cell still did not pass - the ledger does not fake it"
    assert cell["pending_upstream"] == "999"
    assert "failure_class" in cell, "still attributed, so the report says why"

    out = capsys.readouterr().out
    assert "pending an upstream fixture correction" in out
    assert "#999" in out
    assert "every cell in this run is pending upstream" in out, out


def test_a_ledgered_cell_that_now_passes_fails_the_gate(cql_env, monkeypatch, capsys):
    """ANTI-ROT: the entry must not outlive the fix it waits for.

    If upstream lands the correction (or the entry was wrong), the cell passes and
    the ledger becomes a lie. The gate fails and names the entry to delete, which
    is what makes removing the skip automatic instead of remembered.
    """
    corpus, report, manifest = cql_env
    _write_corpus(corpus, files=1)  # ONE_TEST_XML: 1 + 1 with the RIGHT answer
    _write_manifest(manifest, xml_files=1, tests=1)
    monkeypatch.setattr(
        run_cql, "UPSTREAM_PENDING_FIXTURES", {("Synthetic0.xml", "OnePlusOne"): "999"}
    )

    assert run_cql.main([]) == run_cql.EXIT_LEDGER_STALE
    out = capsys.readouterr().out
    assert "now PASS" in out and "Synthetic0.xml::OnePlusOne" in out, out


def test_a_ledgered_cell_missing_from_the_corpus_fails_the_gate(cql_env, monkeypatch, capsys):
    """A renamed/removed fixture must not stay on the ledger silently."""
    corpus, report, manifest = cql_env
    _write_corpus(corpus, files=1)
    _write_manifest(manifest, xml_files=1, tests=1)
    monkeypatch.setattr(
        run_cql, "UPSTREAM_PENDING_FIXTURES", {("Synthetic0.xml", "RenamedAway"): "999"}
    )

    assert run_cql.main([]) == run_cql.EXIT_LEDGER_STALE
    assert "not failing in this corpus" in capsys.readouterr().out


def test_an_expired_ledger_fails_the_gate(cql_env, monkeypatch, capsys):
    """The claim "upstream still owes this" needs re-verification."""
    corpus, report, manifest = cql_env
    _write_failing_corpus(corpus)
    _write_manifest(manifest, xml_files=1, tests=1)
    monkeypatch.setattr(
        run_cql, "UPSTREAM_PENDING_FIXTURES", {("SyntheticPending.xml", "AwaitingUpstream"): "999"}
    )
    monkeypatch.setattr(run_cql, "UPSTREAM_PENDING_EXPIRY", "2000-01-01")

    assert run_cql.main([]) == run_cql.EXIT_LEDGER_STALE
    assert "expired" in capsys.readouterr().out


def _assert_ledger_names_only_asserted_cells(ledger: dict, corpus: Path) -> None:
    """Every ledger entry must be a real, pre-2.0 cell of ``corpus``.

    Connection-free: it is what makes a ledger auditable without running the
    whole gate, and it fails if a refresh renames or drops a cell.
    """
    import xml.etree.ElementTree as ET

    ns = {"ns": "http://hl7.org/fhirpath/tests"}
    for (filename, test_name), pr in ledger.items():
        path = corpus / filename
        assert path.is_file(), f"{filename} is gone (#{pr})"
        tests = {
            t.get("name"): t for t in ET.parse(path).getroot().findall(".//ns:test", ns)
        }
        assert test_name in tests, f"{test_name} is gone from {filename} (#{pr})"
        version = tests[test_name].get("version")
        assert version and run_cql._version_tuple(version) < run_cql._CQL_VERSION_2_0, (
            f"{filename}::{test_name} (#{pr}) is not a pre-2.0 pin, so it is OUR claim "
            "about CQL 2.0 semantics rather than a fixture awaiting a correction: "
            f"version={version!r}. Do not put an engine disagreement on this ledger."
        )


def test_a_ledger_names_only_cells_its_corpus_still_asserts(tmp_path):
    """The audit rule, exercised on a NON-EMPTY ledger (so it still bites)."""
    corpus = _write_failing_corpus(tmp_path / "corpus")  # AwaitingUpstream, version 1.0
    good = {("SyntheticPending.xml", "AwaitingUpstream"): "999"}
    _assert_ledger_names_only_asserted_cells(good, corpus)

    renamed = tmp_path / "renamed"
    renamed.mkdir()
    # Rewrite only the <test> cell's version: a blanket ``version="1.0"`` replace
    # also rewrites the ``<?xml version="1.0"?>`` declaration, and a libexpat that
    # enforces XML 1.x rejects ``<?xml version="2.0"?>`` with a ParseError
    # (GitHub's hosted Python does; expat 2.4-2.5 tolerate it).
    (renamed / "SyntheticPending.xml").write_text(
        _FAILING_XML.replace(
            '<test name="AwaitingUpstream" version="1.0">',
            '<test name="AwaitingUpstream" version="2.0">',
        ),
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="not a pre-2.0 pin"):
        _assert_ledger_names_only_asserted_cells(good, renamed)
    with pytest.raises(AssertionError, match="is gone"):
        _assert_ledger_names_only_asserted_cells(
            {("SyntheticPending.xml", "RenamedAway"): "999"}, corpus
        )


def test_the_shipped_ledger_names_only_cells_the_corpus_still_asserts():
    """The shipped ledger, audited with the same rule (it may legitimately be empty:
    every entry is deleted the moment its upstream PR lands)."""
    _assert_ledger_names_only_asserted_cells(
        run_cql.UPSTREAM_PENDING_FIXTURES, run_cql.default_corpus_dir()
    )


def test_an_empty_ledger_does_not_trip_the_expiry(cql_env, monkeypatch):
    """The expiry guards a CLAIM ("upstream still owes this"); with no claim there
    is nothing to re-verify, so an empty ledger must let the gate pass."""
    corpus, _report, manifest = cql_env
    _write_corpus(corpus, files=1)
    _write_manifest(manifest, xml_files=1, tests=1)
    monkeypatch.setattr(run_cql, "UPSTREAM_PENDING_FIXTURES", {})
    monkeypatch.setattr(run_cql, "UPSTREAM_PENDING_EXPIRY", "2000-01-01")

    assert run_cql.main([]) == 0


def test_run_all_excludes_upstream_pending_cells_from_the_master_total():
    """The master tally must not report a pending cell as a compliance gap."""
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        json.dump(
            {
                "f.xml": {
                    "tests": [
                        {"name": "A", "result": {"passed": True}},
                        {"name": "B", "result": {"passed": False}},
                        {"name": "Pending", "result": {"passed": False, "pending_upstream": "183"}},
                    ]
                }
            },
            handle,
        )
        path = handle.name
    try:
        passed, total, rate = run_all.get_summary(path)
    finally:
        Path(path).unlink()
    assert (passed, total) == (1, 2), "the pending cell leaves BOTH sides of the ratio"
    assert rate == 50.0
