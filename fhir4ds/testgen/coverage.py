"""Decision coverage: which CQL decisions a set of fixtures actually exercises.

Three phases (plan §5.2), kept honest about their basis:

1. **Static** — every decision point is classified supported / unsupported by
   ``decisionpoints``; unsupported ones are reported, never counted as covered.
2. **Evidence** — ``explain_patient`` (audit FULL) evidence is matched to
   decision points. Two bases exist, measured on this engine:
   - ``evidence-leaf``: a scalar comparison leaf carries attribute, value,
     operator and threshold (e.g. ``First(...).status = 'final'``);
   - ``qualifying-row``: a retrieve that matched a ``where`` clause emits only
     an ``exists`` leaf, so a matched retrieve proves some row passed the
     predicates, but not which one, nor its operands.
   A definition that was merely *evaluated* for a patient is recorded as such —
   "definition evaluated" is not "decision exercised".
3. **Probes** — differential probes live in ``generate`` (mutate + re-explain);
   their results are folded back through :func:`compute`.

Every figure is derived from evidence the engine produced; nothing is inferred
from the CQL text beyond the static classification.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .decisionpoints import DecisionPoint, DecisionPointSet

SCHEMA = 1

EXERCISED_TRUE = "exercised_true"
EXERCISED_FALSE = "exercised_false"
EXERCISED_NULL = "exercised_null"
EXERCISED = "exercised"  # exercised, operand outcome not observable
EVALUATED = "evaluated_only"
NOT_EVALUATED = "not_evaluated"
UNSUPPORTED = "unsupported"

_EXERCISED_STATUSES = frozenset({EXERCISED_TRUE, EXERCISED_FALSE, EXERCISED_NULL, EXERCISED})

_OP_SYNONYMS: dict[str, frozenset[str]] = {
    "on or after": frozenset({"on or after", ">=", "on-or-after"}),
    "on or before": frozenset({"on or before", "<=", "on-or-before"}),
    "on-or-after": frozenset({"on or after", ">=", "on-or-after"}),
    "on-or-before": frozenset({"on or before", "<=", "on-or-before"}),
    "=": frozenset({"=", "=="}),
    "!=": frozenset({"!=", "<>"}),
}
_ALIAS_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+")
_TAG = re.compile(r"<[a-z_]+>$")


# -- static helpers -------------------------------------------------------


def _operand_text(operand: Any) -> str:
    return str(getattr(operand, "detail", "") or "")


def _attribute(dp: DecisionPoint) -> str | None:
    """The element a comparison's left operand ends in, when it is a property path."""
    text = _operand_text(dp.left)
    if not text or any(ch.isspace() for ch in text) or "'" in text or '"' in text:
        return None
    head, _, last = text.rpartition(".")
    if head:
        return last if last.isidentifier() else None
    return text if text.isidentifier() else None


def is_query_scoped(dp: DecisionPoint) -> bool:
    """True for a comparison written against a plain query alias (``O.status = 'final'``).

    Such predicates only surface as retrieve-level evidence (qualifying-row
    basis); they never produce their own leaf.
    """
    if dp.kind != "comparison":
        return False
    return ".where" in dp.path and bool(_ALIAS_PATH.fullmatch(_operand_text(dp.left)))


def _literal_text(dp: DecisionPoint) -> str | None:
    if getattr(dp.right, "kind", None) != "literal":
        return None
    text = _operand_text(dp.right)
    if not text:
        return None
    text = _TAG.sub("", text).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def _point_resource_type(points: DecisionPointSet, dp: DecisionPoint) -> str | None:
    """The retrieve type a decision reads, when unambiguous (never guessed)."""
    if dp.resource_type:
        return dp.resource_type
    types = points.definition_types.get(f"{dp.library}::{dp.definition}", ())
    return types[0] if len(types) == 1 else None


def _target_type(leaf: dict[str, Any]) -> str | None:
    target = leaf.get("target")
    if not isinstance(target, str) or not target:
        return None
    return target.split("/", 1)[0]


def _same_operator(dp_operator: str | None, leaf_operator: Any) -> bool:
    if dp_operator is None or leaf_operator is None:
        return False
    a, b = str(dp_operator), str(leaf_operator)
    return a == b or b in _OP_SYNONYMS.get(a, frozenset())


# -- observation ----------------------------------------------------------


@dataclass(frozen=True)
class CoverageObservation:
    """One patient's evidence, matched against the decision points."""

    patient_id: str
    statuses: dict[str, str]  # decision point id -> status
    bases: dict[str, str]  # decision point id -> evidence basis
    leaf_count: int
    matched_leaves: frozenset[str]  # "<definition>#<index>" of leaves matched to a point

    def to_dict(self) -> dict[str, Any]:
        return {
            "patient_id": self.patient_id,
            "statuses": dict(sorted(self.statuses.items())),
            "bases": dict(sorted(self.bases.items())),
            "leaf_count": self.leaf_count,
            "matched_leaf_count": len(self.matched_leaves),
        }


