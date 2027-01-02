"""Workload contract, schema version 3 — pure data (plan §5.2).

A :class:`WorkloadContract` states what FHIR data a CQL workload requires. It
holds no SQL and no patient data (invariant INV-3); every field is derived from
the authored CQL and its included libraries.
"""

from __future__ import annotations

import hashlib
import json
import re
import typing as _t
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum

SCHEMA_VERSION = "3"
#: schema 1 carried a predicate value as CQL text only; schema 2 adds the typed
#: ``items`` the assessment reads (the text is kept for the listing); schema 3
#: adds ``terminology.library`` and ``predicate.value.library``, the library that
#: DECLARES a named terminology operand, and ``libraries[].declared_version``.
#: Schema 2 resolved such a name across every library (main first), so its URLs
#: cannot be trusted: refused, re-extract. The ``contract_hash`` field addresses
#: the contract's content; a file whose hash does not match its content is
#: refused (``contract_from_dict``).
SCALAR_KINDS = frozenset({"string", "boolean", "integer", "decimal", "datetime", "time", "null", "symbol"})
#: the one decimal text of a typed predicate value: the extractors and the
#: validators read the same pattern
DECIMAL_TEXT = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_ISO_DATETIME = re.compile(
    r"[0-9]{4}(-[0-9]{2}(-[0-9]{2}(T[0-9]{2}(:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?)?)?)?)?"
    r"(Z|[+-][0-9]{2}:[0-9]{2})?"
)
_ISO_TIME = re.compile(r"T[0-9]{2}(:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?)?")


class RequirementKind(str, Enum):
    """What sort of data a requirement names."""

    RESOURCE = "resource"
    PROFILE = "profile"
    TERMINOLOGY = "terminology"
    ELEMENT = "element"
    PREDICATE = "predicate"
    REFERENCE = "reference"
    CONTEXT = "context"


class RequirementStatus(str, Enum):
    """``supported``: every part of the requirement is resolved.

    ``partial``: some part could not be resolved from the registries (an
    undeclared value set, a path beyond what the schema registry can verify),
    or the requirement is a predicate whose value form the assessment cannot
    evaluate (:func:`predicate_is_evaluable`).
    """

    SUPPORTED = "supported"
    PARTIAL = "partial"


class TerminologyKind(str, Enum):
    VALUESET = "valueset"
    CODE = "code"
    CODESYSTEM = "codesystem"


class GapReason(str, Enum):
    """The fixed vocabulary of reasons a requirement could not be produced."""

    UNSUPPORTED_EXPRESSION = "unsupported_expression"
    FUNCTION_UNRESOLVED = "function_unresolved"
    ARGUMENT_UNBOUND = "argument_unbound"
    DEPTH_EXCEEDED = "depth_exceeded"
    UNKNOWN_ELEMENT = "unknown_element"
    UNKNOWN_PROFILE = "unknown_profile"
    VALUESET_UNRESOLVED = "valueset_unresolved"
    INCLUDE_MISSING = "include_missing"


@dataclass(frozen=True)
class ProfileInfo:
    """A profile the workload retrieves through, as the registry names it."""

    name: str
    model: str | None
    url: str | None
    base_type: str
    meta_profile_filter: bool


@dataclass(frozen=True)
class TerminologyInfo:
    """A value set, code or code system the workload depends on."""

    kind: TerminologyKind
    id: str
    url: str | None
    version: str | None = None
    code: str | None = None
    system: str | None = None
    display: str | None = None
    #: the library that declares it (CQL 1.5 §2.5: a name resolves in the
    #: library it is written in, or in the one an ``Alias."name"`` names); a
    #: name no loaded library declares is kept with ``library`` set to the one
    #: it was looked for in
    library: str | None = None


