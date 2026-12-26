#!/usr/bin/env python3
"""Execute fhir4ds notebooks in fresh kernels with a bound, and report counts (RT-F, AMUX-339).

    python scripts/run_notebooks.py [--only NAME ...] [--timeout 300] [--data-dir DIR] [--out DIR] [--list]

The set comes from ``docs/notebooks/reference/_notebooks.json``:

* ``existing`` and ``runnable`` are EXECUTED; a declared notebook that is not executed fails the gate.

Rules for every executed notebook:

* a fresh kernel, working directory a fresh temporary directory (no mounted path, no earlier state);
* ``TZ=UTC``; one kernel at a time; ``PYTHONPATH`` = the repository root, so ``fhir4ds`` imports the
  checkout under test and not an installed copy; ``FHIR4DS_REPO_ROOT`` names that checkout;
* ``FHIR4DS_TUTORIAL_DATA_DIR`` = the checkout's fixtures directory unless ``--data-dir`` is given;
* a wall bound per notebook (``--timeout``): the notebook runs in a child process in its own session
  and the whole process group is killed at the bound, kernel included;
* the notebook's install cell is GATED: the kernel must have ``pip`` (a missing pip is a failure,
  not a silent skip), a pip error in the cell's output fails the notebook (``%pip`` does not raise,
  so a pin that is not on the index would otherwise read as passed), and the ``fhir4ds`` version in the notebook's provenance must equal the pin
  the notebooks install (``pin`` in the manifest); the install cell may replace packages in the
  kernel, so the child records ``duckdb.__version__`` before and after: a change FAILS the notebook;
* the last cell must show ``fhir4ds.__file__`` inside the checkout (``FHIR4DS_PROVENANCE``).

A PRODUCT defect registered under ``known_defects`` in the same file turns the failure of the
notebook it names into ``blocked`` (with its card) on the DuckDB versions it applies to: exit 3.
The notebook's own problems are kept. An entry past its ``review_by`` date covers nothing, and an
entry whose notebook passes on a version it applies to fails the run (it has outlived its fix).

``notebook_results.json`` carries the declared set, the selection, and ``expected``, ``executed``,
``passed``, ``blocked`` and ``failed`` as names and counts. Exit: 0 only when
expected == executed == passed; 3 when at least one notebook is blocked and none failed; else 1.

Setup (one command, used verbatim by the CI job):
    pip install nbclient jupyter_client ipykernel
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("docs/notebooks/reference/_notebooks.json")
MARKER = re.compile(r"FHIR4DS_(PROVENANCE|STACK_BEFORE) (\{.*\})")
# pip's own error line. ``%pip`` does not raise on a failed install: the cell "succeeds" and the notebook keeps
# running on whatever was importable before, so the error is read from the cell's output instead.
INSTALL_FAILED = "the install cell failed, so nothing was installed: the notebook ran on what was importable "


ANSI = re.compile(r"\x1b\[[0-9;]*m")   # pip colours its output, inside the line as well as around it
PIP_ERROR = re.compile(r"^ERROR: (?:No matching distribution found|Could not find a version that satisfies the "
                       r"request).*$", re.M)


def install_errors(text: str) -> list[dict]:
    """Pure: pip's error lines in one cell's output, without colour codes."""
    return [{"error": match.group(0).strip()} for match in PIP_ERROR.finditer(ANSI.sub("", text or ""))]

BEFORE_CELL = (
    "import json, duckdb\n"
    "try:\n"
    "    import pip  # noqa: F401 - the notebook's install cell cannot run without it\n"
    "    has_pip = True\n"
    "except ImportError:\n"
    "    has_pip = False\n"
    "print('FHIR4DS_STACK_BEFORE ' + json.dumps({'duckdb': duckdb.__version__, 'pip': has_pip}))\n"
)


def manifest(root: Path = REPO_ROOT) -> dict:
    return json.loads((root / MANIFEST).read_text(encoding="utf-8"))


def expected_names(data: dict) -> list[str]:
    return list(data["existing"]) + list(data["runnable"])


def notebook_path(name: str, data: dict, root: Path = REPO_ROOT) -> Path:
    relative = data["paths"].get(name)
    if relative is None:
        raise KeyError(f"notebook {name!r} is not in {MANIFEST}")
    return root / relative


def kernel_env(root: Path, data_dir: Path | None, inherited: dict | None = None) -> dict:
    """The environment of every kernel: the checkout first on the path, UTC, the data directory."""
    inherited = dict(os.environ if inherited is None else inherited)
    path = [str(root)] + ([inherited["PYTHONPATH"]] if inherited.get("PYTHONPATH") else [])
    return {**inherited, "TZ": "UTC", "PYTHONHASHSEED": "0", "PYTHONPATH": os.pathsep.join(path),
            "FHIR4DS_TUTORIAL_DATA_DIR": str(data_dir or root / "examples" / "reference-workflows" / "fixtures"),
            "FHIR4DS_REPO_ROOT": str(root)}


def verdict(expected: list[str], results: dict[str, dict]) -> dict:
    """Pure: the lists the gate compares. Only ``passed`` is passed."""
    executed = sorted(n for n, r in results.items() if r["status"] not in ("not_run",))
    passed = sorted(n for n, r in results.items() if r["status"] == "passed")
    blocked = sorted(n for n, r in results.items() if r["status"] == "blocked")
    failed = sorted(n for n, r in results.items() if r["status"] == "failed")
    ok = sorted(expected) == executed == passed
    return {"expected": sorted(expected), "executed": executed, "passed": passed, "blocked": blocked, "failed": failed,
            "counts": {"expected": len(expected), "executed": len(executed), "passed": len(passed), "blocked": len(blocked),
                       "failed": len(failed)},
            "ok": ok, "exit": 0 if ok else (3 if blocked and not failed else 1)}


def duckdb_major(version: str | None) -> int | None:
    try:
        return int(str(version).split(".")[0])
    except (TypeError, ValueError):
        return None


def registered_defect(notebook: str, log: str, duckdb: str | None, entries: list[dict], today: str) -> dict | None:
    """Pure: the registered defect that covers a FAILED notebook, or None.

    Covered only when the entry names this notebook, its signature is in the log together with the
    product's ``fixture load failed:`` prefix, the DuckDB major version is one the entry applies to,
    and today is not past the entry's review date."""
    major = duckdb_major(duckdb)
    for entry in entries:
        if entry["notebook"] != notebook or entry["signature"] not in log:
            continue
        if entry.get("prefix") and entry["prefix"] not in log:
            continue
        if entry.get("duckdb_major") and major not in entry["duckdb_major"]:
            continue
        if str(today) > entry["review_by"]:
            continue
        return entry
    return None


