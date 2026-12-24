"""Run the RT-B reference workflow: ``python -m rt_b.run --dataset-root DIR --out DIR``.

Every step calls the installed ``fhir4ds`` command line in a subprocess, so the
workflow exercises the documented commands rather than an import path. This
module does I/O only; the rules it checks against live in ``reconcile``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb

from . import reconcile, synthea
from . import scenarios as scenario_module

MAPPING = synthea.ROOT / "mappings" / "synthea_v4_csv.json"
CLAIM_TYPES = ("ExplanationOfBenefit", "Patient", "Coverage", "Organization")
# The delivery the import gate and the snapshot are built from. Its scenario is
# a required dependency of every run, whatever subset was asked for.
REQUIRED_SCENARIO = "first_delivery"
REQUIRED_DELIVERY = "delivery-1"
# Where the previous run's ``work`` directory waits while a new one is validated.
PREVIOUS_WORK = ".work.previous"


def fhir4ds_command() -> list[str]:
    """The installed ``fhir4ds`` console script, or its entry point as a fallback.

    ``fhir4ds.cli.main.main`` RETURNS its exit code; a console script passes it to
    ``sys.exit``, so the fallback must do the same. Calling ``main()`` bare turns
    every failure into exit 0 (found by the conductor on a stack without the
    console script: a refused delivery was read as accepted).
    """
    script = Path(sys.executable).parent / "fhir4ds"
    if script.is_file():
        return [str(script)]
    return [sys.executable, "-c", "import sys; from fhir4ds.cli.main import main; sys.exit(main())"]


def child_env() -> dict[str, str]:
    """The environment for a spawned command: this process's ``fhir4ds`` first on ``PYTHONPATH``.

    A subprocess does not inherit ``sys.path``. When the checkout under test
    reached this process another way (the working directory, a ``.pth`` file),
    a spawned command would import whichever ``fhir4ds`` is installed. Putting
    the package's own directory first makes every child import what this
    process imported; ``assert_same_product`` checks that it did.
    """
    import fhir4ds

    root = str(Path(fhir4ds.__file__).resolve().parent.parent)
    inherited = os.environ.get("PYTHONPATH")
    return {**os.environ, "PYTHONPATH": os.pathsep.join([root, *([inherited] if inherited else [])])}


def _cli_product() -> tuple[str, str]:
    """The ``fhir4ds`` the spawned command imports: ``(version, path)``."""
    proc = subprocess.run(
        [sys.executable, "-c", "import fhir4ds; print(fhir4ds.__version__, fhir4ds.__file__)"],
        capture_output=True,
        text=True,
        check=True,
        env=child_env(),
    )
    version, path = proc.stdout.strip().split(" ", 1)
    return version, str(Path(path).resolve().parent)


def assert_same_product() -> dict[str, str]:
    """Fail unless the spawned CLI runs the same ``fhir4ds`` this process imported.

    With several checkouts installed on a machine the interpreter can resolve one
    copy in the test process and another in a subprocess; every result would then
    describe a product that was never under test.
    """
    import fhir4ds

    here = str(Path(fhir4ds.__file__).resolve().parent)
    version, there = _cli_product()
    if Path(there) != Path(here):
        raise RuntimeError(
            "the fhir4ds command runs a different copy of the package than this process: "
            f"this process imports {fhir4ds.__version__} from {here}, the command imports {version} from {there}"
        )
    return {"version": version, "path": there}


def run_cli(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        [*fhir4ds_command(), *args], capture_output=True, text=True, check=False, env=child_env()
    )
    return proc.returncode, proc.stdout, proc.stderr


def extract_json(text: str, require: str | None = None) -> dict[str, Any] | None:
    """A JSON object the CLI printed: pretty-printed or on one line.

    ``fhir4ds claims convert`` prints two objects, a short ``loaded_resources``
    count and then the conversion report. ``require`` names a key the wanted
    object carries; without it the first object is returned.
    """
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    for match in re.finditer(r"(?m)^\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start() :])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            if require is None:
                return value
            if require in value:
                return value
            objects.append(value)
    return None


def load_ndjson_dir(out_dir: Path) -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = []
    for path in sorted(Path(out_dir).glob("*.ndjson")):
        with path.open(encoding="utf-8") as handle:
            resources.extend(json.loads(line) for line in handle if line.strip())
    return resources


def write_mapping(source: Path, delivery_id: str, dest: Path) -> Path:
    """The public mapping with this delivery's id; nothing else changes."""
    mapping = json.loads(Path(source).read_text())
    mapping["delivery_id"] = delivery_id
    Path(dest).write_text(json.dumps(mapping, indent=2) + "\n")
    return dest


