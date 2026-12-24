#!/usr/bin/env python3
"""Execute fhir4ds notebooks in fresh kernels with a bound, and report counts (RT-F, AMUX-339).

    python scripts/run_notebooks.py [--only NAME ...] [--timeout 300] [--data-dir DIR] [--out DIR] [--list]

The set comes from ``docs/notebooks/reference/_notebooks.json``:

* ``existing`` and ``runnable`` are EXECUTED;
* every notebook in ``scaffolds`` is reported ``not_run`` with its reason and is never counted as passed.

Rules for every executed notebook:

* a fresh kernel, working directory a fresh temporary directory (no mounted path, no earlier state);
* ``TZ=UTC``; one kernel at a time; ``PYTHONPATH`` = the repository root, so ``fhir4ds`` imports the
  checkout under test and not an installed copy;
* ``FHIR4DS_TUTORIAL_DATA_DIR`` = the checkout's fixtures directory unless ``--data-dir`` is given;
* a wall bound per notebook (``--timeout``): the notebook runs in a child process that is killed at
  the bound, which closes the kernel's pipes;
* the notebook's install cell may replace packages in the kernel, so the child records
  ``duckdb.__version__`` before and after: a change FAILS the notebook, and the last cell must show
  ``fhir4ds.__file__`` inside the checkout (``FHIR4DS_PROVENANCE``).

A PRODUCT defect registered under ``known_defects`` in the same file turns the failure of the
notebook it names into ``blocked`` (with its card) on the DuckDB versions it applies to: that is
exit 3, never green. An entry past its ``review_by`` date covers nothing, and an entry whose
notebook passes on a version it applies to fails the run (it has outlived its fix).

``notebook_results.json`` carries ``expected``, ``executed``, ``passed``, ``blocked`` and ``failed``
as names and counts. The exit status is 0 only when expected == executed == passed, 3 when at least
one notebook is blocked by a registered defect and none failed, 1 otherwise.

Setup (one command, used verbatim by the CI job):
    pip install nbclient jupyter_client ipykernel
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("docs/notebooks/reference/_notebooks.json")
MARKER = re.compile(r"FHIR4DS_(PROVENANCE|STACK_BEFORE) (\{.*\})")
BEFORE_CELL = "import json, duckdb\nprint('FHIR4DS_STACK_BEFORE ' + json.dumps({'duckdb': duckdb.__version__}))"


def manifest(root: Path = REPO_ROOT) -> dict:
    return json.loads((root / MANIFEST).read_text(encoding="utf-8"))


def expected_names(data: dict) -> list[str]:
    return list(data["existing"]) + list(data["runnable"])


def notebook_path(name: str, data: dict, root: Path = REPO_ROOT) -> Path:
    relative = data["paths"].get(name)
    if relative is None:
        raise KeyError(f"notebook {name!r} is not in {MANIFEST}")
    return root / relative


def verdict(expected: list[str], results: dict[str, dict]) -> dict:
    """Pure: the three lists the gate compares. Only ``passed`` is passed. A notebook BLOCKED by a
    registered defect (``known_defects`` in the manifest) is named separately: it makes the run
    exit 3, never green."""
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

    Covered only when the entry names this notebook, its signature is in the log, the DuckDB major
    version is one the entry applies to, and today is not past the entry's review date."""
    major = duckdb_major(duckdb)
    for entry in entries:
        if entry["notebook"] != notebook or entry["signature"] not in log:
            continue
        if major not in entry.get("duckdb_major", [major]) and entry.get("duckdb_major"):
            continue
        if str(today) > entry["review_by"]:
            continue
        return entry
    return None


def stale_entry(notebook: str, duckdb: str | None, entries: list[dict], today: str) -> dict | None:
    """Pure: an entry that applies to this notebook on this DuckDB version although the notebook PASSED.
    It has outlived its fix and must be removed."""
    major = duckdb_major(duckdb)
    for entry in entries:
        if entry["notebook"] != notebook or str(today) > entry["review_by"]:
            continue
        if not entry.get("duckdb_major") or major in entry["duckdb_major"]:
            return entry
    return None


def classify(stdout: str, returncode: int, root: Path) -> dict:
    """Pure: what one child reported. Any of these fails the notebook: a non-zero exit, no provenance
    line, a provenance outside the checkout, a DuckDB version that changed inside the kernel."""
    found = {"PROVENANCE": None, "STACK_BEFORE": None}
    for kind, payload in MARKER.findall(stdout):
        found[kind] = json.loads(payload)
    problems = []
    if returncode != 0:
        problems.append(f"exit {returncode}")
    if found["STACK_BEFORE"] is None:
        problems.append("no stack line before the install cell")
    if found["PROVENANCE"] is None:
        problems.append("no FHIR4DS_PROVENANCE line: the notebook did not finish")
    else:
        product = Path(found["PROVENANCE"]["fhir4ds_file"]).resolve()
        if not product.is_relative_to(root.resolve()):
            problems.append(f"the notebook imported fhir4ds from {product}, not the checkout under test {root}")
        if found["STACK_BEFORE"] and found["PROVENANCE"].get("duckdb") != found["STACK_BEFORE"]["duckdb"]:
            problems.append(f"DuckDB changed inside the kernel: {found['STACK_BEFORE']['duckdb']} -> "
                            f"{found['PROVENANCE'].get('duckdb')}")
    return {"status": "passed" if not problems else "failed", "problems": problems, "provenance": found["PROVENANCE"]}


