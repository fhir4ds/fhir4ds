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

    The gate passes only on the WHOLE matrix, so everything is reported independently (PR133-R01):

    * **Identity.** Exactly one row per expected patient. A repeated id is ``patient-duplicate``,
      an expected patient without a row is ``patient-missing``, a row for nobody's report is
      ``patient-not-in-reports``. Equal row counts prove nothing: every id is checked.
    * **Populations.** The measure's populations are the names of the expected matrix (the union
      over its patients). EVERY one of them is verified for EVERY patient, false as much as true.
      A cell the row does not hold is ``not-evaluated``: a population that was not evaluated is
      not a false one. A cell that is not exactly ``True`` or ``False`` (empty, null, unavailable,
      a short or long row) is ``unavailable-value``; it is never read as false.
    * **Extra columns.** A column that no MeasureReport defines is not a population this oracle
      knows, so nothing independent can verify it: it is reported once as ``column-not-in-reports``
      and fails the gate. It is not ignored, and its cells are not compared to a made-up false.
    """
    disagreements = []
    seen: dict[str, int] = {}
    populations = sorted({name for flags in expected.values() for name in flags})
    for name in sorted({name for row in actual_rows for name in row} - {"patient_id"} - set(populations)):
        disagreements.append({"population": name, "kind": "column-not-in-reports"})
    if len(actual_rows) != len(expected):
        disagreements.append({"kind": "patient-count", "actual": len(actual_rows), "expected": len(expected)})
    absent = 0
    for row in actual_rows:
        patient_id = row.get("patient_id")
        if not isinstance(patient_id, str) or not patient_id:
            disagreements.append({"patient_id": patient_id, "kind": "unavailable-patient-id"})
            continue
        if patient_id in seen:
            disagreements.append({"patient_id": patient_id, "kind": "patient-duplicate"})
        seen[patient_id] = seen.get(patient_id, 0) + 1
        if patient_id not in expected:
            disagreements.append({"patient_id": patient_id, "kind": "patient-not-in-reports"})
            continue
        want = expected[patient_id]
        for name in populations:
            if name not in row:
                absent += 1
                disagreements.append({"patient_id": patient_id, "population": name, "kind": "not-evaluated"})
                continue
            actual = _flag(row[name])
            if actual is None:
                disagreements.append({"patient_id": patient_id, "population": name, "kind": "unavailable-value",
                                      "value": row[name]})
            elif actual is not _expected_flag(want.get(name, False), patient_id, name):
                disagreements.append({"patient_id": patient_id, "population": name, "kind": "flag"})
    for patient_id in sorted(set(expected) - set(seen)):
        disagreements.append({"patient_id": patient_id, "kind": "patient-missing"})
    return {"patients": len(actual_rows), "expected_patients": len(expected), "disagreements": disagreements,
            "flags_absent_in_report": absent}


def _flag(value: object) -> bool | None:
    """The two spellings of a population flag; ``None`` for any other cell (never a false)."""
    if value == "True":
        return True
    if value == "False":
        return False
    return None


def _expected_flag(value: object, patient_id: str, name: str) -> bool:
    if not isinstance(value, bool):
        raise common.StageProblem(f"the expected matrix holds {value!r} for {patient_id}/{name}, not a Boolean")
    return value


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
            "expected_patients": comparison["expected_patients"],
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
