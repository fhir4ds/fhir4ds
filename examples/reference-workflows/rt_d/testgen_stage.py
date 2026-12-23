"""RT-D stage 3: testgen on the official seeds, with nothing observed treated as expected (AMUX-337).

Three public ``fhir4ds testgen`` commands per measure, each in a subprocess:
``coverage`` (which decisions the official cases exercise), ``generate``
(bounded candidate mutations) and ``replay`` (the recorded edits re-applied).

Two invariants are asserted on every run and are the point of this stage:

* every candidate is ``needs_review`` with ``proposed_expected`` null - testgen
  records what the engine OBSERVED and never labels it;
* replay reproduces every observation (exit 0, ``mismatches`` 0).

Gold cases live in ``gold_cases.json``. A case asserts nothing until an
independent reviewer signs it (``signoff``); a signed case is evaluated on a
one-patient snapshot through ``fhir4ds workload baseline`` and a disagreement
is a PROBLEM that names its bug-fix card - the expected value is never edited
to pass.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import common

TESTGEN_CLI = "fhir4ds.cli"
# testgen's documented statuses: a candidate awaits review, or its mutation was blocked with the evidence.
# Anything else (an accepted or rejected label) would mean an expectation was labelled.
ALLOWED_STATUSES = ("needs_review", "blocked")
PERIOD = {"low": "2026-01-01T00:00:00.0", "high": "2026-12-31T00:00:00.0", "lowClosed": True, "highClosed": True}
TESTGEN_PERIOD_NOTE = (
    "The Measurement Period is passed with --parameters: on this tree testgen coverage does not build it "
    "from --period-start/--period-end (FHIR4-174)."
)


def common_args(repo_root: Path, measure_id: str, seeds_dir: Path, populations: dict[str, str]) -> list[str]:
    from .assessment import library_path

    return [
        "--library", str(library_path(repo_root, measure_id)),
        "--include-dir", str(library_path(repo_root, measure_id).parent),
        "--data", str(seeds_dir),
        "--valueset", str(repo_root / "tests/data/ecqm-content-qicore-2025/input/vocabulary/valueset"),
        "--parameters", json.dumps({"Measurement Period": PERIOD}),
        "--populations", json.dumps(populations),
    ]


def check_candidates(document: dict) -> list[dict]:
    """Pure: every violation of "never label an expectation" in a candidates document."""
    candidates = document.get("candidates", document) if isinstance(document, dict) else document
    violations = []
    for candidate in candidates:
        if candidate.get("status") not in ALLOWED_STATUSES:
            violations.append({"id": candidate.get("id"), "status": candidate.get("status")})
        if candidate.get("proposed_expected") is not None:
            violations.append({"id": candidate.get("id"), "proposed_expected": candidate["proposed_expected"]})
    return violations


def check_tests_document(tests: dict) -> list[str]:
    """Pure: ``tests.json`` must be empty until a human writes it."""
    cases = tests.get("cases", tests.get("tests", [])) if isinstance(tests, dict) else tests
    return [case.get("id", "?") for case in cases or []]


def coverage_counts(report: dict) -> dict:
    header = report["header"]
    return {k: header[k] for k in ("decision_points", "supported", "unsupported", "exercised", "evidence_leaves",
                                   "matched_leaves", "patients_observed")}


def _duckdb_major() -> int:
    import duckdb

    return int(duckdb.__version__.split(".")[0])


def applies(defect: dict, measure_id: str, duckdb_major: int) -> bool:
    """Pure: does a registry entry cover this measure on this DuckDB major version?"""
    measure = defect["measure"]
    on_measure = measure in ("*", measure_id)
    on_duckdb = "duckdb_major" not in defect or duckdb_major in defect["duckdb_major"]
    return defect["stage"] == "testgen" and on_measure and on_duckdb


def registered_defect(measure_id: str, text: str) -> dict | None:
    """The registered defect whose signature appears in a failed step's output for this measure."""
    registry = common.read_json(Path(__file__).with_name("known_defects.json"))["defects"]
    for defect in registry:
        if applies(defect, measure_id, _duckdb_major()) and defect["signature"] in text:
            return defect
    return None


