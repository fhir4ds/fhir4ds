"""One command for the whole RT-B reference run on a dataset.

    python -m rt_b.reference_run --dataset-root DIR --out DIR

Order: lifecycle scenarios (ingestion) -> linkage (identity) -> snapshot for the
later workstreams. Each stage writes its own report; ``summary.json`` points at
them and states whether every check passed. A snapshot is published only once
it is complete, and never replaces a previous one before that. A snapshot that was
merely produced (a check failed) is published with ``verified: false`` and never removes
the last verified one, which stays beside it as ``.snapshot.previous``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from . import identity, reconcile
from . import linkage as linkage_step
from . import run as runner

# What the snapshot carries from the identity stage. ``Linkage.ndjson`` holds
# only crosswalk assertions about this dataset's own patients; the matcher's
# Linkages over seeded duplicates stay in ``linkage.SEED_MATCHER_FILE``, which
# is a benchmark artifact and is not published.
LINKAGE_FILES = ("Linkage.ndjson", "crosswalk.json", "seeds.json")

# A relative or absolute FHIR reference to one resource: [base/]type/id.
# A versioned reference (``/_history/``) cannot be checked against a snapshot
# that holds no history, so it counts as unresolved.
_REFERENCE = re.compile(r"^(?:.*/)?([A-Za-z]+)/([A-Za-z0-9\-.]{1,64})(/_history/[A-Za-z0-9\-.]{1,64})?$")


class SnapshotError(ValueError):
    """The proposed snapshot is incomplete or inconsistent: nothing was published."""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inside(parent: Path, child: Path) -> bool:
    return child == parent or parent in child.parents


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def unresolved_linkage_references(linkages: list[Any], resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every Linkage item whose reference is not a resource present in ``resources``.

    Identity is typed: the reference's resource type and id must both be held.
    """
    identities = {(r.get("resourceType"), r.get("id")) for r in resources}
    found: list[dict[str, Any]] = []
    for index, linkage in enumerate(linkages):
        for position, item in enumerate(linkage.get("item") or []):
            reference = (item.get("resource") or {}).get("reference")
            match = _REFERENCE.match(reference) if isinstance(reference, str) else None
            if match is None or match[3] or (match[1], match[2]) not in identities:
                found.append({"linkage": index, "item": position, "reference": reference})
    return found


def build_snapshot(
    dataset_root: Path,
    claims_ndjson: Path,
    linkage_out: Path,
    dest: Path,
    *,
    verified: bool = False,
) -> dict[str, Any]:
    """Gather clinical FHIR, claims FHIR, crosswalk, Linkage and digests in one directory.

    Built in a staging directory beside ``dest`` and checked there; only a
    complete snapshot is published, by a rename that replaces ``dest`` in one
    step. A failure raises ``SnapshotError`` and leaves ``dest`` as it was.

    ``verified`` false publishes a snapshot that says so. When it replaces a verified
    snapshot, that one is kept as ``.snapshot.previous`` and named in the manifest
    (``previous_snapshot``); nothing else is kept.
    """
    dataset_root, claims_ndjson, linkage_out, dest = (Path(p) for p in (dataset_root, claims_ndjson, linkage_out, dest))
    linkage_dir = linkage_out / "linkage"
    _check_destination(dest, [dataset_root / "fhir", claims_ndjson, linkage_out])
    staging = _scratch(dest, "staging")
    previous = _scratch(dest, "previous")
    _restore_interrupted_publish(dest)
    # The verified snapshot kept by an earlier unverified publish stays while this publish
    # is unverified too and ``dest`` is not itself verified; a verified ``dest`` or a
    # verified publish supersedes it.
    kept = not verified and previous.is_dir() and dest.is_dir() and not _is_verified(dest) and _is_verified(previous)
    for leftover in (staging,) if kept else (staging, previous):
        _remove(leftover)
    keep_previous = kept or (not verified and _is_verified(dest))
    staging.mkdir(parents=True)
    try:
        manifest = _fill(dataset_root / "fhir", claims_ndjson, linkage_dir, staging)
        manifest["verified"] = verified
        manifest["previous_snapshot"] = str(previous) if keep_previous else None
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    except SnapshotError:
        _remove(staging)
        raise
    except Exception as error:
        _remove(staging)
        raise SnapshotError(f"could not be staged ({type(error).__name__}: {error})") from error
    except BaseException:
        _remove(staging)
        raise
    return _publish(staging, dest, previous, keep_previous)


def _is_verified(directory: Path) -> bool:
    """Whether ``directory`` is a snapshot whose manifest says ``verified`` true.

    Anything else - absent, no manifest, unreadable - is not a verified snapshot.
    """
    try:
        manifest = json.loads((directory / "manifest.json").read_text())
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and manifest.get("verified") is True


def _restore_interrupted_publish(dest: Path) -> Path | None:
    """Put the last good snapshot back after a process died between the two renames.

    ``dest`` is missing and the snapshot sits in ``.snapshot.previous``: it is renamed
    back and that path is returned. ``None`` when there was nothing to restore.
    """
    previous = _scratch(dest, "previous")
    if previous.is_dir() and not dest.exists():
        previous.rename(dest)
        return previous
    return None


