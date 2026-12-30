"""Diagnostics over mapped claims rows, before FHIR resource generation.

A conversion can pass the already-fetched, normalized rows so preflight and
conversion examine the same snapshot, including literal bindings and coerced
keys. Source-schema errors are raised during fetch.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .contract import CONTRACT_TABLES, CONTRACT_VERSION, PERIOD_REVERSED_RULE
from .lifecycle import LifecycleError, canonical_version, claim_status, version_discriminator
from .mapping import MappingConfig
from .report import Finding, PreflightReport
from .sources import PreflightError, TableProvider, fetch_tables

_HEADER_TABLES = ("medical_header", "pharmacy_claim")
_MEDICAL_CHILD_TABLES = ("medical_line", "diagnosis", "procedure")


def run_preflight(
    con: Any,
    provider: TableProvider,
    mapping: MappingConfig,
    *,
    rows_by_table: dict[str, list[dict[str, Any]]] | None = None,
) -> PreflightReport:
    """Check normalized rows, reading each mapped table once when needed."""
    if mapping.contract_version != CONTRACT_VERSION:
        raise PreflightError(f"unsupported claims contract version {mapping.contract_version!r}")
    if rows_by_table is None:
        rows_by_table = fetch_tables(con, provider, mapping)
    missing_tables = set(mapping.tables) - set(rows_by_table)
    if missing_tables:
        raise PreflightError(f"mapped tables were not fetched: {sorted(missing_tables)}")
    rows_by_table = {table: rows_by_table[table] for table in sorted(mapping.tables)}
    report = PreflightReport(
        feed=mapping.delivery_id,
        table_counts={table: len(rows) for table, rows in rows_by_table.items()},
    )

    def add(rule: str, table: str, path: str, severity: str, evidence: str) -> None:
        report.findings.append(
            Finding(
                rule=rule,
                feed=mapping.delivery_id,
                resource_ref=table,
                path=path,
                severity=severity,
                evidence=evidence,
                suggested_verification="inspect the mapped source column",
            )
        )

    # Use the same effective version as the converter for header identity and
    # child attachment. An unversioned child belongs to a single header version
    # only when its parent claim has exactly one version in the delivery.
    rules = mapping.lifecycle_rules
    effective_versions: dict[int, str] = {}
    medical_versions: dict[str, set[str]] = defaultdict(set)
    for table in _HEADER_TABLES:
        invalid = 0
        for row in rows_by_table.get(table, []):
            try:
                version = version_discriminator(row, rules)
                claim_status(row, rules)
            except LifecycleError:
                invalid += 1
                continue
            effective_versions[id(row)] = version
            if table == "medical_header" and row.get("claim_id") is not None:
                medical_versions[row["claim_id"]].add(version)
        if invalid:
            add("claims.invalid-version", table, "claim_version", "HIGH",
                f"{invalid} row(s) have invalid lifecycle codes or no usable numeric revision")

    for table in _MEDICAL_CHILD_TABLES:
        invalid = 0
        for row in rows_by_table.get(table, []):
            try:
                version = canonical_version(row.get("claim_version"))
            except LifecycleError:
                invalid += 1
                continue
            if not version:
                versions = medical_versions.get(row.get("claim_id"), set())
                if len(versions) == 1:
                    version = next(iter(versions))
            if version:
                effective_versions[id(row)] = version
        if invalid:
            add("claims.invalid-child-version", table, "claim_version", "HIGH",
                f"{invalid} row(s) have invalid numeric parent versions")

    # Required fields, including literal-bound fields and empty strings that
    # normalized to None, must be populated.
    for table, rows in rows_by_table.items():
        contract_table = CONTRACT_TABLES[table]
        for field in contract_table.required_fields:
            nulls = sum(row.get(field) is None for row in rows)
            if nulls:
                add(
                    "claims.required-field-nulls", table, field, "HIGH",
                    f"{nulls} row(s) have NULL in required field {field!r}",
                )

        # Check normalized grain, including literal keys and derived version
        # identity. Raw CSV/database equality can differ from contract equality.
        counts = Counter(
            tuple(effective_versions.get(id(row)) if key == "claim_version" else row.get(key)
                  for key in contract_table.key)
            for row in rows
        )
        duplicates = sum(count > 1 for count in counts.values())
        if duplicates:
            add(
                "claims.grain-violation", table, "+".join(contract_table.key), "HIGH",
                f"{duplicates} duplicate normalized key(s) violate the declared grain "
                f"({', '.join(contract_table.key)})",
            )

        # FHIR positiveInt sequences cannot represent zero, negative or
        # oversized values. Check source sequence values before they are copied.
        sequence = "line_number" if table == "medical_line" else "sequence"
        if table in _MEDICAL_CHILD_TABLES:
            invalid = sum(
                row.get(sequence) is not None and not 1 <= row[sequence] <= 2147483647
                for row in rows
            )
            if invalid:
                add(
                    "claims.invalid-sequence", table, sequence, "HIGH",
                    f"{invalid} row(s) have a sequence outside the FHIR positiveInt range",
                )

    for table in _MEDICAL_CHILD_TABLES:
        orphan_count = ambiguous_count = 0
        for row in rows_by_table.get(table, []):
            versions = medical_versions.get(row.get("claim_id"), set())
            version = effective_versions.get(id(row))
            if not versions or (version is not None and version not in versions):
                orphan_count += 1
            elif version is None:
                ambiguous_count += 1
        if orphan_count:
            rule = "claims.orphan-lines" if table == "medical_line" else "claims.orphan-children"
            add(
                rule, table, "claim_id", "MEDIUM",
                f"{orphan_count} row(s) reference medical claim versions absent from the header table",
            )
        if ambiguous_count:
            add(
                "claims.ambiguous-child-version", table, "claim_version", "HIGH",
                f"{ambiguous_count} row(s) have no version and refer to multiple header versions",
            )

    # Share exactly the converter's claim-type resolution, including literal
    # bindings and the explicit profile binding for custom payer codes.
    from .convert import resolve_claim_type

    for table in _HEADER_TABLES:
        rows = rows_by_table.get(table, [])
        values = {row.get("claim_type") for row in rows} if table == "medical_header" else (
            {"pharmacy"} if rows else set()
        )
        unmapped = [
            value for value in sorted(values - {None})
            if resolve_claim_type(value, mapping) is None
        ]
        if unmapped:
            add(
                "claims.claim-type-unmapped", table, "claim_type", "HIGH",
                f"claim_type values {unmapped!r} have no coding/profile binding",
            )
    for table, start, end in (
        ("eligibility", "start_date", "end_date"),
        ("medical_header", "from_date", "through_date"),
        ("medical_header", "admission_date", "discharge_date"),
    ):
        reversed_periods = sum(
            row.get(start) is not None and row.get(end) is not None
            and row[start] > row[end]
            for row in rows_by_table.get(table, [])
        )
        if reversed_periods:
            add(
                PERIOD_REVERSED_RULE, table, f"{start}+{end}", "HIGH",
                f"{reversed_periods} row(s) have a period ending before it starts",
            )

    return report


__all__ = ["PreflightError", "run_preflight"]
