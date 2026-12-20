"""Preflight diagnostics for claims ingestion (AMUX-314).

Infrastructure layer: SQL checks over the resolved contract relations,
run BEFORE conversion. Grain violations, required-column nulls, orphan
lines and unmapped claim types become Findings (opportunity-1 shape);
missing columns are typed errors — a feed without its bound columns is not
convertible and must fail fast.
"""

from __future__ import annotations

from typing import Any

from fhir4ds.sources.base import quote_identifier

from .contract import CONTRACT_TABLES
from .convert import DEFAULT_CLAIM_TYPE_CODINGS
from .mapping import MappingConfig
from .report import Finding, PreflightReport
from .sources import PostgresProvider, TableProvider


class PreflightError(ValueError):
    """Typed error for a feed that cannot be converted at all."""


def _columns(con: Any, relation: str) -> list[str]:
    cursor = con.execute(f"SELECT * FROM {relation} LIMIT 0")
    return [d[0] for d in cursor.description]


def run_preflight(
    con: Any,
    provider: TableProvider,
    mapping: MappingConfig,
) -> PreflightReport:
    """Run all preflight checks; never silently passes a broken feed."""
    report = PreflightReport(feed=mapping.delivery_id)
    relations: dict[str, str] = {}
    columns: dict[str, list[str]] = {}

    if isinstance(provider, PostgresProvider):
        provider.attach(con)

    for table in sorted(provider.tables()):
        if table not in mapping.tables:
            continue
        relation = provider.relation_sql(table)
        relations[table] = relation
        columns[table] = _columns(con, relation)
        report.table_counts[table] = int(
            con.execute(f"SELECT count(*) FROM {relation}").fetchone()[0]
        )

    def add(rule: str, ref: str, path: str, severity: str, evidence: str) -> None:
        report.findings.append(
            Finding(
                rule=rule,
                feed=mapping.delivery_id,
                resource_ref=ref,
                path=path,
                severity=severity,
                evidence=evidence,
                suggested_verification="inspect the mapped source column",
            )
        )

    # 1. bound columns must exist
    for table, cols in columns.items():
        for fname, binding in mapping.tables[table].items():
            if binding.column is None:
                continue
            if binding.column not in cols:
                raise PreflightError(
                    f"table {table!r}: bound column {binding.column!r} "
                    f"(field {fname!r}) does not exist; available: {sorted(cols)}"
                )

    # 2. required-field nulls
    for table, cols in columns.items():
        contract_table = CONTRACT_TABLES[table]
        for fname in contract_table.required_fields:
            binding = mapping.tables[table].get(fname)
            if binding is None or binding.column is None:
                continue
            nulls = int(
                con.execute(
                    f"SELECT count(*) FROM {relations[table]} WHERE "
                    f"{quote_identifier(binding.column)} IS NULL"
                ).fetchone()[0]
            )
            if nulls:
                add(
                    "claims.required-field-nulls",
                    table,
                    fname,
                    "HIGH",
                    f"{nulls} row(s) have NULL in required field {fname!r} "
                    f"(column {binding.column!r})",
                )

    # 3. grain uniqueness
    for table, relation in relations.items():
        key_columns = [
            mapping.tables[table][k].column
            for k in CONTRACT_TABLES[table].key
            if k in mapping.tables[table]
            and mapping.tables[table][k].column is not None
        ]
        if not key_columns:
            continue
        key_sql = ", ".join(quote_identifier(c) for c in key_columns)
        dupes = con.execute(
            f"SELECT {key_sql}, count(*) AS n FROM {relation} "
            f"GROUP BY {key_sql} HAVING count(*) > 1 ORDER BY n DESC LIMIT 5"
        ).fetchall()
        if dupes:
            add(
                "claims.grain-violation",
                table,
                "+".join(key_columns),
                "HIGH",
                f"grain ({', '.join(key_columns)}) violated by e.g. "
                f"{[tuple(str(v) for v in row[:-1]) for row in dupes]}; "
                "version columns must separate claim versions",
            )

    # 4. orphan claim children
    if "medical_line" in relations and ("medical_header" in relations or "pharmacy_claim" in relations):
        parents = [relations[t] for t in ("medical_header", "pharmacy_claim") if t in relations]
        parent_sql = " UNION ".join(
            f"SELECT {quote_identifier(mapping.tables[t]['claim_id'].column)} FROM {p}"
            for t, p in zip(
                [t for t in ("medical_header", "pharmacy_claim") if t in relations],
                parents,
            )
        )
        orphan_col = quote_identifier(mapping.tables["medical_line"]["claim_id"].column)
        orphans = int(
            con.execute(
                f"SELECT count(*) FROM {relations['medical_line']} WHERE {orphan_col} "
                f"NOT IN ({parent_sql})"
            ).fetchone()[0]
        )
        if orphans:
            add(
                "claims.orphan-lines",
                "medical_line",
                "claim_id",
                "MEDIUM",
                f"{orphans} line row(s) reference claims absent from every header table",
            )

    # 5. claim types must resolve to a coding + profile
    for t in ("medical_header", "pharmacy_claim"):
        if t not in relations:
            continue
        binding = mapping.tables[t].get("claim_type")
        col = binding.column if binding else None
        if t == "pharmacy_claim" and col is None:
            continue  # pharmacy implies the pharmacy profile
        if col is None:
            add(
                "claims.claim-type-unbound",
                t,
                "claim_type",
                "HIGH",
                "no claim_type binding and no claim_type_bindings default; "
                "conversion cannot choose a profile",
            )
            continue
        known = set(DEFAULT_CLAIM_TYPE_CODINGS) | set(mapping.claim_type_codings)
        values = [
            str(v[0])
            for v in con.execute(
                f"SELECT DISTINCT {quote_identifier(col)} FROM {relations[t]} "
                f"WHERE {quote_identifier(col)} IS NOT NULL"
            ).fetchall()
        ]
        for value in values:
            if value.lower() not in known and value not in known:
                add(
                    "claims.claim-type-unmapped",
                    t,
                    "claim_type",
                    "HIGH",
                    f"claim_type value {value!r} has no coding/profile binding",
                )

    return report


__all__ = ["PreflightError", "run_preflight"]
