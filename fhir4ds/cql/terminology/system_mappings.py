"""Shared UMLS source-mnemonic -> FHIR canonical URL map.

Canonical home for the mnemonic translation table used to expand
medterm4ds ``code.source`` values (``SNOMEDCT_US``, ``RXNORM``, ``LNC``,
...) into their FHIR canonical URLs (``http://snomed.info/sct``, ...).

Historically this map lived privately inside
:mod:`fhir4ds.cql.terminology.in_process_adapter` (``_SOURCE_MNEMONIC_TO_URL``).
Phase 4's notes-pipeline also needs it, so it was promoted here as the
shared public location to avoid private-import coupling between the two
modules. The table itself is UMLS/medterm4ds-specific terminology
knowledge (which is why it isn't part of the generic
:class:`SystemResolver`).
"""

from __future__ import annotations

import logging

from ..duckdb.udf.system_resolver import SystemResolver

_logger = logging.getLogger(__name__)

#: medterm4ds source-mnemonic -> FHIR canonical URL.
#:
#: ``SystemResolver.normalize()`` is a no-op for these mnemonic strings,
#: so without translation here the resulting CodeRef.system would silently
#: fail to join against valueset_codes rows that use
#: ``http://snomed.info/sct``.
SOURCE_MNEMONIC_TO_URL: dict[str, str] = {
    "SNOMEDCT_US": "http://snomed.info/sct",
    "SNOMEDCT": "http://snomed.info/sct",
    "RXNORM": "http://www.nlm.nih.gov/research/umls/rxnorm",
    "LNC": "http://loinc.org",
    "LOINC": "http://loinc.org",
    "ICD10CM": "http://hl7.org/fhir/sid/icd-10-cm",
    "ICD10PCS": "http://hl7.org/fhir/sid/icd-10-pcs",
    "ICD10": "http://hl7.org/fhir/sid/icd-10",
    "ICD9CM": "http://hl7.org/fhir/sid/icd-9-cm",
    "ICD9": "http://hl7.org/fhir/sid/icd-9-cm",
    "CPT": "http://www.ama-assn.org/go/cpt",
    "CVX": "http://hl7.org/fhir/sid/cvx",
    "ATC": "http://www.whocc.no/atc",
    "HCPCS": "https://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets",
    "NDC": "http://hl7.org/fhir/sid/ndc",
    "MEASURE": "http://hl7.org/fhir/measure",
}

#: Coarse category hint -> medterm4ds source mnemonics. Intentionally
#: permissive: unknown categories fall through to ``None`` ("all sources").
CATEGORY_TO_SOURCES: dict[str, tuple[str, ...]] = {
    "condition": ("SNOMEDCT_US",),
    "medication": ("RXNORM",),
    "lab": ("LNC",),
    "loinc": ("LNC",),
    "snomed": ("SNOMEDCT_US",),
    "rxnorm": ("RXNORM",),
    "icd10": ("ICD10CM",),
    "icd10cm": ("ICD10CM",),
}


#: Source mnemonics are ALL-CAPS with no scheme.
_MNEMONIC_MIN_LEN = 3


def normalize_system_url(system: str | None) -> str | None:
    """Normalize a code system to its FHIR canonical URL — ONE rule for both adapters.

    Two passes: a UMLS source mnemonic (``SNOMEDCT_US``, ``RXNORM``, ``LNC``,
    ...) expands through :data:`SOURCE_MNEMONIC_TO_URL`; the result then flows
    through ``SystemResolver.normalize`` so OID and SNOMED module URL variants
    reduce to canonical form. An unknown mnemonic passes through unchanged
    with a DEBUG log line. ``None`` answers ``None``.

    ``HTTPTerminologyEndpoint`` and ``InProcessTerminologyEndpoint`` both call
    this (v0.0.33 QA-D12-006): a server answering with a mnemonic system used
    to read as an un-normalized ``CodeRef.system`` over HTTP and as its URL
    in-process, and the two could not join the same ``valueset_codes`` rows.
    """
    if system is None:
        return None
    mapped = SOURCE_MNEMONIC_TO_URL.get(system)
    if mapped is None:
        if (
            system.isupper()
            and "/" not in system
            and ":" not in system
            and len(system) >= _MNEMONIC_MIN_LEN
        ):
            _logger.debug(
                "Unknown medterm4ds source mnemonic %r — passing through "
                "unchanged; add to SOURCE_MNEMONIC_TO_URL if a FHIR "
                "canonical URL exists.",
                system,
            )
        mapped = system
    return SystemResolver.normalize(mapped)


