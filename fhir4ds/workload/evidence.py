"""The three evidence categories of the workload tool (FHIR4-191 §1, ADR 0017).

OBSERVED   what the data shows: a fact read from the snapshot (an absent field).
CANDIDATE  what the tool proposes; never a fact (a value derived from a
           requirement's expected value, labelled ``proposed``).
CONFIRMED  what a replay proved; exists only after a replay (it is the replay's
           answer, typed in the version-2 impacts file: ``replay.ReplayResult.to_dict``).

The three are never blended and never summed: a candidates file
(:class:`CandidateSet`) holds ``observed`` and ``candidates`` and has no
``confirmed`` key; an impact says ``confirmed`` only after a replay and only as
predicted. ``replay.CandidateBasis`` lives here too: it says HOW a proposal's
value was reasoned (``added_value``: where the data shows none; ``replaced_value``:
replacing a value the data shows), which is a different question from which
operation writes it (a JSON-null key is written by ``set_field``).
"""

from __future__ import annotations

import typing as _t
from dataclasses import dataclass
from enum import Enum

from .contract import canonical_text
from .identity import WorkloadIdentity

__all__ = [
    "AbsentField",
    "CandidateBasis",
    "CandidateRefusal",
    "CandidateStatus",
    "EvidenceCategory",
    "MissingFieldCandidate",
    "SiblingSet",
    "Sufficiency",
    "ValueProvenance",
    "candidate_id",
]


class EvidenceCategory(str, Enum):
    OBSERVED = "observed"        # what the data shows; a fact read from the snapshot
    CANDIDATE = "candidate"      # what the tool proposes; never a fact
    CONFIRMED = "confirmed"      # what a replay proved; exists only after a replay


class CandidateBasis(str, Enum):
    #: the proposal replaces a value the data shows (an authored set_field / add_coding edit)
    REPLACED_VALUE = "replaced_value"
    #: the proposal adds a value where the data shows none; derived from the requirement only
    ADDED_VALUE = "added_value"
    MIXED = "mixed"              # a replay whose ops contain both bases


class CandidateStatus(str, Enum):
    PROPOSED = "proposed"              # ops derivable; labelled proposed
    NOT_PROPOSED = "not_proposed"      # reason in CandidateRefusal; ops == []


class CandidateRefusal(str, Enum):
    """The fixed vocabulary of reasons no value was proposed; a detail string
    accompanies it but is never the only carrier."""

    NO_EXPECTED_VALUE = "no_expected_value"            # element requirement: no value to derive
    NO_WITNESS_VALUE = "no_witness_value"              # ordering / negated operator
    PARENT_ABSENT = "parent_absent"
    REPEATED_ELEMENT = "repeated_element"              # repeated element with no item to name
    AMBIGUOUS_ELEMENT = "ambiguous_element"            # several items; none is "the" one
    UNKNOWN_FIELD_TYPE = "unknown_field_type"          # schema registry has no type (choice path)
    UNSUPPORTED_FIELD_TYPE = "unsupported_field_type"
    VALUE_TYPE_MISMATCH = "value_type_mismatch"        # predicate value sort ≠ field type family
    VALUE_NOT_REPRESENTABLE = "value_not_representable"
    TERMINOLOGY_UNRESOLVED = "terminology_unresolved"
    VALUESET_NOT_LOADED = "valueset_not_loaded"
    VALUESET_EXPANSION_EMPTY = "valueset_expansion_empty"


class Sufficiency(str, Enum):
    ALONE = "alone"                          # every sibling requirement is met by the record
    WITH_OTHER_ABSENT_FIELDS = "with_other_absent_fields"
    BLOCKED_BY_PRESENT_VALUES = "blocked_by_present_values"
    UNKNOWN = "unknown"                      # a sibling is partial / not evaluable


#: how a field can be absent from a record
ABSENT_AS = ("missing_key", "json_null", "empty_value")


