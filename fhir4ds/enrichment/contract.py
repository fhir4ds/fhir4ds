"""Consumer-side boundary of the medterm4ds enrichment contract (AMUX-315, design §5.1).

medterm4ds owns the contract and produces its answers; this module only decides what
fhir4ds accepts as a well-formed answer. Everything crossing into fhir4ds goes through
:func:`parse_result`, which refuses an unknown contract version and any value outside
the closed outcome, relationship and equivalence vocabularies rather than guessing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: The contract version this consumer was built against. Bump together with the
#: medterm4ds release that changes the wire shape.
SUPPORTED_CONTRACT_VERSION = "1.0.0"

#: Mirror of ``medterm4ds.core.enrichment_contract.ENRICHMENT_OUTCOMES`` so the pure
#: modules work without medterm4ds; a test asserts the two sets agree.
OUTCOMES = frozenset(
    {
        "auto_enriched",
        "candidate",
        "validated",
        "unresolved",
        "ambiguous",
        "invalid_code",
        "inactive",
    }
)

#: The only outcome that may become a coding (parent design, invariant 2).
AUTOMATIC_OUTCOME = "auto_enriched"

#: The engine's relationship vocabulary (``medterm4ds.core.models.conceptmap_relationship``)
#: and the FHIR R4 ConceptMapEquivalence each one means (``engines.fhir.equivalence``).
RELATIONSHIP_EQUIVALENCE: Mapping[str, frozenset[str]] = {
    "equivalent": frozenset({"equivalent"}),
    "source-is-narrower-than-target": frozenset({"wider"}),
    "source-is-broader-than-target": frozenset({"narrower"}),
    "related-to": frozenset({"relatedto"}),
    "not-translated": frozenset({"unmatched"}),
    "unmatched": frozenset({"unmatched"}),
}
RELATIONSHIPS = frozenset(RELATIONSHIP_EQUIVALENCE)

#: FHIR R4 ConceptMapEquivalence, the closed value set.
FHIR_EQUIVALENCES = frozenset(
    {
        "relatedto",
        "equivalent",
        "equal",
        "wider",
        "subsumes",
        "narrower",
        "specializes",
        "inexact",
        "unmatched",
        "disjoint",
    }
)

#: Mirror of ``medterm4ds.core.enrichment_contract.RELEASE_VERIFICATION_VALUES`` —
#: whether the answer's release stamp was confirmed against the engine's manifest:
#: ``manifest_verified`` (manifest release equals the stamp), ``manifest_mismatch``
#: (the manifest names a different release), ``unverified`` (no manifest identity
#: available, e.g. a slim database). A test asserts the two sets agree. An answer
#: from an older producer without the field is read as ``unverified`` — absence of
#: proof is never proof.
RELEASE_VERIFICATION_VALUES = frozenset({"manifest_verified", "manifest_mismatch", "unverified"})
UNVERIFIED_RELEASE = "unverified"

_FINDING_VERSION_MISMATCH = "declared_version_differs"
_FINDING_CODE_REPLACED = "code_replaced"
_REQUIRED_KEYS = frozenset(
    {
        "input",
        "outcome",
        "lookup",
        "canonical_display",
        "targets",
        "terminology_release",
        "contract_version",
        "findings",
        "policy_digest",
    }
)
_TARGET_KEYS = ("source", "code", "relationship", "fhir_equivalence")


class EnrichmentContractError(ValueError):
    """A payload is not a well-formed enrichment result this consumer understands."""


@dataclass(frozen=True)
class EnrichedTarget:
    """One proposed normalized coding, with the evidence medterm4ds attached."""

    source: str
    code: str
    display: str | None
    system_uri: str | None
    relationship: str
    fhir_equivalence: str
    match_type: str | None
    provenance: Mapping[str, Any] | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "code": self.code,
            "display": self.display,
            "system_uri": self.system_uri,
            "relationship": self.relationship,
            "fhir_equivalence": self.fhir_equivalence,
            "match_type": self.match_type,
            "provenance": dict(self.provenance) if self.provenance else None,
        }


@dataclass(frozen=True)
class EnrichedCoding:
    """The contract answer for one source coding."""

    system: str
    code: str
    declared_version: str | None
    outcome: str
    canonical_display: str | None
    targets: tuple[EnrichedTarget, ...]
    terminology_release: str
    contract_version: str
    findings: tuple[str, ...]
    policy_digest: str
    release_verification: str = UNVERIFIED_RELEASE

    @property
    def key(self) -> tuple[str, str, str | None]:
        """Identity under which results are matched to collected codings."""
        return (self.system, self.code, self.declared_version)

    @property
    def version_mismatch(self) -> bool:
        return _FINDING_VERSION_MISMATCH in self.findings

    @property
    def replaced(self) -> bool:
        return _FINDING_CODE_REPLACED in self.findings

    def to_dict(self) -> dict[str, Any]:
        return {
            "input": {
                "system": self.system,
                "code": self.code,
                "declared_source_version": self.declared_version,
            },
            "outcome": self.outcome,
            "lookup": None,
            "canonical_display": self.canonical_display,
            "targets": [t.to_dict() for t in self.targets],
            "terminology_release": self.terminology_release,
            "contract_version": self.contract_version,
            "findings": list(self.findings),
            "policy_digest": self.policy_digest,
            "release_verification": self.release_verification,
        }


def parse_result(data: Mapping[str, Any]) -> EnrichedCoding:
    """Validate one ``EnrichmentResult.to_dict()`` payload and return it typed.

    This is the only way an answer enters fhir4ds, so it is also what validates
    typed answers handed to :func:`fhir4ds.enrichment.apply.apply_enrichment`.
    """
    if not isinstance(data, Mapping):
        raise EnrichmentContractError(f"result must be an object, got {type(data).__name__}")
    missing = sorted(_REQUIRED_KEYS - set(data))
    if missing:
        raise EnrichmentContractError(f"result lacks the required keys {missing}")
    wire_input = data["input"]
    if not isinstance(wire_input, Mapping) or not isinstance(wire_input.get("system"), str):
        raise EnrichmentContractError("result.input.system must be a string")
    if not wire_input["system"]:
        raise EnrichmentContractError("result.input.system must be a non-empty string")
    code = wire_input.get("code")
    if not isinstance(code, str) or not code:
        raise EnrichmentContractError("result.input.code must be a non-empty string")
    if data["contract_version"] != SUPPORTED_CONTRACT_VERSION:
        raise EnrichmentContractError(
            f"result carries contract version {data['contract_version']!r}; this fhir4ds "
            f"understands {SUPPORTED_CONTRACT_VERSION!r} only"
        )
    outcome = data["outcome"]
    if outcome not in OUTCOMES:
        raise EnrichmentContractError(f"unknown outcome {outcome!r}")
    release = data["terminology_release"]
    if not isinstance(release, str) or not release:
        raise EnrichmentContractError("result.terminology_release must be a non-empty string")
    targets_raw = data["targets"]
    if not isinstance(targets_raw, list):
        raise EnrichmentContractError("result.targets must be a list")
    targets = tuple(_parse_target(t) for t in targets_raw)
    if outcome == AUTOMATIC_OUTCOME and not targets:
        raise EnrichmentContractError("an auto_enriched result must carry at least one target")
    findings_raw = data["findings"]
    if not isinstance(findings_raw, list) or not all(isinstance(f, str) for f in findings_raw):
        raise EnrichmentContractError("result.findings must be a list of strings")
    version = wire_input.get("declared_source_version")
    if version is not None and (not isinstance(version, str) or not version):
        raise EnrichmentContractError(
            "result.input.declared_source_version must be a non-empty string or null"
        )
    display = data["canonical_display"]
    if display is not None and not isinstance(display, str):
        raise EnrichmentContractError("result.canonical_display must be a string or null")
    digest = data["policy_digest"]
    if not isinstance(digest, str) or not digest:
        raise EnrichmentContractError("result.policy_digest must be a non-empty string")
    verification = data.get("release_verification", UNVERIFIED_RELEASE)
    if verification not in RELEASE_VERIFICATION_VALUES:
        raise EnrichmentContractError(
            f"unknown release_verification {verification!r}; expected one of "
            f"{sorted(RELEASE_VERIFICATION_VALUES)}"
        )
    return EnrichedCoding(
        system=wire_input["system"],
        code=code,
        declared_version=version,
        outcome=outcome,
        canonical_display=display,
        targets=targets,
        terminology_release=release,
        contract_version=data["contract_version"],
        findings=tuple(findings_raw),
        policy_digest=digest,
        release_verification=verification,
    )


def _parse_target(data: Any) -> EnrichedTarget:
    if not isinstance(data, Mapping):
        raise EnrichmentContractError("each target must be an object")
    missing = [k for k in _TARGET_KEYS if not isinstance(data.get(k), str)]
    if missing:
        raise EnrichmentContractError(f"target lacks string fields {missing}")
    for key in ("source", "code"):
        if not data[key]:
            raise EnrichmentContractError(f"target.{key} must be a non-empty string")
    relationship = data["relationship"]
    equivalence = data["fhir_equivalence"]
    if relationship not in RELATIONSHIPS:
        raise EnrichmentContractError(
            f"unknown target relationship {relationship!r}; expected one of {sorted(RELATIONSHIPS)}"
        )
    if equivalence not in FHIR_EQUIVALENCES:
        raise EnrichmentContractError(
            f"unknown target fhir_equivalence {equivalence!r}; expected a FHIR R4 "
            "ConceptMapEquivalence"
        )
    if equivalence not in RELATIONSHIP_EQUIVALENCE[relationship]:
        raise EnrichmentContractError(
            f"target fhir_equivalence {equivalence!r} contradicts relationship "
            f"{relationship!r} (means {sorted(RELATIONSHIP_EQUIVALENCE[relationship])})"
        )
    for key in ("display", "system_uri", "match_type"):
        value = data.get(key)
        if value is not None and not isinstance(value, str):
            raise EnrichmentContractError(f"target.{key} must be a string or null")
    provenance = data.get("provenance")
    if provenance is not None and not isinstance(provenance, Mapping):
        raise EnrichmentContractError("target.provenance must be an object or null")
    return EnrichedTarget(
        source=data["source"],
        code=data["code"],
        display=data.get("display"),
        system_uri=data.get("system_uri"),
        relationship=relationship,
        fhir_equivalence=equivalence,
        match_type=data.get("match_type"),
        provenance=provenance,
    )


def parse_results(payloads) -> list[EnrichedCoding]:
    """Validate a batch; one malformed result fails the batch (never a partial apply)."""
    return [parse_result(p if isinstance(p, Mapping) else p.to_dict()) for p in payloads]