def stale_entry(notebook: str, duckdb: str | None, entries: list[dict], today: str) -> dict | None:
    """Pure: an entry that applies to this notebook on this DuckDB version although the notebook PASSED."""
    major = duckdb_major(duckdb)
    for entry in entries:
        if entry["notebook"] != notebook or str(today) > entry["review_by"]:
            continue
        if not entry.get("duckdb_major") or major in entry["duckdb_major"]:
            return entry
    return None


def classify(stdout: str, returncode: int, root: Path, pin: str | None = None) -> dict:
    """Pure: what one child reported. Any of these fails the notebook: a non-zero exit, no stack
    line, no pip in the kernel (the install cell cannot run), no provenance line, a provenance
    outside the checkout, a fhir4ds version other than the pin, a DuckDB version that changed,
    an install cell whose pip call wrote an error."""
    found = {"PROVENANCE": None, "STACK_BEFORE": None}
    for kind, payload in MARKER.findall(stdout):
        found[kind] = json.loads(payload)
    problems = []
    if returncode != 0:
        problems.append(f"exit {returncode}")
    for payload in re.findall(r"^FHIR4DS_INSTALL_FAILED (\{.*\})$", stdout, re.M):
        problems.append(INSTALL_FAILED + json.loads(payload)["error"])
    if found["STACK_BEFORE"] is None:
        problems.append("no stack line before the install cell")
    elif not found["STACK_BEFORE"].get("pip"):
        problems.append("the kernel has no pip: the notebook's install cell cannot run "
                        "(create the environment with pip, e.g. python -m venv --upgrade-deps or uv venv --seed)")
    if found["PROVENANCE"] is None:
        problems.append("no FHIR4DS_PROVENANCE line: the notebook did not finish")
    else:
        product = Path(found["PROVENANCE"]["fhir4ds_file"]).resolve()
        if not product.is_relative_to(root.resolve()):
            problems.append(f"the notebook imported fhir4ds from {product}, not the checkout under test {root}")
        if pin is not None and found["PROVENANCE"].get("fhir4ds") != pin:
            problems.append(f"fhir4ds {found['PROVENANCE'].get('fhir4ds')} is not the version the notebook installs "
                            f"({pin}): update the notebook's pin")
        if found["STACK_BEFORE"] and found["PROVENANCE"].get("duckdb") != found["STACK_BEFORE"]["duckdb"]:
            problems.append(f"DuckDB changed inside the kernel: {found['STACK_BEFORE']['duckdb']} -> "
                            f"{found['PROVENANCE'].get('duckdb')}")
    return {"status": "passed" if not problems else "failed", "problems": problems, "provenance": found["PROVENANCE"]}


