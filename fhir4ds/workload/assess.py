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

The assessment carries the identity envelope of what it was computed from
(:class:`fhir4ds.workload.identity.WorkloadIdentity`: workload, contract hash,
snapshot, loaded terminology). ``snapshot_identity`` is required — the file's
sha256 (``file_snapshot_identity``) or a name for an in-memory connection — and
a ``population_flags`` baseline is accepted only when its envelope shares the
workload, contract hash, snapshot and terminology (PR119-R08).

Invariants kept here: every identifier passes ``quote_identifier`` and every
literal ``quote_sql_literal`` (INV-5); contract text comes from CQL and is
treated as data; nothing workload-specific (INV-9).
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import re
import typing as _t
from dataclasses import dataclass
from enum import Enum

from ..sources.base import quote_identifier, quote_sql_literal
from .contract import (
    Requirement,
    RequirementKind,
    RequirementStatus,
    Scalar,
    TerminologyKind,
    WorkloadContract,
    predicate_is_evaluable,
)
from .identity import (
    SnapshotIdentity,
    WorkloadIdentity,
    normalize_snapshot_identity,
    verify_identity,
)
from .replay import PopulationRun, table_exists

__all__ = [
    "ASSESSMENT_SCHEMA_VERSION",
    "ASSESS_MAX_THREADS",
    "ASSESS_ALLOCATOR_FLUSH_THRESHOLD",
    "AssessmentStatus",
    "InputReason",
    "ReferenceResolution",
    "RequirementAssessment",
    "SnapshotIdentity",
    "UnavailableInput",
    "WorkloadAssessment",
    "assess_workload",
    "build_grouped_query",
    "build_record_query",
    "patient_record_counts",
    "record_evidence",
    "RecordEvidence",
]

#: schema 2 adds ``identity`` (the envelope, PR119-R08); a schema-1 file has no
#: snapshot binding and is refused by the report projection
ASSESSMENT_SCHEMA_VERSION = "2"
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

#: QA-D16-002 (v0.0.33): the grouped query holds one JSON extraction per
#: requirement per thread, and DuckDB gives every thread its own allocator
#: whose blocks stay mapped until the allocator is flushed (the
#: ``allocator_flush_threshold``: "peak allocation threshold at which to flush
#: the allocator after completing a task", 128 MiB by default;
#: duckdb.org/docs/…/configuration/overview). With ``threads`` at the default
#: (one per CPU core) one grouped statement over 13 rows mapped +106 GB of
#: address space on 32 cores — +3 GB per thread — and could not run under the
#: repository's own 64 GB ``capped.sh`` floor. The assessment is one grouped
#: statement per resource type, so a few threads bound the address space at
#: little cost; both settings are restored after the statements run.
ASSESS_MAX_THREADS = 4
ASSESS_ALLOCATOR_FLUSH_THRESHOLD = "8MB"


class SettingUnitError(ValueError):
    """A DuckDB setting value in a form the assessment does not read; the
    message names the setting and the value (REV2C-018)."""


_SETTING_FACTORS = {"B": 1, "KB": 10**3, "MB": 10**6, "GB": 10**9,
                    "KIB": 1 << 10, "MIB": 1 << 20, "GIB": 1 << 30}


def setting_to_bytes(text: str, setting: str) -> int:
    """Bytes of a DuckDB size setting (``'7.6 MiB'``, ``'134217728B'``)."""
    rendered = text.strip()
    digits = "".join(ch for ch in rendered if ch.isdigit() or ch == ".")
    unit = rendered[len(digits):].strip().upper()
    factor = _SETTING_FACTORS.get(unit)
    if not digits or factor is None:
        raise SettingUnitError(
            f"setting {setting} has the value {text!r}, whose size unit is not one of "
            f"{sorted(_SETTING_FACTORS)}")
    return int(float(digits) * factor)


