"""Bind one tier to the identity its manifest entry declares, before anything consumes it.

    report = binding.bind_tier(manifest, tier, tier_root, gold_path, repo_root)

The manifest is the contract every workstream coordinates on (ADR 0016), so a run must
first prove that the files it is about to use ARE the tier the manifest describes. Nothing
here reads an expected value from an engine: every observed value is measured from the
tier's own files (the CSV, the FHIR, the gold file, the measure library and value-set files)
and compared with what the manifest declares.

Every check has one of three states and says which:

* ``verified``  — observed equals declared;
* ``mismatch``  — both are known and differ (a tampered file, a stale manifest, a tier under
  another tier's name), or a declared file is absent;
* ``unverified`` — the manifest declares nothing for this field (``null`` with its reason) or
  the declared artifact is not in this checkout. An unverified field is never skipped: it
  makes the tier as a whole ``unverified`` and the run cannot be complete.

A ``mismatch`` is a failed identity; ``unverified`` is a blocked one. Both stop the stages
unless the caller asks for the labelled exploratory mode. The crosswalk is verified only when
the run regenerates it (the ingest stage), so it is reported separately by ``verify_crosswalk``.

After the stages, ``recheck_sources`` measures the source files again: a tier that changed
while the run was in progress is not the tier that was verified.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rt_b import reconcile

from . import crosswalk, digest, gold
from .prepare import resolve_dataset_root

VERIFIED, MISMATCH, UNVERIFIED = "verified", "mismatch", "unverified"


class TierBinding:
    """The identity checks of one tier; ``status`` is the worst state among the anchors."""

    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.observed: dict[str, Any] = {}

    def _add(self, name: str, state: str, declared: Any, observed: Any, note: str | None = None, as_available: bool = False) -> None:
        if as_available:  # one check per as-available name: a later verification replaces the placeholder
            self.checks = [c for c in self.checks if c["name"] != name]
        record: dict[str, Any] = {"name": name, "state": state, "declared": declared, "observed": observed, "as_available": as_available}
        if note:
            record["note"] = note
        self.checks.append(record)

    @property
    def status(self) -> str:
        """The worst state among the anchors. An as-available check (the crosswalk) is verified only
        when the run regenerates it, so it never decides the tier's status; it is reported."""
        states = {c["state"] for c in self.checks if not c["as_available"]}
        return MISMATCH if MISMATCH in states else UNVERIFIED if UNVERIFIED in states else VERIFIED

    def record(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "failing": [c["name"] for c in self.checks if c["state"] != VERIFIED and not c["as_available"]],
            "as_available": {c["name"]: c["state"] for c in self.checks if c["as_available"]},
            "checks": self.checks,
            "observed": self.observed,
        }


def _compare(binding: TierBinding, name: str, declared: Any, observed: Any) -> None:
    if declared is None:
        binding._add(name, UNVERIFIED, None, observed, "the manifest declares no value")
    elif declared == observed:
        binding._add(name, VERIFIED, declared, observed)
    else:
        binding._add(name, MISMATCH, declared, observed)


def bind_tier(manifest: dict[str, Any], tier: str, root: Path, gold_path: Path, repo_root: Path) -> TierBinding:
    """Measure the tier's sources and compare each with the manifest's declaration for ``tier``."""
    declared_tier = manifest["tiers"][tier]
    binding = TierBinding()
    root = resolve_dataset_root(root)
    rows = crosswalk.read_csv_dir(root / "csv")
    bundles = digest.load_bundles(root / "fhir")
    resources = digest.resources_of(bundles)
    csv_patients = sorted(crosswalk.csv_patients(rows))
    fhir_patients = sorted(str(r["id"]) for r in resources if r.get("resourceType") == "Patient")
    csv = digest.csv_content_digest(root / "csv")
    fhir_bytes = digest.tree_digest(root / "fhir")
    clean = reconcile.normalized_digest(resources)
    observed = binding.observed
    observed["csv"] = {"files": csv["files"], "sha256": csv["sha256"], "rows": csv["rows"]}
    observed["fhir"] = {"files": fhir_bytes["files"], "sha256": fhir_bytes["sha256"], "rows": len(resources)}
    observed["clean_digest"] = clean
    observed["patient_count"] = len(fhir_patients)
    observed["patient_ids_digest"] = digest.digest_of(fhir_patients)
    # --- the sources, byte/content-wise ---------------------------------------------------------------------------
    _compare(binding, "csv source content digest", declared_tier["sources"]["csv"]["sha256"], csv["sha256"])
    _compare(binding, "csv source file count", declared_tier["sources"]["csv"]["files"], csv["files"])
    _compare(binding, "csv source row count", declared_tier["sources"]["csv"]["rows"], csv["rows"])
    _compare(binding, "fhir source byte digest", declared_tier["sources"]["fhir"]["sha256"], fhir_bytes["sha256"])
    _compare(binding, "fhir source file count", declared_tier["sources"]["fhir"]["files"], fhir_bytes["files"])
    _compare(binding, "fhir resource count", declared_tier["sources"]["fhir"]["rows"], len(resources))
    # --- what the sources mean ------------------------------------------------------------------------------------
    _compare(binding, "clean content digest", declared_tier["digests"]["clean"], clean)
    _compare(binding, "patient count", declared_tier["patient_count"], len(fhir_patients))
    if csv_patients != fhir_patients:
        # two independent sources for the same set: they must agree before either is compared with the manifest
        binding._add("csv and FHIR name the same patients", MISMATCH, "the same patient id set", {"csv": len(csv_patients), "fhir": len(fhir_patients), "only_in_csv": sorted(set(csv_patients) - set(fhir_patients))[:5], "only_in_fhir": sorted(set(fhir_patients) - set(csv_patients))[:5]})
    _compare(binding, "patient id set digest", declared_tier["patient_ids_digest"], observed["patient_ids_digest"])
    binding._add("crosswalk digest", UNVERIFIED, declared_tier["crosswalk_digest"], None, "verified only when this run regenerates it (the ingest stage)", as_available=True)
    # --- the expectations and the artifacts a consumer stage reads -----------------------------------------------
    gold_bytes = digest.sha256_file(gold_path)
    gold_document = json.loads(Path(gold_path).read_text())
    observed["gold_file_sha256"] = gold_bytes
    _compare(binding, "gold digest", declared_tier["gold_digest"], digest.digest_of(gold_document))
    binding.checks[-1]["observed_file"] = Path(gold_path).name
    vocabulary = {d["id"] for d in json.loads((Path(__file__).resolve().parents[1] / "scenarios" / "defects.json").read_text())["defects"]}
    if declared_tier["defects"] is None:
        binding._add("defects of the corrupted variant", UNVERIFIED, None, sorted(vocabulary), "the manifest declares no defect list")
    else:
        unknown = sorted(set(declared_tier["defects"]) - vocabulary)
        if unknown:
            binding._add("defects of the corrupted variant", MISMATCH, declared_tier["defects"], sorted(vocabulary), f"not in scenarios/defects.json: {unknown}")
        else:
            binding._add("defects of the corrupted variant", VERIFIED, declared_tier["defects"], sorted(vocabulary))
    binding.observed["measures"] = {m["id"]: _bind_measure(m, repo_root, binding) for m in manifest["measures"]}
    return binding


