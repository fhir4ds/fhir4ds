"""Candidate relevance for a MISSING required field (FHIR4-191 §2-§3, ADR 0017).

The candidate generator reads the snapshot, the contract, the contract's
terminology and the loaded expansions and produces two separate things:

* OBSERVED — :func:`observe_absent_fields`: on which record a requirement's
  element path is absent (``missing_key`` / ``json_null`` / ``empty_value``),
  for which patient, with the patient's counts and baseline flags. A fact.
* CANDIDATE — :func:`propose_missing_fields`: for each observed absence, ONE
  value derived ONLY from the requirement's typed
  :class:`~fhir4ds.workload.contract.PredicateValue` (or a loaded expansion),
  validated against the field's FHIR type, labelled ``proposed``. Never found,
  recovered or inferred from the data; a refusal (:class:`CandidateRefusal`)
  when no value can be derived.

Nothing here is a population result. Only ``replay.run_replay(candidates=...)``
can confirm one, on a scratch copy.

:func:`build_candidates` binds the two to an identity envelope
(:class:`~fhir4ds.workload.identity.WorkloadIdentity`) and is what
``fhir4ds workload candidates`` runs. Run it on an UNREGISTERED connection
(``fhir4ds workload assess``'s shape): the record query reads ``trim``, which on
a registered connection is the CQL ``Trim`` macro (AMUX-353).
"""

from __future__ import annotations

import json
import typing as _t
from dataclasses import dataclass
from functools import cache

from ..sources.base import quote_identifier as quote_sql_identifier
from .assess import (
    _PATH_KINDS,
    DEFAULT_VALUESET_TABLE,
    RecordEvidence,
    _equivalence_key,
    _valueset_urls,
    assess_workload,
    patient_record_counts,
    record_evidence,
    requirement_is_absence_eligible,
)
from .contract import (
    PredicateInfo,
    Requirement,
    RequirementKind,
    RequirementStatus,
    TerminologyKind,
    WorkloadContract,
    decimal_is_carried,
)
from .evidence import (
    AbsentField,
    CandidateRefusal,
    CandidateStatus,
    MissingFieldCandidate,
    SiblingSet,
    Sufficiency,
    ValueProvenance,
    candidate_id,
)
from .field_values import (
    FIELD_VALUE_SHAPES,
    FieldValueError,
    InvalidFieldValue,
    UnknownFieldType,
    UnsupportedFieldType,
    field_type_code,
    validate_field_value,
)
from .identity import WorkloadIdentity, normalize_snapshot_identity, verify_identity
from .replay import PopulationRun

if _t.TYPE_CHECKING:
    from ..cql.translator.fhir_schema import FHIRSchemaRegistry

__all__ = [
    "CANDIDATES_SCHEMA_VERSION",
    "CandidateSet",
    "WITNESS_OPERATORS",
    "build_candidates",
    "candidates_from_dict",
    "candidates_to_dict",
    "observe_absent_fields",
    "propose_missing_fields",
]

CANDIDATES_SCHEMA_VERSION = "1"
#: the operators whose own expected value satisfies the requirement: the
#: literal (or one member) is its own witness under equality and equivalence.
#: An ordering operator or a negated one has no witness (no bound is invented).
WITNESS_OPERATORS = frozenset({"=", "~", "in", "~in"})

#: one expansion row of the ``valueset_codes`` table as the generator reads it
ExpansionMember = _t.Mapping[str, str | None]
#: ``url -> the expansion's rows`` for a LOADED value set
ExpansionReader = _t.Callable[[str], _t.Sequence[ExpansionMember]]


