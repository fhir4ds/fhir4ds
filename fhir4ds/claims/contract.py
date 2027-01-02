"""Versioned common tabular claims input contract (AMUX-314).

Pure dataclasses: no duckdb, no I/O, no network. This module is the single
source of truth for the logical claims tables every input source must
produce before FHIR generation (`docs: FEATURE_CLAIMS_TO_FHIR_INGESTION` §4.2).
"""

from __future__ import annotations

from dataclasses import dataclass

CONTRACT_VERSION = "0.1"

# Type vocabulary for contract fields.
FIELD_TYPES = ("string", "date", "decimal", "integer", "boolean")


@dataclass(frozen=True)
class ContractField:
    """One field of the claims input contract."""

    name: str
    type: str
    required: bool = True
    description: str = ""

    def __post_init__(self) -> None:
        if self.type not in FIELD_TYPES:
            raise ValueError(
                f"Contract field {self.name!r} has unknown type {self.type!r}; "
                f"expected one of {FIELD_TYPES}"
            )


@dataclass(frozen=True)
class ContractTable:
    """One logical table of the claims input contract.

    ``key`` is the grain: the set of fields whose combination must be unique
    (checked at preflight). ``lifecycle_fields`` name the columns the claim
    lifecycle rules consume (adjustment/cancellation/version).
    """

    name: str
    key: tuple[str, ...]
    fields: tuple[ContractField, ...]

    def field(self, name: str) -> ContractField | None:
        for f in self.fields:
            if f.name == name:
                return f
        return None

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields)

    @property
    def required_fields(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields if f.required)


def _t(
    name: str,
    key: tuple[str, ...],
    fields: list[tuple[str, str, bool, str]],
) -> ContractTable:
    return ContractTable(
        name=name,
        key=key,
        fields=tuple(ContractField(n, t, r, d) for n, t, r, d in fields),
    )


BENEFICIARY = _t(
    "beneficiary",
    ("beneficiary_id",),
    [
        ("beneficiary_id", "string", True, "stable internal beneficiary identifier"),
        ("mbi", "string", False, "Medicare Beneficiary Identifier"),
        ("hic", "string", False, "legacy Health Insurance Claim number"),
        ("birth_date", "date", False, "beneficiary date of birth"),
        ("gender", "string", False, "administrative gender code"),
        ("death_date", "date", False, "beneficiary date of death"),
    ],
)

ELIGIBILITY = _t(
    "eligibility",
    ("beneficiary_id", "plan_id", "payer_id", "start_date"),
    [
        ("beneficiary_id", "string", True, "beneficiary of the coverage"),
        ("plan_id", "string", True, "plan identifier"),
        ("payer_id", "string", True, "issuing payer"),
        ("payer_name", "string", False, "payer display name"),
        ("start_date", "date", False, "coverage start"),
        ("end_date", "date", False, "coverage end"),
    ],
)

MEDICAL_HEADER = _t(
    "medical_header",
    ("claim_id", "claim_version"),
    [
        ("claim_id", "string", True, "source claim identifier"),
        ("claim_version", "string", False, "source claim version / adjustment number"),
        (
            "adjustment_indicator",
            "string",
            False,
            "original / adjustment / cancellation indicator",
        ),
        ("final_action", "string", False, "final-action flag (CCLF DDE lifecycle)"),
        ("cancel_flag", "string", False, "cancellation flag"),
        ("beneficiary_id", "string", True, "claimant"),
        (
            "claim_type",
            "string",
            True,
            "professional | institutional | pharmacy",
        ),
        ("from_date", "date", False, "service period start"),
        ("through_date", "date", False, "service period end"),
        ("admission_date", "date", False, "institutional admission"),
        ("discharge_date", "date", False, "institutional discharge"),
        ("billing_provider_npi", "string", False, "billing provider NPI"),
        ("rendering_provider_npi", "string", False, "rendering provider NPI"),
        ("facility_provider_npi", "string", False, "facility provider NPI"),
        ("payer_id", "string", False, "payer organization"),
        ("plan_id", "string", False, "plan identifier if supplied on the claim"),
        ("created_date", "date", False, "date claim was created"),
        ("outcome", "string", False, "FHIR remittance outcome code"),
        ("currency", "string", False, "ISO 4217 currency code"),
        ("total_submitted", "decimal", False, "total submitted charge"),
        ("total_paid", "decimal", False, "total adjudicated payment"),
        ("patient_paid", "decimal", False, "patient responsibility amount"),
    ],
)

MEDICAL_LINE = _t(
    "medical_line",
    ("claim_id", "claim_version", "line_number"),
    [
        ("claim_id", "string", True, "parent claim"),
        ("claim_version", "string", False, "source version of the parent claim"),
        ("line_number", "integer", True, "line sequence within the claim"),
        ("code", "string", True, "line code (CPT/HCPCS/revenue)"),
        ("code_system", "string", False, "code system for the line code"),
        ("modifiers", "string", False, "modifier codes, delimited"),
        ("service_date", "date", False, "line service date"),
        ("quantity", "decimal", False, "service quantity"),
        ("charged_amount", "decimal", False, "line charge"),
        ("paid_amount", "decimal", False, "line payment"),
        ("rendering_provider_npi", "string", False, "line rendering provider"),
        ("place_of_service", "string", False, "place of service code"),
        ("revenue_code", "string", False, "institutional revenue code"),
    ],
)

