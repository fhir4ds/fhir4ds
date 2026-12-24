"""Shared helpers of the RT-E reference workflow: real exit codes, one resolved root, digests.

Product code is never imported here. Every product call is made in the stage modules through
public names (``fhir4ds.create_connection``, ``fhir4ds.FHIRDataLoader``,
``fhir4ds.viewdef.create_omop_views``, ``fhir4ds.dbt``, ``fhir4ds.generate_view_sql``) or as a
``python -m fhir4ds.cli ...`` / ``dbt ...`` subprocess, so its exit code is the one the process
returned.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

RT_D_STYLE_NOTE = "exit codes: 0 ok, 3 BLOCKED, 1 PROBLEM"


class StageProblem(Exception):
    """A step found something it must not pass over."""


class Blocked(Exception):
    """A step cannot run here; ``remedy`` names the command or input that would allow it."""


def require_repo_root(candidate: Path) -> Path:
    """The repository root, resolved once. A directory that is not the repository is an error
    that names what was checked, never a later 'found 0'."""
    root = candidate.resolve()
    if not (root / "pyproject.toml").is_file() or not (root / "fhir4ds" / "__init__.py").is_file():
        raise StageProblem(f"{root} is not the fhir4ds repository root (no pyproject.toml and fhir4ds/__init__.py); "
                           "pass --repo-root <checkout>")
    return root


def absolute(path: Path) -> Path:
    return path.resolve()


def run_command(args: list[str], *, cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run a command; return the completed process (its exit code is real). TZ is UTC for every product run."""
    full_env = {**os.environ, "TZ": "UTC", "PYTHONHASHSEED": "0", **(env or {})}
    return subprocess.run(args, cwd=cwd, env=full_env, capture_output=True, text=True, check=False)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")


def write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    import csv

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def require_dbt(dbt_python: Path | None) -> Path:
    """The isolated dbt environment's python; a missing one is BLOCKED with the install command."""
    if dbt_python is None:
        raise Blocked("no --dbt-python given: create the isolated environment with the README's install step "
                      "(python -m venv .venv-dbt && .venv-dbt/bin/pip install -e '.[dbt]' 'duckdb==<the slot under test>')")
    if not dbt_python.exists():
        raise Blocked(f"{dbt_python} does not exist: create it with the README's install step")
    return dbt_python


def dbt_versions(dbt_python: Path) -> dict:
    """Python, DuckDB, dbt and fhir4ds versions of the dbt environment, read in that interpreter."""
    code = ("import sys, json, duckdb, dbt.version, fhir4ds\n"
            "print(json.dumps({'python': sys.version.split()[0], 'duckdb': duckdb.__version__, "
            "'dbt': dbt.version.__version__, 'fhir4ds': fhir4ds.__version__, 'fhir4ds_file': fhir4ds.__file__}))\n")
    proc = run_command([str(dbt_python), "-c", code], cwd=dbt_python.parent)
    if proc.returncode != 0:
        raise Blocked(f"{dbt_python} cannot import duckdb, dbt and fhir4ds together: {proc.stderr[-300:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def host_environment() -> dict:
    """The harness interpreter's stack, so two copies of fhir4ds can never be mixed unnoticed."""
    import platform

    import duckdb

    import fhir4ds

    return {"platform": platform.platform(), "cpu_count": os.cpu_count(), "python": platform.python_version(),
            "duckdb": duckdb.__version__, "fhir4ds": fhir4ds.__version__, "fhir4ds_file": fhir4ds.__file__,
            "tz": os.environ.get("TZ"), "cap": os.environ.get("RT_E_CAP")}


def require_product(repo_root: Path) -> dict:
    """Refuse to run against a second copy of fhir4ds.

    The product this workflow measures is the checkout under test. If the interpreter imported
    another installed copy, every "parity" would be between two different products.
    """
    import fhir4ds

    here = Path(fhir4ds.__file__).resolve()
    if not here.is_relative_to(repo_root):
        raise StageProblem(
            f"this interpreter imported fhir4ds from {here}, not from the repository under test {repo_root}. "
            f"Run with PYTHONPATH={repo_root} (or install that checkout editable).")
    return {"fhir4ds_file": str(here), "fhir4ds": fhir4ds.__version__}
