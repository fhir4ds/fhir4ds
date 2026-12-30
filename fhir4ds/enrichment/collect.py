"""Where codings live in a resource, and how to collect them (AMUX-315, design §5.2).

Locations are data: a path per resource type in which ``[]`` iterates an array. The
default catalogue covers the claims conversion outputs and common clinical inputs;
callers pass their own.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from .provenance import has_enrichment

#: Bounded v0 catalogue: resource type -> CodeableConcept locations. The claims
#: conversion writes CARIN BB ExplanationOfBenefit resources (``claims/convert.py``).
CODING_PATHS: dict[str, tuple[str, ...]] = {
    "ExplanationOfBenefit": (
        "item[].productOrService",
        "diagnosis[].diagnosisCodeableConcept",
        "procedure[].procedureCodeableConcept",
    ),
    "Condition": ("code",),
    "MedicationRequest": ("medicationCodeableConcept",),
    "Medication": ("code",),
    "Observation": ("code",),
    "Procedure": ("code",),
    "Encounter": ("type[]",),
    "AllergyIntolerance": ("code",),
    "Immunization": ("vaccineCode",),
}


@dataclass(frozen=True)
class CodingRef:
    """One source coding at one location of one resource."""

    resource_index: int
    resource_type: str
    resource_id: str | None
    path: str  # e.g. item[2].productOrService.coding[0]
    coding_index: int
    system: str
    code: str
    version: str | None
    patient_id: str | None = None
    display: str | None = None

    @property
    def resource_ref(self) -> str:
        return (
            f"{self.resource_type}/{self.resource_id}" if self.resource_id else self.resource_type
        )

    @property
    def key(self) -> tuple[str, str, str | None]:
        return (self.system, self.code, self.version)

    @property
    def concept_path(self) -> str:
        """The containing CodeableConcept's location (this path minus the ``.coding[i]``).

        The enrichment idempotency scope is the CONCEPT: two source codings in one
        concept (repeated occurrences, or distinct sources sharing a target) append a
        target once. Keying anything by :attr:`path` keys it per source coding.
        """
        return self.path.rsplit(".coding[", 1)[0]


def _iter_concepts(node: Any, path: str, prefix: str) -> Iterator[tuple[Any, str]]:
    """Yield ``(CodeableConcept, location)`` for every match of ``path`` under ``node``."""
    name, _, rest = path.partition(".")
    iterate = name.endswith("[]")
    name = name[:-2] if iterate else name
    child = node.get(name) if isinstance(node, dict) else None
    if child is None:
        return
    if not rest:
        if iterate and isinstance(child, list):
            for i, item in enumerate(child):
                yield item, f"{prefix}{name}[{i}]"
        else:
            yield child, prefix + name
        return
    elements = enumerate(child) if iterate and isinstance(child, list) else ((None, child),)
    for i, item in elements:
        yield from _iter_concepts(
            item, rest, f"{prefix}{name}[{i}]." if i is not None else prefix + name + "."
        )


def collect_codings(
    resources: Iterable[Mapping[str, Any]],
    *,
    paths: Mapping[str, tuple[str, ...]] = CODING_PATHS,
) -> list[CodingRef]:
    """Every source coding under the catalogue, in resource order.

    Codings that enrichment added earlier are skipped: they are derivations, not
    source. Codings without a system or a code are skipped: nothing to look up. An empty
    ``version`` is read as no declared version.
    """
    refs: list[CodingRef] = []
    for index, resource in enumerate(resources):
        resource_type = resource.get("resourceType")
        if not isinstance(resource_type, str):
            continue
        raw_id = resource.get("id")
        resource_id = raw_id if isinstance(raw_id, str) else None
        patient_id = _patient_id(resource)
        for path in paths.get(resource_type, ()):
            for concept, where in _iter_concepts(resource, path, ""):
                codings = concept.get("coding") if isinstance(concept, dict) else None
                if not isinstance(codings, list):
                    continue
                for coding_index, coding in enumerate(codings):
                    if not isinstance(coding, dict) or has_enrichment(coding):
                        continue
                    system, code = coding.get("system"), coding.get("code")
                    if not isinstance(system, str) or not isinstance(code, str) or not code:
                        continue
                    version = coding.get("version")
                    refs.append(
                        CodingRef(
                            resource_index=index,
                            resource_type=resource_type,
                            resource_id=resource_id,
                            path=f"{where}.coding[{coding_index}]",
                            coding_index=coding_index,
                            system=system,
                            code=code,
                            version=version if isinstance(version, str) and version else None,
                            patient_id=patient_id,
                            display=(
                                display
                                if isinstance(display := coding.get("display"), str)
                                and display.strip()
                                else None
                            ),
                        )
                    )
    return refs


def _patient_id(resource: Mapping[str, Any]) -> str | None:
    """``Patient/<id>`` references the resource's subject or patient."""
    for field in ("subject", "patient"):
        reference = resource.get(field)
        if isinstance(reference, dict) and isinstance(reference.get("reference"), str):
            return reference["reference"].removeprefix("Patient/")
    return None


def concept_at(resource: Mapping[str, Any], path: str) -> dict | None:
    """The CodeableConcept a ``CodingRef.path`` points at (the path ends ``.coding[i]``)."""
    node: Any = resource
    for segment in path.split(".")[:-1]:
        name, _, index = segment.partition("[")
        node = node.get(name) if isinstance(node, dict) else None
        if index and isinstance(node, list):
            node = node[int(index[:-1])]
        if not isinstance(node, dict):
            return None
    return node
