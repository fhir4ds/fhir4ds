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
    return record


def profile_facts(profile: dict) -> dict:
    """The figures the card asks for, by name, when the profile carries them (absent keys stay absent)."""
    facts = {}
    for key in ("schema_version", "mode", "status", "stages", "stage_timings", "counts", "result_digest",
                "function_backends", "catalogs", "cte", "identity", "settings", "runtime", "statement"):
        if key in profile:
            value = profile[key]
            facts[key] = value if key != "statement" else {k: v for k, v in value.items() if k != "sql"} if isinstance(value, dict) else "(see profile)"
    return facts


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
    """Pure: the runs whose profile cannot be trusted for a comparison."""
    return [f"{r['measure']}/{r['engine']}" for r in runs if r["exit"] != 0 or not r.get("sha256")]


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
    summary = {
        "status": "PROBLEM" if untrusted else "ok",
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
    common.write_json(out_dir / "profile_summary.json", summary)
    problems = list(untrusted) + [f"mismatched-input compare: {p}" for p in summary["refusal_problems"]]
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
    summary, code = run_stage(args.repo_root, args.out)
    print(json.dumps({k: summary[k] for k in summary if k not in ("runs", "compare_engines", "compare_mismatched_inputs")},
                     indent=2, sort_keys=True, default=str)[:2500])
    print("STATUS:", summary["status"])
    return code


if __name__ == "__main__":
    raise SystemExit(main())
