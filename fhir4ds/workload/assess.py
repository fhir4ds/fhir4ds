"""Assess a workload contract against a snapshot table (plan §5.4).

``assess_workload(contract, connection, source_table=...)`` runs ONE grouped
query per resource type in the contract and answers, per requirement, how many
records of the type exist, how many satisfy the requirement ALONE, and for how
many distinct patients. A number is never defaulted to zero: what could not be
measured is reported as ``unavailable`` (or ``not_applicable``) with a reason
from :class:`InputReason` (invariant INV-8).

What a predicate row means: a record satisfying this one requirement. It is
not workload membership, which is a conjunction only the measure evaluation
knows.

Invariants kept here: every identifier passes ``quote_identifier`` and every
literal ``quote_sql_literal`` (INV-5); contract text comes from CQL and is
treated as data; nothing workload-specific (INV-9).
"""

from __future__ import annotations

import dataclasses
import json
import re
import typing as _t
from dataclasses import dataclass
from enum import Enum

from ..sources.base import quote_identifier, quote_sql_literal
from .replay import table_exists
from .contract import (
    Requirement,
    RequirementKind,
    Scalar,
    TerminologyKind,
    WorkloadContract,
    predicate_is_evaluable,
)

__all__ = [
    "ASSESSMENT_SCHEMA_VERSION",
    "AssessmentStatus",
    "InputReason",
    "ReferenceResolution",
    "RequirementAssessment",
    "UnavailableInput",
    "WorkloadAssessment",
    "assess_workload",
    "build_grouped_query",
]

ASSESSMENT_SCHEMA_VERSION = "1"
DEFAULT_VALUESET_TABLE = "valueset_codes"
#: alias of the snapshot rows inside the grouped query
_ROWS = '"fhir4ds_workload_rows"'
#: the resource column of the snapshot row, inside an extraction
_RESOURCE = f'{_ROWS}.{quote_identifier("resource")}'
#: alias of the per-row subquery (one column per condition) the grouped counts read
_AGG = '"fhir4ds_workload_conditions"'
#: a reference resolution: the snapshot read as the target of a reference, and
#: the unnested ``Type|id`` key of one reference of the record
_TARGET = '"fhir4ds_workload_target"'
_KEY = '"fhir4ds_workload_key"'


class AssessmentStatus(str, Enum):
    ASSESSED = "assessed"
    UNAVAILABLE = "unavailable"
    NOT_APPLICABLE = "not_applicable"


class InputReason(str, Enum):
    """The fixed vocabulary of reasons a requirement could not be answered."""

    #: a value set requirement and the ValueSet table holds no row for its URL
    VALUESET_NOT_LOADED = "valueset_not_loaded"
    #: a value set the declaring library never gave a URL (contract status ``partial``)
    VALUESET_WITHOUT_URL = "valueset_without_url"
    #: a predicate whose operator or value form the assessment does not evaluate
    PREDICATE_NOT_EVALUABLE = "predicate_not_evaluable"
    #: a codesystem-wide requirement: the assessment matches codes, not systems
    CODESYSTEM_NOT_ASSESSED = "codesystem_not_assessed"
    #: the requirement names no resource type (a plain-library context requirement)
    NO_RESOURCE_TYPE = "no_resource_type"
    #: the requirement names no element path
    NO_ELEMENT_PATH = "no_element_path"
    #: a profile requirement whose registry entry carries no URL
    PROFILE_WITHOUT_URL = "profile_without_url"
    #: the Patient context requirement: every row belongs to the context
    CONTEXT_NOT_ASSESSED = "context_not_assessed"


@dataclass(frozen=True)
class UnavailableInput:
    """One input the assessment lacked, with why it matters."""

    reason: InputReason
    detail: str


