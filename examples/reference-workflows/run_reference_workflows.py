#!/usr/bin/env python3
"""Run the reference workflows on one tier through public entry points only.

    python run_reference_workflows.py --manifest datasets/manifest.json --tier tutorial --out DIR
        [--stages ingest,identity,quality,measures,workload,enrichment] [--data-root DIR]
        [--terminology-db FILE] [--valuesets DIR]

Before any stage runs the tier is bound to the identity its manifest entry declares
(``rt_a.binding``): source digests, patient count and id set, clean digest, gold digest, measure
library sha256 and value-set expansion digests, each ``verified``, ``mismatch`` or ``unverified``.
A mismatch or an unverified field stops the stages unless ``--allow-unverified-identity`` is given
(the run is then stamped ``exploratory`` and is never a complete verification). The sources are
measured again after the stages.

Writes ``run_manifest.json`` (identity binding, input identity and digests; per stage the command, its status
``not_requested | ran | failed | unavailable`` with a reason, elapsed time, outputs with hashes, checks and
independently counted rows) and ``summary.json`` (row counts per variant). A stage whose tool
is not installed is ``unavailable``, never a zero; a count nobody measured is ``null`` with
its reason.

**Executing is not the same as being accepted** (PR136-R05). Stages run in their dependency
order (``ingest`` before ``identity``, which asks for it; ``measures`` needs a passed ``quality``
when one was requested; ``workload`` needs the ``measures`` database) and a consumer stage does
not run on an upstream that failed or was unavailable. The aggregate ``verdict`` is:

| Verdict | Exit | Meaning |
|---|---|---|
| ``passed`` | 0 | the tier's identity is verified, every requested stage ran and every check held, and the sources did not change |
| ``failed`` | 1 | a check did not hold, the tier's identity is a mismatch, or a source changed under the run |
| ``blocked`` | 2 | nothing failed, but a requested stage was ``unavailable`` (its tool, data or upstream missing), an identity field is unverified, or the run is exploratory |

Stages that were not requested are ``not_requested`` and do not count against the run. So
``ok`` (nothing failed) can be true while the run is not complete: read ``verdict``.

Stages and what public entry point each calls:

| Stage | Entry point | Checks |
|---|---|---|
| ``ingest`` | ``rt_b.reference_run.reference_run`` (the ``fhir4ds claims`` CLI) | every lifecycle check, import isolation |
| ``identity`` | the same run's linkage (``fhir4ds.matching`` / ``fhir4ds.dedup` evaluators) | precision 1.0, no unmatched or disagreeing crosswalk row |
| ``quality`` | ``rt_a`` (pure): the reference material itself | repaired == clean, committed gold == derived gold, every defect visible |
| ``measures`` | ``fhir4ds.evaluate_measure`` on the tier's FHIR | every KNOWN per-patient population flag equals the gold's, over the tier's own patients; the gold is bound to the library, period and value sets used |
| ``workload`` | ``python -m fhir4ds.workload extract`` / ``assess`` | contract and assessment written, exit 0 |
| ``enrichment`` | ``python -m fhir4ds.cli enrich run`` (needs medterm4ds); ``off`` invokes nothing | every original field and coding preserved; candidate-only adds nothing; ``on`` adds only provenanced, policy-admitted codings; artifacts fresh |

``quality`` checks the reference material, not a quality tool: the other workstreams score
their tools against the same gold.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from rt_a import binding, crosswalk, digest, enrichment, gold, schema, variants  # noqa: E402
from rt_a.prepare import materialise_variant, resolve_dataset_root  # noqa: E402
from rt_b import reconcile, reference_run, synthea  # noqa: E402

ALL_STAGES = ("ingest", "identity", "quality", "measures", "workload", "enrichment")
# Resolved against the repository root, never against the current directory: the README's
# first command is run FROM examples/reference-workflows (review F-01).
MEASURE_SOURCE = Path(__file__).resolve().parents[2] / "tests/data/ecqm-content-qicore-2025/input"
VALUESET_DIR = MEASURE_SOURCE / "vocabulary" / "valueset" / "external"
MEASURE_LIBRARIES = {"CMS125": "CMS125FHIRBreastCancerScreening", "CMS50": "CMS50FHIRCRLReceiptofSpecialistReport"}
POPULATION_COLUMNS = {"initial_population": "Initial Population", "denominator": "Denominator", "numerator": "Numerator"}
# Relative to the installed package directory (``<site-packages>/medterm4ds/__init__.py``), which
# is ``find_spec("medterm4ds").origin.parent``. Spelled with the package name again it named
# ``…/medterm4ds/medterm4ds/services/enrichment.py`` and the stage was never available (QA-D11-001).
MEDTERM_SERVICE = Path("services/enrichment.py")


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n")


class Stage:
    """One stage's record: ``not_requested`` until asked for, then ``ran`` or ``failed`` (it executed)
    or ``unavailable`` (it could not: tool, data or upstream missing; the reason says which)."""

    def __init__(self, name: str, command: str) -> None:
        self.name = name
        self.command = command
        self.status = "not_requested"
        self.reason = "not requested"
        self.started = time.perf_counter()
        self.elapsed_s: float | None = None
        self.implied_by: str | None = None
        self.checks: list[dict[str, Any]] = []
        self._notes: list[str] = []  # why a stage that ran was not "every check passed"
        self.outputs: list[dict[str, Any]] = []
        self.counts: dict[str, Any] = {}

    def unavailable(self, reason: str) -> None:
        self.status, self.reason = "unavailable", reason

    def note(self, reason: str) -> None:
        """The stage ran, but not every check it could have made, or a gap is known: say so in its reason."""
        if reason not in self._notes:
            self._notes.append(reason)

    def ran_with(self, reason: str) -> None:
        """The stage ran, but not every check it could have made: say so instead of 'every check passed'."""
        self.status = "ran"
        self.note(reason)

    def finish(self) -> None:
        self.elapsed_s = round(time.perf_counter() - self.started, 3)
        if self.status == "ran":
            self.reason = "; ".join(self._notes) or "every check passed"
        elif self.status == "failed":
            self.reason = "; ".join(c["name"] for c in self.checks if not c["ok"]) or self.reason

    def check(self, name: str, ok: bool, detail: Any = None) -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        self.status = "failed" if (not ok or self.status == "failed") else "ran"
        return bool(ok)

    def output(self, path: Path, base: Path) -> None:
        if path.is_dir():
            tree = digest.tree_digest(path)
            self.outputs.append({"path": path.relative_to(base).as_posix(), "files": tree["files"], "sha256": tree["sha256"]})
        elif path.is_file():
            self.outputs.append({"path": path.relative_to(base).as_posix(), "sha256": _sha256(path)})

    def record(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "command": self.command,
            "status": self.status,
            "reason": self.reason,
            "elapsed_s": self.elapsed_s,
            "checks": self.checks,
            "outputs": self.outputs,
            "counts": self.counts,
        }


# --- where the tier is ------------------------------------------------------------------------


def locate_tier(manifest: dict[str, Any], tier: str, data_root: Path) -> Path:
    """Where the tier's files are: committed (its inventory location) or under the data root.

    The manifest is data: this resolves the location at run time and never reads an
    absolute path from it. A data-root tier is what
    ``rt_a.prepare --dataset-root <data_root>/<tier>/source --out <data_root>/<tier>/prepared``
    writes (``prepared/source``), or the generator's own layout (``source/output``).
    """
    if manifest["tiers"][tier]["location"] == "committed":
        inventory = json.loads((_repo_root() / manifest["inventory"]).read_text())
        location = next(d["location"] for d in inventory["datasets"] if d["name"] == f"synthea_v4_{tier}")
        return _repo_root() / location
    candidates = (data_root / tier / "prepared" / "source", data_root / tier / "source", data_root / tier / "source" / "output")
    for candidate in candidates:
        if (candidate / "csv").is_dir() or (candidate / "output" / "csv").is_dir():
            return resolve_dataset_root(candidate)
    raise SystemExit(f"tier {tier} is not under {data_root}: looked for {', '.join(str(c) for c in candidates)}; generate and prepare it first")


def _variants_dir(root: Path) -> Path | None:
    """A committed tier keeps its variants in ``<tier>/variants``, a prepared one in ``<prepared>/variants``."""
    for candidate in (root / "variants", root.parent / "variants"):
        if candidate.is_dir():
            return candidate
    return None


def _default_gold(root: Path, tier: str) -> Path:
    committed = HERE / "expected" / "gold" / f"{tier}.json"
    if committed.is_file():
        return committed
    beside = root.parent / "gold.json"  # written by rt_a.prepare next to source/ and variants/
    if beside.is_file():
        return beside
    raise SystemExit(f"no gold for tier {tier}: neither {committed} nor {beside}; prepare the tier first")


# --- stages ------------------------------------------------------------------------------------


def run_ingest(root: Path, out: Path, stage: Stage) -> dict[str, Any]:
    summary = reference_run.reference_run(root, out / "ingest")
    stage.check("every lifecycle, linkage and import check passed", summary["ok"] is True, summary["problems"])
    stage.check("the snapshot's clinical digest is the tier's clean content digest", summary["snapshot_digests"]["clinical"] == reconcile.normalized_digest(synthea.read_fhir_directory(root / "fhir")))
    lifecycle = json.loads((out / "ingest" / "lifecycle_report.json").read_text())
    first = next(s for s in lifecycle["scenarios"] if s["scenario"] == "first_delivery")["deliveries"][0]
    stage.counts["source_csv_rows"] = sum(len(digest.read_csv_rows(root / "csv" / f"{n}.csv")) - 1 for n in synthea.SYNTHEA_CSV_FILES)
    stage.counts["mapped_claims_resources"] = sum(r["emitted"] for r in first["reconciliation"])
    for path in (out / "ingest" / "lifecycle_report.json", out / "ingest" / "summary.json", out / "ingest" / "snapshot"):
        stage.output(path, out)
    retry = (_variants_dir(root) or root / "variants") / "delivery_retry"
    if retry.is_dir():
        _check_retry_delivery(retry, out / "ingest", stage)
    return summary


def _convert_once(csv_dir: Path, work: Path) -> dict[str, Any]:
    """One `fhir4ds claims convert` of a raw CSV delivery, through the public CLI (as RT-B runs it)."""
    runner = reference_run.runner
    runner.assert_same_product()
    work.mkdir(parents=True, exist_ok=True)
    database = work / "state.duckdb"
    runner.prepare_database(csv_dir, database)
    mapping = runner.write_mapping(runner.MAPPING, "delivery-1", work / "mapping.json")
    code, stdout, stderr = runner.run_cli(["claims", "convert", str(mapping), "--out", str(work / "out"), "--db", str(database)])
    # an accepted run prints its report on stdout; a refusal prints it on stderr, without mapping_id
    report = runner.extract_json(stdout, require="mapping_id") or runner.extract_json(stderr, require="findings")
    return {
        "exit_code": code,
        "accepted": code == 0,
        "report_read": report is not None,
        "rules": sorted({str(f.get("rule")) for f in (report or {}).get("findings", [])}),
        "findings": (report or {}).get("findings", []),
        "stderr_tail": stderr.strip().splitlines()[-3:],
    }


def _check_retry_delivery(retry: Path, work: Path, stage: Stage) -> None:
    """Through the same public CLI: the invalid delivery is refused for its declared reason, the retry accepted."""
    reason = json.loads((HERE / "scenarios" / "deliveries.json").read_text())["deliveries"]["delivery_retry"]["refusal_reason"]
    invalid = _convert_once(retry / "invalid" / "csv", work / "delivery_retry_invalid")
    stage.check("delivery_retry/invalid is refused by `fhir4ds claims convert`", invalid["accepted"] is False and invalid["report_read"], invalid)
    stage.check(f"delivery_retry/invalid is refused for the declared reason ({reason})", invalid["rules"] == [reason], invalid["rules"])
    valid = _convert_once(retry / "retry" / "csv", work / "delivery_retry_retry")
    # the valid feed is accepted; its informational findings are RT-B's recorded behaviours, the refusal rule is not among them
    # an accepted delivery whose report cannot be read is a failure, not an empty findings list (review F-08)
    stage.check("delivery_retry/retry is accepted and its report was read", valid["accepted"] and valid["report_read"], {"exit_code": valid["exit_code"], "report_read": valid["report_read"]})
    stage.check("delivery_retry/retry is not refused for the refusal rule", valid["report_read"] and reason not in valid["rules"], valid["rules"])
    stage.counts["delivery_retry_invalid_resources"] = 0 if not invalid["accepted"] else None
    stage.counts["delivery_retry_retry_resources"] = len(reference_run.runner.load_ndjson_dir(work / "delivery_retry_retry" / "out")) if valid["accepted"] else None


def _verify_crosswalk_from_run(identity: binding.TierBinding, manifest: dict[str, Any], tier: str, root: Path, out: Path) -> None:
    """The crosswalk is bound when this run regenerates it: the three-source document rebuilt from the
    tier's Patients and the claims Patients of THIS run, against the manifest's declared digest."""
    directory = out / "ingest" / "work" / "first_delivery" / "delivery-1" / "out"
    patients = [r for r in reference_run.runner.load_ndjson_dir(directory) if r.get("resourceType") == "Patient"] if directory.is_dir() else []
    if patients:
        binding.verify_crosswalk(identity, manifest, tier, root, patients)
    else:
        identity._add("crosswalk digest", binding.UNVERIFIED, manifest["tiers"][tier]["crosswalk_digest"], None, "not regenerated: the public claims conversion produced no claims Patients for this tier", as_available=True)


def run_identity(summary: dict[str, Any], stage: Stage, work: Path) -> None:
    identity = summary["identity"]
    if identity is None:
        stage.check("the identity stage produced a report", False, summary["problems"])
        return
    for step in ("matching", "dedup"):
        block = identity[step]
        stage.check(f"{step}: no pair that is not a duplicate was linked (precision 1.0)", block.get("precision") == 1.0, block)
        stage.counts[f"{step}_recall"] = block.get("recall")
        stage.counts[f"{step}_duplicate_pairs"] = block.get("duplicate_pairs", block.get("labeled_clusters"))
    claims_patients = reference_run.runner.load_ndjson_dir(work / "work" / "first_delivery" / "delivery-1" / "out")
    claims_patients = [r for r in claims_patients if r.get("resourceType") == "Patient"]
    stage.check(
        "crosswalk: every claims patient links to a clinical patient",
        len(claims_patients) > 0 and identity["crosswalk_linked"] == len(claims_patients),
        {"claims_patients": len(claims_patients), "linked": identity["crosswalk_linked"]},
    )
    stage.counts["crosswalk_linked"] = identity["crosswalk_linked"]


# every variant the preparation materialises for a tier (scenarios/deliveries.json plus the two overlays)
REQUIRED_VARIANTS = ("corrupted", "repaired") + tuple(json.loads((HERE / "scenarios" / "deliveries.json").read_text())["deliveries"])


def run_quality(root: Path, tier: str, gold_path: Path, out: Path, stage: Stage, *, defects: list[dict[str, Any]] | None = None, declared: dict[str, Any] | None = None) -> dict[str, Any]:
    """The reference material checks itself: variants, repairs, and gold against its sources.

    ``defects`` is the list the tier's corrupted variant was built with (the manifest's, by default the
    whole vocabulary); ``declared`` is the manifest's digest block of the tier, when the run has one.
    """
    rows = crosswalk.read_csv_dir(root / "csv")
    scope = sorted(crosswalk.csv_patients(rows))
    bundles = digest.load_bundles(root / "fhir")
    defects = defects if defects is not None else variants.load_defects(HERE / "scenarios" / "defects.json")
    clean = digest.resources_of(bundles)
    clean_digest = reconcile.normalized_digest(clean)
    corrupted, log = variants.apply_defects(bundles, scope, defects)
    repaired = variants.apply_repairs(corrupted, log)
    repaired_count = len(digest.resources_of(repaired))
    corrupted_digest = reconcile.normalized_digest(digest.resources_of(corrupted))
    stage.check("repaired content digest equals the clean digest", reconcile.normalized_digest(digest.resources_of(repaired)) == clean_digest)
    stage.check("corrupted content digest differs from the clean digest", corrupted_digest != clean_digest)
    stage.check("each repair maps to exactly one defect id", sorted(o["defect_id"] for o in variants.repair_operations(log)) == sorted(d["id"] for d in defects))
    for defect in defects:
        one, one_log = variants.apply_defects(bundles, scope, [defect])
        changed = reconcile.normalized_digest(digest.resources_of(one)) != clean_digest
        undone = reconcile.normalized_digest(digest.resources_of(variants.apply_repairs(one, one_log))) == clean_digest
        stage.check(f"defect {defect['id']} changes the content and its repair restores it", changed and undone)
    variants_dir = _variants_dir(root)
    if variants_dir is None:
        # an input the stage needs is absent: a failed check of THIS stage, so the run writes its verdict (PR136-R05)
        stage.check(f"the tier's variants directory is present beside {root} (prepare the tier first: rt_a.prepare)", False, str(root.parent / "variants"))
        return None
    stage.counts["defects"] = len(defects)
    stage.counts["resources_clean"] = len(clean)
    stage.counts["resources_corrupted"] = len(digest.resources_of(corrupted))
    stage.counts["resources_repaired"] = repaired_count
    _verify_published_variants(root, tier, out, stage, bundles, clean, defects, corrupted, log, declared)
    # what this tier's variant does NOT carry is said, never silently applied (PR136-R06)
    carried = {d["id"] for d in defects}
    newer = [d["id"] for d in variants.load_defects(HERE / "scenarios" / "defects.json") if d["id"] not in carried]
    if newer:
        stage.note(f"this tier's corrupted variant was built before {len(newer)} vocabulary defect(s) existed and does not carry them ({newer}); re-prepare the tier to carry them")
    return _gold_and_deliveries(root, tier, gold_path, rows, clean, scope, stage, corrupted_digest, repaired_count, defects, log)


def _verify_published_variants(root, tier, out, stage, bundles, clean, defects, corrupted, log, declared):
    """The PUBLISHED variants are what they say they are — measured on the files, not on their description.

    The committed (or prepared) corrupted overlay is materialised onto the clean files with
    ``rt_a.prepare.materialise_variant``; every resource of the result is hashed and the digest is compared
    with the digest the defects produce here AND with the one ``variant.json`` declares. Then the overlay
    inventory, the persisted repair log and the presence of every required delivery variant (PR136-R02).
    """
    variants_dir = _variants_dir(root)
    overlay = variants_dir / "corrupted"
    if not (overlay.is_dir() and (overlay / "variant.json").is_file()):
        stage.check("the published corrupted overlay exists", False, f"{overlay} or its variant.json is missing")
        _require_delivery_variants(variants_dir, stage)
        return
    committed = json.loads((overlay / "variant.json").read_text())
    stage.check("the corrupted overlay belongs to this tier", committed["of_tier"] == tier, {"of_tier": committed["of_tier"], "tier": tier})
    clean_digest = reconcile.normalized_digest(clean)
    regenerated = reconcile.normalized_digest(digest.resources_of(corrupted))
    changed = sorted({c["file"] for record in log for c in record["changes"]})
    (out / "quality").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="published-overlay-", dir=out / "quality") as scratch:
        # the scratch copy is outside the clean tier, which materialise_variant requires
        materialise_variant(root / "fhir", overlay, Path(scratch) / "corrupted")
        published = digest.load_bundles(Path(scratch) / "corrupted" / "fhir")
        published_resources = digest.resources_of(published)
        published_digest = reconcile.normalized_digest(published_resources)
        stage.counts["published_overlay_files"] = len(list((overlay / "fhir").glob("*.json"))) if (overlay / "fhir").is_dir() else 0
    stage.check("the published corrupted overlay IS what the defects produce", published_digest == regenerated, {"published": published_digest, "regenerated": regenerated})
    stage.check("...and has the digest its variant.json declares", published_digest == committed["digests"]["corrupted"], {"published": published_digest, "declared": committed["digests"]["corrupted"]})
    if declared is not None:
        stage.check("...and the digest the manifest declares", published_digest == declared["corrupted"], {"published": published_digest, "manifest": declared["corrupted"]})
    stage.check("the committed variant.json states the clean digest of this tier", committed["digests"]["clean"] == clean_digest, {"declared": committed["digests"]["clean"], "clean": clean_digest})
    files = sorted(p.name for p in (overlay / "fhir").iterdir()) if (overlay / "fhir").is_dir() else []
    stage.check("the overlay holds exactly the files its variant.json says changed", files == sorted(committed["changed_files"]), {"overlay": files, "changed_files": committed["changed_files"]})
    stage.check("...which are exactly the files the defects change", files == changed, {"overlay": files, "defects_change": changed})
    unexpected = sorted(set(files) - set(committed["changed_files"]))
    stage.check("no overlay file is unexpected (every one is a changed file of this tier, and none is a directory)", not unexpected and all((overlay / "fhir" / name).is_file() for name in files), unexpected)
    unchanged = sorted(name for name in files if name in {b["file"] for b in bundles} and digest.sha256_file(overlay / "fhir" / name) == digest.sha256_file(root / "fhir" / name))
    stage.check("every overlay file differs from the clean file it replaces", files and not unchanged, {"identical_to_clean": unchanged})
    # the persisted repair artifact: its digest, and operations that are the inverse of what was applied
    repair_path = variants_dir / "repaired" / "repair_log.json"
    if not repair_path.is_file():
        stage.check("the published repair log exists", False, str(repair_path))
    else:
        repair = json.loads(repair_path.read_text())
        repaired_digest = reconcile.normalized_digest(digest.resources_of(variants.apply_repairs(corrupted, log)))
        stage.check("the published repair log names the clean digest, which is the digest the repairs produce", repair["digest"] == clean_digest == repaired_digest and repair["equals_clean"] is True, {"repair_log": repair["digest"], "clean": clean_digest, "repaired": repaired_digest})
        if declared is not None:
            stage.check("...and the repaired digest the manifest declares", repair["digest"] == declared["repaired"], {"repair_log": repair["digest"], "manifest": declared["repaired"]})
        stage.check("the published repair log belongs to this tier", repair["of_tier"] == tier, {"of_tier": repair["of_tier"], "tier": tier})
        stage.check("the published repair operations are the inverse of each defect applied to this tier", repair["operations"] == variants.repair_operations(log), {"published": repair["operations"], "regenerated": variants.repair_operations(log)})
        try:
            restored = reconcile.normalized_digest(digest.resources_of(variants.apply_repairs(published, log))) == clean_digest
            detail = None
        except ValueError as error:  # a repair refuses to touch a resource that is not the one it expects
            restored, detail = False, str(error)
        stage.check("applying the repairs to the PUBLISHED overlay restores the clean content", restored, detail)
    _require_delivery_variants(variants_dir, stage)


def _require_delivery_variants(variants_dir: Path, stage: Stage) -> None:
    """Every variant the preparation materialises is present; a missing one is a failed check, never a skip."""
    missing = [name for name in REQUIRED_VARIANTS if not (variants_dir / name).is_dir()]
    stage.check(f"every required variant is present ({', '.join(REQUIRED_VARIANTS)})", not missing, {"missing": missing})


def _gold_and_deliveries(root, tier, gold_path, rows, clean, scope, stage, corrupted_digest, repaired_count, defects, log):
    expected = json.loads(gold_path.read_text())
    # detections come from what the defects DID to this tier, never from the committed file (review F-02). The
    # negative-control model is the one the committed gold states (an older file states none: the seed complement).
    model = (expected.get("defects") or {}).get("negative_control_model", "seed-complement")
    if model == "seed-complement":
        stage.note("the gold's negative controls are the seed complement (every patient not targeted is a negative): natural data defects can be counted as false positives (AMUX-352); re-prepare the tier for source-predicate controls")
    expansions = gold.checkout_valuesets(_repo_root())
    derived = gold.derive(
        rows, clean, scope, expansions, gold.detections(defects, log, clean, scope, model=model), repo_root=_repo_root()
    )
    differences = gold.differences(expected, derived)
    stage.check("the committed gold equals what the sources derive", differences == [], differences[:12])
    stage.counts["gold_digest"] = digest.digest_of(derived)
    stage.counts["gold_value_sets"] = gold.valueset_status(expansions)
    for measure in gold.MEASURE_IDS:
        stage.counts[f"gold_{measure}"] = derived["populations"][measure]["counts"]
    variants_dir = _variants_dir(root)
    if variants_dir is None or not (variants_dir / "delivery_1").is_dir():
        return derived  # its absence is a failed check already (see _require_delivery_variants)
    source = digest.csv_content_digest(root / "csv")
    one = digest.csv_content_digest(variants_dir / "delivery_1" / "csv")
    two = digest.csv_content_digest(variants_dir / "delivery_2" / "csv")
    stage.check("delivery_1 is the tier's CSV and delivery_2 repeats its content", one["sha256"] == two["sha256"] == source["sha256"])
    stage.check("the repeat differs in bytes (row order)", digest.tree_digest(variants_dir / "delivery_1")["sha256"] != digest.tree_digest(variants_dir / "delivery_2")["sha256"])
    invalid = digest.csv_content_digest(variants_dir / "delivery_retry" / "invalid" / "csv")
    differing = sorted(k for k in invalid["per_file"] if invalid["per_file"][k]["sha256"] != one["per_file"][k]["sha256"])
    stage.check("the invalid delivery differs in exactly one file (its required line code)", differing == ["claims_transactions"], differing)
    valid_rows = digest.read_csv_rows(variants_dir / "delivery_1" / "csv" / "claims_transactions.csv")
    invalid_rows = digest.read_csv_rows(variants_dir / "delivery_retry" / "invalid" / "csv" / "claims_transactions.csv")
    cells = [(i, j) for i, (a, b) in enumerate(zip(valid_rows, invalid_rows, strict=True)) for j, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
    stage.check("and in exactly one cell, which is now empty", len(cells) == 1 and invalid_rows[cells[0][0]][cells[0][1]] == "" and len(valid_rows) == len(invalid_rows), cells)
    stage.check("the retry is the valid delivery byte for byte", digest.tree_digest(variants_dir / "delivery_retry" / "retry" / "csv")["sha256"] == digest.tree_digest(variants_dir / "delivery_1" / "csv")["sha256"])
    missing_dir = variants_dir / "delivery_missing_table" / "csv"
    stage.check("a missing table is a missing file, not an empty table", not (missing_dir / "medications.csv").exists() and len(list(missing_dir.glob("*.csv"))) == len(synthea.SYNTHEA_CSV_FILES) - 1)
    for name in sorted(p.name for p in variants_dir.iterdir() if p.is_dir() and p.name.startswith("delivery_")):
        stage.output(variants_dir / name, variants_dir.parent)
    return derived


def _load_tier(con, root: Path) -> int:
    import fhir4ds

    loader = fhir4ds.FHIRDataLoader(con)
    return sum(loader.load_bundle(bundle["bundle"]) for bundle in digest.load_bundles(root / "fhir"))


def _loaded_patients(con: Any) -> list[str]:
    """The Patient ids in the connection the measures stage loaded the tier into."""
    return [str(row[0]) for row in con.execute("SELECT id FROM resources WHERE resourceType = 'Patient' ORDER BY id").fetchall()]


def _load_valuesets(loader, directory: Path) -> dict[str, int]:
    valuesets = []
    for path in sorted(Path(directory).glob("*.json")):
        document = json.loads(path.read_text())
        if not document.get("url"):
            continue
        contains = (document.get("expansion") or {}).get("contains") or []
        valuesets.append({"url": document["url"], "codes": [{"system": c.get("system"), "code": c.get("code"), "display": c.get("display")} for c in contains]})
    return {"value_sets": loader.load_valuesets(valuesets), "value_set_files": len(valuesets)}


_PERIOD_TEXT = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2})(?:T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?)?)?)?(Z|[+-]\d{2}:\d{2})?$")


def parse_period(text: str) -> dt.datetime:
    """A CQL DateTime text at its full precision and offset, read the way the campaign's periods are authored.

    Python 3.10's ``fromisoformat`` refuses a one-digit fraction, and reading whole seconds would drop an
    authored fraction (PR136-R03): the fraction is kept to the microsecond and an offset is kept as authored.
    No offset means the wall-clock text is UTC (the convention every earlier run used).
    """
    match = _PERIOD_TEXT.fullmatch(text)
    if not match:
        raise ValueError(f"{text!r} is not a CQL Date/DateTime the runner can bind (YYYY[-MM[-DD[Thh[:mm[:ss[.fff]]][Z|+hh:mm]]]])")
    year, month, day, hour, minute, second, fraction, offset = match.groups()
    micros = int((fraction or "0").ljust(6, "0")[:6]) if fraction else 0
    if offset in (None, "Z"):
        tz = dt.timezone.utc
    else:
        # a CQL timezone offset is (+|-)hh:mm within 14:00; anything wider is not a period but a typo
        delta = dt.timedelta(hours=int(offset[1:3]), minutes=int(offset[4:6]))
        if delta > dt.timedelta(hours=14) or int(offset[4:6]) > 59:
            raise ValueError(f"{text!r}: timezone offset {offset} is outside (+|-)14:00")
        tz = dt.timezone(-delta if offset[0] == "-" else delta)
    return dt.datetime(int(year), int(month or 1), int(day or 1), int(hour or 0), int(minute or 0), int(second or 0), micros, tzinfo=tz)


def _flag(value: Any) -> bool | None:
    """A membership cell as the three-valued flag it is: ``True`` / ``False`` / ``None`` (unknown)."""
    if value is None:
        return None
    if type(value).__name__ in ("bool", "bool_"):
        return bool(value)
    if isinstance(value, float) and value != value:  # NaN: a NULL of the DataFrame path
        return None
    raise TypeError(f"a population membership cell is a Boolean or null, got {value!r}")


def _rows_of(relation: Any) -> list[dict[str, Any]]:
    # the public API returns a DuckDB relation or a pandas DataFrame, whichever stack is installed
    if hasattr(relation, "fetchall"):
        columns = [d[0] for d in relation.description]
        return [dict(zip(columns, row, strict=True)) for row in relation.fetchall()]
    return [dict(row) for row in relation.to_dict("records")]


def compare_patients(expected: list[dict[str, Any]], rows: list[dict[str, Any]], patients: list[str], declared_unknown: set[tuple[str, str]] = frozenset()) -> dict[str, Any]:
    """Compare one measure's per-patient population flags with the gold's, cell by cell (pure).

    ``patients`` is the tier's scope, taken from the verified input. The returned record holds what
    was found. Unknown gold cells stay unknown: they are counted, never judged, and never hide a known
    cell. A cell is unknown when its per-patient value is ``null`` or the gold's ``unknown`` list names
    that (population, patient) — a count that is null says so for the patients it lists.
    """
    gold_rows: dict[str, dict[str, Any]] = {}
    duplicate_gold = []
    for row in expected:
        if row["patient_id"] in gold_rows:
            duplicate_gold.append(row["patient_id"])
        gold_rows[row["patient_id"]] = row
    measured: dict[str, dict[str, Any]] = {}
    duplicates: list[str] = []
    for row in rows:
        patient = str(row.get("patient_id"))
        if patient in measured:
            duplicates.append(patient)
        measured[patient] = row
    wrong: list[dict[str, Any]] = []
    unknown: dict[str, int] = {}
    for population in POPULATION_COLUMNS:
        for patient in patients:
            if patient not in gold_rows or patient not in measured:
                continue  # reported under the inventory check, not cell by cell
            hoped = gold_rows[patient].get(population)  # a gold cell that is absent or null is unknown
            seen = _flag(measured[patient][population])  # the engine must answer every population column
            if hoped is None or (population, patient) in declared_unknown:
                unknown[population] = unknown.get(population, 0) + 1
            elif seen is not hoped:
                wrong.append({"patient_id": patient, "population": population, "gold": hoped, "measured": seen})
    known_cells = len(patients) * len(POPULATION_COLUMNS) - sum(unknown.values())
    return {
        "gold_patients_missing": sorted(set(patients) - set(gold_rows)),
        "gold_patients_unexpected": sorted(set(gold_rows) - set(patients)),
        "gold_patients_duplicated": sorted(set(duplicate_gold)),
        "measured_patients_missing": sorted(set(patients) - set(measured)),
        "measured_patients_unexpected": sorted(set(measured) - set(patients)),
        "measured_patients_duplicated": sorted(set(duplicates)),
        "wrong_known_cells": wrong,
        "unknown_gold_cells": unknown,
        "known_cells_compared": known_cells,
    }


def run_measures(root: Path, derived_gold: dict[str, Any], out: Path, stage: Stage, *, manifest: dict[str, Any] | None = None) -> Path | None:
    """Every measure the manifest declares through the public ``fhir4ds.evaluate_measure``; KNOWN per-patient flags against gold.

    The patient scope is the tier's own Patients (the verified input), never the gold's list. The gold is bound
    to the library, the measurement period and the value sets the manifest declares for the measure.
    """
    import fhir4ds

    if manifest is None:
        stage.unavailable("needs the manifest (the gold is bound to the library, period and value sets it declares)")
        return None
    repo = _repo_root()
    measures = {m["id"]: m for m in manifest["measures"]}
    libraries = {measure: repo / entry["library"] for measure, entry in measures.items()}
    missing = [str(path) for path in libraries.values() if not path.is_file()]
    if missing:
        stage.unavailable(f"measure libraries are not in this checkout: {missing}")
        return None
    # the value-set directories are the ones holding the files the manifest identifies for these measures: one per
    # suite (qi-core-2025 for CMS125/CMS50, us-core-2025 for CMS69/CMS130/CMS124), nothing else
    declared_files = [Path(e["file"]) for entry in measures.values() for e in entry["valueset_expansion_identity"].values() if e["file"]]
    valueset_dirs = sorted({(repo / path).parent for path in declared_files})
    database = out / "measures" / "tier.duckdb"
    database.parent.mkdir(parents=True, exist_ok=True)
    if database.exists():
        database.unlink()
    con = fhir4ds.create_connection(str(database))
    loaded = _load_tier(con, root)
    counts: dict[str, Any] = {"value_sets": 0, "value_set_files": 0}
    for valueset_dir in valueset_dirs:
        for key, value in _load_valuesets(fhir4ds.FHIRDataLoader(con), valueset_dir).items():
            counts[key] += value
    counts["value_set_directories"] = [d.relative_to(repo).as_posix() for d in valueset_dirs]
    stage.counts.update({"fhir_resources_loaded": loaded, **counts})
    # the scope is the tier's, read from what the stage just loaded into the database (never from the gold)
    scope = _loaded_patients(con)
    stage.counts["patients"] = len(scope)
    compared: list[str] = []
    not_compared: list[str] = []
    any_unknown = False
    # suite by suite (gold.SUITE_EVALUATION_ORDER), each suite's measures consecutively, in manifest order within
    declared_order = list(libraries)
    evaluation_order = sorted(declared_order, key=lambda m: (gold.SUITE_EVALUATION_ORDER.index(gold.MEASURE_SUITE[m]), declared_order.index(m)))
    stage.counts["evaluation_order"] = evaluation_order
    for measure in evaluation_order:
        library = libraries[measure]
        expected = derived_gold["populations"][measure]
        entry = measures[measure]
        # two layers, reported beside each other: the flags are what is compared; the attributed counts are what a
        # MeasureReport would count (FHIR CQM attribution) and are never compared with the engine's flags
        stage.counts[f"{measure}_attributed_counts"] = expected.get("attributed_counts") or {"count": None, "reason": "this gold predates the attribution layer"}
        stage.counts[f"{measure}_attribution_differences"] = len(expected.get("attribution_differences", []))
        # --- the gold is bound to what this stage actually uses -------------------------------------------------
        named = stage.check(f"{measure}: the gold names exactly the tier's patients, each once", sorted(r["patient_id"] for r in expected["per_patient"]) == scope, {"gold": len(expected["per_patient"]), "tier": len(scope)})
        library_bound = stage.check(f"{measure}: the gold's library is the library evaluated (the manifest's)", expected["library"] == library.stem, {"gold": expected["library"], "evaluated": library.stem})
        period_bound = stage.check(f"{measure}: the manifest's measurement period is the period the gold was derived for", (parse_period(entry["measurement_period"]["start"]), parse_period(entry["measurement_period"]["end"])) == (parse_period(gold.PERIOD["start"]), parse_period(gold.PERIOD["end"])), {"manifest": entry["measurement_period"], "gold": {"start": gold.PERIOD["start"], "end": gold.PERIOD["end"]}})
        if entry.get("evaluable") is False:
            # declared not evaluable on this checkout (the manifest names the missing included libraries); the gold
            # is still bound and re-derived by the quality stage. Said in the stage's reason, never silently skipped.
            note = entry.get("evaluable_note")
            not_compared.append(f"{measure} (not evaluable: {note})")
            stage.counts[f"{measure}_not_compared"] = {"reason": note, "evaluable": False}
            continue
        declared = [Path(e["file"]) for e in entry["valueset_expansion_identity"].values() if e["file"]]
        valuesets_bound = stage.check(
            f"{measure}: the value sets loaded are the ones the manifest identifies (present, and from a loaded suite directory)",
            all((repo / path).is_file() and (repo / path).parent in valueset_dirs for path in declared),
            {"directories": counts["value_set_directories"], "declared_present": [path.name for path in declared], "declared_absent": len(entry["valueset_expansion_identity"]) - len(declared)},
        )
        stage.counts[f"{measure}_value_set_files"] = {path.name: digest.sha256_file(repo / path) for path in sorted(declared)}
        # a gold that is not bound to this tier's patients, library, period and terminology is not a referee (PR136-R03)
        bound = named and library_bound and period_bound and valuesets_bound
        stage.counts[f"{measure}_bound"] = bound
        if not bound:
            not_compared.append(measure)
            continue
        start, end = (parse_period(entry["measurement_period"][key]) for key in ("start", "end"))
        relation = fhir4ds.evaluate_measure(
            str(library),
            con,
            output_columns=POPULATION_COLUMNS,
            parameters={"Measurement Period": (start, end)},
            # the harness's include paths for the suite, as the manifest records them for this measure
            include_paths=[str(repo / path) for path in entry["include_paths"]],
            membership_columns=list(POPULATION_COLUMNS),
            # patient_ids is left to the API ("derive all patients from resources.patient_ref"): the database holds
            # exactly the verified tier. Passing the ids explicitly takes another translation path in the product in
            # which a library included under a QUALIFIED name fails to load (CMS69: "Included library
            # 'hl7.fhir.uv.cql.FHIRHelpers' ... could not be loaded"), reported on AMUX-334, not patched here. The
            # answer is still held to the tier: every row must be one of ``scope``, each exactly once (below).
            patient_ids=None,
        )
        rows = _rows_of(relation)
        _write_json(out / "measures" / f"{measure}.rows.json", [{"patient_id": str(r.get("patient_id")), **{name: _flag(r.get(name)) for name in POPULATION_COLUMNS}} for r in rows])
        stage.output(out / "measures" / f"{measure}.rows.json", out)
        measured = {name: sum(1 for row in rows if _flag(row.get(name)) is True) for name in POPULATION_COLUMNS}
        stage.counts[f"{measure}_measured"] = measured
        declared_unknown = {(str(item["population"]), str(patient)) for item in expected["unknown"] for patient in item.get("patients", [])}
        found = compare_patients(expected["per_patient"], rows, scope, declared_unknown)
        inventory_problems = {key: value for key, value in found.items() if key.endswith(("_missing", "_unexpected", "_duplicated")) and value}
        stage.check(f"{measure}: one row per tier patient, none omitted, none duplicated, none unexpected", not inventory_problems, inventory_problems or None)
        stage.check(f"{measure}: every KNOWN per-patient population flag equals the gold", not found["wrong_known_cells"], found["wrong_known_cells"][:12])
        # --- comparison (b): the engine's SCORING layer against the gold's attributed counts ------------------
        # (a) above compared definition flags; this compares what the report would count, so a patient outside the
        # initial population is never counted in a numerator the report shows. Counts only: per-patient scored
        # membership is not exposed by any public surface (follow-up).
        scored: dict[str, Any] = {"status": "not compared", "reason": "the gold predates the attribution layer"}
        attributed = expected.get("attributed_counts")
        if attributed is not None and entry.get("measure_resource"):
            engine = scored_counts(con, measure, entry, library, start, end, repo)
            stage.counts[f"{measure}_scored_counts"] = engine
            compared_pops, not_compared_pops = [], {}
            bounded: dict[str, list[int]] = {}
            for name, key in (("initial_population", "initial_population"), ("denominator", "denominator"), ("numerator", "numerator"), ("denominator_exclusion", "denominator_exclusion")):
                if engine.get(key) is None:
                    not_compared_pops[name] = "the engine published no scored count"
                    continue
                if attributed.get(name) is not None:
                    compared_pops.append(name)
                    stage.check(f"{measure}: scored {name} (engine) equals the gold's attributed {name}", engine[key] == attributed[name], {"engine": engine[key], "gold_attributed": attributed[name], "gold_flag_count": expected["counts"].get(name)})
                elif (expected.get("attributed_bounds") or {}).get(name):
                    # an exclusion the gold does not derive keeps the gold's count open: the engine's count must lie
                    # inside the bounds (a numerator's upper bound excludes every patient outside the population)
                    low, high = expected["attributed_bounds"][name]["min"], expected["attributed_bounds"][name]["max"]
                    bounded[name] = [low, high]
                    stage.check(f"{measure}: scored {name} (engine) lies within the gold's attributed bounds", low <= engine[key] <= high, {"engine": engine[key], "gold_bounds": [low, high], "gold_flag_count": expected["counts"].get(name)})
                else:
                    not_compared_pops[name] = (expected.get("attributed_count_reasons") or {}).get(name) or "not derivable on this side"
            scored = {"compared": compared_pops, "within_bounds": bounded, "not_compared": not_compared_pops, "differences_recorded": len(expected.get("attribution_differences", []))}
            stage.counts[f"{measure}_scoring_comparison"] = scored
        # counts are a reconciliation of the flags, never the comparison (PR136-R03)
        reconciliation = {}
        for name in POPULATION_COLUMNS:
            gold_flags = [r.get(name) for r in expected["per_patient"]]
            unknown_here = sum(1 for value in gold_flags if value is None)
            reconciliation[name] = {"gold_count": expected["counts"].get(name), "measured_count": measured[name], "sum_of_known_gold_flags": sum(1 for value in gold_flags if value is True), "unknown_gold_cells": unknown_here}
        stage.counts[f"{measure}_compared_cells"] = found["known_cells_compared"]
        stage.counts[f"{measure}_per_patient"] = found
        stage.counts[f"{measure}_count_reconciliation"] = reconciliation
        stage.check(f"{measure}: each known gold count is the sum of its own per-patient flags", all(block["gold_count"] == block["sum_of_known_gold_flags"] for block in reconciliation.values() if block["gold_count"] is not None), reconciliation)
        stage.check(f"{measure}: where no cell is unknown the measured count equals the gold count", all(block["measured_count"] == block["gold_count"] for block in reconciliation.values() if block["unknown_gold_cells"] == 0 and block["gold_count"] is not None), reconciliation)
        unknown = sorted(found["unknown_gold_cells"])
        any_unknown = any_unknown or bool(unknown)
        if unknown:
            stage.counts[f"{measure}_not_compared"] = {"populations": unknown, "cells": found["unknown_gold_cells"], "reason": f"the gold is unknown for {unknown} on {sum(found['unknown_gold_cells'].values())} patient cells; those cells are recorded, not judged"}
        if found["known_cells_compared"]:
            compared.append(f"{measure} ({found['known_cells_compared']} cells)")
        else:
            not_compared.append(measure)
    con.close()
    # a measure with no known cell was NOT checked; the stage must not claim otherwise (review F-09)
    if stage.status != "ran":
        pass  # a failed check is never talked over by a lesser status
    elif not compared:
        stage.unavailable(f"no measure was compared: {not_compared} (gold unknown for every cell, or the gold is not bound to the library, period and value sets)")
    elif any_unknown or not_compared:
        notes = [f"compared {', '.join(compared)}"]
        if not_compared:
            notes.append(f"not compared: {not_compared}")
        if any_unknown:
            notes.append("some gold cells are unknown and were not judged (see <measure>_not_compared)")
        stage.ran_with("; ".join(notes))
    _write_json(out / "measures" / "counts.json", stage.counts)
    stage.output(out / "measures" / "counts.json", out)
    return database


def scored_counts(con, measure: str, entry: dict[str, Any], library: Path, start: dt.datetime, end: dt.datetime, repo: Path) -> dict[str, Any]:
    """What the measure's report would count: the public ``fhir4ds.dqm.MeasureEvaluator`` and its ``summary_report``.

    This is the engine's SCORING layer (FHIR CQM attribution as `MeasureEvaluator._population_masks` applies it),
    kept apart from the per-patient definition flags. ``summary_report`` publishes counts only: no public surface
    exposes scored membership per patient, so that comparison is a recorded follow-up, not invented here.
    """
    from fhir4ds.dqm import MeasureEvaluator

    evaluator = MeasureEvaluator(con)
    result = evaluator.evaluate(
        measure_bundle=str(repo / entry["measure_resource"]),
        cql_library_path=str(library),
        parameters={"Measurement Period": (start, end)},
        include_paths=[str(repo / path) for path in entry["include_paths"]],
    )
    summary = evaluator.summary_report(result)
    keys = ("initial_population", "denominator", "denominator_exclusion", "denominator_exception", "denominator_final", "numerator", "numerator_final")
    return {key: summary.get(key) for key in keys} | {"total_patients": summary.get("total_patients"), "performance_rate": summary.get("performance_rate")}


def run_workload(database: Path | None, out: Path, stage: Stage) -> None:
    """The public workload contract and assessment for each measure."""
    if database is None or not database.is_file():
        stage.unavailable("needs the measure stage's database (the measures stage did not run)")
        return
    cql_dir = MEASURE_SOURCE / "cql"
    environment = _stage_environment()
    for measure, name in MEASURE_LIBRARIES.items():
        contract = out / "workload" / f"{measure}.contract.json"
        assessment = out / "workload" / f"{measure}.assessment.json"
        steps = (
            ("extract", [sys.executable, "-m", "fhir4ds.workload", "extract", str(cql_dir / f"{name}.cql"), "--id", measure, "--kind", "measure", "--include-dir", str(cql_dir), "--output", str(contract)]),
            ("assess", [sys.executable, "-m", "fhir4ds.workload", "assess", "--contract", str(contract), "--db", str(database), "--valuesets", str(VALUESET_DIR), "--output", str(assessment)]),
        )
        for step, argv in steps:
            proc = subprocess.run(argv, capture_output=True, text=True, check=False, env=environment)
            tail = (proc.stderr or proc.stdout)[-600:]
            if _ADDRESS_SPACE_CAP in proc.stderr and allocation_failure_is_limit(_address_limit_bytes()):
                # a 32 KB block that cannot be allocated while a FINITE address-space limit is in force
                # is consistent with the documented scripts/capped.sh hazard; without such a limit it is
                # an engine failure and is recorded as one (review F-06)
                stage.unavailable(
                    f"`fhir4ds workload {step}` could not allocate a small block inside this process's address-space limit "
                    f"({_address_limit_gb()} GB): consistent with the documented scripts/capped.sh hazard (resident memory stays small, "
                    "address space does not); not measured here, not a failed check. Run uncapped to measure it."
                )
                return
            if step == "extract":
                # `assess` exits 1 when it wrote an assessment with unavailable requirements: a
                # measured partial answer, not a failure (the CLI's own convention)
                expected = (0,)
            else:
                expected = (0, 1)
            stage.check(f"{measure}: `fhir4ds workload {step}` ran (exit {' or '.join(map(str, expected))})", proc.returncode in expected, tail if proc.returncode not in expected else None)
            stage.output(contract if step == "extract" else assessment, out)
            if step == "assess" and assessment.is_file():
                document = json.loads(assessment.read_text())
                statuses = [row.get("status") for row in document["requirements"]]
                stage.counts[f"{measure}_requirements"] = len(statuses)
                stage.counts[f"{measure}_requirements_unavailable"] = statuses.count("unavailable")
                stage.counts[f"{measure}_requirements_not_applicable"] = statuses.count("not_applicable")


_ADDRESS_SPACE_CAP = "Out of Memory Error: Failed to allocate block"


def _address_limit_bytes() -> int | None:
    """The soft ``RLIMIT_AS`` in bytes, or ``None`` when it is unlimited."""
    import resource

    soft, _ = resource.getrlimit(resource.RLIMIT_AS)
    return None if soft == resource.RLIM_INFINITY else soft


def allocation_failure_is_limit(limit_bytes: int | None) -> bool:
    """An allocation failure may be blamed on the sandbox only while a finite address-space limit is in force."""
    return limit_bytes is not None


def _address_limit_gb() -> str:
    limit = _address_limit_bytes()
    return "unlimited" if limit is None else str(round(limit / 2**30))


def _medterm_available() -> str | None:
    """``None`` when the enrichment service is importable, else the reason it is not (no import)."""
    spec = importlib.util.find_spec("medterm4ds")
    if spec is None:
        return "medterm4ds is not installed (optional dependency)"
    origin = Path(spec.origin) if spec.origin else None
    service = origin.parent / MEDTERM_SERVICE if origin else None
    if service is None or not service.is_file():
        return f"{MEDTERM_SERVICE} is absent in the installed medterm4ds (needs 0.0.18 or later)"
    return None


# The public command (``fhir4ds enrich run``), as a module invocation: ``fhir4ds.enrichment.cli`` only
# DEFINES the sub-command and has no entry point, so ``python -m fhir4ds.enrichment.cli run`` exits 0
# and writes nothing (PR136-R04). ``fhir4ds.cli`` is the module that dispatches it.
ENRICH_COMMAND = ("-m", "fhir4ds.cli", "enrich", "run")


def enrich_command(source: Path, terminology_db: Path, target: Path, policy_file: Path) -> list[str]:
    """``argv`` of one enrichment run, without the interpreter (the seam the tests stand behind)."""
    return [*ENRICH_COMMAND, "--input", str(source), "--terminology-db", str(terminology_db), "--out", str(target), "--policy", str(policy_file)]


def _run_enrich(argv: list[str], environment: dict[str, str]) -> subprocess.CompletedProcess:
    """Run one enrichment command in a subprocess (never an in-process import of medterm4ds)."""
    return subprocess.run([sys.executable, *argv], capture_output=True, text=True, check=False, env=environment)


def _enrichment_service() -> dict[str, Any] | str:
    """Version and source of the enrichment service the command will import, or the reason it cannot be read.

    Asked in a subprocess of its own so the answer is the one the command gets, under the same environment.
    """
    program = "import medterm4ds, medterm4ds.services.enrichment as service, sys; print(getattr(medterm4ds, '__version__', 'unknown')); print(medterm4ds.__file__); print(service.__file__)"
    proc = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=False, env=_stage_environment())
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or len(lines) != 3:
        return f"the enrichment service's version and source could not be read (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()[-400:]}"
    return {"medterm4ds_version": lines[0], "medterm4ds_file": lines[1], "enrichment_service_file": lines[2]}


def _stage_environment() -> dict[str, str]:
    """The environment of a spawned command: this checkout's package first, then whatever the caller set.

    A local, authorized terminology output path on ``PYTHONPATH`` stays visible (PR136-R04).
    """
    paths = [str(_repo_root()), *(part for part in os.environ.get("PYTHONPATH", "").split(os.pathsep) if part)]
    return {**os.environ, "PYTHONPATH": os.pathsep.join(paths)}


def _fresh_artifacts(target: Path, started_s: int) -> list[str]:
    """Why ``target`` does not hold the artifacts of THIS invocation (PR136-R04): absent, or older than the call."""
    problems = []
    for name in enrichment.RUN_FILES:
        path = target / name
        if not path.is_file():
            problems.append(f"{name} was not written")
        elif int(path.stat().st_mtime) < started_s:
            problems.append(f"{name} is older than this invocation (stale)")
    return problems


def run_enrichment(root: Path, out: Path, stage: Stage, terminology_db: Path | None) -> None:
    """``fhir4ds enrich run`` for each policy variant, in a subprocess (never an in-process import).

    ``enrichment_off`` is the unchanged source and invokes nothing. Every other variant is run through the
    public command into a fresh private directory; the artifacts must exist and be newer than the call; and
    the OUTPUT is checked resource by resource (``rt_a.enrichment``).
    """
    reason = _medterm_available()
    if reason:
        stage.unavailable(reason)
        return
    if terminology_db is None:
        stage.unavailable("needs --terminology-db (a medterm4ds terminology DuckDB file)")
        return
    service = _enrichment_service()
    if isinstance(service, str):
        stage.unavailable(service)
        return
    stage.counts["service"] = service
    definitions = json.loads((HERE / "scenarios" / "enrichment_policies.json").read_text())["variants"]
    clean = synthea.read_fhir_directory(root / "fhir")
    stage.counts["input_resources"] = len(clean)
    source = out / "enrichment" / "input.ndjson"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("".join(reconcile.canonical_json(r) + "\n" for r in clean))
    environment = _stage_environment()
    for name in sorted(definitions):
        policy = definitions[name]["policy"]
        if policy is None:
            # the baseline: the unchanged source. No command is run, so nothing can be stale or missing.
            stage.check(f"{name}: the unchanged source is the baseline (no invocation, nothing added)", True, {"resources": len(clean), "content_digest": reconcile.content_digest(clean)})
            stage.counts[f"{name}_resources"] = len(clean)
            continue
        target = out / "enrichment" / name
        if target.exists():
            # an output directory that is already there holds artifacts of an EARLIER run: refuse it, never read it
            stage.check(f"{name}: the output path is fresh (no earlier run's artifacts can be read)", False, str(target))
            continue
        policy_file = out / "enrichment" / f"{name}.policy.json"
        _write_json(policy_file, policy)
        argv = enrich_command(source, terminology_db, target, policy_file)
        started = int(time.time())
        proc = _run_enrich(argv, environment)
        stage.check(f"{name}: `fhir4ds enrich run` exited 0", proc.returncode == 0, proc.stderr[-600:] if proc.returncode else None)
        stale = _fresh_artifacts(target, started)
        stage.check(f"{name}: this invocation wrote every artifact of a run (present, newer than the call)", proc.returncode == 0 and not stale, stale or None)
        if stale:
            continue
        enriched = [json.loads(line) for line in (target / "enriched.ndjson").read_text().splitlines() if line.strip()]
        run_record = json.loads((target / "enrichment_run.json").read_text())
        stage.counts[f"{name}_resources"] = len(enriched)
        for check in enrichment.check_output(policy, clean, enriched, run_record):
            stage.check(f"{name}: {check['name']}", check["ok"], check["detail"])
        stage.counts[f"{name}_applied"] = sum(len(entry.get("applied_codes") or ()) for entry in run_record.get("entries") or [])
        stage.output(target, out)
        stage.output(policy_file, out)


def product_origin() -> dict[str, Any]:
    """Which ``fhir4ds`` copy the stages import, and whether it is this checkout's (review F-22)."""
    import fhir4ds

    location = Path(fhir4ds.__file__).resolve()
    return {"version": fhir4ds.__version__, "file": location.as_posix(), "under_this_checkout": _repo_root() in location.parents}


