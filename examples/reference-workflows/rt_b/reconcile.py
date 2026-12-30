"""Reconciliation and independent expectation rules for the RT-B reference workflow.

Everything here is pure: it takes rows and resources and returns tables. It never
reads files, talks to DuckDB, or builds a FHIR resource. The rules are written from
the source contract and the published FHIR shape, not from the converter's code, so
that a converter regression shows up as a disagreement.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from typing import Any

PROVENANCE_URL = "https://fhir4ds.org/StructureDefinition/claims-mapping-provenance"

# Spellings the public lifecycle treats as "cancelled", restated here from the
# contract's documentation so the expectation does not import the rule it checks.
CANCEL_TRUE = frozenset({"1", "true", "y", "yes", "void", "canceled", "cancelled"})

_SOURCE_RECORD = re.compile(r"^(?P<table>[a-z_]+):(?P<rest>.*)$", re.DOTALL)


def provenance(resource: dict[str, Any]) -> list[dict[str, Any]]:
    """Every provenance entry, across all provenance extensions.

    A re-delivery prepends a second provenance block to a resource, so there can
    be more than one; the newest comes first.
    """
    entries: list[dict[str, Any]] = []
    for ext in resource.get("extension", []):
        if ext.get("url") == PROVENANCE_URL:
            entries.extend(ext.get("extension", []))
    return entries


def _provenance_value(resource: dict[str, Any], name: str) -> str | None:
    for ext in provenance(resource):
        if ext.get("url") == name:
            return ext.get("valueString")
    return None


def claim_identity(resource: dict[str, Any]) -> tuple[str, str] | None:
    """``(claim_id, claim_version)`` as recorded on an ExplanationOfBenefit."""
    claim_id = _provenance_value(resource, "claim-id")
    if claim_id is None:
        return None
    return claim_id, str(_provenance_value(resource, "claim-version") or "0")


# The identifier system the crosswalk is defined on. The claims contract carries
# the source beneficiary id as the Patient's ONE identifier that names no system
# (``fhir4ds/claims/convert.py``); identifiers that name a system (MBI, HICN) are
# other names for the patient and never the crosswalk key.
BENEFICIARY_IDENTIFIER_SYSTEM = None


def beneficiary_identifiers(patient: dict[str, Any]) -> list[str]:
    """Every identifier value in the declared beneficiary system, without repeats."""
    return sorted(
        {
            identifier["value"]
            for identifier in patient.get("identifier") or []
            if identifier.get("system", BENEFICIARY_IDENTIFIER_SYSTEM) == BENEFICIARY_IDENTIFIER_SYSTEM
            and identifier.get("value")
        }
    )


def beneficiary_id(patient: dict[str, Any]) -> str | None:
    """The source beneficiary id a claims-derived Patient carries as its identifier.

    ``None`` when the Patient carries no such identifier, or more than one: an
    ambiguous patient has no single source identity to test evidence against.
    """
    values = beneficiary_identifiers(patient)
    return values[0] if len(values) == 1 else None


def source_record_keys(resource: dict[str, Any]) -> list[tuple[str, str]]:
    """``(table, key)`` for every source row a resource says it was built from."""
    joined = _provenance_value(resource, "source-record-ids")
    if not joined:
        return []
    keys: list[tuple[str, str]] = []
    for part in joined.split(","):
        match = _SOURCE_RECORD.match(part.strip())
        if match:
            keys.append((match["table"], match["rest"]))
    return keys


def expected_active_state(
    header_rows: Iterable[dict[str, Any]],
) -> dict[str, tuple[int, bool]]:
    """Current claim state computed from the delivered header rows alone.

    For each claim the active version is the highest numeric version delivered,
    and it is cancelled when that version's cancel flag is set. A missing version
    is version 0.
    """
    state: dict[str, tuple[int, bool]] = {}
    for row in header_rows:
        claim_id = str(row["claim_id"])
        version = int(str(row.get("claim_version") or "0"))
        flag = str(row.get("cancel_flag") or "").strip().lower()
        current = state.get(claim_id)
        if current is None or version > current[0]:
            state[claim_id] = (version, flag in CANCEL_TRUE)
    return state


def state_from_resources(
    resources: Iterable[dict[str, Any]],
) -> dict[str, tuple[int, str, str]]:
    """Active state read back from ExplanationOfBenefit resources.

    Returns ``claim_id -> (version, resource_id, status)`` for the highest version
    present per claim. Resources are never deleted by a later delivery, so the
    highest version present is the current one.
    """
    state: dict[str, tuple[int, str, str]] = {}
    for resource in resources:
        if resource.get("resourceType") != "ExplanationOfBenefit":
            continue
        identity = claim_identity(resource)
        if identity is None:
            continue
        claim_id, version_text = identity
        version = int(version_text)
        current = state.get(claim_id)
        if current is None or version > current[0]:
            state[claim_id] = (version, resource["id"], str(resource.get("status")))
    return state


def compare_active_state(
    expected: dict[str, tuple[int, bool]],
    actual: dict[str, tuple[int, str, str]],
) -> list[dict[str, Any]]:
    """One row per disagreement between expected and observed current claim state."""
    rows: list[dict[str, Any]] = []
    for claim_id in sorted(set(expected) | set(actual)):
        want = expected.get(claim_id)
        have = actual.get(claim_id)
        want_status = None if want is None else ("cancelled" if want[1] else "active")
        have_status = None if have is None else ("cancelled" if have[2] == "cancelled" else "active")
        want_version = None if want is None else want[0]
        have_version = None if have is None else have[0]
        if (want_version, want_status) != (have_version, have_status):
            rows.append(
                {
                    "claim_id": claim_id,
                    "expected_version": want_version,
                    "actual_version": have_version,
                    "expected_status": want_status,
                    "actual_status": have_status,
                }
            )
    return rows


def _count(resources: list[dict[str, Any]], kind: str) -> int:
    return sum(1 for r in resources if r.get("resourceType") == kind)


RECONCILED_TABLES = ("beneficiary", "medical_header", "medical_line", "diagnosis", "payer", "eligibility")


def reconciliation_table(
    contract_counts: dict[str, int], resources: list[dict[str, Any]], accepted: bool
) -> list[dict[str, int | str]]:
    """Source rows against emitted resources, per contract table.

    ``lost`` is source rows that became no part of a resource; ``duplicated`` is
    resources beyond the source rows. ``unaccounted`` is their sum and must be
    zero for an accepted delivery. When preflight refused the delivery every row
    is ``refused`` and nothing may have been emitted.

    Coverage is the one table that may legitimately exceed its source rows: a
    claim can name a plan the eligibility table does not, and the converter
    reports that case as an inferred-insurance finding. The excess is reported
    as ``extra`` and not counted against the run.
    """
    eobs = [r for r in resources if r.get("resourceType") == "ExplanationOfBenefit"]
    emitted = {
        "beneficiary": _count(resources, "Patient"),
        "medical_header": len(eobs),
        "medical_line": sum(len(r.get("item") or []) for r in eobs),
        "diagnosis": sum(len(r.get("diagnosis") or []) for r in eobs),
        "payer": _count(resources, "Organization"),
        "eligibility": _count(resources, "Coverage"),
    }
    rows: list[dict[str, int | str]] = []
    for table in RECONCILED_TABLES:
        source = contract_counts.get(table, 0)
        got = emitted[table] if accepted else 0
        lost = max(source - got, 0)
        extra = max(got - source, 0)
        duplicated = 0 if table == "eligibility" else extra
        rows.append(
            {
                "table": table,
                "source_rows": source,
                "refused": 0 if accepted else source,
                "emitted": got,
                "lost": lost,
                "duplicated": duplicated,
                "extra": extra,
                "unaccounted": lost + duplicated,
            }
        )
    return rows


def patient_isolation_violations(
    resources: list[dict[str, Any]], claim_beneficiary: dict[str, str]
) -> list[dict[str, str]]:
    """Every ExplanationOfBenefit whose patient is not the patient of its own claim.

    ``claim_beneficiary`` maps a claim id to the beneficiary on the delivered
    header row. Each beneficiary is carried as the identifier of exactly one
    Patient, so the test is: the EOB's patient reference resolves to the Patient
    whose identifier is the claim's beneficiary. A violation means evidence
    moved across patients.
    """
    patient_by_identifier = {
        beneficiary_id(r): r["id"] for r in resources if r.get("resourceType") == "Patient"
    }
    violations: list[dict[str, str]] = []
    for resource in resources:
        if resource.get("resourceType") != "ExplanationOfBenefit":
            continue
        identity = claim_identity(resource)
        if identity is None:
            continue
        claim_id = identity[0]
        beneficiary = claim_beneficiary.get(claim_id)
        expected_patient = patient_by_identifier.get(beneficiary or "")
        reference = ((resource.get("patient") or {}).get("reference") or "").split("/")[-1]
        if beneficiary is None or expected_patient is None or reference != expected_patient:
            violations.append(
                {
                    "resource_id": resource.get("id", ""),
                    "claim_id": claim_id,
                    "claim_beneficiary": str(beneficiary),
                    "expected_patient": str(expected_patient),
                    "actual_patient": reference,
                }
            )
    return violations


def version_isolation_violations(resources: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Child rows attached to the wrong claim version.

    Every source record an EOB cites must carry that EOB's own claim id and
    version, so a revised claim cannot inherit lines or diagnoses from another
    version.
    """
    violations: list[dict[str, str]] = []
    for resource in resources:
        if resource.get("resourceType") != "ExplanationOfBenefit":
            continue
        identity = claim_identity(resource)
        if identity is None:
            continue
        claim_id, version = identity
        for table, rest in source_record_keys(resource):
            parts = rest.split(":")
            if len(parts) >= 2 and (parts[0] != claim_id or parts[1] != version):
                violations.append(
                    {"resource_id": resource.get("id", ""), "table": table, "source_record": rest, "eob": f"{claim_id}:{version}"}
                )
    return violations


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def normalized_digest(resources: Iterable[dict[str, Any]]) -> str:
    """Content digest over resources, independent of file order and byte layout."""
    payload = "\n".join(sorted(canonical_json(r) for r in resources))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def content_digest(resources: Iterable[dict[str, Any]]) -> str:
    """Digest over the clinical and financial content of the resources.

    Provenance extensions are removed first. A later delivery of unchanged data
    appends its own provenance block to every resource, so full bytes legitimately
    differ while the content must not. Which deliveries produced a resource is
    reported separately by ``provenance_deliveries``.
    """
    stripped = []
    for resource in resources:
        copy_ = json.loads(canonical_json(resource))
        copy_["extension"] = [e for e in copy_.get("extension", []) if e.get("url") != PROVENANCE_URL]
        if not copy_["extension"]:
            del copy_["extension"]
        stripped.append(copy_)
    return normalized_digest(stripped)