def header_rows(con) -> list[dict[str, Any]]:
    cur = con.execute(
        "SELECT claim_id, claim_version, cancel_flag, beneficiary_id, "
        "total_submitted, total_paid, patient_paid FROM synthea_contract_medical_header"
    )
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]


def db_state(con) -> dict[str, Any]:
    """Digests of the loaded claims state in the database (empty before the first load)."""
    if not con.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name IN ('resources', 'claims_active_state')"
    ).fetchone()[0] == 2:
        return {
            "resource_count": 0,
            "resource_digest": reconcile.normalized_digest([]),
            "content_digest": reconcile.content_digest([]),
            "active_state_count": 0,
            "active_state_digest": reconcile.state_digest([]),
        }
    rows = con.execute(
        "SELECT id, resourceType, resource FROM resources "
        f"WHERE resourceType IN {CLAIM_TYPES!r} ORDER BY id"
    ).fetchall()
    resources = [json.loads(r[2]) for r in rows]
    state = con.execute("SELECT * FROM claims_active_state").fetchall()
    return {
        "resource_count": len(resources),
        "resource_digest": reconcile.normalized_digest(resources),
        "content_digest": reconcile.content_digest(resources),
        "active_state_count": len(state),
        "active_state_digest": reconcile.state_digest(state),
    }


def _full(state: dict[str, Any]) -> str:
    """Everything stored: content, provenance and active state."""
    payload = json.dumps([state["resource_digest"], state["active_state_digest"]])
    return hashlib.sha256(payload.encode()).hexdigest()


def _content(state: dict[str, Any]) -> str:
    """The claims themselves, without provenance, plus the active state."""
    payload = json.dumps([state["content_digest"], state["active_state_digest"]])
    return hashlib.sha256(payload.encode()).hexdigest()


def first_delivery_dir(work: Path) -> Path:
    """The NDJSON the import gate, the identity stage and the snapshot read."""
    return work / REQUIRED_SCENARIO / REQUIRED_DELIVERY / "out"


def import_isolation(ndjson_dir: Path, work: Path, refused: str | None = None) -> dict[str, Any]:
    """Import a delivery's NDJSON into a fresh database and compare it to the files.

    Two empty sides are not equal evidence. A refused delivery, an absent
    directory, no files or no resources make the check ``unavailable`` with the
    reason, and both equalities read ``False``.
    """
    import fhir4ds

    ndjson_dir = Path(ndjson_dir)
    state: dict[str, Any] = {
        "directory": str(ndjson_dir),
        "files": 0,
        "loaded": 0,
        "on_disk": 0,
        "ids_equal": False,
        "digest_equal": False,
        "unavailable": None,
    }
    reason = refused
    files = sorted(ndjson_dir.glob("*.ndjson")) if reason is None and ndjson_dir.is_dir() else []
    if reason is None and not ndjson_dir.is_dir():
        reason = f"no NDJSON directory at {ndjson_dir}"
    elif reason is None and not files:
        reason = f"no NDJSON files in {ndjson_dir}"
    if reason is not None:
        return {**state, "unavailable": reason}

    fresh = work / "import_fresh.duckdb"
    if fresh.exists():
        fresh.unlink()
    con = fhir4ds.create_connection(str(fresh))
    loader = fhir4ds.FHIRDataLoader(con)
    loaded = sum(loader.load_ndjson(str(path), strict=True) for path in files)
    rows = con.execute("SELECT id, resourceType, resource FROM resources").fetchall()
    resources = [json.loads(r[2]) for r in rows]
    on_disk = load_ndjson_dir(ndjson_dir)
    state.update(files=len(files), loaded=loaded, on_disk=len(on_disk))
    if not loaded:
        return {**state, "unavailable": f"the NDJSON files in {ndjson_dir} hold no resources"}
    state["ids_equal"] = sorted(r["id"] for r in resources) == sorted(r["id"] for r in on_disk)
    state["digest_equal"] = reconcile.normalized_digest(resources) == reconcile.normalized_digest(on_disk)
    return state