@contextlib.contextmanager
def _bounded_address_space(connection: _t.Any) -> _t.Iterator[None]:
    """Run the grouped statements with ``threads`` and the allocator flush
    threshold capped; a caller's lower setting is kept, and both values are
    restored on exit (also on an error)."""
    def setting(name: str) -> str:
        return str(connection.execute(
            f"SELECT current_setting({quote_sql_literal(name)})").fetchone()[0])

    def restore() -> None:
        for name, value in previous.items():
            literal = value if name == "threads" and value.isdigit() else quote_sql_literal(value)
            connection.execute(f"SET {name} = {literal}")

    previous = {name: setting(name) for name in ("threads", "allocator_flush_threshold")}
    try:
        threads = min(int(float(previous["threads"])), ASSESS_MAX_THREADS)
        connection.execute(f"SET threads = {threads}")
        if (setting_to_bytes(previous["allocator_flush_threshold"], "allocator_flush_threshold")
                > setting_to_bytes(ASSESS_ALLOCATOR_FLUSH_THRESHOLD, "allocator_flush_threshold")):
            connection.execute(
                f"SET allocator_flush_threshold = '{ASSESS_ALLOCATOR_FLUSH_THRESHOLD}'")
    except BaseException:
        restore()
        raise
    try:
        yield
    finally:
        restore()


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
    """The contract plus its answer on one snapshot (schema version 2)."""

    schema_version: str
    contract: WorkloadContract
    requirements: tuple[RequirementAssessment, ...]
    #: what the assessment was computed from: workload, contract hash, the
    #: snapshot's identity and the loaded terminology
    identity: WorkloadIdentity
    #: a baseline run whose envelope shares this assessment's workload, contract
    #: hash, snapshot and terminology: per-patient population flags, which let
    #: the report say whether a patient is in a population; ``None`` without one
    population_flags: PopulationRun | None = None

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
            "identity": self.identity.to_dict(),
            "workload": contract["workload"],
            "contract": contract,
            "requirements": requirements,
        }
        if self.population_flags is not None:
            result["population_flags"] = self.population_flags.to_dict()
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


def _string_compare(element: str, text: str, equivalent: bool) -> str:
    """A String against ``text``: by CQL equality (exact), or by CQL String
    equivalence (case-folded, whitespace collapsed; CQL 1.5 §9.6) — the key
    the named-code path compares with."""
    if equivalent:
        return f"{_equivalence_key_sql(element)} = {quote_sql_literal(_equivalence_key(text))}"
    return f"{element} = {quote_sql_literal(text)}"


#: the implementation's decimal scale (the engine's DECIMAL(38,8) doctrine)
_DECIMAL_SCALE = 8
_DECIMAL_WIDTH = 38


def _exact_numeric_type(kind: str, literal: str) -> str:
    """The exact SQL type a numeric predicate compares in. An ``integer`` is
    an exact 128-bit integer; a ``decimal`` is a DECIMAL with the
    implementation's scale, widened to the literal's own fractional digits
    (never narrowed by the width). DOUBLE would make 9007199254740995 equal
    9007199254740996 and 0.10000000000000001 equal 0.1 (CR-002)."""
    if kind == "integer":
        return "HUGEINT"
    fraction = len(literal.partition(".")[2])
    scale = min(max(_DECIMAL_SCALE, fraction), _DECIMAL_WIDTH - 1)
    return f"DECIMAL({_DECIMAL_WIDTH},{scale})"


