"""Read-only PIQI findings and feed-level summaries for a local snapshot."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path

from ..cql.loader.autocoding_extension import AUTOCODING_EXTENSION_URLS, parse_autocoding_extension
from ..sources.base import quote_sql_literal
from ..viewdef.utils import quote_sql_identifier
from .scorecard import evaluate_rubric


@dataclass(frozen=True)
class SourceContext:
    feed: str
    export_id: str
    source_table: str = "resources"


@dataclass(frozen=True)
class Finding:
    finding_id: str
    rule: str
    feed: str
    export_id: str
    patient_id: str | None
    resource: str | None
    field: str
    evidence: str
    owner: str
    action: str
    severity: str = "review"
    rule_version: str = "1"
    autocoding_evidence: str | None = None
    measure_impact: str = "undetermined"


@dataclass(frozen=True)
class Check:
    """An approved feed expectation using DuckDB JSONPaths.

    A reference target opts in to checking relative references against a
    snapshot known to contain that target type.
    """

    rule: str
    resource_type: str
    field: str
    owner: str
    action: str
    allowed: tuple[str, ...] = ()
    when_path: str | None = None
    when_value: str | None = None
    period_end: str | None = None
    alternate_field: str | None = None
    reference_target: str | None = None
    version: str = "1"
    value_type: str | None = None
    allowed_systems: tuple[str, ...] = ()
    coding_path: str | None = None


@dataclass
class QualityReport:
    findings: list[Finding]
    summary: list[dict]


STATUS = Check(
    "observation-status",
    "Observation",
    "$.status",
    "registry",
    "Verify the source result status and the export mapping.",
    (
        "registered",
        "preliminary",
        "final",
        "amended",
        "corrected",
        "cancelled",
        "entered-in-error",
        "unknown",
    ),
)

DEFAULT_CHECKS = (
    STATUS,
    Check(
        "medication-request-intent",
        "MedicationRequest",
        "$.intent",
        "registry",
        "Compare with the source order intent.",
    ),
    Check(
        "encounter-period-order",
        "Encounter",
        "$.period.start",
        "registry",
        "Verify both period bounds against the source encounter.",
        period_end="$.period.end",
    ),
)


def _run_check(connection, table: str, patient_column: str, check: Check) -> tuple[int, int, list]:
    # The source type and JSON paths are bound parameters. Only the quoted
    # physical table identifier is interpolated.
    evidence = "CASE WHEN value IS NULL THEN 'Missing or blank'"
    if check.allowed:
        evidence += """
            WHEN NOT list_contains($allowed::VARCHAR[], value) THEN 'Unexpected value ' || value
        """
    if check.value_type == "quantity":
        evidence += """
            WHEN field_type NOT IN ('DOUBLE', 'BIGINT', 'UBIGINT')
                 THEN 'Expected a numeric quantity value'
        """
    elif check.value_type == "date":
        evidence += r"""
            WHEN NOT (
                regexp_full_match(value, '[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?')
                AND TRY_CAST(CASE length(value)
                    WHEN 4 THEN value || '-01-01' WHEN 7 THEN value || '-01' ELSE value END
                    AS DATE) IS NOT NULL
                OR regexp_full_match(value, '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})')
                AND TRY_CAST(value AS TIMESTAMPTZ) IS NOT NULL
            ) THEN 'Invalid date or dateTime ' || value
        """
    evidence += " END"
    applicable = "TRUE"
    if check.reference_target is not None:
        applicable = """
            value IS NULL OR
            (split_part(value, '/', 1) = $target AND len(string_split(value, '/')) = 2)
        """
        evidence = """
            CASE WHEN value IS NULL THEN 'Missing or blank'
                 WHEN NOT EXISTS (
                     SELECT 1 FROM source_records target WHERE target.resourceType = $target
                     AND target.id = split_part(value, '/', 2)
                     AND (target.patient_id IS NULL OR candidates.patient_id IS NULL
                          OR target.patient_id = candidates.patient_id)
                 ) THEN 'Unresolved reference ' || value
            END
        """
    if check.period_end:
        applicable = """
            TRY_CAST(value AS TIMESTAMPTZ) IS NOT NULL AND TRY_CAST(high AS TIMESTAMPTZ) IS NOT NULL
            AND ((length(value) = 10 AND length(high) = 10)
                 OR (regexp_matches(value, 'T.*(Z|[+-][0-9]{2}:[0-9]{2})$')
                     AND regexp_matches(high, 'T.*(Z|[+-][0-9]{2}:[0-9]{2})$')))
        """
        evidence = """
            CASE WHEN TRY_CAST(value AS TIMESTAMPTZ) > TRY_CAST(high AS TIMESTAMPTZ)
                 THEN value || ' is after ' || high END
        """
    elif check.coding_path:
        evidence = """
            CASE WHEN COALESCE(len(list_filter(TRY_CAST(raw_codings AS JSON[]), coding ->
                NULLIF(trim(json_extract_string(coding, '$.code')), '') IS NOT NULL
                AND (len($allowed::VARCHAR[]) = 0 OR
                     list_contains($allowed::VARCHAR[], json_extract_string(coding, '$.code')))
                AND (len($systems::VARCHAR[]) = 0 OR
                     list_contains($systems::VARCHAR[], json_extract_string(coding, '$.system')))
                AND COALESCE(len(list_filter(
                    TRY_CAST(json_extract(coding, '$.extension') AS JSON[]), extension ->
                    list_contains($autocoding_urls::VARCHAR[], json_extract_string(extension, '$.url'))
                )), 0) = 0
            )), 0) = 0 THEN 'No matching source coding' END
        """

    params = {
        "field": check.field,
        "alternate": check.alternate_field,
        "high": check.period_end,
        "coding": check.coding_path,
        "kind": check.resource_type,
        "when_path": check.when_path,
        "when_value": check.when_value,
        "allowed": list(check.allowed),
        "target": check.reference_target,
        "systems": list(check.allowed_systems),
        "autocoding_urls": list(AUTOCODING_EXTENSION_URLS),
    }
    query = f"""
        WITH source_records AS NOT MATERIALIZED (
            SELECT id, resourceType, resource, {patient_column} AS patient_id FROM {table}
        ), candidates AS (
            SELECT patient_id, id,
                   COALESCE(
                       CASE WHEN NULLIF(trim(json_extract_string(resource, $field)), '') IS NOT NULL
                            THEN json_extract_string(resource, $field) END,
                       NULLIF(trim(json_extract_string(resource, $alternate)), '')
                   ) AS value,
                   json_type(resource, $field) AS field_type,
                   json_extract_string(resource, $high) AS high,
                   json_extract(resource, $coding) AS raw_codings
            FROM source_records
            WHERE resourceType = $kind AND ($when_path IS NULL OR
                  CASE WHEN $when_value IS NULL THEN json_extract_string(resource, $when_path) IS NOT NULL
                       ELSE json_extract_string(resource, $when_path) = $when_value END)
        ), evaluated AS (
            SELECT patient_id, id, raw_codings, ({applicable}) IS TRUE AS assessed,
                   CASE WHEN ({applicable}) IS TRUE THEN ({evidence}) END AS finding
            FROM candidates
        )
        SELECT patient_id, id, finding, raw_codings, count(*) OVER (),
               sum(assessed::INTEGER) OVER ()
        FROM evaluated
        QUALIFY finding IS NOT NULL OR row_number() OVER () = 1
    """
    names = set(re.findall(r"\$([a-z_]+)\b", query))
    rows = connection.execute(query, {name: params[name] for name in names}).fetchall()
    candidates, assessed = rows[0][4:] if rows else (0, 0)
    return candidates, assessed, [row[:4] for row in rows if row[2] is not None]


def _autocoding_evidence(raw_codings: str | list[str] | None) -> str | None:
    if raw_codings is None:
        return None
    codings = (
        [json.loads(item) for item in raw_codings if item is not None]
        if isinstance(raw_codings, list)
        else json.loads(raw_codings)
    )
    if not isinstance(codings, list):
        return None
    evidence = []
    for coding in codings:
        provenance = parse_autocoding_extension(coding)
        if provenance is not None:
            evidence.append(
                {"system": coding.get("system"), "code": coding.get("code"), **provenance}
            )
    return (
        json.dumps(
            sorted(evidence, key=lambda item: json.dumps(item, sort_keys=True)), sort_keys=True
        )
        if evidence
        else None
    )


def build_quality_report(
    connection,
    rubric,
    source_context: SourceContext,
    *,
    checks: tuple[Check, ...] = DEFAULT_CHECKS,
    dedup_linkage: Iterable[dict] = (),
    measure_impacts: Mapping[str, dict] | None = None,
) -> QualityReport:
    """Assess a warehouse snapshot and return findings with evaluable counts.

    A rubric is optional. Each configured check reports its own coverage;
    rubric failures carry no inferred denominator.
    """
    source = source_context
    table = quote_sql_identifier(source.source_table)
    columns = {
        column[0].lower()
        for column in connection.execute(f"SELECT * FROM {table} LIMIT 0").description
    }
    patient_column = "patient_id" if "patient_id" in columns else "patient_ref"
    findings = {}
    coverage = {}
    versions = {}

    def record(rule, patient, resource, field, evidence, owner, action, autocoding=None):
        # The PIQI issue API can return more than one detail for the same
        # element and criterion. Preserve each distinct assessment message.
        version = versions.get(rule, "1")
        identity = (source.feed, rule, version, patient, resource, field)
        if rule.startswith("piqi/"):
            identity += (evidence,)
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        findings[key] = Finding(
            key,
            rule,
            source.feed,
            source.export_id,
            patient,
            resource,
            field,
            evidence,
            owner,
            action,
            rule_version=version,
            autocoding_evidence=autocoding,
        )

    for check in checks:
        if check.rule in coverage:
            raise ValueError(f"Duplicate reporting rule {check.rule!r}")
        versions[check.rule] = check.version
        candidates, assessed, failures = _run_check(connection, table, patient_column, check)
        coverage[check.rule] = (candidates, assessed)
        for patient, rid, evidence, raw_codings in failures:
            autocoding = _autocoding_evidence(raw_codings)
            field = f"{check.field}, {check.period_end}" if check.period_end else check.field
            record(
                check.rule,
                patient,
                f"{check.resource_type}/{rid}" if rid else None,
                field,
                evidence,
                check.owner,
                check.action,
                autocoding,
            )

    clusters = []
    for linkage in dedup_linkage:
        if linkage.get("resourceType") != "Linkage" or linkage.get("active") is not True:
            continue
        members = sorted(
            {
                item["resource"]["reference"]
                for item in linkage.get("item", [])
                if item.get("resource", {}).get("reference")
            }
        )
        if len(members) > 1:
            clusters.append((linkage["id"], members))

    if clusters:
        refs = sorted({ref for _, members in clusters for ref in members})
        linked_patients = defaultdict(set)
        for ref, patient in connection.execute(
            f"""
            SELECT resourceType || '/' || id, {patient_column}
            FROM {table}
            WHERE resourceType || '/' || id IN (SELECT unnest(?::VARCHAR[]))
        """,
            [refs],
        ).fetchall():
            if patient:
                linked_patients[ref].add(patient)
        for rid, members in clusters:
            patients = set().union(*(linked_patients[ref] for ref in members))
            patient = next(iter(patients)) if len(patients) == 1 else None
            record(
                "duplicate-event",
                patient,
                f"Linkage/{rid}",
                "item",
                ", ".join(members),
                "registry",
                "Review the linked records and the upstream duplicate feed.",
            )

    if rubric is not None:
        scorecard = evaluate_rubric(
            connection, rubric, source_table=source.source_table, verbose=True
        )
        for issue in scorecard.issues:
            rule = f"piqi/{issue.data_class}/{issue.entity}/{issue.sam_mnemonic}"
            record(
                rule,
                issue.patient_id,
                issue.element_id,
                issue.entity,
                issue.detail or "Review the PIQI finding",
                "registry",
                "Verify the flagged field against the source export.",
            )

    ordered = sorted(
        findings.values(), key=lambda row: (row.rule, row.patient_id or "", row.finding_id)
    )
    if measure_impacts is not None:
        ordered = [
            replace(
                finding,
                measure_impact=json.dumps(
                    measure_impacts[finding.finding_id],
                    sort_keys=True,
                ),
            )
            if finding.finding_id in measure_impacts
            else finding
            for finding in ordered
        ]
    grouped = defaultdict(list)
    for finding in ordered:
        grouped[finding.rule].append(finding)
    summary = []
    for rule in sorted(coverage.keys() | grouped.keys()):
        candidates, assessed = coverage.get(rule, (None, None))
        summary.append(
            {
                "feed": source.feed,
                "export_id": source.export_id,
                "rule": rule,
                "rule_version": versions.get(rule, "1"),
                "assessment": (
                    "external findings"
                    if assessed is None
                    else "assessed"
                    if assessed
                    else "unavailable"
                ),
                "assessed_records": assessed,
                "skipped_records": candidates - assessed if candidates is not None else None,
                "findings": len(grouped[rule]),
                "patients": len({r.patient_id for r in grouped[rule] if r.patient_id}),
            }
        )
    return QualityReport(ordered, summary)


def write_quality_report(report: QualityReport, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "findings.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(Finding.__dataclass_fields__))
        writer.writeheader()
        for finding in report.findings:
            # Protect spreadsheet users from formula interpretation of source strings.
            writer.writerow(
                {
                    key: "'" + value
                    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@"))
                    else value
                    for key, value in vars(finding).items()
                }
            )
    headings = (
        "feed",
        "export_id",
        "rule",
        "rule_version",
        "assessment",
        "assessed_records",
        "skipped_records",
        "findings",
        "patients",
    )
    header = "".join(f"<th>{escape(key.replace('_', ' ').title())}</th>" for key in headings)
    body = []
    for group in report.summary:
        cells = "".join(
            f"<td>{escape(str(group[key]) if group[key] is not None else 'Unavailable')}</td>"
            for key in headings
        )
        body.append(f"<tr>{cells}</tr>")
    (directory / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        "<title>Data quality report</title><h1>Data quality report</h1>"
        '<p><a href="findings.csv">Download finding details</a></p>'
        f"<table><thead><tr>{header}</tr></thead><tbody>{''.join(body)}</tbody></table></html>",
        encoding="utf-8",
    )


def main() -> None:
    import duckdb

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--feed", required=True)
    parser.add_argument("--export-id", required=True)
    parser.add_argument("--source-table", default="resources")
    parser.add_argument("--rubric")
    parser.add_argument("--dedup-linkage", type=Path, help="JSON array from the dedup run")
    parser.add_argument(
        "--measure-impacts",
        type=Path,
        help="Replay results keyed by finding ID",
    )
    parser.add_argument(
        "--mammography-shadow",
        action="store_true",
        help="Write experimental note evidence",
    )
    parser.add_argument("--checks", type=Path, help="JSON list of feed checks; replaces defaults")
    args = parser.parse_args()
    config = {"allow_unsigned_extensions": "true"} if args.rubric else {}
    database = ":memory:" if args.rubric else str(args.database)
    with duckdb.connect(database, read_only=not args.rubric, config=config) as connection:
        if args.rubric:
            from .. import register

            # The SQLQuery runner materializes views in its current catalog.
            # Give it writable scratch space and attach the source read-only.
            snapshot = quote_sql_literal(str(args.database.resolve(strict=True)))
            connection.execute(f"ATTACH {snapshot} AS report_snapshot (READ_ONLY)")
            table = quote_sql_identifier(args.source_table)
            connection.execute(f"CREATE VIEW {table} AS SELECT * FROM report_snapshot.main.{table}")
            register(connection)
        report = build_quality_report(
            connection,
            args.rubric,
            SourceContext(args.feed, args.export_id, args.source_table),
            checks=tuple(
                Check(**rule) for rule in json.loads(args.checks.read_text(encoding="utf-8"))
            )
            if args.checks
            else DEFAULT_CHECKS,
            dedup_linkage=json.loads(args.dedup_linkage.read_text(encoding="utf-8"))
            if args.dedup_linkage
            else (),
            measure_impacts=json.loads(args.measure_impacts.read_text(encoding="utf-8"))
            if args.measure_impacts
            else None,
        )
        write_quality_report(report, args.output)
        if args.mammography_shadow:
            from .reporting_notes import write_mammography_shadow

            write_mammography_shadow(
                connection,
                args.source_table,
                args.output / "mammography-shadow.ndjson",
            )


if __name__ == "__main__":
    main()
