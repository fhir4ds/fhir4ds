"""RT-D stage 4: profiler runs and comparisons (AMUX-337).

Every step is the public ``fhir4ds profile`` CLI in a subprocess. The profiler
is PR #124; on a tree without it the stage reports BLOCKED and exits non-zero
- nothing is silently skipped.

Steps, each recorded with its exit code, output path and sha256:

1. ``run`` CMS130 with the native engine, with repeats, and with the fallback engine;
2. ``compare`` the two runs (engines differ; the INPUTS must agree) - trusted only when
   both runs exited 0 with no evaluation error;
3. ``compare`` the CMS130 profile with a CMS133 profile: must be REFUSED (exit 2) naming
   the input fields that differ - the explicit mismatched-input refusal;
4. ``run --translate-only`` CMS0334: planning only; no execution equivalence is claimed;
5. ``report`` for one profile (Markdown and HTML).

The scaling harness (``benchmarks/scaling``) needs data this machine does not have, so
no cross-check against it is claimed; the summary says so.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import common

PROFILE_CLI = "fhir4ds.cli"
SUITE = "qi-core-2025"
CROSS_CHECK_MEASURE = "CMS133"
PLANNING_MEASURE = "CMS0334"


def profiler_available(repo_root: Path) -> bool:
    proc = common.run_command(common.module_command(PROFILE_CLI, "profile", "--help"), cwd=repo_root)
    return proc.returncode == 0


def profile_run(repo_root: Path, measure_id: str, out: Path, *, engine: str = "native", repeats: int = 5,
                translate_only: bool = False) -> dict:
    args = common.module_command(PROFILE_CLI, "profile", "run", "--suite", SUITE, "--measure", measure_id,
                                 "--output", str(out))
    if translate_only:
        args += ["--translate-only"]
    else:
        args += ["--engine", engine, "--repeats", str(repeats)]
    proc = common.run_command(args, cwd=repo_root)
    out.with_suffix(".log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    record = {"measure": measure_id, "engine": None if translate_only else engine, "translate_only": translate_only,
              "exit": proc.returncode, "profile": str(out), "log_tail": (proc.stdout + proc.stderr)[-500:]}
    if out.exists():
        record["sha256"] = common.sha256_file(out)
        record["facts"] = profile_facts(common.read_json(out))
        record["sql_file"] = str(out.with_suffix(".sql"))
        record["sql_bytes"] = save_sql(out, out.with_suffix(".sql"))
    return record


def plain_run(repo_root: Path, measure_id: str, out: Path) -> dict:
    """The same measure on the same official fixture WITHOUT the profiler (the conformance CLI).

    Together with the profile of that measure this is the before/after pair the card asks for:
    same input identity (the fixture), what differs is the profiler's own capture.
    """
    proc = common.run_command(common.module_command(
        "fhir4ds.dqm.tests.conformance.cli", "--suite", SUITE, "--measure", measure_id, "--output", str(out)),
        cwd=repo_root)
    stats = out / "stats" / f"{measure_id}.json"
    if proc.returncode != 0 or not stats.exists():
        return {"exit": proc.returncode, "timings_ms": None}
    return {"exit": 0, "timings_ms": common.read_json(stats).get("timings_ms")}


def _val(record) -> object:
    """The value of a measured figure; the profiler wraps each one with source, status and unit."""
    if isinstance(record, dict):
        if record.get("status") == "measured":
            return record.get("value")
        return None
    return record


def stage_ms(stages: dict) -> dict:
    """``{stage: ms}`` for every stage the profile measured; a sampled stage gives its median, min and max."""
    out: dict[str, object] = {}
    for name, record in sorted(stages.items()):
        if not isinstance(record, dict):
            continue  # the overlap note, not a figure
        if "value" in record:
            out[name] = record["value"] if record.get("status") == "measured" else None
        elif "median" in record:
            out[f"{name}_median"] = _val(record["median"])
            out[f"{name}_min"] = _val(record.get("min"))
            out[f"{name}_max"] = _val(record.get("max"))
    return out


def profile_facts(profile: dict) -> dict:
    """The figures the card asks for, by name; a figure the profile did not measure stays absent."""
    stages = profile.get("stages") or {}
    results = profile.get("results") or {}
    content = results.get("content") or {}
    backends: dict[str, int] = {}
    for entry in profile.get("function_backends") or []:
        backends[entry.get("backend", "?")] = backends.get(entry.get("backend", "?"), 0) + 1
    identity = profile.get("identity") or {}
    snapshot = identity.get("snapshot") or identity.get("inputs", {}).get("snapshot") or {}
    return {
        "stage_ms": stage_ms(stages),
        "results": {"rows": len(results.get("rows") or []),
                    "columns": len(results.get("columns") or []),
                    "stable_across_samples": _val(results.get("stable_across_samples")),
                    "digest_exact": content.get("digest_exact"), "digest_normalised": content.get("digest_normalised")},
        "function_backends": backends,
        "ctes": profile.get("mapping_status", {}).get("value") if isinstance(profile.get("mapping_status"), dict) else None,
        "cte_count": len(profile.get("ctes") or []),
        "sql_bytes": len(profile.get("sql") or ""),
        "patients": _patient_count(profile.get("inputs") or {}),
        "snapshot_sha256": _val(snapshot.get("sha256")) if isinstance(snapshot, dict) else None,
        "engine": _val(identity.get("engine", {}).get("name")) if isinstance(identity.get("engine"), dict) else None,
        "capture_duration_ms": profile.get("capture_duration_ms"),
        "error": profile.get("error"),
        "tool": profile.get("tool"),
    }


def _patient_count(inputs: dict) -> int | None:
    """Distinct patients in the snapshot's tables (the largest per-table count; every table holds the same cohort)."""
    counts = [_val(entry.get("patients")) for entry in inputs.get("patient_scoped") or [] if isinstance(entry, dict)]
    counts = [c for c in counts if isinstance(c, int)]
    return max(counts) if counts else None


