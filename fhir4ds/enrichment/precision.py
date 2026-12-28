"""Precision and coverage of a run against expectations (AMUX-315, design §5.8).

Numbers, not gates: reported per vocabulary pair so a weak pair is visible on its own.

The estimands, per vocabulary pair (``system -> target``) and at two granularities:

- ``unique``: one unit per distinct ``(system, code, version)``. The unit is scored by
  its best occurrence (``tp``, then ``fp``, then ``unreviewed``, then ``fn``).
- ``occurrences``: one unit per collected coding (every entry of the run).

Each is scored against the gold set keyed by ``"<system>|<code>"``, with an optional
``"version"`` (absent means: no declared version), an ``"outcome"`` and, for an expected
automatic answer, ``"targets"``: the complete list of ``[source, code]`` pairs
(``"target"`` names a single pair).

- ``tp``: automatic, expected automatic, and the target *set* equals the expected set;
- ``fp``: automatic for a code in the gold set, but not a ``tp`` (not expected
  automatic, wrong target, or extra unsupported targets);
- ``fn``: expected automatic, anything else delivered (including nothing);
- ``unreviewed``: automatic for a code absent from the gold set: reported, never correct;
- ``precision`` = ``tp / (tp + fp)``, ``coverage`` = ``tp / (tp + fn)``, each ``null``
  when its denominator is zero;
- ``outcome_agreement``: share of the expectations whose outcome class was returned,
  counted over distinct gold keys (a key agrees when any occurrence of it returned the
  expected class; versioned identities are distinct keys). ``outcome_agreement_occurrences``
  is the same judgement at occurrence granularity, separately labelled. When a run matches
  no gold entry at all, ``outcome_agreement`` is ``0.0`` (nothing agreed over the expected
  set) while ``outcome_agreement_occurrences`` is ``null`` (no occurrence was matched to
  gold, the zero-denominator convention shared with precision and coverage).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from .contract import AUTOMATIC_OUTCOME, OUTCOMES
from .records import EnrichmentEntry, EnrichmentRun

_Target = tuple[str, str]
_Identity = tuple[str, str, str | None]
_Best = tuple[str, frozenset[_Target], str]  # expected outcome, expected targets, pair label
_VERDICTS = ("tp", "fp", "fn", "unreviewed")
_UNIQUE_PRECEDENCE = ("tp", "fp", "unreviewed", "fn")


def _split(key: str) -> tuple[str, str]:
    system, sep, code = key.partition("|")
    if not sep or not system or not code:
        raise ValueError(f"expectation key {key!r} must be '<system>|<code>'")
    return system, code


def _expected_targets(expected: Mapping[str, Any], key: str) -> frozenset[_Target]:
    if "targets" in expected and "target" in expected:
        raise ValueError(f"expectation {key!r}: give 'targets' or 'target', not both")
    if "targets" not in expected and "target" not in expected:
        return frozenset()  # nothing automatic is expected
    raw = expected.get("targets", expected.get("target"))
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError(f"expectation {key!r}: 'targets' must be a non-empty list")
    pairs = [raw] if isinstance(raw[0], str) else raw
    targets: set[_Target] = set()
    for pair in pairs:
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or not all(isinstance(value, str) and value for value in pair)
        ):
            raise ValueError(f"expectation {key!r}: each target must be a [source, code] pair")
        targets.add((pair[0], pair[1]))
    return frozenset(targets)


def _target_set(entry: EnrichmentEntry) -> frozenset[_Target]:
    return frozenset((str(t.get("source")), str(t.get("code"))) for t in entry.targets)


def _pair_label(system: str, targets: frozenset[_Target]) -> str:
    if targets:
        return f"{system}->{min(source for source, _ in targets)}"
    return f"{system}-(validation)"


def _verdict(entry: EnrichmentEntry, gold: _Best | None) -> str | None:
    """``tp`` / ``fp`` / ``fn`` / ``unreviewed``, or ``None`` when nothing is at stake."""
    if entry.outcome == AUTOMATIC_OUTCOME:
        if gold is None:
            return "unreviewed"
        return "tp" if gold[0] == AUTOMATIC_OUTCOME and _target_set(entry) == gold[1] else "fp"
    return "fn" if gold is not None and gold[0] == AUTOMATIC_OUTCOME else None


class _Scores:
    def __init__(self) -> None:
        self.expected = 0
        self.expected_auto = 0
        self.agree = 0  # occurrences whose outcome matched their gold expectation
        self.gold_occurrences = 0  # occurrences whose (system, code, version) is a gold key
        self.agree_identities: set[_Identity] = set()  # gold keys whose outcome was returned
        self.outcomes: Counter[str] = Counter()
        self.unique: Counter[str] = Counter()
        self.occurrences: Counter[str] = Counter()

    def _counts(self, counter: Counter[str]) -> dict[str, Any]:
        tp, fp, fn, unreviewed = (counter[name] for name in _VERDICTS)
        return {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "unreviewed": unreviewed,
            "precision": _ratio(tp, tp + fp),
            "coverage": _ratio(tp, tp + fn),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "expected": self.expected,
            "expected_auto": self.expected_auto,
            # Both ratios count their own unit end to end: the distinct one over gold
            # keys, the occurrence one over run entries matched to gold (AMUX-348).
            "outcome_agreement": _ratio(len(self.agree_identities), self.expected),
            "outcome_agreement_occurrences": _ratio(self.agree, self.gold_occurrences),
            "outcomes": dict(sorted(self.outcomes.items())),
            "unique": self._counts(self.unique),
            "occurrences": self._counts(self.occurrences),
        }


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def measure(
    run: EnrichmentRun,
    expectations: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Score ``run`` against the gold set; see the module docstring for the estimands."""
    per_pair: dict[str, _Scores] = {}

    def scores(label: str) -> _Scores:
        return per_pair.setdefault(label, _Scores())

    gold: dict[_Identity, _Best] = {}
    for key, expected in expectations.items():
        if not isinstance(expected, Mapping):
            raise ValueError(f"expectation {key!r} must be an object")
        system, code = _split(key)
        outcome = expected.get("outcome")
        if outcome is not None and outcome not in OUTCOMES:
            raise ValueError(f"expectation {key!r}: unknown outcome {outcome!r}")
        targets = _expected_targets(expected, key)
        label = _pair_label(system, targets)
        gold[(system, code, expected.get("version"))] = (expected.get("outcome"), targets, label)
        counts = scores(label)
        counts.expected += 1
        counts.expected_auto += expected.get("outcome") == AUTOMATIC_OUTCOME

    verdicts_by_identity: dict[_Identity, list[str | None]] = {}
    label_by_identity: dict[_Identity, str] = {}
    for entry in run.entries:
        expected = gold.get(entry.key)
        if expected is not None:
            label = expected[2]
            counts = scores(label)
            counts.outcomes[entry.outcome] += 1
            counts.gold_occurrences += 1
            if entry.outcome == expected[0]:
                counts.agree += 1
                counts.agree_identities.add(entry.key)
        else:
            automatic = entry.outcome == AUTOMATIC_OUTCOME
            label = _pair_label(entry.system, _target_set(entry) if automatic else frozenset())
        verdict = _verdict(entry, expected)
        if verdict is not None:
            scores(label).occurrences[verdict] += 1
        verdicts_by_identity.setdefault(entry.key, []).append(verdict)
        label_by_identity.setdefault(entry.key, label)

    for identity, verdicts in verdicts_by_identity.items():
        unit = next((v for v in _UNIQUE_PRECEDENCE if v in verdicts), None)
        if unit is not None:
            scores(label_by_identity[identity]).unique[unit] += 1
    for identity, expected in gold.items():
        if identity in verdicts_by_identity:
            continue
        counts = scores(expected[2])
        counts.outcomes["missing"] += 1
        if expected[0] == AUTOMATIC_OUTCOME:
            counts.occurrences["fn"] += 1
            counts.unique["fn"] += 1
    return {label: counts.to_dict() for label, counts in sorted(per_pair.items())}
