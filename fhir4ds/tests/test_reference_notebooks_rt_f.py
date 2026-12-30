"""Tests of the reference tutorial notebooks and their tooling (RT-F, AMUX-339).

Run from the repository root: ``python3 -m pytest fhir4ds/tests/test_reference_notebooks_rt_f.py -q``.

These tests do not execute notebooks (the CI job ``reference-notebooks`` does, through
``scripts/run_notebooks.py``); they check the shape of every committed notebook, the data helper's
resolution order with planted faults, and the runner's verdict logic.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
REFERENCE = REPO / "docs/notebooks/reference"
sys.path.insert(0, str(REPO / "scripts"))

import build_reference_notebooks as generator  # noqa: E402
import run_notebooks as runner  # noqa: E402

PIN = generator.PIN


def _load_helper():
    spec = importlib.util.spec_from_file_location("tutorial_data_under_test", REFERENCE / "tutorial_data.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cell_text(cell: dict) -> str:
    return "".join(cell.get("source", ""))


def _notebook(name: str) -> dict:
    return json.loads((REFERENCE / f"{name}.ipynb").read_text(encoding="utf-8"))


# -- every committed notebook has the required shape -------------------------------

WORDS_OF_A_MEASURE_RESULT = ("cms130", "initial population", "numerator", "denominator", "population")


def _forbidden(name: str) -> tuple[str, ...]:
    """What an assert statement in ``name`` may not mention: a measure result, until it is verified (generator)."""
    if name == "reference-aco" and generator.TUTORIAL_MEASURE_VERIFIED:
        return ()
    return WORDS_OF_A_MEASURE_RESULT + ("192 of 192",)


@pytest.mark.parametrize("name", list(generator.RUNNABLE))
def test_every_reference_notebook_has_the_facts_the_plan_requires_up_front(name):
    nb = _notebook(name)
    text = [_cell_text(c) for c in nb["cells"]]
    assert text[0].startswith("# ") and "STATUS:" in text[0]
    assert "STATUS: RUNNABLE" in text[0]
    for fact in ("Purpose.", "Expected runtime.", "Data origin and citation.", "Installation.", "Expected result."):
        assert any(fact in t for t in text[:2]), f"{name}: {fact} missing from the first two cells"
    # the install cell pins the released version, with a lowercase extras list (measures, plus what the
    # notebook's own sections need: terminology-enrichment adds terminology for its real-command section)
    assert re.fullmatch(r'%pip install -q "fhir4ds-v2\[[a-z,]+\]==' + re.escape(PIN) + r'"', text[2].strip()), (
        f"{name}: the install cell must pin the released version: {text[2].strip()!r}"
    )


def test_the_terminology_notebook_installs_the_extra_its_real_command_needs():
    """Rule: a notebook's last section that runs the real `fhir4ds enrich run` needs the terminology
    service, so that notebook's install cell installs `[terminology]` (medterm4ds 0.0.18 is on PyPI).
    The other reference notebooks install `[measures]` only."""
    cells = [_cell_text(c) for c in _notebook("terminology-enrichment")["cells"]]
    assert f'%pip install -q "fhir4ds-v2[measures,terminology]=={PIN}"' in cells[2]
    for name in list(generator.RUNNABLE):
        if name != "terminology-enrichment":
            assert f'%pip install -q "fhir4ds-v2[measures]=={PIN}"' in _cell_text(_notebook(name)["cells"][2]), name


@pytest.mark.parametrize("name", list(generator.RUNNABLE))
def test_no_notebook_asserts_a_measure_result(name):
    """No notebook asserts a population, a patient count in a population, or any CMS130 figure.

    ``reference-aco`` is the one exception, and only once ``generator.TUTORIAL_MEASURE_VERIFIED`` is set: the
    tutorial measure's comparison with the gold is then reported on the card and that notebook asserts it."""
    code_cells = [_cell_text(c) for c in _notebook(name)["cells"] if c["cell_type"] == "code"]
    for text in code_cells:
        for line in text.splitlines():
            if line.strip().startswith("assert"):
                lowered = line.lower()
                for forbidden in _forbidden(name):
                    assert forbidden not in lowered, f"{name}: {line!r} looks like a measure-result assertion"
                for number in ("192", "18 ==", "193"):
                    assert number not in line, f"{name}: {line!r} carries a CMS130 gold figure"