def assertion_count(cells: list[dict]) -> int:
    return sum(1 for c in cells if c.get("cell_type") == "code" and re.search(r"^\s*assert\b", "".join(c.get("source", "")), re.M))


def run_one(notebook: Path, timeout: int) -> int:
    """Child process: execute ONE notebook in a fresh kernel. Prints the marker lines the parent reads."""
    import nbformat
    from nbclient import NotebookClient

    nb = nbformat.read(str(notebook), as_version=4)
    nb.cells.insert(0, nbformat.v4.new_code_cell(BEFORE_CELL))

    def echo() -> None:
        for cell in nb.cells:  # kernel output stays inside the notebook object
            for output in cell.get("outputs", []):
                text = output.get("text", "")
                text = "".join(text) if isinstance(text, list) else text
                for match in MARKER.finditer(text or ""):
                    print(f"FHIR4DS_{match.group(1)} {match.group(2)}")
                for error in install_errors(text):
                    print("FHIR4DS_INSTALL_FAILED " + json.dumps(error))

    with tempfile.TemporaryDirectory(prefix="rtf-kernel-") as workdir:
        client = NotebookClient(nb, timeout=timeout, kernel_name="python3", allow_errors=False,
                                resources={"metadata": {"path": workdir}})
        try:
            client.execute()
        finally:
            echo()  # a failed notebook still reports what ran before it failed
    return 0


def apply_registry(notebook: str, outcome: dict, raw: str, entries: list[dict], today: str) -> dict:
    """Pure: a FAILED notebook covered by a registered defect becomes ``blocked`` and KEEPS its own
    problems (under ``problems``; the card goes under ``blocked_by``). A PASSED notebook with an
    entry that applies to its DuckDB version has outlived that entry and fails."""
    entries = entries or []
    if outcome["status"] == "passed":
        stale = stale_entry(notebook, (outcome.get("provenance") or {}).get("duckdb"), entries, today)
        if stale is not None:
            return {**outcome, "status": "failed",
                    "problems": [f"known_defects names {stale['card']} for this notebook on this DuckDB, "
                                 f"but it passed: remove the entry"]}
        return outcome
    if outcome["status"] != "failed":
        return outcome
    stack = re.search(r'FHIR4DS_STACK_BEFORE \{[^}]*"duckdb": "([0-9.]+)"', raw)
    entry = registered_defect(notebook, raw, stack.group(1) if stack else None, entries, today)
    if entry is None:
        return outcome
    return {**outcome, "status": "blocked", "blocked_by": entry["card"], "what": entry.get("what"),
            "problems": [*outcome["problems"], f"covered by registered defect {entry['card']}: {entry.get('what')}"]}