REMEDY = 'pip install -e ".[dev,measures]" in this checkout, or put this checkout first on PYTHONPATH'


def foreign_product_detail(error: Exception) -> dict[str, Any] | None:
    """A missing-name or wrong-signature error raised by a product call under ANOTHER copy of ``fhir4ds``.

    Running against an installed release is allowed; this only says which copy answered and
    how to switch, so the failure is not read as a defect of this checkout.
    """
    if not isinstance(error, (ModuleNotFoundError, ImportError, TypeError)):
        return None
    origin = product_origin()
    if origin["under_this_checkout"]:
        return None
    return {
        "error": f"{type(error).__name__}: {str(error)[:600]}",
        "fhir4ds_that_answered": origin,
        "explanation": "this stage imports the INSTALLED fhir4ds, which is not this checkout's copy; the error may belong to that copy's code",
        "remedy": REMEDY,
    }


def _record_stage_error(stage: Stage, name: str, error: Exception) -> None:
    detail = foreign_product_detail(error) or str(error)[:600]
    stage.check(f"{name} raised {type(error).__name__}", False, detail)


def _repo_root() -> Path:
    """The repository root: every path the runner uses is resolved against it, never against the cwd."""
    return HERE.parent.parent




def tier_defects(manifest: dict[str, Any], tier: str) -> list[dict[str, Any]]:
    """The defects the tier's corrupted variant was built with, out of the vocabulary, in vocabulary order.

    The manifest records the list per tier; ``null`` means the whole vocabulary. Defects the vocabulary
    defines that this tier's variant does not carry are reported by the run, never applied silently.
    """
    vocabulary = variants.load_defects(HERE / "scenarios" / "defects.json")
    ids = manifest["tiers"][tier]["defects"]
    return [d for d in vocabulary if ids is None or d["id"] in ids]