def run_measure_reported(repo_root: Path, measure_id: str, out_dir: Path, **kwargs) -> tuple[dict | None, dict | None]:
    """``(summary, blocker)``: exactly one is set. A registered defect that no longer reproduces is a PROBLEM."""
    try:
        summary = run_measure(repo_root, measure_id, out_dir, **kwargs)
    except common.StageProblem as error:
        log_path = out_dir / measure_id / "generate.log"
        log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        defect = registered_defect(measure_id, log + str(error))
        if defect is None:
            raise
        return None, {"measure": measure_id, "card": defect["card"], "what": defect["what"], "detail": str(error)[:300]}
    registry = common.read_json(Path(__file__).with_name("known_defects.json"))["defects"]
    stale = [d["card"] for d in registry if applies(d, measure_id, _duckdb_major())]
    if stale:
        raise common.StageProblem(f"known_defects.json names {stale} for {measure_id} but the stage passed: remove the entry")
    return summary, None


def run_measure(repo_root: Path, measure_id: str, out_dir: Path, *, max_total: int = 20, max_seeds: int = 66) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    seeds = _seeds_dir(repo_root, measure_id)
    populations = _populations(repo_root, measure_id)
    args = common_args(repo_root, measure_id, seeds, populations)
    coverage = common.run_command(common.module_command(
        TESTGEN_CLI, "testgen", "coverage", *args, "--max-seeds", str(max_seeds), "--out", str(out_dir / "coverage.json")),
        cwd=repo_root)
    if coverage.returncode != 0:
        raise common.StageProblem(f"{measure_id}: testgen coverage exited {coverage.returncode}: {coverage.stderr[-400:]}")
    report = common.read_json(out_dir / "coverage.json")
    if report["errors"]:
        raise common.StageProblem(f"{measure_id}: testgen coverage reports {len(report['errors'])} evaluation errors")
    generated = common.run_command(common.module_command(
        TESTGEN_CLI, "testgen", "generate", *args, "--max-seeds", str(max_seeds), "--max-total", str(max_total),
        "--period-start", "2026-01-01", "--period-end", "2026-12-31", "--out", str(out_dir / "generate")),
        cwd=repo_root)
    (out_dir / "generate.log").write_text(generated.stdout + generated.stderr, encoding="utf-8")
    if generated.returncode != 0:
        raise common.StageProblem(f"{measure_id}: testgen generate exited {generated.returncode}; see {out_dir / 'generate.log'}")
    violations = check_candidates(common.read_json(out_dir / "generate/candidates.json"))
    labelled = check_tests_document(common.read_json(out_dir / "generate/tests.json"))
    replay = common.run_command(common.module_command(
        TESTGEN_CLI, "testgen", "replay", *args, "--candidates", str(out_dir / "generate/candidates.json"),
        "--out", str(out_dir / "replay")), cwd=repo_root)
    replay_report = common.read_json(out_dir / "replay/replay.json")
    summary = {
        "measure": measure_id,
        "seeds": report["fixtures"],
        "coverage": coverage_counts(report),
        "generated": len(common.read_json(out_dir / "generate/candidates.json").get("candidates", [])),
        "coverage_after": coverage_counts(common.read_json(out_dir / "generate/coverage_after.json")),
        "replay": {k: replay_report[k] for k in ("ok", "replayed", "mismatches")},
        "labelled_candidates": violations,
        "tests_json_cases": labelled,
        "note": TESTGEN_PERIOD_NOTE,
    }
    if violations or labelled:
        raise common.StageProblem(f"{measure_id}: testgen labelled an expectation ({len(violations)} candidates, "
                                  f"{len(labelled)} tests.json cases); that contradicts INV-F and is a defect to card")
    if replay.returncode != 0 or replay_report["mismatches"]:
        raise common.StageProblem(f"{measure_id}: testgen replay mismatches={replay_report['mismatches']} (exit {replay.returncode})")
    return summary


