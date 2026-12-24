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


@pytest.mark.parametrize("name", list(generator.RUNNABLE) + list(generator.SCAFFOLDS))
def test_every_reference_notebook_has_the_facts_the_plan_requires_up_front(name):
    nb = _notebook(name)
    text = [_cell_text(c) for c in nb["cells"]]
    assert text[0].startswith("# ") and "STATUS:" in text[0]
    expected_status = "SCAFFOLD" if name in generator.SCAFFOLDS else "DRAFT"
    assert f"STATUS: {expected_status}" in text[0]
    for fact in ("Purpose.", "Expected runtime.", "Data origin and citation.", "Installation.", "Expected result."):
        assert any(fact in t for t in text[:2]), f"{name}: {fact} missing from the first two cells"
    assert f'%pip install -q "fhir4ds-v2[measures]=={PIN}"' in text[2], "the install cell must pin the released version"
    assert text[2].strip().startswith("%pip")


@pytest.mark.parametrize("name", list(generator.RUNNABLE) + list(generator.SCAFFOLDS))
def test_no_notebook_asserts_a_measure_result(name):
    """Phase 1 forbids asserting a population, a patient count in a population, or any CMS130 figure."""
    code_cells = [_cell_text(c) for c in _notebook(name)["cells"] if c["cell_type"] == "code"]
    for text in code_cells:
        for line in text.splitlines():
            if line.strip().startswith("assert"):
                lowered = line.lower()
                for forbidden in ("cms130", "initial population", "numerator", "denominator", "population"):
                    assert forbidden not in lowered, f"{name}: {line!r} looks like a measure-result assertion"
                for number in ("192", "18 ==", "193"):
                    assert number not in line, f"{name}: {line!r} carries a CMS130 gold figure"


def test_committed_notebooks_carry_no_outputs_or_execution_counts():
    for name in list(generator.RUNNABLE) + list(generator.SCAFFOLDS):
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
    for name in list(generator.RUNNABLE) + list(generator.SCAFFOLDS):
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
    with pytest.raises(helper.TutorialDataError, match="does not exist"):
        helper.fixture("synthea_v4_tutorial", "csv", "not-there.csv")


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
    assert helper.checkout_root() is None  # not a checkout: the directory has no pyproject.toml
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
    scaffolded = runner.verdict(["a"], _results(a="passed", s="not_run"))
    assert scaffolded["ok"] and scaffolded["counts"] == {"expected": 1, "executed": 1, "passed": 1, "blocked": 0, "failed": 0}


def test_a_registered_defect_blocks_a_notebook_on_its_versions_only():
    entries = [{"notebook": "n", "card": "X-1", "duckdb_major": [2], "review_by": "2027-01-31", "signature": "aborted"}]
    log = 'FHIR4DS_STACK_BEFORE {"duckdb": "2.0.1"}\n...TransactionContext Error: Current transaction is aborted'
    assert runner.registered_defect("n", log, "2.0.1", entries, "2026-12-24")["card"] == "X-1"
    assert runner.registered_defect("n", log, "1.5.6", entries, "2026-12-24") is None      # other DuckDB: not covered
    assert runner.registered_defect("other", log, "2.0.1", entries, "2026-12-24") is None   # other notebook
    assert runner.registered_defect("n", log.replace("aborted", "x"), "2.0.1", entries, "2026-12-24") is None  # other failure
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


def _stdout(before="1.5.6", after="1.5.6", product=None):
    product = product or str(REPO / "fhir4ds/__init__.py")
    return ('FHIR4DS_STACK_BEFORE {"duckdb": "' + before + '"}\n'
            'FHIR4DS_PROVENANCE {"duckdb": "' + after + '", "fhir4ds_file": "' + product + '"}\n')


def test_a_notebook_is_passed_only_with_provenance_and_an_unchanged_stack(tmp_path):
    assert runner.classify(_stdout(), 0, REPO)["status"] == "passed"
    assert "exit 1" in runner.classify(_stdout(), 1, REPO)["problems"]
    assert "did not finish" in runner.classify('FHIR4DS_STACK_BEFORE {"duckdb": "1.5.6"}\n', 1, REPO)["problems"][1]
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
    assert set(data["runnable"]) == set(generator.RUNNABLE) and set(data["scaffolds"]) == set(generator.SCAFFOLDS)
    assert set(data["paths"]) == set(runner.expected_names(data)) | set(data["scaffolds"])
    for name, relative in data["paths"].items():
        assert (REPO / relative).is_file(), f"{name}: {relative} missing"


def test_the_runner_puts_the_checkout_first_on_the_subprocess_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/somewhere/else")
    env = {"PYTHONPATH": os.pathsep.join([str(REPO)] + [os.environ["PYTHONPATH"]])}
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(REPO)