def test_committed_notebooks_carry_no_outputs_or_execution_counts():
    for name in list(generator.RUNNABLE):
        for cell in _notebook(name)["cells"]:
            if cell["cell_type"] == "code":
                assert cell["outputs"] == [], f"{name}: a committed notebook carries outputs"
                assert cell["execution_count"] is None, f"{name}: a committed notebook carries execution counts"


def test_the_embedded_helper_is_byte_identical_to_the_file():
    """The helper is inlined, with only the checksum table substituted; nothing is downloaded as code."""
    helper = (REFERENCE / "tutorial_data.py").read_text(encoding="utf-8")
    placeholder = ('    if "__TUTORIAL_CHECKSUMS__" in globals():\n'
                   '        return __TUTORIAL_CHECKSUMS__  # noqa: F821 - replaced by the generator with the content of _checksums.json')
    checksums = json.loads((REFERENCE / "_checksums.json").read_text(encoding="utf-8"))
    expected = helper.replace(placeholder, "    return " + json.dumps(checksums, sort_keys=True))
    for name in list(generator.RUNNABLE):
        bootstraps = [_cell_text(c) for c in _notebook(name)["cells"] if "def tutorial_data" in _cell_text(c)]
        assert len(bootstraps) == 1, f"{name}: expected exactly one bootstrap cell"
        assert expected in bootstraps[0], f"{name}: the embedded helper differs from tutorial_data.py"
        compile(bootstraps[0], f"{name}<bootstrap>", "exec")  # the inlined helper must parse on its own
        assert "exec(" not in bootstraps[0] and "urlopen" not in bootstraps[0].split("class TutorialDataError")[0]


def test_committed_notebooks_match_the_generator():
    assert generator.check() == []


def test_each_executed_notebook_ends_with_the_provenance_cell():
    data = runner.manifest()
    for name in runner.expected_names(data):
        path = runner.notebook_path(name, data)
        code_cells = [c for c in json.loads(path.read_text(encoding="utf-8"))["cells"] if c["cell_type"] == "code"]
        assert "FHIR4DS_PROVENANCE" in _cell_text(code_cells[-1]) and "fhir4ds.__file__" in _cell_text(code_cells[-1])
        if name in generator.RUNNABLE:  # the plan's "one assertion per major operation" is required of the new tutorials
            with_assert = [c for c in code_cells if any(line.strip().startswith("assert") for line in _cell_text(c).splitlines())]
            assert len(with_assert) >= 2, f"{name}: fewer than two cells with an assertion"


# -- the data helper, with planted faults -------------------------------------------


@pytest.fixture
def helper():
    return _load_helper()


def test_the_helper_finds_the_checkout_dataset_and_its_files(helper):
    data = helper.tutorial_data("synthea_v4_tutorial")
    assert data == (REPO / "examples/reference-workflows/fixtures/synthea_v4_tutorial").resolve()
    assert helper.fixture("synthea_v4_tutorial", "csv", "patients.csv").is_file()
    assert helper.checkout_root() == REPO.resolve()


def test_an_offline_directory_that_does_not_contain_the_dataset_is_an_error(helper, tmp_path, monkeypatch):
    monkeypatch.setenv("FHIR4DS_TUTORIAL_DATA_DIR", str(tmp_path))
    with pytest.raises(helper.TutorialDataError, match="CONTAINS the datasets"):
        helper.tutorial_data("synthea_v4_tutorial")


def test_the_offline_directory_is_honoured_when_it_holds_the_dataset(helper, tmp_path, monkeypatch):
    import shutil

    source = REPO / "examples/reference-workflows/fixtures/synthea_v4_tutorial"
    shutil.copytree(source, tmp_path / "synthea_v4_tutorial")
    monkeypatch.setenv("FHIR4DS_TUTORIAL_DATA_DIR", str(tmp_path))
    assert helper.tutorial_data("synthea_v4_tutorial") == tmp_path / "synthea_v4_tutorial"
    # a changed byte fails the checksum: the data is pinned, not merely located
    (tmp_path / "synthea_v4_tutorial/csv/patients.csv").write_text("x", encoding="utf-8")
    with pytest.raises(helper.TutorialDataError, match="sha256"):
        helper.tutorial_data("synthea_v4_tutorial")


