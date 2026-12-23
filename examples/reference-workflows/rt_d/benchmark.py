"""RT-D stage 5: a benchmark on the linked synthetic cohort, stages separated (AMUX-337).

One "run" is one fresh process (``--worker``), so the first run is cold and
the rest warm. Stages, each timed on its own:

* ``db_load``       - loading the cohort's FHIR into a new DuckDB file (public ``FHIRDataLoader``);
* ``evaluate``      - ``fhir4ds dqm run`` (public CLI, in a subprocess): translation, execution and
                      output writing, as one wall figure. The engine's own split of translation
                      against execution is reported by the profiler (PR #124); without it this
                      stage does not claim a split it did not measure;
* ``evaluate_audit``- the same with ``--audit-mode full`` (what an audit costs);
* ``profile``       - a ``fhir4ds profile run`` on the same snapshot when the profiler is on the
                      tree (its overhead against the plain run); ``None`` with the reason otherwise.

Rows with different input hashes are different experiments and are never
compared as a speedup. Run the whole benchmark under ``scripts/capped.sh`` and
pass the two cap values with ``--cap``; they are recorded.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path

from . import common
from .assessment import library_path
from .cohort import build_snapshot, cohort_files
from .dqm_stage import FIXTURE_DATA

PERIOD = "2026-01-01:2026-12-31"


def valueset_paths(repo_root: Path, measure_id: str) -> list[Path]:
    """The suite's shared vocabulary directory, the one the conformance runner loads.

    (``fhir4ds/dqm/tests/conformance/config.py`` names ``input/vocabulary/valueset/external``;
    that file is internal, so the path is restated here and pinned by the integration test.)
    """
    path = repo_root / FIXTURE_DATA / "input/vocabulary/valueset/external"
    if not path.is_dir():
        raise common.StageProblem(f"no value-set directory at {path}")
    return [path]


def measure_paths(repo_root: Path, measure_id: str) -> dict[str, Path]:
    """The Measure resource, its CQL and its own value-set bundle in the official content.

    ``fhir4ds dqm run`` takes the Measure RESOURCE (``input/resources/measure``), not the
    library JSON of the same name under the measure's bundle. Only the measure's own
    value-set bundle is passed: adding the shared vocabulary makes the CLI refuse a value set
    that is present twice with the same version (FHIR4-180).
    """
    library = library_path(repo_root, measure_id)
    files = repo_root / FIXTURE_DATA / "bundles/measure" / library.stem / f"{library.stem}-files"
    measure = repo_root / FIXTURE_DATA / "input/resources/measure" / f"{library.stem}.json"
    bundle = files / f"valuesets-{library.stem}-bundle.json"
    for path in (measure, bundle):
        if not path.exists():
            raise common.StageProblem(f"{measure_id}: missing {path}")
    return {"measure": measure, "library": library, "valuesets": bundle}


def worker(repo_root: Path, dataset_root: Path, measure_id: str, out: Path) -> dict:
    """One fresh-process run; writes ``run.json``. The evaluation timezone is UTC for the whole process."""
    os.environ["TZ"] = "UTC"
    if hasattr(time, "tzset"):
        time.tzset()
    out.mkdir(parents=True, exist_ok=True)
    log: dict = {"measure": measure_id, "input": cohort_files(dataset_root)}
    snapshot = out / "snapshot.duckdb"
    log["snapshot"] = build_snapshot(dataset_root / "fhir", snapshot, log=log)
    paths = measure_paths(repo_root, measure_id)
    common_args = [
        "--measure", str(paths["measure"]), "--cql", str(paths["library"]), "--library-dir", str(paths["library"].parent),
        "--valuesets", str(paths["valuesets"]),
        "--source", str(dataset_root / "fhir"), "--source-type", "directory", "--period", PERIOD,
    ]
    for label, extra in (("evaluate", []), ("evaluate_audit", ["--audit-mode", "full"])):
        result_dir = out / label
        started = _now()
        proc = common.run_command(common.module_command("fhir4ds.cli", "dqm", "run", *common_args, *extra,
                                                        "--output", str(result_dir), "--format", "csv"),
                                  cwd=repo_root)
        log[f"{label}_s"] = round(_now() - started, 3)
        (out / f"{label}.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
        if proc.returncode != 0:
            raise common.StageProblem(f"{measure_id}: fhir4ds dqm run ({label}) exited {proc.returncode}: "
                                      f"{(proc.stdout + proc.stderr)[-500:]}")
        log[f"{label}_rows"] = _count_rows(result_dir)
        log[f"{label}_output_sha256"] = _tree_digest(result_dir)
    log["profile_s"] = None
    log["profile_note"] = ("profiler overhead is measured by the profile stage, not here: a profile of a snapshot needs "
                           "the workload identity arguments and is a separate experiment")
    log["path"] = "public CLI: fhir4ds dqm run (audit-mode none and full); evaluate = translation + execution + output writing"
    log["environment"] = environment(repo_root)
    common.write_json(out / "run.json", log)
    return log


def _count_rows(result_dir: Path) -> int | None:
    """Rows in the first CSV/JSON-lines result, when one exists."""
    for path in sorted(result_dir.rglob("*")):
        if path.suffix == ".csv":
            with path.open(encoding="utf-8", newline="") as handle:
                return max(sum(1 for _ in handle) - 1, 0)
    return None


def _tree_digest(directory: Path) -> str | None:
    files = sorted(p for p in directory.rglob("*") if p.is_file())
    if not files:
        return None
    return common.sha256_of(common.sha256_file(p) for p in files)


def _now() -> float:
    return time.perf_counter()


def environment(repo_root: Path) -> dict:
    """What the numbers were measured on. Every value is read, none is assumed."""
    import duckdb

    import fhir4ds

    conn = fhir4ds.create_connection()
    flags = fhir4ds.register(conn)
    threads = conn.execute("SELECT current_setting('threads')").fetchone()[0]
    conn.close()
    meminfo = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in ("MemTotal", "MemAvailable"):
            meminfo[key + "_kB"] = int(value.split()[0])
    return {
        "platform": platform.platform(), "machine": platform.machine(), "cpu_count": os.cpu_count(),
        "python": platform.python_version(), "duckdb": duckdb.__version__, "fhir4ds": fhir4ds.__version__,
        "fhir4ds_file": fhir4ds.__file__, "duckdb_threads": threads, "memory": meminfo, "native": flags,
        "tz": os.environ.get("TZ"), "cap": os.environ.get("RT_D_CAP"),
    }


def summarise(samples: list[float | None]) -> dict:
    """Pure: median and range over the measured values; ``None`` stays absent, never zero."""
    values = [v for v in samples if v is not None]
    if not values:
        return {"n": 0}
    return {"n": len(values), "cold": samples[0], "median": statistics.median(values),
            "min": min(values), "max": max(values)}


def table(runs: list[dict]) -> dict:
    """Pure: one row per stage. Runs with different input hashes are reported separately."""
    groups: dict[str, list[dict]] = {}
    for run in runs:
        key = run["input"]["fhir"]["sha256_of_digests"]
        groups.setdefault(key, []).append(run)
    rows = {}
    for key, group in groups.items():
        rows[key[:12]] = {
            "runs": len(group), "patients": sum(r["snapshot"]["resources_by_type"].get("Patient", 0) for r in group) // len(group),
            "resources": group[0]["snapshot"]["resources"],
            **{stage: summarise([r.get(f"{stage}_s") for r in group])
               for stage in ("db_load", "evaluate", "evaluate_audit", "profile")},
            "evaluate_rows": sorted({r.get("evaluate_rows") for r in group}, key=str),
            "evaluate_output_digest_equal": len({r.get("evaluate_output_sha256") for r in group}) == 1,
        }
    return rows


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Cohort benchmark: staged timings, median and range, environment")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--dataset-root", type=Path)
    parser.add_argument("--measure", default="CMS125")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--cap", default="", help="the scripts/capped.sh values, e.g. '100 6' (recorded)")
    parser.add_argument("--worker", action="store_true", help="internal: run once in this process")
    args = parser.parse_args(argv)
    if args.worker:
        try:
            worker(args.repo_root, args.dataset_root, args.measure, args.out)
        except common.StageProblem as error:
            print(f"PROBLEM: {error}")
            return 1
        return 0
    if args.dataset_root is None:
        parser.error("--dataset-root is required")
    args.out.mkdir(parents=True, exist_ok=True)
    runs = []
    for index in range(args.repeats):
        run_dir = args.out / f"run_{index}"
        proc = subprocess.run(
            [sys.executable, "-m", "rt_d.benchmark", "--worker", "--repo-root", str(args.repo_root),
             "--dataset-root", str(args.dataset_root), "--measure", args.measure, "--out", str(run_dir)],
            env={**os.environ, "TZ": "UTC", "RT_D_CAP": args.cap}, capture_output=False, check=False)
        if proc.returncode != 0:
            print(f"PROBLEM: run {index} exited {proc.returncode}")
            return 1
        runs.append(common.read_json(run_dir / "run.json"))
    result = {"measure": args.measure, "repeats": args.repeats, "cap": args.cap, "period": PERIOD,
              "environment": runs[0]["environment"], "rows": table(runs),
              "reading": "cold = first run in a fresh process; median/min/max over all runs. evaluate is "
                         "translation + execution + output writing together."}
    common.write_json(args.out / "benchmark.json", result)
    print(json.dumps({"rows": result["rows"], "environment": {k: result["environment"][k] for k in
                                                              ("cpu_count", "duckdb", "python", "fhir4ds", "native", "cap", "tz")}},
                     indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
