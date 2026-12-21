"""Precision and coverage of a run against expectations (AMUX-315, design §5.8).

Numbers, not gates: reported per vocabulary pair so a weak pair is visible on its own.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from .contract import AUTOMATIC_OUTCOME
from .records import EnrichmentEntry, EnrichmentRun


def measure(
    run: EnrichmentRun,
    expectations: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Score ``run`` against ``{"<system>|<code>": {"outcome": ..., "target": [source, code]}}``.

    Per vocabulary pair:

    - ``precision``: the share of automatic enrichments whose target the expectation confirms;
    - ``coverage``: the share of expected automatic enrichments that were delivered correctly;
    - ``outcome_agreement``: the share of expectations whose outcome class was returned.
    """

    def split(key: str) -> tuple[str, str]:
        system, sep, code = key.partition("|")
        if not sep or not system or not code:
            raise ValueError(f"expectation key {key!r} must be '<system>|<code>'")
        return system, code

    by_code: dict[tuple[str, str], EnrichmentEntry] = {(e.system, e.code): e for e in run.entries}
    per_pair: dict[str, dict[str, Any]] = {}
    for key, expected in sorted(expectations.items()):
        system, code = split(key)
        target = expected.get("target")
        pair = f"{system}->{target[0]}" if target else f"{system}-(validation)"
        stats = per_pair.setdefault(
            pair,
            {
                "expected": 0,
                "expected_auto": 0,
                "auto": 0,
                "correct": 0,
                "agree": 0,
                "outcomes": Counter(),
            },
        )
        stats["expected"] += 1
        stats["expected_auto"] += expected.get("outcome") == AUTOMATIC_OUTCOME
        entry = by_code.get((system, code))
        if entry is None:
            stats["outcomes"]["missing"] += 1
            continue
        stats["outcomes"][entry.outcome] += 1
        stats["agree"] += entry.outcome == expected.get("outcome")
        if entry.outcome == AUTOMATIC_OUTCOME:
            stats["auto"] += 1
            delivered = {(str(t.get("source")), str(t.get("code"))) for t in entry.targets}
            stats["correct"] += target is not None and tuple(target) in delivered

    def _ratio(numerator: int, denominator: int) -> float | None:
        return round(numerator / denominator, 4) if denominator else None

    return {
        pair: {
            "expected": s["expected"],
            "auto_enriched": s["auto"],
            "correct": s["correct"],
            "precision": _ratio(s["correct"], s["auto"]),
            "coverage": _ratio(s["correct"], s["expected_auto"]),
            "outcome_agreement": _ratio(s["agree"], s["expected"]),
            "outcomes": dict(sorted(s["outcomes"].items())),
        }
        for pair, s in sorted(per_pair.items())
    }