@dataclass(frozen=True)
class Scalar:
    """One typed value: what the element is compared with.

    ``kind`` is ``string | boolean | integer | decimal | datetime | time |
    null | symbol``; ``decimal`` keeps its authored digits as text, a
    ``datetime`` / ``time`` is ISO text without the ``@``, a ``symbol`` is the
    declaration name of a value set, code, code system or parameter. A value
    that does not fit its kind is a ``ValueError`` at construction, so nothing
    downstream re-validates or re-parses it.
    """

    kind: str
    value: str | bool | int | None

    def __post_init__(self) -> None:
        value = self.value
        valid = {
            "string": isinstance(value, str),
            "boolean": isinstance(value, bool),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "decimal": isinstance(value, str) and DECIMAL_TEXT.fullmatch(value) is not None,
            "datetime": isinstance(value, str) and _ISO_DATETIME.fullmatch(value) is not None,
            "time": isinstance(value, str) and _ISO_TIME.fullmatch(value) is not None,
            "null": value is None,
            "symbol": isinstance(value, str) and bool(value),
        }.get(self.kind, False)
        if not valid:
            raise ValueError(f"{self.kind} scalar cannot hold {value!r}")

    def to_dict(self) -> dict[str, _t.Any]:
        return {"kind": self.kind, "value": self.value}


@dataclass(frozen=True)
class PredicateValue:
    """The right-hand side of a predicate: what the element is compared with.

    ``type`` is the CQL sort of the operand, ``text`` its rendering for the
    listing, and ``items`` the typed values (one for a scalar operand, one per
    element of a list operand; empty for an operand the assessment does not
    evaluate). ``library`` is the library that declares a ``symbol`` operand."""

    type: str
    text: str
    items: tuple[Scalar, ...] = ()
    library: str | None = None


@dataclass(frozen=True)
class PredicateInfo:
    """A comparison the workload makes on one element."""

    kind: str
    operator: str
    value: PredicateValue


#: the operators the assessment evaluates, per value type (PR119-R04). A
#: predicate outside this table is ``partial`` in the contract and
#: ``predicate_not_evaluable`` in the assessment: the two read one table.
#: ``in`` / ``~in``: membership by CQL equality / equivalence; ``!~`` is never
#: null (CQL 1.5 §9.7 Not Equivalent), ``!=`` is null when ``=`` is (§9.2).
EVALUABLE_PREDICATE_OPERATORS: dict[str, frozenset[str]] = {
    "valueset": frozenset({"in", "~in"}),
    "code": frozenset({"in", "~in", "=", "!=", "~", "!~"}),
    "list": frozenset({"in", "~in"}),
    "string": frozenset({"=", "!=", "~", "!~"}),
    #: no Boolean equivalence: CQL 1.5 §9.6 defines String, Code, Concept,
    #: Quantity and temporal equivalence only
    "boolean": frozenset({"=", "!="}),
    "integer": frozenset({"<", "<=", ">", ">=", "=", "!="}),
    "decimal": frozenset({"<", "<=", ">", ">=", "=", "!="}),
    "datetime": frozenset({"<", "<=", ">", ">=", "=", "!="}),
    "time": frozenset({"<", "<=", ">", ">=", "=", "!="}),
}
#: predicate kinds whose compared value is not the element itself: a temporal
#: comparison, or the result of a call read through the path (``X.f() = 'v'``,
#: QA-D16-001). The element alone cannot answer either.
_UNEVALUABLE_PREDICATE_KINDS = frozenset({"temporal", "call"})
#: value types that are a literal scalar (one typed item of the same sort)
_EVALUABLE_SCALAR_TYPES = frozenset({"string", "integer", "decimal", "boolean", "datetime", "time"})
#: a ``symbol`` item names one declared value set or code
_EVALUABLE_TERMINOLOGY_TYPES = frozenset({"valueset", "code"})


