"""Differential probe: precise containment, Python authority vs native C++.

FHIR4-149. Runs ``intervalContainsPrecise`` / ``intervalIncludesPrecise`` /
``intervalIncludedInPrecise`` over a generated case grid on

* the desktop connection (``register`` -> the Python UDF is the authority for
  these three names because they are in ``_PYTHON_PREFERRED_CPP_CONFLICTS``), and
* the no-Python connection (the bundled C++ extension alone, i.e. the surface
  the browser runs),

and prints every cell where the two disagree, grouped by cause.

    PYTHONPATH=. python3 -m fhir4ds.cql.duckdb.tests.probes.precise_containment_differential
"""

from __future__ import annotations

import json
from collections import defaultdict

from fhir4ds.cql.duckdb.tests.integration.test_interval_part2_parity import (
    _cpp_connection,
)
from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection
from fhir4ds.cql.duckdb.udf.interval import _parse_interval

FUNCS = ("intervalContainsPrecise", "intervalIncludesPrecise", "intervalIncludedInPrecise")
PRECISIONS = ("year", "month", "day", "hour", "minute", "second", "millisecond")


def _iv(low, high, low_closed=True, high_closed=True) -> str:
    return json.dumps({"low": low, "high": high, "lowClosed": low_closed, "highClosed": high_closed})


def _valid_interval(text: str) -> bool:
    """True when the interval is a well-formed CQL interval.

    An INVERTED (low after high) or DEGENERATE (zero width with an open
    bound) interval is invalid CQL; BOTH engines reject it by contract, so it
    is not a parity case. The Python authority's own parser is the judge, so
    the rule cannot drift from the engine.
    """
    try:
        return bool(_parse_interval(text if isinstance(text, str) else json.dumps(text)))
    except Exception:  # noqa: BLE001 - any rejection means "not a probe case"
        return False


def _q(value: float, unit: str = "g") -> dict:
    return {"value": value, "unit": unit}


