"""Deterministic resource identities for claims ingestion (AMUX-314).

Invariant I5: ids depend ONLY on the identity tuple
``(mapping_id, source_system, kind, business_key, version_discriminator)``
— never on run time, file order, or content beyond the tuple. A re-delivered
claim whose content changed under the same tuple updates the resource in
place (loader delete-before-insert); provenance records every contributing
delivery.
"""

from __future__ import annotations

import hashlib
from typing import Any

_KIND_PREFIXES = {
    "patient": "pat",
    "coverage": "cov",
    "organization": "org",
    "practitioner": "prc",
    "explanationofbenefit": "eob",
}

_KIND_ALIASES = {
    "ExplanationOfBenefit": "explanationofbenefit",
    "Patient": "patient",
    "Coverage": "coverage",
    "Organization": "organization",
    "Practitioner": "practitioner",
}


def resource_id(
    mapping_id: str,
    source_system: str,
    kind: str,
    business_key: str,
    version_discriminator: str = "",
    *,
    namespace: str = "",
) -> str:
    """Stable digest identity for one generated resource."""
    normalized_kind = _KIND_ALIASES.get(kind, kind.lower())
    prefix = _KIND_PREFIXES.get(normalized_kind, normalized_kind[:3])
    payload = "\x1f".join(
        (
            mapping_id or "",
            source_system or "",
            normalized_kind,
            str(business_key or ""),
            str(version_discriminator or ""),
        )
    ).encode("utf-8")
    if namespace:
        payload += b"\x1f" + namespace.encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:16]
    return f"{prefix}-{digest}"


def identity_tuple(
    mapping_id: str,
    source_system: str,
    kind: str,
    business_key: Any,
    version_discriminator: Any = "",
    *,
    namespace: str = "",
) -> tuple[str, ...]:
    """The exact tuple ids are derived from (for provenance and tests)."""
    parts = (
        mapping_id,
        source_system,
        kind,
        str(business_key or ""),
        str(version_discriminator or ""),
    )
    return parts + ((namespace,) if namespace else ())


__all__ = ["identity_tuple", "resource_id"]