@dataclass(frozen=True)
class RequirementAssessment:
    """The answer for one requirement of the contract."""

    requirement_id: str
    kind: str
    resource_type: str | None
    status: AssessmentStatus
    #: rows of the resource type the requirement was assessed against (measured)
    assessed_records: int | None
    unavailable_inputs: tuple[UnavailableInput, ...]
    #: records satisfying this requirement alone; ``None`` when not measured
    matching_records: int | None
    distinct_patients: int | None
    #: reference kind only: records whose reference resolves inside the snapshot
    resolved_records: int | None
    resolved_distinct_patients: int | None
    #: profile kind only: ``True`` when the registry does not filter on it
    informational: bool = False
    #: sorted patients with at least one record satisfying the requirement alone
    #: (``None`` when not measured); what the report's relevance projection reads
    matching_patients: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, _t.Any]:
        return {
            "requirement_id": self.requirement_id,
            "kind": self.kind,
            "resource_type": self.resource_type,
            "status": self.status.value,
            "assessed_records": self.assessed_records,
            "unavailable_inputs": [
                {"reason": item.reason.value, "detail": item.detail}
                for item in self.unavailable_inputs
            ],
            "matching_records": self.matching_records,
            "distinct_patients": self.distinct_patients,
            "resolved_records": self.resolved_records,
            "resolved_distinct_patients": self.resolved_distinct_patients,
            "informational": self.informational,
            "matching_patients": list(self.matching_patients) if self.matching_patients is not None else None,
        }


@dataclass(frozen=True)
class WorkloadAssessment:
    """The contract plus its answer on one snapshot (schema version 1)."""

    schema_version: str
    contract: WorkloadContract
    requirements: tuple[RequirementAssessment, ...]
    #: ``PopulationRun.to_dict()`` of a baseline run (``fhir4ds.workload.replay``):
    #: per-patient population flags, which let the report say whether a patient
    #: is in a population; ``None`` when no baseline was run
    population_flags: dict[str, _t.Any] | None = None

    @property
    def workload(self) -> dict[str, _t.Any]:
        return self.contract.to_dict()["workload"]

    def assessment(self, requirement_id: str) -> RequirementAssessment:
        for item in self.requirements:
            if item.requirement_id == requirement_id:
                return item
        raise KeyError(requirement_id)

    def to_dict(self) -> dict[str, _t.Any]:
        """JSON-compatible mapping: the contract, then one row per requirement."""
        contract = self.contract.to_dict()
        rows = {row.requirement_id: row for row in self.requirements}
        requirements = []
        for requirement in contract["requirements"]:
            row = rows[requirement["id"]].to_dict()
            requirements.append({"requirement": requirement, **row})
        result: dict[str, _t.Any] = {
            "schema_version": ASSESSMENT_SCHEMA_VERSION,
            "workload": contract["workload"],
            "contract": contract,
            "requirements": requirements,
        }
        if self.population_flags is not None:
            result["population_flags"] = self.population_flags
        return result

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=1, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Per-requirement SQL fragments (all literals quoted, INV-5)
# ---------------------------------------------------------------------------
_SEGMENT = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")

def _segments(element_path: str) -> list[str]:
    """The element-path segments, each validated as an FHIR element name (the
    path comes from the contract (CQL) and is data, never SQL)."""
    segments = element_path.split(".")
    for segment in segments:
        if not _SEGMENT.match(segment):
            raise ValueError(f"element path segment {segment!r} is not an element name")
    return segments


def _json_path(element_path: str) -> str:
    """``$.a[*].b[*]`` for ``a.b`` (validates the segments; the listing of a
    path as JSON text, read by nothing that evaluates it)."""
    return "$." + "[*].".join(_segments(element_path))


def _as_list(expr: str) -> str:
    """``expr`` as a ``JSON[]``: its items when it is an array, else the single
    value (an empty ``[]`` when absent)."""
    return (
        f"COALESCE(TRY_CAST({expr} AS JSON[]), "
        f"CASE WHEN {expr} IS NULL THEN [] ELSE [{expr}] END)"
    )


def _elements_expr(resource_expr: str, element_path: str) -> str:
    """``JSON[]`` of EVERY element at ``element_path``: ONE traversal that takes
    each level as it is in the record, an array's items or a single value
    (``component: [{...}]``, ``component: {...}``, ``name: [{given: ['a']}]``).
    The flattened leaf collection; empty (``[]``) when the path is absent."""
    level = _as_list(resource_expr)
    for segment in _segments(element_path):
        # an array at this level contributes its items, a single value itself
        extracted = _as_list(f"json_extract(item, {quote_sql_literal('$.' + segment)})")
        level = f"flatten(COALESCE(list_transform({level}, lambda item: {extracted}), []))"
    return level


