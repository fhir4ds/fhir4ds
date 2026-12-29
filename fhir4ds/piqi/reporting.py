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
    #: JSON list of the CANDIDATES (``fhir4ds workload candidates``) whose
    #: observed absence this finding names — ``{category: "candidate", basis,
    #: status, value, provenance, sufficiency, ops, ...}``. ``None`` without a
    #: candidates file: the CSV column then does not exist at all (INV-4)
    workload_candidates: str | None = None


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
    #: OBSERVED / CANDIDATE / CONFIRMED kept apart (FHIR4-191, ADR 0017):
    #: ``{observed: [...], candidates: [...], confirmed: [...], not_confirmed: [...],
    #: counts: {observed, candidate, replay_outcomes}}`` when a candidates file
    #: was passed, else ``None`` (nothing changes)
    evidence: dict[str, Any] | None = None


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
            CASE WHEN COALESCE(len(list_filter(TRY_CAST(raw_codings AS JSON[]), lambda coding:
                NULLIF(trim(json_extract_string(coding, '$.code')), '') IS NOT NULL
                AND (len($allowed::VARCHAR[]) = 0 OR
                     list_contains($allowed::VARCHAR[], json_extract_string(coding, '$.code')))
                AND (len($systems::VARCHAR[]) = 0 OR
                     list_contains($systems::VARCHAR[], json_extract_string(coding, '$.system')))
                AND COALESCE(len(list_filter(
                    TRY_CAST(json_extract(coding, '$.extension') AS JSON[]), lambda extension:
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
    candidates_document: Mapping[str, Any] | None = None,
    replay_items: Mapping[str, Mapping[str, Any]] | None = None,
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

    ``candidates_document`` is a ``CANDIDATES.json`` mapping (named for the
    file: the body's ``candidates`` is a check's candidate-record count) (``fhir4ds workload
    candidates``) and ``replay_items`` the per-id items of a version-2
    ``IMPACTS.json``. With them the report keeps OBSERVED (a field a
    requirement names is absent on a record), CANDIDATE (a value derived only
    from the requirement's expected value, labelled proposed) and CONFIRMED
    (a replay that moved population flags, only as a candidate predicted)
    apart: the finding gains ``workload_candidates``, ``findings.json`` gains
    ``evidence``, the HTML page three sections, and no count adds across the
    three. Without ``candidates`` nothing changes (FHIR4-191).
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
    scopes: dict[str, tuple[FindingScope, str | None]] = {}
    if workloads:
        projections, coverage_rows, scopes = _project_workloads(
            ordered, checks_by_rule, rubric_rules, workloads)
        ordered = [replace(f, workloads=projections[f.finding_id]) for f in ordered]
        with_flags = [
            {"workload": w["workload"], "version": w["version"], "contract_hash": w["contract_hash"],
             "snapshot": w["snapshot"], "population_flags": w["population_flags"]}
            for w in workloads if w["population_flags"] is not None
        ]
    evidence: dict[str, Any] | None = None
    if candidates_document is not None:
        evidence, candidate_columns = _evidence(
            ordered, scopes, _load_candidates(candidates_document, workloads), replay_items or {},
        )
        ordered = [replace(f, workload_candidates=candidate_columns[f.finding_id]) for f in ordered]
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
    return QualityReport(ordered, summary, coverage_rows, with_flags, input_identity, evidence)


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
            "terminology": identity["terminology"],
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
) -> tuple[dict[str, str], list[dict], dict[str, tuple[FindingScope, str | None]]]:
    """The ``workloads`` projection of every finding, the coverage rows and the
    scope of every finding (what it is matched on: reused by the candidates)."""
    scopes = _scopes(findings, checks, rubric_rules)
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
    return projections, rows, scopes


def _scopes(
    findings: Sequence[Finding], checks: Mapping[str, Check], rubric_rules: set[str],
) -> dict[str, tuple[FindingScope, str | None]]:
    """``{finding_id: (scope, patient_id)}``; a dedup finding matches nothing."""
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
    return scopes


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
        # ``workload_candidates`` is a column only when the report has candidates
        # (INV-4: without them the header and every row are what they always were)
        columns = list(Finding.__dataclass_fields__)
        if report.evidence is None:
            columns.remove("workload_candidates")
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore")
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
        f"{_workload_coverage_html(report.workload_coverage, report.workloads_with_flags)}"
        f"{_evidence_html(report.evidence)}</html>",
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
    if report.evidence is not None:
        payload["evidence"] = report.evidence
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


#: the schema of CANDIDATES.json this report reads
CANDIDATES_SCHEMA_VERSION = "1"
#: the stem of a proposed value for an absent field (bound wording, design §1.4)
PROPOSED_STEM = "Proposed — not found in the data: "


def _load_candidates(
    candidates: Mapping[str, Any], workloads: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """A CANDIDATES.json mapping, validated and bound to ONE workload of the
    report: its envelope must equal that workload assessment's on workload,
    version, contract hash, snapshot and terminology (the first difference is a
    ``ValueError`` naming the field). A ``confirmed`` key is refused: a
    candidates file cannot contain a confirmation."""
    def bad(why: str) -> ValueError:
        return ValueError(f"candidates {why}")

    if not isinstance(candidates, Mapping):
        raise bad("is not a JSON object")
    if candidates.get("schema_version") != CANDIDATES_SCHEMA_VERSION:
        raise bad(f"has schema_version {candidates.get('schema_version')!r}; this report reads "
                  f"{CANDIDATES_SCHEMA_VERSION!r}: re-run `fhir4ds workload candidates`")
    if "confirmed" in candidates:
        raise bad("carries a 'confirmed' key: a candidates file cannot contain a confirmation; only a "
                  "replay writes one (--measure-impacts)")
    for name in ("identity", "observed", "candidates"):
        if name not in candidates:
            raise bad(f"has no '{name}'")
    for name in ("observed", "candidates"):
        if not isinstance(candidates[name], list) or not all(isinstance(i, dict) for i in candidates[name]):
            raise bad(f"'{name}' is not a list of objects")
    identity = candidates["identity"]
    if not isinstance(identity, Mapping):
        raise bad("carries no identity envelope (field 'identity' is missing or not a mapping)")
    for name in ("workload_id", "workload_version", "contract_hash"):
        if not isinstance(identity.get(name), str) or not identity[name]:
            raise bad(f"identity {name!r} is missing or not a non-empty string")
    matching = [w for w in workloads if w["workload"] == identity["workload_id"]
                and w["version"] == identity["workload_version"]]
    if not matching:
        raise bad(
            f"were computed for workload {identity['workload_id']!r} version "
            f"{identity['workload_version']!r}: pass that workload's assessment with --workload"
        )
    (workload,) = matching
    snapshot = identity.get("snapshot")
    if not isinstance(snapshot, Mapping):
        raise bad("identity 'snapshot' is missing or not a mapping")
    terminology = identity.get("terminology")
    if not isinstance(terminology, list):
        raise bad("identity 'terminology' is missing or not a list of value-set URLs")
    for name, theirs, mine in (
        ("contract_hash", identity["contract_hash"], workload["contract_hash"]),
        ("snapshot", {k: v for k, v in snapshot.items() if v is not None},
         {k: v for k, v in workload["snapshot"].items() if v is not None}),
        ("terminology", sorted(str(u) for u in terminology), sorted(workload["terminology"])),
    ):
        if theirs != mine:
            raise ValueError(
                f"candidates were computed for another {name}: they say {theirs!r}, the workload "
                f"assessment says {mine!r}; they do not describe this snapshot and workload, so the "
                "report is refused"
            )
    return dict(candidates)


def _finding_ids(
    scopes: Mapping[str, tuple[FindingScope, str | None]], findings: Sequence[Finding],
    patient_id: str | None, resource_id: str, resource_type: str, element_path: str,
) -> list[str]:
    """The findings that name this observed absence: same patient, same
    ``Type/id``, and an element path equal to, a prefix of, or under the
    candidate's."""
    if patient_id is None or not resource_id:
        return []
    matched = []
    for finding in findings:
        scoped = scopes.get(finding.finding_id)
        if scoped is None or finding.resource != resource_id or finding.patient_id != patient_id:
            continue
        scope, _ = scoped
        if resource_type not in scope.resource_types:
            continue
        if any(_paths_related(path, element_path) for path in scope.element_paths):
            matched.append(finding.finding_id)
    return matched


def _replayed(item: Mapping[str, Any]) -> bool:
    """Whether a replay item applied an operation (a ``not_proposed`` candidate
    and a finding without an edit were not replayed)."""
    if "replayed" in item:
        return bool(item["replayed"])  # schema 2 says it per item
    return item.get("state") in ("replay_confirmed", "no_change", "undetermined")  # a v1 item


def _evidence(
    findings: Sequence[Finding], scopes: Mapping[str, tuple[FindingScope, str | None]],
    candidates: Mapping[str, Any], replay_items: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, str | None]]:
    """``(evidence, {finding_id: the ``workload_candidates`` column})``: the
    three categories as separate arrays, each item with the findings that name
    it, and count objects that are never summed across categories (``observed``,
    ``candidate``, and ``replay_outcomes``: what became of each replay)."""
    observed: list[dict[str, Any]] = []
    for item in candidates["observed"]:
        if item.get("category") != "observed":
            raise ValueError(f"candidates 'observed' holds an item of category {item.get('category')!r}")
        ids = _finding_ids(scopes, findings, item.get("patient_id"), str(item.get("resource_id")),
                           str(item.get("resource_type")), str(item.get("element_path")))
        observed.append({**item, "finding_ids": ids})
    listed: list[dict[str, Any]] = []
    columns: dict[str, str | None] = {}
    for item in candidates["candidates"]:
        if item.get("category") != "candidate":
            raise ValueError(f"candidates holds an item of category {item.get('category')!r}")
        absent = item.get("observed") or {}
        ids = _finding_ids(scopes, findings, absent.get("patient_id"), str(absent.get("resource_id")),
                           str(absent.get("resource_type")), str(absent.get("element_path")))
        # the stored CANDIDATE holds only what was proposed; the replay's answer
        # lives in ``confirmed`` / ``not_confirmed`` under this id (a reference,
        # never the item: the three categories stay separate in every artifact)
        replayed_id = str(item.get("id")) if str(item.get("id")) in replay_items else None
        listed.append({**item, "finding_ids": ids, "replay_id": replayed_id})
        for finding_id in ids:
            column = columns.setdefault(finding_id, [])
            assert column is not None
            column.append({
                "category": "candidate", "id": item.get("id"), "basis": item.get("basis"),
                "status": item.get("status"), "value": item.get("value"),
                "provenance": item.get("provenance"), "sufficiency": item.get("sufficiency"),
                "ops": item.get("ops"), "requirement_id": absent.get("requirement_id"),
                "element_path": absent.get("element_path"), "absent_as": absent.get("absent_as"),
            })
    patients: dict[str, str | None] = {
        str(item.get("id")): (item.get("observed") or {}).get("patient_id") for item in listed}
    patients.update({f.finding_id: f.patient_id for f in findings})
    confirmed: list[dict[str, Any]] = []
    not_confirmed: list[dict[str, Any]] = []
    counts = {"as_predicted": 0, "authored_edits": 0, "not_confirmed": 0, "undetermined": 0}
    for key in sorted(replay_items):
        item = replay_items[key]
        if not _replayed(item):
            continue
        entry = {"id": key, "source": item.get("source", "finding"), "patient_id": patients.get(key),
                 "resource": next((f.resource for f in findings if f.finding_id == key), None),
                 "state": item.get("state"), "confirmation": item.get("confirmation"),
                 "edit_basis": item.get("edit_basis"), "changed": list(item.get("changed") or []),
                 "error": item.get("error")}
        if item.get("confirmation") == "confirmed":
            confirmed.append(entry)
            counts["as_predicted" if entry["source"] == "candidate" else "authored_edits"] += 1
        elif item.get("state") == "undetermined":
            counts["undetermined"] += 1
            not_confirmed.append(entry)
        else:
            counts["not_confirmed"] += 1
            not_confirmed.append(entry)
    evidence = {
        "observed": observed,
        "candidates": listed,
        "confirmed": confirmed,
        #: replays that did not confirm (no flag moved, moved not as predicted,
        #: not applied): the counterpart of ``confirmed``, same category of thing
        "not_confirmed": not_confirmed,
        "counts": {
            "observed": {
                "absent_fields": len(observed),
                "patients": len({o.get("patient_id") for o in observed}),
            },
            "candidate": {
                "proposed": sum(c.get("status") == "proposed" for c in listed),
                "not_proposed": sum(c.get("status") == "not_proposed" for c in listed),
            },
            # the REPLAY OUTCOMES: named apart from IMPACTS.json's own
            # ``counts.confirmed`` ({as_predicted, no_change, undetermined}), which
            # counts different things under the same word
            "replay_outcomes": counts,
        },
    }
    return evidence, {fid: json.dumps(items, sort_keys=True) for fid, items in columns.items()}


def _provenance_words(provenance: Mapping[str, Any] | None) -> str:
    source = (provenance or {}).get("source")
    if source == "list_member":
        return "the first declared member of the requirement's list"
    if source == "named_code":
        return f"the code {(provenance or {}).get('name')!r} declared in library " \
            f"{(provenance or {}).get('library')!r}"
    if source == "valueset_expansion":
        return (f"the first member of value set {(provenance or {}).get('url')!r} in sorted "
                f"(system, code) order, of {(provenance or {}).get('expansion_size')} members")
    return "a literal of the requirement"


def _moved(changed: Sequence[Mapping[str, Any]]) -> str:
    parts = []
    for item in changed:
        label, before, after = item["population"], str(item["before"]).lower(), str(item["after"]).lower()
        parts.append(f"{label} {before} → {after}")
    return ", ".join(parts) or "no population flag"


def _evidence_html(evidence: Mapping[str, Any] | None) -> str:
    """The three sections, in this order, each under its own heading. A
    candidate or observed sentence never says found, recovered, corrected,
    should be or caused (beyond the bound stem ``not found in the data``)."""
    if evidence is None:
        return ""
    observed = []
    for item in evidence["observed"]:
        total = item.get("patient_records_of_type")
        kind = f"{item.get('resource_type')}{'s' if total != 1 else ''}"
        observed.append(
            f"<li>Observed: field {escape(str(item.get('element_path')))!r} is absent "
            f"({escape(str(item.get('absent_as')).replace('_', ' '))}) on "
            f"{escape(str(item.get('resource_id')))} for patient {escape(str(item.get('patient_id')))}; "
            f"{item.get('records_satisfying_requirement')} of {escape(str(item.get('patient_id')))}'s "
            f"{total} {kind} satisfy requirement {escape(str(item.get('requirement_id')))}.</li>"
        )
    proposed = []
    for item in evidence["candidates"]:
        absent = item.get("observed") or {}
        where = (f"{escape(str(absent.get('element_path')))} on {escape(str(absent.get('resource_id')))} "
                 f"for patient {escape(str(absent.get('patient_id')))}")
        if item.get("status") != "proposed":
            proposed.append(
                f"<li>Not proposed: {where} — {escape(str(item.get('refusal')))} "
                f"({escape(str(item.get('detail')))}).</li>"
            )
            continue
        ops = item.get("ops") or []
        lines = []
        for op in ops:
            action = "add" if op.get("op") == "add_field" else "set"
            note = "" if action == "add" else " (the key is there with no value)"
            shown_path = escape(str(op.get("path")))
            shown_value = escape(json.dumps(op.get("value"), ensure_ascii=False))
            shown_resource = escape(str(op.get("resource")))
            lines.append(f"{action} {shown_path} = {shown_value} to {shown_resource}{note}")
        outcomes = {entry["id"] for entry in evidence["confirmed"]} | {
            entry["id"] for entry in evidence["not_confirmed"]}
        replayed_id = item.get("replay_id")
        if replayed_id is None:
            replayed = "It has not been replayed."
        elif replayed_id in outcomes and next(
                entry.get("confirmation") for entry in (*evidence["confirmed"], *evidence["not_confirmed"])
                if entry["id"] == replayed_id) != "not_applied":
            replayed = "It was replayed; see Confirmed."
        else:
            replayed = "It was not applied; see Confirmed."  # the op was refused, nothing ran
        proposed.append(
            f"<li>{escape(PROPOSED_STEM)}{'; '.join(lines)}. The value comes from the requirement's "
            f"expected value ({escape(_provenance_words(item.get('provenance')))}); it is a witness "
            f"that the absence can change a result, not a value shown to be true. {replayed}</li>"
        )
    confirmed = []
    for item in evidence["confirmed"]:
        moved = _moved(item.get("changed") or [])
        if item.get("source") == "candidate":
            candidate = next((c for c in evidence["candidates"] if c.get("id") == item["id"]), {})
            added = [op for op in (candidate.get("ops") or []) if op.get("op") == "add_field"]
            if added:
                # every op the replay applied, the candidate's own field first
                fields = " and ".join(
                    f"{escape(str(op.get('path')))} = "
                    f"{escape(json.dumps(op.get('value'), ensure_ascii=False))} to "
                    f"{escape(str(op.get('resource')))}" for op in added)
                others = len(candidate.get("ops") or []) - len(added)
                withOthers = f" (with {others} other field{'s' if others != 1 else ''})" if others else ""
                sentence = (
                    f"Replay confirmed: adding {fields}{withOthers} moved {escape(moved)} for patient "
                    f"{escape(str(item.get('patient_id')))}. The added value is a witness that the "
                    "absence can change this result; the replay does not show it is the true value."
                )
            else:  # a JSON-null key repaired by set_field: the basis still says added_value
                sentence = (
                    f"Replay confirmed: setting the absent value on {escape(str(item.get('resource')))} "
                    f"moved {escape(moved)} for patient {escape(str(item.get('patient_id')))}. The added "
                    "value is a witness that the absence can change this result; the replay does not "
                    "show it is the true value."
                )
        else:
            sentence = (f"Replay confirmed: the proposed edit on {escape(str(item.get('id')))} moved "
                        f"{escape(moved)} for patient {escape(str(item.get('patient_id')))}.")
        confirmed.append(f"<li>{sentence}</li>")
    for item in evidence.get("not_confirmed", []):
        if item.get("confirmation") == "not_applied":
            why = f"the operation was not applied ({escape(str(item.get('error')))})"
        elif item.get("state") == "no_change":
            why = "no population flag changed."
            if item.get("confirmation") == "not_confirmable_by_this_operation":
                siblings = next(
                    (c.get("siblings") or {} for c in evidence["candidates"] if c.get("id") == item["id"]),
                    {})
                also = [*(siblings.get("absent") or []), *(siblings.get("present_not_satisfying") or [])]
                why = ("not confirmable by this operation alone (also unmet: "
                       + escape(", ".join(also)) + ").")
        else:
            why = "flags changed, but not as the proposal predicted."
        confirmed.append(
            f"<li>Replay did not confirm: {escape(str(item.get('id')))} for patient "
            f"{escape(str(item.get('patient_id')))} — {why}</li>"
        )
    counts = evidence["counts"]
    return (
        "<h2>Observed</h2><p>What the data shows: a field a workload requirement names is absent on "
        "a record. A fact; it says nothing about any population.</p><ul>"
        + "".join(observed) + "</ul>"
        "<h2>Proposed</h2><p>What the tool proposes: a value derived only from the requirement's "
        "expected value, for the absence above. Never read from the data, never a population "
        "result.</p><ul>" + "".join(proposed) + "</ul>"
        "<h2>Confirmed</h2><p>What a replay proved on a scratch copy of the snapshot: population "
        "flags that moved, and the replays that did not move them as proposed. Nothing here exists "
        "before a replay.</p><ul>" + "".join(confirmed) + "</ul>"
        "<p>Counts, each category on its own and never summed: observed "
        f"{escape(json.dumps(counts['observed'], sort_keys=True))} · candidate "
        f"{escape(json.dumps(counts['candidate'], sort_keys=True))} · replay outcomes "
        f"{escape(json.dumps(counts['replay_outcomes'], sort_keys=True))}.</p>"
    )


def read_measure_impacts(
    path: Path, *, _document: Any = None,
) -> tuple[dict[str, dict], dict[str, dict]]:
    """``(impacts, items)`` of a replay's ``IMPACTS.json``.

    A version-2 file (``schema_version: "2"``, ``fhir4ds/workload/replay.py``)
    gives ``items`` = its ``impacts`` with every key, and ``impacts`` = the
    same items reduced to the four legacy keys (``state``, ``before``,
    ``after``, ``error``): the finding's ``measure_impact`` column is what it
    always was. The unversioned version-1 mapping (no ``schema_version`` and
    every value has ``state``) gives both unchanged. Anything else is a
    ``ValueError`` naming the file."""
    document = _document if _document is not None else json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} is not a replay impacts file (not a JSON object)")
    if "schema_version" not in document:
        items = document
        if not items or not all(isinstance(value, dict) and "state" in value for value in items.values()):
            raise ValueError(f"{path} is not a replay impacts file: it has no schema_version and not "
                             "every value is an impact with a state")
        return {key: {k: v for k, v in value.items() if k in ("state", "before", "after", "error")}
                for key, value in items.items()}, dict(items)
    if document.get("schema_version") != "2" or not isinstance(document.get("impacts"), dict):
        raise ValueError(f"{path} has schema_version {document.get('schema_version')!r}; this report "
                         "reads '2' (a replay's IMPACTS.json) or the unversioned per-finding mapping")
    items = document["impacts"]
    if not all(isinstance(value, dict) and "state" in value for value in items.values()):
        raise ValueError(f"{path} has an impact without a state")
    return (
        {key: {k: v for k, v in value.items() if k in ("state", "before", "after", "error")}
         for key, value in items.items()},
        dict(items),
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
        "--candidates",
        type=Path,
        metavar="CANDIDATES.json",
        help="A candidates file from `fhir4ds workload candidates`: the report then keeps OBSERVED, "
             "CANDIDATE and CONFIRMED apart (with --measure-impacts)",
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
        measure_impacts, replay_items = (
            read_measure_impacts(args.measure_impacts) if args.measure_impacts else (None, None)
        )
        if args.candidates and not args.workload:
            parser.error("--candidates needs the workload assessment it was computed for (--workload)")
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
            measure_impacts=measure_impacts,
            workload_assessments=[
                json.loads(path.read_text(encoding="utf-8")) for path in args.workload
            ],
            candidates_document=json.loads(args.candidates.read_text(encoding="utf-8"))
            if args.candidates else None,
            replay_items=replay_items,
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