# ---------------------------------------------------------------------------
# OBSERVED
# ---------------------------------------------------------------------------
def observe_absent_fields(
    contract: WorkloadContract,
    evidence: _t.Mapping[str, RecordEvidence],
    *,
    matching_patients: _t.Mapping[str, _t.Collection[str]],
    patients_of_type: _t.Mapping[tuple[str, str], int],
    membership: _t.Mapping[str, _t.Mapping[str, bool]] | None = None,
) -> tuple[AbsentField, ...]:
    """One OBSERVED record per (record, eligible requirement) whose element
    path is absent on a record of a patient who owns records of the type and
    is NOT among the patients with a record satisfying the requirement
    (``matching_patients``: the assessment's own answer, the same set the
    report's relevance projection reads; §2.2).

    A patient with no record of the type gets nothing (that is add_resource's
    territory, not a field); a patient with a satisfying record gets nothing
    (the requirement is not failing for that patient). ``patients_of_type`` is
    ``{(resource_type, patient_id): records}``
    (:func:`fhir4ds.workload.assess.patient_record_counts`); a patient it does
    not name is a ``KeyError``, never a defaulted count. ``membership`` is the
    baseline flags per patient (``None`` without a baseline: never defaulted).
    Sorted by (patient, resource type, resource id, requirement id)."""
    flagged: dict[tuple[str, str], list[tuple[str, RecordEvidence]]] = {}
    for key, record in evidence.items():
        if record.patient is not None:
            resource_type = record.resource.get("resourceType")
            flagged.setdefault((str(resource_type), record.patient), []).append((key, record))
    observed: list[AbsentField] = []
    for requirement in contract.requirements:
        if not requirement_is_absence_eligible(requirement):
            continue
        resource_type = str(requirement.resource_type)
        path = str(requirement.element_path)
        satisfied = set(matching_patients.get(requirement.id, ()))
        for (owner_type, patient), records in sorted(flagged.items()):
            if owner_type != resource_type or patient in satisfied:
                continue
            owned = patients_of_type[(resource_type, patient)]
            absent = [(key, record) for key, record in records if record.populated.get(path) is False]
            for key, record in absent:
                absence = locate_absence(record.resource, path)
                observed.append(AbsentField(
                    patient, resource_type, key, requirement.id, path,
                    absence.absent_as, absence.absent_at, owned, 0, owned - len(absent),
                    dict(membership[patient]) if membership is not None and patient in membership
                    else None,
                ))
    return tuple(sorted(observed, key=_sort_key))


def _sort_key(item: AbsentField) -> tuple[str, str, str, str]:
    return (item.patient_id, item.resource_type, item.resource_id, item.requirement_id)


@dataclass(frozen=True)
class Absence:
    """How ``element_path`` is absent from a record's JSON."""

    absent_as: str            # ``missing_key`` | ``json_null`` | ``empty_value``
    #: the first prefix of ``element_path`` the record lacks
    absent_at: str
    #: the concrete path of the field (indexes resolved through ONE-item
    #: arrays), or ``None`` when no single field can be named
    field_path: str | None


@dataclass(frozen=True)
class _Named:
    refusal: CandidateRefusal
    detail: str


def locate_absence(resource: _t.Any, element_path: str) -> Absence | _Named:
    """Walk ``element_path`` through the record as it is written.

    A segment the record lacks (or an array with no item where the path
    continues) is ``missing_key`` at that prefix; a JSON ``null`` value is
    ``json_null``; a value with no content (``""``, ``[]``, ``{}``) is
    ``empty_value``. A repeated level with exactly one item is entered (the
    field is named ``name.0.given``); with no item there is nothing to name
    (``repeated_element``); with several, none is "the" one
    (``ambiguous_element``). A parent prefix that is lacking is
    ``parent_absent`` when a later segment is the one asked for."""
    node = resource
    concrete: list[str] = []
    segments = element_path.split(".")
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if not isinstance(node, dict):
            # the PARENT of the segment asked for is no object: the parent is absent
            return _Named(
                CandidateRefusal.PARENT_ABSENT,
                f"path {'.'.join(segments[:index])!r} is not an object in the record",
            )
        if segment not in node:
            if last:
                return Absence("missing_key", ".".join(segments), ".".join(concrete + [segment]))
            return _Named(CandidateRefusal.PARENT_ABSENT,
                          f"parent path {'.'.join(segments[:index + 1])!r} is not present on the record")
        node = node[segment]
        concrete.append(segment)
        if isinstance(node, list):
            if not node:
                return Absence("empty_value", element_path, None) if last else _Named(
                    CandidateRefusal.PARENT_ABSENT,
                    f"parent path {'.'.join(segments[:index + 1])!r} has no item in the record")
            if len(node) > 1:
                return _Named(CandidateRefusal.AMBIGUOUS_ELEMENT,
                              f"{'.'.join(segments[:index + 1])!r} has {len(node)} items; none is 'the' one")
            concrete.append("0")
            node = node[0]
        if last:
            if node is None:
                return Absence("json_null", element_path, ".".join(concrete))
            if isinstance(node, list) and not node:
                return Absence("empty_value", element_path, None)
            if node == "" or node == {}:
                return Absence("empty_value", element_path, ".".join(concrete))
    return _Named(CandidateRefusal.REPEATED_ELEMENT, "the path holds a value")  # unreachable on an absence


def _holds_value(value: _t.Any) -> bool:
    return value is not None and value not in ("", [], {})


