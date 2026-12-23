"""BCDA: a static public sample offline, and the CMS sandbox when credentials exist.

    python -m rt_b.bcda --sample-dir DIR --out DIR [--sandbox]

The static import needs no network and is what the offline tests run. The
sandbox step runs only when ``BCDA_CLIENT_ID`` and ``BCDA_CLIENT_SECRET`` are
both set in the environment; it always passes ``--environment sandbox`` and
never addresses production.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

from . import reconcile
from .run import assert_same_product, extract_json, run_cli

SANDBOX = "sandbox"
CLIENT_ID = "BCDA_CLIENT_ID"
CLIENT_SECRET = "BCDA_CLIENT_SECRET"
PATIENTS = "v3_Patient.ndjson"
COVERAGE = "v3_Coverage.ndjson"
EOBS = "v3_ExplanationOfBenefit.ndjson"
STATIC_FILES = (PATIENTS, COVERAGE, EOBS)
_PATIENT_FIELD = {COVERAGE: "beneficiary", EOBS: "patient"}


def _read_ndjson(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def _write_ndjson(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(reconcile.canonical_json(row) + "\n")


def _patient_id(resource: dict[str, Any], field: str) -> str:
    return (resource.get(field) or {}).get("reference", "").split("/")[-1]


def slice_static(sample_dir: Path, dest: Path, patient_count: int = 5) -> dict[str, int]:
    """Write the first ``patient_count`` patients with their coverage and explanations."""
    dest.mkdir(parents=True, exist_ok=True)
    patients = _read_ndjson(sample_dir / PATIENTS)[:patient_count]
    ids = {p["id"] for p in patients}
    _write_ndjson(dest / PATIENTS, patients)
    written = {PATIENTS: len(patients)}
    for name, field in _PATIENT_FIELD.items():
        rows = [r for r in _read_ndjson(sample_dir / name) if _patient_id(r, field) in ids]
        _write_ndjson(dest / name, rows)
        written[name] = len(rows)
    return written


def import_static(sample_dir: Path, db_path: Path) -> dict[str, Any]:
    """Load the sample through the public loader and reconcile it against the files."""
    import fhir4ds

    product = assert_same_product()
    if db_path.exists():
        db_path.unlink()
    con = fhir4ds.create_connection(str(db_path))
    loader = fhir4ds.FHIRDataLoader(con)
    on_disk = {name: _read_ndjson(sample_dir / name) for name in STATIC_FILES}
    loaded = {name: loader.load_ndjson(str(sample_dir / name), strict=True) for name in STATIC_FILES}
    rows = con.execute("SELECT id, resourceType, resource FROM resources").fetchall()
    con.close()
    resources = [json.loads(r[2]) for r in rows]
    by_type = Counter(r["resourceType"] for r in resources)
    patients = {r["id"] for r in resources if r["resourceType"] == "Patient"}
    without_patient = [
        r["id"]
        for r in resources
        if r["resourceType"] in _PATIENT_FIELD and _patient_id(r, _PATIENT_FIELD[r["resourceType"]]) not in patients
    ]
    flattened = [r for name in STATIC_FILES for r in on_disk[name]]
    return {
        "product": product,
        "files": {name: {"on_disk": len(on_disk[name]), "loaded": loaded[name]} for name in STATIC_FILES},
        "by_type": dict(sorted(by_type.items())),
        "patients": len(patients),
        "resources_without_patient": without_patient,
        "digest_equal": reconcile.normalized_digest(resources) == reconcile.normalized_digest(flattened),
        "profiles_on_eob": sorted(
            profile
            for r in resources
            if r["resourceType"] == "ExplanationOfBenefit"
            for profile in (r.get("meta", {}).get("profile") or [])
        ),
        "eob_status": dict(Counter(r.get("status") for r in resources if r["resourceType"] == "ExplanationOfBenefit")),
    }


def sandbox(out: Path) -> dict[str, Any]:
    """Exercise the CMS sandbox, or record exactly why it did not run."""
    missing = [name for name in (CLIENT_ID, CLIENT_SECRET) if not os.environ.get(name)]
    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"environment": SANDBOX, "ran": False}
    if missing:
        report["status"] = "blocked"
        report["blocker"] = f"not set in the environment: {', '.join(missing)}"
        return report
    db = out / "bcda_sandbox.duckdb"
    args = [
        "bcda", "sync", "--environment", SANDBOX,
        "--out", str(out / "ndjson"), "--db", str(db), "--json", str(out / "sync_report.json"),
    ]
    code, stdout, stderr = run_cli(args)
    report.update({"ran": True, "command": args, "exit_code": code, "stderr_tail": stderr.strip().splitlines()[-5:]})
    saved = out / "sync_report.json"
    report["sync_report"] = extract_json(stdout, require="job") or (json.loads(saved.read_text()) if saved.is_file() else None)
    list_args = ["bcda", "jobs", "--environment", SANDBOX, "--limit", "5"]
    list_code, list_out, list_err = run_cli(list_args)
    report["jobs"] = {"command": list_args, "exit_code": list_code, "report": extract_json(list_out), "stderr_tail": list_err.strip().splitlines()[-3:]}
    return report


def static_ok(static: dict[str, Any]) -> bool:
    return (
        static["digest_equal"]
        and not static["resources_without_patient"]
        and all(f["on_disk"] == f["loaded"] for f in static["files"].values())
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_b.bcda", description=__doc__)
    parser.add_argument("--sample-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--sandbox", action="store_true", help="also exercise the sandbox when credentials are set")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"static": import_static(Path(args.sample_dir), out / "bcda_static.duckdb")}
    if args.sandbox:
        report["sandbox"] = sandbox(out / "sandbox")
    (out / "bcda_report.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    static = report["static"]
    print(
        f"static: {static['by_type']} patients={static['patients']} "
        f"digest_equal={static['digest_equal']} without_patient={len(static['resources_without_patient'])}"
    )
    ok = static_ok(static)
    if "sandbox" in report:
        sandbox_report = report["sandbox"]
        print(f"sandbox: ran={sandbox_report['ran']} {sandbox_report.get('blocker', '')}")
        ok = ok and sandbox_report["exit_code"] == 0 if sandbox_report["ran"] else ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