def _numeric_compare(element: str, literal: str, operator: str, kind: str) -> str:
    exact = _exact_numeric_type(kind, literal)
    left, right = f"TRY_CAST({element} AS {exact})", f"TRY_CAST({literal} AS {exact})"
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
        # the operand is named in the contract by its declaration name and library
        term = terms.get((value.library, str(items[0].value)))
        if term is None or term.kind.value != value.type:
            return None
        codings = _codings_expr(_RESOURCE, element_path)
        if term.kind is TerminologyKind.VALUESET:
            if not term.url:
                return InputReason.VALUESET_WITHOUT_URL
            if term.url not in urls:
                return InputReason.VALUESET_NOT_LOADED
            return _valueset_test(
                vs_table, term.url, columns.of(codings), equivalent=operator == "~in")
        # the per-coding states are ONE column over the codings expression
        # itself: a sibling column of the row set cannot be read while built
        return _named_code_condition(columns, codings, term, operator)
    element = "json_extract_string(element, '$')"
    if value.type == "list":
        # a String member by CQL String equality / equivalence, any other
        # scalar member by its text
        test = "(" + " OR ".join(
            _string_compare(element, str(item.value), operator == "~in") if item.kind == "string"
            else f"{element} = {_sql_scalar(item)}"
            for item in items
        ) + ")"
    elif value.type in ("datetime", "time"):
        # ``!=`` is negated once, below, as the three-valued ``not =``
        test = f"{element} {'=' if operator == '!=' else operator} {_sql_scalar(items[0])}"
    elif value.type == "string":
        test = _string_compare(element, str(items[0].value), operator in ("~", "!~"))
    elif value.type == "boolean":
        test = f"TRY_CAST({element} AS BOOLEAN) = {_sql_scalar(items[0])}"
    else:
        # the number's own digits: ``json_extract_string`` renders a JSON
        # number through DOUBLE and loses them; a non-number stays itself and
        # the TRY_CAST answers NULL (CR-002)
        test = _numeric_compare("(element)::VARCHAR", _sql_scalar(items[0]),
                                "=" if operator == "!=" else operator, value.type)
    # a JSON-null element is a null operand: the comparison is null (§9.1)
    test = f"CASE WHEN json_type(element, '$') = 'NULL' THEN NULL ELSE ({test}) END"
    elements = columns.of(_elements_expr(_RESOURCE, element_path))
    if operator in ("!=", "!~"):
        # A record with no element at the path, or a JSON-null one, is a null
        # operand (§9.1). ``!=`` is the three-valued negation of ``=`` (null
        # when ``=`` is, §9.2); ``!~`` is never null: true unless an element
        # is equivalent (§9.7).
        inner = f"len(list_filter({elements}, lambda element: COALESCE({test}, FALSE))) > 0"
        if operator == "!=":
            uncertain = f"len(list_filter({elements}, lambda element: ({test}) IS NULL)) > 0"
            return (f"(NOT CASE WHEN len({elements}) = 0 OR {uncertain} THEN NULL "
                    f"ELSE {inner} END)")
        return f"(len({elements}) = 0 OR NOT COALESCE({inner}, FALSE))"
    return f"len(list_filter({elements}, lambda element: COALESCE({test}, FALSE))) > 0"


def _coding_test(terminology: _t.Any) -> str:
    """A coding IS this code: ``code`` and ``system`` equal (the terminology
    requirement's own count, ``rows with that coding``)."""
    test = f"json_extract_string(coding, '$.code') = {quote_sql_literal(str(terminology.code))}"
    if terminology.system:
        test += (
            " AND json_extract_string(coding, '$.system') = "
            + quote_sql_literal(str(terminology.system))
        )
    return test


#: CQL 1.5 §9.6 String equivalence normalizes "whitespace" as the FHIRPath
#: Whitespace lexical category defines it: tab, LF, CR and space (FP-13
#: HISTORIAN). An NBSP or an em space is a character, not whitespace (CR-011:
#: Python's ``str.split()`` folds every Unicode whitespace and read the
#: identical strings ``'a\u00a0b' ~ 'a\u00a0b'`` as 0 matching).
#: a run of it. ``str.split()`` cannot be used: it folds every Unicode
#: whitespace, and ``str.split(sep)`` with all four characters is ONE separator
_CQL_WHITESPACE = re.compile(r"[ \t\n\r]+")
#: the same run, as a SQL regex literal: ``\s`` in DuckDB (RE2) is ASCII
#: whitespace only — the same set. A hand-written literal: it is a constant,
#: never data
_WHITESPACE_RUN = "'\\s+'"
#: the same characters, for SQL ``trim`` (which removes spaces alone by default)
_WHITESPACE_CHARS = "' ' || chr(9) || chr(10) || chr(13)"


def _equivalence_key(value: str) -> str:
    """CQL string-equivalence key: case-folded, tab/LF/CR/space runs collapsed
    and end runs removed. The named-code path compares with it; the engine's
    Code ``~`` folds the same way on ASCII whitespace
    (``udf/valueset._equivalence_key``). Same fold as the SQL key
    (``_equivalence_key_sql``, ``lower``) for ASCII text only: the two differ
    on non-ASCII case folding, which a system (a URI or an OID) never
    carries."""
    return _CQL_WHITESPACE.sub(" ", value).strip(" \t\n\r").casefold()