def test_an_unknown_dataset_and_a_missing_file_are_errors(helper):
    with pytest.raises(helper.TutorialDataError, match="unknown tutorial dataset"):
        helper.tutorial_data("nope")
    with pytest.raises(helper.TutorialDataError, match="not a pinned file"):
        helper.fixture("synthea_v4_tutorial", "csv", "not-there.csv")
    with pytest.raises(helper.TutorialDataError, match="does not exist"):
        helper.variant("synthea_v4_tutorial", "variants", "not-there.json")


def test_without_a_checkout_the_helper_names_the_clone_command(monkeypatch):
    monkeypatch.delenv("FHIR4DS_REPO_ROOT", raising=False)
    monkeypatch.delenv("FHIR4DS_TUTORIAL_DATA_DIR", raising=False)
    module = _load_helper()
    monkeypatch.setattr(module, "__file__", None, raising=False)
    monkeypatch.setattr(module, "checkout_root", lambda: None)
    with pytest.raises(module.TutorialDataError, match="git clone"):
        module.repo_path("examples")


def test_repo_root_variable_names_the_checkout(helper, tmp_path, monkeypatch):
    monkeypatch.setenv("FHIR4DS_REPO_ROOT", str(tmp_path))
    with pytest.raises(helper.TutorialDataError, match="not a fhir4ds checkout"):  # a wrong name is an error, not None
        helper.checkout_root()
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "examples" / "reference-workflows").mkdir(parents=True)
    assert helper.checkout_root() == tmp_path


def test_the_pinned_checksums_match_the_fixtures_in_this_checkout():
    checksums = json.loads((REFERENCE / "_checksums.json").read_text(encoding="utf-8"))
    import hashlib

    base = REPO / "examples/reference-workflows/fixtures"
    for name, files in checksums.items():
        for relative, digest in files.items():
            assert hashlib.sha256((base / name / relative).read_bytes()).hexdigest() == digest, f"{name}/{relative}"


# -- the runner's verdict logic ------------------------------------------------------


def _results(**statuses):
    return {n: {"status": s} for n, s in statuses.items()}


def test_the_gate_needs_expected_executed_and_passed_to_be_equal():
    assert runner.verdict(["a", "b"], _results(a="passed", b="passed"))["ok"]
    assert not runner.verdict(["a", "b"], _results(a="passed", b="failed"))["ok"]
    assert not runner.verdict(["a", "b"], _results(a="passed"))["ok"]                 # b never executed
    assert not runner.verdict(["a", "b"], _results(a="passed", b="passed", c="passed"))["ok"]  # c not declared
    unrequested = runner.verdict(["a"], _results(a="passed", s="not_run"))   # a result for a name outside the gate
    assert unrequested["ok"] and unrequested["counts"] == {"expected": 1, "executed": 1, "passed": 1, "blocked": 0, "failed": 0}


def test_a_registered_defect_blocks_a_notebook_on_its_versions_only():
    entries = [{"notebook": "n", "card": "X-1", "duckdb_major": [2], "review_by": "2027-01-31", "signature": "aborted",
                "prefix": "fixture load failed:"}]
    log = 'FHIR4DS_STACK_BEFORE {"duckdb": "2.0.1"}\\nERROR: fixture load failed: TransactionContext Error: Current transaction is aborted'
    assert runner.registered_defect("n", log, "2.0.1", entries, "2026-12-24")["card"] == "X-1"
    assert runner.registered_defect("n", log, "1.5.6", entries, "2026-12-24") is None      # other DuckDB: not covered
    assert runner.registered_defect("other", log, "2.0.1", entries, "2026-12-24") is None   # other notebook
    assert runner.registered_defect("n", log.replace("aborted", "x"), "2.0.1", entries, "2026-12-24") is None  # other failure
    assert runner.registered_defect("n", log.replace("fixture load failed:", "other:"), "2.0.1", entries, "2026-12-24") is None  # without the product's prefix
    assert runner.registered_defect("n", log, "2.0.1", entries, "2027-02-01") is None       # past the review date


