"""RT-D stage 2: which measures the synthetic cohort actually exercises (AMUX-337).

Three public ``fhir4ds workload`` commands per measure, each in a subprocess:

* ``extract``  - the contract (every resource, element and value set the CQL asks for);
* ``assess``   - the contract answered against the cohort snapshot: each requirement is
                 ``assessed``, ``unavailable`` (with a reason) or ``not_applicable``;
* ``baseline`` - per-patient population flags on the snapshot.

The populations of a measure are taken from its official MeasureReports
(``expected.py``), not from the engine. Nothing unavailable is read as zero:
the reasons are counted and reported. A denominator of zero on this cohort is a
statement about the INPUT, and the output says so.
"""

from __future__ import annotations

import collections
from pathlib import Path

from . import common
from .dqm_stage import FIXTURE_DATA, measure_dir

WORKLOAD_CLI = "fhir4ds.cli"
PERIOD = ("2026-01-01", "2026-12-31")
# "Nontrivial coverage" for the representative-measure rule (README, "The representative measure"):
# at least this many requirements that the workload tool assessed with matching records.
# The tool's own status word is `assessed` (it has no `available` status).
MIN_AVAILABLE = 20


def suite_measures(repo_root: Path) -> list[str]:
    """Measure ids of the suite: the ``CMS<n>`` prefix of each case-directory name."""
    import re

    base = repo_root / FIXTURE_DATA / "input/tests/measure"
    ids = {m.group(1) for p in base.glob("*") if p.is_dir() for m in [re.match(r"([A-Z]+\d+)", p.name)] if m}
    return sorted(ids)


def library_path(repo_root: Path, measure_id: str) -> Path:
    cql_dir = repo_root / FIXTURE_DATA / "input/cql"
    found = sorted(cql_dir.glob(f"{measure_dir(repo_root, measure_id).name}.cql"))
    if len(found) != 1:
        raise common.StageProblem(f"{measure_id}: expected one library under {cql_dir}, found {len(found)}")
    return found[0]


def summarise_assessment(assessment: dict) -> dict:
    """Pure: counts that keep every unavailable reason visible."""
    rows = assessment["requirements"]
    reasons = collections.Counter(
        reason for row in rows for reason in _reasons(row)
    )
    return {
        "requirements": len(rows),
        "status": dict(sorted(collections.Counter(row["status"] for row in rows).items())),
        "unavailable_reasons": dict(sorted(reasons.items())),
        "assessed_with_matching_records": sum(
            1 for row in rows if row["status"] == "assessed" and (row.get("matching_records") or 0) > 0
        ),
        "assessed_without_match_count": sum(
            1 for row in rows if row["status"] == "assessed" and row.get("matching_records") is None
        ),
        "by_resource_type": dict(sorted(
            collections.Counter(row["resource_type"] or "(none)" for row in rows).items()
        )),
        "contract_coverage": assessment["contract"]["coverage"],
        "resource_types_without_matching_records": sorted(
            {row["resource_type"] for row in rows
             if row["status"] == "assessed" and row.get("matching_records") == 0 and row["resource_type"]}
        ),
    }


def _failure(proc, step: str, allowed: tuple[int, ...]) -> str | None:
    """The failure of a workload command, as text; ``None`` when its exit code is one of ``allowed``."""
    if proc.returncode in allowed:
        return None
    return f"workload {step} exited {proc.returncode}: {(proc.stdout + proc.stderr).strip()[-400:]}"


def _reasons(row: dict) -> list[str]:
    reasons = []
    for item in row.get("unavailable_inputs") or []:
        reasons.append(item.get("reason") if isinstance(item, dict) else str(item))
    return [r or "unspecified" for r in reasons]


def summarise_flags(flags: dict[str, dict[str, bool]]) -> dict:
    """Pure: population counts over the cohort's patients (a count of 0 is reported as 0)."""
    names = sorted({name for value in flags.values() for name in value})
    return {
        "patients": len(flags),
        "in_population": {name: sum(1 for v in flags.values() if v.get(name)) for name in names},
    }


