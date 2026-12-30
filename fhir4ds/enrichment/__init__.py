"""fhir4ds.enrichment — consume the medterm4ds enrichment contract (AMUX-315).

Source codings are preserved; a normalized coding is added only for an ``auto_enriched``
answer, with derivation provenance; everything else becomes a finding. The clinical
answers come from medterm4ds (``medterm4ds.services.enrichment``), imported lazily.
Names resolve lazily so ``import fhir4ds`` stays free of medterm4ds and of this package's
imports.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .apply import apply_enrichment, enrich_resources
    from .compare import compare_runs
    from .concept_map import build_concept_map
    from .contract import EnrichedCoding, EnrichedTarget, EnrichmentContractError, parse_result
    from .findings import to_claims_findings, to_piqi_findings
    from .precision import measure
    from .records import EnrichmentEntry, EnrichmentRun
    from .service import Enricher, EnrichmentUnavailable, MedtermEnricher, open_terminology_engine

__all__ = [
    "EnrichedCoding",
    "EnrichedTarget",
    "EnrichmentContractError",
    "EnrichmentEntry",
    "EnrichmentRun",
    "EnrichmentUnavailable",
    "Enricher",
    "MedtermEnricher",
    "apply_enrichment",
    "build_concept_map",
    "compare_runs",
    "enrich_resources",
    "measure",
    "open_terminology_engine",
    "parse_result",
    "to_claims_findings",
    "to_piqi_findings",
]


def __getattr__(name: str):
    if name in __all__:
        from importlib import import_module

        members = {
            "apply_enrichment": "apply",
            "enrich_resources": "apply",
            "compare_runs": "compare",
            "build_concept_map": "concept_map",
            "EnrichedCoding": "contract",
            "EnrichedTarget": "contract",
            "EnrichmentContractError": "contract",
            "parse_result": "contract",
            "to_claims_findings": "findings",
            "to_piqi_findings": "findings",
            "measure": "precision",
            "EnrichmentEntry": "records",
            "EnrichmentRun": "records",
            "EnrichmentUnavailable": "service",
            "Enricher": "service",
            "MedtermEnricher": "service",
            "open_terminology_engine": "service",
        }
        return getattr(import_module(f".{members[name]}", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