DIAGNOSIS = _t(
    "diagnosis",
    ("claim_id", "claim_version", "sequence"),
    [
        ("claim_id", "string", True, "parent claim"),
        ("claim_version", "string", False, "source version of the parent claim"),
        ("sequence", "integer", True, "diagnosis sequence (1 = principal)"),
        ("code", "string", True, "ICD diagnosis code"),
        ("code_system", "string", False, "ICD-10-CM or ICD-10-PCS"),
        ("diagnosis_type", "string", False, "principal | secondary | other"),
    ],
)

PROCEDURE = _t(
    "procedure",
    ("claim_id", "claim_version", "sequence"),
    [
        ("claim_id", "string", True, "parent claim"),
        ("claim_version", "string", False, "source version of the parent claim"),
        ("sequence", "integer", True, "procedure sequence"),
        ("code", "string", True, "procedure code"),
        ("code_system", "string", False, "code system"),
        ("date", "date", False, "procedure date"),
    ],
)

PHARMACY_CLAIM = _t(
    "pharmacy_claim",
    ("claim_id", "claim_version"),
    [
        ("claim_id", "string", True, "source pharmacy claim identifier"),
        ("claim_version", "string", False, "source claim version"),
        ("adjustment_indicator", "string", False, "adjustment indicator"),
        ("final_action", "string", False, "final-action flag"),
        ("cancel_flag", "string", False, "cancellation flag"),
        ("beneficiary_id", "string", True, "claimant"),
        ("fill_date", "date", False, "dispense date"),
        ("ndc", "string", True, "National Drug Code"),
        ("quantity", "decimal", False, "dispensed quantity"),
        ("days_supply", "integer", False, "days supply"),
        ("prescriber_npi", "string", False, "prescriber NPI"),
        ("payer_id", "string", False, "payer organization"),
        ("plan_id", "string", False, "plan identifier if supplied on the claim"),
        ("created_date", "date", False, "date claim was created"),
        ("outcome", "string", False, "FHIR remittance outcome code"),
        ("currency", "string", False, "ISO 4217 currency code"),
        ("total_submitted", "decimal", False, "total submitted charge"),
        ("total_paid", "decimal", False, "total adjudicated payment"),
    ],
)

PROVIDER = _t(
    "provider",
    ("npi",),
    [
        ("npi", "string", True, "National Provider Identifier"),
        ("name", "string", False, "provider display name"),
        ("organization_name", "string", False, "affiliated organization"),
        ("role", "string", False, "provider role"),
        ("entity_type", "string", False, "Practitioner or Organization if established by source"),
    ],
)

PAYER = _t(
    "payer",
    ("payer_id",),
    [
        ("payer_id", "string", True, "payer identifier"),
        ("name", "string", False, "payer display name"),
    ],
)

CONTRACT_TABLES: dict[str, ContractTable] = {
    t.name: t
    for t in (
        BENEFICIARY,
        ELIGIBILITY,
        MEDICAL_HEADER,
        MEDICAL_LINE,
        DIAGNOSIS,
        PROCEDURE,
        PHARMACY_CLAIM,
        PROVIDER,
        PAYER,
    )
}

# Optional tables: sources without provider/payer detail tables still convert
# (Organization/Practitioner then come from NPI/payer ids on the claims).
OPTIONAL_TABLES: frozenset[str] = frozenset(
    {"provider", "payer", "diagnosis", "procedure", "eligibility"}
)


def get_table(name: str) -> ContractTable:
    """The contract table named ``name``.

    Raises:
        ValueError: no contract table of that name (the valid names are listed).
    """
    try:
        return CONTRACT_TABLES[name]
    except KeyError:
        raise ValueError(
            f"Unknown contract table {name!r}; valid tables: " f"{sorted(CONTRACT_TABLES)}"
        ) from None


#: One defect, one rule id: preflight and conversion report a period that ends
#: before it starts under the same id.
PERIOD_REVERSED_RULE = "claims.period-reversed"
#: CARIN BB ExplanationOfBenefit.billablePeriod.start is 1..1 MS (v2.0.0):
#: a medical header that carries only ``through_date`` has no start to map.
PERIOD_START_MISSING_RULE = "claims.period-start-missing"
#: an NPI is ten digits (CMS NPI final rule); a value of another shape is carried
#: as authored and flagged, never silently emitted as a resolvable ``us-npi``.
NPI_INVALID_RULE = "claims.invalid-npi"


__all__ = [
    "CONTRACT_TABLES",
    "CONTRACT_VERSION",
    "PERIOD_REVERSED_RULE",
    "PERIOD_START_MISSING_RULE",
    "NPI_INVALID_RULE",
    "ContractField",
    "ContractTable",
    "OPTIONAL_TABLES",
    "get_table",
]