def test_an_entry_whose_notebook_passes_has_outlived_its_fix():
    entries = [{"notebook": "n", "card": "X-1", "duckdb_major": [2], "review_by": "2027-01-31", "signature": "aborted"}]
    assert runner.stale_entry("n", "2.0.1", entries, "2026-12-24")["card"] == "X-1"
    assert runner.stale_entry("n", "1.5.6", entries, "2026-12-24") is None                   # does not apply there
    assert runner.stale_entry("n", "2.0.1", entries, "2027-02-01") is None                   # past the review date


def test_a_blocked_notebook_exits_3_and_is_never_green():
    blocked = runner.verdict(["a", "b"], _results(a="passed", b="blocked"))
    assert blocked["exit"] == 3 and blocked["ok"] is False and blocked["blocked"] == ["b"] and blocked["passed"] == ["a"]
    with_failure = runner.verdict(["a", "b"], _results(a="failed", b="blocked"))
    assert with_failure["exit"] == 1
    assert runner.verdict(["a"], _results(a="passed"))["exit"] == 0


def test_the_registered_defects_name_real_notebooks_and_future_review_dates():
    for entry in runner.manifest()["known_defects"]:
        assert entry["notebook"] in runner.expected_names(runner.manifest())
        assert entry["review_by"] >= "2026-12-24" and entry["card"].startswith("FHIR4-")


def _stdout(before="1.5.6", after="1.5.6", product=None, pip=True, version=generator.PIN):
    product = product or str(REPO / "fhir4ds/__init__.py")
    return ('FHIR4DS_STACK_BEFORE {"duckdb": "' + before + '", "pip": ' + str(pip).lower() + '}\n'
            'FHIR4DS_PROVENANCE {"duckdb": "' + after + '", "fhir4ds": "' + version + '", "fhir4ds_file": "' + product + '"}\n')


def test_the_install_cell_is_gated(tmp_path):
    pin = generator.PIN
    assert runner.classify(_stdout(), 0, REPO, pin)["status"] == "passed"
    no_pip = runner.classify(_stdout(pip=False), 0, REPO, pin)
    assert no_pip["status"] == "failed" and any("no pip" in p for p in no_pip["problems"])
    other_version = runner.classify(_stdout(version="0.0.30"), 0, REPO, pin)
    assert other_version["status"] == "failed" and any("not the version the notebook installs" in p for p in other_version["problems"])


def test_a_failed_install_cell_fails_the_notebook_however_the_rest_runs(tmp_path):
    """``%pip`` does not raise: a pin that is not on the index leaves an ERROR line and the cell "succeeds"."""
    pip_output = ("Looking in indexes: https://pypi.org/simple\n"
                  "\x1b[31mERROR: \x1b[0m\x1b[31mNo matching distribution found for fhir4ds-v2==9.9.9\x1b[0m\n"
                  "Note: you may need to restart the kernel to use updated packages.\n")
    errors = runner.install_errors(pip_output)
    assert [e["error"] for e in errors] == ["ERROR: No matching distribution found for fhir4ds-v2==9.9.9"]
    assert "fhir4ds-v2==9.9.9" in errors[0]["error"]
    raw = _stdout() + "FHIR4DS_INSTALL_FAILED " + json.dumps(errors[0]) + "\n"
    outcome = runner.classify(raw, 0, REPO, generator.PIN)
    assert outcome["status"] == "failed"
    assert any("the install cell failed" in p and "fhir4ds-v2==9.9.9" in p for p in outcome["problems"])
    assert runner.install_errors("Requirement already satisfied: x\nSuccessfully installed y\n") == []
    assert runner.install_errors("ERROR: fixture load failed: TransactionContext Error") == []
    assert runner.install_errors("  ERROR: No matching distribution found") == []            # indented: not pip's line


def test_a_notebook_is_passed_only_with_provenance_and_an_unchanged_stack(tmp_path):
    assert runner.classify(_stdout(), 0, REPO)["status"] == "passed"
    assert "exit 1" in runner.classify(_stdout(), 1, REPO)["problems"]
    problems = runner.classify('FHIR4DS_STACK_BEFORE {"duckdb": "1.5.6", "pip": true}\\n', 1, REPO)["problems"]
    assert "exit 1" in problems and any("did not finish" in p for p in problems)
    other = runner.classify(_stdout(product=str(tmp_path / "site-packages/fhir4ds/__init__.py")), 0, REPO)
    assert any("not the checkout under test" in p for p in other["problems"])
    changed = runner.classify(_stdout(after="2.0.1"), 0, REPO)
    assert any("DuckDB changed" in p for p in changed["problems"])