def _populated_expr(resource_expr: str, element_path: str) -> str:
    """At least one element at the path holds a value (not JSON null, an empty
    array, an empty object or an empty string)."""
    elements = _elements_expr(resource_expr, element_path)
    return (
        f"len(list_filter({elements}, lambda item: item IS NOT NULL AND (item)::VARCHAR NOT IN "
        f"('null', '[]', '{{}}', '\"\"'))) > 0"
    )


def _codings_expr(resource_expr: str, element_path: str) -> str:
    """``JSON[]`` of the codings an element path carries: ``CodeableConcept.coding``
    (an array or a single object) from every element, or the element itself
    when it is a ``Coding`` (``Encounter.class``, a path ending in ``coding``)."""
    elements = _elements_expr(resource_expr, element_path)
    concept = "json_extract(item, '$.coding')"
    inner = (
        f"CASE WHEN json_type(item, '$.coding') = 'ARRAY' THEN CAST({concept} AS JSON[]) "
        f"WHEN json_type(item, '$.coding') = 'OBJECT' THEN [{concept}] "
        "WHEN json_type(item, '$.code') = 'VARCHAR' THEN [item] ELSE CAST([] AS JSON[]) END"
    )
    return f"flatten(COALESCE(list_transform({elements}, lambda item: {inner}), []))"


def _profile_expr(resource_expr: str, url: str) -> str:
    profiles = f"from_json(json_extract_string({resource_expr}, '$.meta.profile[*]'), '[\"VARCHAR\"]')"
    return f"list_contains(COALESCE({profiles}, []::VARCHAR[]), {quote_sql_literal(url)})"


def _sql_scalar(item: Scalar) -> str | None:
    """A SQL literal for one typed predicate value (a ``decimal`` compares as
    its authored digits, cast numerically by the comparison)."""
    value = item.value
    if item.kind in ("string", "decimal", "datetime", "time"):
        return quote_sql_literal(str(value))
    if item.kind == "boolean":
        return "TRUE" if value else "FALSE"
    if item.kind == "integer":
        return quote_sql_literal(str(value))
    return None


def _string_compare(element: str, literal: str, equivalent: bool) -> str:
    if equivalent:
        return f"upper(trim({element})) = upper(trim({literal}))"
    return f"{element} = {literal}"


def _numeric_compare(element: str, literal: str, operator: str) -> str:
    left, right = f"TRY_CAST({element} AS DOUBLE)", f"TRY_CAST({literal} AS DOUBLE)"
    return f"{left} {operator} {right}"


def _predicate_expr(
    columns: _Columns, element_path: str, predicate: _t.Any, terms: _t.Mapping[str, _t.Any],
    vs_table: str, urls: set[str],
) -> str | InputReason | None:
    """The condition a record satisfies this predicate alone; ``None`` when the
    operator or value form is not evaluated; an :class:`InputReason` when a
    named input (the value set) is missing.

    A value set / code operand is named in the predicate by its declaration
    name AND the library that declares it; ``terms`` (the contract's terminology
    requirements by ``(library, name)``) supplies the URL or the code. A name
    no requirement declares under that library is not evaluated: it is never
    looked up under another library's same-named declaration.
    """
    if not predicate_is_evaluable(predicate):
        return None
    operator, value = predicate.operator, predicate.value
    items = value.items
    if value.type in ("valueset", "code"):
        term = terms.get((value.library, str(items[0].value)))
        if term is None or term.kind.value != value.type:
            return None
        codings = columns.of(_codings_expr(_RESOURCE, element_path))
        if term.kind is TerminologyKind.VALUESET:
            if not term.url:
                return InputReason.VALUESET_WITHOUT_URL
            if term.url not in urls:
                return InputReason.VALUESET_NOT_LOADED
            return _valueset_test(vs_table, term.url, codings)
        if term.code is None:
            return None
        return f"len(list_filter({codings}, lambda coding: COALESCE({_coding_test(term)}, FALSE))) > 0"
    element = "json_extract_string(element, '$')"
    if value.type == "list":
        test = "(" + " OR ".join(
            _string_compare(element, _sql_scalar(item), operator == "~in") for item in items
        ) + ")"
    elif value.type in ("datetime", "time"):
        test = f"{element} {operator} {_sql_scalar(items[0])}"
    elif value.type in ("string", "boolean"):
        test = _string_compare(element, _sql_scalar(items[0]), operator in ("~", "!~"))
        if operator in ("!=", "!~"):
            test = f"(NOT {test})"
    else:
        test = _numeric_compare(element, _sql_scalar(items[0]), operator)
    elements = columns.of(_elements_expr(_RESOURCE, element_path))
    return f"len(list_filter({elements}, lambda element: COALESCE({test}, FALSE))) > 0"


