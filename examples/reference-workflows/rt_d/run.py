"""RT-D runner: the stages in order, one manifest, honest exit codes (AMUX-337).

Smoke (offline, CI):   python -m rt_d.run --repo-root . --out OUT
Full (adds the cohort assessment and the profiler stage when their inputs are given):
                       python -m rt_d.run --repo-root . --out OUT --snapshot SNAP [--profile-tree TREE]

Exit codes: 0 every stage ok · 3 at least one stage is BLOCKED (a registered defect, or a
tool that is not on this tree) and none has a PROBLEM · 1 at least one stage has a PROBLEM.
Each stage runs in its own subprocess, so a stage's exit code is real.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from . import common

STAGES = ("dqm", "testgen", "assessment", "profile")


def stage_command(stage: str, out: Path, extra: list[str]) -> list[str]:
    """The command of one stage. ``out`` is resolved here: the stage runs from this directory, not the caller's."""
    module = {"dqm": "rt_d.dqm_stage", "testgen": "rt_d.testgen_stage", "assessment": "rt_d.assessment",
              "profile": "rt_d.profile_stage"}[stage]
    return [sys.executable, "-m", module, "--out", str(Path(out).resolve() / stage), *extra]


def classify(exit_codes: dict[str, int]) -> tuple[str, int]:
    """Pure: 1 if any PROBLEM (exit 1 or anything unexpected), 3 if any BLOCKED, else 0."""
    if any(code not in (0, 3) for code in exit_codes.values()):
        return "PROBLEM", 1
    if any(code == 3 for code in exit_codes.values()):
        return "BLOCKED", 3
    return "ok", 0


def main(argv: list[str] | None = None) -> int:
    import argparse
    import time

    parser = argparse.ArgumentParser(description="RT-D reference workflow runner")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--stages", default="dqm,testgen", help="comma list of: " + ",".join(STAGES))
    parser.add_argument("--snapshot", type=Path, help="cohort snapshot (enables the assessment stage's populations)")
    parser.add_argument("--profile-tree", type=Path, help="a tree that has `fhir4ds profile` (PR #124)")
    parser.add_argument("--testgen-max-total", type=int,
                        help="candidates testgen may generate per measure (the stage's default is 20; CI uses fewer)")
    args = parser.parse_args(argv)
    try:
        args.repo_root = common.require_repo_root(args.repo_root)
    except common.StageProblem as error:
        parser.exit(2, f"PROBLEM: {error}\n")
    if args.profile_tree is not None:
        args.profile_tree = args.profile_tree.resolve()
    stages = [s for s in args.stages.split(",") if s]
    unknown = [s for s in stages if s not in STAGES]
    if unknown:
        parser.error(f"unknown stage(s): {unknown}")
    args.out = args.out.resolve()  # stages run from another directory: hand them absolute paths only
    args.out.mkdir(parents=True, exist_ok=True)
    manifest: dict = {"stages": {}}
    exit_codes: dict = {}
    stage_cwd = Path(__file__).resolve().parents[1]
    for stage in stages:
        extra = ["--repo-root", str(args.repo_root)]
        if stage == "assessment":
            if args.snapshot is None:
                parser.error("--snapshot is required for the assessment stage")
            extra += ["--snapshot", str(args.snapshot.resolve())]
        if stage == "testgen" and args.testgen_max_total is not None:
            extra += ["--max-total", str(args.testgen_max_total)]
        if stage == "profile" and args.profile_tree is not None:
            extra = ["--repo-root", str(args.profile_tree)]
        command = stage_command(stage, args.out, extra)
        started = time.perf_counter()
        proc = subprocess.run(command, cwd=stage_cwd,
                              env={**os.environ, "TZ": "UTC", "PYTHONHASHSEED": "0"}, capture_output=True, text=True,
                              check=False)
        (args.out / f"{stage}.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
        code = proc.returncode
        exit_codes[stage] = code
        manifest["stages"][stage] = {"command": command, "cwd": str(stage_cwd), "repo_root": str(args.repo_root),
                                     "exit": code, "elapsed_s": round(time.perf_counter() - started, 1),
                                     "status": {0: "ok", 3: "BLOCKED"}.get(code, "PROBLEM")}
    status, code = classify(exit_codes)
    manifest["status"] = status
    manifest["exit"] = code
    common.write_json(args.out / "run_manifest.json", manifest)
    print(json.dumps({s: {"exit": m["exit"], "status": m["status"], "elapsed_s": m["elapsed_s"]}
                      for s, m in manifest["stages"].items()}, indent=2))
    print("STATUS:", status)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
