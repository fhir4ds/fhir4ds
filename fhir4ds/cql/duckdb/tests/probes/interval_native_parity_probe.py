"""Python-vs-native interval relationship probe (AMUX-287).

Runs ten no-precision interval relationship UDFs over a small grid of
Date, DateTime and Time bounds with every open/closed combination, on a
Python-only connection and on a C++-only connection, and reports how often the
two engines disagree - split by what the operands are:

* ``same-type``: all four bounds are dates, all DateTimes, or all Times.  The
  engines must agree here; any disagreement fails the probe.
* ``date-vs-datetime``: a Date bound beside a DateTime one.  A deliberate
  non-goal (Joel, 2026-12-18): the spec does not say whether ``ToDateTime``
  raises a Date's precision and no official fixture states the case, so these
  are reported and never fail the probe.

Run from a checkout root::

    PYTHONPATH=. python3 -m fhir4ds.cql.duckdb.tests.probes.interval_native_parity_probe

Exit status 1 when a same-type cell disagrees.  The grid is the one the card
opened with (probe2.py of the agents-split triage), so its total is comparable:
4,608 cells over eight functions, 874 disagreements on dev ddaa512a879
(this probe adds the two ``overlaps before/after`` functions on top).
"""

from __future__ import annotations

import itertools
import json
import sys
from collections import Counter

from fhir4ds.cql.duckdb.tests.integration.test_interval_part2_parity import _python_only_connection
from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection
from fhir4ds.cql.duckdb.udf.interval import _parse_interval

#: Bound pairs of the original probe: day, unit and millisecond dates, a
#: month-precision pair, and one interval with a Date and a DateTime bound.
BOUND_PAIRS = [
    ("2024-01-01", "2024-01-10"),
    ("2024-01-01", "2024-01-01"),
    ("2024-01-01T00:00:00.000", "2024-01-10T00:00:00.000"),
    ("2024-01-01T00:00:00", "2024-01-10"),
    ("2024-01", "2024-01-05"),
    ("2024-01-01", "2024-01-10T00:00:00.500"),
]

FUNCTIONS = [
    "intervalOverlaps",
    "intervalOverlapsBefore",
    "intervalOverlapsAfter",
    "intervalMeets",
    "intervalMeetsBefore",
    "intervalMeetsAfter",
    "intervalOnOrBefore",
    "intervalOnOrAfter",
    "intervalIncludedIn",
    "intervalIncludes",
]


def _interval(low, high, low_closed, high_closed) -> str:
    return json.dumps(
        {"low": low, "high": high, "lowClosed": low_closed, "highClosed": high_closed}
    )


def _is_valid_interval(text: str) -> bool:
    try:
        return bool(_parse_interval(text))
    except Exception:  # noqa: BLE001 - the probe mirrors what the engine rejects
        return False


def _operand_class(*bounds: str) -> str:
    kinds = {"time" if b.startswith("T") else "datetime" if "T" in b else "date" for b in bounds}
    return "same-type" if len(kinds) == 1 else "date-vs-datetime"


def _answer(connection, function: str, left: str, right: str):
    try:
        return repr(connection.execute(f"select {function}(?, ?)", [left, right]).fetchone()[0])
    except Exception as exc:  # noqa: BLE001 - an error is an answer to compare
        return f"ERR:{type(exc).__name__}"


def run() -> Counter:
    with no_python_connection() as cpp:
        python = _python_only_connection()
        disagreements: Counter = Counter()
        cells: Counter = Counter()
        for (low1, high1), (low2, high2) in itertools.product(BOUND_PAIRS, BOUND_PAIRS):
            operand_class = _operand_class(low1, high1, low2, high2)
            for lc1, hc1, lc2, hc2 in itertools.product([True, False], repeat=4):
                left = _interval(low1, high1, lc1, hc1)
                right = _interval(low2, high2, lc2, hc2)
                if not (_is_valid_interval(left) and _is_valid_interval(right)):
                    continue
                for function in FUNCTIONS:
                    cells[operand_class] += 1
                    if _answer(python, function, left, right) != _answer(
                        cpp, function, left, right
                    ):
                        disagreements[(operand_class, function)] += 1
        print(f"cells {sum(cells.values())} | disagreements {sum(disagreements.values())}")
        for operand_class in ("same-type", "date-vs-datetime"):
            total = sum(count for (cls, _), count in disagreements.items() if cls == operand_class)
            print(f"  {operand_class:16s} {total} of {cells[operand_class]}")
            for (cls, function), count in sorted(disagreements.items()):
                if cls == operand_class:
                    print(f"      {count:4d} {function}")
        return disagreements


if __name__ == "__main__":
    found = run()
    same_type = sum(count for (cls, _), count in found.items() if cls == "same-type")
    sys.exit(1 if same_type else 0)
