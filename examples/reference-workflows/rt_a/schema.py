"""Validation of the shared data files, with no new dependency.

The rules are small on purpose. Beyond "the named fields are present and of their
type", two rules carry the contract of the design:

* **a null always carries its reason** — every ``null`` value must sit next to a
  non-empty ``<field>_reason`` (or a ``reason`` on its object), so an unknown is never
  mistaken for a measured value;
* **a count is never a stand-in** — ``patient_count`` is a positive integer, and a
  location is relative (nothing reads a cohort's absolute path from the manifest).

Format version 2 (2026-12-24, PR136-R01/R06) adds what a runner needs to BIND a tier to its
declared identity before any stage consumes it: the gold digest and the defect ids of each
tier's corrupted variant, and the content digest of every value-set expansion a measure
reads. Nothing reads version 1 any more: a version 1 file lacks the gold digest and would
be verified against nothing.
"""

from __future__ import annotations

import re
from typing import Any

FORMAT_VERSION = 2
MANIFEST_FIELDS = {
    "format_version": int,
    "generated_by": dict,
    "generator": dict,
    "inventory": str,
    "tiers": dict,
    "crosswalk": dict,
    "variants": dict,
    "measures": list,
    "terminology": dict,
    "tools": dict,
    "open_decisions": list,
}
GENERATOR_FIELDS = ("tool", "version", "artifact_url", "artifact_sha256", "seed", "flags", "reference_time", "java_version", "licence", "citation")
TIER_FIELDS = ("patient_count", "patient_ids_digest", "location", "sources", "closure", "crosswalk_digest", "digests", "gold_digest", "defects")
EXPANSION_FIELDS = ("criterion", "file", "version", "expansion_sha256")
SOURCE_FIELDS = ("files", "sha256", "rows")
VARIANT_FIELDS = ("of_tier", "definition", "digest", "gold")
MEASURE_FIELDS = ("id", "version", "suite", "library", "measure_resource", "file_sha256", "measurement_period", "valueset_expansion_identity", "terminology", "include_paths", "includes", "evaluable")
DIGEST_VARIANTS = ("clean", "corrupted", "repaired")

INVENTORY_FIELDS = {"format_version": int, "datasets": list}
DATASET_FIELDS = ("name", "version", "upstream_url", "licence", "citation", "presence", "location", "digests", "note")
PRESENCES = ("committed", "local", "absent", "gitlink")

_SHA256 = re.compile(r"^(?:[0-9a-f]{64}|[0-9a-f]{40})$")  # sha256, or a git sha1 for a tree
_RELATIVE_FIELDS = ("location", "file", "path", "inventory")


class SchemaError(ValueError):
    """A data file does not follow its format; the message names the field."""


class ManifestFormatError(SchemaError):
    """The manifest file cannot be read as the format this code supports; nothing can be bound to it.

    ``found`` is the file's ``format_version`` (``None`` when it has none or is not JSON) and ``message`` names
    the file, the found version, the supported one and how to regenerate.
    """

    def __init__(self, path: str, found: Any, supported: int, detail: str | None = None) -> None:
        self.path, self.found, self.supported = path, found, supported
        self.message = (
            f"{path} is a manifest of format version {found!r}; this code reads {supported}. "
            + (detail + " " if detail else "")
            + "Regenerate it: python -m rt_a.prepare --dataset-root DIR --tier TIER --out DIR, then python -m rt_a.manifest --prepared TIER=DIR"
        )
        super().__init__(self.message)


def _check_fields(obj: Any, fields: dict[str, type] | tuple[str, ...], where: str) -> None:
    if not isinstance(obj, dict):
        raise SchemaError(f"{where} must be an object, got {type(obj).__name__}")
    missing = [f for f in fields if f not in obj]
    if missing:
        raise SchemaError(f"{where} lacks {missing}")
    if isinstance(fields, dict):
        for name, kind in fields.items():
            if type(obj[name]) is not kind:
                raise SchemaError(f"{where}.{name} must be {kind.__name__}, got {type(obj[name]).__name__}")