def _coding_test(terminology: _t.Any) -> str:
    test = f"json_extract_string(coding, '$.code') = {quote_sql_literal(str(terminology.code))}"
    if terminology.system:
        test += (
            " AND json_extract_string(coding, '$.system') = "
            + quote_sql_literal(str(terminology.system))
        )
    return test


def _pairs_expr(codings: str) -> str:
    """``VARCHAR[]`` of ``system|code`` for the codings (no subquery: DuckDB
    forbids a subquery inside a lambda)."""
    return (
        f"list_transform({codings}, lambda coding: COALESCE(json_extract_string(coding, '$.system'), '') "
        f"|| '|' || COALESCE(json_extract_string(coding, '$.code'), ''))"
    )


def _valueset_test(vs_table: str, url: str, codings: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM {vs_table} AS vs WHERE vs.valueset_url = {quote_sql_literal(url)} "
        f"AND list_contains(list_transform({codings}, lambda coding: "
        "json_extract_string(coding, '$.code')), vs.code) "
        f"AND (vs.system IS NULL OR list_contains({_pairs_expr(codings)}, vs.system || '|' || vs.code)))"
    )


#: the R4 literal-reference grammar the engine's ``resolve()`` reads
#: (``fhir4ds/cql/loader/fhir_loader.py``): ``Type/id`` with an optional absolute
#: base and an optional ``/_history/{version}``
_REFERENCE_TYPED = (
    r"^(https?://[^[:space:]]*/)?[A-Za-z][A-Za-z0-9]*/[A-Za-z0-9.-]{1,64}(/_history/[A-Za-z0-9.-]{1,64})?$"
)
#: a bare id and a bundle-local ``urn:uuid:`` name a resource of ANY type
_REFERENCE_BARE = r"^[A-Za-z0-9.-]{1,64}$"
_REFERENCE_URN = r"^urn:uuid:[A-Za-z0-9.-]{1,64}$"


def _reference_keys_expr(resource_expr: str, element_path: str) -> str:
    """``VARCHAR[]`` of ``Type|id`` keys for the references at ``element_path``
    (repeated or single; a ``Reference`` object or the reference string itself).

    The reading of the engine's ``resolve()``: ``/_history/{version}`` resolves
    to the stored version, a bare id and ``urn:uuid:`` name a resource of any
    type by id. A string outside the R4 reference grammar (``#fragment``, an
    empty segment, a trailing slash) names nothing and yields no key.
    """
    elements = _elements_expr(resource_expr, element_path)
    reference = (
        "COALESCE(json_extract_string(item, '$.reference'), "
        "CASE WHEN json_type(item, '$') = 'VARCHAR' THEN json_extract_string(item, '$') END)"
    )
    path = f"regexp_replace({reference}, '/_history/[^/]+$', '')"
    bare = f"({reference} ~ {quote_sql_literal(_REFERENCE_BARE)} OR {reference} ~ {quote_sql_literal(_REFERENCE_URN)})"
    typed = f"CASE WHEN {bare} THEN '' ELSE split_part({path}, '/', -2) END"
    identity = f"regexp_replace(split_part({path}, '/', -1), '^urn:uuid:', '')"
    well_formed = (
        f"({reference} ~ {quote_sql_literal(_REFERENCE_TYPED)} OR {bare})"
    )
    return (
        f"list_transform(list_filter({elements}, lambda item: {reference} IS NOT NULL AND {well_formed}), "
        f"lambda item: {typed} || '|' || {identity})"
    )