def predicate_is_evaluable(predicate: PredicateInfo) -> bool:
    """Whether the assessment evaluates a predicate: its value form AND its
    operator/type pair are in :data:`EVALUABLE_PREDICATE_OPERATORS`.

    ``True`` for a comparison of a literal scalar, a non-empty list of
    literal scalars with ``in`` / ``~in``, or ONE named value set with
    ``in`` / ``~in`` or ONE named code with ``in`` / ``~in`` / ``=`` / ``!=`` /
    ``~`` / ``!~``. ``False`` for every other value form (a definition or
    parameter reference, a function call, a quantity, a null, a list of codes,
    a code system, every temporal-kind predicate) and for an operator the
    value type does not take (``=`` on a value set, ordering on a string,
    a predicate under ``not``): a positive membership count is never the
    answer to a negated or unimplemented comparison (PR119-R04).

    This is the ONE statement of which predicates are evaluated. The
    assessment consults it before planning a predicate (a ``False`` answer is
    ``predicate_not_evaluable``), and the extractor gives such a requirement
    ``RequirementStatus.PARTIAL`` (CR-019: a ``supported`` status claimed the
    assessment could measure what it cannot). Whether a named value set is
    LOADED is the assessment's question, not this one's.
    """
    if predicate.kind in _UNEVALUABLE_PREDICATE_KINDS:
        return False
    value = predicate.value
    items = value.items
    if value.type in _EVALUABLE_TERMINOLOGY_TYPES:
        named = len(items) == 1 and items[0].kind == "symbol"
    elif value.type == "list":
        named = bool(items) and all(item.kind in _EVALUABLE_SCALAR_TYPES for item in items)
    elif value.type in _EVALUABLE_SCALAR_TYPES:
        named = len(items) == 1 and items[0].kind == value.type
    else:
        return False
    if named:
        named = all(decimal_is_carried(str(item.value)) for item in items if item.kind == "decimal")
    return named and predicate.operator in EVALUABLE_PREDICATE_OPERATORS[value.type]


def decimal_is_carried(text: str) -> bool:
    """Whether the JSON store gives back a ``decimal`` literal's own value.

    DuckDB reads a JSON number with a fraction as DOUBLE and renders its
    shortest round-trip text, so a literal whose digits a DOUBLE does not
    carry (``0.10000000000000001``, a 28-digit decimal) cannot be told from
    the DOUBLE it rounds to: the record holding it would count 0 (CR-010).
    Such a literal is not evaluated. A literal is carried when its value IS
    the DOUBLE's (``0.1``, ``0.30000000000000004``, ``1.2300``); a literal
    without a fraction is an exact 64-bit JSON integer. Integers (``integer``
    kind) are always carried.
    """
    if "." not in text:
        return -(2 ** 63) <= int(text) < 2 ** 63
    try:
        return Decimal(text) == Decimal(repr(float(text)))
    except (InvalidOperation, OverflowError, ValueError):
        return False


@dataclass(frozen=True)
class Dependency:
    """One path that reaches a requirement or a gap.

    ``library``/``definition``: the top-level definition the walk started from.
    ``population``: the population label when that definition is reached from
    one (absent for a plain library or an unreferenced definition).
    ``via``: the names of the functions walked through, outermost first.
    """

    library: str
    definition: str
    population: str | None
    via: tuple[str, ...]

    def key(self) -> tuple[str, str, str | None, tuple[str, ...]]:
        return (self.library, self.definition, self.population, self.via)


@dataclass(frozen=True)
class SourceRef:
    """Where in the AST the requirement or gap comes from (the AST has no positions)."""

    library: str
    statement: str
    path: str

    def key(self) -> tuple[str, str, str]:
        return (self.library, self.statement, self.path)


@dataclass(frozen=True)
class Requirement:
    """One thing the workload needs from the data."""

    id: str
    kind: RequirementKind
    resource_type: str | None
    profile: ProfileInfo | None
    terminology: TerminologyInfo | None
    element_path: str | None
    predicate: PredicateInfo | None
    dependency: tuple[Dependency, ...]
    source: SourceRef
    status: RequirementStatus

    def identity(self) -> dict[str, _t.Any]:
        """The fields the id is computed from: what is required, not where or why."""
        return {
            "kind": self.kind.value,
            "resource_type": self.resource_type,
            "profile": _profile_dict(self.profile),
            "terminology": _terminology_dict(self.terminology),
            "element_path": self.element_path,
            "predicate": _predicate_dict(self.predicate),
        }


