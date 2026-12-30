"""Before/after comparison of two enrichment runs (AMUX-315, design §5.7)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .contract import AUTOMATIC_OUTCOME
from .normalize import nullable_sort_key
from .records import EnrichmentEntry, EnrichmentRun

CATEGORIES = (
    "unchanged",
    "newly_resolved",
    "no_longer_resolved",
    "target_changed",
    "newly_ambiguous",
    "no_longer_ambiguous",
    "newly_inactive",
    "no_longer_inactive",
    "other_outcome_changed",
)

_Signature = tuple[str, tuple[tuple[str, str], ...]]


def _signature(entry: EnrichmentEntry) -> _Signature:
    targets = tuple(sorted((str(t.get("source")), str(t.get("code"))) for t in entry.targets))
    return entry.outcome, targets


def _classify(before: EnrichmentEntry | None, after: EnrichmentEntry | None) -> str | None:
    if before is None or after is None:
        return None  # the coding exists in one run only: counted under "unpaired"
    if _signature(before) == _signature(after):
        return "unchanged"
    if after.outcome == "ambiguous" and before.outcome != "ambiguous":
        return "newly_ambiguous"
    if before.outcome == "ambiguous" and after.outcome != "ambiguous":
        return "no_longer_ambiguous"
    if after.outcome == "inactive" and before.outcome != "inactive":
        return "newly_inactive"
    if before.outcome == "inactive" and after.outcome != "inactive":
        return "no_longer_inactive"
    if after.outcome == AUTOMATIC_OUTCOME and before.outcome != AUTOMATIC_OUTCOME:
        return "newly_resolved"
    if before.outcome == AUTOMATIC_OUTCOME and after.outcome != AUTOMATIC_OUTCOME:
        return "no_longer_resolved"
    if after.outcome == AUTOMATIC_OUTCOME and before.outcome == AUTOMATIC_OUTCOME:
        return "target_changed"
    return "other_outcome_changed"


def _by_key(entries) -> dict[tuple[str, str, str | None], list[EnrichmentEntry]]:
    grouped: dict[tuple[str, str, str | None], list[EnrichmentEntry]] = {}
    for entry in entries:
        grouped.setdefault(entry.key, []).append(entry)
    return grouped


def compare_runs(before: EnrichmentRun, after: EnrichmentRun) -> dict[str, Any]:
    """Per-vocabulary-pair change counts, with the release and policy difference stated.

    Every occurrence of a coding is classified. A coding whose occurrences disagree
    within one run (same key, different outcome or targets) is never silently
    collapsed: it is counted under ``conflicting`` and left out of the categories.
    """
    before_by_key = _by_key(before.entries)
    after_by_key = _by_key(after.entries)
    per_pair: dict[str, Counter[str]] = {}
    unpaired = {"before_only": 0, "after_only": 0}
    conflicting = {"before": 0, "after": 0}
    for key in sorted(set(before_by_key) | set(after_by_key), key=nullable_sort_key):
        b, a = before_by_key.get(key), after_by_key.get(key)
        b_conflicts = b is not None and len({_signature(e) for e in b}) > 1
        a_conflicts = a is not None and len({_signature(e) for e in a}) > 1
        conflicting["before"] += b_conflicts
        conflicting["after"] += a_conflicts
        if b_conflicts or a_conflicts:
            continue
        pair = (a or b)[0].pair
        counter = per_pair.setdefault(f"{pair[0]}->{pair[1]}", Counter())
        if a is None or b is None:
            unpaired["before_only" if a is None else "after_only"] += len(b or a)
            continue
        for category in (_classify(x, y) for x, y in zip(b, a, strict=True)):
            counter[category] += 1
    totals = Counter()
    for counter in per_pair.values():
        totals.update(counter)
    return {
        "schema_version": 1,
        "before": {
            "terminology_release": before.terminology_release,
            "policy_digest": before.policy_digest,
        },
        "after": {
            "terminology_release": after.terminology_release,
            "policy_digest": after.policy_digest,
        },
        "release_changed": before.terminology_release != after.terminology_release,
        "policy_changed": before.policy_digest != after.policy_digest,
        "unpaired": unpaired,
        "conflicting": conflicting,
        "per_vocabulary_pair": {
            pair: {category: counter.get(category, 0) for category in CATEGORIES}
            | {"total": sum(counter.values())}
            for pair, counter in sorted(per_pair.items())
        },
        "totals": {category: totals.get(category, 0) for category in CATEGORIES},
    }