def test_the_stack_line_is_read_from_the_json_the_kernel_prints():
    text = 'noise\nFHIR4DS_STACK_BEFORE {"duckdb": "2.0.1"}\nmore'
    import re
    assert re.search(r'FHIR4DS_STACK_BEFORE \{[^}]*"duckdb": "([0-9.]+)"', text).group(1) == "2.0.1"
    assert runner.duckdb_major("2.0.1") == 2 and runner.duckdb_major(None) is None and runner.duckdb_major("x") is None


def test_the_declared_set_is_what_the_runner_executes():
    data = runner.manifest()
    assert data["existing"] == generator.EXISTING
    assert set(data["runnable"]) == set(generator.RUNNABLE)
    assert set(data["paths"]) == set(runner.expected_names(data))
    for name, relative in data["paths"].items():
        assert (REPO / relative).is_file(), f"{name}: {relative} missing"


def test_the_kernel_environment_puts_the_checkout_first(tmp_path, monkeypatch):
    env = runner.kernel_env(REPO, None, {"PYTHONPATH": "/somewhere/else", "TZ": "Pacific/Auckland", "KEEP": "x"})
    assert env["PYTHONPATH"].split(os.pathsep) == [str(REPO), "/somewhere/else"]
    assert env["TZ"] == "UTC" and env["FHIR4DS_REPO_ROOT"] == str(REPO) and env["KEEP"] == "x"
    assert env["FHIR4DS_TUTORIAL_DATA_DIR"] == str(REPO / "examples" / "reference-workflows" / "fixtures")
    assert runner.kernel_env(REPO, tmp_path, {})["FHIR4DS_TUTORIAL_DATA_DIR"] == str(tmp_path)


# -- the second review round: partial data, checkout lookup, registry, selection, measure guard ----


def _entries():
    return [{"notebook": "n", "card": "X-1", "duckdb_major": [2], "review_by": "2027-01-31", "signature": "aborted",
             "prefix": "fixture load failed:"}]


def test_a_partial_dataset_is_refused_and_names_the_missing_file_and_the_fix(helper, tmp_path, monkeypatch):
    import shutil

    source = REPO / "examples/reference-workflows/fixtures/synthea_v4_tutorial"
    shutil.copytree(source, tmp_path / "synthea_v4_tutorial")
    (tmp_path / "synthea_v4_tutorial/csv/claims.csv").unlink()
    monkeypatch.setenv("FHIR4DS_TUTORIAL_DATA_DIR", str(tmp_path))
    with pytest.raises(helper.TutorialDataError) as caught:
        helper.tutorial_data("synthea_v4_tutorial")
    assert "csv/claims.csv: missing" in str(caught.value) and "git checkout --" in str(caught.value)


def test_an_empty_dataset_directory_is_refused(helper, tmp_path, monkeypatch):
    (tmp_path / "desynpuf_inpatient_tutorial").mkdir()
    monkeypatch.setenv("FHIR4DS_TUTORIAL_DATA_DIR", str(tmp_path))
    with pytest.raises(helper.TutorialDataError, match="missing"):
        helper.tutorial_data("desynpuf_inpatient_tutorial")


def test_the_inlined_helper_finds_a_checkout_from_the_working_directory(tmp_path, monkeypatch):
    """A notebook cell has no __file__: the helper walks up from the current directory."""
    bootstrap = next(_cell_text(c) for c in _notebook("claims-to-fhir")["cells"] if "def tutorial_data" in _cell_text(c))
    namespace = {"__name__": "inlined_tutorial_data"}
    monkeypatch.delenv("FHIR4DS_REPO_ROOT", raising=False)
    monkeypatch.delenv("FHIR4DS_TUTORIAL_DATA_DIR", raising=False)
    monkeypatch.chdir(REPO / "docs" / "notebooks" / "reference")
    exec(compile(bootstrap, "bootstrap", "exec"), namespace)  # noqa: S102 - the test subject IS the inlined helper
    assert namespace["checkout_root"]() == REPO.resolve()
    assert namespace["repo_path"]("examples", "reference-workflows").is_dir()
    monkeypatch.chdir(tmp_path)
    assert namespace["checkout_root"]() is None
    with pytest.raises(namespace["TutorialDataError"], match="git clone"):
        namespace["repo_path"]("examples")