def _scratch(dest: Path, role: str) -> Path:
    return dest.parent / f".{dest.name}.{role}"


def _check_destination(dest: Path, sources: list[Path]) -> None:
    if not dest.name or dest.name in (".", ".."):
        raise SnapshotError(f"{dest} is not a directory that can hold a snapshot")
    if dest.is_symlink():
        raise SnapshotError(f"{dest} is a symlink, not a directory a snapshot can be published to")
    if dest.exists() and not dest.is_dir():
        raise SnapshotError(f"{dest} exists and is not a directory")
    resolved = dest.resolve()
    for source in sources:
        source = source.resolve()
        if _inside(resolved, source) or _inside(source, resolved):
            raise SnapshotError(f"the snapshot destination {dest} overlaps its input {source}")


def _publish(staging: Path, dest: Path, previous: Path, keep_previous: bool) -> dict[str, Any]:
    """Swap the staged snapshot in; put the old one back if the swap fails.

    An unverified ``dest`` is removed without a copy only when the last verified snapshot is
    kept in ``previous`` (``keep_previous``): otherwise every snapshot is moved aside first,
    so a failed swap can put it back.
    """
    replaced = False
    try:
        if dest.exists():
            if not keep_previous or _is_verified(dest):
                dest.rename(previous)
                replaced = True
            else:
                shutil.rmtree(dest)
        staging.rename(dest)
    except BaseException:
        if replaced and not dest.exists():
            previous.rename(dest)
        _remove(staging)
        raise
    manifest = json.loads((dest / "manifest.json").read_text())
    if not keep_previous:
        _remove(previous)
    return manifest


def _fill(clinical_dir: Path, claims_ndjson: Path, linkage_dir: Path, staged: Path) -> dict[str, Any]:
    for name in ("clinical", "claims", "linkage"):
        (staged / name).mkdir(parents=True)
    files: dict[str, dict[str, Any]] = {}
    clinical: list[dict[str, Any]] = []
    for path in sorted(clinical_dir.glob("*.json")):
        target = staged / "clinical" / path.name
        shutil.copyfile(path, target)
        files[f"clinical/{path.name}"] = {"sha256": _sha256(target)}
        clinical.extend(e["resource"] for e in json.loads(target.read_text()).get("entry", []))
    for path in sorted(claims_ndjson.glob("*.ndjson")):
        target = staged / "claims" / path.name
        shutil.copyfile(path, target)
        files[f"claims/{path.name}"] = {"sha256": _sha256(target)}
    for name in LINKAGE_FILES:
        source = linkage_dir / name
        if not source.is_file():
            raise SnapshotError(f"the identity stage left no {name} in {linkage_dir}")
        target = staged / "linkage" / name
        shutil.copyfile(source, target)
        files[f"linkage/{name}"] = {"sha256": _sha256(target)}

    claims = runner.load_ndjson_dir(staged / "claims")
    if not files or not any(name.startswith("clinical/") for name in files):
        raise SnapshotError(f"no clinical bundles in {clinical_dir}")
    if not claims:
        raise SnapshotError(f"no claims resources in {claims_ndjson}")
    linkages = runner.load_ndjson_dir(staged / "linkage")
    if any(r.get("resourceType") != "Linkage" for r in linkages):
        raise SnapshotError("a file beside Linkage.ndjson holds other resources")
    if any(len(linkage.get("item") or []) < 2 for linkage in linkages):
        raise SnapshotError("a Linkage holds fewer than two items: it asserts no pair")
    crosswalk = json.loads((staged / "linkage" / "crosswalk.json").read_text())
    unresolved = unresolved_linkage_references(linkages, clinical + claims)
    if unresolved:
        raise SnapshotError(
            f"{len(unresolved)} Linkage item reference(s) are not resources of this snapshot; "
            f"first {unresolved[0]['reference']!r} (linkage {unresolved[0]['linkage']})"
        )
    return {
        "dataset_root": str(clinical_dir.parent),
        "verified": False,
        "counts": {
            "clinical_resources": len(clinical),
            "clinical_patients": sum(1 for r in clinical if r.get("resourceType") == "Patient"),
            "claims_resources": len(claims),
            "claims_explanation_of_benefits": sum(1 for r in claims if r.get("resourceType") == "ExplanationOfBenefit"),
            "linkages": len(linkages),
        },
        "linkage": (
            {"available": False, "error": crosswalk["error"]}
            if crosswalk.get("unavailable")
            else {"available": True, "crosswalk_linked": len(crosswalk["linked"]), "unresolved_item_references": 0}
        ),
        "normalized_digests": {
            "clinical": reconcile.normalized_digest(clinical),
            "claims": reconcile.normalized_digest(claims),
            "claims_content": reconcile.content_digest(claims),
        },
        "files": files,
    }


