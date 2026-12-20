"""Claim version and cancellation lifecycle for claims ingestion (AMUX-314).

Pure logic. Normalized source lifecycle rules arrive in the mapping config
(which columns signal adjustment / cancellation / version); this module only
derives, deterministically:

- the ``version_discriminator`` used in resource identity (a new source claim
  version MUST produce a new resource id);
- the FHIR ``ExplanationOfBenefit.status`` (``active`` / ``cancelled``);
- the active-claim-state reduction over all delivered versions.

Recorded deviation (design A-002): CARIN CBB profiles constrain
``ExplanationOfBenefit.status`` to ``active``; a cancelled claim is knowingly
outside the profile and is flagged in the coverage report, never hidden.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

ACTIVE = "active"
CANCELLED = "cancelled"


class LifecycleError(ValueError):
    """Typed error for unusable lifecycle configuration."""


@dataclass(frozen=True)
class LifecycleRules:
    """Which normalized contract fields carry lifecycle signals."""

    version_field: str = "claim_version"
    adjustment_field: str = "adjustment_indicator"
    # Default for normalized feeds; raw CCLF adjustment types require source reconciliation.
    adjustment_baseline: str = "1"
    final_action_field: str = "final_action"
    final_action_true: tuple[str, ...] = ("1", "true", "y", "yes", "final")
    cancel_field: str = "cancel_flag"
    cancel_values: tuple[str, ...] = ("1", "true", "y", "yes", "void", "canceled", "cancelled")
    cancel_false: tuple[str, ...] = ("0", "false", "n", "no")
    final_action_false: tuple[str, ...] = ("0", "false", "n", "no")

    def __post_init__(self) -> None:
        for positive, negative in (
            (self.cancel_values, self.cancel_false),
            (self.final_action_true, self.final_action_false),
        ):
            if {_clean(v) for v in positive} & {_clean(v) for v in negative}:
                raise LifecycleError("lifecycle true and false code sets must be disjoint")

    @classmethod
    def from_mapping(cls, data: dict[str, Any] | None) -> LifecycleRules:
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise LifecycleError("lifecycle_rules must be an object")
        unknown = set(data) - {
            "version_field",
            "adjustment_field",
            "adjustment_baseline",
            "final_action_field",
            "final_action_true",
            "cancel_field",
            "cancel_values",
            "cancel_false",
            "final_action_false",
        }
        if unknown:
            raise LifecycleError(f"unknown lifecycle rule keys {sorted(unknown)}")
        kwargs = dict(data)
        for key, value in kwargs.items():
            if key in ("final_action_true", "cancel_values", "cancel_false", "final_action_false"):
                if not isinstance(value, (list, tuple)) or not all(
                    isinstance(v, (str, int, bool)) for v in value
                ):
                    raise LifecycleError(f"{key} must be a list of scalar codes")
                kwargs[key] = tuple(_clean(v) for v in value)
            elif not isinstance(value, str) or not value.strip():
                raise LifecycleError(f"{key} must be a non-empty string")
        return cls(**kwargs)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip().lower()


def canonical_version(value: Any) -> str:
    """Canonical nonnegative numeric revision; allow a missing original version."""
    version = _clean(value)
    if not version:
        return ""
    if not re.fullmatch(r"[0-9]+", version):
        raise LifecycleError(f"non-numeric, unordered claim version {value!r}")
    return str(int(version))


def version_discriminator(row: dict[str, Any], rules: LifecycleRules) -> str:
    """The identity version component for one claim row.

    Use an explicit revision for adjustments or cancellations. A raw action
    code is not an ordered revision. Unversioned originals use stable ``"0"``.
    """
    version = canonical_version(row.get(rules.version_field))
    if version:
        return version
    adjustment = _clean(row.get(rules.adjustment_field))
    if (adjustment and adjustment != _clean(rules.adjustment_baseline)) or claim_status(
        row, rules
    ) == CANCELLED:
        raise LifecycleError(
            "adjusted or cancelled claims must supply an explicit numeric claim_version"
        )
    return "0"


def claim_status(row: dict[str, Any], rules: LifecycleRules) -> str:
    """FHIR EOB status for one claim row."""
    cancel = _flag(
        row.get(rules.cancel_field), rules.cancel_values, rules.cancel_false, rules.cancel_field
    )
    final = _flag(
        row.get(rules.final_action_field),
        rules.final_action_true,
        rules.final_action_false,
        rules.final_action_field,
    )
    # False final_action is a declared normalized cancellation convention;
    # raw CCLF adjustment/cancellation pairing must happen before this step.
    return CANCELLED if cancel is True or final is False else ACTIVE


def _flag(
    value: Any, positive: tuple[str, ...], negative: tuple[str, ...], field: str
) -> bool | None:
    code = _clean(value)
    if not code:
        return None
    if code in {_clean(v) for v in positive}:
        return True
    if code in {_clean(v) for v in negative}:
        return False
    raise LifecycleError(f"unmapped lifecycle code {value!r} for {field}")


@dataclass(frozen=True)
class ClaimVersion:
    """One delivered claim version, reduced for state review."""

    claim_id: str
    version: str
    status: str
    resource_id: str
    source_kind: str = "medical_header"
    mapping_id: str = ""
    source_system: str = ""

    @property
    def sort_key(self) -> tuple[int, str]:
        return (_version_order(self.version), self.version)


def _version_order(version: str) -> int:
    try:
        return int(version)
    except ValueError:
        return -1


def active_state(versions: Iterable[ClaimVersion]) -> ClaimVersion | None:
    """The active version of a claim: the highest-numbered delivered version.

    Cancellations do not delete: the latest version carries ``cancelled``
    status and becomes the active state; history stays queryable.
    """
    candidates = sorted(versions, key=lambda v: v.sort_key)
    if not candidates:
        return None
    latest = candidates[-1]
    if any(candidate.sort_key[0] < 0 for candidate in candidates):
        # Non-numeric versions cannot be ordered; the mapping must supply a
        # numeric version column — fail fast rather than guess.
        raise LifecycleError(
            f"claim {latest.claim_id!r} has non-numeric, unordered versions; "
            "bind a numeric claim_version column in the mapping"
        )
    if len({candidate.sort_key[0] for candidate in candidates}) != len(
        {candidate.version for candidate in candidates}
    ):
        raise LifecycleError(
            f"claim {latest.claim_id!r} has distinct version identifiers with equal numeric order"
        )
    return latest


__all__ = [
    "ACTIVE",
    "CANCELLED",
    "ClaimVersion",
    "LifecycleError",
    "LifecycleRules",
    "active_state",
    "claim_status",
    "version_discriminator",
    "canonical_version",
]