# ---------------------------------------------------------------------------
# CANDIDATE
# ---------------------------------------------------------------------------
def propose_missing_fields(
    contract: WorkloadContract,
    observed: _t.Sequence[AbsentField],
    evidence: _t.Mapping[str, RecordEvidence],
    *,
    schema_registry: _t.Any | None = None,
    terms: _t.Mapping[tuple[str | None, str], _t.Any] | None = None,
    expansion_reader: ExpansionReader | None = None,
    loaded_valuesets: _t.Collection[str] = (),
    membership: _t.Mapping[str, _t.Mapping[str, bool]] | None = None,
) -> tuple[MissingFieldCandidate, ...]:
    """One CANDIDATE per OBSERVED record (§2.4): never suppressed because of a
    sibling; it states its own ``sufficiency`` and the replay is the arbiter.

    The value comes only from the requirement's typed ``PredicateValue`` (or a
    loaded expansion); ``text`` is never parsed. An element requirement has no
    expected value, an ordering or negated operator no witness, and an
    unloaded or empty expansion proposes nothing: each is a typed refusal."""
    if schema_registry is None:
        from ..cql.translator.fhir_schema import FHIRSchemaRegistry

        schema_registry = FHIRSchemaRegistry()
    terms = dict(terms or {
        (r.terminology.library, r.terminology.id): r.terminology
        for r in contract.requirements if r.terminology is not None
    })
    reader = expansion_reader or (lambda url: ())
    proposed: list[MissingFieldCandidate] = []
    for item in observed:
        proposed.append(_propose(
            contract, item, evidence.get(item.resource_id), schema_registry, terms, reader,
            set(loaded_valuesets), membership,
        ))
    return tuple(proposed)


def _propose(
    contract: WorkloadContract, item: AbsentField, record: RecordEvidence | None,
    registry: _t.Any, terms: _t.Mapping[tuple[str | None, str], _t.Any], reader: ExpansionReader,
    loaded: set[str], membership: _t.Mapping[str, _t.Mapping[str, bool]] | None,
) -> MissingFieldCandidate:
    requirement = contract.requirement(item.requirement_id)
    cid = candidate_id(contract.contract_hash, item.patient_id, item.resource_id, item.requirement_id)
    if record is None:  # the record is not among the flagged ones: nothing is invented
        return MissingFieldCandidate(
            cid, CandidateStatus.NOT_PROPOSED, item, None, None, Sufficiency.UNKNOWN,
            SiblingSet((), (), (), (), ()), (), CandidateRefusal.PARENT_ABSENT,
            "the record is not among the records this run flagged", (),
        )
    siblings, sufficiency, merged = _siblings(
        contract, requirement, record, item.resource_id, registry, terms, reader, loaded)
    # the population labels the requirements reach whose baseline flag is False;
    # without a baseline nothing is predicted (never a default)
    flags = (membership or {}).get(item.patient_id)
    predicted = tuple(sorted(
        ({dep.population or "" for dep in requirement.dependency} - {""}
         | {label for entry in merged for label in entry.labels})
        - {label for label, flag in (flags or {"": None}).items() if flag is not False}
    )) if flags is not None else ()

    def refuse(refusal: CandidateRefusal, detail: str) -> MissingFieldCandidate:
        return MissingFieldCandidate(
            cid, CandidateStatus.NOT_PROPOSED, item, None, None, sufficiency, siblings, (), refusal,
            detail, predicted,
        )

    if requirement.kind is RequirementKind.ELEMENT:
        return refuse(CandidateRefusal.NO_EXPECTED_VALUE,
                      "an element requirement names the field and no value: nothing to derive")
    predicate = requirement.predicate
    if predicate is None or predicate.operator not in WITNESS_OPERATORS:
        return refuse(
            CandidateRefusal.NO_WITNESS_VALUE,
            f"operator {predicate.operator if predicate else None!r} names no value that satisfies "
            "the requirement; the tool invents no bound",
        )
    located = locate_absence(record.resource, item.element_path)
    if isinstance(located, _Named):
        return refuse(located.refusal, located.detail)
    if located.field_path is None:  # a repeated element that is there with no item
        return refuse(CandidateRefusal.REPEATED_ELEMENT,
                      f"{item.element_path!r} is an empty array: appending an item is not an operation "
                      "this tool has")
    value, provenance = _witness(predicate, terms, reader, loaded)
    if isinstance(value, CandidateRefusal):
        return refuse(value, str(provenance))
    try:
        type_code = field_type_code(item.resource_type, item.element_path, registry)
        value = _fit_field(value, item.resource_type, item.element_path, type_code)
        validate_field_value(item.resource_type, item.element_path, value, registry)
    except UnknownFieldType:
        return refuse(CandidateRefusal.UNKNOWN_FIELD_TYPE,
                      f"the schema registry gives {item.resource_type}.{item.element_path} no type")
    except UnsupportedFieldType:
        return refuse(CandidateRefusal.UNSUPPORTED_FIELD_TYPE,
                      f"add_field does not support the type of {item.resource_type}.{item.element_path}")
    except InvalidFieldValue:
        return refuse(CandidateRefusal.VALUE_TYPE_MISMATCH,
                      f"the expected value {json.dumps(value, ensure_ascii=False)} is not valid for "
                      f"the field {item.resource_type}.{item.element_path}")
    assert located.field_path is not None  # locate_absence refuses when no single field can be named
    # read again WITH the proposed value: a sibling on the very same path is
    # satisfied only if that value satisfies it (``status = 'final'`` does not
    # satisfy ``status = 'amended'``)
    siblings, sufficiency, merged = _siblings(
        contract, requirement, record, item.resource_id, registry, terms, reader, loaded, value)
    op = _field_op(item.resource_id, located, value)
    ops = _merge_ops(op, merged)
    shown = json.dumps(value, ensure_ascii=False)
    detail = (
        f"proposed: {op['op']} {located.field_path} = {shown} to {item.resource_id}, derived from "
        f"requirement {item.requirement_id}'s expected value ({provenance.source}); a witness that "
        "the absence can change a result, not a value shown to be true"
    )
    if sufficiency is Sufficiency.WITH_OTHER_ABSENT_FIELDS:
        detail += "; also absent on this record: " + ", ".join(siblings.absent)
    elif sufficiency is Sufficiency.BLOCKED_BY_PRESENT_VALUES:
        detail += "; present values that do not satisfy: " + ", ".join(siblings.present_not_satisfying)
    elif sufficiency is Sufficiency.UNKNOWN:
        detail += "; not evaluable: " + ", ".join(siblings.unevaluated)
    return MissingFieldCandidate(
        cid, CandidateStatus.PROPOSED, item, value, provenance, sufficiency, siblings, tuple(ops),
        None, detail, predicted,
    )