def observe_patient(
    patient_id: str,
    points: DecisionPointSet,
    definitions: Iterable[dict[str, Any]],
) -> CoverageObservation:
    """Match one ``explain_patient`` result (``.definitions``) to ``points``.

    ``definitions`` items are ``{column, result, evidence: [leaf...]}``.
    """
    dps = points.points
    definitions = list(definitions)
    by_column = {str(d.get("column")): d for d in definitions}
    leaf_count = sum(len(d.get("evidence") or []) for d in definitions)
    statuses: dict[str, str] = {}
    bases: dict[str, str] = {}
    matched: set[str] = set()

    def column_for(dp: DecisionPoint) -> str:
        qualified = f"{dp.library}::{dp.definition}"
        if qualified in by_column:
            return qualified
        if points.main_library is None or dp.library == points.main_library:
            return dp.definition
        return qualified

    def result_status(value: Any) -> str | None:
        if value is True:
            return EXERCISED_TRUE
        if value is False:
            return EXERCISED_FALSE
        if value is None:
            return EXERCISED_NULL
        return None

    for dp in dps:
        if not dp.supported:
            statuses[dp.id] = UNSUPPORTED
            continue
        column = column_for(dp)
        definition = by_column.get(column)
        statuses[dp.id] = EVALUATED if definition is not None else NOT_EVALUATED
        if definition is None or dp.kind == "connective_arm":
            continue
        leaves = list(enumerate(definition.get("evidence") or []))
        resource_type = _point_resource_type(points, dp)
        siblings = [
            other
            for other in dps
            if (other.library, other.definition) == (dp.library, dp.definition)
        ]
        if dp.kind == "exists":
            hits = [
                (i, leaf)
                for i, leaf in leaves
                if leaf.get("operator") in ("exists", "absent")
                and (resource_type is None or _target_type(leaf) in (None, resource_type))
            ]
            # A root decision's actual evaluated result is the sound outcome.
            # Nested exists decisions lack a unique identity in the audit leaf.
            if dp.path == "e" and dp.operator == "exists" and "result" in definition:
                status = result_status(definition["result"])
                if status is not None:
                    statuses[dp.id] = status
                    bases[dp.id] = "evidence-leaf" if hits else "definition-result"
                    matched.update(f"{column}#{i}" for i, _ in hits)
            elif hits and sum(other.kind == "exists" for other in siblings) == 1:
                outcomes = {leaf["operator"] for _, leaf in hits}
                if len(outcomes) == 1 and dp.operator == "exists":
                    statuses[dp.id] = EXERCISED_TRUE if outcomes == {"exists"} else EXERCISED_FALSE
                    bases[dp.id] = "evidence-leaf"
                    matched.update(f"{column}#{i}" for i, _ in hits)
            continue

        attribute, literal = _attribute(dp), _literal_text(dp)
        direct = [
            (i, leaf)
            for i, leaf in leaves
            if attribute is not None
            and literal is not None
            and leaf.get("attribute") == attribute
            and str(leaf.get("threshold")) == literal
            and _same_operator(dp.operator, leaf.get("operator"))
            and (resource_type is None or _target_type(leaf) in (None, resource_type))
        ]
        if dp.path == "e" and "result" in definition:
            status = result_status(definition["result"])
            if status is not None:
                statuses[dp.id] = status
                bases[dp.id] = "evidence-leaf" if direct else "definition-result"
                matched.update(f"{column}#{i}" for i, _ in direct)
                continue
        if direct and not is_query_scoped(dp):
            # Duplicate authored comparisons cannot be told apart by these
            # leaves. A unique signature can establish execution.
            equivalent = [
                other
                for other in siblings
                if other.kind == "comparison"
                and (_attribute(other), _literal_text(other), other.operator)
                == (attribute, literal, dp.operator)
            ]
            if len(equivalent) == 1:
                # The audit operands are rendered strings, which omit CQL
                # type/precision information. Only the matched execution is
                # established here; a root decision uses its actual result.
                statuses[dp.id] = EXERCISED
                bases[dp.id] = "evidence-leaf"
                matched.update(f"{column}#{i}" for i, _ in direct)
        elif is_query_scoped(dp) and resource_type is not None:
            # A positive result from the *same* root exists with a single
            # retrieve can attest to a qualifying row. For OR/NOT and multiple
            # retrieves it cannot attest to each predicate.
            root_exists = any(
                other.kind == "exists" and other.path == "e" and other.operator == "exists"
                for other in siblings
            )
            disjunction = any(
                other.kind == "connective_arm" and other.operator != "and" for other in siblings
            )
            hits = [
                (i, leaf)
                for i, leaf in leaves
                if leaf.get("operator") == "exists" and _target_type(leaf) == resource_type
            ]
            if (
                root_exists
                and dp.path.startswith("e.source.where")
                and definition.get("result") is True
                and not disjunction
                and hits
                and len(points.definition_types.get(f"{dp.library}::{dp.definition}", ())) == 1
            ):
                statuses[dp.id] = EXERCISED
                bases[dp.id] = "qualifying-row"
                matched.update(f"{column}#{i}" for i, _ in hits)

    # An arm requires evidence of that operand, not another operand or an
    # unrelated comparison in the same definition.
    for dp in dps:
        if dp.kind != "connective_arm" or not dp.supported:
            continue
        parent = dp.path.removesuffix(".arm.right") if dp.arm_role == "right" else dp.path
        operand_path = f"{parent}.{dp.arm_role}"
        if any(
            other.library == dp.library
            and other.definition == dp.definition
            and other.path == operand_path
            and statuses.get(other.id) in _EXERCISED_STATUSES
            for other in dps
        ):
            statuses[dp.id] = EXERCISED
            bases[dp.id] = "structural"

    return CoverageObservation(
        patient_id=patient_id,
        statuses=statuses,
        bases=bases,
        leaf_count=leaf_count,
        matched_leaves=frozenset(matched),
    )