def _equivalence_key_sql(expr: str) -> str:
    """The same key, of a SQL expression: every scalar String compares by it
    (CR-003). The base read ``upper(trim(element))`` against the raw literal
    — no case-fold of the literal, no whitespace collapse — so ``'a  b' ~ 'a
    b'`` matched nothing. Scalar strings compare by this key and nothing
    else.

    Both builtins are ``system.``-qualified: on a connection registered
    through the public ``fhir4ds.register()`` the CQL macro package shadows
    ``Trim`` (one argument) and ``Lower``, and the unqualified two-argument
    ``trim(x, chars)`` is a BinderException there (AMUX-353)."""
    collapsed = f"regexp_replace({expr}, {_WHITESPACE_RUN}, ' ', 'g')"
    return f"system.lower(system.trim({collapsed}, {_WHITESPACE_CHARS}))"


#: SNOMED CT: the base URL and the module URLs the engine folds into it
SNOMED = "http://snomed.info/sct"
_SNOMED_MODULE = quote_sql_literal(r"^http://snomed\.info/sct(/.*)?$")


def _system_test(system: str, literal_system: str | None, *, equivalent: bool) -> str:
    """``system`` (a SQL expression) names the literal's code system, read as
    the engine's ``SystemResolver.normalize`` folds spellings: the canonical
    URL, its OID when one is known, a SNOMED module URL for SNOMED CT. Both
    sides null is equal; a system on one side alone is uncertain, not a match
    (the callers test that first). For the equivalent operators BOTH sides go
    through the string-equivalence key (CQL 1.5 §5.3 / §12.6 state the rule
    on the pair): a declared system with upper-case letters, as every
    ``terminology.hl7.org/CodeSystem/...`` URL has, must still match."""
    # read-only reuse of the engine's UDF semantics (fhir4ds/cql is not modified)
    from ..cql.duckdb.udf.system_resolver import SystemResolver

    if literal_system is None:
        return f"{system} IS NULL"
    base = str(SystemResolver.normalize(literal_system))
    oid = str(SystemResolver.to_oid(base))
    spellings = sorted({base, oid})
    key = _equivalence_key_sql if equivalent else (lambda expr: expr)
    literal_key = _equivalence_key if equivalent else (lambda text: text)
    tests = [f"{key(system)} = {quote_sql_literal(literal_key(k))}" for k in spellings]
    if base == SNOMED:
        # the module pattern is written in lower case: the record's system
        # reaches it by the same key
        tests.append(f"{key(system)} ~ {_SNOMED_MODULE}")
    return "(" + " OR ".join(tests) + ")"


def _named_code_test(terminology: _t.Any, operator: str) -> str:
    """One coding against a named code, in the lambda variable ``coding``:
    TRUE, FALSE, or NULL (uncertain: a null code, or a system on one side
    alone). ``~`` / ``~in`` are CQL Code equivalence (code and system by
    string-equivalence key, display and version ignored); ``=``, ``!=`` and
    ``in`` are CQL equality as the engine's ``coding_matches_exact`` reads it
    (code, system, display and version; an element the declaration leaves out
    must be absent from the coding)."""
    code = "json_extract_string(coding, '$.code')"
    system = "json_extract_string(coding, '$.system')"
    literal = quote_sql_literal(str(terminology.code))
    equivalent = operator in ("~", "!~", "~in")
    code_key = _equivalence_key_sql(code)
    literal_key = quote_sql_literal(_equivalence_key(str(terminology.code)))
    if equivalent:
        code_test = f"{code_key} = {literal_key}"
        system_test = _system_test(system, terminology.system, equivalent=True)
    else:
        code_test = f"{code} = {literal}"
        parts = []
        for element, value in (("$.display", terminology.display), ("$.version", terminology.version)):
            part = f"json_extract_string(coding, '{element}')"
            parts.append(f"{part} IS NULL" if value is None else f"{part} = {quote_sql_literal(str(value))}")
        system_test = " AND ".join(
            [f"({_system_test(system, terminology.system, equivalent=False)})"] + parts)
    if terminology.system is None:
        # no system on the declaration: the coding's must be absent as well
        return (
            f"CASE WHEN {code} IS NULL THEN NULL WHEN {system} IS NULL "
            f"THEN ({code_test} AND ({system_test})) ELSE NULL END"
        )
    return (
        f"CASE WHEN {code} IS NULL THEN NULL WHEN {system} IS NULL THEN NULL "
        f"WHEN ({code_test} AND ({system_test})) THEN TRUE ELSE FALSE END"
    )


