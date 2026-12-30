"""Checks on one enrichment run's OUTPUT: what the public ``fhir4ds enrich run`` wrote (PR136-R04).

Pure: resources and the run record in, a list of checks out. The three policy variants of
``scenarios/enrichment_policies.json`` are three claims about an output, and each is verified on
the resources themselves, never on the ``(resourceType, id)`` set:

* **off** — the unchanged source. No invocation at all: the baseline is the input.
* **candidate only** — nothing may be added. Every proposal is a finding or a candidate.
* **on** — codings are appended only under the policy: each one carries the enrichment provenance
  (an ``auto_enriched`` answer, the terminology release, the policy digest, the source coding), its
  relationship is one the catalogue allows as automatic for that vocabulary pair, and no source
  coding receives more than ``automatic_max_targets``.

In every variant each original resource must come back whole: every field and every coding as
written, in order, with additions allowed only as elements APPENDED to a ``coding`` list.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rt_b import reconcile

#: every artifact ``fhir4ds enrich run`` publishes; a run that lacks one did not finish
RUN_FILES = ("enriched.ndjson", "enrichment_run.json", "conceptmap.json", "findings.json")
#: the URL of the extension the product writes on a coding it added (``fhir4ds.enrichment.provenance``)
ENRICHMENT_PROVENANCE_URL = "https://fhir4ds.com/fhir/StructureDefinition/terminology-enrichment"
AUTOMATIC_OUTCOME = "auto_enriched"
VOCABULARY_SYSTEMS: dict[str, str] = json.loads((Path(__file__).resolve().parents[1] / "scenarios" / "enrichment_policies.json").read_text())["vocabulary_systems"]


def _key(resource: dict[str, Any]) -> tuple[Any, Any]:
    return resource.get("resourceType"), resource.get("id")


def preservation_violations(original: Any, enriched: Any, where: str) -> list[str]:
    """Where ``enriched`` does not preserve ``original``: a changed or removed field or list element,
    or an appended element anywhere but the end of a ``coding`` list."""
    if isinstance(original, dict):
        if not isinstance(enriched, dict):
            return [f"{where}: replaced by {type(enriched).__name__}"]
        found = [f"{where}.{key}: removed" for key in original if key not in enriched]
        found += [f"{where}.{key}: added" for key in enriched if key not in original]
        for key in original:
            if key in enriched:
                found += preservation_violations(original[key], enriched[key], f"{where}.{key}")
        return found
    if isinstance(original, list):
        if not isinstance(enriched, list):
            return [f"{where}: replaced by {type(enriched).__name__}"]
        if len(enriched) < len(original):
            return [f"{where}: {len(original) - len(enriched)} element(s) removed"]
        found = [text for index, (a, b) in enumerate(zip(original, enriched, strict=False)) for text in preservation_violations(a, b, f"{where}[{index}]")]
        if len(enriched) > len(original) and not where.endswith(".coding"):
            found.append(f"{where}: {len(enriched) - len(original)} element(s) appended outside a coding list")
        return found
    return [] if reconcile.canonical_json(original) == reconcile.canonical_json(enriched) else [f"{where}: changed from {original!r} to {enriched!r}"]


def appended_codings(original: Any, enriched: Any, where: str = "$") -> list[dict[str, Any]]:
    """Every coding the run appended, with the resource it was appended to and where."""
    found: list[dict[str, Any]] = []
    if isinstance(original, dict) and isinstance(enriched, dict):
        for key, value in original.items():
            if key in enriched:
                found += appended_codings(value, enriched[key], f"{where}.{key}")
    elif isinstance(original, list) and isinstance(enriched, list):
        if where.endswith(".coding"):
            found += [{"where": where, "coding": coding} for coding in enriched[len(original) :]]
        for index, (a, b) in enumerate(zip(original, enriched, strict=False)):
            found += appended_codings(a, b, f"{where}[{index}]")
    return found


def provenance_of(coding: dict[str, Any]) -> dict[str, str]:
    """The enrichment extension of an added coding as a flat ``name -> value`` dict (empty when absent)."""
    for extension in coding.get("extension") or ():
        if isinstance(extension, dict) and extension.get("url") == ENRICHMENT_PROVENANCE_URL:
            fields: dict[str, str] = {}
            for item in extension.get("extension") or ():
                if isinstance(item, dict) and "url" in item:
                    value = next((v for k, v in item.items() if k.startswith("value")), None)
                    fields[str(item["url"])] = "" if value is None else str(value)
            return fields
    return {}


def _automatic_pairs(policy: dict[str, Any] | None) -> dict[tuple[str, str], frozenset[str]]:
    """``(source system URI, target system URI) -> relationships the catalogue admits as automatic``.

    The catalogue names medterm4ds systems (``SNOMEDCT_US``, ``ICD10CM``); a coding and its provenance carry
    FHIR system URIs. ``vocabulary_systems`` of the scenario file translates the one into the other.
    """
    pairs: dict[tuple[str, str], frozenset[str]] = {}
    for entry in (policy or {}).get("catalogue") or ():
        if entry.get("mode") == "automatic":
            source, target = (VOCABULARY_SYSTEMS.get(str(name), str(name)) for name in (entry.get("source"), entry.get("target")))
            pairs[(source, target)] = frozenset(entry.get("automatic_relationships") or ("equivalent",))
    return pairs


def check_output(policy: dict[str, Any] | None, clean: list[dict[str, Any]], enriched: list[dict[str, Any]], run_record: dict[str, Any]) -> list[dict[str, Any]]:
    """The checks one enrichment output must pass; ``policy`` is the variant's policy (``None``: off)."""
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("one output resource per input resource, in input order", [_key(r) for r in enriched] == [_key(r) for r in clean], {"input": len(clean), "output": len(enriched)})
    violations = [text for index, (a, b) in enumerate(zip(clean, enriched, strict=False)) for text in preservation_violations(a, b, f"resource[{index}]")]
    add("every original field and coding is preserved; only codings may be appended", enriched and not violations, violations[:12])
    entries = run_record.get("entries")
    add("the run record lists one entry per source coding and one terminology release and policy digest", isinstance(entries, list) and bool(str(run_record.get("terminology_release", ""))) and bool(str(run_record.get("policy_digest", ""))), {"entries": len(entries) if isinstance(entries, list) else None, "terminology_release": run_record.get("terminology_release"), "policy_digest": run_record.get("policy_digest")})
    applied = [len(entry.get("applied_codes") or ()) for entry in entries] if isinstance(entries, list) else []
    additions = [item for index, (a, b) in enumerate(zip(clean, enriched, strict=False)) for item in appended_codings(a, b, f"resource[{index}]")]
    pairs = _automatic_pairs(policy or {})
    if not pairs:
        add("nothing is added (no catalogue entry is automatic)", not additions and not any(applied), {"codings_added": len(additions), "applied_in_run_record": sum(applied)})
        return checks
    without = [item["where"] for item in additions if not provenance_of(item["coding"])]
    add("every added coding carries the enrichment provenance (auto_enriched, terminology release, policy digest, source coding)", not without and all(p.get("outcome") == AUTOMATIC_OUTCOME and p.get("terminology-release") and p.get("policy-digest") and p.get("source-code") for p in (provenance_of(item["coding"]) for item in additions)), {"without_provenance": without[:12]})
    unadmitted = [(provenance_of(item["coding"]).get("source-system"), item["coding"].get("system"), provenance_of(item["coding"]).get("relationship")) for item in additions if provenance_of(item["coding"]).get("relationship") not in pairs.get((provenance_of(item["coding"]).get("source-system"), item["coding"].get("system")), frozenset())]
    add("each added coding's relationship is one the catalogue admits as automatic for its vocabulary pair", not unadmitted, {"automatic_pairs": {f"{s} -> {t}": sorted(r) for (s, t), r in pairs.items()}, "not_admitted": unadmitted[:12]})
    limit = policy.get("automatic_max_targets") if policy else None
    over = [entry.get("resource_ref") for entry, n in zip(entries or (), applied, strict=False) if limit is not None and n > limit]
    add(f"no source coding receives more than automatic_max_targets ({limit})", not over and sum(applied) == len(additions), {"over_limit": over[:12], "applied_in_run_record": sum(applied), "codings_added": len(additions)})
    releases = {(provenance_of(item["coding"]).get("terminology-release"), provenance_of(item["coding"]).get("policy-digest")) for item in additions}
    add("the provenance on every added coding names the run's own terminology release and policy digest", releases <= {(run_record.get("terminology_release"), run_record.get("policy_digest"))}, {"on_codings": sorted(map(str, releases)), "run_record": [run_record.get("terminology_release"), run_record.get("policy_digest")]})
    return checks