def assertion_count(cells: list[dict]) -> int:
    return sum(1 for c in cells if c.get("cell_type") == "code" and re.search(r"^\s*assert\b", "".join(c.get("source", "")), re.M))


def run_one(notebook: Path, timeout: int, data_dir: Path | None) -> int:
    """Child process: execute ONE notebook in a fresh kernel. Prints the marker lines the parent reads."""
    import nbformat
    from nbclient import NotebookClient

    nb = nbformat.read(str(notebook), as_version=4)
    nb.cells.insert(0, nbformat.v4.new_code_cell(BEFORE_CELL))
    def echo() -> None:
        for cell in nb.cells:  # the marker lines the parent reads (kernel output stays inside the notebook object)
            for output in cell.get("outputs", []):
                text = output.get("text", "")
                text = "".join(text) if isinstance(text, list) else text
                for match in MARKER.finditer(text or ""):
                    print(f"FHIR4DS_{match.group(1)} {match.group(2)}")

    with tempfile.TemporaryDirectory(prefix="rtf-kernel-") as workdir:
        client = NotebookClient(nb, timeout=timeout, kernel_name="python3", allow_errors=False,
                                resources={"metadata": {"path": workdir}})
        try:
            client.execute()
        finally:
            echo()  # a failed notebook still reports what ran before it failed
    return 0


def run(notebooks: dict[str, Path], timeout: int, root: Path, data_dir: Path | None,
        entries: list[dict] | None = None, today: str = "") -> dict[str, dict]:
    results: dict[str, dict] = {}
    entries = entries or []
    env = {**os.environ, "TZ": "UTC", "PYTHONHASHSEED": "0",
           "PYTHONPATH": os.pathsep.join([str(root)] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])),
           "FHIR4DS_TUTORIAL_DATA_DIR": str(data_dir or root / "examples" / "reference-workflows" / "fixtures"),
           "FHIR4DS_REPO_ROOT": str(root)}
    for name, path in notebooks.items():
        cells = json.loads(path.read_text(encoding="utf-8"))["cells"]
        started = time.perf_counter()
        try:
            proc = subprocess.run([sys.executable, __file__, "--one", str(path), "--timeout", str(timeout), "--data-dir",
                                   env["FHIR4DS_TUTORIAL_DATA_DIR"]], cwd=tempfile.gettempdir(), env=env,
                                  capture_output=True, text=True, timeout=timeout + 30, check=False)
            outcome = classify(proc.stdout + proc.stderr, proc.returncode, root)
            raw = proc.stdout + proc.stderr
            tail = raw[-1500:]
        except subprocess.TimeoutExpired:
            outcome = {"status": "failed", "problems": [f"wall bound of {timeout} s exceeded"], "provenance": None}
            tail = raw = ""
        # the DuckDB the kernel started with (the line printed before the install cell)
        stack = re.search(r'FHIR4DS_STACK_BEFORE \{[^}]*"duckdb": "([0-9.]+)"', raw)
        duckdb = stack.group(1) if stack else None
        if outcome["status"] == "failed" and entries:
            entry = registered_defect(name, raw, duckdb, entries, today)
            if entry is not None:
                outcome = {**outcome, "status": "blocked", "card": entry["card"], "what": entry.get("what"),
                           "problems": [f"BLOCKED by registered defect {entry['card']}: {entry.get('what')}"]}
        elif outcome["status"] == "passed":
            stale = stale_entry(name, (outcome.get("provenance") or {}).get("duckdb"), entries, today)
            if stale is not None:
                outcome = {**outcome, "status": "failed",
                           "problems": [f"known_defects names {stale['card']} for this notebook on this DuckDB, "
                                        f"but it passed: remove the entry"]}
        outcome.update({"seconds": round(time.perf_counter() - started, 1), "cells": len(cells),
                        "assertions": assertion_count(cells), "log_tail": None if outcome["status"] == "passed" else tail})
        results[name] = outcome
    return results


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
        return run_one(args.one, args.timeout, args.data_dir)
    data = manifest()
    if args.list:
        print(json.dumps(data, indent=2))
        return 0
    names = args.only if args.only else expected_names(data)
    import datetime

    results = run({n: notebook_path(n, data) for n in names}, args.timeout, REPO_ROOT, args.data_dir,
                  data.get("known_defects", []), datetime.date.today().isoformat())
    for name, reason in data["scaffolds"].items():
        results[name] = {"status": "not_run", "reason": reason}
    gate = verdict(names, results)
    out = args.out or Path(tempfile.mkdtemp(prefix="rtf-results-"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "notebook_results.json").write_text(json.dumps({"gate": gate, "notebooks": results}, indent=2, sort_keys=True) + "\n",
                                               encoding="utf-8")
    for name, r in sorted(results.items()):
        print(f"{r['status']:8} {name:34} {r.get('seconds', '')!s:>7} s  cells={r.get('cells', '-')} assertions={r.get('assertions', '-')}"
              + (f"  {r['reason']}" if r["status"] == "not_run" else
                 ("  " + "; ".join(r["problems"]) if r["status"] in ("failed", "blocked") else "")))
    print(f"expected {gate['counts']['expected']}  executed {gate['counts']['executed']}  passed {gate['counts']['passed']}  "
          f"blocked {gate['counts']['blocked']}  failed {gate['counts']['failed']}  -> "
          f"{'ok' if gate['ok'] else ('BLOCKED' if gate['exit'] == 3 else 'NOT OK')}  (results: {out / 'notebook_results.json'})")
    return gate["exit"]


if __name__ == "__main__":
    sys.exit(main())