@dataclass(frozen=True)
class AbsentField:
    """OBSERVED: a field a requirement names is absent on one record."""

    patient_id: str
    resource_type: str
    resource_id: str          # "Type/id"
    requirement_id: str
    element_path: str
    #: ``missing_key`` | ``json_null`` (the key is there, its value JSON null)
    #: | ``empty_value`` (the key is there with no value: ``""``, ``[]``, ``{}``)
    absent_as: str
    #: the first segment prefix of ``element_path`` the record lacks
    absent_at: str
    patient_records_of_type: int
    records_satisfying_requirement: int   # always 0 here (a candidate needs the failure)
    records_present_not_satisfying: int
    #: baseline population flags of the patient; ``None`` without a baseline
    membership: dict[str, bool] | None

    @property
    def category(self) -> EvidenceCategory:
        return EvidenceCategory.OBSERVED

    def to_dict(self) -> dict[str, _t.Any]:
        return {
            "category": self.category.value,
            "patient_id": self.patient_id,
            "resource_type": self.resource_type,
            "resource_id": self.resource_id,
            "requirement_id": self.requirement_id,
            "element_path": self.element_path,
            "absent_as": self.absent_as,
            "absent_at": self.absent_at,
            "patient_records_of_type": self.patient_records_of_type,
            "records_satisfying_requirement": self.records_satisfying_requirement,
            "records_present_not_satisfying": self.records_present_not_satisfying,
            "membership": dict(self.membership) if self.membership is not None else None,
        }

    @classmethod
    def from_dict(cls, data: _t.Mapping[str, _t.Any]) -> AbsentField:
        if data.get("category") != EvidenceCategory.OBSERVED.value:
            raise ValueError(f"an observed record has category {EvidenceCategory.OBSERVED.value!r}, "
                             f"not {data.get('category')!r}")
        absent_as = data.get("absent_as")
        if absent_as not in ABSENT_AS:
            raise ValueError(f"absent_as {absent_as!r} is not one of {ABSENT_AS}")
        for name in ("patient_id", "resource_type", "resource_id", "requirement_id", "element_path",
                     "absent_at"):
            if not isinstance(data.get(name), str) or not data[name]:
                raise ValueError(f"an observed record needs a non-empty string {name!r}")
        counts = {}
        for name in ("patient_records_of_type", "records_satisfying_requirement",
                     "records_present_not_satisfying"):
            value = data.get(name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"an observed record needs an integer {name!r}")
            counts[name] = value
        membership = data.get("membership")
        if membership is not None and (
            not isinstance(membership, _t.Mapping)
            or not all(isinstance(flag, bool) for flag in membership.values())
        ):
            raise ValueError("membership must be null or a mapping of population -> Boolean")
        return cls(
            data["patient_id"], data["resource_type"], data["resource_id"], data["requirement_id"],
            data["element_path"], absent_as, data["absent_at"], **counts,
            membership={str(k): v for k, v in membership.items()} if membership is not None else None,
        )


@dataclass(frozen=True)
class ValueProvenance:
    """Where a proposed value comes from: the requirement's typed value alone."""

    #: ``literal`` | ``list_member`` | ``named_code`` | ``valueset_expansion``
    source: str
    operator: str
    #: ``exactly_this_value`` | ``any_member_of_list`` | ``any_member_of_value_set``
    admits: str
    library: str | None
    name: str | None
    url: str | None
    selected_index: int | None
    expansion_size: int | None

    def to_dict(self) -> dict[str, _t.Any]:
        return {
            "source": self.source, "operator": self.operator, "admits": self.admits,
            "library": self.library, "name": self.name, "url": self.url,
            "selected_index": self.selected_index, "expansion_size": self.expansion_size,
        }

    @classmethod
    def from_dict(cls, data: _t.Mapping[str, _t.Any]) -> ValueProvenance:
        for name in ("source", "operator", "admits"):
            if not isinstance(data.get(name), str) or not data[name]:
                raise ValueError(f"a provenance needs a non-empty string {name!r}")
        for name in ("library", "name", "url"):
            if data.get(name) is not None and not isinstance(data[name], str):
                raise ValueError(f"provenance {name!r} must be a string or null")
        for name in ("selected_index", "expansion_size"):
            value = data.get(name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise ValueError(f"provenance {name!r} must be an integer or null")
        return cls(
            data["source"], data["operator"], data["admits"], data.get("library"), data.get("name"),
            data.get("url"), data.get("selected_index"), data.get("expansion_size"),
        )


@dataclass(frozen=True)
class SiblingSet:
    """The other requirements of the record's type that share a definition
    path with the candidate's requirement, by what the record shows for them."""

    satisfied: tuple[str, ...]
    absent: tuple[str, ...]
    present_not_satisfying: tuple[str, ...]
    unevaluated: tuple[str, ...]
    #: absent siblings for which no value can be derived (no expected value)
    unresolved: tuple[str, ...]

    def to_dict(self) -> dict[str, list[str]]:
        return {
            "satisfied": list(self.satisfied), "absent": list(self.absent),
            "present_not_satisfying": list(self.present_not_satisfying),
            "unevaluated": list(self.unevaluated), "unresolved": list(self.unresolved),
        }

    @classmethod
    def from_dict(cls, data: _t.Mapping[str, _t.Any]) -> SiblingSet:
        sets = {}
        for name in ("satisfied", "absent", "present_not_satisfying", "unevaluated", "unresolved"):
            value = data.get(name)
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"siblings.{name} must be a list of requirement ids")
            sets[name] = tuple(value)
        return cls(**sets)