@dataclass(frozen=True)
class ReferenceResolution:
    """A reference requirement's second count: the record has at least one
    reference that names a stored resource (``resolved_records``). ``keys`` is
    the column holding its ``Type|id`` keys (:func:`_reference_keys_expr`)."""

    keys: str


class _Columns:
    """Names each distinct extraction from the resource once.

    The grouped query materializes one row per record of the type with one
    column per extraction (``_Columns.of``); the conditions read those columns,
    so an extraction costs one pass over the document, whatever the number of
    conditions and value-set codes that read it.
    """

    def __init__(self) -> None:
        self._names: dict[str, str] = {}
        self.expressions: list[str] = []

    def of(self, expression: str) -> str:
        name = self._names.get(expression)
        if name is None:
            name = f"{_ROWS}.{quote_identifier(f'x_{len(self.expressions)}')}"
            self._names[expression] = name
            self.expressions.append(expression)
        return name


def build_grouped_query(
    source_table: str, patient_column: str, resource_type: str, conditions: _t.Sequence[str],
    extractions: _t.Sequence[str] = (),
) -> str:
    """The one grouped query for a resource type (plan §5.4).

    ``extractions`` are JSON read from the resource: each becomes one column
    of a materialized row set, evaluated once per record. ``conditions`` are
    boolean SQL fragments over those columns (or a :class:`ReferenceResolution`
    over one of them); each is evaluated once per record inside the row
    subquery, and the three grouped counts over it (records, distinct patients,
    the patients) read that column. A condition's extraction is therefore never
    repeated per count nor per value-set code of a membership test. A
    ``ReferenceResolution`` unnests its key column once per record and asks
    whether any key names a stored resource (an equality semi-join). The table,
    the patient column and every literal are quoted (INV-5).
    """
    table = quote_identifier(source_table)
    patient = f"{_AGG}.{quote_identifier(patient_column)}"
    row = _RESOURCE
    extracted = ",\n  ".join(
        f"{expression} AS {quote_identifier(f'x_{index}')}"
        for index, expression in enumerate(extractions)
    )
    cte = (
        f"WITH {_ROWS} AS MATERIALIZED (\n  SELECT {row}"
        + (",\n  " + extracted if extracted else "")
        + f",\n  {quote_identifier(patient_column)} AS {quote_identifier('patient')}\n"
        f"  FROM {table} AS {_ROWS} WHERE {_ROWS}.{quote_identifier('resourceType')} = "
        f"{quote_sql_literal(resource_type)}\n)"
    )
    patient = f"{_AGG}.{quote_identifier('patient')}"
    row_columns = [f"{_ROWS}.{quote_identifier('patient')}"]
    columns = ["count(*) AS total", f"count(DISTINCT {patient}) AS total_patients"]
    resolutions: list[tuple[str, str]] = []
    target = _TARGET
    for index, condition in enumerate(conditions):
        if isinstance(condition, ReferenceResolution):
            # the key column travels through the row subquery to its lateral
            key = quote_identifier(condition.keys.rsplit(".", 1)[-1].strip('"'))
            row_columns.append(condition.keys)
            resolutions.append(_resolution_join(table, target, f"previous.{key}", index))
        else:
            row_columns.append(f"({condition}) AS c_{index}")
        columns.append(f"count(*) FILTER (WHERE c_{index}) AS m_{index}")
        columns.append(f"count(DISTINCT CASE WHEN c_{index} THEN {patient} END) AS p_{index}")
        # which patients: what the report's relevance projection reads
        columns.append(
            f"COALESCE(list(DISTINCT CASE WHEN c_{index} THEN {patient} END) "
            f"FILTER (WHERE c_{index}), []) AS l_{index}"
        )
    rows = f"SELECT {', '.join(row_columns)} FROM {_ROWS}"
    for column, lateral in resolutions:
        rows = f"SELECT previous.*, {column} FROM ({rows}) AS previous {lateral}"
    return cte + "\n" + "SELECT " + ",\n  ".join(columns) + f"\nFROM ({rows}) AS {_AGG}"


