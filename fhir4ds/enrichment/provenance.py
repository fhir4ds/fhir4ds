"""Provenance written onto a coding that enrichment added (AMUX-315, design §5.4).

Two extensions, following the autocoding convention so existing consumers treat the
coding as derived:

- the standard autocoding extension (``fhir4ds.cql.loader.autocoding_extension``), with
  the terminology release as engine and index version, so ``is_autocoded`` is true;
- a terminology-enrichment extension carrying what that convention cannot: outcome,
  mapping relationship, policy digest, the source coding and the provenance steps.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from fhir4ds.cql.loader.autocoding_extension import build_autocoding_extension

ENRICHMENT_EXTENSION_URL = "https://fhir4ds.com/fhir/StructureDefinition/terminology-enrichment"
ENGINE = "medterm4ds"
SEARCH_MODE = "code"

#: match grade of the autocoding convention for each mapping relationship. Only
#: ``equivalent`` is ever applied in v0; the rest exist so a future widening cannot
#: silently reuse ``exact``.
_MATCH_GRADE = {
    "equivalent": "exact",
    "source-is-narrower-than-target": "broader",
    "source-is-broader-than-target": "broader",
    "related-to": "possible",
}


def build_enrichment_extension(
    *,
    outcome: str,
    contract_version: str,
    terminology_release: str,
    policy_digest: str,
    relationship: str,
    fhir_equivalence: str,
    match_type: str | None,
    source_system: str,
    source_code: str,
    source_version: str | None,
    provenance: Mapping[str, Any] | None,
    lookup_code: str | None = None,
) -> dict:
    """The enrichment extension of one appended coding."""
    return {
        "url": ENRICHMENT_EXTENSION_URL,
        "extension": [
            {"url": "outcome", "valueCode": outcome},
            {"url": "contract-version", "valueString": contract_version},
            {"url": "terminology-release", "valueString": terminology_release},
            {"url": "policy-digest", "valueString": policy_digest},
            {"url": "relationship", "valueCode": relationship},
            {"url": "fhir-equivalence", "valueCode": fhir_equivalence},
            {"url": "match-type", "valueString": match_type or "unknown"},
            {"url": "source-system", "valueUri": source_system},
            {"url": "source-code", "valueCode": source_code},
            {
                "url": "provenance",
                "valueString": json.dumps(
                    dict(provenance) if provenance else None, sort_keys=True, separators=(",", ":")
                ),
            },
        ]
        + ([{"url": "source-version", "valueString": source_version}] if source_version else [])
        + ([{"url": "lookup-code", "valueCode": lookup_code}] if lookup_code else []),
    }


def build_enriched_coding(
    *,
    target_system: str,
    target_code: str,
    target_display: str | None,
    relationship: str,
    fhir_equivalence: str,
    match_type: str | None,
    provenance: Mapping[str, Any] | None,
    outcome: str,
    contract_version: str,
    terminology_release: str,
    policy_digest: str,
    source_system: str,
    source_code: str,
    source_version: str | None,
    lookup_code: str | None = None,
) -> dict:
    """A Coding in the autocoding convention, plus its enrichment provenance."""
    if relationship not in _MATCH_GRADE:
        raise ValueError(f"no autocoding match grade for relationship {relationship!r}")
    autocoding = build_autocoding_extension(
        engine=ENGINE,
        engine_version=terminology_release,
        search_mode=SEARCH_MODE,
        score=1.0,
        match_grade=_MATCH_GRADE[relationship],
        index_version=terminology_release,
        query_source="code",
        query_system=source_system,
    )
    enrichment = build_enrichment_extension(
        outcome=outcome,
        contract_version=contract_version,
        terminology_release=terminology_release,
        policy_digest=policy_digest,
        relationship=relationship,
        fhir_equivalence=fhir_equivalence,
        match_type=match_type,
        source_system=source_system,
        source_code=source_code,
        source_version=source_version,
        provenance=provenance,
        lookup_code=lookup_code,
    )
    coding: dict[str, Any] = {
        "system": target_system,
        "code": target_code,
        "userSelected": False,
        "extension": [autocoding, enrichment],
    }
    if target_display is not None:
        coding["display"] = target_display
    return coding


def _enrichment_extension(coding: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for extension in coding.get("extension") or ():
        if isinstance(extension, Mapping) and extension.get("url") == ENRICHMENT_EXTENSION_URL:
            return extension
    return None


def _field(extension: Mapping[str, Any], name: str) -> str | None:
    for item in extension.get("extension") or ():
        if isinstance(item, Mapping) and item.get("url") == name:
            for key, value in item.items():
                if key.startswith("value"):
                    return value if isinstance(value, str) else str(value)
    return None


def has_enrichment(coding: Mapping[str, Any]) -> bool:
    """Whether a coding was added by enrichment (it is derived, not source)."""
    return _enrichment_extension(coding) is not None


def enrichment_identity(coding: Mapping[str, Any]) -> tuple[str, str, str, str] | None:
    """``(system, code, terminology release, policy digest)`` of an enriched coding."""
    extension = _enrichment_extension(coding)
    if extension is None:
        return None
    release = _field(extension, "terminology-release")
    digest = _field(extension, "policy-digest")
    system, code = coding.get("system"), coding.get("code")
    if not (isinstance(system, str) and isinstance(code, str) and release and digest):
        return None
    return system, code, release, digest