def _named_code_condition(
    columns: _Columns, codings: str, terminology: _t.Any, operator: str,
) -> str | None:
    """The record-level condition for a predicate on a named code.
    ``codings`` is the codings EXPRESSION (``_codings_expr``), not its column.

    Over the element's codings a POSITIVE operator holds when at least one
    coding satisfies it; it is NULL when none does and some coding is uncertain
    (a null code, or a system on one side alone), or the element has no coding
    at all (CQL 1.5 §9.1: a null operand gives a null result). ``!~`` holds
    when no coding is equivalent and is never null (§9.7 Not Equivalent);
    ``!=`` is the three-valued negation of ``=`` (§9.2 Equal).
    """
    if terminology.code is None:
        return None
    states = columns.of(
        f"list_transform({codings}, lambda coding: {_named_code_test(terminology, operator)})"
    )
    # an element with no coding is a null operand (CQL 1.5 §9.1: null, not false)
    positive = (
        f"CASE WHEN len(list_filter({states}, lambda s: COALESCE(s, FALSE))) > 0 THEN TRUE "
        f"WHEN len({states}) = 0 OR len(list_filter({states}, lambda s: s IS NULL)) > 0 THEN NULL "
        "ELSE FALSE END"
    )
    if operator == "!~":
        return f"(NOT COALESCE({positive}, FALSE))"
    if operator == "!=":
        return f"(NOT ({positive}))"
    return positive


def _pairs_expr(codings: str) -> str:
    """``VARCHAR[]`` of ``system|code`` for the codings (no subquery: DuckDB
    forbids a subquery inside a lambda)."""
    return (
        f"list_transform({codings}, lambda coding: COALESCE(json_extract_string(coding, '$.system'), '') "
        f"|| '|' || COALESCE(json_extract_string(coding, '$.code'), ''))"
    )