def import_problems(state: dict[str, Any]) -> list[str]:
    """The NDJSON import gate as readable problems: one per failed check.

    An unavailable import is one problem: nothing was loaded, so the two equalities
    are false for the same reason and are not reported again.
    """
    if state["unavailable"]:
        return [f"ndjson_import: unavailable, {state['unavailable']}"]
    problems = []
    if not state["ids_equal"]:
        problems.append("ndjson_import: a fresh database loaded from the NDJSON holds other resource ids than the files")
    if not state["digest_equal"]:
        problems.append("ndjson_import: a fresh database loaded from the NDJSON differs from the files")
    return problems


def lifecycle_problems(report: dict[str, Any]) -> list[str]:
    """Every declared check a lifecycle report fails: the scenarios AND the import gate.

    The one verdict both entry points share, so the combined run cannot pass a
    delivery the standalone one refuses.
    """
    return [p for s in report["scenarios"] for p in s["problems"]] + import_problems(report["ndjson_import"])


def run_scenario(scenario, db_source: Path, work: Path) -> dict[str, Any]:
    """Deliver every delivery of one scenario into a copy of the prepared database."""
    scenario_dir = work / scenario.name
    scenario_dir.mkdir(parents=True)
    db_path = scenario_dir / "state.duckdb"
    shutil.copyfile(db_source, db_path)
    all_resources: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    # DuckDB allows one writer per file: the connection is held only while this
    # process reads or changes rows, never while the CLI subprocess runs.
    with duckdb.connect(str(db_path)) as previous_con:
        previous = db_state(previous_con)
    for delivery in scenario.deliveries:
        with duckdb.connect(str(db_path)) as con:
            for statement in delivery.overlays:
                con.execute(statement)
            counts = synthea.contract_row_counts(con)
            headers = header_rows(con)
            claim_beneficiary = {str(h["claim_id"]): str(h["beneficiary_id"]) for h in header_rows(con)}
        mapping = write_mapping(MAPPING, delivery.delivery_id, scenario_dir / f"mapping_{delivery.delivery_id}.json")
        out = scenario_dir / delivery.delivery_id / "out"
        code, stdout, stderr = run_cli(
            ["claims", "convert", str(mapping), "--out", str(out), "--load", "--db", str(db_path)]
        )
        report = extract_json(stdout, require="mapping_id")
        loaded = extract_json(stdout, require="loaded_resources")
        resources = load_ndjson_dir(out) if out.is_dir() else []
        with duckdb.connect(str(db_path)) as con:
            after = db_state(con)
        accepted = code == 0
        result: dict[str, Any] = {
            "delivery_id": delivery.delivery_id,
            "purpose": delivery.purpose,
            "exit_code": code,
            "accepted": accepted,
            "expected_accepted": delivery.accepted,
            "overlays": len(delivery.overlays),
            "output_digest": reconcile.normalized_digest(resources),
            "content_digest": reconcile.content_digest(resources),
            "provenance_deliveries": sorted(
                {tuple(v) for v in reconcile.provenance_deliveries(resources).values()}
            ),
            "db_before": _full(previous),
            "db_after": _full(after),
            "state_unchanged": _full(previous) == _full(after),
            "content_unchanged": _content(previous) == _content(after),
            "report_parsed": report is not None,
            "findings": dict(sorted(
                Counter(
                    f"{f.get('severity')} {f.get('rule')}" for f in (report or {}).get("findings", [])
                ).items()
            )),
            "finding_count": len((report or {}).get("findings", [])),
            "loaded_resources": (loaded or {}).get("loaded_resources"),
            "profile_coverage": sorted(
                f"{item.get('status')} {item.get('element')}" for item in (report or {}).get("coverage", [])
            ),
            "refusal_reason_expected": delivery.refusal_reason,
            "refusal_reason_seen": delivery.refusal_reason in stdout + stderr if delivery.refusal_reason else None,
        }
        if accepted:
            all_resources.extend(resources)
        result["reconciliation"] = reconcile.reconciliation_table(counts, resources, accepted)
        result["disagreements"] = reconcile.compare_active_state(
            reconcile.expected_active_state(headers), reconcile.state_from_resources(all_resources)
        )
        result["version_disagreements"] = reconcile.compare_versions(
            reconcile.expected_versions(headers), reconcile.observed_versions(all_resources)
        )
        result["patient_isolation_violations"] = reconcile.patient_isolation_violations(all_resources, claim_beneficiary)
        result["version_isolation_violations"] = reconcile.version_isolation_violations(all_resources)
        if not accepted:
            result["stderr_tail"] = stderr.strip().splitlines()[-3:]
        results.append(result)
        previous = after
    return {"scenario": scenario.name, "description": scenario.description, "deliveries": results}