def _fit_field(value: _t.Any, resource_type: str, path: str, type_code: str) -> _t.Any:
    """A code the requirement names, in the shape the FIELD takes: the code's
    text for a string-family field (a ``code``), the Coding for a ``Coding``,
    a one-coding ``CodeableConcept`` for a ``CodeableConcept`` (§3.2)."""
    shape = FIELD_VALUE_SHAPES[type_code]
    if shape == "string":
        return value["code"] if isinstance(value, dict) else value
    if shape == "codeable_concept" and isinstance(value, dict) and "coding" not in value:
        return {"coding": [value]}
    return value


def _merge_ops(own: dict[str, _t.Any], merged: _t.Sequence[_Merged]) -> list[dict[str, _t.Any]]:
    """The candidate's own op, then one op per absent sibling whose value is
    derivable (sorted by the sibling's requirement id), deduplicated by
    (resource, path): the replay verifies their combined effect."""
    ops: list[dict[str, _t.Any]] = [own]
    seen = {(own["resource"], own["path"])}
    for item in merged:
        key = (item.op["resource"], item.op["path"])
        if key not in seen:
            seen.add(key)
            ops.append(item.op)
    return ops


def _field_op(resource_id: str, located: Absence, value: _t.Any) -> dict[str, _t.Any]:
    """The op that writes the value: ``add_field`` for a key the record lacks,
    ``set_field`` for a key that is there with no value (JSON null, empty)."""
    return {
        "op": "set_field" if located.absent_as in ("json_null", "empty_value") else "add_field",
        "resource": resource_id, "path": str(located.field_path), "value": value,
    }