def _resolution_join(table: str, target: str, keys: str, index: int) -> tuple[str, str]:
    """``LEFT JOIN LATERAL`` adding ``c_{index}``: whether any ``Type|id`` key of
    the record names a stored resource (a bare ``|id`` key: of any type)."""
    key = _KEY
    name = quote_identifier(f"r_{index}")
    resolved = (
        f"SELECT COALESCE(bool_or(EXISTS (SELECT 1 FROM {table} AS {target} "
        f"WHERE {target}.{quote_identifier('id')} = split_part({key}, '|', 2) "
        f"AND (split_part({key}, '|', 1) = '' "
        f"OR {target}.{quote_identifier('resourceType')} = split_part({key}, '|', 1)))), FALSE) AS resolved "
        f"FROM unnest({keys}) AS u({key})"
    )
    return (
        f"COALESCE({name}.resolved, FALSE) AS c_{index}",
        f"LEFT JOIN LATERAL ({resolved}) AS {name} ON TRUE",
    )


def _patient_column(connection: _t.Any, source_table: str) -> str:
    columns = {
        column[0].lower()
        for column in connection.execute(
            f"SELECT * FROM {quote_identifier(source_table)} LIMIT 0"
        ).description
    }
    for name in ("patient_id", "patient_ref"):
        if name in columns:
            return name
    raise ValueError(
        f"snapshot table {source_table!r} has neither a patient_id nor a patient_ref column"
    )


def _valueset_urls(connection: _t.Any, valueset_table: str) -> set[str]:
    """URLs the ValueSet table holds rows for. ``valueset_table`` is the table the
    caller loaded (a bare name is the connection's own table); it is looked up
    by that identity only, never discovered under the same name in another
    catalog. A table that is not there is an empty set: no value set is loaded."""
    if not table_exists(connection, quote_identifier(valueset_table)):
        return set()
    return {
        row[0]
        for row in connection.execute(
            f"SELECT DISTINCT valueset_url FROM {quote_identifier(valueset_table)} "
            "WHERE valueset_url IS NOT NULL"
        ).fetchall()
    }


@dataclass
class _Planned:
    """A requirement whose condition will run in its type's grouped query."""

    assessment: RequirementAssessment
    condition: str | ReferenceResolution
    #: reference kind: a second condition, the resolving records
    resolved_condition: ReferenceResolution | None = None