def _bind_measure(measure: dict[str, Any], repo_root: Path, binding: TierBinding) -> dict[str, Any]:
    library = repo_root / measure["library"]
    observed_sha = digest.sha256_file(library) if library.is_file() else None
    if not library.is_file():
        binding._add(f"{measure['id']} library file is present", MISMATCH, measure["library"], "absent")
    else:
        _compare(binding, f"{measure['id']} library sha256", measure["file_sha256"], observed_sha)
    expansions: dict[str, Any] = {}
    for oid, declared in measure["valueset_expansion_identity"].items():
        path = repo_root / declared["file"] if declared["file"] else None
        present = path is not None and path.is_file()
        observed_expansion = gold.expansion_digest(path) if present else None
        expansions[oid] = {"declared": declared["expansion_sha256"], "observed": observed_expansion}
        name = f"{measure['id']} value set {oid}"
        if declared["expansion_sha256"] is None and not present:
            # declared absent and absent: the gold was derived without it and the run will be too
            binding._add(name, VERIFIED, None, None, "absent in the manifest and in this checkout")
        elif declared["expansion_sha256"] is None or not present:
            binding._add(name, MISMATCH, declared["expansion_sha256"], observed_expansion, "declared and found presence differ")
        else:
            _compare(binding, name, declared["expansion_sha256"], observed_expansion)
    return {"library": measure["library"], "sha256": observed_sha, "value_sets": expansions}


def _compare_available(binding: TierBinding, name: str, declared: Any, observed: Any) -> None:
    state = VERIFIED if declared == observed else MISMATCH if declared is not None else UNVERIFIED
    binding._add(name, state, declared, observed, as_available=True)


def verify_crosswalk(binding: TierBinding, manifest: dict[str, Any], tier: str, root: Path, claims_patients: list[dict[str, Any]]) -> None:
    """Regenerate the three-source crosswalk from the tier and the claims Patients of THIS run; compare."""
    root = resolve_dataset_root(root)
    clinical = [r for r in digest.resources_of(digest.load_bundles(root / "fhir")) if r.get("resourceType") == "Patient"]
    scope = sorted(str(p["id"]) for p in clinical)
    document = crosswalk.build_crosswalk(scope, clinical, claims_patients)
    _compare_available(binding, "crosswalk digest", manifest["tiers"][tier]["crosswalk_digest"], digest.digest_of(document))
    binding.observed["crosswalk"] = {"linked": len(document["linked"]), "unmatched": len(document["claims_patients_unmatched"])}


def recheck_sources(binding: TierBinding, root: Path, gold_path: Path, repo_root: Path) -> bool:
    """``True`` when the source files still measure what they measured before the stages ran."""
    root = resolve_dataset_root(root)
    before = binding.observed
    after = {"csv": digest.csv_content_digest(root / "csv")["sha256"], "fhir": digest.tree_digest(root / "fhir")["sha256"], "gold_file": digest.sha256_file(gold_path)}
    same = before["csv"]["sha256"] == after["csv"] and before["fhir"]["sha256"] == after["fhir"] and before["gold_file_sha256"] == after["gold_file"]
    for observed in before["measures"].values():
        library = repo_root / observed["library"]
        same = same and library.is_file() and digest.sha256_file(library) == observed["sha256"]
    binding.observed["recheck"] = {"unchanged": same, "after": after}
    return same