def _linkage_problems(link: dict[str, Any]) -> list[str]:
    problems = []
    for step in ("matching", "dedup"):
        if link[step].get("failed"):
            problems.append(f"linkage/{step}: {link[step].get('error')}")
        elif link[step]["precision"] != 1.0:
            problems.append(f"linkage/{step}: a pair that is not a duplicate was linked (precision {link[step]['precision']:.3f})")
    for row in link["crosswalk"]["claims_patients_unmatched"]:
        problems.append(f"linkage/crosswalk: claims Patient {row['claims_patient_id']} has no clinical patient")
    for row in link["crosswalk"]["ambiguous"]:
        problems.append(f"linkage/crosswalk: claims Patient {row['claims_patient_id']} is ambiguous ({row['reason']}); no link was emitted")
    for row in link["crosswalk"]["field_disagreements"]:
        problems.append(f"linkage/crosswalk: {row['field']} differs for beneficiary {row['beneficiary_id']}")
    return problems


def reference_run(dataset_root: Path, out: Path, only: list[str] | None = None) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    # Before anything is read: a publish that was interrupted left no ``snapshot/``.
    restored = _restore_interrupted_publish(out / "snapshot") is not None
    lifecycle = runner.run_all(dataset_root, out, only)
    (out / "lifecycle_report.json").write_text(json.dumps(lifecycle, indent=2, default=str) + "\n")
    # One verdict for the lifecycle: the scenarios and the import gate, exactly
    # what ``rt_b.run`` exits on.
    problems = runner.lifecycle_problems(lifecycle)
    first = runner.first_delivery_dir(out / "work")
    link: dict[str, Any] | None = None
    if lifecycle["ndjson_import"]["unavailable"] is None:
        try:
            link = linkage_step.run_linkage(dataset_root, first, out / "linkage")
        except Exception as error:  # noqa: BLE001 -- a failed stage is reported by name, never swallowed
            problems.append(f"linkage: the identity stage raised {type(error).__name__}: {error}")
            _empty_linkage(out / "linkage", f"{type(error).__name__}: {error}")
        else:
            (out / "linkage" / "linkage_report.json").write_text(json.dumps(link, indent=2, default=str) + "\n")
            problems += _linkage_problems(link)
    else:
        problems.append("linkage, snapshot: not run, the first delivery's NDJSON import is not verified")
    snapshot: dict[str, Any] | None = None
    if lifecycle["ndjson_import"]["unavailable"] is None:
        try:
            snapshot = build_snapshot(dataset_root, first, out / "linkage", out / "snapshot", verified=not problems)
        except SnapshotError as error:
            problems.append(f"snapshot: not published, {error}")
    summary = _summary(dataset_root, problems, lifecycle, link, snapshot, restored)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
    return summary


_IDENTITY_KEYS = {
    "matching": ("precision", "recall", "duplicate_pairs", "non_duplicate_pairs"),
    "dedup": ("precision", "recall", "labeled_clusters", "labeled_negatives"),
}


def _summary(
    dataset_root: Path,
    problems: list[str],
    lifecycle: dict[str, Any],
    link: dict[str, Any] | None,
    snapshot: dict[str, Any] | None,
    restored: bool,
) -> dict[str, Any]:
    identity = (
        {
            "crosswalk_linked": link["crosswalk"]["linked"],
            "crosswalk_ambiguous": len(link["crosswalk"]["ambiguous"]),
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
            "snapshot": "snapshot/manifest.json" if snapshot else None,
        },
        "identity": identity,
        "ndjson_import": lifecycle["ndjson_import"],
        "snapshot_counts": snapshot["counts"] if snapshot else None,
        "snapshot_digests": snapshot["normalized_digests"] if snapshot else None,
        # The last verified snapshot, kept beside the unverified one this run published.
        "previous_snapshot": snapshot["previous_snapshot"] if snapshot else None,
        # An interrupted publish was found and the last good snapshot put back before this run.
        "snapshot_restored": restored,
    }


def _empty_linkage(linkage_out: Path, error: str) -> Path:
    """The identity stage's output for THIS run when the stage did not complete.

    Whatever an earlier run left in the directory is removed first, its report too: a file that
    survives a failed stage would be published as if it were current. The
    ingestion output stays usable on its own; ``crosswalk.json`` says the linkage
    is unavailable and why, and the summary names the stage that failed.
    """
    linkage_dir = linkage_out / "linkage"
    if linkage_dir.is_dir():
        shutil.rmtree(linkage_dir)
    _remove(linkage_out / "linkage_report.json")
    linkage_dir.mkdir(parents=True)
    (linkage_dir / "Linkage.ndjson").write_text("")
    (linkage_dir / "crosswalk.json").write_text(
        json.dumps(
            {
                "unavailable": True,
                "error": error,
                "method": identity.CROSSWALK_METHOD,
                "identifier_system": identity.CROSSWALK_IDENTIFIER_SYSTEM,
                "linked": [],
                "claims_patients_unmatched": [],
                "ambiguous": [],
                "clinical_patients_without_claims": [],
            },
            indent=2,
        )
        + "\n"
    )
    (linkage_dir / "seeds.json").write_text(json.dumps({"unavailable": True, "patients": [], "records": []}, indent=2) + "\n")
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
    if summary["previous_snapshot"]:
        print(f"last verified snapshot: {summary['previous_snapshot']}")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
