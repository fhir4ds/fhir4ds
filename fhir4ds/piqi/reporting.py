"""Read-only PIQI findings and feed-level summaries for a local snapshot."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from html import escape
from pathlib import Path
from typing import Any

from ..cql.loader.autocoding_extension import AUTOCODING_EXTENSION_URLS, parse_autocoding_extension
from ..sources.base import quote_sql_literal
from ..viewdef.utils import quote_sql_identifier
from .scorecard import evaluate_rubric
from .view_metadata import rubric_element_scope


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
    #: JSON list of ``{workload, version, requirement_id, kind, relevance}`` for
    #: every requirement of the passed workloads this finding was matched on;
    #: ``None`` when no workload was passed (the CSV column is then empty)
    workloads: str | None = None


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
    #: one row per (workload, requirement) of the "Workload coverage" section
    workload_coverage: list[dict] = field(default_factory=list)
    #: per workload that came with a baseline run: its population flags (the
    #: HTML page says membership is available); empty without one
    workloads_with_flags: list[dict] = field(default_factory=list)
    #: what the report was computed from: the ``SourceContext`` (feed, export
    #: id) and the ONE snapshot the workload assessments name
    #: (``None`` without an assessment). Written to ``findings.json`` as
    #: ``input``, so a consumer can refuse findings of another input (CR-005)
    input_identity: dict[str, Any] = field(default_factory=dict)


#: Relevance of a finding to a workload requirement (a projection, INV-7).
#: ``potential``: the patient has a record of the requirement's resource type,
#: the finding's element equals, is a prefix of, or lies under the
#: requirement's element, and at least one of that patient's records satisfies
#: the requirement ALONE. That is not membership of the workload's population,
#: which only evaluating the measure decides.
RELEVANCE_POTENTIAL = "potential"
#: Whether the patient is IN a population comes only from a baseline run
#: (the `workload` package (`fhir4ds/workload/`, not imported here)) and is a
#: separate field of the ``workloads``
#: projection: ``membership`` = ``{population: in_population|not_in_population}``.
RELEVANCE_IN_POPULATION = "in_population"
RELEVANCE_NOT_IN_POPULATION = "not_in_population"
#: the patient has no record satisfying the requirement alone
RELEVANCE_NO_MATCHING_RECORD = "no_matching_record"
#: the finding names no element a requirement could be matched on
RELEVANCE_UNSCOPED = "unscoped"
#: the assessment could not answer the requirement (an input was unavailable):
#: not measured, which is not "measured, no match"
RELEVANCE_UNAVAILABLE = "unavailable"
RELEVANCE_STATES = (
    RELEVANCE_POTENTIAL,
    RELEVANCE_NO_MATCHING_RECORD,
    RELEVANCE_UNSCOPED,
    RELEVANCE_UNAVAILABLE,
)
COVERAGE_COLUMNS = (
    "feed",
    "export_id",
    "workload",
    "version",
    "kind",
    "resource_type",
    "profile",
    "element",
    "status",
    "assessed_records",
    "unavailable_inputs",
    "matching_records",
    "distinct_patients",
    "potentially_relevant_findings",
)
_ELEMENT_PATH = re.compile(r"[A-Za-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*)*")


@dataclass(frozen=True)
class FindingScope:
    """What a finding is matched on: its resource type and element paths.

    ``element_paths`` is empty when the finding names no element a
    requirement could be matched on (a computed view column, an unknown rule).
    ``resource_types`` is empty for a data class no packaged view serves.
    """

    resource_types: tuple[str, ...]
    element_paths: tuple[str, ...]


def _json_paths_to_elements(field_name: str) -> tuple[str, ...]:
    """``"$.a.b, $.a.c"`` -> ``("a.b", "a.c")``; a field that is not a plain
    JSONPath names no element."""
    return tuple(
        part.strip()[2:]
        for part in field_name.split(",")
        if part.strip().startswith("$.") and _ELEMENT_PATH.match(part.strip()[2:])
    )


def check_scope(check: Check, field_name: str) -> FindingScope:
    """A ``Check`` finding: the check's resource type and the JSONPaths in ``field``."""
    return FindingScope((check.resource_type,), _json_paths_to_elements(field_name))