def category_to_source_mnemonics(category: str) -> tuple[str, ...] | None:
    """Map a coarse category hint to medterm4ds source mnemonics.

    Returns ``None`` for unknown/empty categories — medterm4ds interprets
    that as "search all sources".
    """
    if not category:
        return None
    return CATEGORY_TO_SOURCES.get(category.lower())


def category_to_system_param(category: str) -> str | None:
    """Map a coarse category hint to a FHIR ``system`` parameter value.

    medterm4ds 0.0.2 HTTP ``$search`` reads ``system`` (canonical URL),
    not the old ``category`` hint. Returns a comma-joined canonical URL
    list, or ``None`` when the category is unknown/empty (all-systems is
    the medterm semantic in that case — omit the param entirely).
    """
    mnemonics = category_to_source_mnemonics(category)
    if not mnemonics:
        return None
    urls = [SOURCE_MNEMONIC_TO_URL[m] for m in mnemonics if m in SOURCE_MNEMONIC_TO_URL]
    return ",".join(urls) if urls else None


#: Canonical URLs of STANDARD terminology systems (FHIR4-24).
#:
#: A CodeableConcept coded in one of these systems is terminologically
#: asserted and is NOT a candidate for auto-coding. Derived from the
#: existing system knowledge — keep in sync with:
#:   * every value of :data:`SOURCE_MNEMONIC_TO_URL` above
#:     (SNOMED, RxNorm, LOINC, ICD-9/10/10-CM/9-CM, CPT, CVX, ATC,
#:     HCPCS, NDC, MEASURE);
#:   * every canonical URL in
#:     ``fhir4ds/cql/duckdb/udf/system_resolver.py::SystemResolver._OID_TO_URL``
#:     (adds the HL7 terminology systems: administrative-gender,
#:     v3-ActCode, observation-category, condition-clinical,
#:     condition-ver-status);
#:   * UCUM (``http://unitsofmeasure.org``), the FHIR units system.
#:
#: Unknown systems default to NON-standard (see
#: :func:`is_standard_code_system`). ICD counts as standard
#: conservatively: cross-standard translation (e.g. ICD→SNOMED) is
#: explicitly out of scope for the AutoCoder.
STANDARD_CODE_SYSTEM_URLS: frozenset[str] = frozenset({
    # SOURCE_MNEMONIC_TO_URL values
    "http://snomed.info/sct",
    "http://www.nlm.nih.gov/research/umls/rxnorm",
    "http://loinc.org",
    "http://hl7.org/fhir/sid/icd-10-cm",
    "http://hl7.org/fhir/sid/icd-10-pcs",
    "http://hl7.org/fhir/sid/icd-10",
    "http://hl7.org/fhir/sid/icd-9-cm",
    "http://www.ama-assn.org/go/cpt",
    "http://hl7.org/fhir/sid/cvx",
    "http://www.whocc.no/atc",
    "https://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets",
    "http://hl7.org/fhir/sid/ndc",
    "http://hl7.org/fhir/measure",
    # SystemResolver canonical URLs (beyond the mnemonic overlap)
    "http://terminology.hl7.org/CodeSystem/HCPCS",
    "http://hl7.org/fhir/administrative-gender",
    "http://terminology.hl7.org/CodeSystem/v3-ActCode",
    "http://terminology.hl7.org/CodeSystem/observation-category",
    "http://terminology.hl7.org/CodeSystem/condition-clinical",
    "http://terminology.hl7.org/CodeSystem/condition-ver-status",
    # UCUM
    "http://unitsofmeasure.org",
})


def is_standard_code_system(system: object) -> bool:
    """True iff ``system`` identifies a STANDARD terminology system.

    Membership is judged after :meth:`SystemResolver.normalize` (lazy,
    stdlib-only module) so OID spellings (``urn:oid:2.16.840.1.113883.6.96``)
    and SNOMED module/version URLs
    (``http://snomed.info/sct/731000124108``) count as their standard
    base system. Unknown, empty, or non-string systems default to
    NON-standard.
    """
    if not isinstance(system, str) or not system:
        return False
    if system in STANDARD_CODE_SYSTEM_URLS:
        return True
    try:
        from ..duckdb.udf.system_resolver import SystemResolver  # noqa: PLC0415 — lazy, stdlib-only
    except Exception:  # pragma: no cover - defensive: resolver module missing
        return False
    normalized = SystemResolver.normalize(system)
    return isinstance(normalized, str) and normalized in STANDARD_CODE_SYSTEM_URLS
