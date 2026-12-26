"""A FHIR ConceptMap of the mappings one enrichment run applied (AMUX-315, design §5.6)."""

from __future__ import annotations

from typing import Any

from .records import EnrichmentRun
from .service import EnrichmentUnavailable

DEFAULT_URL = "urn:fhir4ds:ConceptMap:terminology-enrichment"

#: FHIR extension carrying whether the ConceptMap's release ``version`` was confirmed
#: against the engine's manifest (AMUX-349): the release label alone cannot prove
#: dataset identity, ``manifest_mismatch`` means the manifest names another release.
RELEASE_VERIFICATION_EXTENSION_URL = (
    "https://fhir4ds.com/fhir/StructureDefinition/terminology-release-verification"
)


def release_verification_extension(verification: str) -> dict[str, Any]:
    """The FHIR extension that states one release verification value."""
    return {
        "url": RELEASE_VERIFICATION_EXTENSION_URL,
        "valueCode": verification,
    }


def build_concept_map(
    run: EnrichmentRun,
    *,
    id_: str = "terminology-enrichment",
    url: str = DEFAULT_URL,
    status: str = "draft",
) -> dict[str, Any]:
    """One group per (source system, target system) pair, ``version`` = the release.

    Built with medterm4ds's exporter, the one authority for system URIs and the
    equivalence enum; without medterm4ds the export is refused, because a ConceptMap
    of an enrichment run is only meaningful next to the engine that produced it.
    """
    try:
        from medterm4ds.core.models import CodeRef, ConceptMapRow
        from medterm4ds.core.normalize import normalize_source
        from medterm4ds.engines.fhir import fhir_uri_to_system
        from medterm4ds.outputs.fhir import concept_map_to_fhir
    except ImportError as exc:
        raise EnrichmentUnavailable("the ConceptMap export needs medterm4ds") from exc

    rows: list[Any] = []
    seen: set[tuple[str, str, str, str]] = set()
    # A source system that medterm4ds knows by URI is named by its vocabulary so the
    # exporter prints the canonical URI; an unknown system keeps the URI it came with.
    extra_uris: dict[str, str] = {}
    for entry, target in _applied_targets(run):
        key = (entry.system, entry.code, str(target.get("source")), str(target.get("code")))
        if key in seen:
            continue
        seen.add(key)
        source = fhir_uri_to_system(entry.system)
        if source is None:
            source = entry.system
            extra_uris.setdefault(normalize_source(entry.system), entry.system)
        rows.append(
            ConceptMapRow(
                source=CodeRef(source=source, code=entry.code),
                target=CodeRef(source=str(target["source"]), code=str(target["code"])),
                target_display=str(target.get("display") or ""),
                source_display=entry.canonical_display,
                relationship=str(target["relationship"]),
                match_type=target.get("match_type"),
            )
        )
    resource = concept_map_to_fhir(
        rows,
        id_=id_,
        url=url,
        name="TerminologyEnrichmentConceptMap",
        title="Terminology enrichment applied by fhir4ds",
        status=status,
        publisher="fhir4ds",
        version=run.terminology_release,
        system_uris=extra_uris,
    )
    # The release ``version`` above is only a label; the verification extension
    # states whether the producer's manifest confirmed it (AMUX-349).
    resource.setdefault("extension", []).append(
        release_verification_extension(run.release_verification)
    )
    return resource


def _applied_targets(run: EnrichmentRun):
    for entry in run.automatic:
        for target in entry.targets:
            if str(target.get("code")) in entry.applied_codes:
                yield entry, target