@dataclass(frozen=True)
class CoverageGap:
    """An expression that could not be turned into a requirement."""

    id: str
    library: str
    definition: str | None
    population: str | None
    path: str
    expression_kind: str
    reason: GapReason
    dependency: tuple[Dependency, ...]


@dataclass(frozen=True)
class LibraryInfo:
    name: str
    version: str | None
    alias: str | None
    path: str
    #: the version(s) the include statements asked for when the loaded text
    #: declares another one (``None`` when they agree or none was given); the
    #: engine evaluates the loaded text and warns, so the contract walks it too
    declared_version: str | None = None


@dataclass(frozen=True)
class WorkloadInfo:
    id: str
    version: str
    canonical: str | None
    kind: str
    library_name: str


@dataclass(frozen=True)
class CoverageSummary:
    """How much of the reachable CQL the extractor could express as requirements."""

    definitions_total: int
    fully_supported: int
    partial: int
    unsupported: int
    retrieves_total: int
    calls_total: int
    expressions_unsupported: int


@dataclass(frozen=True)
class WorkloadContract:
    schema_version: str
    workload: WorkloadInfo
    libraries: tuple[LibraryInfo, ...]
    requirements: tuple[Requirement, ...]
    gaps: tuple[CoverageGap, ...]
    coverage: CoverageSummary

    def requirement(self, requirement_id: str) -> Requirement:
        """Return the requirement with this id; raise ``KeyError`` when absent."""
        for requirement in self.requirements:
            if requirement.id == requirement_id:
                return requirement
        raise KeyError(requirement_id)

    def gap(self, gap_id: str) -> CoverageGap:
        """Return the gap with this id; raise ``KeyError`` when absent."""
        for gap in self.gaps:
            if gap.id == gap_id:
                return gap
        raise KeyError(gap_id)

    @property
    def contract_hash(self) -> str:
        """sha256 of the contract's canonical serialization (without the hash
        itself): the identity the derived artifacts are bound to (PR119-R08)."""
        return contract_hash(self.content_dict())

    def content_dict(self) -> dict[str, _t.Any]:
        """``to_dict()`` without ``contract_hash``: what the hash addresses."""
        return self._dict()

    def to_dict(self) -> dict[str, _t.Any]:
        """Plain JSON-compatible mapping (enums as their values, tuples as lists)."""
        return {"contract_hash": self.contract_hash, **self._dict()}

    def _dict(self) -> dict[str, _t.Any]:
        return {
            "schema_version": self.schema_version,
            "workload": {
                "id": self.workload.id,
                "version": self.workload.version,
                "canonical": self.workload.canonical,
                "kind": self.workload.kind,
                "library_name": self.workload.library_name,
            },
            "libraries": [
                {"name": lib.name, "version": lib.version, "alias": lib.alias, "path": lib.path,
                 "declared_version": lib.declared_version}
                for lib in self.libraries
            ],
            "requirements": [_requirement_dict(r) for r in self.requirements],
            "gaps": [_gap_dict(g) for g in self.gaps],
            "coverage": {
                "definitions_total": self.coverage.definitions_total,
                "fully_supported": self.coverage.fully_supported,
                "partial": self.coverage.partial,
                "unsupported": self.coverage.unsupported,
                "retrieves_total": self.coverage.retrieves_total,
                "calls_total": self.coverage.calls_total,
                "expressions_unsupported": self.coverage.expressions_unsupported,
            },
        }

    def to_json(self) -> str:
        """Canonical JSON text: sorted keys, no whitespace dependent on insertion order."""
        return json.dumps(self.to_dict(), sort_keys=True, indent=1, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Canonical text and ids
# ---------------------------------------------------------------------------
def canonical_text(value: _t.Any) -> str:
    """Deterministic JSON text of a JSON-compatible value."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def contract_hash(content: _t.Mapping[str, _t.Any]) -> str:
    """sha256 of a contract mapping's canonical serialization (sorted keys, no
    whitespace): the same contract always has the same hash, whatever dict order
    or indentation it was read from."""
    return hashlib.sha256(canonical_text(content).encode("utf-8")).hexdigest()


def requirement_id(workload_id: str, workload_version: str, identity: dict[str, _t.Any]) -> str:
    """Content address of a requirement: sha1 over the workload and WHAT is required.

    The structural path is deliberately excluded: the same requirement reached
    through two definitions is one requirement with two dependency paths.
    """
    return hashlib.sha1(
        canonical_text([workload_id, workload_version, identity]).encode("utf-8")
    ).hexdigest()


def gap_id(workload: WorkloadInfo, gap_key: tuple[str | None, str, str, str, str]) -> str:
    """Content address of a gap: WHERE it is and WHY it is a gap.

    ``gap_key`` = (library, statement, structural path, expression_kind, reason).
    """
    return hashlib.sha1(
        canonical_text([workload.id, workload.version, list(gap_key)]).encode("utf-8")
    ).hexdigest()


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------
def _profile_dict(profile: ProfileInfo | None) -> dict[str, _t.Any] | None:
    if profile is None:
        return None
    return {
        "name": profile.name,
        "model": profile.model,
        "url": profile.url,
        "base_type": profile.base_type,
        "meta_profile_filter": profile.meta_profile_filter,
    }


def _terminology_dict(terminology: TerminologyInfo | None) -> dict[str, _t.Any] | None:
    if terminology is None:
        return None
    return {
        "kind": terminology.kind.value,
        "id": terminology.id,
        "url": terminology.url,
        "version": terminology.version,
        "code": terminology.code,
        "system": terminology.system,
        "display": terminology.display,
        "library": terminology.library,
    }


def _predicate_dict(predicate: PredicateInfo | None) -> dict[str, _t.Any] | None:
    """The serialized form, including the typed values."""
    if predicate is None:
        return None
    value = _predicate_value_dict(predicate.value)
    return {"kind": predicate.kind, "operator": predicate.operator, "value": value}


def _predicate_value_dict(value: PredicateValue) -> dict[str, _t.Any]:
    return {
        "type": value.type,
        "text": value.text,
        "items": [item.to_dict() for item in value.items],
        "library": value.library,
    }


def _dependency_dicts(dependency: tuple[Dependency, ...]) -> list[dict[str, _t.Any]]:
    return [
        {
            "library": dep.library,
            "definition": dep.definition,
            "population": dep.population,
            "via": list(dep.via),
        }
        for dep in dependency
    ]


def _requirement_dict(requirement: Requirement) -> dict[str, _t.Any]:
    return {
        "id": requirement.id,
        "kind": requirement.kind.value,
        "resource_type": requirement.resource_type,
        "profile": _profile_dict(requirement.profile),
        "terminology": _terminology_dict(requirement.terminology),
        "element_path": requirement.element_path,
        "predicate": _predicate_dict(requirement.predicate),
        "dependency": _dependency_dicts(requirement.dependency),
        "source": {
            "library": requirement.source.library,
            "statement": requirement.source.statement,
            "path": requirement.source.path,
        },
        "status": requirement.status.value,
    }


def _gap_dict(gap: CoverageGap) -> dict[str, _t.Any]:
    return {
        "id": gap.id,
        "library": gap.library,
        "definition": gap.definition,
        "population": gap.population,
        "path": gap.path,
        "expression_kind": gap.expression_kind,
        "reason": gap.reason.value,
        "dependency": _dependency_dicts(gap.dependency),
    }




def contract_from_dict(data: _t.Mapping[str, _t.Any]) -> WorkloadContract:
    """Rebuild a :class:`WorkloadContract` from :meth:`WorkloadContract.to_dict`.

    Raises ``KeyError`` (naming the missing field) or ``ValueError`` (a value
    outside its vocabulary, a wrong ``schema_version``, a document that is not
    a JSON object); never a bare ``AttributeError``.
    """
    if not isinstance(data, _t.Mapping):
        raise ValueError(
            f"the contract document must be a JSON object, got {type(data).__name__}"
        )
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(
            f"unsupported contract schema_version {data.get('schema_version')!r}: "
            f"this fhir4ds reads {SCHEMA_VERSION!r}; re-extract the workload")
    stored = data.get("contract_hash")
    content = {key: value for key, value in data.items() if key != "contract_hash"}
    computed = contract_hash(content)
    if stored != computed:
        raise ValueError(
            f"contract_hash mismatch: the file says {stored!r} and its content hashes to {computed!r}; "
            "the contract was edited after extraction or comes from another tool: re-extract the workload"
        )
    workload = _need(data, "workload")
    coverage = _need(data, "coverage")
    return WorkloadContract(
        SCHEMA_VERSION,
        WorkloadInfo(
            _need(workload, "id"), _need(workload, "version"), workload.get("canonical"),
            _need(workload, "kind"), _need(workload, "library_name"),
        ),
        tuple(
            LibraryInfo(_need(lib, "name"), lib.get("version"), lib.get("alias"), _need(lib, "path"),
                        _need(lib, "declared_version"))
            for lib in _need(data, "libraries")
        ),
        tuple(_requirement_from_dict(item) for item in _need(data, "requirements")),
        tuple(_gap_from_dict(item) for item in _need(data, "gaps")),
        CoverageSummary(**{key: int(_need(coverage, key)) for key in CoverageSummary.__dataclass_fields__}),
    )


def _need(data: _t.Mapping[str, _t.Any], key: str) -> _t.Any:
    try:
        return data[key]
    except (KeyError, TypeError) as exc:
        raise KeyError(f"contract field {key!r} is missing") from exc


def _requirement_from_dict(item: _t.Mapping[str, _t.Any]) -> Requirement:
    profile = item.get("profile")
    terminology = item.get("terminology")
    predicate = item.get("predicate")
    return Requirement(
        id=_need(item, "id"),
        kind=RequirementKind(_need(item, "kind")),
        resource_type=item.get("resource_type"),
        profile=ProfileInfo(
            _need(profile, "name"), profile.get("model"), profile.get("url"),
            _need(profile, "base_type"), bool(profile.get("meta_profile_filter")),
        ) if profile is not None else None,
        terminology=TerminologyInfo(
            TerminologyKind(_need(terminology, "kind")), _need(terminology, "id"),
            terminology.get("url"), terminology.get("version"), terminology.get("code"),
            terminology.get("system"), terminology.get("display"), _need(terminology, "library"),
        ) if terminology is not None else None,
        element_path=item.get("element_path"),
        predicate=PredicateInfo(
            _need(predicate, "kind"), _need(predicate, "operator"),
            _predicate_value_from_dict(_need(predicate, "value")),
        ) if predicate is not None else None,
        dependency=tuple(
            Dependency(_need(dep, "library"), _need(dep, "definition"), dep.get("population"),
                       tuple(dep.get("via") or ()))
            for dep in item.get("dependency") or ()
        ),
        source=SourceRef(
            _need(_need(item, "source"), "library"), item["source"]["statement"], item["source"]["path"]
        ),
        status=RequirementStatus(_need(item, "status")),
    )


def _predicate_value_from_dict(value: _t.Mapping[str, _t.Any]) -> PredicateValue:
    return PredicateValue(
        _need(value, "type"), _need(value, "text"),
        tuple(
            Scalar(_need(item, "kind"), item.get("value")) for item in _need(value, "items")
        ),
        _need(value, "library"),
    )


def _gap_from_dict(item: _t.Mapping[str, _t.Any]) -> CoverageGap:
    return CoverageGap(
        id=_need(item, "id"), library=_need(item, "library"), definition=item.get("definition"),
        population=item.get("population"), path=_need(item, "path"),
        expression_kind=_need(item, "expression_kind"), reason=GapReason(_need(item, "reason")),
        dependency=tuple(
            Dependency(_need(dep, "library"), _need(dep, "definition"), dep.get("population"),
                       tuple(dep.get("via") or ()))
            for dep in item.get("dependency") or ()
        ),
    )