def _cases() -> list[tuple[str, str, str, str, str]]:
    """(cause, func, arg0, arg1, precision)."""
    out: list[tuple[str, str, str, str, str]] = []

    # -- A: timezone offsets -------------------------------------------------
    a_bounds = [
        ("2024-01-01T00:00:00Z", "2024-01-01T23:59:59Z"),
        ("2024-01-01T00:00:00+00:00", "2024-01-01T23:59:59+00:00"),
        ("2024-01-01T01:00:00+01:00", "2024-01-02T01:00:00+01:00"),
        ("2024-01-01T00:00:00", "2024-01-01T23:59:59"),
        ("2024-01-01", "2024-01-01"),
        ("2024-01-01T00:00:00.000", "2024-01-01T23:59:59.999"),
    ]
    a_points = [
        "2024-01-01T00:00:00Z",
        "2024-01-01T00:00:00+00:00",
        "2024-01-01T00:00:00-00:00",
        "2024-01-01T01:00:00+01:00",
        "2024-01-01T00:30:00Z",
        "2024-01-01T23:59:59Z",
        "2024-01-02T00:00:00Z",
        "2024-01-01T00:00:00",
        "2024-01-01",
        "2024-01-01T00:00:00.000",
        "2024-01-01T00:00:00.500",
        "2023-12-31T23:00:00-01:00",
    ]
    for lo, hi in a_bounds:
        for lc in (True, False):
            for hc in (True, False):
                for pt in a_points:
                    for prec in PRECISIONS:
                        out.append(("A-offsets", "intervalContainsPrecise", _iv(lo, hi, lc, hc), pt, prec))
                for lo2, hi2 in a_bounds[:4]:
                    for prec in PRECISIONS:
                        out.append(("A-offsets", "intervalIncludesPrecise", _iv(lo, hi, lc, hc), _iv(lo2, hi2), prec))
                        out.append(("A-offsets", "intervalIncludedInPrecise", _iv(lo2, hi2), _iv(lo, hi, lc, hc), prec))

    # -- B: Quantity operands ------------------------------------------------
    q_ivs = [_q(1), _q(2), _q(1.5), _q(1500, "mg"), _q(0.5)]
    for lo in q_ivs:
        for hi in q_ivs:
            if lo == hi:
                continue
            for pt in q_ivs + [_q(1, "mg")]:
                out.append(("B-quantity", "intervalContainsPrecise", _iv(lo, hi), pt, "year"))
                out.append(("B-quantity", "intervalIncludedInPrecise", _iv(pt, pt), _iv(lo, hi), "year"))
            for lo2 in q_ivs:
                for prec in ("year",):
                    out.append(("B-quantity", "intervalIncludesPrecise", _iv(lo, hi), _iv(lo2, lo2), prec))
            out.append(("B-quantity", "intervalIncludesPrecise", _iv(lo, hi), _iv(lo, hi), "year"))
    # self inclusion at a bound
    out += [
        ("B-quantity", "intervalIncludesPrecise", _iv(_q(1), _q(5)), _iv(_q(1), _q(1)), "year"),
        ("B-quantity", "intervalIncludesPrecise", _iv(_q(1), _q(5)), _iv(_q(5), _q(5)), "year"),
        ("B-quantity", "intervalIncludesPrecise", _iv(_q(1), _q(5), False, True), _iv(_q(1), _q(1)), "year"),
        ("B-quantity", "intervalContainsPrecise", _iv(_q(1), _q(5)), _q(1), "year"),
        ("B-quantity", "intervalContainsPrecise", _iv(_q(1), _q(5), False, True), _q(1), "year"),
    ]

    # -- C: Decimal vs Integer bounds ---------------------------------------
    c_vals = ["1", "2", "3", "1.0", "2.0", "1.5", "2.5"]
    for lo in c_vals:
        for hi in c_vals:
            for pt in c_vals:
                out.append(("C-numeric", "intervalContainsPrecise", _iv(lo, hi), pt, "year"))
            for lo2 in c_vals:
                for hi2 in c_vals:
                    out.append(("C-numeric", "intervalIncludesPrecise", _iv(lo, hi), _iv(lo2, hi2), "year"))

    # -- D: Time operands ----------------------------------------------------
    t = ["T10:00:00", "T10:00:00.000", "T12:00:00", "T12:00:00.500", "T15:00", "T09:00:00"]
    for lo in t:
        for hi in t:
            for pt in t:
                for prec in PRECISIONS:
                    out.append(("D-time", "intervalContainsPrecise", _iv(lo, hi), pt, prec))
            for lo2 in t[:3]:
                for prec in PRECISIONS:
                    out.append(("D-time", "intervalIncludesPrecise", _iv(lo, hi), _iv(lo2, lo2), prec))

    # -- E: partial-precision dates (control family) -------------------------
    d = ["2024", "2024-01", "2024-01-01", "2024-01-01T00", "2024-01-01T00:00"]
    for lo in d:
        for hi in d:
            for pt in d:
                for prec in PRECISIONS:
                    out.append(("E-partial-date", "intervalContainsPrecise", _iv(lo, hi), pt, prec))
    # -- F: null bounds, SQL NULL arguments and FHIR Period shapes -------------
    # The translator encodes a typed-null bound as the ``__null__`` sentinel; an
    # OPEN null bound is an UNKNOWN boundary (FHIR4-42), a CLOSED one the
    # point-type extremum. This family is where the native ``guard_open_null``
    # path lives, so it must be part of what "zero disagreements" means.
    N = "__null__"
    f_bounds = [
        (N, "2024-06-15"), ("2024-01-15", N), (N, N),
        ("2024-01-15", "2024-06-15"),
    ]
    f_pts = ["2024-01-15", "2024-03-01", "2024-06-15", "2024-09-01"]
    for lo, hi in f_bounds:
        for lc in (True, False):
            for hc in (True, False):
                for pt in f_pts:
                    for prec in PRECISIONS:
                        out.append(("F-null-bounds", "intervalContainsPrecise", _iv(lo, hi, lc, hc), pt, prec))
                for lo2, hi2 in f_bounds:
                    for prec in PRECISIONS:
                        out.append(("F-null-bounds", "intervalIncludesPrecise", _iv(lo, hi, lc, hc), _iv(lo2, hi2), prec))
                        out.append(("F-null-bounds", "intervalIncludedInPrecise", _iv(lo2, hi2), _iv(lo, hi, lc, hc), prec))
    f_numeric = [(N, "10"), ("1", N), (N, N)]
    for lo, hi in f_numeric:
        for lc in (True, False):
            for hc in (True, False):
                for pt in ("1", "5", "10"):
                    out.append(("F-null-bounds", "intervalContainsPrecise", _iv(lo, hi, lc, hc), pt, "year"))
                out.append(("F-null-bounds", "intervalIncludesPrecise", _iv(lo, hi, lc, hc), _iv("3", "7"), "year"))
    # FHIR Period shape (one-sided periods are the CMS645/CMS133 doctrine).
    for period in ({"start": "2024-01-15", "end": "2024-06-15"}, {"start": "2024-01-15"}, {"end": "2024-06-15"}):
        for pt in f_pts:
            for prec in PRECISIONS:
                out.append(("F-period", "intervalContainsPrecise", period, pt, prec))
        out.append(("F-period", "intervalIncludesPrecise", period, _iv("2024-02-01", "2024-03-01"), "day"))
    # -- G: OPEN containers against inner bounds AT the excluded point -------------
    # Both engines must compare the inner interval's open bounds through their
    # EFFECTIVE bounds as well (FHIR4-147), so an open interval includes itself
    # and `(1, 5]` includes `[2, 4]` but not `[1, 4]`. Families A-E only ever put
    # CLOSED inner intervals against an open container, which hid this.
    g_pairs = [
        ("1", "5"), ("1", "4"), ("2", "4"), ("2", "5"), ("0", "6"), ("1", "6"), ("2", "6"),
        ("1.0", "5.0"), ("1.5", "5.0"), ("2.0", "5.0"),
        ("2024-01-01", "2024-01-05"), ("2024-01-02", "2024-01-05"), ("2024-01-01", "2024-01-04"),
        ("2024-01-01T08:00:00.000", "2024-01-01T08:00:02.000"),
        ("2024-01-01T08:00:00.001", "2024-01-01T08:00:02.000"),
        ("T10:00:00", "T12:00:00"), ("T10:00:01", "T12:00:00"), ("T10:00:00", "T11:59:59"),
    ]
    def _kind(lo: str) -> str:
        """Operands of one point type only: an Integer interval against a Date
        interval is ill-typed CQL, not a parity case."""
        if lo.startswith("T"):
            return "time"
        if "T" in lo:
            return "datetime"
        if "-" in lo:
            return "date"
        return "number"

    for lo, hi in g_pairs:
        for lc, hc in ((False, True), (True, False), (False, False)):
            outer = _iv(lo, hi, lc, hc)
            for lo2, hi2 in [pair for pair in g_pairs if _kind(pair[0]) == _kind(lo)]:
                for prec in PRECISIONS:
                    out.append(("G-open-both-sides", "intervalIncludesPrecise", outer, _iv(lo2, hi2), prec))
                    out.append(("G-open-both-sides", "intervalIncludesPrecise", outer, _iv(lo2, hi2, lc, hc), prec))
            for pt in (lo, hi):
                for prec in PRECISIONS:
                    out.append(("G-open-both-sides", "intervalContainsPrecise", outer, pt, prec))

    kept = []
    for cause, func, a, b, prec in out:
        operands = (a, b) if func != "intervalContainsPrecise" else (a, b if isinstance(b, str) and b.startswith("{") and '"low"' in b else None)
        if all(_valid_interval(x) for x in operands if x is not None):
            kept.append((cause, func, a, b, prec))
    print(f"grid: {len(out)} generated, {len(kept)} valid intervals")
    return kept