def rubric_scope(rule: str, entity: str) -> FindingScope:
    """``piqi/<data_class>/<entity>/<mnemonic>``: the data class names the view
    (its resource type), the entity the view column (its element path), both
    from the packaged view metadata."""
    parts = rule.split("/")
    if len(parts) != 4:
        raise ValueError(f"rubric rule {rule!r} is not piqi/<data_class>/<entity>/<mnemonic>")
    resource_types, element_path = rubric_element_scope(parts[1], entity)
    return FindingScope(resource_types, () if element_path is None else (element_path,))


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
    workload_assessments: Sequence[Mapping[str, Any]] = (),
) -> QualityReport:
    """Assess a warehouse snapshot and return findings with evaluable counts.

    A rubric is optional. Each configured check reports its own coverage;
    rubric failures carry no inferred denominator.

    ``workload_assessments`` are the mappings the `workload` package
    (`fhir4ds/workload/`, not imported here) writes with ``assess_workload`` (one per workload). Each finding gains a ``workloads`` projection
    saying, per requirement, whether it may matter to that workload, and the
    report gains its workload-coverage rows. Without them nothing changes: the
    projection is ``None``. ``piqi`` reads the mappings duck-typed and imports
    nothing from the `workload` package (`fhir4ds/workload/`, not imported here).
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
    checks_by_rule = {check.rule: check for check in checks}
    rubric_rules: set[str] = set()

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
            rubric_rules.add(rule)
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
    workloads = _load_workloads(workload_assessments, source.feed, source.export_id)
    snapshots = {json.dumps(w["snapshot"], sort_keys=True): w["snapshot"] for w in workloads}
    if len(snapshots) > 1:
        raise ValueError(
            "workload_assessments name two snapshots: "
            + " and ".join(_snapshot_label(snapshot) for snapshot in snapshots.values())
            + "; a report has one input: assess every workload on this snapshot"
        )
    coverage_rows: list[dict] = []
    with_flags: list[dict] = []
    if workloads:
        projections, coverage_rows = _project_workloads(ordered, checks_by_rule, rubric_rules, workloads)
        ordered = [replace(f, workloads=projections[f.finding_id]) for f in ordered]
        with_flags = [
            {"workload": w["workload"], "version": w["version"], "contract_hash": w["contract_hash"],
             "snapshot": w["snapshot"], "population_flags": w["population_flags"]}
            for w in workloads if w["population_flags"] is not None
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
    input_identity = {
        "feed": source.feed, "export_id": source.export_id,
        # the assessment's identity as ``fhir4ds workload assess`` wrote it (no
        # ``name: null`` beside a file's sha256), so a consumer compares it as is
        "snapshot": {key: value for key, value in next(iter(snapshots.values())).items() if value is not None}
        if snapshots else None,
    }
    return QualityReport(ordered, summary, coverage_rows, with_flags, input_identity)


def _load_workloads(
    assessments: Sequence[Mapping[str, Any]], feed: str, export_id: str,
) -> list[dict[str, Any]]:
    """Read the duck-typed assessment mappings; a malformed one is a ``ValueError``.

    A workload is identified by ``(id, version)``: the same pair twice is a
    ``ValueError`` (two assessments of one workload cannot both be kept), and
    two assessments of one pair that name two different contracts (a different
    ``identity.contract_hash``) are refused with both hashes (PR119-R08). An
    assessment without an identity envelope (schema 1) is refused by name: it
    is not bound to a snapshot or a contract."""
    workloads: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], str] = {}
    for index, assessment in enumerate(assessments):
        try:
            info = assessment["workload"]
            wid, version, rows = info["id"], info["version"], assessment["requirements"]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"workload_assessments[{index}] is not a workload assessment: {exc!r}") from exc
        identity = _assessment_identity(assessment, index, wid, version)
        if not isinstance(rows, list):
            raise ValueError(f"workload_assessments[{index}]['requirements'] is not a list")
        requirements: list[dict[str, Any]] = []
        for row in rows:
            try:
                requirement = row["requirement"]
                requirements.append({
                    "id": requirement["id"],
                    "kind": requirement["kind"],
                    "resource_type": requirement["resource_type"],
                    "element_path": requirement["element_path"],
                    "profile": requirement.get("profile"),
                    "status": row["status"],
                    "assessed_records": row["assessed_records"],
                    "matching_records": row["matching_records"],
                    "distinct_patients": row["distinct_patients"],
                    "unavailable_inputs": row["unavailable_inputs"],
                    "matching_patients": tuple(row.get("matching_patients") or ()),
                })
            except (KeyError, TypeError) as exc:
                raise ValueError(
                    f"workload_assessments[{index}] has a malformed requirement row: {exc!r}"
                ) from exc
        flags = assessment.get("population_flags")
        if flags is not None and (
            not isinstance(flags, dict) or not isinstance(flags.get("populations"), list)
            or not isinstance(flags.get("flags"), dict)
            or not all(isinstance(row, dict) for row in flags["flags"].values())
        ):
            raise ValueError(f"workload_assessments[{index}]['population_flags'] is not a population run")
        if (wid, version) in seen:
            raise ValueError(
                f"workload_assessments[{index}] is a duplicate workload: id {wid!r} version {version!r} "
                "is already given; pass one assessment per workload id and version"
                + (
                    f" (the two name different contracts: contract_hash {seen[(wid, version)]!r} and "
                    f"{identity['contract_hash']!r})"
                    if seen[(wid, version)] != identity["contract_hash"] else ""
                )
            )
        seen[(wid, version)] = identity["contract_hash"]
        workloads.append({
            "workload": wid, "version": version, "feed": feed, "export_id": export_id,
            "requirements": requirements,
            "contract_hash": identity["contract_hash"],
            "snapshot": identity["snapshot"],
            # ``PopulationRun`` mapping of a baseline run: patient -> population -> Boolean
            "population_flags": flags,
        })
    return workloads


#: the assessment schema this projection reads (schema 2 carries the identity envelope)
ASSESSMENT_SCHEMA_VERSION = "2"


def _assessment_identity(
    assessment: Mapping[str, Any], index: int, wid: str, version: str,
) -> dict[str, Any]:
    """The identity envelope of one assessment mapping, validated: the artifact
    says which workload, contract and snapshot it was computed for. Duck-typed
    on purpose (this module never imports the `workload` package
    (`fhir4ds/workload/`, not imported here)): a missing or
    malformed field is a ``ValueError`` naming it."""
    def bad(field: str, why: str) -> ValueError:
        where = f" {field}" if field else ""
        return ValueError(f"workload_assessments[{index}] identity{where} {why}")

    schema = assessment.get("schema_version")
    if schema != ASSESSMENT_SCHEMA_VERSION:
        raise ValueError(
            f"workload_assessments[{index}] has schema_version {schema!r}; this report reads "
            f"{ASSESSMENT_SCHEMA_VERSION!r} (an assessment before it carries no identity envelope and "
            "is not bound to a snapshot or a contract, PR119-R08): re-run `fhir4ds workload assess`"
        )
    identity = assessment.get("identity")
    if not isinstance(identity, Mapping):
        raise bad("", "is missing (field 'identity'): the assessment is not bound to a snapshot or a contract")
    for field, expected in (("workload_id", wid), ("workload_version", version)):
        if identity.get(field) != expected:
            raise bad(f"{field!r}", f"is {identity.get(field)!r}, not the workload's {expected!r}")
    contract_hash = identity.get("contract_hash")
    if not isinstance(contract_hash, str) or not contract_hash:
        raise bad("'contract_hash'", "is missing or not a non-empty string")
    snapshot = identity.get("snapshot")
    if not isinstance(snapshot, Mapping) or snapshot.get("kind") not in ("file", "named") \
            or not any(isinstance(snapshot.get(k), str) and snapshot[k] for k in ("sha256", "name")):
        raise bad("'snapshot'", "is missing or names no snapshot (kind 'file' with a sha256, or 'named' with a name)")
    terminology = identity.get("terminology")
    if not isinstance(terminology, list) or not all(isinstance(url, str) for url in terminology):
        raise bad("'terminology'", "is missing or not a list of value-set URLs")
    run = assessment.get("population_flags")
    if run is not None:
        run_identity = run.get("identity") if isinstance(run, Mapping) else None
        if not isinstance(run_identity, Mapping):
            raise ValueError(
                f"workload_assessments[{index}] population_flags carries no identity envelope (field "
                "'identity'): the baseline is not bound to a snapshot and cannot be read as membership"
            )
        for field, expected in (("workload_id", wid), ("workload_version", version),
                                ("contract_hash", contract_hash),
                                ("snapshot", assessment["identity"]["snapshot"])):
            if run_identity.get(field) != expected:
                raise ValueError(
                    f"workload_assessments[{index}] population_flags identity {field!r} is "
                    f"{run_identity.get(field)!r}, not the assessment's {expected!r}: the baseline is "
                    "another workload's, another contract's or another snapshot's"
                )
    return {
        "workload_id": wid, "workload_version": version, "contract_hash": contract_hash,
        "snapshot": {"kind": snapshot["kind"],
                     "sha256": snapshot.get("sha256"), "name": snapshot.get("name")},
        "terminology": list(terminology),
    }


def _membership(workload: Mapping[str, Any], patient_id: str | None) -> dict[str, str] | None:
    """Per population, whether the patient is in it (a baseline run decides).

    ``None`` when no baseline was run or the patient has no row in it: it is
    never defaulted, and it is a separate field from ``relevance``."""
    flags = workload["population_flags"]
    if flags is None or patient_id is None:
        return None
    row = flags["flags"].get(patient_id)
    if row is None:
        return None
    return {
        label: RELEVANCE_IN_POPULATION if row[label] else RELEVANCE_NOT_IN_POPULATION
        for label in flags["populations"]
    }


def _paths_related(finding_path: str | None, requirement_path: str | None) -> bool:
    """Equal, the finding's path a prefix of the requirement's, or under it."""
    if not finding_path or not requirement_path:
        return False
    return (
        finding_path == requirement_path
        or requirement_path.startswith(finding_path + ".")
        or finding_path.startswith(requirement_path + ".")
    )


def _relevance(
    scope: FindingScope, patient_id: str | None, requirement: Mapping[str, Any],
) -> str | None:
    """The relevance of a finding to one requirement; ``None`` for a requirement
    that names no element (resource, profile, context) and so matches nothing."""
    if requirement["kind"] not in ("element", "predicate", "terminology", "reference"):
        return None
    if requirement["status"] != "assessed":
        return RELEVANCE_UNAVAILABLE
    if not scope.element_paths:
        return RELEVANCE_UNSCOPED
    if requirement["resource_type"] not in scope.resource_types:
        return RELEVANCE_NO_MATCHING_RECORD
    if not any(_paths_related(path, requirement["element_path"]) for path in scope.element_paths):
        return RELEVANCE_NO_MATCHING_RECORD
    if patient_id is None or patient_id not in requirement["matching_patients"]:
        return RELEVANCE_NO_MATCHING_RECORD
    return RELEVANCE_POTENTIAL


def _project_workloads(
    findings: list[Finding],
    checks: Mapping[str, Check],
    rubric_rules: set[str],
    workloads: list[dict[str, Any]],
) -> tuple[dict[str, str], list[dict]]:
    """The ``workloads`` projection of every finding and the coverage rows."""
    scopes: dict[str, tuple[FindingScope, str | None]] = {}
    for finding in findings:
        if finding.rule == "duplicate-event":
            continue  # dedup findings are never workload-relevant
        if finding.rule in checks:
            scope = check_scope(checks[finding.rule], finding.field)
        elif finding.rule in rubric_rules:
            scope = rubric_scope(finding.rule, finding.field)
        else:
            scope = FindingScope((), ())
        scopes[finding.finding_id] = (scope, finding.patient_id)
    # every finding keeps EVERY workload's entry, in the order the workloads were given
    items_of: dict[str, list[dict[str, Any]]] = {finding.finding_id: [] for finding in findings}
    for workload in workloads:
        for finding in findings:
            if finding.finding_id not in scopes:
                continue
            scope, patient_id = scopes[finding.finding_id]
            items = items_of[finding.finding_id]
            for requirement in workload["requirements"]:
                relevance = _relevance(scope, patient_id, requirement)
                if relevance is None:
                    continue
                items.append({
                    "workload": workload["workload"],
                    "version": workload["version"],
                    "requirement_id": requirement["id"],
                    "kind": requirement["kind"],
                    "relevance": relevance,
                    "membership": _membership(workload, patient_id),
                })
    projections = {fid: json.dumps(items, sort_keys=True) for fid, items in items_of.items()}
    rows: list[dict] = []
    for workload in workloads:
        for requirement in workload["requirements"]:
            profile = requirement["profile"]
            rows.append({
                "feed": workload["feed"],
                "export_id": workload["export_id"],
                "workload": workload["workload"],
                "version": workload["version"],
                # what the assessment was computed from (PR119-R08): the contract's
                # content hash and the snapshot's identity, on every coverage row
                "contract_hash": workload["contract_hash"],
                "snapshot": _snapshot_label(workload["snapshot"]),
                "requirement_id": requirement["id"],
                "kind": requirement["kind"],
                "resource_type": requirement["resource_type"],
                "profile": str(profile["name"]) if profile else None,
                "element": requirement["element_path"],
                "status": requirement["status"],
                "assessed_records": requirement["assessed_records"],
                "unavailable_inputs": "; ".join(
                    f"{item['reason']}: {item.get('detail') or ''}".rstrip(": ").strip()
                    for item in requirement["unavailable_inputs"]
                ),
                "matching_records": requirement["matching_records"],
                "distinct_patients": requirement["distinct_patients"],
                # counted from the serialized finding projections: one source of truth
                "potentially_relevant_findings": sum(
                    1 for items in items_of.values() for item in items
                    if item["workload"] == workload["workload"]
                    and item["version"] == workload["version"]
                    and item["requirement_id"] == requirement["id"]
                    and item["relevance"] == RELEVANCE_POTENTIAL
                ),
            })
    return projections, rows


def _snapshot_label(snapshot: Mapping[str, Any]) -> str:
    """A snapshot identity as one readable cell: ``file:sha256:<hex>`` or ``named:<name>``."""
    if snapshot.get("kind") == "file":
        return f"file:sha256:{snapshot.get('sha256')}"
    return f"named:{snapshot.get('name')}"


def _finding_dict(finding: Finding) -> dict[str, Any]:
    return dict(vars(finding))


def _spreadsheet_safe(value: Any) -> Any:
    """Protect spreadsheet users from formula interpretation of source strings."""
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_quality_report(report: QualityReport, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "findings.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(Finding.__dataclass_fields__))
        writer.writeheader()
        for finding in report.findings:
            writer.writerow({key: _spreadsheet_safe(value) for key, value in vars(finding).items()})
    _write_findings_json(report, directory)
    if report.workload_coverage:
        _write_workload_coverage(report.workload_coverage, directory)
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
        '<p><a href="findings.csv">Download finding details</a> · '
        '<a href="findings.json">findings.json</a></p>'
        f"<table><thead><tr>{header}</tr></thead><tbody>{''.join(body)}</tbody></table>"
        f"{_workload_coverage_html(report.workload_coverage, report.workloads_with_flags)}</html>",
        encoding="utf-8",
    )


def _write_findings_json(report: QualityReport, directory: Path) -> None:
    """The whole report as data: ``input`` (the identity of what it was
    computed from, CR-005), findings, the per-rule summary, the coverage rows."""
    payload = {
        "input": report.input_identity,
        "findings": [_finding_dict(finding) for finding in report.findings],
        "summary": report.summary,
        "workload_coverage": report.workload_coverage,
    }
    (directory / "findings.json").write_text(
        json.dumps(payload, sort_keys=True, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


#: the coverage columns that say what an assessment was computed from (PR119-R08)
IDENTITY_COLUMNS = ("contract_hash", "snapshot")


def _write_workload_coverage(rows: Sequence[Mapping[str, Any]], directory: Path) -> None:
    # the identity columns are in the CSV and the JSON, not in the HTML table
    columns = (*COVERAGE_COLUMNS[:5], IDENTITY_COLUMNS, *COVERAGE_COLUMNS[5:], "requirement_id")
    with (directory / "workload_coverage.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({
                key: _spreadsheet_safe("" if value is None else str(value))
                for key, value in row.items()
            })
    (directory / "workload_coverage.json").write_text(
        json.dumps(list(rows), sort_keys=True, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _workload_coverage_html(
    rows: Sequence[Mapping[str, Any]], workloads_with_flags: Sequence[Mapping[str, Any]] = (),
) -> str:
    if not rows:
        return ""
    header = "".join(f"<th>{escape(key.replace('_', ' ').title())}</th>" for key in COVERAGE_COLUMNS)
    body = []
    for row in rows:
        cells = "".join(
            f"<td>{escape(str(row[key]) if row[key] is not None else 'Unavailable')}</td>"
            for key in COVERAGE_COLUMNS
        )
        body.append(f"<tr>{cells}</tr>")
    return (
        "<h2>Workload coverage</h2>"
        "<p>One row per workload requirement. A matching record satisfies that one "
        "requirement alone; it is not membership of the workload's population, which "
        "only evaluating the measure decides. A potentially relevant finding is a finding "
        "on the requirement's resource type, on or under its element, for a patient with "
        "at least one matching record.</p>"
        '<p><a href="workload_coverage.csv">workload_coverage.csv</a> · '
        '<a href="workload_coverage.json">workload_coverage.json</a></p>'
        + (
            "<p>For each workload that came with a baseline run, every finding's "
            "<code>workloads</code> items also say whether the patient is in each population "
            "(<code>membership</code>, in findings.json); without a baseline run that field "
            "is null.</p>"
            if workloads_with_flags else ""
        )
        + f"<table><thead><tr>{header}</tr></thead><tbody>{''.join(body)}</tbody></table>"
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
    parser.add_argument(
        "--workload",
        type=Path,
        action="append",
        default=[],
        metavar="ASSESSMENT.json",
        help="A workload assessment from `fhir4ds workload assess` (repeatable)",
    )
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
            workload_assessments=[
                json.loads(path.read_text(encoding="utf-8")) for path in args.workload
            ],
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