def check_nulls(value: Any, where: str, ancestor_reason: bool = False) -> None:
    """Every ``null`` is explained: ``<field>_reason`` beside it, or ``reason`` on its object or an ancestor.

    A ``<field>_reason`` key is present ONLY when its value is null (no empty reasons beside known
    values) and must be a non-empty string. A reason for ANOTHER field never explains a null.
    """
    if isinstance(value, dict):
        here = ancestor_reason or "reason" in value
        for key, item in value.items():
            if key.endswith("_reason"):
                explained = value.get(key[: -len("_reason")])
                if explained is not None:
                    raise SchemaError(f"{where}.{key} is present but {key[: -len('_reason')]} is not null: a reason belongs only beside a null")
                if not isinstance(item, str) or not item:
                    raise SchemaError(f"{where}.{key} must be a non-empty reason for the null {key[: -len('_reason')]!r}")
                continue
            if item is None and not (here or f"{key}_reason" in value):
                raise SchemaError(f"{where}.{key} is null without a reason")
            check_nulls(item, f"{where}.{key}", here)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            check_nulls(item, f"{where}[{index}]", False)


def _check_digest(value: Any, where: str) -> None:
    if value is not None and not (isinstance(value, str) and _SHA256.fullmatch(value)):
        raise SchemaError(f"{where} must be a sha256 hex digest or null with a reason")


def _check_relative(value: Any, where: str) -> None:
    if isinstance(value, str) and (value.startswith(("/", "~")) or re.match(r"^[A-Za-z]:[\\/]", value)):
        raise SchemaError(f"{where} must be a relative path (the data root is resolved at run time): {value!r}")


def validate_manifest(manifest: Any) -> None:
    """Raise ``SchemaError`` unless ``manifest`` follows the current format version."""
    _check_fields(manifest, MANIFEST_FIELDS, "manifest")
    if manifest["format_version"] != FORMAT_VERSION:
        raise SchemaError(f"manifest.format_version is {manifest['format_version']!r}; this code reads {FORMAT_VERSION}")
    _check_fields(manifest["generated_by"], ("fhir4ds_version", "python", "duckdb", "native_engine_slot"), "manifest.generated_by")
    _check_fields(manifest["generator"], GENERATOR_FIELDS, "manifest.generator")
    _check_relative(manifest["inventory"], "manifest.inventory")
    if not manifest["tiers"]:
        raise SchemaError("manifest.tiers names no tier")
    for name, tier in manifest["tiers"].items():
        where = f"manifest.tiers.{name}"
        _check_fields(tier, TIER_FIELDS, where)
        count = tier["patient_count"]
        if count is None:
            if not tier.get("patient_count_reason"):
                raise SchemaError(f"{where}.patient_count is null without a reason")
        elif type(count) is not int or count < 1:
            # a tier that was not generated has an unknown count: null, never 0
            raise SchemaError(f"{where}.patient_count must be a positive integer or null with a reason, got {count!r}")
        if not (isinstance(tier["location"], str) and tier["location"] in ("committed", "data_root")):
            raise SchemaError(f"{where}.location must be 'committed' or 'data_root'")
        for source in ("csv", "fhir"):
            _check_fields(tier["sources"][source], SOURCE_FIELDS, f"{where}.sources.{source}")
            _check_digest(tier["sources"][source]["sha256"], f"{where}.sources.{source}.sha256")
        for variant in DIGEST_VARIANTS:
            _check_digest(tier["digests"][variant], f"{where}.digests.{variant}")
        _check_digest(tier["crosswalk_digest"], f"{where}.crosswalk_digest")
        _check_digest(tier["gold_digest"], f"{where}.gold_digest")
        if tier["defects"] is not None and not (isinstance(tier["defects"], list) and all(isinstance(d, str) for d in tier["defects"])):
            raise SchemaError(f"{where}.defects must be a list of defect ids or null with a reason")
    for name, variant in manifest["variants"].items():
        _check_fields(variant, VARIANT_FIELDS, f"manifest.variants.{name}")
        _check_digest(variant["digest"], f"manifest.variants.{name}.digest")
    for index, measure in enumerate(manifest["measures"]):
        _check_fields(measure, MEASURE_FIELDS, f"manifest.measures[{index}]")
        _check_digest(measure["file_sha256"], f"manifest.measures[{index}].file_sha256")
        _check_relative(measure["library"], f"manifest.measures[{index}].library")
        for oid, expansion in measure["valueset_expansion_identity"].items():
            where = f"manifest.measures[{index}].valueset_expansion_identity.{oid}"
            _check_fields(expansion, EXPANSION_FIELDS, where)
            _check_relative(expansion["file"], f"{where}.file")
            _check_digest(expansion["expansion_sha256"], f"{where}.expansion_sha256")
    _check_one_base(manifest, "manifest")
    check_nulls(manifest, "manifest")