def run(notebooks: dict[str, Path], timeout: int, root: Path, data_dir: Path | None,
        entries: list[dict] | None = None, today: str = "", pin: str | None = None) -> dict[str, dict]:
    results: dict[str, dict] = {}
    entries = entries or []
    env = kernel_env(root, data_dir)
    for name, path in notebooks.items():
        cells = json.loads(path.read_text(encoding="utf-8"))["cells"]
        started = time.perf_counter()
        try:
            proc = subprocess.Popen([sys.executable, __file__, "--one", str(path), "--timeout", str(timeout)],
                                    cwd=tempfile.gettempdir(), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, start_new_session=True)
            try:
                stdout, stderr = proc.communicate(timeout=timeout + 30)
            except subprocess.TimeoutExpired:
                _kill_group(proc)  # the child and its kernel
                stdout, stderr = proc.communicate()
                outcome = {"status": "failed", "problems": [f"wall bound of {timeout} s exceeded"], "provenance": None}
                raw = stdout + stderr
            else:
                raw = stdout + stderr
                outcome = classify(raw, proc.returncode, root, pin)
        except OSError as error:
            outcome = {"status": "failed", "problems": [f"could not start the notebook process: {error}"], "provenance": None}
            raw = ""
        outcome = apply_registry(name, outcome, raw, entries, today)
        if outcome["status"] != "passed":
            outcome["log_tail"] = raw[-1500:]
        outcome.update({"seconds": round(time.perf_counter() - started, 1), "cells": len(cells),
                        "assertions": assertion_count(cells)})
        results[name] = outcome
    return results


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="*", default=None, help="execute only these notebook names (the gate then compares against them)")
    parser.add_argument("--timeout", type=int, default=300, help="wall bound per notebook in seconds")
    parser.add_argument("--data-dir", type=Path, default=None, help="offline directory that contains the datasets")
    parser.add_argument("--out", type=Path, default=None, help="where notebook_results.json is written (default: a temporary directory)")
    parser.add_argument("--list", action="store_true", help="print the declared sets and exit")
    parser.add_argument("--one", type=Path, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.one is not None:
        return run_one(args.one, args.timeout)
    data = manifest()
    if args.list:
        print(json.dumps(data, indent=2))
        return 0
    declared = expected_names(data)
    names = args.only if args.only else declared
    import datetime

    results = run({n: notebook_path(n, data) for n in names}, args.timeout, REPO_ROOT, args.data_dir,
                  data.get("known_defects", []), datetime.date.today().isoformat(), data.get("pin"))
    gate = verdict(names, results)
    reduced = sorted(set(declared) - set(names))
    out = args.out or Path(tempfile.mkdtemp(prefix="rtf-results-"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "notebook_results.json").write_text(json.dumps(
        {"gate": gate, "declared": declared, "selection": names, "selection_reduced": reduced, "notebooks": results},
        indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for name, r in sorted(results.items()):
        detail = (f"  {r['reason']}" if r["status"] == "not_run" else
                  ("  " + "; ".join(r["problems"]) if r["status"] in ("failed", "blocked") else ""))
        print(f"{r['status']:8} {name:34} {r.get('seconds', '')!s:>7} s  cells={r.get('cells', '-')} "
              f"assertions={r.get('assertions', '-')}{detail}")
    print(f"declared {len(declared)}  selected {len(names)}{('  (REDUCED: ' + ', '.join(reduced) + ')') if reduced else ''}")
    print(f"expected {gate['counts']['expected']}  executed {gate['counts']['executed']}  passed {gate['counts']['passed']}  "
          f"blocked {gate['counts']['blocked']}  failed {gate['counts']['failed']}  -> "
          f"{'ok' if gate['ok'] else ('BLOCKED' if gate['exit'] == 3 else 'NOT OK')}  (results: {out / 'notebook_results.json'})")
    return gate["exit"]


if __name__ == "__main__":
    sys.exit(main())
