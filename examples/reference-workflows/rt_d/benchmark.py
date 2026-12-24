"""RT-D stage 5: a benchmark on the linked synthetic cohort, stages separated (AMUX-337).

One "run" is one fresh process (``--worker``), so the first run is cold and
the rest warm. Stages, each timed on its own:

* ``db_load``       - loading the cohort's FHIR into a new DuckDB file (public ``FHIRDataLoader``);
* ``db_load``       - loading the cohort's FHIR into a new DuckDB file (public ``FHIRDataLoader``);
* ``evaluate``      - ``fhir4ds dqm run`` (public CLI, in a subprocess): that command loads the
                      source directory AGAIN itself, then translates, executes and writes its
                      output, as one wall figure. The split of translation against execution is
                      reported by the profiler stage (PR #124), not here;
* ``evaluate_audit``- the same with ``--audit-mode full`` (what an audit costs), and the normal and
                      the audit flags must agree for every patient.

Not measured by this stage: the profiler's own overhead (see the profile stage), and the
engine's translation/execution split.

Rows with different input hashes are different experiments and are never
compared as a speedup. Run the whole benchmark under ``scripts/capped.sh`` and
pass the two cap values with ``--cap``; they are recorded.
"""

from __future__ import annotations

import csv
import json
import os
import platform
import shutil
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


def materialise_valuesets(bundle: Path, target: Path) -> Path:
    """Write the ValueSet resources of a bundle as files, for commands that take ValueSet files.

    The official content ships each measure's value sets as one Bundle; ``fhir4ds workload``
    reads ValueSet resources. Files are named by index, so nothing depends on a value set's id.
    """
    document = json.loads(bundle.read_text(encoding="utf-8"))
    resources = [entry.get("resource") for entry in document.get("entry", [])]
    found = [r for r in resources if r and r.get("resourceType") == "ValueSet"]
    if not found:
        raise common.StageProblem(f"{bundle} holds no ValueSet resources")
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for index, valueset in enumerate(found):
        common.write_json(target / f"valueset-{index:04d}-{valueset.get('id', 'noname')}.json", valueset)
    return target


def worker(repo_root: Path, dataset_root: Path, measure_id: str, out: Path) -> dict:
    """One fresh-process run; writes ``run.json``. The evaluation timezone is UTC for the whole process."""
    os.environ["TZ"] = "UTC"
    os.environ["PYTHONHASHSEED"] = "0"  # read by the CLI subprocesses; no digest depends on hash order today
    if hasattr(time, "tzset"):
        time.tzset()
    _same_product(repo_root)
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
        # Two digests on purpose: the population content (results.csv) must be equal across runs;
        # the whole output tree carries timestamps and durations and is not expected to be.
        log[f"{label}_content_sha256"] = _content_digest(result_dir)
        log[f"{label}_flags"] = population_flags(result_dir)
        log[f"{label}_output_sha256"] = _tree_digest(result_dir)
    # the scope is checked on each run on its own: a patient the source holds and one run dropped,
    # or a row for nobody in the source, is a problem even when both runs agree with each other
    source_ids = source_patient_ids(dataset_root / "fhir")
    log["source_patients"] = len(source_ids)
    for label in ("evaluate", "evaluate_audit"):
        problems = scope_problems(log[f"{label}_flags"], source_ids)
        if problems:
            raise common.StageProblem(f"{measure_id}: {label} results do not cover the source patients: {problems[:5]}")
    log["audit_disagreements"] = audit_agrees(log["evaluate_flags"], log["evaluate_audit_flags"])
    if log["audit_disagreements"]:
        raise common.StageProblem(
            f"{measure_id}: normal and audit-mode flags disagree: {log['audit_disagreements'][:5]}; "
            "a reproduced defect is a bug-fix card")
    # normal/audit parity is two observations of one engine. The synthetic cohort has no
    # MeasureReport oracle, so no independent gold agreement exists for these patients: the
    # record says so instead of letting parity stand for correctness.
    log["independent_gold"] = {
        "available": False,
        "agreement": None,
        "note": "the linked Synthea cohort carries no MeasureReport files; normal/audit parity is an observation, "
                "not agreement with an independent expectation",
    }
    log["path"] = ("public CLI: fhir4ds dqm run (audit-mode none and full); evaluate = a second load of the source "
                   "by that command + translation + execution + output writing")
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