def _seeds_dir(repo_root: Path, measure_id: str) -> Path:
    from .dqm_stage import measure_dir

    return measure_dir(repo_root, measure_id)


def _populations(repo_root: Path, measure_id: str) -> dict[str, str]:
    from .expected import expected_flags_for_measure

    return {name: name for flags in expected_flags_for_measure(_seeds_dir(repo_root, measure_id)).values() for name in flags}


def load_gold(path: Path) -> list[dict]:
    """The gold cases; a case without its own ``measure`` takes the registry's."""
    registry = common.read_json(path)
    return [{**{"measure": registry["measure"]}, **case} for case in registry["cases"]]


def gold_states(cases: list[dict]) -> dict[str, list[str]]:
    """Pure: signed cases (asserted) and pending ones (reported, never asserted)."""
    signed = [c["id"] for c in cases if c.get("signoff")]
    pending = [c["id"] for c in cases if not c.get("signoff")]
    return {"signed": signed, "pending_review": pending}


def run_gold(repo_root: Path, cases: list[dict], out_dir: Path) -> dict:
    """Evaluate every SIGNED case on its one-patient snapshot; unsigned cases are only listed."""
    result = {"states": gold_states(cases), "cases": {}}
    for case in cases:
        if not case.get("signoff"):
            continue
        result["cases"][case["id"]] = _run_signed_case(repo_root, case, out_dir / case["id"])
    disagreements = {k: v for k, v in result["cases"].items() if v["disagreements"]}
    if disagreements:
        raise common.StageProblem(
            f"signed gold case(s) disagree with the authored expectation: {sorted(disagreements)}; card the defect, "
            "do not edit the expectation")
    return result


def observe_gold(repo_root: Path, cases: list[dict], out_dir: Path) -> dict:
    """Run EVERY case and report observed against authored - asserting nothing.

    This is the "observed / needs-review" report for cases that have no sign-off yet: a
    difference is a question for the reviewer (wrong authoring, or a defect to card), not a pass
    or a fail.
    """
    report = {}
    for case in cases:
        try:
            report[case["id"]] = _run_signed_case(repo_root, case, out_dir / case["id"])
        except common.StageProblem as error:
            report[case["id"]] = {"error": str(error)[:400]}
    return report


def _vocabulary(repo_root: Path) -> Path:
    return repo_root / "tests/data/ecqm-content-qicore-2025/input/vocabulary/valueset"


def build_case_fixture(repo_root: Path, case: dict, target: Path) -> Path:
    """Materialise a gold case: the seed's clinical resources with the case's edits applied.

    The seed's Bundle and MeasureReport files are left out on purpose: nothing in a
    gold case may read the official expectation. Each edit sets top-level fields of one
    resource, named ``Type/id``; a resource that is not in the seed is an error.
    """
    import shutil

    seed = Path(case["seed_case"])
    if not seed.is_absolute():
        seed = repo_root / seed
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    by_name: dict[str, Path] = {}
    for path in sorted(seed.glob("*.json")):
        document = common.read_json(path)
        if not isinstance(document, dict) or document.get("resourceType") in ("Bundle", "MeasureReport"):
            continue
        shutil.copy(path, target / path.name)
        by_name[f"{document['resourceType']}/{document.get('id')}"] = target / path.name
    for index, edit in enumerate(case.get("edits", [])):
        path = by_name.get(edit["resource"])
        if path is None:
            raise common.StageProblem(f"{case['id']}: edit {index} names {edit['resource']}, which the seed does not hold")
        document = common.read_json(path)
        for pointer, value in edit["set"].items():
            _set_pointer(document, pointer, value)
        common.write_json(path, document)
    return target