def _witness(
    predicate: PredicateInfo, terms: _t.Mapping[tuple[str | None, str], _t.Any], reader: ExpansionReader,
    loaded: set[str],
) -> tuple[_t.Any, _t.Any]:
    """``(value, provenance)`` derived from the requirement's typed value, or
    ``(CandidateRefusal, detail)``. ``text`` is never read."""
    value = predicate.value
    operator = predicate.operator
    if value.type in ("valueset", "code"):
        item = value.items[0]
        term = terms.get((value.library, str(item.value)))
        if term is None or term.kind.value != value.type:
            return CandidateRefusal.TERMINOLOGY_UNRESOLVED, (
                f"{value.type} {str(item.value)!r} is not declared in library {value.library!r}: "
                "a name resolves in ONE library, never in another")
        if term.kind is TerminologyKind.VALUESET:
            url = str(term.url) if term.url else ""
            if not url or url not in loaded:
                return CandidateRefusal.VALUESET_NOT_LOADED, f"value set {term.url!r} is not loaded"
            members = _expansion_members(reader(url))
            if not members:
                return CandidateRefusal.VALUESET_EXPANSION_EMPTY, (
                    f"the expansion of value set {url!r} is empty: no code can satisfy it")
            return members[0], ValueProvenance(  # sorted (system, code): never file order
                "valueset_expansion", operator, "any_member_of_value_set", term.library, term.id,
                url, 0, len(members),
            )
        if term.code is None:
            return CandidateRefusal.TERMINOLOGY_UNRESOLVED, f"code {term.id!r} declares no code"
        code: dict[str, str] = {"code": str(term.code)}
        for key in ("system", "display", "version"):
            if getattr(term, key) is not None:
                code[key] = str(getattr(term, key))
        return code, ValueProvenance(
            "named_code", operator, "exactly_this_value", term.library, term.id, term.url, None, None)
    listed = value.type == "list"
    provenance = ValueProvenance(
        "list_member" if listed else "literal", operator,
        "any_member_of_list" if listed else "exactly_this_value", None, None, None,
        0 if listed else None, len(value.items) if listed else None,
    )
    item = value.items[0]
    if item.kind == "decimal":
        text = str(item.value)
        if not decimal_is_carried(text):
            return CandidateRefusal.VALUE_NOT_REPRESENTABLE, (
                f"decimal literal {text!r} is not carried by the JSON store")
        return (int(text) if "." not in text else float(text)), provenance
    if item.kind == "time":
        return str(item.value).removeprefix("T"), provenance  # a FHIR time carries no ``T``
    return item.value, provenance


def _expansion_members(rows: _t.Sequence[_t.Sequence[_t.Any]]) -> list[dict[str, str]]:
    """The expansion's codings in sorted (system, code, display) order, so two
    runs propose the same value whatever order the expansion lists them in."""
    members: list[dict[str, str]] = []
    for system, code, display in sorted(
        (row[0], row[1], row[2]) for row in rows if row[1] is not None
    ):
        if system is None:
            system = ""  # a row without a system matches its code in any system: sorted first
        member = {"code": str(code)}
        if system:
            member["system"] = str(system)
        if display is not None:
            member["display"] = str(display)
        members.append(member)
    return members


# ---------------------------------------------------------------------------
# Siblings and sufficiency (§3.4)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Merged:
    """An absent sibling whose own expected value is derivable: the op that
    supplies it and the population labels its requirement reaches."""

    requirement_id: str
    path: str
    op: dict[str, _t.Any]
    labels: tuple[str, ...]


def _sibling_op(
    other: Requirement, record: RecordEvidence, resource_id: str, registry: _t.Any,
    terms: _t.Mapping[tuple[str | None, str], _t.Any], reader: ExpansionReader, loaded: set[str],
) -> _Merged | None:
    """``None`` when no value can be derived for an absent sibling (an element
    requirement has none; neither has an ordering operator, an unloaded value
    set, or a field whose type cannot take the value)."""
    predicate = other.predicate
    if other.kind is not RequirementKind.PREDICATE or predicate is None \
            or predicate.operator not in WITNESS_OPERATORS:
        return None
    located = locate_absence(record.resource, str(other.element_path))
    if isinstance(located, _Named) or located.field_path is None:
        return None
    value, provenance = _witness(predicate, terms, reader, loaded)
    if isinstance(value, CandidateRefusal):
        return None
    try:
        type_code = field_type_code(str(other.resource_type), str(other.element_path), registry)
        value = _fit_field(value, str(other.resource_type), str(other.element_path), type_code)
        validate_field_value(str(other.resource_type), str(other.element_path), value, registry)
    except FieldValueError:
        return None
    return _Merged(
        other.id, str(other.element_path), _field_op(resource_id, located, value),
        tuple(sorted({dep.population or "" for dep in other.dependency} - {""})),
    )


@cache
def _choice_root(resource_type: str, segment: str, registry: _t.Any) -> str | None:
    """The choice element a path SEGMENT spells (``effective`` for
    ``effectivePeriod``), or ``None``. Read from the registry's choice names:
    a spelling is the choice's name followed by a type suffix."""
    registry.load_resource(resource_type)  # the registry holds a type only once it is loaded
    if registry.is_choice_element(resource_type, segment):
        return segment
    for cut in range(1, len(segment)):
        if registry.is_choice_element(resource_type, segment[:cut]):
            return segment[:cut]
    return None