def _valueset_test(vs_table: str, url: str, codings: str, *, equivalent: bool = False) -> str:
    """Membership of a coding in the value set's expansion: by CQL equality
    (``in``: code and system equal) or by equivalence (``~in``: code and system
    by string-equivalence key). An expansion row without a system matches its
    code in any system."""
    code = "json_extract_string(coding, '$.code')"
    if not equivalent:
        return (
            f"EXISTS (SELECT 1 FROM {vs_table} AS vs WHERE vs.valueset_url = {quote_sql_literal(url)} "
            f"AND list_contains(list_transform({codings}, lambda coding: {code}), vs.code) "
            f"AND (vs.system IS NULL OR list_contains({_pairs_expr(codings)}, vs.system || '|' || vs.code)))"
        )
    system = "COALESCE(json_extract_string(coding, '$.system'), '')"
    any_code = "COALESCE(json_extract_string(coding, '$.code'), '')"
    pairs = (
        f"list_transform({codings}, lambda coding: "
        f"{_equivalence_key_sql(system)} || '|' || {_equivalence_key_sql(any_code)})"
    )
    return (
        f"EXISTS (SELECT 1 FROM {vs_table} AS vs WHERE vs.valueset_url = {quote_sql_literal(url)} "
        f"AND list_contains(list_transform({codings}, lambda coding: {_equivalence_key_sql(code)}), "
        f"{_equivalence_key_sql('vs.code')}) "
        f"AND (vs.system IS NULL OR list_contains({pairs}, "
        f"{_equivalence_key_sql('vs.system')} || '|' || {_equivalence_key_sql('vs.code')})))"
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
    cte = _row_set_cte(source_table, patient_column, resource_type, extractions)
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


def _row_set_cte(
    source_table: str, patient_column: str, resource_type: str, extractions: _t.Sequence[str],
    *, with_id: bool = False,
) -> str:
    """The materialized row set every query over a resource type reads: the
    resource, one column per extraction, the patient column aliased
    ``patient`` and (``with_id``, the record-level twin only) the record's
    ``id``. The grouped query's text is unchanged by the ``with_id`` switch
    (``test_build_grouped_query_text_is_unchanged``)."""
    table = quote_identifier(source_table)
    row = _RESOURCE
    extracted = ",\n  ".join(
        f"{expression} AS {quote_identifier(f'x_{index}')}"
        for index, expression in enumerate(extractions)
    )
    return (
        f"WITH {_ROWS} AS MATERIALIZED (\n  SELECT {row}"
        + (",\n  " + extracted if extracted else "")
        + f",\n  {quote_identifier(patient_column)} AS {quote_identifier('patient')}"
        + (f",\n  {_ROWS}.{quote_identifier('id')}" if with_id else "")
        + f"\n  FROM {table} AS {_ROWS} WHERE {_ROWS}.{quote_identifier('resourceType')} = "
        f"{quote_sql_literal(resource_type)}\n)"
    )


def build_record_query(
    source_table: str, patient_column: str, resource_type: str,
    conditions: _t.Sequence[tuple[str, str]], paths: _t.Sequence[tuple[str, str]],
    extractions: _t.Sequence[str] = (),
) -> str:
    """The record-level twin of :func:`build_grouped_query` (FHIR4-191 §2.2).

    Same row set (plus ``id``), each ``condition`` evaluated once per record
    (``s_<i>``: the key it answers, and its SQL over the extraction columns)
    and one ``populated`` flag per ``paths`` entry (``p_<i>``: the element path
    and its SQL). Returns ``id, patient, s_0.., p_0..`` for the records where at
    least one path is NOT populated, so a complete corpus returns few rows. No
    extraction is inlined into a condition (the ``test_assess_scale`` rule)."""
    columns = ",\n  ".join(
        [f"{_ROWS}.{quote_identifier('id')}", f"{_ROWS}.{quote_identifier('patient')}"]
        + [f"({sql}) AS s_{index}" for index, (_, sql) in enumerate(conditions)]
        + [f"({sql}) AS p_{index}" for index, (_, sql) in enumerate(paths)]
    )
    keep = (
        f"\nWHERE NOT ({' AND '.join(f'p_{index}' for index in range(len(paths)))})"
        if paths else ""
    )
    return (
        _row_set_cte(source_table, patient_column, resource_type, extractions, with_id=True)
        + f"\nSELECT {columns}\nFROM {_ROWS}" + keep
    )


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
    snapshot_identity: str | SnapshotIdentity | None = None,
) -> WorkloadAssessment:
    """Answer every requirement of ``contract`` on the snapshot ``source_table``.

    The table carries ``id, resourceType, resource, patient_id|patient_ref`` as
    the quality report reads it. Value sets are read from ``valueset_table``
    (the table ``FHIRDataLoader.load_valuesets`` writes); a value set that
    table holds no row for is ``valueset_not_loaded`` unless it is named in
    ``loaded_valuesets`` (loaded with an empty expansion, so zero is measured).

    One grouped query per resource type; the result is sorted by requirement id
    and two runs on the same inputs are byte-identical (AC-4).
    ``snapshot_identity`` is REQUIRED: ``file_snapshot_identity(path)`` for a
    file-backed snapshot, or a non-empty name for an in-memory connection
    (``None`` or ``""`` is an :class:`IdentityError`, never a default).

    ``population_flags`` is a ``PopulationRun.to_dict()`` (a baseline run). It
    is accepted only when its envelope shares this assessment's workload,
    contract hash, snapshot identity and loaded terminology and every row
    carries exactly its labels; otherwise an :class:`IdentityError` names the
    field. It then travels into the assessment with its envelope.
    """
    snapshot = normalize_snapshot_identity(snapshot_identity)
    flags = (
        None if population_flags is None
        else _validated_population_flags(population_flags)
    )

    vs_table = quote_identifier(valueset_table)
    patient_column = _patient_column(connection, source_table)
    urls = _valueset_urls(connection, valueset_table) | set(loaded_valuesets)
    identity = WorkloadIdentity(
        contract.workload.id, contract.workload.version, contract.contract_hash,
        snapshot, tuple(sorted(urls)),
    )
    if flags is not None:
        verify_identity(identity, flags.identity, artifact="population_flags baseline")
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
    with (_bounded_address_space(connection) if planned else contextlib.nullcontext()):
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
    return WorkloadAssessment(ASSESSMENT_SCHEMA_VERSION, contract, ordered, identity, flags)