def qualifies(summary: dict, assessment: dict, *, minimum: int = MIN_AVAILABLE) -> bool:
    """Pure: the stated rule for "a representative measure with nontrivial coverage"."""
    retrieves_unavailable = any(
        row["status"] == "unavailable" and row.get("kind") == "retrieve" for row in assessment["requirements"]
    )
    return summary["assessed_with_matching_records"] >= minimum and not retrieves_unavailable


def valueset_arguments(repo_root: Path, measure_id: str, valuesets: Path, workdir: Path) -> list[str]:
    """``--valuesets`` for the workload commands: the shared vocabulary and the measure's own bundle.

    Without the measure's own bundle the value sets it declares that the shared vocabulary does not
    hold are unknown membership, and a population comes out false for that reason alone.
    """
    from .benchmark import materialise_valuesets

    args = ["--valuesets", str(valuesets)]
    bundle = _own_bundle(repo_root, measure_id)
    if bundle is None:
        return args  # the measure ships no bundle of its own: the shared vocabulary is all there is
    # A bundle that holds no ValueSet raises here on purpose: that is not a result to pass over.
    return args + ["--valuesets", str(materialise_valuesets(bundle, workdir / "value_sets"))]


def _own_bundle(repo_root: Path, measure_id: str) -> Path | None:
    """The measure's own value-set bundle in the official content, or ``None`` when it has none."""
    library = library_path(repo_root, measure_id)
    path = (repo_root / FIXTURE_DATA / "bundles/measure" / library.stem / f"{library.stem}-files"
            / f"valuesets-{library.stem}-bundle.json")
    return path if path.exists() else None


