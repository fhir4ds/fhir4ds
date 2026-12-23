"""RT-D stage 1: official eCQM cases through the normal DQM entry point (AMUX-337).

The measure runs through the conformance CLI in a subprocess. The ACTUAL flags
are read from its ``results/<ID>.csv``; the EXPECTED flags come from
``expected.py`` (the MeasureReport files), never from the engine. The engine's
own ``match`` column is ignored: on this tree it is true for every row
(FHIR4-173). Digests are the CLI's own (``content_digests.json``) and are
compared with the release gate record when the tree carries one.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from . import common
from .expected import expected_flags_for_measure

SUITE = "qi-core-2025"
CONFORMANCE_CLI = "fhir4ds.dqm.tests.conformance.cli"
GATE_RECORD = Path("conformance/reports/dqm_report.json")
FIXTURE_DATA = Path("tests/data/ecqm-content-qicore-2025")


def measure_dir(repo_root: Path, measure_id: str) -> Path:
    """The one official case directory of a measure (its name starts with the id)."""
    base = repo_root / FIXTURE_DATA / "input/tests/measure"
    found = sorted(p for p in base.glob(f"{measure_id}FHIR*") if p.is_dir())
    if len(found) != 1:
        raise common.StageProblem(
            f"{measure_id}: expected one case directory named {measure_id}FHIR* under {base.resolve()}, found "
            f"{len(found)}" + ("" if base.is_dir() else " (that directory does not exist: run 'git submodule update "
                                                               "--init tests/data/ecqm-content-qicore-2025')"))
    return found[0]


def compare_populations(actual_rows: list[dict], expected: dict[str, dict[str, bool]]) -> dict:
    """Pure comparison of actual flags (conformance CSV rows) with expected flags.

    A population the report does not list is expected false (a report lists the
    populations it measured); how often that happens is reported, not hidden. A population the
    reports expect that is missing from the results is a disagreement: an expected population
    that was never evaluated is not a pass.
    """
    disagreements = []
    absent = 0
    if len(actual_rows) != len(expected):
        disagreements.append({"kind": "patient-count", "actual": len(actual_rows), "expected": len(expected)})
    for row in actual_rows:
        patient_id = row["patient_id"]
        if patient_id not in expected:
            disagreements.append({"patient_id": patient_id, "kind": "patient-not-in-reports"})
            continue
        want = expected[patient_id]
        for name in sorted(set(row) | set(want)):
            if name == "patient_id":
                continue
            if name not in row:
                if want[name]:
                    disagreements.append({"patient_id": patient_id, "population": name, "kind": "not-evaluated"})
                continue
            if name not in want:
                absent += 1
            if common.parse_bool(row[name]) is not want.get(name, False):
                disagreements.append({"patient_id": patient_id, "population": name, "kind": "flag"})
    return {"patients": len(actual_rows), "disagreements": disagreements, "flags_absent_in_report": absent}


def read_actual(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as handle:
        return [
            {k: v for k, v in row.items() if not k.startswith("expected_") and k != "match"}
            for row in csv.DictReader(handle)
        ]


def run_measures(repo_root: Path, out_dir: Path, measure_ids: list[str]) -> dict:
    """Run the measures, write ``populations_<ID>.json``, return the stage summary."""
    out_dir.mkdir(parents=True, exist_ok=True)
    command = common.module_command(
        CONFORMANCE_CLI, "--suite", SUITE, "--measure", ",".join(measure_ids), "--output", str(out_dir), "--cell-digests"
    )
    (out_dir / "conformance_command.txt").write_text(" ".join(command) + "\n", encoding="utf-8")
    proc = common.run_command(command, cwd=repo_root)
    (out_dir / "conformance.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        raise common.StageProblem(f"conformance CLI exited {proc.returncode} for {measure_ids}; see {out_dir / 'conformance.log'}")
    digests = common.read_json(out_dir / "content_digests.json")["measures"]
    gate = _gate_record(repo_root)
    summary = {"suite": SUITE, "gate_record": bool(gate), "measures": {}}
    for measure_id in measure_ids:
        rows = read_actual(out_dir / "results" / f"{measure_id}.csv")
        expected = expected_flags_for_measure(measure_dir(repo_root, measure_id))
        comparison = compare_populations(rows, expected)
        record = {
            "comparison": comparison,
            "content": digests[measure_id],
            "timings_ms": common.read_json(out_dir / "stats" / f"{measure_id}.json")["timings_ms"],
            "gate_digest_equal": None,
        }
        if gate is not None:
            if measure_id not in gate:
                raise common.StageProblem(f"{measure_id}: the gate record {GATE_RECORD} does not hold this measure")
            mine, theirs = digests[measure_id], gate[measure_id]["content"]
            record["gate_digest_equal"] = {
                "normalised": mine["digest_normalised"] == theirs["digest_normalised"],
                "exact": mine["digest_exact"] == theirs["digest_exact"],
            }
        common.write_json(out_dir / f"populations_{measure_id}.json", record)
        summary["measures"][measure_id] = {
            "patients": comparison["patients"],
            "disagreements": len(comparison["disagreements"]),
            "digest_normalised": digests[measure_id]["digest_normalised"],
            "gate_digest_equal": record["gate_digest_equal"],
        }
        if comparison["disagreements"]:
            raise common.StageProblem(
                f"{measure_id}: {len(comparison['disagreements'])} expected/actual disagreements against the "
                "MeasureReport files; a reproduced defect is a bug-fix card, never an edited expectation"
            )
        if record["gate_digest_equal"] and not all(record["gate_digest_equal"].values()):
            raise common.StageProblem(f"{measure_id}: content digest differs from the release gate record {GATE_RECORD}")
    return summary


def _gate_record(repo_root: Path) -> dict | None:
    path = repo_root / GATE_RECORD
    if not path.exists():
        return None
    record = common.read_json(path)
    return record.get("measures", record)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Official eCQM cases: expected vs actual populations and digests")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--measures", default="CMS125,CMS50")
    args = parser.parse_args(argv)
    try:
        args.repo_root = common.require_repo_root(args.repo_root)
    except common.StageProblem as error:
        print(f"PROBLEM: {error}")
        return 2
    args.out = args.out.resolve()  # product commands run with other working directories: never a relative output path
    try:
        summary = run_measures(args.repo_root, args.out, args.measures.split(","))
    except (common.StageProblem, ValueError) as error:
        print(f"PROBLEM: {error}")
        return 1
    common.write_json(args.out / "populations_summary.json", summary)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