def _choice_roots(path: str, resource_type: str, registry: _t.Any) -> set[str]:
    """The dotted prefixes of ``path`` at which it enters a choice element."""
    segments = path.split(".")
    roots: set[str] = set()
    for index, segment in enumerate(segments):
        root = _choice_root(resource_type, segment, registry)
        if root is not None:
            roots.add(".".join((*segments[:index], root)))
    return roots


def _scalar_equal(kind: str, value: _t.Any, expected: _t.Any, equivalent: bool) -> bool | None:
    """Whether ``value`` equals a typed literal item's value (``None``: not a
    literal of a comparable sort)."""
    if kind in ("string", "datetime", "time"):
        if not isinstance(value, str) or not isinstance(expected, str):
            return None
        return (_equivalence_key(value) == _equivalence_key(expected)) if equivalent else value == expected
    if kind == "boolean":
        return isinstance(value, bool) and value == expected
    if kind in ("integer", "decimal"):
        number = float(expected) if kind == "decimal" else expected
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value == number
    return None


def _value_satisfies(other: Requirement, value: _t.Any) -> bool | None:
    """Whether the proposed ``value`` would satisfy the same-path requirement
    ``other``: ``True`` / ``False`` / ``None`` (cannot be judged: no value yet,
    an operand that needs the data, or an operator with no witness)."""
    predicate = other.predicate
    if predicate is None:
        return True if value is not None else None  # an element: the add supplies the field
    if value is None or predicate.operator not in WITNESS_OPERATORS:
        return None
    items, kind = predicate.value.items, predicate.value.type
    if kind in ("valueset", "code"):
        return None  # a named terminology operand is judged by the assessment, not here
    if kind == "list":
        verdicts = [_scalar_equal(item.kind, value, item.value, predicate.operator == "~in") for item in items]
        return True if True in verdicts else (False if None not in verdicts else None)
    if len(items) != 1:
        return None
    return _scalar_equal(items[0].kind, value, items[0].value, predicate.operator == "~")


def _populated_choices(record: RecordEvidence, registry: _t.Any, resource_type: str) -> set[str]:
    """The CHOICE elements the record carries a value for, by the choice's
    own path (``effective`` for ``effectivePeriod``): the other spellings of
    that choice are not "other absent fields" (a record with ``effectivePeriod``
    lacks no ``effectiveDateTime``)."""
    roots: set[str] = set()
    for path, populated in record.populated.items():
        if populated:
            roots |= _choice_roots(path, resource_type, registry)
    return roots


def _shares_definition(requirement: Requirement, other: Requirement) -> bool:
    own = {(dep.library, dep.definition) for dep in requirement.dependency}
    return bool(own & {(dep.library, dep.definition) for dep in other.dependency})


