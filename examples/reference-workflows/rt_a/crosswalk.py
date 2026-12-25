"""Patient scope and identity for a tier. Pure: rows and resources in, tables out.

Scope is a set of patient ids taken in sorted-id inclusion order (no RNG). Every resource
whose subject is one of those patients is in the slice; the resources no patient owns
(practitioners, organizations, locations) are the *closure* — listed with counts, never
silently dropped and never counted as patient evidence. The crosswalk is an equality on a
source identifier, computed by ``rt_b.identity.build_crosswalk``; this module adds the CSV
leg (``patients.Id``) and the demographic agreement between the three sources.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rt_b import identity, synthea

from .digest import read_csv_rows

# Reference keys through which a resource names ITS patient (FHIR R4: the patient the
# record is about, not every participant).
PATIENT_KEYS = ("subject", "patient", "beneficiary")
# Resource types no patient owns in a Synthea v4 export.
SHARED_TYPES = ("Location", "Organization", "Practitioner", "PractitionerRole", "Medication")  # Medication appears top-level in larger cohorts
# Where a shared entity names another shared entity (transitive closure).
SHARED_LINKS = {
    "PractitionerRole": ("practitioner", "location", "organization"),
    "Location": ("managingOrganization", "partOf"),
    "Organization": ("partOf"),
}


def patient_scope(csv_patient_ids: list[str], count: int | None = None, patient_ids: list[str] | None = None) -> list[str]:
    """The patients of a tier, in sorted-id inclusion order.

    Either the first ``count`` ids of the sorted list, or an explicit inclusion list
    (the committed tutorial slice). Unknown ids in an explicit list are an error: a
    tier must never name a patient the source does not have.
    """
    known = sorted(set(csv_patient_ids))
    if (count is None) == (patient_ids is None):
        raise ValueError("give exactly one of count or patient_ids")
    if count is not None:
        if count < 1 or count > len(known):
            raise ValueError(f"cannot take {count} patients from a source with {len(known)}")
        return known[:count]
    missing = sorted(set(patient_ids or []) - set(known))
    if missing:
        raise ValueError(f"patient ids not in the source: {missing}")
    return sorted(set(patient_ids or []))


def csv_patients(csv_dir_rows: dict[str, list[list[str]]]) -> dict[str, dict[str, str]]:
    """``patients.csv`` as ``Id -> row`` (header names as keys)."""
    rows = csv_dir_rows["patients"]
    header = rows[0]
    out: dict[str, dict[str, str]] = {}
    for row in rows[1:]:
        record = dict(zip(header, row, strict=True))
        out[record["Id"]] = record
    return out


def _owner(reference: Any) -> str | None:
    if not isinstance(reference, str):
        return None
    for prefix in ("Patient/", "urn:uuid:"):
        if reference.startswith(prefix):
            return reference[len(prefix) :]
    return None


def patient_id_of(resource: dict[str, Any]) -> str | None:
    """The patient a resource is about, or ``None`` when no patient owns it.

    Synthea writes ``urn:uuid:<id>``; a loader may resolve it to ``Patient/<id>``.
    Both name the same patient under a patient key. A Provenance has no patient key:
    Synthea lists the Patient first in ``target``, so it is owned by that patient.
    """
    for key in PATIENT_KEYS:
        value = resource.get(key)
        owner = _owner(value.get("reference") if isinstance(value, dict) else None)
        if owner is not None:
            return owner
    if resource.get("resourceType") == "Provenance":
        targets = resource.get("target")
        if isinstance(targets, list) and targets:
            owner = _owner(targets[0].get("reference") if isinstance(targets[0], dict) else None)
            if owner is not None:
                return owner
    return None


def partition(resources: list[dict[str, Any]], scope: list[str]) -> dict[str, Any]:
    """Split a resource list into patient-owned (in scope), orphans and shared.

    An *orphan* belongs to a patient outside the scope: in a patient-complete slice
    there are none, and the count is reported so that a hole cannot pass unnoticed.
    Patient resources themselves are owned.
    """
    in_scope = set(scope)
    owned: list[dict[str, Any]] = []
    orphans: dict[str, int] = {}
    shared: list[dict[str, Any]] = []
    for resource in resources:
        owner = patient_id_of(resource)
        if resource.get("resourceType") == "Patient":
            owner = resource.get("id")
        if owner is None:
            shared.append(resource)
            continue
        if owner in in_scope:
            owned.append(resource)
        else:
            orphans[str(owner)] = orphans.get(str(owner), 0) + 1
    return {"owned": owned, "shared": shared, "orphans": dict(sorted(orphans.items()))}


class _SharedIndex:
    """Shared entities by resource id and by identifier (Synthea's reference forms)."""

    def __init__(self, shared: dict[str, dict[str, Any]]) -> None:
        self._by_id: dict[str, str] = {str(r.get("id")): key for key, r in shared.items()}
        self._by_identifier: dict[tuple[str, str], str] = {}
        for key, resource in shared.items():
            for identifier in resource.get("identifier") or []:
                system, value = identifier.get("system"), identifier.get("value")
                if isinstance(system, str) and isinstance(value, str):
                    self._by_identifier[(system, value)] = key

    def resolve(self, reference: str) -> str | None:
        """``Type/id``, ``urn:uuid:id`` or ``Type?identifier=system|value``."""
        if "?identifier=" in reference:
            system, _, value = reference.partition("?identifier=")[2].partition("|")
            return self._by_identifier.get((system, value))
        return self._by_id.get(reference.rsplit("/", 1)[-1])

    def keys(self, value: Any) -> set[str]:
        """Every shared entity a value refers to, at any depth."""
        found: set[str] = set()
        if isinstance(value, dict):
            reference = value.get("reference")
            if isinstance(reference, str):
                key = self.resolve(reference)
                if key is not None:
                    found.add(key)
            identifier = value.get("identifier")
            if isinstance(identifier, dict):
                key = self._by_identifier.get((identifier.get("system"), identifier.get("value")))
                if key is not None:
                    found.add(key)
            for item in value.values():
                found |= self.keys(item)
        elif isinstance(value, list):
            for item in value:
                found |= self.keys(item)
        return found


def shared_entity_closure(resources: list[dict[str, Any]]) -> dict[str, Any]:
    """Shared entities an in-scope resource refers to, directly or through another.

    Returns per type how many shared entities exist and how many are *reachable*;
    the difference is carried unreferenced (Synthea's practitioner and hospital
    information files list every provider of the whole generator run).
    """
    shared = {f"{r.get('resourceType')}/{r.get('id')}": r for r in resources if r.get("resourceType") in SHARED_TYPES}
    index = _SharedIndex(shared)
    referenced: set[str] = set()
    for resource in resources:
        if resource.get("resourceType") in SHARED_TYPES:
            continue
        for key in ("participant", "serviceProvider", "performer", "managedByOrganization", "managingOrganization", "owner", "location", "organization", "practitioner"):
            referenced |= index.keys(resource.get(key))
    frontier = list(referenced)
    frontier = sorted(referenced)
    while frontier:
        key = frontier.pop()
        for link in SHARED_LINKS.get(str(shared[key].get("resourceType")), ()):
            for found in index.keys(shared[key].get(link)) - referenced:
                referenced.add(found)
                frontier.append(found)
    by_type: dict[str, dict[str, int]] = {}
    for key, resource in shared.items():
        kind = str(resource.get("resourceType"))
        cell = by_type.setdefault(kind, {"present": 0, "referenced": 0})
        cell["present"] += 1
        cell["referenced"] += key in referenced
    return {
        "by_type": dict(sorted(by_type.items())),
        "referenced_ids": sorted(referenced),
        "rule": "Location/Organization/Practitioner/PractitionerRole/Medication that an in-scope resource names by id, urn:uuid or Type?identifier=system|value (Synthea's form), transitively through managingOrganization, partOf, practitioner, location, organization",
    }


def build_crosswalk(
    csv_patient_ids: list[str], clinical_patients: list[dict[str, Any]], claims_patients: list[dict[str, Any]]
) -> dict[str, Any]:
    """``csv patients.Id == clinical Patient.id == claims Patient.identifier``.

    The claims leg is RT-B's equality (``rt_b.identity.build_crosswalk``); the CSV leg
    is added here, and birth date and gender are compared across all three sources.
    """
    crosswalk = identity.build_crosswalk(clinical_patients, claims_patients)
    clinical_by_id = {p["id"]: p for p in clinical_patients}
    csv_ids = set(csv_patient_ids)
    rows = []
    for row in crosswalk["linked"]:
        rows.append(
            {
                "csv_patient_id": row["beneficiary_id"],
                "clinical_patient_id": row["clinical_patient_id"],
                "claims_patient_id": row["claims_patient_id"],
                "in_csv_patients": row["beneficiary_id"] in csv_ids,
            }
        )
    return {
        "rule": "claims Patient.identifier == clinical Patient.id == csv patients.Id",
        "linked": sorted(rows, key=lambda r: r["csv_patient_id"]),
        "csv_patients_without_clinical": sorted(csv_ids - set(clinical_by_id)),
        "clinical_patients_without_csv": sorted(set(clinical_by_id) - csv_ids),
        "claims_patients_unmatched": crosswalk["claims_patients_unmatched"],
        "clinical_patients_without_claims": crosswalk["clinical_patients_without_claims"],
    }


def demographic_agreement(csv_rows: dict[str, list[list[str]]], clinical_patients: list[dict[str, Any]]) -> dict[str, Any]:
    """Birth date and gender of ``patients.csv`` against the generator's Patient resources."""
    table = csv_patients(csv_rows)
    disagreements = []
    for patient in sorted(clinical_patients, key=lambda p: str(p.get("id"))):
        row = table.get(str(patient.get("id")))
        if row is None:
            disagreements.append({"patient_id": patient.get("id"), "field": "patient", "csv": None, "fhir": "present"})
            continue
        for field, csv_value, fhir_value in (
            ("birthDate", row["BIRTHDATE"], patient.get("birthDate")),
            ("gender", {"F": "female", "M": "male"}.get(row["GENDER"], row["GENDER"]), patient.get("gender")),
        ):
            if csv_value != fhir_value:
                disagreements.append({"patient_id": patient.get("id"), "field": field, "csv": csv_value, "fhir": fhir_value})
    return {
        "rule": "patients.BIRTHDATE == Patient.birthDate and GENDER(F/M) == Patient.gender(female/male)",
        "compared": len(clinical_patients),
        "disagreements": disagreements,
    }


def read_csv_dir(csv_dir: Path) -> dict[str, list[list[str]]]:
    """Every raw Synthea CSV of a directory as ``name -> rows`` (header first)."""
    return {name: read_csv_rows(Path(csv_dir) / f"{name}.csv") for name in synthea.SYNTHEA_CSV_FILES}