def assess_measure(repo_root: Path, measure_id: str, snapshot: Path, out_dir: Path, valuesets: Path,
                   populations: dict[str, list[str]] | None = None, *, strict: bool = True) -> dict:
    """Assess one measure.

    ``strict`` (the measures named on the command line): a failed command, a report that cannot be
    read or a failed population baseline is a PROBLEM. Without it (the whole-suite table) the
    failure is recorded and the measure cannot qualify.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    library = library_path(repo_root, measure_id)
    include_dir = library.parent
    common_args = ["--include-dir", str(include_dir)]
    extract = common.run_command(common.module_command(
        WORKLOAD_CLI, "workload", "extract", str(library), "--id", measure_id, "--kind", "measure",
        *common_args, "--output", str(out_dir / "contract.json")), cwd=repo_root)
    assess = common.run_command(common.module_command(
        WORKLOAD_CLI, "workload", "assess", "--contract", str(out_dir / "contract.json"),
        "--db", str(snapshot), *valueset_arguments(repo_root, measure_id, valuesets, out_dir),
        "--output", str(out_dir / "assessment.json")),
        cwd=repo_root)
    record: dict = {"measure": measure_id, "extract_exit": extract.returncode, "assess_exit": assess.returncode}
    # exit 0/1: the assessment ran (1 = with unavailable inputs); the file is the result.
    # exit 2: invalid input, or a file that cannot be read - not a result.
    failed = _failure(extract, "extract", (0,)) or _failure(assess, "assess", (0, 1))
    if failed is None and not (out_dir / "assessment.json").exists():
        failed = "assess wrote no assessment.json"
    if failed is not None:
        record["assessment_error"] = failed
        record["qualifies"] = False
        if strict:
            raise common.StageProblem(f"{measure_id}: {failed}")
        return record
    assessment = common.read_json(out_dir / "assessment.json")
    record["assessment"] = summarise_assessment(assessment)
    if populations:
        args = [a for label, defines in sorted(populations.items()) for a in ("--population", f"{label}={defines[0]}")]
        baseline = common.run_command(common.module_command(
            WORKLOAD_CLI, "workload", "baseline", str(library), "--db", str(snapshot), "--workload-id", measure_id,
            *args, *common_args, *valueset_arguments(repo_root, measure_id, valuesets, out_dir),
            "--allow-unloaded-valuesets",
            "--parameter", f"Measurement Period={PERIOD[0]}..{PERIOD[1]}", "--output", str(out_dir / "baseline.json")),
            cwd=repo_root)
        if baseline.returncode != 0:
            # The assessment stands; population flags are an extra a measure's definitions may not support here.
            record["populations_error"] = f"workload baseline exited {baseline.returncode}: {baseline.stderr.strip()[-400:]}"
            if strict:
                raise common.StageProblem(f"{measure_id}: {record['populations_error']}")
        elif baseline.returncode == 0:
            record["populations"] = summarise_flags(common.read_json(out_dir / "baseline.json")["flags"])
            record["population_caveat"] = (
                "--allow-unloaded-valuesets: value sets missing from the fixture vocabulary were treated as unknown "
                "membership (a value set in neither the shared vocabulary nor the measure's own bundle), so a false "
                "flag may mean 'not loaded', not 'in population'"
            )
    record["qualifies"] = qualifies(record["assessment"], assessment)
    return record


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    from .expected import expected_flags_for_measure

    parser = argparse.ArgumentParser(description="Which measures the cohort exercises (input coverage, not care)")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--measures", default="CMS125,CMS50", help="always assessed, with population flags")
    parser.add_argument("--all", action="store_true", help="also assess every measure of the suite (selection table)")
    args = parser.parse_args(argv)
    try:
        args.repo_root = common.require_repo_root(args.repo_root)
    except common.StageProblem as error:
        print(f"PROBLEM: {error}")
        return 2
    args.out = args.out.resolve()  # product commands run with other working directories: never a relative output path
    valuesets = args.repo_root / FIXTURE_DATA / "input/vocabulary/valueset"
    try:
        table = {}
        for measure_id in args.measures.split(","):
            pops: dict[str, list[str]] = {}
            for flags in expected_flags_for_measure(measure_dir(args.repo_root, measure_id)).values():
                for name in flags:
                    pops.setdefault(name, [name])
            table[measure_id] = assess_measure(args.repo_root, measure_id, args.snapshot, args.out / measure_id,
                                               valuesets, pops)
        selected = None
        if args.all:
            for measure_id in suite_measures(args.repo_root):
                if measure_id in table:
                    continue
                try:
                    table[measure_id] = assess_measure(args.repo_root, measure_id, args.snapshot,
                                                       args.out / measure_id, valuesets, strict=False)
                except common.StageProblem as error:
                    table[measure_id] = {"measure": measure_id, "qualifies": False, "assessment_error": str(error)[:300]}
            for measure_id, record in sorted(table.items()):
                if measure_id not in args.measures.split(",") and record["qualifies"]:
                    selected = measure_id
                    break
            if selected is not None:
                populations = {name: [name] for flags in expected_flags_for_measure(
                    measure_dir(args.repo_root, selected)).values() for name in flags}
                table[selected] = assess_measure(args.repo_root, selected, args.snapshot, args.out / selected,
                                                 valuesets, populations)
        result = {"cohort_snapshot": str(args.snapshot), "period": list(PERIOD), "minimum_assessed_with_matches": MIN_AVAILABLE,
                  "representative_measure": selected, "measures": table,
                  "reading": "Counts describe what the cohort's input contains. A zero population is missing input evidence, not care performance. "
                             "Population flags come from workload baseline, which answers false for an official passing case with value sets "
                             "supplied (FHIR4-181): read every in_population count as a lower bound until that card is resolved; the "
                             "requirement counts do not depend on it."}
    except (common.StageProblem, ValueError) as error:
        print(f"PROBLEM: {error}")
        return 1
    common.write_json(args.out / "cohort_assessment.json", result)
    print(json.dumps({m: {"populations": (r.get("populations") or {}).get("in_population"),
                          "status": (r.get("assessment") or {}).get("status"),
                          "assessed_with_matching_records": (r.get("assessment") or {}).get("assessed_with_matching_records")}
                      for m, r in result["measures"].items()}, indent=2, sort_keys=True))
    print("representative measure:", selected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