def _siblings(
    contract: WorkloadContract, requirement: Requirement, record: RecordEvidence, resource_id: str,
    registry: _t.Any, terms: _t.Mapping[tuple[str | None, str], _t.Any], reader: ExpansionReader,
    loaded: set[str], value: _t.Any = None,
) -> tuple[SiblingSet, Sufficiency, list[_Merged]]:
    """``(siblings, sufficiency, merged ops)`` for ``requirement`` on ``record``.

    A sibling is another requirement of the same resource type that names an
    element path and shares a ``(library, definition)`` path with
    ``requirement`` (a ``resource`` requirement is met by the record's
    existence and names none). Each is ``satisfied`` (the record meets it, or
    it is on the very path being added and the proposed ``value`` satisfies
    it), ``absent``, ``present_not_satisfying`` (a wrong value: the
    existing-but-invalid case; or a sibling on the path being added that the
    proposed value does not satisfy) or ``unevaluated`` (``partial``, or a
    same-path requirement the value's fit cannot be judged for). The proposal
    is never suppressed because of a sibling; ``sufficiency`` says whether the
    add is known to be enough:

        blocked_by_present_values  if any present_not_satisfying
        with_other_absent_fields   else if any absent
        unknown                    else if any unevaluated
        alone                      else
    """
    buckets: dict[str, list[str]] = {"satisfied": [], "absent": [], "present_not_satisfying": [],
                                     "unevaluated": [], "unresolved": []}
    merged: list[_Merged] = []
    registry.load_resource(str(requirement.resource_type))
    choices = _populated_choices(record, registry, str(requirement.resource_type))
    for other in contract.requirements:
        if other.id == requirement.id or other.resource_type != requirement.resource_type \
                or not other.element_path or other.kind not in _PATH_KINDS \
                or not _shares_definition(requirement, other):
            continue
        if other.status is RequirementStatus.PARTIAL:
            buckets["unevaluated"].append(other.id)
            continue
        if record.satisfies.get(other.id) is True:
            buckets["satisfied"].append(other.id)
            continue
        if other.element_path == requirement.element_path:
            # the very field being added: read the sibling, do not presume it
            verdict = _value_satisfies(other, value)
            buckets[{True: "satisfied", False: "present_not_satisfying", None: "unevaluated"}[verdict]].append(
                other.id)
            continue
        if record.populated.get(str(other.element_path)) is False and (
                _choice_roots(str(other.element_path), str(requirement.resource_type), registry)
                & choices):
            # another spelling of a CHOICE the record carries a value for: not
            # another absent field, and not claimed satisfied either (its own
            # predicate, if any, is not evaluated on this record)
            buckets["unevaluated" if other.predicate is not None else "satisfied"].append(other.id)
            continue
        if record.populated.get(str(other.element_path)) is False:
            buckets["absent"].append(other.id)
            derived = _sibling_op(other, record, resource_id, registry, terms, reader, loaded)
            if derived is None:
                buckets["unresolved"].append(other.id)
            else:
                merged.append(derived)
            continue
        buckets["present_not_satisfying"].append(other.id)
    # a sibling whose path another sibling's op supplies is supplied too
    supplied = {entry.path for entry in merged}
    by_id = {r.id: r for r in contract.requirements}
    buckets["unresolved"] = sorted(
        other for other in buckets["unresolved"]
        if str(by_id[other].element_path) not in supplied
    )
    if buckets["present_not_satisfying"]:
        sufficiency = Sufficiency.BLOCKED_BY_PRESENT_VALUES
    elif buckets["absent"]:
        sufficiency = Sufficiency.WITH_OTHER_ABSENT_FIELDS
    elif buckets["unevaluated"]:
        sufficiency = Sufficiency.UNKNOWN
    else:
        sufficiency = Sufficiency.ALONE
    siblings = SiblingSet(*(tuple(sorted(buckets[name])) for name in (
        "satisfied", "absent", "present_not_satisfying", "unevaluated", "unresolved")))
    return siblings, sufficiency, sorted(merged, key=lambda item: item.requirement_id)


# ---------------------------------------------------------------------------
# The artifact
# ---------------------------------------------------------------------------
def _table_expansion_reader(connection: _t.Any, valueset_table: str) -> ExpansionReader:
    """``url -> the rows of the connection's value-set table`` (the table
    ``FHIRDataLoader.load_valuesets`` writes); the value is bound."""
    table = quote_sql_identifier(valueset_table)

    def read(url: str) -> list[tuple[_t.Any, _t.Any, _t.Any]]:
        return connection.execute(
            f"SELECT system, code, display FROM {table} WHERE valueset_url = ?", [url]
        ).fetchall()

    return read


def build_candidates(
    contract: WorkloadContract,
    connection: _t.Any,
    *,
    source_table: str = "resources",
    valueset_table: str = DEFAULT_VALUESET_TABLE,
    loaded_valuesets: _t.Collection[str] = (),
    baseline: _t.Mapping[str, _t.Any] | None = None,
    snapshot_identity: str | _t.Mapping[str, str] | None = None,
    schema_registry: FHIRSchemaRegistry | None = None,
) -> CandidateSet:
    """OBSERVED + CANDIDATE for ``contract`` on the snapshot ``source_table``,
    bound to an identity envelope (what ``fhir4ds workload candidates`` runs).

    The same bindings as ``assess_workload``: the table carries ``id,
    resourceType, resource, patient_id|patient_ref``; value sets are read from
    ``valueset_table`` and those named in ``loaded_valuesets`` are loaded (an
    empty expansion is loaded, so its emptiness is measured);
    ``snapshot_identity`` is REQUIRED (``file_snapshot_identity(path)`` or a
    name: never a default). A ``baseline`` (``PopulationRun.to_dict()``) is
    accepted only when its envelope shares this run's workload, contract
    hash, snapshot and terminology; it gives each observed record the
    patient's flags and each candidate its ``predicted`` labels. The
    connection must be UNREGISTERED (module doc). Two runs on the same inputs
    are byte-identical."""
    snapshot = normalize_snapshot_identity(snapshot_identity)
    flags = None if baseline is None else PopulationRun.from_dict(baseline)
    urls = _valueset_urls(connection, valueset_table) | set(loaded_valuesets)
    identity = WorkloadIdentity(
        contract.workload.id, contract.workload.version, contract.contract_hash,
        snapshot, tuple(sorted(urls)),
    )
    if flags is not None:
        verify_identity(identity, flags.identity, artifact="population_flags baseline")
    evidence = record_evidence(
        contract, connection, source_table=source_table, valueset_table=valueset_table,
        loaded_valuesets=loaded_valuesets,
    )
    membership = {patient: dict(row) for patient, row in flags.flags.items()} if flags else None
    assessment = assess_workload(
        contract, connection, source_table=source_table, valueset_table=valueset_table,
        loaded_valuesets=loaded_valuesets, snapshot_identity=snapshot,
    )
    observed = observe_absent_fields(
        contract, evidence, membership=membership,
        matching_patients={
            row.requirement_id: row.matching_patients
            for row in assessment.requirements if row.matching_patients is not None
        },
        patients_of_type=patient_record_counts(
            connection, source_table, sorted({str(r.resource_type) for r in contract.requirements
                                               if r.resource_type})),
    )
    candidates = propose_missing_fields(
        contract, observed, evidence, schema_registry=schema_registry, loaded_valuesets=urls,
        expansion_reader=_table_expansion_reader(connection, valueset_table),
        membership=membership,
    )
    return CandidateSet(identity, observed, candidates)