def _run(con, func: str, a: str, b: str, prec: str):
    row = con.execute(f"SELECT {func}(?, ?, ?)", [a, b, prec]).fetchone()
    return row[0]


def main() -> int:
    cases = _cases()
    diffs: dict[str, list[tuple]] = defaultdict(list)
    errors: dict[str, list[tuple]] = defaultdict(list)
    with _cpp_connection() as py, no_python_connection() as cpp:
        seen: dict[tuple, tuple] = {}
        for cause, func, a, b, prec in cases:
            a = a if isinstance(a, str) else json.dumps(a)
            b = b if isinstance(b, str) else json.dumps(b)
            key = (func, a, b, prec)
            if key in seen:
                continue
            try:
                pv = _run(py, func, a, b, prec)
            except Exception as exc:  # noqa: BLE001 - the probe reports the exception class
                pv = f"EXC:{type(exc).__name__}: {exc}"[:160]
                errors[cause].append((func, a, b, prec, "python"))
            try:
                cv = _run(cpp, func, a, b, prec)
            except Exception as exc:  # noqa: BLE001
                cv = f"EXC:{type(exc).__name__}: {exc}"[:160]
                errors[cause].append((func, a, b, prec, "cpp"))
            seen[key] = (pv, cv, cause)
    for (func, a, b, prec), (pv, cv, cause) in seen.items():
        if pv != cv:
            diffs[cause].append((func, a, b, prec, pv, cv))
    total = sum(len(v) for v in diffs.values())
    print(f"cells: {len(seen)}  disagreements: {total}")
    # Shape summary: one line per (cause, func, precision, py-answer, cpp-answer).
    shapes: dict[tuple, list] = {}
    for cause, items in diffs.items():
        for func, a, b, prec, pv, cv in items:
            shapes.setdefault((cause, func, prec, repr(pv), repr(cv)), []).append((a, b))
    print("\n== shapes (count | cause | func | prec | py | cpp)")
    for key in sorted(shapes, key=lambda k: (k[0], k[1], PRECISIONS.index(k[2]))):
        a, b = shapes[key][0]
        print(f"{len(shapes[key]):5d} | {key[0]} | {key[1]} | {key[2]} | {key[3]} | {key[4]}\n        e.g. a={a} b={b}")
    for cause in sorted(diffs):
        print(f"\n== {cause}: {len(diffs[cause])}")
        for func, a, b, prec, pv, cv in diffs[cause][:25]:
            print(f"  {func} prec={prec}\n     a={a}\n     b={b}\n     py={pv!r} cpp={cv!r}")
        if len(diffs[cause]) > 25:
            print(f"  … {len(diffs[cause]) - 25} more")
    if errors:
        print("\n== exceptions")
        for cause, items in errors.items():
            for item in items[:5]:
                print("  ", cause, item)
    return 1 if total else 0


if __name__ == "__main__":
    raise SystemExit(main())