def _check_one_base(value: Any, where: str) -> None:
    """Every path is relative to the repository root: none starts with an example-directory folder."""
    if isinstance(value, dict):
        for key, item in value.items():
            _check_one_base(item, f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_one_base(item, f"{where}[{index}]")
    elif isinstance(value, str) and value.startswith(("expected/", "scenarios/", "fixtures/", "rt_a/", "rt_b/")):
        raise SchemaError(f"{where} is relative to the example directory, not the repository root: {value!r} (prefix it with examples/reference-workflows/)")


def validate_inventory(inventory: Any) -> None:
    """Raise ``SchemaError`` unless ``inventory`` follows format version 1."""
    _check_fields(inventory, INVENTORY_FIELDS, "inventory")
    if inventory["format_version"] != 1:
        raise SchemaError(f"inventory.format_version is {inventory['format_version']!r}; this code reads 1")
    names = [d.get("name") for d in inventory["datasets"]]
    if len(set(names)) != len(names):
        raise SchemaError("inventory.datasets repeats a name")
    for index, dataset in enumerate(inventory["datasets"]):
        where = f"inventory.datasets[{index}]"
        _check_fields(dataset, DATASET_FIELDS, where)
        if dataset["presence"] not in PRESENCES:
            raise SchemaError(f"{where}.presence must be one of {PRESENCES}, got {dataset['presence']!r}")
        _check_relative(dataset["location"], f"{where}.location")
        if dataset["presence"] == "committed" and not dataset["digests"]:
            raise SchemaError(f"{where}: a committed dataset states its digests")
        if dataset["presence"] == "absent" and dataset["digests"] is not None:
            raise SchemaError(f"{where}: an absent dataset has no digests; record null with a reason")
        if dataset["digests"] is not None and dataset["presence"] != "committed":
            raise SchemaError(f"{where}: only a committed dataset states digests")
        for key, value in (dataset["digests"] or {}).items():
            _check_digest(value, f"{where}.digests.{key}")
    _check_one_base(inventory, "inventory")
    check_nulls(inventory, "inventory")


def validate_gold(document: Any) -> None:
    """The gold document of a tier: derivation inputs, facts, every measure it derives with its rule, detections.

    Every key of ``populations`` is a measure (its library name, rule, per-patient flags, counts, unknowns);
    the measurement period and the value sets the derivation read live under ``inputs``.
    """
    _check_fields(document, ("format_version", "derivation", "inputs", "facts", "populations", "defects"), "gold")
    _check_fields(document["inputs"], ("measurement_period", "value_sets"), "gold.inputs")
    if document["format_version"] != 1:
        raise SchemaError(f"gold.format_version is {document['format_version']!r}; this code reads 1")
    for measure in document["populations"]:
        block = document["populations"][measure]
        _check_fields(block, ("library", "rule", "per_patient", "counts", "unknown"), f"gold.populations.{measure}")
        if not block["rule"] or not block["per_patient"]:
            raise SchemaError(f"gold.populations.{measure}: a rule and at least one patient are required")
        unknown = {u["population"] for u in block["unknown"]}
        for population, count in block["counts"].items():
            if count is None and population not in unknown:
                raise SchemaError(f"gold.populations.{measure}.counts.{population} is null but not listed under unknown")
            if count is not None and (type(count) is not int or count < 0):
                raise SchemaError(f"gold.populations.{measure}.counts.{population} must be a non-negative integer or null")
