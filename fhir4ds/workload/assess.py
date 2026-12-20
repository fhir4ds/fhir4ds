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

import json
import re
import typing as _t
from dataclasses import dataclass
from enum import Enum

from ..sources.base import quote_identifier, quote_sql_literal
from .contract import Requirement, RequirementKind, TerminologyKind, WorkloadContract

__all__ = [
    "ASSESSMENT_SCHEMA_VERSION",
    "AssessmentStatus",
    "InputReason",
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
_NUMERIC_OPERATORS = frozenset({"<", "<=", ">", ">=", "=", "!="})
_SCALAR_VALUE_TYPES = frozenset({"string", "integer", "decimal", "boolean", "datetime", "time"})
_ISO = re.compile(r"^[0-9]{4}(-[0-9]{2}(-[0-9]{2}(T[0-9]{2}(:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?)?)?)?)?(Z|[+-][0-9]{2}:[0-9]{2})?$|^T[0-9]{2}(:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?)?$")


def _json_path(element_path: str) -> str:
    """``$.a[*].b[*]`` for ``a.b``: every level may be multi-valued in the data.

    Raises ``ValueError`` for a path segment that is not an FHIR element name:
    the path comes from the contract (CQL) and is data, never SQL.
    """
    segments = element_path.split(".")
    for segment in segments:
        if not _SEGMENT.match(segment):
            raise ValueError(f"element path segment {segment!r} is not an element name")
    return "$." + "[*].".join(segments)


def _value_expr(resource_expr: str, element_path: str) -> str:
    """The value at ``element_path``: flattened over every multi-valued level;
    a scalar or object when no level is an array in this record (``[*]`` on a
    non-array answers ``[]``)."""
    wild = f"json_extract({resource_expr}, {quote_sql_literal(_json_path(element_path))})"
    plain = (
        f"json_extract({resource_expr}, "
        f"{quote_sql_literal('$.' + '.'.join(element_path.split('.')))})"
    )
    return f"CASE WHEN ({wild})::VARCHAR = '[]' THEN {plain} ELSE {wild} END"


def _elements_expr(resource_expr: str, element_path: str) -> str:
    """A ``JSON[]`` of the elements at ``element_path``: the array's items when
    it is an array, else the single value (an empty ``[]`` when absent)."""
    value = _value_expr(resource_expr, element_path)
    return f"COALESCE(TRY_CAST({value} AS JSON[]), CASE WHEN {value} IS NULL THEN [] ELSE [{value}] END)"


def _populated_expr(resource_expr: str, element_path: str) -> str:
    value = _value_expr(resource_expr, element_path)
    text = f"({value})::VARCHAR"
    return (
        f"({value} IS NOT NULL AND {text} IS NOT NULL AND {text} NOT IN "
        f"('null', '[]', '{{}}', '\"\"'))"
    )


def _codings_expr(resource_expr: str, element_path: str) -> str:
    """``JSON[]`` of the codings an element path carries (``CodeableConcept.coding``
    at every level, or the path itself when it ends in ``coding``)."""
    elements = _elements_expr(resource_expr, element_path)
    if element_path.split(".")[-1] == "coding":
        return elements
    inner = (
        "COALESCE(TRY_CAST(json_extract(element, '$.coding') AS JSON[]), "
        "CASE WHEN json_extract(element, '$.coding') IS NULL THEN [] "
        "ELSE [json_extract(element, '$.coding')] END)"
    )
    return f"flatten(list_transform({elements}, element -> {inner}))"


def _profile_expr(resource_expr: str, url: str) -> str:
    profiles = f"from_json(json_extract_string({resource_expr}, '$.meta.profile[*]'), '[\"VARCHAR\"]')"
    return f"list_contains(COALESCE({profiles}, []::VARCHAR[]), {quote_sql_literal(url)})"


def _unquote_string(text: str) -> str | None:
    """The CQL string literal ``'it''s'`` -> ``it's``; ``None`` when not one."""
    if len(text) >= 2 and text.startswith("'") and text.endswith("'"):
        return text[1:-1].replace("''", "'")
    return None


def _list_items(text: str) -> list[str] | None:
    """``{a, b}`` -> ``['a', 'b']``; ``None`` when not a list display."""
    body = text.strip()
    if not (body.startswith("{") and body.endswith("}")):
        return None
    inner = body[1:-1].strip()
    return [item.strip() for item in inner.split(",")] if inner else []


def _sql_scalar(value_type: str, text: str) -> str | None:
    """A SQL literal for a predicate value, or ``None`` for a form not evaluated."""
    if value_type == "string":
        unquoted = _unquote_string(text)
        return quote_sql_literal(unquoted) if unquoted is not None else None
    if value_type == "boolean":
        return "TRUE" if text == "true" else "FALSE" if text == "false" else None
    if value_type in ("integer", "decimal"):
        return quote_sql_literal(text) if re.fullmatch(r"-?\d+(\.\d+)?", text) else None
    if value_type in ("datetime", "time"):
        # CQL partial dateTimes order correctly as ISO text
        body = text[1:] if text.startswith("@") else ""
        return quote_sql_literal(body) if _ISO.match(body) else None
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
    name; ``terms`` (the contract's terminology requirements by name) supplies
    the URL or the code.
    """
    operator, value = predicate.operator, predicate.value
    if predicate.kind == "temporal":
        return None
    if value.type in ("valueset", "code") and operator in ("in", "~in", "=", "~"):
        term = terms.get(value.text.strip('"'))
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
        return f"len(list_filter({codings}, coding -> COALESCE({_coding_test(term)}, FALSE))) > 0"
    test: str | None
    if value.type == "list":
        items = _list_items(value.text)
        if items is None or operator not in ("in", "~in"):
            return None
        literals = [_sql_scalar(_item_type(item), item) for item in items]
        if any(literal is None for literal in literals):
            return None
        element = "json_extract_string(element, '$')"
        test = "(" + " OR ".join(
            _string_compare(element, literal, operator == "~in")
            for literal in literals if literal is not None
        ) + ")"
    elif value.type in _SCALAR_VALUE_TYPES:
        literal = _sql_scalar(value.type, value.text)
        if literal is None:
            return None
        element = "json_extract_string(element, '$')"
        if value.type in ("datetime", "time"):
            if operator not in _NUMERIC_OPERATORS:
                return None
            test = f"{element} {operator} {literal}"
        elif value.type in ("string", "boolean"):
            if operator not in ("=", "!=", "~", "!~"):
                return None
            test = _string_compare(element, literal, operator in ("~", "!~"))
            if operator in ("!=", "!~"):
                test = f"(NOT {test})"
        else:
            if operator not in _NUMERIC_OPERATORS:
                return None
            test = _numeric_compare(element, literal, operator)
    else:
        return None
    elements = columns.of(_elements_expr(_RESOURCE, element_path))
    return f"len(list_filter({elements}, element -> COALESCE({test}, FALSE))) > 0"


def _item_type(text: str) -> str:
    if _unquote_string(text) is not None:
        return "string"
    if text in ("true", "false"):
        return "boolean"
    return "decimal"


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
        f"list_transform({codings}, coding -> COALESCE(json_extract_string(coding, '$.system'), '') "
        f"|| '|' || COALESCE(json_extract_string(coding, '$.code'), ''))"
    )


def _valueset_test(vs_table: str, url: str, codings: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM {vs_table} AS vs WHERE vs.valueset_url = {quote_sql_literal(url)} "
        f"AND list_contains(list_transform({codings}, coding -> "
        "json_extract_string(coding, '$.code')), vs.code) "
        f"AND (vs.system IS NULL OR list_contains({_pairs_expr(codings)}, vs.system || '|' || vs.code)))"
    )


def _reference_test(table: str, resource_expr: str, element_path: str) -> str:
    # a plain path: the reference element is single-valued where it is read
    _json_path(element_path)  # validates the segments
    plain = "$." + ".".join(element_path.split("."))
    reference = (
        f"COALESCE(json_extract_string({resource_expr}, {quote_sql_literal(plain + '.reference')}), "
        f"json_extract_string({resource_expr}, {quote_sql_literal(plain)}))"
    )
    return (
        f"len(string_split({reference}, '/')) = 2 AND EXISTS ("
        f"SELECT 1 FROM {table} AS target WHERE target.{quote_identifier('resourceType')} = "
        f"split_part({reference}, '/', 1) AND target.{quote_identifier('id')} = "
        f"split_part({reference}, '/', 2))"
    )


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
    boolean SQL fragments over those columns; each is evaluated once per record
    inside the row subquery, and the three grouped counts over it (records,
    distinct patients, the patients) read that column. A condition's extraction
    is therefore never repeated per count nor per value-set code of a
    membership test. The table, the patient column and every literal are quoted
    (INV-5).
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
        + f",\n  {_ROWS}.0"  # placeholder, replaced below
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
    for index, condition in enumerate(conditions):
        row_columns.append(f"({condition}) AS c_{index}")
        columns.append(f"count(*) FILTER (WHERE c_{index}) AS m_{index}")
        columns.append(f"count(DISTINCT CASE WHEN c_{index} THEN {patient} END) AS p_{index}")
        # which patients: what the report's relevance projection reads
        columns.append(
            f"COALESCE(list(DISTINCT CASE WHEN c_{index} THEN {patient} END) "
            f"FILTER (WHERE c_{index}), []) AS l_{index}"
        )
    rows = f"SELECT {', '.join(row_columns)} FROM {_ROWS}"
    return cte + "\n" + "SELECT " + ",\n  ".join(columns) + f"\nFROM ({rows}) AS {_AGG}"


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


def _table_exists(connection: _t.Any, name: str) -> bool:
    return bool(connection.execute(
        "SELECT count(*) FROM duckdb_tables() WHERE table_name = ?", [name]
    ).fetchone()[0])


def _valueset_urls(connection: _t.Any, valueset_table: str) -> set[str]:
    if not _table_exists(connection, valueset_table):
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
    condition: str
    #: reference kind: a second condition, the resolving records
    resolved_condition: str | None = None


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
            condition = f"len(list_filter({codings}, coding -> COALESCE({test}, FALSE))) > 0"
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
            _reference_test(table, _RESOURCE, element_path))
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
    import dataclasses

    vs_table = quote_identifier(valueset_table)
    patient_column = _patient_column(connection, source_table)
    urls = _valueset_urls(connection, valueset_table) | set(loaded_valuesets)
    terms = {
        requirement.terminology.id: requirement.terminology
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