def save_sql(profile_path: Path, target: Path) -> int:
    """The statement the profile measured, written next to it (the card asks for the actual SQL)."""
    sql = common.read_json(profile_path).get("sql") or ""
    target.write_text(sql if sql.endswith("\n") else sql + "\n", encoding="utf-8")
    return len(sql)


def compare(repo_root: Path, before: Path, after: Path, out: Path) -> dict:
    proc = common.run_command(common.module_command(
        PROFILE_CLI, "profile", "compare", str(before), str(after), "--out", str(out)), cwd=repo_root)
    record = {"exit": proc.returncode, "before": str(before), "after": str(after)}
    if (out / "compare.json").exists():
        record["compare"] = common.read_json(out / "compare.json")
    else:
        record["refusal"] = (proc.stdout + proc.stderr).strip()[-800:]
    return record


def check_runs(runs: list[dict]) -> list[str]:
    """Pure: the runs whose profile cannot be trusted for a comparison.

    A run is trusted only when its process exited 0, it wrote a profile, and that profile
    records no evaluation error.
    """
    return [f"{r['measure']}/{r['engine']}" for r in runs
            if r["exit"] != 0 or not r.get("sha256") or (r.get("facts") or {}).get("error") is not None]


def stage_problems(runs: list[dict], engines: dict, refused: dict, report: dict, plain: dict) -> list[str]:
    """Pure: everything that keeps the stage from being ``ok``.

    The engines comparison must have produced a result (exit 0), the mismatched-input comparison
    must have been refused (exit 2), the report and the plain run must have succeeded, and no run
    may be untrusted.
    """
    problems = [f"untrusted run {name}" for name in check_runs(runs)]
    if engines["exit"] != 0:
        problems.append(f"the engines comparison did not produce a result (exit {engines['exit']})")
    problems += [f"mismatched-input compare: {p}" for p in check_refusal(refused)]
    if report["exit"] != 0:
        problems.append(f"profile report exited {report['exit']}")
    if plain["exit"] != 0:
        problems.append(f"the plain conformance run exited {plain['exit']}")
    return problems


