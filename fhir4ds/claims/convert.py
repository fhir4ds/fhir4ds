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

import json
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

from .contract import (
    CONTRACT_VERSION,
    NPI_INVALID_RULE,
    PERIOD_REVERSED_RULE,
    PERIOD_START_MISSING_RULE,
)
from .identity import resource_id
from .lifecycle import (
    ACTIVE,
    CANCELLED,
    ClaimVersion,
    LifecycleRules,
    canonical_version,
    claim_status,
    version_discriminator,
)
from .mapping import MappingConfig
from .registry import (
    CBB_PROFILES,
    DEFAULT_CLAIM_TYPE_CODINGS,
    DEFAULT_CODE_SYSTEMS,
    DEFAULT_DIAGNOSIS_TYPES,
)
from .report import ConversionReport, CoverageItem, Finding

RESOURCE_ORDER = (
    "Patient",
    "Coverage",
    "Organization",
    "Practitioner",
    "ExplanationOfBenefit",
)

PROVENANCE_EXTENSION_URL = "https://fhir4ds.org/StructureDefinition/claims-mapping-provenance"
TARGET_PROFILE_EXTENSION_URL = "https://fhir4ds.org/StructureDefinition/claims-target-profile"
SOURCE_VALUE_EXTENSION_URL = "https://fhir4ds.org/StructureDefinition/claims-source-value"
ABSENT_REASON_URL = "http://hl7.org/fhir/StructureDefinition/data-absent-reason"

# Profile and code-system knowledge lives in the packaged registry (WP-66); a mapping
# configuration always wins over these defaults.

ADJUDICATION_SYSTEM = "http://terminology.hl7.org/CodeSystem/adjudication"
#: an NPI is ten digits (CMS NPI final rule)
_NPI = re.compile(r"^[0-9]{10}$")


CARETEAM_ROLE_SYSTEM = "http://terminology.hl7.org/CodeSystem/claimcareteamrole"
CBB_CARETEAM_ROLE_SYSTEM = "http://hl7.org/fhir/us/carin-bb/CodeSystem/C4BBClaimCareTeamRole"
CBB_ADJUDICATION_SYSTEM = "http://hl7.org/fhir/us/carin-bb/CodeSystem/C4BBAdjudication"
CBB_SUPPORTING_INFO_SYSTEM = "http://hl7.org/fhir/us/carin-bb/CodeSystem/C4BBSupportingInfoType"


class ConversionError(ValueError):
    """Typed error for structurally unusable conversion input."""


def _money(value: Any, currency: str | None = None) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    try:
        decimal = Decimal(str(value))
        number = float(decimal)
        if not decimal.is_finite() or Decimal(str(number)) != decimal:
            raise ValueError("not representable as a finite JSON number without loss")
    except (InvalidOperation, ValueError, TypeError, OverflowError) as exc:
        raise ConversionError(f"invalid or unrepresentable decimal {value!r}") from exc
    money = {"value": number}
    if currency:
        money["currency"] = currency
    return money


def _absent() -> dict[str, Any]:
    return {"extension": [{"url": ABSENT_REASON_URL, "valueCode": "unknown"}]}


def _source_value(field: str, value: Any) -> dict[str, Any]:
    return {
        "url": SOURCE_VALUE_EXTENSION_URL,
        "extension": [
            {"url": "field", "valueString": field},
            {"url": "value", "valueString": str(value)},
        ],
    }


def _preserve_source_fields(
    resource: dict[str, Any], row: dict[str, Any], fields: Iterable[str]
) -> None:
    for field in fields:
        if row.get(field) is not None and row[field] != "":
            resource.setdefault("extension", []).append(_source_value(field, row[field]))


def _codeable(value: Any, system_info: dict[str, str] | None) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    coding: dict[str, Any] = dict(system_info or {})
    coding["code"] = str(value)
    return {"coding": [coding]}


def _reference(kind: str, resource_id_value: str) -> dict[str, str]:
    return {"reference": f"{kind}/{resource_id_value}"}


def _provenance_extension(
    mapping: MappingConfig, source_record_ids: Iterable[str], **metadata: str
) -> dict[str, Any]:
    def sub(url_suffix: str, value: str) -> dict[str, Any]:
        return {
            "url": url_suffix,
            "valueString": value,
        }

    record_ids = sorted(set(source_record_ids))
    return {
        "url": PROVENANCE_EXTENSION_URL,
        "extension": [
            sub("source-system", mapping.source_system),
            sub("mapping-id", mapping.mapping_id),
            sub("mapping-version", mapping.mapping_version),
            sub("contract-version", CONTRACT_VERSION),
            sub("delivery-id", mapping.delivery_id),
            sub("source-record-ids", ",".join(record_ids)),
            *(sub("source-record-id", record_id) for record_id in record_ids),
            *(sub(key, value) for key, value in metadata.items()),
        ],
    }


def _system_for(field: str, mapping: MappingConfig | None) -> dict[str, str] | None:
    if mapping is not None:
        info = mapping.code_systems.get(field)
        if info:
            return info
    default = DEFAULT_CODE_SYSTEMS.get(field.lower())
    if default:
        return default
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", field):
        return {"system": field}
    return None