# --- the run -----------------------------------------------------------------------------------


def run(manifest_path: Path, tier: str, out: Path, stages: list[str], data_root: Path, terminology_db: Path | None, gold_path: Path | None = None, allow_unverified_identity: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        manifest = json.loads(manifest_path.read_text())
    except json.JSONDecodeError as error:
        raise schema.ManifestFormatError(manifest_path.name, None, schema.FORMAT_VERSION, f"it is not JSON: {error}") from error
    if not isinstance(manifest, dict) or manifest.get("format_version") != schema.FORMAT_VERSION:
        found = manifest.get("format_version") if isinstance(manifest, dict) else None
        raise schema.ManifestFormatError(manifest_path.name, found, schema.FORMAT_VERSION)
    try:
        schema.validate_manifest(manifest)
    except schema.SchemaError as error:
        raise schema.ManifestFormatError(manifest_path.name, manifest["format_version"], schema.FORMAT_VERSION, str(error)) from error
    unknown = [s for s in stages if s not in ALL_STAGES]
    if unknown:
        raise SystemExit(f"unknown stage(s) {unknown}; known: {list(ALL_STAGES)}")
    if tier not in manifest["tiers"]:
        raise SystemExit(f"the manifest names no tier {tier!r}")
    out.mkdir(parents=True, exist_ok=True)
    root = locate_tier(manifest, tier, data_root)
    gold_path = gold_path or _default_gold(root, tier)
    started = _utc()
    records: dict[str, Stage] = {name: Stage(name, _command_for(name)) for name in ALL_STAGES}
    summary: dict[str, Any] | None = None
    database: Path | None = None
    # the tier must BE what the manifest declares before anything consumes it (PR136-R01)
    identity = binding.bind_tier(manifest, tier, root, gold_path, _repo_root())
    exploratory = identity.status != binding.VERIFIED and allow_unverified_identity
    bound = identity.status == binding.VERIFIED or exploratory
    # the identity stage is the linkage half of the one RT-B reference run: asking for it asks for ingest
    requested = [name for name in ALL_STAGES if name in stages or (name == "ingest" and "identity" in stages)]
    if not requested:
        raise SystemExit("no stage was requested; known stages: " + ", ".join(ALL_STAGES))
    if "identity" in stages and "ingest" not in stages:
        records["ingest"].implied_by = "the identity stage"
    for name in requested:  # dependency order, whatever order the caller named them in
        stage = records[name]
        stage.status, stage.reason, stage.started = "ran", "", time.perf_counter()
        if not bound:
            stage.unavailable(f"blocked: the tier's identity is {identity.status} ({'; '.join(identity.record()['failing'][:4])}); bind it to its manifest or pass --allow-unverified-identity for a labelled exploratory run")
            stage.finish()
            continue
        unmet = unmet_prerequisites(name, records, requested)
        if unmet:
            stage.unavailable(f"blocked: {'; '.join(unmet)}")
            stage.finish()
            continue
        try:
            if name == "ingest":
                summary = run_ingest(root, out, stage)
                _verify_crosswalk_from_run(identity, manifest, tier, root, out)
            elif name == "identity":
                run_identity(summary, stage, out / "ingest")
            elif name == "quality":
                run_quality(root, tier, gold_path, out, stage, defects=tier_defects(manifest, tier), declared=manifest["tiers"][tier]["digests"])
            elif name == "measures":
                # the committed gold, whose digest the identity binding verified against the manifest; never a
                # derivation this run made on its own when the anchor that verifies it did not pass (PR136-R05)
                database = run_measures(root, json.loads(gold_path.read_text()), out, stage, manifest=manifest)
            elif name == "workload":
                run_workload(database, out, stage)
            elif name == "enrichment":
                run_enrichment(root, out, stage, terminology_db)
        except Exception as error:  # noqa: BLE001 -- a failed stage is recorded by name; the run continues
            _record_stage_error(stage, name, error)
        finally:
            stage.finish()
            if stage.implied_by:
                stage.reason = f"{stage.reason}; requested by {stage.implied_by}"
    unchanged = binding.recheck_sources(identity, root, gold_path, _repo_root()) if bound else None
    verdict = aggregate_verdict(records, identity.status, unchanged, exploratory)
    import duckdb

    import fhir4ds

    source_rows = records["ingest"].counts.get("source_csv_rows")
    counts = records["quality"].counts
    row_counts: dict[str, Any] = {
        "source": source_rows if source_rows is not None else digest.csv_content_digest(root / "csv")["rows"],
        "mapped": records["ingest"].counts.get("mapped_claims_resources"),
        "clean": counts.get("resources_clean"),
        "corrupted": counts.get("resources_corrupted"),
        "repaired": counts.get("resources_repaired"),
        "enriched": records["enrichment"].counts.get("enrichment_on_resources"),
    }
    reasons = {
        key: f"stage '{owner}' is {records[owner].status}: {records[owner].reason}"
        for key, owner in (("mapped", "ingest"), ("clean", "quality"), ("corrupted", "quality"), ("repaired", "quality"), ("enriched", "enrichment"))
        if row_counts[key] is None
    }
    run_manifest = {
        "format_version": 1,
        "tier": tier,
        "started_utc": started,
        "finished_utc": _utc(),
        "manifest": {"path": manifest_path.name, "sha256": _sha256(manifest_path)},
        "data_root": str(data_root),
        "tier_location": root.relative_to(_repo_root()).as_posix() if _repo_root() in root.parents else str(root),
        "identity": {**identity.record(), "mode": "verified" if identity.status == binding.VERIFIED else "exploratory" if exploratory else "refused", "exploratory": exploratory, "sources_unchanged_after_the_stages": unchanged if bound else None},
        "input": {
            "csv": digest.csv_content_digest(root / "csv"),
            "fhir": digest.fhir_digests(root / "fhir"),
            "gold": {"file": gold_path.name, "sha256": _sha256(gold_path), "committed": _repo_root() in gold_path.parents},
        },
        "environment": {
            "python": sys.version.split()[0],
            "duckdb": duckdb.__version__,
            "fhir4ds": fhir4ds.__version__,
            "fhir4ds_file": Path(fhir4ds.__file__).resolve().as_posix(),
            "fhir4ds_under_this_checkout": _repo_root() in Path(fhir4ds.__file__).resolve().parents,
            "medterm4ds_enrichment_service": _medterm_available() is None,
            "medterm4ds_enrichment_service_reason": _medterm_available(),
        },
        "stages": [records[name].record() for name in ALL_STAGES],
        # a refused tier (identity mismatch) or a source that changed under the run is a failed run, never a green one
        "ok": all(s.status != "failed" for s in records.values()) and identity.status != binding.MISMATCH and unchanged is not False,
        "verdict": verdict,
    }
    summary_doc = {
        "tier": tier,
        "ok": run_manifest["ok"],
        "verdict": verdict["verdict"],
        "complete": verdict["complete"],
        "stage_status": {name: records[name].status for name in ALL_STAGES},
        "stages_not_requested": verdict["not_requested"],
        "stages_blocked": verdict["blocked"],
        "stages_failed": verdict["failed"],
        "exploratory": exploratory,
        "row_counts": row_counts,
        "row_count_reasons": reasons,
        "measured_populations": {m: records["measures"].counts.get(f"{m}_measured") for m in (m["id"] for m in manifest["measures"])},
        "measured_population_reason": None if records["measures"].status == "ran" else f"stage 'measures' is {records['measures'].status}: {records['measures'].reason}",
        "gold_populations": {m: counts.get(f"gold_{m}") for m in (m["id"] for m in manifest["measures"])},
        "comparisons": {
            "definition_flags": "engine per-patient definition flags against gold definition flags (checks '<measure>: every KNOWN per-patient population flag equals the gold')",
            "scoring": "engine scored population counts (MeasureEvaluator.summary_report) against gold attributed_counts (checks '<measure>: scored <population> (engine) equals the gold's attributed <population>'); per-patient scored membership is not public and is not compared",
        },
        "scoring_comparison": {m: records["measures"].counts.get(f"{m}_scoring_comparison", {"status": "not compared"}) for m in (m["id"] for m in manifest["measures"])},
    }
    _write_json(out / "run_manifest.json", run_manifest)
    _write_json(out / "summary.json", summary_doc)
    return run_manifest, summary_doc


def unmet_prerequisites(name: str, records: dict[str, Stage], requested: list[str]) -> list[str]:
    """Why ``name`` cannot run on what the run has so far (the dependency graph of the stages)."""
    reasons: list[str] = []
    if name == "identity" and records["ingest"].status != "ran":
        reasons.append(f"the ingest stage (its reference run) is {records['ingest'].status}")
    if name == "measures" and "quality" in requested and records["quality"].status != "ran":
        reasons.append(f"the quality stage is {records['quality'].status}, so the gold it anchors is not verified")
    if name == "workload" and records["measures"].status != "ran":
        reasons.append("the measures stage did not run and leave a database" if records["measures"].status == "not_requested" else f"the measures stage is {records['measures'].status}")
    return reasons


def aggregate_verdict(records: dict[str, Stage], identity_status: str, sources_unchanged: bool | None, exploratory: bool) -> dict[str, Any]:
    """``passed``, ``failed`` or ``blocked`` over the REQUESTED stages: execution is not acceptance (PR136-R05).

    A stage that was not asked for is ``not_requested`` and does not count. A requested stage that could
    not run makes the run ``blocked`` (not complete) however well everything else went.
    """
    requested = [name for name in ALL_STAGES if records[name].status != "not_requested"]
    failed = [name for name in requested if records[name].status == "failed"]
    blocked = {name: records[name].reason for name in requested if records[name].status == "unavailable"}
    if identity_status == binding.MISMATCH:
        failed.insert(0, "identity")
    elif identity_status == binding.UNVERIFIED:
        blocked = {"identity": "the manifest declares no value for an identity field", **blocked}
    if sources_unchanged is False:
        failed.append("sources changed during the run")
    verdict = "failed" if failed else "blocked" if blocked or exploratory else "passed"
    return {"verdict": verdict, "complete": verdict == "passed", "mode": "exploratory" if exploratory else "verified", "requested": requested, "not_requested": [name for name in ALL_STAGES if name not in requested], "failed": failed, "blocked": blocked}


def _command_for(name: str) -> str:
    return {
        "ingest": "rt_b.reference_run.reference_run(dataset_root, out/ingest)",
        "identity": "the same reference_run: fhir4ds.matching / fhir4ds.dedup evaluators",
        "quality": "rt_a.variants / rt_a.gold (pure)",
        "measures": "fhir4ds.evaluate_measure(library, conn, ...) per measure",
        "workload": "python -m fhir4ds.workload extract|assess",
        "enrichment": "python -m fhir4ds.cli enrich run (subprocess)",
    }[name]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, default=HERE / "datasets" / "manifest.json")
    parser.add_argument("--tier", default="tutorial")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--stages", default=",".join(ALL_STAGES), help="comma separated; default all")
    parser.add_argument("--data-root", type=Path, default=Path(os.environ.get("FHIR4DS_REFERENCE_DATA", Path.home() / ".cache/fhir4ds/reference-workflows")))
    parser.add_argument("--terminology-db", type=Path, help="medterm4ds terminology DuckDB file (enrichment stage)")
    parser.add_argument("--gold", type=Path, help="expected gold of the tier (default: expected/gold/<tier>.json); an explicit file is bound to the manifest's gold digest like the default one")
    parser.add_argument("--allow-unverified-identity", action="store_true", help="exploratory mode: run the stages although the tier's identity is not verified; the run manifest is stamped 'exploratory' and the run is never a complete verification")
    args = parser.parse_args(argv)
    try:
        manifest, _ = _run_or_refused(args)
    except schema.ManifestFormatError as error:
        # a manifest this code cannot read: said plainly, exit 1, and a run manifest so the refusal is on record
        print(f"run_reference_workflows: {error.message}", file=sys.stderr)
        _write_json(args.out / "run_manifest.json", _refused_manifest(args, error))
        _write_json(args.out / "summary.json", {"tier": args.tier, "ok": False, "verdict": "failed", "complete": False, "exploratory": False, "stages_failed": ["manifest"], "reason": error.message})
        return 1
    for stage in manifest["stages"]:
        print(f"{stage['name']:11} {stage['status']:11} {stage['reason']}")
    print(f"ok={manifest['ok']}")
    verdict = manifest["verdict"]
    tail = "" if verdict["verdict"] == "passed" else f" failed={verdict['failed']} blocked={sorted(verdict['blocked'])}"
    print(f"verdict={verdict['verdict']} complete={verdict['complete']}{tail}")
    return {"passed": 0, "failed": 1, "blocked": 2}[verdict["verdict"]]


