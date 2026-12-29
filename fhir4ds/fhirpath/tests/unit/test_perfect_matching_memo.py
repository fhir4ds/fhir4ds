"""Multi-item `~` evaluates every left/right pair at most once (CR2-C-001).

Kuhn's augmenting paths revisit the same pair; the pair verdicts are computed
once into an n x n matrix and the search reads the matrix.
"""

from __future__ import annotations

import pytest

from fhir4ds.fhirpath.engine.invocations.equality import _perfect_matching


# An 8 x 8 relation on which Kuhn's augmenting paths revisit pairs: with a
# bare predicate the pair verdicts are computed 135 times for 64 pairs.
_DISPLACING = [
    "00010111",
    "00010011",
    "00000100",
    "10010011",
    "00010000",
    "11000011",
    "11011011",
    "11111011",
]
_N = len(_DISPLACING)


def _displacing(left: int, right: int) -> bool:
    return _DISPLACING[left][right] == "1"


def test_each_pair_is_evaluated_at_most_once() -> None:
    calls: set[tuple[int, int]] = set()

    def counted(left: int, right: int) -> bool:
        assert (left, right) not in calls, f"pair ({left}, {right}) evaluated twice"
        calls.add((left, right))
        return _displacing(left, right)

    items = list(range(_N))
    assert _perfect_matching(items, items, counted) is True


def test_matching_is_correct_on_displacing_relations() -> None:
    items = list(range(_N))
    assert _perfect_matching(items, items, _displacing) is True
    # A right item nobody pairs with: no perfect matching.
    assert _perfect_matching(items, items, lambda l, r: _displacing(l, r) and r != 3) is False
    # Not order dependent (§6.1.2): the greedy first match would miss this.
    assert _perfect_matching([1.0, 1.04], [1.04, 1.0], lambda a, b: abs(a - b) < 0.05) is True