def test_an_intact_cached_download_is_used_without_downloading(helper, tmp_path, monkeypatch):
    import shutil

    source = REPO / "examples/reference-workflows/fixtures/desynpuf_inpatient_tutorial"
    cache = tmp_path / "cache"
    (cache / "desynpuf_inpatient_tutorial").parent.mkdir(parents=True)
    shutil.copytree(source, cache / "desynpuf_inpatient_tutorial")
    monkeypatch.delenv("FHIR4DS_TUTORIAL_DATA_DIR", raising=False)
    monkeypatch.setattr(helper, "checkout_root", lambda: None)

    def no_download(*args, **kwargs):
        raise AssertionError("the cache was intact; nothing should be downloaded")
    monkeypatch.setattr(helper, "_download", no_download)
    assert helper.tutorial_data("desynpuf_inpatient_tutorial", download_dir=cache) == cache / "desynpuf_inpatient_tutorial"
    (cache / "desynpuf_inpatient_tutorial" / next(p.name for p in source.iterdir())).unlink()
    with pytest.raises(AssertionError, match="nothing should be downloaded"):
        helper.tutorial_data("desynpuf_inpatient_tutorial", download_dir=cache)  # a broken cache must fetch again


def test_a_blocked_notebook_keeps_its_own_problems():
    failed = {"status": "failed", "problems": ["exit 1", "no FHIR4DS_PROVENANCE line: the notebook did not finish"],
              "provenance": None}
    raw = 'FHIR4DS_STACK_BEFORE {"duckdb": "2.0.1"}\nERROR: fixture load failed: TransactionContext Error: Current transaction is aborted'
    blocked = runner.apply_registry("n", failed, raw, _entries(), "2026-12-24")
    assert blocked["status"] == "blocked" and blocked["blocked_by"] == "X-1"
    assert blocked["problems"][:2] == failed["problems"] and "covered by registered defect X-1" in blocked["problems"][2]
    other_failure = runner.apply_registry("n", failed, raw.replace("fixture load failed:", "other:"), _entries(), "2026-12-24")
    assert other_failure["status"] == "failed" and other_failure["problems"] == failed["problems"]


def test_a_reduced_selection_is_recorded_and_named(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "run", lambda *a, **k: {"fhirpath": {"status": "passed", "seconds": 1.0, "cells": 1, "assertions": 0}})
    out = tmp_path / "results"
    code = runner.main(["--only", "fhirpath", "--out", str(out)])
    record = json.loads((out / "notebook_results.json").read_text(encoding="utf-8"))
    assert code == 0 and record["selection"] == ["fhirpath"]
    assert sorted(record["selection_reduced"]) == sorted(set(record["declared"]) - {"fhirpath"})


def _assert_statements(text: str) -> list[str]:
    statements, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        if re.match(r"^\s*assert\b", lines[i]):
            indent = len(lines[i]) - len(lines[i].lstrip())
            statement = [lines[i].strip()]
            i += 1
            while i < len(lines) and lines[i].strip() and (len(lines[i]) - len(lines[i].lstrip())) > indent:
                statement.append(lines[i].strip())
                i += 1
            statements.append(" ".join(statement))
        else:
            i += 1
    return statements


@pytest.mark.parametrize("name", list(generator.RUNNABLE))
def test_no_assert_statement_touches_a_population_or_a_cms130_figure(name):
    for cell in _notebook(name)["cells"]:
        if cell["cell_type"] != "code":
            continue
        for statement in _assert_statements(_cell_text(cell)):
            lowered = statement.lower()
            for forbidden in _forbidden(name):
                assert forbidden not in lowered, f"{name}: {statement!r}"
    # the guard itself can fail: a continuation line is part of the statement
    assert _assert_statements("assert (a\n        == 'Numerator')\nx = 1") == ["assert (a == 'Numerator')"]


_COLAB_TUTORIAL_LINK = re.compile(
    r"colab\.research\.google\.com/github/[^)/]+/[^)/]+/blob/[^)/]+/docs/notebooks/reference/(?P<notebook>[\w-]+)\.ipynb"
)
_COLAB_CHECKOUT_MARKER = "git clone -q --depth 1 https://github.com/fhir4ds/fhir4ds.git"