def provenance_deliveries(resources: Iterable[dict[str, Any]]) -> dict[str, list[str]]:
    """``resource id -> the delivery ids its provenance records`` (empty when none)."""
    out: dict[str, list[str]] = {}
    for resource in resources:
        ids = sorted(
            ext.get("valueString")
            for ext in provenance(resource)
            if ext.get("url") == "delivery-id"
        )
        out[resource["id"]] = [i for i in ids if i]
    return out


#: The three amounts of a claim version (submitted, paid, patient's share). An amount
#: the source does not carry is ``None``: unavailable, never a zero (ADR 0016).
Amounts = tuple[float | None, float | None, float | None, bool]


def _amount(value: Any) -> float | None:
    """A source amount as a float, or None when the source does not carry one."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return float(value)


def expected_versions(header_rows: Iterable[dict[str, Any]]) -> dict[tuple[str, str], Amounts]:
    """Amounts and cancellation per delivered claim version, from the header rows alone.

    A NULL amount column stays ``None``; it is not decided to ``0.0``.
    """
    out: dict[tuple[str, str], Amounts] = {}
    for row in header_rows:
        flag = str(row.get("cancel_flag") or "").strip().lower()
        out[(str(row["claim_id"]), str(row.get("claim_version") or "0"))] = (
            _amount(row.get("total_submitted")),
            _amount(row.get("total_paid")),
            _amount(row.get("patient_paid")),
            flag in CANCEL_TRUE,
        )
    return out


def observed_versions(resources: Iterable[dict[str, Any]]) -> dict[tuple[str, str], Amounts]:
    """The same per claim version, read from the ExplanationOfBenefit content.

    On the resource the submitted charge is the ``submitted`` total, the payment
    is ``payment.amount``, and the patient's share is the ``memberliability``
    total. Provenance is used only to name the version, never for the values.
    A total or payment the resource omits stays ``None``; it is not decided to
    ``0.0``.
    """
    out: dict[tuple[str, str], Amounts] = {}
    for resource in resources:
        if resource.get("resourceType") != "ExplanationOfBenefit":
            continue
        identity = claim_identity(resource)
        if identity is None:
            continue
        totals = {
            t["category"]["coding"][0]["code"]: float(t["amount"]["value"])
            for t in resource.get("total", [])
            if t.get("category", {}).get("coding") and t.get("amount", {}).get("value") is not None
        }
        out[identity] = (
            totals.get("submitted"),
            _amount((resource.get("payment") or {}).get("amount", {}).get("value")),
            totals.get("memberliability"),
            resource.get("status") == "cancelled",
        )
    return out


def _same_amount(want: float | None, have: float | None) -> bool:
    """Equal only when both sides know the amount (within half a cent), or both do not."""
    if want is None or have is None:
        return want is None and have is None
    return abs(want - have) < 0.005


def compare_versions(
    expected: dict[tuple[str, str], Amounts],
    observed: dict[tuple[str, str], Amounts],
) -> list[dict[str, Any]]:
    """One row per claim version whose content differs, or that is missing or extra.

    An amount known on one side and unknown on the other is a disagreement: an
    absent amount is never equal to a zero (ADR 0016).
    """
    rows: list[dict[str, Any]] = []
    for key in sorted(set(expected) | set(observed)):
        want, have = expected.get(key), observed.get(key)
        same = (
            want is not None
            and have is not None
            and all(_same_amount(a, b) for a, b in zip(want[:3], have[:3], strict=True))
            and want[3] == have[3]
        )
        if not same:
            rows.append({"claim_id": key[0], "version": key[1], "expected": want, "actual": have})
    return rows


def state_digest(active_state_rows: Iterable[Any]) -> str:
    """Digest over ``claims_active_state`` rows, order independent."""
    payload = "\n".join(sorted(canonical_json([str(v) for v in row]) for row in active_state_rows))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

