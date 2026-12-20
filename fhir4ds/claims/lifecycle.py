"""Claim version and cancellation lifecycle for claims ingestion (AMUX-314).

Pure logic. The CCLF-style lifecycle rules arrive in the mapping config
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

from dataclasses import dataclass
from typing import Any, Iterable

ACTIVE = "active"
CANCELLED = "cancelled"


class LifecycleError(ValueError):
    """Typed error for unusable lifecycle configuration."""


@dataclass(frozen=True)
class LifecycleRules:
    """Which normalized contract fields carry lifecycle signals."""

    version_field: str = "claim_version"
    adjustment_field: str = "adjustment_indicator"
    # Raw value meaning "original" (CCLF DSEG 1); a different value is a new version.
    adjustment_baseline: str = "1"
    final_action_field: str = "final_action"
    final_action_true: tuple[str, ...] = ("1", "true", "y", "yes", "final")
    cancel_field: str = "cancel_flag"
    cancel_values: tuple[str, ...] = ("1", "true", "y", "yes", "void", "canceled")

    @classmethod
    def from_mapping(cls, data: dict[str, Any] | None) -> "LifecycleRules":
        if not data:
            return cls()
        unknown = set(data) - {
            "version_field",
            "adjustment_field",
            "adjustment_baseline",
            "final_action_field",
            "final_action_true",
            "cancel_field",
            "cancel_values",
        }
        if unknown:
            raise LifecycleError(
                f"unknown lifecycle rule keys {sorted(unknown)}"
            )
        kwargs = dict(data)
        if "final_action_true" in kwargs:
            kwargs["final_action_true"] = tuple(map(str, kwargs["final_action_true"]))
        if "cancel_values" in kwargs:
            kwargs["cancel_values"] = tuple(map(str, kwargs["cancel_values"]))
        return cls(**kwargs)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip().lower()


def version_discriminator(row: dict[str, Any], rules: LifecycleRules) -> str:
    """The identity version component for one claim row.

    Precedence: explicit version column, else a non-baseline adjustment
    indicator value, else the stable base ``"0"``.
    """
    version = _clean(row.get(rules.version_field))
    if version:
        return version
    adjustment = _clean(row.get(rules.adjustment_field))
    if adjustment and adjustment != _clean(rules.adjustment_baseline):
        return adjustment
    return "0"


def claim_status(row: dict[str, Any], rules: LifecycleRules) -> str:
    """FHIR EOB status for one claim row."""
    cancel = _clean(row.get(rules.cancel_field))
    if cancel and cancel in tuple(map(str, rules.cancel_values)):
        return CANCELLED
    final = _clean(row.get(rules.final_action_field))
    if final and final not in tuple(map(str, rules.final_action_true)):
        # A final-action value that is present but falsy marks a voided/
        # retracted line in CCLF-style feeds; treat as cancelled and let the
        # coverage report flag the deviation.
        return CANCELLED
    return ACTIVE


@dataclass(frozen=True)
class ClaimVersion:
    """One delivered claim version, reduced for state review."""

    claim_id: str
    version: str
    status: str
    resource_id: str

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
    if latest.sort_key[0] < 0:
        # Non-numeric versions cannot be ordered; the mapping must supply a
        # numeric version column — fail fast rather than guess.
        raise LifecycleError(
            f"claim {latest.claim_id!r} has non-numeric, unordered versions; "
            "bind a numeric claim_version column in the mapping"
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
]
