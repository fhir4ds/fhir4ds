"""CI gates that are green only when they are green (REV-C-001, REV-C-002; v0.0.31).

A step ``pytest ... | tee log`` returns ``tee``'s status unless the shell runs with
``pipefail``: the ``dbt-pilot`` job in ``ci.yml`` stayed green with failing tests. And the
unit tree had no job on DuckDB 2.0.1, the engine ``pip install fhir4ds-v2`` resolves to on
Python 3.11+, until ``ci-duckdb2.yml`` repeated the testpaths sweep on that slot.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = sorted((Path(__file__).resolve().parents[2] / ".github" / "workflows").glob("*.yml"))
PIPELINE_INTO_TEE = re.compile(r"\|\s*tee\b")
#: A shell whose `-e` applies to a pipeline: bash's default `-eo pipefail`.
PIPEFAIL_SHELLS = {"bash", "pwsh"}
STRICT_PIPEFAIL = re.compile(r"set\s+(?:-[a-z]*o[a-z]*\s+)?pipefail|set\s+-[a-z]*u?[a-z]*o[a-z]*\s")


def _jobs():
    for path in WORKFLOWS:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_id, job in (document.get("jobs") or {}).items():
            yield path, job_id, job or {}


def _piped_steps():
    """``(file, job, step)`` for every run step that pipes into ``tee``."""
    for path, job_id, job in _jobs():
        for step in job.get("steps") or []:
            run = step.get("run")
            if isinstance(run, str) and PIPELINE_INTO_TEE.search(run):
                yield path, job_id, step


def _pipefail_applies(job: dict, step: dict) -> bool:
    step_shell = step.get("shell")
    job_shell = (job.get("defaults") or {}).get("run", {}).get("shell")
    shell = step_shell or job_shell
    if isinstance(shell, str) and shell.strip().lower() in PIPEFAIL_SHELLS:
        return True
    return bool(STRICT_PIPEFAIL.search(step["run"]))


@pytest.mark.parametrize(
    "path, job_id, step",
    _piped_steps(),
    ids=lambda value: value if isinstance(value, str) else getattr(value, "name", None) or "",
)
def test_a_pipeline_into_tee_runs_under_pipefail(path, job_id, step):
    job = next(job for _, jid, job in _jobs() if _ == path and jid == job_id)
    assert _pipefail_applies(job, step), (
        f"{path.name}: job `{job_id}`, step `{step.get('name')}` pipes into tee without "
        "pipefail: the step reports tee's status, not the command's"
    )


def test_at_least_one_step_pipes_into_tee_so_the_check_has_something_to_check():
    assert len(list(_piped_steps())) >= 1


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS[0].parent / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("workflow, shard_job, summary_job", [
    ("ci.yml", "sweep-shard", "sweep-summary"),
    ("ci-duckdb2.yml", "sweep-shard-duckdb2", "sweep-duckdb2-summary"),
])
def test_the_testpaths_sweep_on_each_slot_passes_no_path_list(workflow, shard_job, summary_job):
    """S122/S123: the sweep is dealt from the run-time collection, in ``N`` shards whose
    matrix agrees with ``SWEEP_SHARDS``, and a summary job proves exactly-once."""
    document = _workflow(workflow)
    jobs = document["jobs"]
    shard = jobs[shard_job]
    declared = int(shard["env"]["SWEEP_SHARDS"])
    matrix = shard["strategy"]["matrix"]["shard"]
    assert sorted(matrix) == list(range(declared))
    assert shard["name"].endswith(f"of {declared}")

    pytest_steps = [
        step for step in shard["steps"] if isinstance(step.get("run"), str) and "pytest" in step["run"]
    ]
    assert pytest_steps, "the shard runs no pytest"
    for step in pytest_steps:
        # pytest gets its files from xargs (the deal) or no argument at all (collection).
        assert not re.search(r"pytest\s+(?!-|--collect)|pytest(?!\S)*\s+[a-z_]+/", step["run"]), (
            f"{workflow}: shard step `{step.get('name')}` passes an explicit path"
        )
    for step in shard["steps"]:
        if "pytest" in str(step.get("run", "")) and "-n auto" in step["run"]:
            assert "xargs" in step["run"]

    summary = jobs[summary_job]
    assert summary["if"] == "always()"
    assert summary["needs"] == shard_job
    assert any(
        "shard_testpaths.py check" in str(step.get("run", "")) for step in summary["steps"]
    )


def test_the_duckdb2_sweep_runs_on_the_2_0_1_slot():
    """REV-C-002: no 1.5.6 pin on the 3.11 sweep, and the job asserts the engine it got."""
    document = _workflow("ci-duckdb2.yml")
    for job in document["jobs"].values():
        for step in job["steps"]:
            run = str(step.get("run", ""))
            assert "duckdb==" not in run
        if job.get("steps") and any("setup-python" in str(step.get("uses", "")) for step in job["steps"]):
            setup = next(step for step in job["steps"] if "setup-python" in str(step.get("uses", "")))
            assert setup["with"]["python-version"] == "3.11"
    shard_steps = document["jobs"]["sweep-shard-duckdb2"]["steps"]
    assert any("__version__ == '2.0.1'" in str(step.get("run", "")) for step in shard_steps)


def test_a_3_11_job_does_not_pin_duckdb_1_5_6():
    """The 1.5.6 pin is for 3.10 only: on 3.11 the package requires 2.0.1 and the pin
    was either a contradiction or a no-op with a false comment."""
    for path, job_id, job in _jobs():
        matrix = (job.get("strategy") or {}).get("matrix") or {}
        pythons = [matrix.get("python-version"), matrix.get("python")]
        for include in matrix.get("include") or []:
            pythons += [include.get("python-version"), include.get("python")]
        pythons = [p for p in pythons if isinstance(p, str)]
        setup = [
            step.get("with", {}).get("python-version")
            for step in job.get("steps") or []
            if "setup-python" in str(step.get("uses", ""))
        ]
        pythons += [p for p in setup if isinstance(p, str)]
        if not pythons or any(p == "3.10" for p in pythons):
            continue
        for step in job.get("steps") or []:
            run = str(step.get("run", ""))
            if "pip install" in run and 'duckdb==1.5.6"' in run and "matrix.duckdb-pin" not in run:
                pytest.fail(f"{path.name}: job `{job_id}` is on {pythons} and pins duckdb==1.5.6 by hand")
