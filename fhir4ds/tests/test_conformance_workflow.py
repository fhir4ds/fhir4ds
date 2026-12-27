"""The scheduled Spec Conformance workflow initialises the content its suites need.

FHIR4-196: the workflow's "Full conformance suite" job ran
``conformance/scripts/run_all.py`` with only the QI-Core content submodule
initialised, so the DQM (US-Core 2025) suite and its bind-only sweep could
not run at all — CI run 52006354366 printed "ERROR: Test directory not
found: .../tests/data/dqm-content-cms-2025/input/tests/measure" and the
summary listed both as NOT RUN, red on main since 2026-11-30.

The workflow only runs on main and by dispatch, so a PR proves the YAML, not
a run: these shape tests parse ``.github/workflows/conformance.yml`` and pin
that every job that runs a DQM suite initialises that suite's content
submodule before the step that needs it. The map is the one
``fhir4ds/dqm/tests/conformance/config.py`` states: ``qi-core-2025`` reads
``tests/data/ecqm-content-qicore-2025`` and ``us-core-2025`` reads
``tests/data/dqm-content-cms-2025``; the other suites' corpora are in-tree,
the ungated 2026 suite is not run by the schedule, and the remaining
submodules are DuckDB source trees and CI tooling no conformance suite reads.
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "conformance.yml"

#: suite name -> the content submodule its measures live under
#: (fhir4ds/dqm/tests/conformance/config.py: SUITE_2025_DIR / SUITE_CMS_2025_DIR)
SUITE_CONTENT = {
    "qi-core-2025": "tests/data/ecqm-content-qicore-2025",
    "us-core-2025": "tests/data/dqm-content-cms-2025",
}


def workflow() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    if True in data:  # PyYAML reads the bare ``on`` key as boolean True
        data["on"] = data[True]
    return data


def _steps_of(job: dict) -> list[dict]:
    return [step for step in job.get("steps", []) if isinstance(step, dict)]


def _submodule_inits(job: dict) -> list[tuple[int, set[str]]]:
    """``(step index, submodules)`` for every step that initialises submodules."""
    inits = []
    for index, step in enumerate(_steps_of(job)):
        run = step.get("run", "")
        if "git submodule update --init" in run:
            inits.append((index, set(run.split())))
    return inits


def test_every_dqm_suite_step_has_its_content_submodule_initialised_first():
    """A step that runs DQM suites must not run before their content exists.

    Two shapes carry the need: the master runner (``run_all.py`` scores every
    DQM suite in one step) and a Tier C step naming its suite through the
    ``FHIR4DS_WASM_TIER_C_SUITE`` env key.
    """
    checked = 0
    for job_name, job in workflow()["jobs"].items():
        inits = _submodule_inits(job)
        for index, step in enumerate(_steps_of(job)):
            env = step.get("env", {})
            if not isinstance(env, dict):
                env = {}
            if "conformance/scripts/run_all.py" in step.get("run", ""):
                needed = dict(SUITE_CONTENT)  # the master runner scores them all
            elif "test_wasm_parity_tier_c" in step.get("run", ""):
                suite = env.get("FHIR4DS_WASM_TIER_C_SUITE")
                needed = {suite: SUITE_CONTENT[suite]} if suite in SUITE_CONTENT else {}
            else:
                needed = {}
            if not needed:
                continue
            checked += 1
            for suite, content in needed.items():
                initialised = any(
                    init_index <= index and content in submodules
                    for init_index, submodules in inits
                )
                assert initialised, (
                    f"{job_name} step {index} runs the {suite} DQM suite before "
                    f"its content submodule {content} is initialised"
                )
    assert checked >= 3, f"expected the DQM suite steps (run_all + both Tier C), found {checked}"


def test_the_conformance_job_initialises_both_dqm_content_submodules():
    """The job that runs run_all.py needs BOTH suites' content in its checkout
    step: its summary table counts every suite, and the US-Core suite was the
    one missing (red on main since 2026-11-30)."""
    job = workflow()["jobs"]["conformance"]
    inits = _submodule_inits(job)
    assert inits, "the conformance job must initialise its content submodules"
    initialised = set().union(*(submodules for _, submodules in inits))
    for content in SUITE_CONTENT.values():
        assert content in initialised, (
            f"the Full conformance suite job must initialise {content}: "
            "run_all.py scores the DQM suite that lives there"
        )


def test_the_scheduled_workflow_runs_the_master_runner():
    job = workflow()["jobs"]["conformance"]
    runs = " ".join(step.get("run", "") for step in _steps_of(job))
    assert "conformance/scripts/run_all.py" in runs