def scenario_problems(result: dict[str, Any]) -> list[str]:
    """Every declared check a scenario's result fails, as readable sentences."""
    problems: list[str] = []
    for d in result["deliveries"]:
        tag = f"{result['scenario']}/{d['delivery_id']}"
        if d["accepted"] != d["expected_accepted"]:
            problems.append(f"{tag}: exit code {d['exit_code']} but acceptance was expected to be {d['expected_accepted']}")
        unaccounted = sum(r["unaccounted"] for r in d["reconciliation"])
        if d["accepted"] and not d["report_parsed"]:
            problems.append(f"{tag}: the conversion report could not be read; findings are unknown")
        if d["accepted"] and unaccounted:
            problems.append(f"{tag}: {unaccounted} source row(s) unaccounted: " + ", ".join(f"{r['table']}={r['unaccounted']}" for r in d["reconciliation"] if r["unaccounted"]))
        if d["accepted"] and d["disagreements"]:
            problems.append(f"{tag}: current claim state differs from expected on {len(d['disagreements'])} claim(s); first {d['disagreements'][0]}")
        if d["accepted"] and d["version_disagreements"]:
            problems.append(f"{tag}: {len(d['version_disagreements'])} claim version(s) differ from the delivered amounts or status; first {d['version_disagreements'][0]}")
        if d["accepted"] and d["patient_isolation_violations"]:
            problems.append(f"{tag}: {len(d['patient_isolation_violations'])} resource(s) carry another patient's evidence")
        if d["accepted"] and d["version_isolation_violations"]:
            problems.append(f"{tag}: {len(d['version_isolation_violations'])} resource(s) carry another claim version's rows")
        if not d["expected_accepted"] and not d["state_unchanged"]:
            problems.append(f"{tag}: a refused delivery changed the stored state")
        if d["accepted"] and d["overlays"] == 0 and d["delivery_id"] != "delivery-1" and not d["content_unchanged"]:
            problems.append(f"{tag}: a repeat of unchanged data changed the claims content or the active state")
        if d["refusal_reason_seen"] is False:
            problems.append(f"{tag}: refused, but not for the declared reason ({d['refusal_reason_expected']!r})")
    return problems