def population_flags(result_dir: Path) -> dict[str, dict[str, bool]]:
    """``{patient_id: {column: bool}}`` from the ONE results CSV of one invocation.

    Exactly one ``results.csv`` must exist under ``result_dir`` (a second one, e.g. left in a
    reused directory by an earlier run, is refused rather than one of them chosen), every row
    must carry every column (one schema), and a patient may have one row only: a second row for
    the same patient never replaces the first (PR133-R02).

    Without audit the cells are ``True`` / ``False``; with ``--audit-mode full`` a cell can be an
    audit struct whose ``result`` is the flag (seen on DuckDB 2.0.1). An audit cell is read by its
    ``result``; a cell of any other shape is an error, never a guessed value.
    """
    files = sorted(result_dir.rglob("results.csv"))
    if not files:
        raise common.StageProblem(f"no results.csv under {result_dir}")
    if len(files) != 1:
        raise common.StageProblem(f"expected exactly one results.csv under {result_dir}, found {len(files)}: "
                                  f"{[str(p.relative_to(result_dir)) for p in files]}")
    flags: dict[str, dict[str, bool]] = {}
    with files[0].open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = list(reader.fieldnames or [])
        if "patient_id" not in columns:
            raise common.StageProblem(f"{files[0]} has no patient_id column (columns: {columns})")
        for row in reader:
            if None in row or any(row[name] is None for name in columns):
                raise common.StageProblem(f"{files[0]}: inconsistent schema at patient {row.get('patient_id')!r}: a row "
                                          "does not hold every column")
            patient = row.pop("patient_id")
            if not patient:
                raise common.StageProblem(f"{files[0]}: a row has an empty patient_id")
            if patient in flags:
                raise common.StageProblem(f"{files[0]}: duplicate patient {patient!r}; a patient has one row, "
                                          f"rows {flags[patient]} and {[row[name] for name in row]} are not merged")
            flags[patient] = {name: _flag(row[name]) for name in row}
    return flags


def _flag(text: str) -> bool:
    if text in ("True", "true"):
        return True
    if text in ("False", "false"):
        return False
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise common.StageProblem(f"not a population flag: {text[:80]!r}") from error
    if isinstance(document, dict) and isinstance(document.get("result"), bool):
        return document["result"]
    raise common.StageProblem(f"not a population flag: {text[:80]!r}")


def audit_agrees(plain: dict, audited: dict) -> list[str]:
    """Pure: what differs between the normal and the audit-mode run.

    Both ran on the same snapshot, so they must hold the same patients AND the same populations:
    a patient whose flags differ or that is present in one run only is listed, and a population
    column one run does not have is listed as a missing column (an absent flag is not a false one).
    """
    problems = sorted(p for p in set(plain) | set(audited) if plain.get(p) != audited.get(p))
    for side, other, label in ((plain, audited, "audit"), (audited, plain, "normal")):
        mine = {name for flags in side.values() for name in flags}
        theirs = {name for flags in other.values() for name in flags}
        problems += [f"column {name!r} missing from the {label} run" for name in sorted(mine - theirs)]
    return problems


def source_patient_ids(fhir_dir: Path) -> set[str]:
    """The ids of the Patient resources of a cohort directory (one Bundle per patient, or single resources)."""
    ids: set[str] = set()
    for path in sorted(fhir_dir.glob("*.json")):
        document = common.read_json(path)
        resources = [entry.get("resource") for entry in document.get("entry", [])] if document.get("resourceType") == "Bundle" else [document]
        ids.update(r["id"] for r in resources if isinstance(r, dict) and r.get("resourceType") == "Patient")
    if not ids:
        raise common.StageProblem(f"{fhir_dir} holds no Patient resource")
    return ids


def scope_problems(flags: dict, source_ids: set[str]) -> list[str]:
    """Pure: the results must hold exactly the source's patients, no more and no fewer."""
    extra = sorted(set(flags) - set(source_ids))
    missing = sorted(set(source_ids) - set(flags))
    return [f"patient {p} is in the results but not in the source" for p in extra] + \
           [f"patient {p} is in the source but not in the results" for p in missing]


def _content_digest(result_dir: Path) -> str | None:
    files = sorted(result_dir.rglob("results.csv"))
    return common.sha256_of(common.sha256_file(p) for p in files) if files else None


def _tree_digest(directory: Path) -> str | None:
    files = sorted(p for p in directory.rglob("*") if p.is_file())
    if not files:
        return None
    return common.sha256_of(common.sha256_file(p) for p in files)


def _now() -> float:
    return time.perf_counter()


def _same_product(repo_root: Path) -> None:
    """The product copy used in this process must be the one under ``repo_root``.

    The CLI subprocesses run with ``cwd=repo_root`` and import that copy; if this process imported
    another installed copy, the snapshot and the environment record would describe a different
    product from the one that was measured.
    """
    import fhir4ds

    location = Path(fhir4ds.__file__).resolve()
    if not location.is_relative_to(repo_root.resolve()):
        raise common.StageProblem(
            f"this process imported fhir4ds from {location}, not from {repo_root}: run with PYTHONPATH={repo_root}")


def environment(repo_root: Path) -> dict:
    """What the numbers were measured on. Every value is read, none is assumed."""
    import duckdb

    import fhir4ds

    _same_product(repo_root)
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
            "min": min(values), "max": max(values), "cold_measured": samples[0] is not None}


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
               for stage in ("db_load", "evaluate", "evaluate_audit")},
            "evaluate_rows": sorted({r.get("evaluate_rows") for r in group}, key=str),
            "evaluate_content_equal": len({r.get("evaluate_content_sha256") for r in group}) == 1,
            # normal versus audit mode: the flags must agree for every patient in every run
            "audit_disagreements": sum(len(r.get("audit_disagreements") or []) for r in group),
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
    try:
        args.repo_root = common.require_repo_root(args.repo_root)
    except common.StageProblem as error:
        print(f"PROBLEM: {error}")
        return 2
    args.out = args.out.resolve()  # product commands run with other working directories: never a relative output path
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