@dataclass(frozen=True)
class RecordEvidence:
    """What one record of the snapshot shows for the requirements on its type
    (FHIR4-191 §2.2). ``populated``: per element path, whether it holds a value
    (not JSON null, an empty array, an empty object or an empty string).
    ``satisfies``: per requirement id, whether the record satisfies that
    requirement ALONE; ``None`` when the condition was NULL (uncertain); a
    reference requirement adds ``"<id>/resolved"`` for its second count.
    ``resource`` is the record's JSON (read for the flagged records only)."""

    patient: str | None
    resource: dict[str, _t.Any]
    populated: dict[str, bool]
    satisfies: dict[str, bool | None]


#: the kinds that name an element path a record can show or lack
_PATH_KINDS = (RequirementKind.ELEMENT, RequirementKind.PREDICATE, RequirementKind.TERMINOLOGY,
               RequirementKind.REFERENCE)


def path_requirements(contract: WorkloadContract) -> dict[str, list[Requirement]]:
    """``{resource_type -> [requirements with an element path]}``, in contract order."""
    grouped: dict[str, list[Requirement]] = {}
    for requirement in contract.requirements:
        if requirement.kind in _PATH_KINDS and requirement.resource_type and requirement.element_path:
            grouped.setdefault(str(requirement.resource_type), []).append(requirement)
    return grouped


def requirement_is_absence_eligible(requirement: Requirement) -> bool:
    """Whether a record's failing this requirement can be an ABSENCE it observes
    (FHIR4-191 §2.1): an ``element`` or ``predicate`` requirement that is
    ``supported`` (a ``partial`` one answers ``predicate_not_evaluable``, so
    its failure cannot be called an absence), names an element path, and — a
    predicate — is evaluated by the assessment at all."""
    if requirement.kind not in (RequirementKind.ELEMENT, RequirementKind.PREDICATE):
        return False
    if requirement.status is not RequirementStatus.SUPPORTED or not requirement.element_path:
        return False
    if requirement.kind is RequirementKind.PREDICATE and requirement.predicate is not None:
        return predicate_is_evaluable(requirement.predicate)
    return True