def check_refusal(comparison: dict) -> list[str]:
    """Pure: what is wrong with a comparison that should have been refused."""
    problems = []
    if comparison["exit"] != 2:
        problems.append(f"expected exit 2, got {comparison['exit']}")
    return problems


def run_stage(repo_root: Path, out_dir: Path) -> tuple[dict, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if not profiler_available(repo_root):
        summary = {"status": "BLOCKED", "reason": "fhir4ds profile is not available on this tree (PR #124, AMUX-312)",
                   "cross_check": "not performed: benchmarks/scaling needs /mnt/d/scaling-data, absent on this machine"}
        common.write_json(out_dir / "profile_summary.json", summary)
        return summary, 3
    native = profile_run(repo_root, "CMS130", out_dir / "cms130_native.json")
    fallback = profile_run(repo_root, "CMS130", out_dir / "cms130_fallback.json", engine="fallback")
    other = profile_run(repo_root, CROSS_CHECK_MEASURE, out_dir / "cms133_native.json")
    planning = profile_run(repo_root, PLANNING_MEASURE, out_dir / "cms0334_translate_only.json", translate_only=True)
    runs = [native, fallback, other, planning]
    untrusted = check_runs(runs)
    engines = compare(repo_root, out_dir / "cms130_native.json", out_dir / "cms130_fallback.json", out_dir / "compare_engines")
    refused = compare(repo_root, out_dir / "cms130_native.json", out_dir / "cms133_native.json", out_dir / "compare_refused")
    report = common.run_command(common.module_command(
        PROFILE_CLI, "profile", "report", str(out_dir / "cms130_native.json"), "--output-dir", str(out_dir / "report")),
        cwd=repo_root)
    plain = plain_run(repo_root, "CMS130", out_dir / "plain_cms130")
    profiled = native.get("facts") or {}
    summary = {
        "status": "ok",
        "before_after": {
            "what": "CMS130 on the official fixture: the conformance run without the profiler (before) against the "
                    "profiled native run (after); the input is the same fixture, the profiler's capture is what differs",
            "shared_input": {"fixture_suite": SUITE, "measure": "CMS130", "snapshot_sha256": profiled.get("snapshot_sha256")},
            "before_plain_run": plain,
            "after_profile": {"execute_median_ms": profiled.get("stage_ms", {}).get("execute_ms_median"),
                              "capture_duration_ms": profiled.get("capture_duration_ms")},
        },
        "tree": _tree_commit(repo_root),
        "runs": runs,
        "untrusted_runs": untrusted,
        "compare_engines": engines,
        "compare_mismatched_inputs": refused,
        "refusal_problems": check_refusal(refused),
        "planning_note": f"{PLANNING_MEASURE} translate-only shows SQL structure and the planning stage; it claims no execution equivalence.",
        "report": {"exit": report.returncode, "dir": str(out_dir / "report")},
        "cross_check": "not performed: benchmarks/scaling needs /mnt/d/scaling-data, absent on this machine",
    }
    problems = stage_problems(runs, engines, refused, summary["report"], plain)
    summary["problems"] = problems
    summary["status"] = "PROBLEM" if problems else "ok"
    common.write_json(out_dir / "profile_summary.json", summary)
    if problems:
        return summary, 1
    return summary, 0


def _tree_commit(repo_root: Path) -> str:
    proc = common.run_command(["git", "-C", str(repo_root), "rev-parse", "HEAD"])
    return proc.stdout.strip() or "unknown"


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Profiler runs, comparisons and one refused comparison")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd(), help="the tree whose fhir4ds profile CLI is run")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        args.repo_root = common.require_repo_root(args.repo_root)
    except common.StageProblem as error:
        print(f"PROBLEM: {error}")
        return 2
    args.out = args.out.resolve()  # product commands run with other working directories: never a relative output path
    summary, code = run_stage(args.repo_root, args.out)
    shown = {k: summary[k] for k in summary if k not in ("runs", "compare_engines", "compare_mismatched_inputs")}
    print(json.dumps(shown, indent=2, sort_keys=True, default=str)[:2500])
    print("STATUS:", summary["status"])
    return code


if __name__ == "__main__":
    raise SystemExit(main())