def resolve_claim_type(raw: Any, mapping: MappingConfig) -> tuple[dict[str, Any], str] | None:
    key = str(raw or "").strip()
    coding = (
        mapping.claim_type_codings.get(key)
        or mapping.claim_type_codings.get(key.lower())
        or DEFAULT_CLAIM_TYPE_CODINGS.get(key.lower())
        or (DEFAULT_CLAIM_TYPE_CODINGS["institutional"]
            if key.lower() in ("inpatient-institutional", "outpatient-institutional") else None)
    )
    profile_kind = (
        mapping.claim_type_bindings.get(key)
        or mapping.claim_type_bindings.get(key.lower())
        or key.lower()
    )
    if (
        not coding
        or not coding.get("code")
        or not coding.get("system")
        or profile_kind not in CBB_PROFILES
    ):
        return None
    return dict(coding), profile_kind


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
    rules = lifecycle_rules or mapping.lifecycle_rules
    findings: list[Finding] = []

    def finding(rule: str, ref: str, path: str, severity: str, evidence: str) -> None:
        findings.append(
            Finding(
                rule=rule,
                feed=mapping.delivery_id,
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
    pharmacy = rows_by_table.get("pharmacy_claim", [])
    providers = rows_by_table.get("provider", [])
    payers = rows_by_table.get("payer", [])

    # Index only the medical versions. Child rows are not pharmacy claim items.
    header_versions: dict[str, set[str]] = {}
    for row in headers:
        if row.get("claim_id"):
            header_versions.setdefault(str(row["claim_id"]), set()).add(
                version_discriminator(row, rules)
            )
    children = {
        table: _index_children(rows_by_table.get(table, []), table, header_versions, finding)
        for table in ("medical_line", "diagnosis", "procedure")
    }

    # ---- referenced entities ----
    patient_ids: dict[str, str] = {}
    payer_names = {str(p["payer_id"]): p.get("name") for p in payers if p.get("payer_id")}
    eligibility_names: dict[str, set[str]] = {}
    for row in eligibility:
        if row.get("payer_id") and row.get("payer_name"):
            eligibility_names.setdefault(str(row["payer_id"]), set()).add(str(row["payer_name"]))
    for payer, names in sorted(eligibility_names.items()):
        if len(names) > 1 or (payer_names.get(payer) and names != {payer_names[payer]}):
            finding("claims.payer-name-conflict", f"payer:{payer}", "payer_name", "MEDIUM",
                    "conflicting payer names in mapped eligibility or payer master")
        if not payer_names.get(payer) and len(names) == 1:
            payer_names[payer] = next(iter(names))
    provider_by_npi = {str(p["npi"]): p for p in providers if p.get("npi")}
    org_ids: dict[str, str] = {}
    provider_ids: dict[tuple[str, str], str] = {}
    coverage_resources: dict[str, dict[str, Any]] = {}
    coverage_by_payer: dict[tuple[str, str], list[tuple[dict[str, Any], str]]] = {}
    patient_records: dict[str, set[str]] = {}
    payer_records: dict[str, set[str]] = {}
    provider_records: dict[tuple[str, str], set[str]] = {}
    coverage_records: dict[str, set[str]] = {}

    def patient_ref(
        beneficiary_id: Any, claim_ref: str, record_id: str | None = None
    ) -> str | None:
        bid = str(beneficiary_id or "")
        if not bid:
            finding(
                "claims.beneficiary-missing",
                claim_ref,
                "beneficiary_id",
                "HIGH",
                "row has no beneficiary_id; resource skipped",
            )
            return None
        if bid not in patient_ids:
            patient_ids[bid] = resource_id(
                mapping.mapping_id, mapping.source_system, "Patient", bid
            )
        if record_id:
            patient_records.setdefault(bid, set()).add(record_id)
        return patient_ids[bid]

    def org_ref(payer_id: Any, record_id: str | None = None) -> str | None:
        pid = str(payer_id or "")
        if not pid:
            return None
        if pid not in org_ids:
            org_ids[pid] = resource_id(
                mapping.mapping_id, mapping.source_system, "Organization", pid
            )
        if record_id:
            payer_records.setdefault(pid, set()).add(record_id)
        return org_ids[pid]

    def provider_ref(
        npi: Any,
        facility: bool = False,
        record_id: str | None = None,
        path: str = "npi",
    ) -> dict[str, Any] | None:
        npi = str(npi or "")
        if not npi:
            return None
        # QA-D17-006 (v0.0.33): an NPI is ten digits (CMS NPI final rule). A value
        # of another shape is still carried (conversion drops nothing) but the
        # ``us-npi`` identifier it produces cannot be resolved against the NPPES.
        if _NPI.fullmatch(npi) is None:
            finding(
                NPI_INVALID_RULE,
                str(record_id) if record_id is not None else "provider",
                path,
                "MEDIUM",
                f"NPI {npi!r} is not ten digits",
            )
        provider = provider_by_npi.get(npi, {})
        kind = str(provider.get("entity_type") or "").strip().lower()
        identifier = {"system": DEFAULT_CODE_SYSTEMS["npi"]["system"], "value": npi}
        if kind in ("practitioner", "organization"):
            kind = kind.capitalize()
        elif facility and not kind:
            kind = "Organization"  # the source field explicitly identifies a facility
        else:
            # An NPI alone does not identify an individual versus an organization.
            ref = {"identifier": identifier}
            if provider.get("name"):
                ref["display"] = str(provider["name"])
            _preserve_source_fields(ref, provider, ("organization_name", "role", "entity_type"))
            return ref
        key = (kind, npi)
        if key not in provider_ids:
            provider_ids[key] = resource_id(
                mapping.mapping_id,
                mapping.source_system,
                kind,
                npi,
                namespace="provider" if kind == "Organization" else "",
            )
        if record_id:
            provider_records.setdefault(key, set()).add(record_id)
        return _reference(kind, provider_ids[key])

    for row in beneficiaries:
        patient_ref(
            row.get("beneficiary_id"), "beneficiary", f"beneficiary:{row.get('beneficiary_id')}"
        )
    for payer in sorted(payer_names):
        org_ref(payer, f"payer:{payer}")
    for npi in sorted(provider_by_npi):
        provider = provider_ref(npi, record_id=f"provider:{npi}")
        if provider is not None and "reference" not in provider:
            finding(
                "claims.provider-type-unknown",
                f"provider:{npi}",
                "entity_type",
                "LOW",
                "untyped NPI retained as logical reference when referenced by a claim",
            )

    def make_coverage(row: dict[str, Any], inferred: bool, claim_record: str | None = None) -> str:
        bid, payer = str(row["beneficiary_id"]), str(row["payer_id"])
        plan = row.get("plan_id")
        start = row.get("start_date")
        key = json.dumps([bid, payer, plan, start], separators=(",", ":"))
        cid = resource_id(
            mapping.mapping_id,
            mapping.source_system,
            "Coverage",
            key,
            namespace="inferred" if inferred else "",
        )
        record_id = claim_record or f"eligibility:{key}"
        coverage_records.setdefault(cid, set()).add(record_id)
        pref = patient_ref(bid, f"Coverage/{cid}", record_id)
        payer_ref = org_ref(payer, record_id)
        if cid in coverage_resources:
            return cid
        coverage = {
            "resourceType": "Coverage",
            "id": cid,
            # Eligibility denotes coverage during its supplied period. A claim
            # alone cannot establish Coverage.status.
            **({"_status": _absent()} if inferred else {"status": "active"}),
            "beneficiary": _reference("Patient", pref),
            "payor": [_reference("Organization", payer_ref)],
            "extension": [_provenance_extension(mapping, [record_id], **{"coverage-key": key})],
        }
        if plan:
            coverage["class"] = [
                {
                    "type": _coding("plan", "http://terminology.hl7.org/CodeSystem/coverage-class"),
                    "value": str(plan),
                }
            ]
        if not inferred:
            period = _period(row, "start_date", "end_date", finding, f"Coverage/{cid}")
            if period:
                coverage["period"] = period
        coverage_resources[cid] = coverage
        return cid

    for row in eligibility:
        if not all(row.get(field) for field in ("beneficiary_id", "payer_id", "plan_id")):
            finding(
                "claims.eligibility-key-missing",
                "eligibility",
                "beneficiary_id/payer_id/plan_id",
                "HIGH",
                "eligibility row is missing an identity field; coverage skipped",
            )
            continue
        cid = make_coverage(row, inferred=False)
        key = (str(row["beneficiary_id"]), str(row["payer_id"]))
        if any(existing_id == cid for _, existing_id in coverage_by_payer.get(key, [])):
            finding(
                "claims.coverage-grain-violation",
                f"Coverage/{cid}",
                "eligibility",
                "HIGH",
                "multiple eligibility rows have the same beneficiary, plan, payer and start date",
            )
            continue
        coverage_by_payer.setdefault(key, []).append((row, cid))

    def claim_coverage(
        row: dict[str, Any], ref: str, period: dict[str, str], record_id: str
    ) -> dict[str, Any]:
        if not row.get("payer_id"):
            finding(
                "claims.payer-missing",
                ref,
                "payer_id",
                "MEDIUM",
                "claim has no payer_id; insurance coverage is data-absent",
            )
            return _absent()
        bid, payer = str(row["beneficiary_id"]), str(row["payer_id"])
        candidates = [
            cid
            for eligible, cid in coverage_by_payer.get((bid, payer), [])
            if (not row.get("plan_id") or row["plan_id"] == eligible.get("plan_id"))
            and _contains_service_period(eligible, period)
        ]
        if len(candidates) == 1:
            coverage_records[candidates[0]].add(record_id)
            return _reference("Coverage", candidates[0])
        finding(
            "claims.insurance-ambiguous" if candidates else "claims.insurance-inferred",
            ref,
            "insurance.coverage",
            "MEDIUM" if candidates else "LOW",
            (
                "multiple eligibility periods match; using claim-only coverage"
                if candidates
                else "no date-compatible eligibility period established; using claim-only coverage with unknown status"
            ),
        )
        cid = make_coverage(
            {"beneficiary_id": bid, "payer_id": payer, "plan_id": row.get("plan_id")},
            inferred=True,
            claim_record=record_id,
        )
        return _reference("Coverage", cid)

    # ---- ExplanationOfBenefit per claim version ----
    eobs: list[dict[str, Any]] = []
    claim_versions: dict[tuple[str, str], list[ClaimVersion]] = {}
    seen_ids: set[str] = set()

    def build_eob(row: dict[str, Any], source_kind: str) -> None:
        claim_id = str(row.get("claim_id") or "")
        if not claim_id:
            finding(
                "claims.claim-id-missing",
                source_kind,
                "claim_id",
                "HIGH",
                "row without claim_id skipped",
            )
            return
        version = version_discriminator(row, rules)
        eob_id = resource_id(
            mapping.mapping_id,
            mapping.source_system,
            "ExplanationOfBenefit",
            claim_id,
            version,
            namespace="pharmacy_claim" if source_kind == "pharmacy_claim" else "",
        )
        ref = f"ExplanationOfBenefit/{eob_id}"
        if eob_id in seen_ids:
            finding(
                "claims.claim-version-duplicate",
                ref,
                "claim_version",
                "HIGH",
                "multiple rows map to the same source claim identity and version",
            )
            return
        seen_ids.add(eob_id)
        resolved = resolve_claim_type(
            "pharmacy" if source_kind == "pharmacy_claim" else row.get("claim_type"), mapping
        )
        if resolved is None:
            finding(
                "claims.claim-type-unmapped",
                ref,
                "claim_type",
                "HIGH",
                f"claim_type {row.get('claim_type')!r} has no coding/profile binding; resource skipped",
            )
            return
        coding, profile_kind = resolved
        if profile_kind == "institutional":
            finding("claims.institutional-setting-unconfirmed", ref, "claim_type", "LOW",
                    "legacy institutional binding selects inpatient target; configure the explicit setting")
        source_record = f"{source_kind}:{claim_id}:{version}"
        pref = patient_ref(row.get("beneficiary_id"), ref, source_record)
        if pref is None:
            return
        status = claim_status(row, rules)
        currency = _currency(row, finding, ref)
        source_ids = [source_record]
        item_lines = (
            children["medical_line"].get((claim_id, version), [])
            if source_kind == "medical_header"
            else []
        )
        diag_rows = (
            children["diagnosis"].get((claim_id, version), [])
            if source_kind == "medical_header"
            else []
        )
        proc_rows = (
            children["procedure"].get((claim_id, version), [])
            if source_kind == "medical_header"
            else []
        )
        if source_kind == "pharmacy_claim":
            item_lines = [
                {
                    "line_number": 1,
                    "code": row.get("ndc"),
                    "code_system": "ndc",
                    "service_date": row.get("fill_date"),
                    "quantity": row.get("quantity"),
                    "charged_amount": row.get("total_submitted"),
                    "paid_amount": row.get("total_paid"),
                }
            ]
        else:
            for table, child_rows, seq_field in (
                ("medical_line", item_lines, "line_number"),
                ("diagnosis", diag_rows, "sequence"),
                ("procedure", proc_rows, "sequence"),
            ):
                source_ids.extend(
                    f"{table}:{claim_id}:{version}:{child.get(seq_field)}" for child in child_rows
                )

        if source_kind == "pharmacy_claim":
            # billablePeriod is the fill date on both ends (CARIN BB pharmacy
            # profile); without it there is no start to map.
            if row.get("fill_date"):
                period = {"start": str(row["fill_date"]), "end": str(row["fill_date"])}
            else:
                period = _period({}, "fill_date", None, finding, ref, start_required=True)
        else:
            period = _period(
                row, "from_date", "through_date", finding, ref, start_required=True
            )
        insurer = org_ref(row.get("payer_id"), source_record)
        primary_provider = next(
            (
                r
                for field in (
                    "billing_provider_npi",
                    "rendering_provider_npi",
                    "facility_provider_npi",
                    "prescriber_npi",
                )
                if (
                    r := provider_ref(
                        row.get(field), field == "facility_provider_npi", source_record,
                        path=field,
                    )
                )
            ),
            None,
        )
        if primary_provider is None:
            finding(
                "claims.provider-missing", ref, "provider", "MEDIUM", "no provider NPI supplied"
            )
        if insurer is None:
            finding(
                "claims.insurer-missing", ref, "insurer", "MEDIUM", "no payer identifier supplied"
            )
        eob: dict[str, Any] = {
            "resourceType": "ExplanationOfBenefit",
            "id": eob_id,
            "identifier": [{"value": claim_id}],
            "status": status,
            "type": {"coding": [coding]},
            "use": "claim",
            "patient": _reference("Patient", pref),
            **_created(row, finding, ref),
            "insurer": _reference("Organization", insurer) if insurer else _absent(),
            "provider": primary_provider or _absent(),
            **_outcome(row, finding, ref),
            "insurance": [
                {"focal": True, "coverage": claim_coverage(row, ref, period, source_record)}
            ],
            "extension": [
                _provenance_extension(
                    mapping,
                    source_ids,
                    **{
                        "claim-id": claim_id,
                        "claim-version": version,
                        "claim-source-kind": source_kind,
                    },
                ),
                {"url": TARGET_PROFILE_EXTENSION_URL, "valueCanonical": CBB_PROFILES[profile_kind]},
            ],
        }
        if status == CANCELLED:
            finding(
                "claims.carin-cancelled-status",
                ref,
                "status",
                "LOW",
                "cancelled EOB is outside the target CARIN status constraint",
            )
        if period:
            eob["billablePeriod"] = period
        _preserve_source_fields(
            eob,
            row,
            (
                "claim_version",
                "adjustment_indicator",
                "final_action",
                "cancel_flag",
                "claim_type",
                "plan_id",
                "currency",
            ),
        )
        supporting = _supporting_info(row, finding, ref)
        if supporting:
            eob["supportingInfo"] = supporting

        care_team: list[dict[str, Any]] = []
        team_index: dict[tuple[str, str], int] = {}

        def add_team(
            npi: Any, role: str, system: str, record_id: str = source_record, path: str = "npi"
        ) -> int | None:
            provider = provider_ref(npi, record_id=record_id, path=path)
            if not provider:
                return None
            key = (str(npi), role)
            if key not in team_index:
                sequence = len(care_team) + 1
                team_index[key] = sequence
                entry = {
                    "sequence": sequence,
                    "provider": provider,
                    "role": (
                        {"text": "Billing provider"} if role == "billing" else _coding(role, system)
                    ),
                }
                care_team.append(entry)
            return team_index[key]

        for field, role, system in (
            ("billing_provider_npi", "billing", CARETEAM_ROLE_SYSTEM),
            ("rendering_provider_npi", "rendering", CBB_CARETEAM_ROLE_SYSTEM),
            ("prescriber_npi", "prescribing", CBB_CARETEAM_ROLE_SYSTEM),
        ):
            add_team(row.get(field), role, system, path=field)
        # A facility NPI is not a practitioner nor a FHIR Location identifier.
        # Preserve the source value alongside the primary/provider references.
        _preserve_source_fields(eob, row, ("facility_provider_npi",))

        items = []
        for line in sorted(item_lines, key=lambda row: _int_or(row.get("line_number"), 0)):
            item = _item(line, finding, ref, mapping, currency)
            if item is None:
                continue
            line_record = (
                f"medical_line:{claim_id}:{version}:{line.get('line_number')}"
                if source_kind == "medical_header"
                else source_record
            )
            seq = add_team(
                line.get("rendering_provider_npi"),
                "rendering",
                CBB_CARETEAM_ROLE_SYSTEM,
                line_record,
            )
            if seq is None and source_kind == "pharmacy_claim":
                seq = team_index.get((str(row.get("prescriber_npi")), "prescribing"))
            if seq is not None:
                item["careTeamSequence"] = [seq]
            items.append(item)
        if care_team:
            eob["careTeam"] = care_team
        if items:
            eob["item"] = items
        for key, child_rows, builder in (
            ("diagnosis", diag_rows, _diagnoses),
            ("procedure", proc_rows, _procedures),
        ):
            entries = builder(child_rows, finding, ref, mapping)
            if entries:
                eob[key] = entries
        totals = _totals(row, currency)
        if totals:
            eob["total"] = totals
        paid = _money(row.get("total_paid"), currency)
        if paid is not None:
            eob["payment"] = {"amount": paid}
        claim_versions.setdefault((source_kind, claim_id), []).append(
            ClaimVersion(
                claim_id,
                version,
                status,
                eob_id,
                source_kind,
                mapping.mapping_id,
                mapping.source_system,
            )
        )
        eobs.append(eob)

    for row in headers:
        build_eob(row, "medical_header")
    for row in pharmacy:
        build_eob(row, "pharmacy_claim")

    # ---- assemble deterministic output ----
    resources: list[dict[str, Any]] = []
    beneficiary_by_id = {str(b.get("beneficiary_id")): b for b in beneficiaries}
    for bid, pid in sorted(patient_ids.items(), key=lambda kv: kv[1]):
        b = beneficiary_by_id.get(bid, {})
        patient: dict[str, Any] = {
            "resourceType": "Patient",
            "id": pid,
            "identifier": [{"value": bid}],
            "extension": [_provenance_extension(mapping, patient_records.get(bid, set()))],
        }
        for field, system in (
            ("mbi", "http://hl7.org/fhir/sid/us-mbi"),
            ("hic", "http://hl7.org/fhir/sid/us-hicn"),
        ):
            if b.get(field):
                patient["identifier"].append({"system": system, "value": str(b[field])})
        if b.get("gender"):
            gender = _gender(b["gender"], mapping)
            if gender:
                patient["gender"] = gender
            else:
                finding(
                    "claims.gender-unmapped",
                    f"Patient/{pid}",
                    "gender",
                    "MEDIUM",
                    f"unmapped administrative gender {b['gender']!r}",
                )
                _preserve_source_fields(patient, b, ("gender",))
        if b.get("birth_date"):
            patient["birthDate"] = str(b["birth_date"])
        if b.get("death_date"):
            patient["deceasedDateTime"] = str(b["death_date"])
        resources.append(patient)

    for cid, coverage in coverage_resources.items():
        metadata = coverage["extension"][0]["extension"]
        key = next(part["valueString"] for part in metadata if part["url"] == "coverage-key")
        coverage["extension"] = [
            _provenance_extension(mapping, coverage_records[cid], **{"coverage-key": key})
        ]
    resources.extend(sorted(coverage_resources.values(), key=lambda r: r["id"]))
    organizations = []
    practitioners = []
    for payer, oid in sorted(org_ids.items()):
        org = {
            "resourceType": "Organization",
            "id": oid,
            "identifier": [{"value": payer}],
            "extension": [_provenance_extension(mapping, payer_records.get(payer, set()))],
        }
        if payer_names.get(payer):
            org["name"] = str(payer_names[payer])
        organizations.append(org)
    for (kind, npi), rid in sorted(provider_ids.items()):
        p = provider_by_npi.get(npi, {})
        resource = {
            "resourceType": kind,
            "id": rid,
            "identifier": [{"system": DEFAULT_CODE_SYSTEMS["npi"]["system"], "value": npi}],
            "extension": [_provenance_extension(mapping, provider_records.get((kind, npi), set()))],
        }
        if p.get("name"):
            resource["name"] = (
                str(p["name"]) if kind == "Organization" else [{"text": str(p["name"])}]
            )
        _preserve_source_fields(resource, p, ("organization_name", "role"))
        (organizations if kind == "Organization" else practitioners).append(resource)
    resources.extend(sorted(organizations, key=lambda r: r["id"]))
    resources.extend(sorted(practitioners, key=lambda r: r["id"]))
    resources.extend(sorted(eobs, key=lambda r: r["id"]))
    active = [
        v
        for _, versions in sorted(claim_versions.items())
        if (v := _reduce_active(versions)) is not None
    ]
    return ConversionResult(resources, active, findings, _coverage_report(eobs))


def _reduce_active(versions: list[ClaimVersion]) -> ClaimVersion | None:
    from .lifecycle import active_state as _active_state

    return _active_state(versions)


def _coding(code: str, system: str | None) -> dict[str, Any]:
    return _codeable(code, {"system": system} if system else None)


def _index_children(rows, table, header_versions, finding):
    result = {}
    seen = set()
    key_field = "line_number" if table == "medical_line" else "sequence"
    for row in rows:
        claim_id = str(row.get("claim_id") or "")
        versions = header_versions.get(claim_id, set())
        version = canonical_version(row.get("claim_version"))
        ref = f"{table}:{claim_id}:{version}:{row.get(key_field)}"
        if not versions or (version and version not in versions):
            finding(
                "claims.orphan-child",
                ref,
                "claim_id/claim_version",
                "MEDIUM",
                "child has no matching medical header version",
            )
            continue
        if not version:
            if len(versions) != 1:
                finding(
                    "claims.child-version-ambiguous",
                    ref,
                    "claim_version",
                    "HIGH",
                    "child without version has multiple matching headers; bind the source claim version",
                )
                continue
            version = next(iter(versions))
        key = claim_id, version, row.get(key_field)
        if key in seen:
            finding(
                "claims.child-grain-violation",
                ref,
                key_field,
                "HIGH",
                "duplicate sequence in one claim version",
            )
            continue
        seen.add(key)
        result.setdefault((claim_id, version), []).append(row)
    return result


def _int_or(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _sequence(value: Any, finding, ref: str, path: str) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2147483647:
        return value
    finding(
        "claims.invalid-sequence",
        ref,
        path,
        "HIGH",
        f"sequence {value!r} is not a FHIR positiveInt",
    )
    return None


def _period(row, start_field, end_field, finding, ref, *, start_required=False) -> dict[str, str]:
    period = {}
    if row.get(start_field):
        period["start"] = str(row[start_field])
    if row.get(end_field):
        period["end"] = str(row[end_field])
    if start_required and "start" not in period:
        # billablePeriod.start is 1..1 MS (CARIN BB EOB, every profile): a
        # period without a start cannot be mapped, and inventing one is worse
        # than reporting it. QA-D17-001 (v0.0.33): no dates at all used to
        # produce an EOB with no billablePeriod and no finding at exit 0.
        finding(
            PERIOD_START_MISSING_RULE,
            ref,
            start_field,
            "HIGH",
            (
                "period has an end but no start; billablePeriod.start is required"
                if "end" in period
                else f"{start_field} is empty; billablePeriod.start is required"
            ),
        )
        return {}
    if "start" in period and "end" in period and period["end"] < period["start"]:
        finding(
            PERIOD_REVERSED_RULE,
            ref,
            f"{start_field}/{end_field}",
            "HIGH",
            "period end precedes start",
        )
        return {}
    return period


def _contains_service_period(eligibility: dict[str, Any], period: dict[str, str]) -> bool:
    # Both supplied service endpoints must be contained in the mapped coverage.
    # An unknown service period cannot establish which eligibility period applies.
    if not period or not eligibility.get("start_date"):
        return False
    if eligibility.get("start_date") and any(
        date < str(eligibility["start_date"]) for date in period.values()
    ):
        return False
    if eligibility.get("end_date") and any(
        date > str(eligibility["end_date"]) for date in period.values()
    ):
        return False
    return True


def _currency(row: dict[str, Any], finding, ref: str) -> str | None:
    currency = str(row.get("currency") or "").strip().upper()
    if not currency:
        return None
    if re.fullmatch(r"[A-Z]{3}", currency):
        return currency
    finding(
        "claims.currency-unmapped",
        ref,
        "currency",
        "MEDIUM",
        "source currency is not in ISO 4217 code form; raw value retained in source extension",
    )
    return None


def _created(row: dict[str, Any], finding, claim_ref: str) -> dict[str, Any]:
    if row.get("created_date"):
        return {"created": str(row["created_date"])}
    finding(
        "claims.created-missing",
        claim_ref,
        "created",
        "MEDIUM",
        "claim creation date not supplied; created is data-absent",
    )
    return {"_created": _absent()}


def _outcome(row: dict[str, Any], finding, ref: str) -> dict[str, Any]:
    outcome = str(row.get("outcome") or "").lower()
    if outcome in ("queued", "complete", "error", "partial"):
        return {"outcome": outcome}
    finding(
        "claims.outcome-missing" if not outcome else "claims.outcome-unmapped",
        ref,
        "outcome",
        "MEDIUM",
        "claim processing outcome not supplied or unmapped; outcome is data-absent",
    )
    absent = _absent()
    if outcome:
        absent["extension"].append(_source_value("outcome", row["outcome"]))
    return {"_outcome": absent}


def _gender(value: Any, mapping: MappingConfig) -> str | None:
    code = str(value).lower()
    gender = mapping.gender_codes.get(code)
    if gender:
        return gender
    return {
        "f": "female",
        "female": "female",
        "m": "male",
        "male": "male",
        "o": "other",
        "other": "other",
        "u": "unknown",
        "unknown": "unknown",
    }.get(code)


def _source_coding(
    row: dict[str, Any], mapping: MappingConfig, finding, ref: str, path: str
) -> dict[str, Any]:
    system = str(row.get("code_system") or "")
    info = _system_for(system, mapping) if system else None
    value = _codeable(row["code"], info)
    if not info or not info.get("system"):
        finding(
            "claims.code-system-unmapped",
            ref,
            path,
            "MEDIUM",
            f"code system {system!r} was not mapped to a canonical URI",
        )
        if system:
            _preserve_source_fields(value["coding"][0], row, ("code_system",))
    return value


def _item(
    line: dict[str, Any], finding, claim_ref: str, mapping: MappingConfig, currency: str | None
) -> dict[str, Any] | None:
    sequence = _sequence(line.get("line_number"), finding, claim_ref, "item.sequence")
    if sequence is None:
        return None
    if not line.get("code"):
        finding(
            "claims.line-code-missing",
            claim_ref,
            f"item[{sequence}].productOrService",
            "HIGH",
            "line has no code; item skipped",
        )
        return None
    item: dict[str, Any] = {
        "sequence": sequence,
        "productOrService": _source_coding(
            line, mapping, finding, claim_ref, f"item[{sequence}].productOrService"
        ),
    }
    if line.get("service_date"):
        item["servicedDate"] = str(line["service_date"])
    quantity = _money(line.get("quantity"))
    if quantity is not None:
        item["quantity"] = quantity
    net = _money(line.get("charged_amount"), currency)
    if net is not None:
        item["net"] = net
    paid = _money(line.get("paid_amount"), currency)
    if paid is not None:
        item["adjudication"] = [
            {"category": _coding("benefit", ADJUDICATION_SYSTEM), "amount": paid}
        ]
    if line.get("revenue_code"):
        item["revenue"] = _codeable(line["revenue_code"], _system_for("revenue-code", mapping))
    if line.get("place_of_service"):
        item["locationCodeableConcept"] = _codeable(
            line["place_of_service"], _system_for("place-of-service", mapping)
        )
    if line.get("modifiers"):
        # Preserve the exact delimiter-bearing value and separately expose the
        # individual modifier codes. Their system depends on source config.
        _preserve_source_fields(item, line, ("modifiers",))
        codes = [v for v in re.split(r"[,;|\s]+", str(line["modifiers"])) if v]
        if codes:
            item["modifier"] = [
                _codeable(code, mapping.code_systems.get("modifiers")) for code in codes
            ]
    return item


def _diagnoses(diag_rows, finding, claim_ref, mapping) -> list[dict[str, Any]]:
    entries = []
    for diag in sorted(diag_rows, key=lambda row: _int_or(row.get("sequence"), 0)):
        sequence = _sequence(diag.get("sequence"), finding, claim_ref, "diagnosis.sequence")
        if sequence is None:
            continue
        if not diag.get("code"):
            finding(
                "claims.diagnosis-code-missing",
                claim_ref,
                f"diagnosis[{sequence}]",
                "HIGH",
                "diagnosis without code skipped",
            )
            continue
        entry = {
            "sequence": sequence,
            "diagnosisCodeableConcept": _source_coding(
                diag, mapping, finding, claim_ref, f"diagnosis[{sequence}].diagnosisCodeableConcept"
            ),
        }
        dtype = str(diag.get("diagnosis_type") or "").lower()
        if dtype:
            # CARIN BB's Claim Diagnosis Type value set: ``ex-diagnosistype#principal``
            # and the C4BB codes (``secondary``, ``other``); a value it does not
            # define stays source text (QA-D17-005).
            coded = DEFAULT_DIAGNOSIS_TYPES.get(dtype)
            entry["type"] = [
                (
                    _coding(coded["code"], DEFAULT_CODE_SYSTEMS[coded["system"]]["system"])
                    if coded
                    else {"text": str(diag["diagnosis_type"])}
                )
            ]
        entries.append(entry)
    return entries


def _procedures(proc_rows, finding, claim_ref, mapping) -> list[dict[str, Any]]:
    entries = []
    for proc in sorted(proc_rows, key=lambda row: _int_or(row.get("sequence"), 0)):
        sequence = _sequence(proc.get("sequence"), finding, claim_ref, "procedure.sequence")
        if sequence is None:
            continue
        if not proc.get("code"):
            finding(
                "claims.procedure-code-missing",
                claim_ref,
                f"procedure[{sequence}]",
                "HIGH",
                "procedure without code skipped",
            )
            continue
        entry = {
            "sequence": sequence,
            "procedureCodeableConcept": _source_coding(
                proc, mapping, finding, claim_ref, f"procedure[{sequence}].procedureCodeableConcept"
            ),
        }
        if proc.get("date"):
            entry["date"] = str(proc["date"])
        entries.append(entry)
    return entries


def _totals(row: dict[str, Any], currency: str | None) -> list[dict[str, Any]]:
    entries = []
    for field, code, system in (
        ("total_submitted", "submitted", ADJUDICATION_SYSTEM),
        ("total_paid", "benefit", ADJUDICATION_SYSTEM),
        ("patient_paid", "memberliability", CBB_ADJUDICATION_SYSTEM),
    ):
        amount = _money(row.get(field), currency)
        if amount is not None:
            entries.append({"category": _coding(code, system), "amount": amount})
    return entries


def _supporting_info(row, finding, ref) -> list[dict[str, Any]]:
    entries = []
    period = _period(row, "admission_date", "discharge_date", finding, ref)
    if period:
        entries.append(
            {
                "sequence": 1,
                "category": _coding("admissionperiod", CBB_SUPPORTING_INFO_SYSTEM),
                "timingPeriod": period,
            }
        )
    if row.get("days_supply") is not None:
        entries.append(
            {
                "sequence": len(entries) + 1,
                "category": _coding("dayssupply", CBB_SUPPORTING_INFO_SYSTEM),
                "valueQuantity": {
                    "value": row["days_supply"],
                    "system": "http://unitsofmeasure.org",
                    "code": "d",
                    "unit": "days",
                },
            }
        )
    return entries


def _coverage_report(eobs: list[dict[str, Any]]) -> list[CoverageItem]:
    """Summarize actual populated elements without claiming unperformed IG validation."""
    by_target: dict[str, list[dict[str, Any]]] = {}
    for eob in eobs:
        target = next(
            ext["valueCanonical"]
            for ext in eob["extension"]
            if ext["url"] == TARGET_PROFILE_EXTENSION_URL
        )
        by_target.setdefault(target, []).append(eob)
    report = []
    for target, claims in sorted(by_target.items()):
        total = len(claims)
        report.append(
            CoverageItem(
                target,
                "profile-validation",
                "unsupported",
                "Full CARIN profile validation was not performed; target only, required slices and bindings may be unmet",
            )
        )
        for field in (
            "identifier",
            "type",
            "billablePeriod",
            "created",
            "outcome",
            "insurer",
            "provider",
            "insurance",
            "careTeam",
            "supportingInfo",
            "diagnosis",
            "procedure",
            "item",
            "total",
            "payment",
        ):
            count = sum(
                bool(claim.get(field)) and claim.get(field) != _absent() for claim in claims
            )
            report.append(
                CoverageItem(
                    target,
                    field,
                    "mapped" if count == total else "unsupported",
                    f"source value present on {count}/{total} EOBs; profile constraints not evaluated",
                )
            )
        with_coverage = sum(
            any(i.get("coverage") != _absent() for i in claim.get("insurance", []))
            for claim in claims
        )
        report.append(
            CoverageItem(
                target,
                "insurance.coverage",
                "mapped" if with_coverage == total else "unsupported",
                f"coverage reference present on {with_coverage}/{total} EOBs; eligibility confidence reported separately",
            )
        )
        for field in (
            "servicedDate",
            "productOrService",
            "quantity",
            "net",
            "adjudication",
            "locationCodeableConcept",
            "modifier",
            "revenue",
        ):
            items = [item for claim in claims for item in claim.get("item", [])]
            count = sum(bool(item.get(field)) for item in items)
            report.append(
                CoverageItem(
                    target,
                    f"item.{field}",
                    "mapped" if items and count == len(items) else "unsupported",
                    f"source value present on {count}/{len(items)} items; profile constraints not evaluated",
                )
            )
        cancelled = sum(eob["status"] == CANCELLED for eob in claims)
        if cancelled:
            report.append(
                CoverageItem(
                    target,
                    "status",
                    "unsupported",
                    f"{cancelled} cancelled EOBs outside CARIN status constraints; flagged per resource",
                )
            )
    return report


__all__ = [
    "ACTIVE",
    "CANCELLED",
    "CBB_PROFILES",
    "TARGET_PROFILE_EXTENSION_URL",
    "resolve_claim_type",
    "ConversionError",
    "ConversionResult",
    "RESOURCE_ORDER",
    "convert_tables",
]