@dataclass(frozen=True)
class MissingFieldCandidate:
    """CANDIDATE: a proposed value for an absent field, derived ONLY from the
    requirement's typed expected value. ``ops`` is what a replay applies (one
    ``add_field``, or ``set_field`` for a key that is there with no value;
    more ops when absent siblings' values are merged, §3.4)."""

    id: str
    status: CandidateStatus
    observed: AbsentField
    value: _t.Any | None
    provenance: ValueProvenance | None
    sufficiency: Sufficiency
    siblings: SiblingSet
    ops: tuple[dict[str, _t.Any], ...]
    refusal: CandidateRefusal | None
    #: the reason in words; never the only carrier
    detail: str
    #: population labels the requirements reach, expected to become true
    predicted: tuple[str, ...]

    @property
    def category(self) -> EvidenceCategory:
        return EvidenceCategory.CANDIDATE

    @property
    def basis(self) -> CandidateBasis:
        return CandidateBasis.ADDED_VALUE

    def to_dict(self) -> dict[str, _t.Any]:
        return {
            "id": self.id,
            "category": self.category.value,
            "basis": self.basis.value,
            "status": self.status.value,
            "observed": self.observed.to_dict(),
            "value": self.value,
            "provenance": self.provenance.to_dict() if self.provenance is not None else None,
            "sufficiency": self.sufficiency.value,
            "siblings": self.siblings.to_dict(),
            "ops": [dict(op) for op in self.ops],
            "refusal": self.refusal.value if self.refusal is not None else None,
            "detail": self.detail,
            "predicted": list(self.predicted),
        }

    @classmethod
    def from_dict(cls, data: _t.Mapping[str, _t.Any]) -> MissingFieldCandidate:
        if data.get("category") != EvidenceCategory.CANDIDATE.value:
            raise ValueError(f"a candidate has category {EvidenceCategory.CANDIDATE.value!r}, "
                             f"not {data.get('category')!r}")
        if data.get("basis") != CandidateBasis.ADDED_VALUE.value:
            raise ValueError(f"a missing-field candidate has basis {CandidateBasis.ADDED_VALUE!r}, "
                             f"not {data.get('basis')!r}")
        status = CandidateStatus(_need(data, "status"))
        refusal = data.get("refusal")
        ops = data.get("ops")
        if not isinstance(ops, list) or not all(isinstance(op, dict) for op in ops):
            raise ValueError("a candidate's ops must be a list of objects")
        detail = data.get("detail")
        if not isinstance(detail, str) or not detail:
            raise ValueError("a candidate needs a non-empty string 'detail'")
        predicted = data.get("predicted")
        if not isinstance(predicted, list) or not all(isinstance(p, str) for p in predicted):
            raise ValueError("a candidate's predicted must be a list of population labels")
        if status is CandidateStatus.PROPOSED and (not ops or refusal is not None):
            raise ValueError("a proposed candidate has ops and no refusal")
        if status is CandidateStatus.NOT_PROPOSED and (ops or refusal is None):
            raise ValueError("a not_proposed candidate has no ops and a refusal")
        provenance = data.get("provenance")
        return cls(
            id=_need(data, "id"), status=status, observed=AbsentField.from_dict(_need(data, "observed")),
            value=data.get("value"),
            provenance=None if provenance is None else ValueProvenance.from_dict(provenance),
            sufficiency=Sufficiency(_need(data, "sufficiency")),
            siblings=SiblingSet.from_dict(_need(data, "siblings")), ops=tuple(ops),
            refusal=None if refusal is None else CandidateRefusal(refusal), detail=detail,
            predicted=tuple(predicted),
        )


def _need(data: _t.Mapping[str, _t.Any], key: str) -> _t.Any:
    value = data.get(key)
    if value is None:
        raise ValueError(f"a candidate needs {key!r}")
    return value


def candidate_id(
    contract_hash: str, patient_id: str, resource_id: str, requirement_id: str,
) -> str:
    """Content address of a candidate: sha1 of (contract hash, patient,
    resource, requirement id). The same absence under the same contract always
    has the same id, whatever the order the records were read in."""
    import hashlib

    return hashlib.sha1(
        canonical_text([contract_hash, patient_id, resource_id, requirement_id]).encode("utf-8")
    ).hexdigest()


#: typing only: the replay reads these attributes of a candidate
_WORKLOAD_IDENTITY = WorkloadIdentity