def _plan(
    requirement: Requirement,
    urls: set[str],
    terms: _t.Mapping[str, _t.Any],
    table: str,
    vs_table: str,
    columns: _Columns,
) -> _Planned | RequirementAssessment:
    """Decide what answers a requirement; build its SQL condition when it has one."""
    def unavailable(reason: InputReason, detail: str = "") -> RequirementAssessment:
        return RequirementAssessment(
            requirement.id, requirement.kind.value, requirement.resource_type,
            AssessmentStatus.UNAVAILABLE, None, (UnavailableInput(reason, detail),),
            None, None, None, None,
        )

    resource_type = requirement.resource_type
    if resource_type is None:
        return RequirementAssessment(
            requirement.id, requirement.kind.value, None, AssessmentStatus.NOT_APPLICABLE,
            None, (UnavailableInput(InputReason.NO_RESOURCE_TYPE, requirement.kind.value),),
            None, None, None, None,
        )
    kind, element_path = requirement.kind, requirement.element_path
    base = {"assessed_records": None, "unavailable_inputs": (), "resolved_records": None,
                "resolved_distinct_patients": None}
    if kind is RequirementKind.RESOURCE:
        return _Planned(RequirementAssessment(
            requirement.id, kind.value, resource_type, AssessmentStatus.ASSESSED,
            matching_records=None, distinct_patients=None, **base), "TRUE")
    if kind is RequirementKind.PROFILE:
        profile = requirement.profile
        if profile is None or not profile.url:
            return unavailable(InputReason.PROFILE_WITHOUT_URL)
        assessment = RequirementAssessment(
            requirement.id, kind.value, resource_type, AssessmentStatus.ASSESSED,
            matching_records=None, distinct_patients=None,
            informational=not profile.meta_profile_filter, **base)
        return _Planned(assessment, columns.of(_profile_expr(_RESOURCE, profile.url)))
    if kind is RequirementKind.TERMINOLOGY:
        terminology = requirement.terminology
        if terminology is None:
            return unavailable(InputReason.NO_ELEMENT_PATH, "terminology")
        if terminology.kind is TerminologyKind.CODESYSTEM:
            return unavailable(InputReason.CODESYSTEM_NOT_ASSESSED, terminology.id)
        if not element_path:
            return unavailable(InputReason.NO_ELEMENT_PATH, "terminology element")
        if terminology.kind is TerminologyKind.VALUESET:
            if not terminology.url:
                return unavailable(InputReason.VALUESET_WITHOUT_URL, terminology.id)
            if terminology.url not in urls:
                return unavailable(InputReason.VALUESET_NOT_LOADED, terminology.url)
            test = None
        elif terminology.kind is TerminologyKind.CODE:
            test = _coding_test(terminology)
        codings = columns.of(_codings_expr(_RESOURCE, element_path))
        if test is None:
            condition = _valueset_test(vs_table, str(terminology.url), codings)
        else:
            condition = f"len(list_filter({codings}, lambda coding: COALESCE({test}, FALSE))) > 0"
        return _Planned(RequirementAssessment(
            requirement.id, kind.value, resource_type, AssessmentStatus.ASSESSED,
            matching_records=None, distinct_patients=None, **base), condition)
    if kind is RequirementKind.ELEMENT:
        if not element_path:
            return unavailable(InputReason.NO_ELEMENT_PATH, "element")
        return _Planned(RequirementAssessment(
            requirement.id, kind.value, resource_type, AssessmentStatus.ASSESSED,
            matching_records=None, distinct_patients=None, **base),
            columns.of(_populated_expr(_RESOURCE, element_path)))
    if kind is RequirementKind.PREDICATE:
        if not element_path or requirement.predicate is None:
            return unavailable(InputReason.NO_ELEMENT_PATH, "predicate element")
        outcome = _predicate_expr(
            columns, element_path, requirement.predicate, terms, vs_table, urls)
        if outcome is None:
            return unavailable(
                InputReason.PREDICATE_NOT_EVALUABLE,
                f"{requirement.predicate.operator} <{requirement.predicate.value.type}>",
            )
        if isinstance(outcome, InputReason):
            return unavailable(outcome, requirement.predicate.value.text)
        condition = outcome
        return _Planned(RequirementAssessment(
            requirement.id, kind.value, resource_type, AssessmentStatus.ASSESSED,
            matching_records=None, distinct_patients=None, **base), condition)
    if kind is RequirementKind.REFERENCE:
        if not element_path:
            return unavailable(InputReason.NO_ELEMENT_PATH, "reference element")
        return _Planned(RequirementAssessment(
            requirement.id, kind.value, resource_type, AssessmentStatus.ASSESSED,
            matching_records=None, distinct_patients=None, **base),
            columns.of(_populated_expr(_RESOURCE, element_path)),
            ReferenceResolution(columns.of(_reference_keys_expr(_RESOURCE, element_path))))
    return RequirementAssessment(
        requirement.id, kind.value, resource_type, AssessmentStatus.NOT_APPLICABLE,
        None, (UnavailableInput(InputReason.CONTEXT_NOT_ASSESSED, kind.value),),
        None, None, None, None,
    )