def _run_or_refused(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    return run(args.manifest, args.tier, args.out, [s for s in args.stages.split(",") if s], args.data_root, args.terminology_db, args.gold, args.allow_unverified_identity)


def _refused_manifest(args: argparse.Namespace, error: schema.ManifestFormatError) -> dict[str, Any]:
    """The record of a run that could not start: nothing was bound, no stage ran, the manifest is the reason."""
    reason = f"blocked: {error.message}"
    stages = []
    for name in ALL_STAGES:
        stage = Stage(name, _command_for(name))
        if name in [s for s in args.stages.split(",") if s]:
            stage.unavailable(reason)
        stage.finish()
        stages.append(stage.record())
    return {
        "format_version": 1,
        "tier": args.tier,
        "identity": {"status": "unverified", "mode": "refused", "exploratory": False, "failing": ["manifest"], "reason": error.message},
        "manifest": {"path": args.manifest.name, "format_version": error.found, "supported_format_version": error.supported},
        "stages": stages,
        "ok": False,
        "verdict": {"verdict": "failed", "complete": False, "mode": "refused", "requested": [s["name"] for s in stages if s["status"] != "not_requested"], "not_requested": [s["name"] for s in stages if s["status"] == "not_requested"], "failed": ["manifest"], "blocked": {}},
    }

if __name__ == "__main__":
    sys.exit(main())
