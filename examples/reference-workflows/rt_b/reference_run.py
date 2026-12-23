"""One command for the whole RT-B reference run on a dataset.

    python -m rt_b.reference_run --dataset-root DIR --out DIR

Order: lifecycle scenarios (ingestion) -> linkage (identity) -> snapshot for the
later workstreams. Each stage writes its own report; ``summary.json`` points at
them and states whether every check passed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from . import linkage as linkage_step
from . import reconcile
from . import run as runner


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_snapshot(dataset_root: Path, claims_ndjson: Path, linkage_out: Path, dest: Path) -> dict[str, Any]:
    """Gather clinical FHIR, claims FHIR, crosswalk, Linkage and digests in one directory."""
    if dest.exists():
        shutil.rmtree(dest)
    for name in ("clinical", "claims", "linkage"):
        (dest / name).mkdir(parents=True)
    files: dict[str, dict[str, Any]] = {}
    clinical: list[dict[str, Any]] = []
    for path in sorted((Path(dataset_root) / "fhir").glob("*.json")):
        target = dest / "clinical" / path.name
        shutil.copyfile(path, target)
        files[f"clinical/{path.name}"] = {"sha256": _sha256(target)}
        clinical.extend(e["resource"] for e in json.loads(path.read_text()).get("entry", []))
    for path in sorted(Path(claims_ndjson).glob("*.ndjson")):
        target = dest / "claims" / path.name
        shutil.copyfile(path, target)
        files[f"claims/{path.name}"] = {"sha256": _sha256(target)}
    for name in ("Linkage.ndjson", "crosswalk.json", "seeds.json"):
        target = dest / "linkage" / name
        shutil.copyfile(Path(linkage_out) / "linkage" / name, target)
        files[f"linkage/{name}"] = {"sha256": _sha256(target)}
    claims = runner.load_ndjson_dir(dest / "claims")
    manifest = {
        "dataset_root": str(dataset_root),
        "counts": {
            "clinical_resources": len(clinical),
            "clinical_patients": sum(1 for r in clinical if r.get("resourceType") == "Patient"),
            "claims_resources": len(claims),
            "claims_explanation_of_benefits": sum(1 for r in claims if r.get("resourceType") == "ExplanationOfBenefit"),
        },
        "normalized_digests": {
            "clinical": reconcile.normalized_digest(clinical),
            "claims": reconcile.normalized_digest(claims),
            "claims_content": reconcile.content_digest(claims),
        },
        "files": files,
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def reference_run(dataset_root: Path, out: Path, only: list[str] | None = None) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    lifecycle = runner.run_all(dataset_root, out, only)
    (out / "lifecycle_report.json").write_text(json.dumps(lifecycle, indent=2, default=str) + "\n")
    problems = [p for s in lifecycle["scenarios"] for p in s["problems"]]
    first = out / "work" / "first_delivery" / "delivery-1" / "out"
    try:
        link = linkage_step.run_linkage(dataset_root, first, out / "linkage")
    except Exception as error:  # noqa: BLE001 -- a failed stage is reported by name, never swallowed
        problems.append(f"linkage: the identity stage raised {type(error).__name__}: {error}")
        snapshot = build_snapshot(dataset_root, first, _empty_linkage(out / "linkage"), out / "snapshot")
        summary = _summary(dataset_root, problems, lifecycle, None, snapshot)
        (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        return summary
    (out / "linkage" / "linkage_report.json").write_text(json.dumps(link, indent=2, default=str) + "\n")
    for step in ("matching", "dedup"):
        if link[step].get("failed"):
            problems.append(f"linkage/{step}: {link[step].get('error')}")
        elif link[step]["precision"] != 1.0:
            problems.append(f"linkage/{step}: a pair that is not a duplicate was linked (precision {link[step]['precision']:.3f})")
    for row in link["crosswalk"]["claims_patients_unmatched"]:
        problems.append(f"linkage/crosswalk: claims Patient {row['claims_patient_id']} has no clinical patient")
    for row in link["crosswalk"]["field_disagreements"]:
        problems.append(f"linkage/crosswalk: {row['field']} differs for beneficiary {row['beneficiary_id']}")
    snapshot = build_snapshot(dataset_root, first, out / "linkage", out / "snapshot")
    summary = _summary(dataset_root, problems, lifecycle, link, snapshot)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


_IDENTITY_KEYS = {
    "matching": ("precision", "recall", "duplicate_pairs", "non_duplicate_pairs"),
    "dedup": ("precision", "recall", "labeled_clusters", "labeled_negatives"),
}


def _summary(
    dataset_root: Path, problems: list[str], lifecycle: dict[str, Any], link: dict[str, Any] | None, snapshot: dict[str, Any]
) -> dict[str, Any]:
    identity = (
        {
            "crosswalk_linked": link["crosswalk"]["linked"],
            **{
                step: (
                    {"failed": True, "error": link[step].get("error")}
                    if link[step].get("failed")
                    else {k: link[step][k] for k in keys}
                )
                for step, keys in _IDENTITY_KEYS.items()
            },
        }
        if link
        else None
    )
    return {
        "dataset_root": str(dataset_root),
        "ok": not problems,
        "problems": problems,
        "reports": {
            "lifecycle": "lifecycle_report.json",
            "linkage": "linkage/linkage_report.json" if link else None,
            "snapshot": "snapshot/manifest.json",
        },
        "identity": identity,
        "snapshot_counts": snapshot["counts"],
        "snapshot_digests": snapshot["normalized_digests"],
    }


def _empty_linkage(linkage_out: Path) -> Path:
    """Placeholder files for the snapshot when the identity stage did not complete.

    The snapshot is still built so the ingestion output is usable on its own; the
    summary names the stage that failed.
    """
    (linkage_out / "linkage").mkdir(parents=True, exist_ok=True)
    for name in ("Linkage.ndjson", "crosswalk.json", "seeds.json"):
        target = linkage_out / "linkage" / name
        if not target.is_file():
            target.write_text("" if name.endswith(".ndjson") else "{}\n")
    return linkage_out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_b.reference_run", description=__doc__)
    parser.add_argument("--dataset-root", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--scenario", action="append")
    args = parser.parse_args(argv)
    summary = reference_run(Path(args.dataset_root), Path(args.out), args.scenario)
    for line in summary["problems"]:
        print("PROBLEM", line)
    identity = summary["identity"]
    print(
        f"ok={summary['ok']} problems={len(summary['problems'])} | "
        + (f"crosswalk linked={identity['crosswalk_linked']} | " if identity else "identity stage incomplete | ")
        + (
            f"matching precision={identity['matching']['precision']:.3f} recall={identity['matching']['recall']:.3f} "
            f"(duplicates={identity['matching']['duplicate_pairs']}) | " + linkage_step.dedup_line(identity["dedup"])
            if identity
            else ""
        )
    )
    print(f"snapshot: {summary['snapshot_counts']}")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