def assess_workload(
    contract: WorkloadContract,
    connection: _t.Any,
    *,
    source_table: str = "resources",
    valueset_table: str = DEFAULT_VALUESET_TABLE,
    loaded_valuesets: _t.Collection[str] = (),
    population_flags: _t.Mapping[str, _t.Any] | None = None,
) -> WorkloadAssessment:
    """Answer every requirement of ``contract`` on the snapshot ``source_table``.

    The table carries ``id, resourceType, resource, patient_id|patient_ref`` as
    the quality report reads it. Value sets are read from ``valueset_table``
    (the table ``FHIRDataLoader.load_valuesets`` writes); a value set that
    table holds no row for is ``valueset_not_loaded`` unless it is named in
    ``loaded_valuesets`` (loaded with an empty expansion, so zero is measured).

    One grouped query per resource type; the result is sorted by requirement id
    and two runs on the same inputs are byte-identical (AC-4).
    ``population_flags`` is a ``PopulationRun.to_dict()`` (validated here) and
    travels into the assessment unchanged.
    """
    flags = _validated_population_flags(population_flags)

    vs_table = quote_identifier(valueset_table)
    patient_column = _patient_column(connection, source_table)
    urls = _valueset_urls(connection, valueset_table) | set(loaded_valuesets)
    # by declaring library AND name: two libraries may declare the same name
    terms = {
        (requirement.terminology.library, requirement.terminology.id): requirement.terminology
        for requirement in contract.requirements
        if requirement.terminology is not None
    }
    results: dict[str, RequirementAssessment] = {}
    planned: dict[str, tuple[_Columns, list[_Planned]]] = {}
    columns_of = {
        resource_type: _Columns()
        for resource_type in sorted({str(r.resource_type) for r in contract.requirements})
    }
    for requirement in contract.requirements:
        outcome = _plan(
            requirement, urls, terms, source_table, vs_table, columns_of[str(requirement.resource_type)])
        if isinstance(outcome, _Planned):
            results[requirement.id] = outcome.assessment
            planned.setdefault(str(requirement.resource_type), (columns_of[str(requirement.resource_type)], []))[1].append(outcome)
        else:
            results[requirement.id] = outcome
    for resource_type in sorted(planned):
        columns, entries = planned[resource_type]
        conditions: list[str] = []
        owners: list[tuple[_Planned, bool]] = []
        for entry in entries:
            conditions.append(entry.condition)
            owners.append((entry, False))
            if entry.resolved_condition is not None:
                conditions.append(entry.resolved_condition)
                owners.append((entry, True))
        sql = build_grouped_query(
            source_table, patient_column, resource_type, conditions, columns.expressions)
        row = connection.execute(sql).fetchone()
        total = int(row[0])
        for entry in entries:
            results[entry.assessment.requirement_id] = dataclasses.replace(
                entry.assessment, assessed_records=total)
        for index, (entry, resolved) in enumerate(owners):
            matching, patients = int(row[2 + 3 * index]), int(row[3 + 3 * index])
            patient_list = tuple(sorted(p for p in row[4 + 3 * index] if p is not None))
            current = results[entry.assessment.requirement_id]
            if resolved:
                results[entry.assessment.requirement_id] = dataclasses.replace(
                    current, resolved_records=matching, resolved_distinct_patients=patients)
            else:
                results[entry.assessment.requirement_id] = dataclasses.replace(
                    current, matching_records=matching, distinct_patients=patients,
                    matching_patients=patient_list)
    ordered = tuple(results[key] for key in sorted(results))
    return WorkloadAssessment(ASSESSMENT_SCHEMA_VERSION, contract, ordered, flags)


def _validated_population_flags(data: _t.Mapping[str, _t.Any] | None) -> dict[str, _t.Any] | None:
    """A ``PopulationRun`` mapping (``populations``, ``flags``) as plain JSON, or
    ``None``. A malformed one is a ``ValueError`` naming the patient."""
    if data is None:
        return None
    try:
        populations = data["populations"]
        flags = data["flags"]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"population_flags is not a population run: {exc!r}") from exc
    if not isinstance(populations, list) or not all(isinstance(p, str) for p in populations) \
            or not isinstance(flags, dict):
        raise ValueError("population_flags is not a population run (populations list, flags mapping)")
    clean: dict[str, dict[str, bool]] = {}
    for pid, row in flags.items():
        if not isinstance(pid, str) or not isinstance(row, dict):
            raise ValueError(f"population_flags for patient {pid!r} is not a mapping of Booleans")
        clean[pid] = {}
        for label, value in row.items():
            if not isinstance(value, bool):
                raise ValueError(f"population flag {label!r} for patient {pid!r} is not a Boolean")
            clean[pid][str(label)] = value
    return {"populations": list(populations), "flags": clean}
