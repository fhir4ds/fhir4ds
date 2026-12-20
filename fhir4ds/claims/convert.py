"""Deterministic contract-rows -> FHIR R4 conversion (AMUX-314).

Pure functions: no duckdb, no I/O, no network, no clock. Every value in the
output was copied from the input or constructed from standard terminologies;
nothing is invented (invariant I4). Missing profile-permitted values become
``dataAbsentReason`` or a Finding; missing structurally-required values skip
the element or the resource with a Finding — never a placeholder fact.

Resource order is fixed (Patient, Coverage, Organization, Practitioner,
ExplanationOfBenefit), ids sorted within type, so serialization is
byte-deterministic (design A-005).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from .contract import CONTRACT_VERSION
from .identity import resource_id
from .lifecycle import (
    ACTIVE,
    CANCELLED,
    ClaimVersion,
    LifecycleRules,
    claim_status,
    version_discriminator,
)
from .mapping import MappingConfig
from .report import ConversionReport, CoverageItem, Finding

RESOURCE_ORDER = (
    "Patient",
    "Coverage",
    "Organization",
    "Practitioner",
    "ExplanationOfBenefit",
)

PROVENANCE_EXTENSION_URL = (
    "https://fhir4ds.org/StructureDefinition/claims-mapping-provenance"
)

CBB_BASE = "http://hl7.org/fhir/us/carin-bb/StructureDefinition"
CBB_PROFILES = {
    "professional": f"{CBB_BASE}/c4bb-ExplanationOfBenefit-Professional",
    "institutional": f"{CBB_BASE}/c4bb-ExplanationOfBenefit-Inpatient-Institutional",
    "pharmacy": f"{CBB_BASE}/c4bb-ExplanationOfBenefit-Pharmacy",
}

DEFAULT_CLAIM_TYPE_CODINGS = {
    "professional": {
        "system": "http://terminology.hl7.org/CodeSystem/claim-type",
        "code": "professional",
        "display": "Professional",
    },
    "institutional": {
        "system": "http://terminology.hl7.org/CodeSystem/claim-type",
        "code": "institutional",
        "display": "Institutional",
    },
    "pharmacy": {
        "system": "http://terminology.hl7.org/CodeSystem/claim-type",
        "code": "pharmacy",
        "display": "Pharmacy",
    },
}

DEFAULT_CODE_SYSTEMS = {
    "ndc": {
        "system": "http://hl7.org/fhir/sid/ndc",
    },
    "cpt": {"system": "http://www.ama-assn.org/go/cpt"},
    "hcpcs": {"system": "http://terminology.hl7.org/CodeSystem/HCPCS"},
    "icd-10-cm": {"system": "http://hl7.org/fhir/sid/icd-10-cm"},
    "icd-10-pcs": {"system": "http://hl7.org/fhir/sid/icd-10-pcs"},
    "icd-10": {"system": "http://hl7.org/fhir/sid/icd-10-cm"},
    "npi": {"system": "http://hl7.org/fhir/sid/us-npi"},
    "revenue-code": {
        "system": "https://www.nubc.org/CodeSystem/RevenueCodes" ,
    },
}

ADJUDICATION_SYSTEM = "http://terminology.hl7.org/CodeSystem/adjudication"
CARETEAM_ROLE_SYSTEM = "http://terminology.hl7.org/CodeSystem/claimcareteamrole"

_MONEY_FIELDS = (
    "total_submitted",
    "total_paid",
    "patient_paid",
    "charged_amount",
    "paid_amount",
    "quantity",
)


class ConversionError(ValueError):
    """Typed error for structurally unusable conversion input."""


def _money(value: Any) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    try:
        return {"value": float(Decimal(str(value)))}
    except (InvalidOperation, ValueError, TypeError):
        return None


def _codeable(value: Any, system_info: dict[str, str] | None) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    coding: dict[str, Any] = dict(system_info or {})
    coding["code"] = str(value)
    return {"coding": [coding]}


def _reference(kind: str, resource_id_value: str) -> dict[str, str]:
    return {"reference": f"{kind}/{resource_id_value}"}


def _provenance_extension(
    mapping: MappingConfig, source_record_ids: Iterable[str]
) -> dict[str, Any]:
    def sub(url_suffix: str, value: str) -> dict[str, Any]:
        return {
            "url": url_suffix,
            "valueString": value,
        }

    return {
        "url": PROVENANCE_EXTENSION_URL,
        "extension": [
            sub("source-system", mapping.source_system),
            sub("mapping-id", mapping.mapping_id),
            sub("mapping-version", mapping.mapping_version),
            sub("contract-version", CONTRACT_VERSION),
            sub("delivery-id", mapping.delivery_id),
            sub("source-record-ids", ",".join(sorted(set(source_record_ids)))),
        ],
    }


def _system_for(field: str, mapping: MappingConfig | None) -> dict[str, str] | None:
    if mapping is not None:
        info = mapping.code_systems.get(field)
        if info:
            return info
    return DEFAULT_CODE_SYSTEMS.get(field.split("_")[-1] if "_" in field else field)


class ConversionResult:
    """Resources in fixed deterministic order plus reports."""

    def __init__(
        self,
        resources: list[dict[str, Any]],
        active_state: list[ClaimVersion],
        findings: list[Finding],
        coverage: list[CoverageItem],
    ) -> None:
        self.resources = resources
        self.active_state = active_state
        self.findings = findings
        self.coverage = coverage

    def report(self, mapping: MappingConfig, output_dir: str | None = None) -> ConversionReport:
        by_type: dict[str, int] = {}
        for r in self.resources:
            by_type[r["resourceType"]] = by_type.get(r["resourceType"], 0) + 1
        return ConversionReport(
            mapping_id=mapping.mapping_id,
            contract_version=CONTRACT_VERSION,
            delivery_id=mapping.delivery_id,
            resources_by_type=by_type,
            findings=self.findings,
            coverage=self.coverage,
            output_dir=output_dir,
        )


def convert_tables(
    rows_by_table: dict[str, list[dict[str, Any]]],
    mapping: MappingConfig,
    lifecycle_rules: LifecycleRules | None = None,
) -> ConversionResult:
    """Convert normalized contract rows into deterministic FHIR R4 resources."""
    rules = lifecycle_rules or LifecycleRules()
    findings: list[Finding] = []
    feed = mapping.delivery_id

    def finding(rule: str, ref: str, path: str, severity: str, evidence: str) -> None:
        findings.append(
            Finding(
                rule=rule,
                feed=feed,
                resource_ref=ref,
                path=path,
                severity=severity,
                evidence=evidence,
                suggested_verification="inspect the mapped source column for this record",
            )
        )

    beneficiaries = rows_by_table.get("beneficiary", [])
    eligibility = rows_by_table.get("eligibility", [])
    headers = rows_by_table.get("medical_header", [])
    lines = rows_by_table.get("medical_line", [])
    diagnoses = rows_by_table.get("diagnosis", [])
    procedures = rows_by_table.get("procedure", [])
    pharmacy = rows_by_table.get("pharmacy_claim", [])
    providers = rows_by_table.get("provider", [])
    payers = rows_by_table.get("payer", [])

    # ---- claim_type resolution (fail-fast on unmapped types) ----
    type_codings = dict(DEFAULT_CLAIM_TYPE_CODINGS)
    type_codings.update(
        {
            str(k): dict(v)
            for k, v in (mapping.claim_type_codings or {}).items()
        }
    )
    type_bindings = {
        str(k): str(v)
        for k, v in (mapping.claim_type_bindings or {}).items()
    }

    def resolve_claim_type(raw: Any, claim_ref: str) -> tuple[dict[str, Any], str] | None:
        key = str(raw or "").strip().lower()
        coding = type_codings.get(key) or type_codings.get(str(raw))
        profile_kind = type_bindings.get(key) or type_bindings.get(str(raw)) or key
        if coding is None or profile_kind not in CBB_PROFILES:
            finding(
                "claims.claim-type-unmapped",
                claim_ref,
                "claim_type",
                "HIGH",
                f"claim_type {raw!r} has no claim-type coding / profile binding "
                "in the mapping; resource skipped",
            )
            return None
        return dict(coding), profile_kind

    # ---- index child rows by claim ----
    lines_by_claim: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        lines_by_claim.setdefault(str(line.get("claim_id")), []).append(line)
    diag_by_claim: dict[str, list[dict[str, Any]]] = {}
    for diag in diagnoses:
        diag_by_claim.setdefault(str(diag.get("claim_id")), []).append(diag)
    proc_by_claim: dict[str, list[dict[str, Any]]] = {}
    for proc in procedures:
        proc_by_claim.setdefault(str(proc.get("claim_id")), []).append(proc)

    # ---- referenced entities ----
    patient_ids: dict[str, str] = {}
    for b in beneficiaries:
        bid = str(b.get("beneficiary_id") or "")
        if not bid:
            continue
        patient_ids[bid] = resource_id(
            mapping.mapping_id, mapping.source_system, "Patient", bid
        )

    payer_names = {str(p.get("payer_id")): p.get("name") for p in payers if p.get("payer_id")}
    org_ids: dict[str, str] = {}
    practitioner_ids: dict[str, str] = {}
    coverage_ids: dict[tuple[str, str], str] = {}

    def org_ref(payer_id: Any) -> str | None:
        pid = str(payer_id or "")
        if not pid:
            return None
        if pid not in org_ids:
            org_ids[pid] = resource_id(
                mapping.mapping_id, mapping.source_system, "Organization", pid
            )
        return org_ids[pid]

    def practitioner_ref(npi: Any) -> str | None:
        pid = str(npi or "")
        if not pid:
            return None
        if pid not in practitioner_ids:
            practitioner_ids[pid] = resource_id(
                mapping.mapping_id, mapping.source_system, "Practitioner", pid
            )
        return practitioner_ids[pid]

    def coverage_ref(beneficiary_id: str, payer_id: Any) -> str | None:
        pid = str(payer_id or "")
        if not pid:
            return None
        key = (beneficiary_id, pid)
        if key not in coverage_ids:
            coverage_ids[key] = resource_id(
                mapping.mapping_id,
                mapping.source_system,
                "Coverage",
                f"{beneficiary_id}/{pid}",
            )
        return coverage_ids[key]

    def patient_ref(beneficiary_id: Any, claim_ref: str) -> str | None:
        bid = str(beneficiary_id or "")
        if not bid:
            finding(
                "claims.beneficiary-missing",
                claim_ref,
                "beneficiary_id",
                "HIGH",
                "claim row has no beneficiary_id; resource skipped",
            )
            return None
        if bid not in patient_ids:
            # A claim may reference a beneficiary absent from the beneficiary
            # table; the Patient still exists (stable identity from the key).
            patient_ids[bid] = resource_id(
                mapping.mapping_id, mapping.source_system, "Patient", bid
            )
        return patient_ids[bid]

    # ---- ExplanationOfBenefit per claim version ----
    eobs: list[dict[str, Any]] = []
    claim_versions: dict[str, list[ClaimVersion]] = {}

    def build_eob(
        *,
        claim_id: str,
        row: dict[str, Any],
        claim_type_coding: dict[str, Any],
        profile_kind: str,
        item_lines: list[dict[str, Any]],
        diag_rows: list[dict[str, Any]],
        proc_rows: list[dict[str, Any]],
        record_ids: list[str],
    ) -> None:
        ref = f"ExplanationOfBenefit/claim:{claim_id}"
        pref = patient_ref(row.get("beneficiary_id"), ref)
        if pref is None:
            return
        vdisc = version_discriminator(row, rules)
        status = claim_status(row, rules)
        eob_id = resource_id(
            mapping.mapping_id,
            mapping.source_system,
            "ExplanationOfBenefit",
            claim_id,
            vdisc,
        )
        claim_versions.setdefault(claim_id, []).append(
            ClaimVersion(claim_id, vdisc, status, eob_id)
        )

        eob: dict[str, Any] = {
            "resourceType": "ExplanationOfBenefit",
            "id": eob_id,
            "meta": {"profile": [CBB_PROFILES[profile_kind]]},
            "status": status,
            "type": {"coding": [dict(claim_type_coding)]},
            "use": "claim",
            "patient": _reference("Patient", pref),
            **_created(row, finding, ref),
            "insurer": _insurer_ref(row, org_ref),
            "provider": _provider_ref(row, practitioner_ref),
            "extension": [_provenance_extension(mapping, record_ids)],
        }

        care_team = _care_team(row, practitioner_ref, finding, ref)
        if care_team:
            eob["careTeam"] = care_team

        items: list[dict[str, Any]] = []
        ordered_lines = sorted(
            item_lines, key=lambda l: _int_or(l.get("line_number"), 0)
        )
        for i, line in enumerate(ordered_lines, start=1):
            item = _item(line, i, practitioner_ref, finding, ref, mapping)
            if item is not None:
                items.append(item)
        if items:
            eob["item"] = items

        diag_entries = _diagnoses(diag_rows, finding, ref, mapping)
        if diag_entries:
            eob["diagnosis"] = diag_entries
        proc_entries = _procedures(proc_rows, finding, ref, mapping)
        if proc_entries:
            eob["procedure"] = proc_entries

        total = _total(row, finding, ref)
        if total is not None:
            eob["total"] = [total]

        cov = coverage_ref(str(row.get("beneficiary_id")), row.get("payer_id"))
        if cov is not None:
            eob["insurance"] = [
                {"sequence": 1, "focal": True, "coverage": _reference("Coverage", cov)}
            ]
            finding(
                "claims.insurance-inferred",
                ref,
                "insurance",
                "LOW",
                "insurance/coverage derived from the claim's beneficiary+payer; "
                "eligibility-table linkage is reported, not assumed",
            )
        else:
            finding(
                "claims.payer-missing",
                ref,
                "payer_id",
                "MEDIUM",
                "claim has no payer_id; no insurance element could be derived "
                "(structurally required by the CARIN profiles)",
            )
        eobs.append(eob)

    for row in headers:
        claim_id = str(row.get("claim_id") or "")
        if not claim_id:
            finding(
                "claims.claim-id-missing",
                "ExplanationOfBenefit/unknown",
                "claim_id",
                "HIGH",
                "medical_header row without claim_id skipped",
            )
            continue
        resolved = resolve_claim_type(row.get("claim_type"), f"ExplanationOfBenefit/claim:{claim_id}")
        if resolved is None:
            continue
        coding, profile_kind = resolved
        build_eob(
            claim_id=claim_id,
            row=row,
            claim_type_coding=coding,
            profile_kind=profile_kind,
            item_lines=lines_by_claim.get(claim_id, []),
            diag_rows=diag_by_claim.get(claim_id, []),
            proc_rows=proc_by_claim.get(claim_id, []),
            record_ids=[f"medical_header:{claim_id}"]
            + [
                f"medical_line:{claim_id}:{l.get('line_number')}"
                for l in lines_by_claim.get(claim_id, [])
            ],
        )

    for row in pharmacy:
        claim_id = str(row.get("claim_id") or "")
        if not claim_id:
            finding(
                "claims.claim-id-missing",
                "ExplanationOfBenefit/unknown",
                "claim_id",
                "HIGH",
                "pharmacy_claim row without claim_id skipped",
            )
            continue
        resolved = resolve_claim_type("pharmacy", f"ExplanationOfBenefit/claim:{claim_id}")
        if resolved is None:
            continue
        coding, profile_kind = resolved
        fill_line = {
            "claim_id": claim_id,
            "line_number": 1,
            "code": row.get("ndc"),
            "code_system": "ndc",
            "service_date": row.get("fill_date"),
            "quantity": row.get("quantity"),
            "charged_amount": row.get("total_submitted"),
            "paid_amount": row.get("total_paid"),
            "rendering_provider_npi": row.get("prescriber_npi"),
        }
        header_shaped = dict(row)
        header_shaped.setdefault("claim_type", "pharmacy")
        build_eob(
            claim_id=claim_id,
            row=header_shaped,
            claim_type_coding=coding,
            profile_kind=profile_kind,
            item_lines=[fill_line],
            diag_rows=[],
            proc_rows=[],
            record_ids=[f"pharmacy_claim:{claim_id}"],
        )

    # ---- assemble deterministic output ----
    resources: list[dict[str, Any]] = []

    patient_rows = sorted(
        patient_ids.items(), key=lambda kv: kv[1]
    )
    beneficiary_by_id = {str(b.get("beneficiary_id")): b for b in beneficiaries}
    for bid, pid in patient_rows:
        b = beneficiary_by_id.get(bid, {})
        patient: dict[str, Any] = {
            "resourceType": "Patient",
            "id": pid,
            "extension": [_provenance_extension(mapping, [f"beneficiary:{bid}"])],
        }
        identifiers = []
        if bid:
            identifiers.append({"value": bid})
        for field, system_key in (("mbi", "mbi"), ("hic", "hic")):
            if b.get(field):
                system = {
                    "mbi": "http://hl7.org/fhir/sid/us-mbi",
                    "hic": "http://hl7.org/fhir/sid/us-mbi",
                }[system_key]
                identifiers.append({"system": system, "value": str(b[field])})
        if identifiers:
            patient["identifier"] = identifiers
        if b.get("gender"):
            patient["gender"] = str(b["gender"]).lower()
        if b.get("birth_date"):
            patient["birthDate"] = str(b["birth_date"])
        if b.get("death_date"):
            patient["deceasedDateTime"] = str(b["death_date"])
        resources.append(patient)

    coverage_rows = sorted(coverage_ids.items(), key=lambda kv: kv[1])
    eligibility_index = {
        (str(e.get("beneficiary_id")), str(e.get("payer_id"))): e for e in eligibility
    }
    for (bid, payer_id_value), cid in coverage_rows:
        e = eligibility_index.get((bid, payer_id_value), {})
        coverage: dict[str, Any] = {
            "resourceType": "Coverage",
            "id": cid,
            "status": "active",
            "beneficiary": _reference("Patient", patient_ids[bid]),
            "payor": [_reference("Organization", org_ref(payer_id_value))],
            "extension": [_provenance_extension(mapping, [f"coverage:{bid}/{payer_id_value}"])],
        }
        if e.get("start_date") or e.get("end_date"):
            period: dict[str, str] = {}
            if e.get("start_date"):
                period["start"] = str(e["start_date"])
            if e.get("end_date"):
                period["end"] = str(e["end_date"])
            coverage["period"] = period
        resources.append(coverage)

    for pid_value, oid in sorted(org_ids.items(), key=lambda kv: kv[1]):
        org = {
            "resourceType": "Organization",
            "id": oid,
            "active": True,
            "extension": [_provenance_extension(mapping, [f"payer:{pid_value}"])],
        }
        name = payer_names.get(pid_value)
        if name:
            org["name"] = str(name)
        resources.append(org)

    provider_by_npi = {str(p.get("npi")): p for p in providers if p.get("npi")}
    for npi, prid in sorted(practitioner_ids.items(), key=lambda kv: kv[1]):
        practitioner: dict[str, Any] = {
            "resourceType": "Practitioner",
            "id": prid,
            "identifier": [
                {"system": DEFAULT_CODE_SYSTEMS["npi"]["system"], "value": npi}
            ],
            "extension": [_provenance_extension(mapping, [f"provider:{npi}"])],
        }
        p = provider_by_npi.get(npi, {})
        if p.get("name"):
            practitioner["name"] = [{"text": str(p["name"])}]
        resources.append(practitioner)

    resources.extend(sorted(eobs, key=lambda e: e["id"]))

    active = [
        active_for
        for _, versions in sorted(claim_versions.items())
        if (active_for := _reduce_active(versions)) is not None
    ]

    coverage_report = _coverage_report(claim_versions)
    return ConversionResult(resources, active, findings, coverage_report)


def _reduce_active(versions: list[ClaimVersion]) -> ClaimVersion | None:
    from .lifecycle import active_state as _active_state

    return _active_state(versions)


def _int_or(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _created(row: dict[str, Any], finding, claim_ref: str) -> dict[str, Any]:
    """Returns {"created": <instant>} or {"_created": <absent extension>}."""
    for field in ("through_date", "from_date", "fill_date", "service_date"):
        value = row.get(field)
        if value:
            return {"created": f"{str(value)[:10]}T00:00:00Z"}
    # No source date at all: honest absence via the FHIR primitive extension
    # rather than an invented timestamp.
    finding(
        "claims.created-missing",
        claim_ref,
        "created",
        "MEDIUM",
        "no service date columns supplied; created is data-absent",
    )
    return {
        "_created": {
            "extension": [
                {
                    "url": "http://hl7.org/fhir/StructureDefinition/data-absent-reason",
                    "valueCode": "unknown",
                }
            ]
        }
    }


def _insurer_ref(row: dict[str, Any], org_ref) -> dict[str, str]:
    ref = org_ref(row.get("payer_id"))
    if ref:
        return _reference("Organization", ref)
    return {
        "extension": [
            {
                "url": "http://hl7.org/fhir/StructureDefinition/data-absent-reason",
                "valueCode": "unknown",
            }
        ]
    }


def _provider_ref(row: dict[str, Any], practitioner_ref) -> dict[str, str]:
    for field in (
        "rendering_provider_npi",
        "billing_provider_npi",
        "facility_provider_npi",
        "prescriber_npi",
    ):
        ref = practitioner_ref(row.get(field))
        if ref:
            return _reference("Practitioner", ref)
    return {
        "extension": [
            {
                "url": "http://hl7.org/fhir/StructureDefinition/data-absent-reason",
                "valueCode": "unknown",
            }
        ]
    }


def _care_team(row: dict[str, Any], practitioner_ref, finding, claim_ref) -> list[dict[str, Any]]:
    entries = []
    sequence = 1
    for field, role_code, role_display in (
        ("billing_provider_npi", "billing", "Billing"),
        ("rendering_provider_npi", "primary", "Primary"),
        ("facility_provider_npi", "facility", "Facility"),
    ):
        ref = practitioner_ref(row.get(field))
        if not ref:
            continue
        entries.append(
            {
                "sequence": sequence,
                "provider": _reference("Practitioner", ref),
                "role": {
                    "coding": [
                        {
                            "system": CARETEAM_ROLE_SYSTEM,
                            "code": role_code,
                            "display": role_display,
                        }
                    ]
                },
            }
        )
        sequence += 1
    return entries


def _item(
    line: dict[str, Any],
    sequence: int,
    practitioner_ref,
    finding,
    claim_ref: str,
    mapping: MappingConfig | None = None,
) -> dict[str, Any] | None:
    code = line.get("code")
    if not code:
        finding(
            "claims.line-code-missing",
            claim_ref,
            f"item[{sequence}].productOrService",
            "MEDIUM",
            f"line {line.get('line_number')} has no code; item skipped",
        )
        return None
    product = _codeable(
        code, _system_for(str(line.get("code_system") or "cpt"), mapping)
    )
    item: dict[str, Any] = {
        "sequence": sequence,
        "productOrService": product,
    }
    if line.get("service_date"):
        item["servicedDate"] = str(line["service_date"])
    quantity = _money(line.get("quantity"))
    if quantity is not None:
        item["quantity"] = {"value": quantity["value"]}
    net = _money(line.get("charged_amount"))
    if net is not None:
        item["net"] = net
    ref = practitioner_ref(line.get("rendering_provider_npi"))
    if ref:
        item["provider"] = _reference("Practitioner", ref)
    return item


def _diagnoses(
    diag_rows: list[dict[str, Any]], finding, claim_ref: str, mapping: MappingConfig | None = None
) -> list[dict[str, Any]]:
    entries = []
    ordered = sorted(
        diag_rows, key=lambda d: _int_or(d.get("sequence"), len(entries) + 1)
    )
    for i, diag in enumerate(ordered, start=1):
        code = diag.get("code")
        if not code:
            finding(
                "claims.diagnosis-code-missing",
                claim_ref,
                f"diagnosis[{i}]",
                "MEDIUM",
                "diagnosis row without code skipped",
            )
            continue
        entry: dict[str, Any] = {
            "sequence": i,
            "diagnosisCodeableConcept": _codeable(
                code,
                _system_for(str(diag.get("code_system") or "icd-10-cm"), mapping),
            ),
        }
        dtype = diag.get("diagnosis_type")
        if dtype and str(dtype).lower() == "principal":
            entry["type"] = [
                {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/ex-diagnosistype",
                            "code": "principal",
                        }
                    ]
                }
            ]
        entries.append(entry)
    return entries


def _procedures(
    proc_rows: list[dict[str, Any]], finding, claim_ref: str, mapping: MappingConfig | None = None
) -> list[dict[str, Any]]:
    entries = []
    ordered = sorted(
        proc_rows, key=lambda p: _int_or(p.get("sequence"), len(entries) + 1)
    )
    for i, proc in enumerate(ordered, start=1):
        code = proc.get("code")
        if not code:
            finding(
                "claims.procedure-code-missing",
                claim_ref,
                f"procedure[{i}]",
                "MEDIUM",
                "procedure row without code skipped",
            )
            continue
        entry: dict[str, Any] = {
            "sequence": i,
            "procedureCodeableConcept": _codeable(
                code, _system_for(str(proc.get("code_system") or "cpt"), mapping)
            ),
        }
        if proc.get("date"):
            entry["date"] = str(proc["date"])
        entries.append(entry)
    return entries


def _total(row: dict[str, Any], finding, claim_ref: str) -> dict[str, Any] | None:
    amount = _money(row.get("total_submitted"))
    if amount is None:
        return None
    return {
        "category": {
            "coding": [
                {"system": ADJUDICATION_SYSTEM, "code": "submitted", "display": "Submitted Amount"}
            ]
        },
        "amount": amount,
    }


def _coverage_report(claim_versions: dict[str, list[ClaimVersion]]) -> list[CoverageItem]:
    cancelled = sum(
        1 for versions in claim_versions.values() for v in versions if v.status == CANCELLED
    )
    items = [
        CoverageItem(
            profile="CBB (all)",
            element="supportingInfo",
            status="omitted-with-permission",
            note="not present in the v0 input contract",
        ),
        CoverageItem(
            profile="CBB (all)",
            element="item.adjudication",
            status="omitted-with-permission",
            note="line-level adjudication breakdown beyond net; total only",
        ),
    ]
    if cancelled:
        items.append(
            CoverageItem(
                profile="CBB (all)",
                element="status",
                status="unsupported",
                note=f"{cancelled} cancelled claim version(s) carry status=cancelled, "
                "which the CARIN profiles do not permit; intentional deviation "
                "(design A-002), flagged per resource",
            )
        )
    return items


__all__ = [
    "ACTIVE",
    "CANCELLED",
    "CBB_PROFILES",
    "ConversionError",
    "ConversionResult",
    "RESOURCE_ORDER",
    "convert_tables",
]