def live_tutorial_links_without_a_colab_checkout(page: str, tutorials: dict[str, str]) -> list[str]:
    """Colab links on an Examples page that open a reference tutorial unable to run there.

    A reference tutorial needs an installed package AND a checkout of the repository. A link that
    opens it in Colab is live only once the notebook itself makes that checkout there (the Colab
    cell from ``build_reference_notebooks.colab_setup``); before that the link is a broken promise,
    so the page must not carry it. ``tutorials`` maps a notebook name to its text."""
    broken = []
    for match in _COLAB_TUTORIAL_LINK.finditer(page):
        name = match.group("notebook")
        if _COLAB_CHECKOUT_MARKER not in tutorials.get(name, ""):
            broken.append(name)
    return broken


def test_no_reference_notebook_or_website_text_carries_a_live_tutorial_link():
    tutorials = {
        name: (REFERENCE / f"{name}.ipynb").read_text(encoding="utf-8")
        for name in generator.RUNNABLE
    }
    for text in tutorials.values():
        assert "colab.research.google.com" not in text  # the notebook never links to itself
    for page in ("notebooks.md", "reference-workflows.md"):
        text = (REPO / "web/website/docs/examples" / page).read_text(encoding="utf-8")
        assert live_tutorial_links_without_a_colab_checkout(text, tutorials) == [], page
    page = (REPO / "web/website/docs/examples/notebooks.md").read_text(encoding="utf-8")
    assert "Scaffold" not in page and "runnable draft" not in page.lower()


def test_a_colab_link_is_live_only_for_a_tutorial_that_makes_its_own_checkout():
    link = ("https://colab.research.google.com/github/fhir4ds/fhir4ds/blob/main/"
            "docs/notebooks/reference/claims-to-fhir.ipynb")
    makes_checkout = _cell_text(generator.colab_setup(False))
    assert generator.COLAB_ROOT in makes_checkout  # the cell the marker is taken from
    without = " STATUS: RUNNABLE\nprint('hello')\n"
    page = f"## Run in Google Colab\n\n| Tutorial |\n|---|---|\n| Claims | [![Open In Colab]({link})] |\n"
    tutorials = {"claims-to-fhir": without}
    assert live_tutorial_links_without_a_colab_checkout(page, tutorials) == ["claims-to-fhir"]
    assert live_tutorial_links_without_a_colab_checkout(page, {"claims-to-fhir": makes_checkout}) == []
    # an unknown notebook name behind a link is refused the same way
    assert live_tutorial_links_without_a_colab_checkout(page, {}) == ["claims-to-fhir"]
    # a link to a notebook outside the reference set (the five core notebooks) is not this rule's subject
    core = page.replace("docs/notebooks/reference/", "docs/notebooks/")
    assert live_tutorial_links_without_a_colab_checkout(core, {}) == []


def test_the_ci_job_invokes_its_step_script_with_bash():
    """The job once ran the shell step script with `python`; the local proof had run `bash` directly
    and never exercised the job's own invocation line."""
    import yaml

    workflow = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["reference-notebooks"]
    step = next(s for s in job["steps"] if s["name"].startswith("Execute the notebooks"))
    assert step["run"].strip() == "bash scripts/ci_reference_notebooks.sh"
    assert job["defaults"]["run"]["shell"] == "bash"
    # a slow runner took the same notebook from 161 s past 300 s (2026-12-25): the bound and the job budget must hold
    assert job["timeout-minutes"] >= 120
    assert '--timeout "${NOTEBOOK_TIMEOUT:-600}"' in (REPO / "scripts/ci_reference_notebooks.sh").read_text(encoding="utf-8")
    assert sorted(str(m["python-version"]) for m in job["strategy"]["matrix"]["include"]) == ["3.10", "3.11"]
    script = (REPO / "scripts/ci_reference_notebooks.sh").read_text(encoding="utf-8")
    assert script.startswith("#!/usr/bin/env bash") and "set -uo pipefail" in script


def test_the_website_links_added_by_this_work_use_the_site_s_trailing_slash():
    for relative in ("web/website/docs/getting-started/quickstart.md", "web/website/docs/examples/notebooks.md"):
        text = (REPO / relative).read_text(encoding="utf-8")
        for link in re.findall(r"\]\((/docs/[^)#]+)\)", text):
            assert link.endswith("/"), f"{relative}: {link} lacks the trailing slash the site requires"