def prepare_database(csv_dir: Path, db_path: Path) -> dict[str, int]:
    """Raw CSV -> contract tables, materialized so scenarios can add rows."""
    if db_path.exists():
        db_path.unlink()
    con = duckdb.connect(str(db_path))
    try:
        raw = synthea.load_synthea_csv(con, csv_dir)
        synthea.materialize(con)
        counts = synthea.contract_row_counts(con)
    finally:
        con.close()
    return {"raw": raw, "contract": counts}


def run_all(dataset_root: Path, out: Path, only: list[str] | None = None) -> dict[str, Any]:
    product = assert_same_product()
    out.mkdir(parents=True, exist_ok=True)
    work = out / "work"
    previous_work = out / PREVIOUS_WORK
    # The earlier run's deliveries are evidence too: they are moved aside, not
    # deleted, and kept for as long as the new run fails a check.
    if previous_work.exists():
        shutil.rmtree(previous_work)
    if work.exists():
        work.rename(previous_work)
    work.mkdir()
    csv_dir = Path(dataset_root) / "csv"
    source = work / "source.duckdb"
    prepared = prepare_database(csv_dir, source)
    probe = duckdb.connect(str(source))
    try:
        available = scenario_module.scenarios(probe)
    finally:
        probe.close()
    names = list(only or scenario_module.SCENARIO_NAMES)
    unknown = [n for n in names if n not in available]
    if unknown:
        raise SystemExit(f"unknown scenario(s): {unknown}; known: {list(available)}")
    # The first delivery is a dependency of everything after it: the import gate
    # and the snapshot are built from its NDJSON. A subset never omits it.
    names = list(dict.fromkeys([REQUIRED_SCENARIO, *names]))
    report: dict[str, Any] = {
        "dataset": str(dataset_root),
        "prepared": prepared,
        "product": product,
        "scenarios_requested": list(only) if only else None,
        "required_scenarios": [REQUIRED_SCENARIO],
        "scenarios": [],
    }
    for name in names:
        result = run_scenario(available[name], source, work)
        result["problems"] = scenario_problems(result)
        report["scenarios"].append(result)
    first = first_delivery_dir(work)
    first_result = next(
        (
            d
            for s in report["scenarios"]
            if s["scenario"] == REQUIRED_SCENARIO
            for d in s["deliveries"]
            if d["delivery_id"] == REQUIRED_DELIVERY
        ),
        None,
    )
    if first_result is None:
        raise RuntimeError(f"the {REQUIRED_SCENARIO} scenario has no {REQUIRED_DELIVERY} delivery")
    refused = (
        f"{REQUIRED_SCENARIO}/{REQUIRED_DELIVERY} was refused (exit code {first_result['exit_code']}); nothing to import"
        if not first_result["accepted"]
        else None
    )
    report["ndjson_import"] = {
        **import_isolation(first, work, refused),
        "scenario": REQUIRED_SCENARIO,
        "delivery_id": REQUIRED_DELIVERY,
    }
    if lifecycle_problems(report):
        report["previous_work"] = str(previous_work) if previous_work.exists() else None
    else:
        if previous_work.exists():
            shutil.rmtree(previous_work)
        report["previous_work"] = None
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_b.run", description=__doc__)
    parser.add_argument("--dataset-root", required=True, help="directory holding csv/ from a Synthea v4 export")
    parser.add_argument("--out", required=True, help="directory for the run report and scratch files")
    parser.add_argument("--scenario", action="append", help="run only this scenario (repeatable)")
    args = parser.parse_args(argv)
    report = run_all(Path(args.dataset_root), Path(args.out), args.scenario)
    (Path(args.out) / "lifecycle_report.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    problems = lifecycle_problems(report)
    for line in problems:
        print("PROBLEM", line)
    print(f"scenarios={len(report['scenarios'])} deliveries={sum(len(s['deliveries']) for s in report['scenarios'])} problems={len(problems)}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
