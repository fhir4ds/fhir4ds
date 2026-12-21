"""Code-format normalisation before lookup (AMUX-315, Joel's decision of 2026-12-20).

Claims feeds spell codes in their own formats: CCLF writes ICD-10-CM without its decimal
(``E119``). medterm4ds does not join that spelling to the terminology (measured: ``E119``
is ``unresolved``). It does normalise hyphenated NDCs itself, so NDC needs nothing here.
This module derives the *lookup* spelling only: the source coding is never changed, the
original code stays on the record, and the normalised spelling is written into the
provenance of anything the lookup adds.

Every function is total and conservative: a code it does not recognise is returned
unchanged, never guessed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

ICD10CM_SYSTEMS = frozenset({"ICD10CM", "http://hl7.org/fhir/sid/icd-10-cm"})


def normalize_icd10cm(code: str) -> str:
    """Insert the decimal of an undotted ICD-10-CM code: ``E119`` -> ``E11.9``.

    An ICD-10-CM code has three characters, then a decimal, then up to four more. A code
    that already has its decimal, or is too short to need one, is returned unchanged.
    """
    if "." in code or len(code) < 4 or not code[:3].isalnum():
        return code
    return f"{code[:3]}.{code[3:]}"


#: system (SAB or FHIR URI) -> the normaliser of that vocabulary's code formats.
#: NDC is deliberately absent: medterm4ds already normalises every hyphenated NDC
#: format to the 11-digit spelling (measured: ``0002-0821-01`` resolves).
NORMALIZERS: Mapping[str, Callable[[str], str]] = dict.fromkeys(ICD10CM_SYSTEMS, normalize_icd10cm)


def lookup_code(system: str, code: str) -> str:
    """The spelling to send to the engine for ``code`` in ``system`` (unchanged if unknown)."""
    normalizer = NORMALIZERS.get(system)
    return normalizer(code) if normalizer else code


def policy_from_dict(data: Mapping[str, Any]):
    """Build medterm4ds's ``EnrichmentPolicy`` from a JSON object (lazy import).

    ``{"automatic_max_targets": 1, "resolve_mode": "historical", "catalogue": [
    {"source": "NDC", "target": "RXNORM", "mode": "automatic"}]}`` — an omitted key takes
    medterm4ds's default; a missing ``catalogue`` is the default catalogue.
    """
    try:
        from medterm4ds.services.enrichment import CatalogueEntry, EnrichmentPolicy
    except ImportError as exc:  # pragma: no cover - the enricher fails first in practice
        raise RuntimeError(
            "terminology enrichment needs medterm4ds with the enrichment service"
        ) from exc

    fields = {k: v for k, v in data.items() if k in ("automatic_max_targets", "resolve_mode")}
    if "catalogue" in data:
        entries = data["catalogue"]
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise ValueError("policy.catalogue must be a list of objects")
        built = []
        for entry in entries:
            kwargs = dict(entry)
            if "automatic_relationships" in kwargs:
                kwargs["automatic_relationships"] = frozenset(kwargs["automatic_relationships"])
            built.append(CatalogueEntry(**kwargs))
        fields["catalogue"] = tuple(built)
    try:
        return EnrichmentPolicy(**fields)
    except TypeError as exc:
        raise ValueError(f"unknown or invalid policy field: {exc}") from exc