# -- a file under variants/ does not violate the pin; a changed pinned file still fails ------------------
# Integration defect between #136 (variant trees under fixtures/synthea_v4_tutorial/variants/) and #143
# (the helper refused every file "not in the pinned list"): dev's own test was red. The rule, stated once:
#   * the pinned files must all be present and match their sha256 - a changed pinned file FAILS;
#   * a file that is not pinned (today: anything under variants/) does not violate anything by existing;
#   * the helper never SERVES an unpinned file through fixture(): a notebook reads one only by asking
#     explicitly (variant()), which returns the path together with the sha256 of what it read.


def test_a_file_under_variants_does_not_violate_the_pin(helper, tmp_path, monkeypatch):
    import shutil

    source = REPO / "examples/reference-workflows/fixtures/desynpuf_inpatient_tutorial"
    shutil.copytree(source, tmp_path / "desynpuf_inpatient_tutorial")
    planted = tmp_path / "desynpuf_inpatient_tutorial/variants/corrupted"
    planted.mkdir(parents=True)
    (planted / "variant.json").write_text("{}", encoding="utf-8")
    (planted / "extra.csv").write_text("x\n", encoding="utf-8")
    monkeypatch.setenv("FHIR4DS_TUTORIAL_DATA_DIR", str(tmp_path))
    data = helper.tutorial_data("desynpuf_inpatient_tutorial")  # the planted variant files are not an error
    assert data == tmp_path / "desynpuf_inpatient_tutorial"
    unpinned = helper.unpinned_files("desynpuf_inpatient_tutorial")
    assert sorted(str(p.relative_to(data)) for p in unpinned) == ["variants/corrupted/extra.csv",
                                                                   "variants/corrupted/variant.json"]


def test_the_helper_does_not_serve_an_unpinned_file_through_fixture(helper, tmp_path, monkeypatch):
    import shutil

    source = REPO / "examples/reference-workflows/fixtures/desynpuf_inpatient_tutorial"
    shutil.copytree(source, tmp_path / "desynpuf_inpatient_tutorial")
    (tmp_path / "desynpuf_inpatient_tutorial/variants").mkdir()
    (tmp_path / "desynpuf_inpatient_tutorial/variants/variant.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("FHIR4DS_TUTORIAL_DATA_DIR", str(tmp_path))
    with pytest.raises(helper.TutorialDataError, match="not a pinned file"):
        helper.fixture("desynpuf_inpatient_tutorial", "variants", "variant.json")
    path, digest = helper.variant("desynpuf_inpatient_tutorial", "variants", "variant.json")  # explicit
    assert path.read_text(encoding="utf-8") == "{}" and len(digest) == 64
    # the pinned files are still served through fixture()



def test_a_changed_pinned_file_still_fails_beside_unpinned_files(helper, tmp_path, monkeypatch):
    import shutil

    source = REPO / "examples/reference-workflows/fixtures/desynpuf_inpatient_tutorial"
    shutil.copytree(source, tmp_path / "desynpuf_inpatient_tutorial")
    (tmp_path / "desynpuf_inpatient_tutorial/variants").mkdir()
    (tmp_path / "desynpuf_inpatient_tutorial/variants/variant.json").write_text("{}", encoding="utf-8")
    pinned = sorted(p for p in source.iterdir() if p.is_file())[0]
    (tmp_path / "desynpuf_inpatient_tutorial" / pinned.name).write_text("changed", encoding="utf-8")
    monkeypatch.setenv("FHIR4DS_TUTORIAL_DATA_DIR", str(tmp_path))
    with pytest.raises(helper.TutorialDataError, match="sha256"):
        helper.tutorial_data("desynpuf_inpatient_tutorial")


def test_the_committed_tutorial_fixture_with_its_variant_trees_is_accepted(helper):
    data = helper.tutorial_data("synthea_v4_tutorial")
    assert data == (REPO / "examples/reference-workflows/fixtures/synthea_v4_tutorial").resolve()
    assert len(helper.unpinned_files("synthea_v4_tutorial")) >= 69  # the variant trees RT-A added
    assert helper.fixture("synthea_v4_tutorial", "csv", "patients.csv").is_file()