# -- report ---------------------------------------------------------------


@dataclass(frozen=True)
class CoverageReport:
    points: DecisionPointSet
    observations: tuple[CoverageObservation, ...]
    per_point: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def exercised_ids(self) -> frozenset[str]:
        return frozenset(
            dp_id for dp_id, info in self.per_point.items() if info["status"] in _EXERCISED_STATUSES
        )

    def to_dict(self) -> dict[str, Any]:
        dps = self.points.points
        total_leaves = sum(o.leaf_count for o in self.observations)
        matched_leaves = sum(len(o.matched_leaves) for o in self.observations)
        supported = [dp for dp in dps if dp.supported]
        return {
            "schema": SCHEMA,
            "header": {
                "decision_points": len(dps),
                "supported": len(supported),
                "unsupported": len(dps) - len(supported),
                "exercised": len(self.exercised_ids),
                "exercised_rate": (
                    round(len(self.exercised_ids) / len(supported), 4) if supported else 0.0
                ),
                "patients_observed": len(self.observations),
                "evidence_leaves": total_leaves,
                "matched_leaves": matched_leaves,
                "evidence_match_rate": (
                    round(matched_leaves / total_leaves, 4) if total_leaves else 0.0
                ),
                "bases": {
                    basis: sum(1 for dp in supported if self.per_point[dp.id]["basis"] == basis)
                    for basis in (
                        "evidence-leaf",
                        "definition-result",
                        "qualifying-row",
                        "structural",
                        None,
                    )
                },
                "note": (
                    "exercised = the engine's audit evidence shows the decision fired "
                    "for at least one observed patient; evaluated_only = definition "
                    "evaluated but no evidence the decision fired"
                ),
            },
            "decision_points": [self.per_point[dp.id] for dp in dps],
            "observations": [o.to_dict() for o in self.observations],
        }


def compute(
    points: DecisionPointSet, observations: Iterable[CoverageObservation]
) -> CoverageReport:
    """Aggregate per-patient observations into one coverage report."""
    obs = tuple(observations)
    per_point: dict[str, dict[str, Any]] = {}
    for dp in points.points:
        hits = [o for o in obs if o.statuses.get(dp.id) in _EXERCISED_STATUSES]
        seen = {o.statuses.get(dp.id, NOT_EVALUATED) for o in obs}
        if not dp.supported:
            status = UNSUPPORTED
        elif EXERCISED_TRUE in seen:
            status = EXERCISED_TRUE
        elif EXERCISED in seen:
            status = EXERCISED  # outcome unobservable; never reported as false
        elif EXERCISED_FALSE in seen:
            status = EXERCISED_FALSE
        elif EXERCISED_NULL in seen:
            status = EXERCISED_NULL
        elif seen & {EVALUATED}:
            status = EVALUATED
        else:
            status = NOT_EVALUATED
        bases = sorted({o.bases.get(dp.id) for o in hits if o.bases.get(dp.id)})
        info = dp.to_dict()
        info.update(
            status=status,
            exercised_by=sorted(o.patient_id for o in hits),
            observed_status=sorted({o.statuses[dp.id] for o in hits if dp.id in o.statuses}),
            basis=bases[0] if bases else None,
        )
        per_point[dp.id] = info
    return CoverageReport(points=points, observations=obs, per_point=per_point)