def record_evidence(
    contract: WorkloadContract,
    connection: _t.Any,
    *,
    source_table: str = "resources",
    valueset_table: str = DEFAULT_VALUESET_TABLE,
    loaded_valuesets: _t.Collection[str] = (),
    requirements: _t.Sequence[Requirement] | None = None,
) -> dict[str, RecordEvidence]:
    """Per-RECORD evidence for the contract's requirements on a snapshot
    (FHIR4-191 §2.2): ``{"Type/id": RecordEvidence}`` for every record of a
    resource type in the contract where at least one eligible element path is
    not populated. The same bindings as :func:`assess_workload` (the table,
    the value-set table, ``loaded_valuesets``), one query per resource type,
    on the same unregistered connection ``assess`` uses (``trim`` and the other
    fragments resolve to DuckDB's own functions there).

    ``requirements`` narrows the answer to those requirements (default: every
    one). A record id that appears under two patients is a ``ValueError``:
    the evidence is keyed by ``Type/id``."""
    vs_table = quote_identifier(valueset_table)
    patient_column = _patient_column(connection, source_table)
    urls = _valueset_urls(connection, valueset_table) | set(loaded_valuesets)
    terms = {
        (requirement.terminology.library, requirement.terminology.id): requirement.terminology
        for requirement in contract.requirements
        if requirement.terminology is not None
    }
    selected = list(contract.requirements if requirements is None else requirements)
    evidence: dict[str, RecordEvidence] = {}
    owners: dict[str, str | None] = {}
    for resource_type in sorted({str(r.resource_type) for r in selected if r.resource_type}):
        columns = _Columns()
        conditions: list[tuple[str, str]] = []
        paths: list[tuple[str, str]] = []
        planned: dict[str, _Planned] = {}
        for requirement in contract.requirements:
            if requirement.resource_type != resource_type or requirement not in selected:
                continue
            if requirement.kind not in _PATH_KINDS or not requirement.element_path:
                continue
            outcome = _plan(requirement, urls, terms, source_table, vs_table, columns)
            if not isinstance(outcome, _Planned):
                continue  # an unavailable input (an unloaded value set): nothing to show per record
            planned[requirement.id] = outcome
        for requirement_id, entry in planned.items():
            if isinstance(entry.condition, ReferenceResolution):
                conditions.append((requirement_id, entry.condition.keys))
                if entry.resolved_condition is not None:
                    conditions.append((f"{requirement_id}/resolved", entry.resolved_condition.keys))
            else:
                conditions.append((requirement_id, entry.condition))
        eligible_paths = [
            requirement.element_path for requirement in contract.requirements
            if requirement.resource_type == resource_type and requirement in selected
            and requirement_is_absence_eligible(requirement)
        ]
        by_id = {requirement.id: requirement for requirement in contract.requirements}
        for path in dict.fromkeys([
            *eligible_paths, *(by_id[rid].element_path for rid in planned),
        ]):
            if path is not None:
                paths.append((path, columns.of(_populated_expr(_RESOURCE, path))))
        sql = build_record_query(
            source_table, patient_column, resource_type, conditions, paths, columns.expressions)
        rows = connection.execute(sql).fetchall()
        if not rows:
            continue
        flagged = [row[0] for row in rows]
        documents = dict(
            connection.execute(
                f"SELECT id, resource FROM {quote_identifier(source_table)} WHERE id IN "
                "(SELECT unnest(?::VARCHAR[])) AND resourceType = ?",
                [flagged, resource_type],
            ).fetchall()
        )
        for row in rows:
            key = f"{resource_type}/{row[0]}"
            patient = row[1]
            if key in owners and owners[key] != patient:
                raise ValueError(
                    f"record {key} appears under two patients ({owners[key]!r} and {patient!r}): the "
                    "record evidence is keyed by Type/id"
                )
            owners[key] = patient
            values = list(row[2:])
            evidence[key] = RecordEvidence(
                patient, json.loads(documents[row[0]]),
                {path: bool(values[len(conditions) + index]) for index, (path, _) in enumerate(paths)},
                {name: None if value is None else bool(value)
                 for (name, _), value in zip(conditions, values[:len(conditions)], strict=True)},
            )
    return evidence


def patient_record_counts(
    connection: _t.Any, source_table: str, resource_types: _t.Sequence[str],
) -> dict[tuple[str, str], int]:
    """``{(resource_type, patient_id): records}`` of a snapshot table: how many
    records of each type each patient owns (the denominator of an OBSERVED
    absence, FHIR4-191 §2.2). A record with no patient is not counted: it has
    no context and nothing is replayed for it."""
    patient_column = quote_identifier(_patient_column(connection, source_table))
    counts: dict[tuple[str, str], int] = {}
    for resource_type in sorted(set(resource_types)):
        rows = connection.execute(
            f"SELECT {patient_column}, count(*) FROM {quote_identifier(source_table)} WHERE "
            f"{quote_identifier('resourceType')} = ? AND {patient_column} IS NOT NULL GROUP BY 1",
            [resource_type],
        ).fetchall()
        counts.update({(resource_type, str(patient)): int(total) for patient, total in rows})
    return counts


def _validated_population_flags(data: _t.Mapping[str, _t.Any]) -> PopulationRun:
    """A ``PopulationRun`` mapping, read with its envelope (``PopulationRun.from_dict``:
    a malformed run or one without an envelope is a typed error naming the field)."""
    return PopulationRun.from_dict(data)