def _set_pointer(document: dict, pointer: str, value) -> None:
    parts = pointer.lstrip("/").split("/")
    node = document
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value


def _run_signed_case(repo_root: Path, case: dict, out_dir: Path, *, assert_expected: bool = True) -> dict:
    from .assessment import PERIOD, library_path, valueset_arguments
    from .cohort import build_snapshot

    out_dir.mkdir(parents=True, exist_ok=True)
    fixture_dir = build_case_fixture(repo_root, case, out_dir / "fixture")
    snapshot = out_dir / "snapshot.duckdb"
    build_snapshot(fixture_dir, snapshot)
    args = [a for label in sorted(case["expected"]) for a in ("--population", f"{label}={label}")]
    baseline = common.run_command(common.module_command(
        "fhir4ds.cli", "workload", "baseline", str(library_path(repo_root, case["measure"])), "--db", str(snapshot),
        "--workload-id", case["measure"], *args, "--include-dir", str(library_path(repo_root, case["measure"]).parent),
        *valueset_arguments(repo_root, case["measure"], _vocabulary(repo_root), out_dir),
        "--allow-unloaded-valuesets", "--parameter", f"Measurement Period={PERIOD[0]}..{PERIOD[1]}",
        "--output", str(out_dir / "baseline.json")), cwd=repo_root)
    if baseline.returncode != 0:
        raise common.StageProblem(f"{case['id']}: workload baseline exited {baseline.returncode}: {baseline.stderr[-400:]}")
    flags = common.read_json(out_dir / "baseline.json")["flags"]
    if len(flags) != 1:
        raise common.StageProblem(f"{case['id']}: expected one patient in the snapshot, found {len(flags)}")
    actual = next(iter(flags.values()))
    disagreements = {name: {"expected": want, "actual": bool(actual.get(name))} for name, want in case["expected"].items()
                     if bool(actual.get(name)) is not want}
    return {"expected": case["expected"], "actual": actual, "disagreements": disagreements,
            "card": case.get("card")}

def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="testgen on official seeds: coverage, candidates, replay, gold registry")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--measures", default="CMS125,CMS50")
    parser.add_argument("--max-total", type=int, default=20)
    parser.add_argument("--gold", type=Path, default=Path(__file__).with_name("gold_cases.json"))
    parser.add_argument("--observe-gold", action="store_true",
                        help="also run every gold case and report observed against authored, asserting nothing")
    parser.add_argument("--skip-generate", action="store_true", help="coverage only (for quick smoke)")
    args = parser.parse_args(argv)
    try:
        summary = {"measures": {}, "gold": None}
        for measure_id in args.measures.split(","):
            measure_summary, blocker = run_measure_reported(args.repo_root, measure_id, args.out / measure_id,
                                                             max_total=args.max_total)
            summary["measures"][measure_id] = measure_summary
            if blocker:
                summary.setdefault("blocked", []).append(blocker)
        summary["gold"] = run_gold(args.repo_root, load_gold(args.gold), args.out / "gold")
        if args.observe_gold:
            summary["gold_observed"] = observe_gold(args.repo_root, load_gold(args.gold), args.out / "gold_observed")
    except (common.StageProblem, ValueError, KeyError) as error:
        print(f"PROBLEM: {error}")
        return 1
    common.write_json(args.out / "testgen_summary.json", summary)
    print(json.dumps({m: ({"coverage": r["coverage"], "generated": r["generated"], "replay": r["replay"]} if r else None)
                      for m, r in summary["measures"].items()}, indent=2, sort_keys=True))
    print("gold:", summary["gold"]["states"])
    for measure_id, r in summary["measures"].items():
        if r is None:
            print(f"{measure_id}: BLOCKED (see 'blocked')")
    if summary.get("blocked"):
        print("BLOCKED by registered defect(s): " + ", ".join(f"{b['measure']} ({b['card']})" for b in summary["blocked"]))
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