def candidates_to_dict(candidates: CandidateSet) -> dict[str, _t.Any]:
    """The JSON mapping of a candidates file (``CandidateSet.to_dict``)."""
    return candidates.to_dict()


def candidates_from_dict(data: _t.Any, *, artifact: str = "candidates file") -> CandidateSet:
    """Read a ``CANDIDATES.json``. Anything but a schema-1 file of ``observed``
    and ``candidates`` arrays under an identity envelope is a ``ValueError``
    naming ``artifact``. A ``confirmed`` key is refused: a candidates file
    cannot contain a confirmation; only a replay writes one."""
    if not isinstance(data, _t.Mapping):
        raise ValueError(f"{artifact} is not a JSON object")
    if data.get("schema_version") != CANDIDATES_SCHEMA_VERSION:
        raise ValueError(
            f"{artifact} has schema_version {data.get('schema_version')!r}; this fhir4ds reads "
            f"{CANDIDATES_SCHEMA_VERSION!r}: re-run `fhir4ds workload candidates`"
        )
    if "confirmed" in data:
        raise ValueError(
            f"{artifact} carries a 'confirmed' key: a candidates file cannot contain a confirmation; "
            "only a replay writes one (IMPACTS.json)"
        )
    extra = sorted(set(data) - {"schema_version", "identity", "observed", "candidates", "counts"})
    if extra:
        raise ValueError(f"{artifact} carries keys this reader does not know: {extra}")
    identity = WorkloadIdentity.from_dict(data.get("identity"), artifact=artifact)
    for name in ("observed", "candidates"):
        if not isinstance(data.get(name), list):
            raise ValueError(f"{artifact} has no '{name}' list")
    result = CandidateSet(
        identity,
        tuple(AbsentField.from_dict(item) for item in data["observed"]),
        tuple(MissingFieldCandidate.from_dict(item) for item in data["candidates"]),
    )
    if "counts" in data and data["counts"] != result.to_dict()["counts"]:
        raise ValueError(f"{artifact} counts {dict(data['counts'])!r} do not match its own contents")
    return result


@dataclass(frozen=True)
class CandidateSet:
    """``CANDIDATES.json``: the observed absences and the candidates derived
    from them, under one identity envelope. Two sibling ``counts`` objects,
    each counting its own category; there is no ``confirmed`` and no total."""

    identity: WorkloadIdentity
    observed: tuple[AbsentField, ...]
    candidates: tuple[MissingFieldCandidate, ...]

    def counts(self) -> dict[str, dict[str, int]]:
        return {
            "observed": {"absent_fields": len(self.observed),
                         "patients": len({item.patient_id for item in self.observed})},
            "candidate": {
                "proposed": sum(c.status is CandidateStatus.PROPOSED for c in self.candidates),
                "not_proposed": sum(c.status is CandidateStatus.NOT_PROPOSED for c in self.candidates),
            },
        }

    def candidate(self, candidate_id: str) -> MissingFieldCandidate:
        for item in self.candidates:
            if item.id == candidate_id:
                return item
        raise KeyError(candidate_id)

    def to_dict(self) -> dict[str, _t.Any]:
        """JSON mapping, sorted by (patient, resource type, resource id,
        requirement id): two runs on the same inputs are byte-identical."""
        return {
            "schema_version": CANDIDATES_SCHEMA_VERSION,
            "identity": self.identity.to_dict(),
            "observed": [item.to_dict() for item in self.observed],
            "candidates": [item.to_dict() for item in self.candidates],
            "counts": self.counts(),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=1, ensure_ascii=False) + "\n"
