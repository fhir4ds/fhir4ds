"""
CQL Interval UDFs

Implements CQL interval operations:
- intervalContains(interval, value)
- intervalOverlaps(interval1, interval2)
- intervalBefore(interval1, interval2)
- intervalAfter(interval1, interval2)
- intervalMeets(interval1, interval2)
- intervalStarts(interval, point)
- intervalEnds(interval, point)
- intervalWidth(interval)
- intervalStart(interval)
- intervalEnd(interval)

Interval format: JSON string {"low": "2024-01-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}
"""

from __future__ import annotations

import re
import math
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import orjson
from orjson import JSONDecodeError

if TYPE_CHECKING:
    import duckdb


import logging

_logger = logging.getLogger(__name__)
_DECIMAL_STEP = Decimal("0.00000001")

# `expand` materializes at most this many points (C++ `MAX_EXPAND_POINTS`).
EXPAND_MAX_POINTS = 10000


class ExpandLimitError(RuntimeError):
    """`expand` was asked for more points than the engine materializes (QA-D07-002).

    The cap is a REFUSAL, never a truncation (the row-bound rule of ADR 0009: a
    bounded result names the cap and the remedy). It is a ``RuntimeError`` on
    purpose: the expand callers list-catch ``ValueError`` for malformed input,
    and a refusal must not be swallowed as "no points". Both engines raise;
    C++ throws ``InvalidInputException`` with the same sentence.
    """


def _expand_what(low: object, high: object, step_value: object, step_unit: object) -> str:
    """The refused request in the author's words: `expand Interval[a, b] per v 'u'`."""
    per = "" if step_value is None else f" per {step_value}" + (f" '{step_unit}'" if step_unit else "")
    return f"expand Interval[{low}, {high}]{per}"


def _expand_limit_message(what: str) -> str:
    return (
        f"{what} would produce more than {EXPAND_MAX_POINTS} points; the result is refused, "
        f"not truncated (the expand cap is {EXPAND_MAX_POINTS} points). "
        "Narrow the interval or use a larger per."
    )


def _decimal_step(value: float, direction: int) -> float:
    return float(Decimal(str(value)) + (_DECIMAL_STEP * direction))


def _format_decimal(value: float) -> str:
    if abs(value) < 5e-13:
        value = 0.0
    text = f"{value:.8f}".rstrip("0")
    if text.endswith("."):
        text += "0"
    return text


def _quantity_bound(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or "value" not in value:
        return None
    try:
        numeric = float(value["value"])
    except (TypeError, ValueError):
        return None
    try:
        quantity_json = orjson.dumps(value).decode("utf-8")
    except (TypeError, ValueError):
        return None
    return {
        "__cql_quantity_json__": quantity_json,
        "__cql_quantity_value__": numeric,
    }


def _is_quantity_bound(value: Any) -> bool:
    return isinstance(value, dict) and "__cql_quantity_json__" in value


def _quantity_json(value: Any) -> str | None:
    if _is_quantity_bound(value):
        return value["__cql_quantity_json__"]
    if isinstance(value, dict) and "value" in value:
        bound = _quantity_bound(value)
        return bound["__cql_quantity_json__"] if bound else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") and '"value"' in stripped:
            try:
                parsed = orjson.loads(stripped)
            except (JSONDecodeError, TypeError, ValueError):
                return None
            bound = _quantity_bound(parsed) if isinstance(parsed, dict) else None
            return bound["__cql_quantity_json__"] if bound else None
    return None


def _quantity_numeric(value: Any) -> float | None:
    if _is_quantity_bound(value):
        return float(value["__cql_quantity_value__"])
    quantity_json = _quantity_json(value)
    if quantity_json is None:
        return None
    try:
        parsed = orjson.loads(quantity_json)
        return float(parsed["value"])
    except (JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def _quantity_bound_with_numeric(value: Any, numeric: float) -> Any:
    quantity_json = _quantity_json(value)
    if quantity_json is None:
        return numeric
    try:
        parsed = orjson.loads(quantity_json)
    except (JSONDecodeError, TypeError, ValueError):
        return numeric
    if not isinstance(parsed, dict):
        return numeric
    parsed["value"] = numeric
    return _quantity_bound(parsed) or numeric


def _format_bound_output(value: Any) -> Any:
    if _is_quantity_bound(value):
        return value["__cql_quantity_json__"]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _successor(value: Any) -> Any:
    """CQL successor: smallest value greater than the given value.

    Step sizes per CQL §22.26:
    - Integer/Long: +1
    - Decimal (Python float): +10^-8 (CQL minimum Decimal step)
    - Date: +1 day
    - DateTime: +1 ms
    """
    if isinstance(value, int):
        # §6.18 Successor: the successor of the maximum Long value
        # is null (mirrors the native successor_bound int64 guard).
        if value >= 9223372036854775807:
            return None
        return value + 1
    if isinstance(value, float):
        # CQL Decimal minimum step is 10^-8
        return _decimal_step(value, 1)
    if _is_quantity_bound(value):
        numeric = _quantity_numeric(value)
        # QA-D03-002 (v0.0.30): step Quantity bounds with exact Decimal
        # arithmetic (`_decimal_step`), not float `numeric + 1e-8`, so
        # `(1.0 'mg', 1.00000002 'mg')` collapses to `[1.00000001, 1.00000001]`.
        return _quantity_bound_with_numeric(value, _decimal_step(numeric, 1)) if numeric is not None else None
    if isinstance(value, datetime):
        return value + timedelta(milliseconds=1)
    if isinstance(value, date) and not isinstance(value, datetime):
        return value + timedelta(days=1)
    return None


def _predecessor(value: Any) -> Any:
    """CQL predecessor: largest value less than the given value.

    Step sizes per CQL §22.25:
    - Integer/Long: -1
    - Decimal (Python float): -10^-8 (CQL minimum Decimal step)
    - Date: -1 day
    - DateTime: -1 ms
    """
    if isinstance(value, int):
        # §6.14 Predecessor: the predecessor of the minimum Long value
        # is null (mirrors the native predecessor_bound int64 guard).
        if value <= -9223372036854775808:
            return None
        return value - 1
    if isinstance(value, float):
        # CQL Decimal minimum step is 10^-8
        return _decimal_step(value, -1)
    if _is_quantity_bound(value):
        numeric = _quantity_numeric(value)
        return _quantity_bound_with_numeric(value, _decimal_step(numeric, -1)) if numeric is not None else None
    if isinstance(value, datetime):
        return value - timedelta(milliseconds=1)
    if isinstance(value, date) and not isinstance(value, datetime):
        return value - timedelta(days=1)
    return None


def _effective_end(iv: dict) -> Any:
    """Get the last value contained in the interval (handles open/closed)."""
    if iv["high"] is None:
        return None
    if iv.get("high_closed", True):
        return iv["high"]
    return _predecessor_for_bound(iv["high"], iv.get("high_raw"))


def _effective_start(iv: dict) -> Any:
    """Get the first value contained in the interval (handles open/closed)."""
    if iv["low"] is None:
        return None
    if iv.get("low_closed", True):
        return iv["low"]
    return _successor_for_bound(iv["low"], iv.get("low_raw"))


def _peer_point_type_sample(peer_iv: dict | None) -> tuple[Any, Any] | None:
    """Return (value, raw) of a peer interval bound usable for type inference.

    FHIR4-38: Start/End signatures are Interval<T> — BOTH operands of a
    relationship predicate share one point type — so an operand whose own
    opposite bound is also null can still infer T from the peer interval.
    """
    if not peer_iv:
        return None
    for key, raw_key in (("low", "low_raw"), ("high", "high_raw")):
        value = peer_iv.get(key)
        if value is not None:
            return value, peer_iv.get(raw_key)
    return None


def _sentinel_effective_start(iv: dict, peer_iv: dict | None = None) -> Any:
    """Effective Start with CQL §9.14 null-bound sentinel semantics.

    A closed null low boundary resolves to the minimum value of the point
    type (inferred from the high peer bound) instead of unknown, so
    Meets / On Or After / On Or Before / Overlaps produce determined
    results per the reference engine (Interval.start getter).

    FHIR4-38: when the operand's own high bound is ALSO null, the point type
    comes from `peer_iv` (the other operand of the same Interval<T> signature)
    — the closed null bound is still the point-type minimum, never unknown.
    """
    v = _effective_start(iv)
    if v is not None:
        return v
    if not iv.get("low_closed", True):
        return None
    sent = None
    if iv.get("high") is not None:
        sent = _cql_minimum_for_peer_bound(iv["high"], iv.get("high_raw"))
    if sent is None:
        sample = _peer_point_type_sample(peer_iv)
        if sample is not None:
            sent = _cql_minimum_for_peer_bound(*sample)
    if sent is None:
        return None
    return _parse_interval_bound(sent)


def _sentinel_effective_end(iv: dict, peer_iv: dict | None = None) -> Any:
    """Effective End with CQL §9.15 null-bound sentinel semantics.

    FHIR4-38: symmetric to `_sentinel_effective_start` — a closed null high
    boundary is the point-type maximum, inferred from the operand's own low
    bound and then from `peer_iv`.
    """
    v = _effective_end(iv)
    if v is not None:
        return v
    if not iv.get("high_closed", True):
        return None
    sent = None
    if iv.get("low") is not None:
        sent = _cql_maximum_for_peer_bound(iv["low"], iv.get("low_raw"))
    if sent is None:
        sample = _peer_point_type_sample(peer_iv)
        if sample is not None:
            sent = _cql_maximum_for_peer_bound(*sample)
    if sent is None:
        return None
    return _parse_interval_bound(sent)


# Pattern matching valid point values: dates, datetimes, numbers
_POINT_VALUE_RE = re.compile(
    r'^\d{4}(-\d{2}(-\d{2}(T\d{2}:\d{2}(:\d{2})?)?)?)?([+-]\d{2}:\d{2}|Z)?$'
    r'|^-?\d+(\.\d+)?$'
)


def _is_day_precision_datetime_string(value: Any) -> bool:
    """Return True for CQL day-precision DateTime strings like YYYY-MM-DDT."""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    return (
        len(stripped) == 11
        and stripped.endswith("T")
        and stripped[4] == "-"
        and stripped[7] == "-"
        and stripped[:4].isdigit()
        and stripped[5:7].isdigit()
        and stripped[8:10].isdigit()
    )


def _is_time_like_string(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    bare = stripped[1:] if stripped.startswith("T") else stripped
    return (
        len(bare) >= 2
        and bare[:2].isdigit()
        and (
            stripped.startswith("T")
            or (":" in bare and "-" not in bare)
        )
    )


def _temporal_precision_from_raw(raw_value: Any) -> str | None:
    if not isinstance(raw_value, str):
        return None
    stripped = raw_value.strip()
    if not stripped:
        return None
    looks_temporal = _is_time_like_string(stripped) or (
        len(stripped) >= 4
        and stripped[:4].isdigit()
        and (len(stripped) == 4 or stripped[4] in ("-", "T", " "))
    )
    if not looks_temporal:
        return None
    try:
        from .datetime import _infer_precision
        return _infer_precision(stripped)
    except (KeyError, TypeError, ValueError):
        return None


def _add_temporal_precision_step(value: Any, raw_value: Any, direction: int) -> Any | None:
    """Step Date/DateTime/Time values by their authored CQL precision."""
    precision = _temporal_precision_from_raw(raw_value)
    if precision is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool) and _is_time_like_string(raw_value):
        steps = {
            "hour": 60 * 60 * 1000,
            "minute": 60 * 1000,
            "second": 1000,
            "millisecond": 1,
        }
        step = steps.get(precision)
        return value + (direction * step) if step is not None else None
    if isinstance(value, (date, datetime)):
        try:
            if precision == "year":
                from dateutil.relativedelta import relativedelta
                return value + relativedelta(years=direction)
            if precision == "month":
                from dateutil.relativedelta import relativedelta
                return value + relativedelta(months=direction)
            if precision == "day":
                return value + timedelta(days=direction)
            if precision == "hour":
                return value + timedelta(hours=direction)
            if precision == "minute":
                return value + timedelta(minutes=direction)
            if precision == "second":
                return value + timedelta(seconds=direction)
            if precision == "millisecond":
                return value + timedelta(milliseconds=direction)
        except (OverflowError, ValueError):
            return None
    return None


def _format_day_precision_datetime(value: date | datetime) -> str:
    return f"{value.year:04d}-{value.month:02d}-{value.day:02d}T"


def _format_adjusted_bound_for_raw(value: Any, raw_value: Any = None) -> Any:
    if _is_quantity_bound(value):
        return value["__cql_quantity_json__"]
    # AMUX-168: a Time bound is stored as integer milliseconds; when the
    # authored bound was a Time spelling, render it back as a Time value at
    # the authored precision instead of leaking the millisecond count.
    if isinstance(value, int) and not isinstance(value, bool) and _is_time_like_string(raw_value):
        return _format_time_bound_for_raw(value, raw_value)
    if isinstance(value, datetime):
        if _is_day_precision_datetime_string(raw_value):
            return _format_day_precision_datetime(value)
        authored = _authored_datetime_format(raw_value)
        if authored is not None:
            if authored.endswith(".%f"):
                return value.strftime("%Y-%m-%dT%H:%M:%S") + ".%03d" % (value.microsecond // 1000)
            if authored.endswith("Z"):
                return value.strftime(authored[:-1]) + "+00:00"
            return value.strftime(authored)
        return value.isoformat()
    if isinstance(value, date):
        return _format_date_bound_at_authored_precision(value, raw_value)
    return value


_AUTHORED_DATETIME_RE = re.compile(
    r"^(\d{4})(-\d{2})?(-\d{2})?(T\d{2})?(:\d{2})?(:\d{2})?(\.\d+)?([+-]\d{2}:\d{2}|Z)?$"
)


def _authored_datetime_format(raw_value: Any) -> str | None:
    """A strftime format with exactly the components the authored bound has
    (AMUX-287), or None for a full millisecond-precision spelling.

    The successor of ``@2024-01-01T00`` is ``@2024-01-01T01``, an
    hour-precision value; rendering ``2024-01-01T01:00:00`` would make
    later comparisons certain where the spec makes them null.
    """
    if not isinstance(raw_value, str):
        return None
    if _is_day_precision_datetime_string(raw_value):
        return None
    m = _AUTHORED_DATETIME_RE.match(raw_value.strip())
    if not m:
        return None
    offset = m.group(8) or ""
    if m.group(7):
        # Three or more fraction digits are millisecond precision.  Six occur
        # for an OPEN millisecond bound written with an offset: the computed
        # predecessor is rendered with %f.  Refusing that spelling stepped the
        # bound's successor at SECOND precision (AMUX-297).
        if len(m.group(7)) >= 4:
            return "%Y-%m-%dT%H:%M:%S.%f" + offset.replace("%", "%%")
        return None
    fmt = "%Y"
    if m.group(2):
        fmt += "-%m"
    if m.group(3):
        fmt += "-%d"
    if m.group(4):
        fmt += "T%H"
    if m.group(5):
        fmt += ":%M"
    if m.group(6):
        fmt += ":%S"
    if offset:
        # Keep the authored offset spelling; an offset never contains "%".
        fmt += offset.replace("%", "%%")
    return fmt


def _authored_bound_text(interval: str | None, key: str, fallback: Any) -> Any:
    """The bound as the caller wrote it, for rendering Start/End (AMUX-287).

    ``low_raw``/``high_raw`` hold the ADJUSTED bound of an open interval, and
    that copy is normalized before the offset is re-attached, so an authored
    ``Z`` would be lost. Fall back to the stored copy for non-JSON input.
    """
    try:
        raw = orjson.loads(interval or "null")
    except JSONDecodeError:
        return fallback
    if not isinstance(raw, dict):
        return fallback
    value = raw.get(key) or raw.get("start" if key == "low" else "end")
    return value if isinstance(value, str) else fallback


def _format_date_bound_at_authored_precision(value: date, raw_value: Any = None) -> str:
    """Render a Date bound at the precision it was written with (AMUX-287).

    The successor of ``@2024-01`` is ``@2024-02``, a month-precision value;
    writing ``2024-02-01`` instead would make later comparisons certain
    where the spec makes them null.
    """
    if isinstance(raw_value, str) and len(raw_value) in (4, 7) and raw_value[:4].isdigit():
        return value.strftime("%Y") if len(raw_value) == 4 else value.strftime("%Y-%m")
    return value.isoformat()


def _format_time_bound_for_raw(millis: int, raw_value: Any = None) -> str:
    """Render a Time bound (ms since midnight) at the AUTHORED precision.

    CQL §9 Time values carry their authored precision (``@T13``,
    ``@T12:31``, ``@T12:00:01``, ``@T12:00:00.001``).  ``_parse_interval``
    stores Time bounds as integer milliseconds, so stepping an open bound
    must re-render it with the same spelling the native engine produces.
    """
    precision = _temporal_precision_from_raw(raw_value) or "millisecond"
    total = millis % 86400000
    hours, rem = divmod(total, 3600000)
    minutes, rem = divmod(rem, 60000)
    seconds, millis_part = divmod(rem, 1000)
    if precision == "hour":
        return f"T{hours:02d}"
    if precision == "minute":
        return f"T{hours:02d}:{minutes:02d}"
    if precision == "second":
        return f"T{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"T{hours:02d}:{minutes:02d}:{seconds:02d}.{millis_part:03d}"


def _successor_for_bound(value: Any, raw_value: Any = None) -> Any:
    """Return successor using raw precision markers when available."""
    try:
        temporal_step = _add_temporal_precision_step(value, raw_value, 1)
        if temporal_step is not None:
            return temporal_step
        return _successor(value)
    except (OverflowError, ValueError):
        # CQL §6.18 Successor: unrepresentable results (e.g. successor
        # of the maximum DateTime sentinel 9999-12-31T23:59:59.999) are null.
        return None


def _predecessor_for_bound(value: Any, raw_value: Any = None) -> Any:
    """Return predecessor using raw precision markers when available."""
    try:
        temporal_step = _add_temporal_precision_step(value, raw_value, -1)
        if temporal_step is not None:
            return temporal_step
        return _predecessor(value)
    except (OverflowError, ValueError):
        # CQL §6.14 Predecessor: unrepresentable results are null.
        return None


def _parse_interval_bound(value: Any) -> Any:
    """Parse string/date-like interval bounds, preserving non-string scalars.

    Handles numeric strings (integers/decimals) in addition to dates/datetimes.
    Date parsing is tried first so that year-only strings like "2024" are not
    misinterpreted as integers.
    The sentinel ``__null__`` means "unbounded" (typed null bound).
    """
    if value is None:
        return None
    if isinstance(value, str) and value == "__null__":
        return None
    if isinstance(value, dict):
        # Quantity or other structured JSON passed directly by DuckDB
        bound = _quantity_bound(value)
        if bound is not None:
            return bound
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        # Quantity JSON: extract numeric value for comparison
        stripped = value.strip()
        if stripped.startswith('{') and '"value"' in stripped:
            try:
                q = orjson.loads(stripped)
                bound = _quantity_bound(q) if isinstance(q, dict) else None
                if bound is not None:
                    return bound
            except (JSONDecodeError, TypeError, ValueError):
                pass
        # Time-only values: full (HH:MM:SS) or partial (THH, THH:MM)
        # Partial time strings arise from precision truncation (e.g., "hour of @T10:30")
        if ((':' in stripped and '-' not in stripped and not stripped.startswith('{'))
                or (stripped.startswith('T') and len(stripped) >= 3 and stripped[1:3].isdigit())):
            from datetime import time as _time_type
            t_str = stripped.lstrip('T').strip()
            try:
                # Pad partial time strings: 'HH' → 'HH:00:00', 'HH:MM' → 'HH:MM:00'
                if len(t_str) == 2 and t_str.isdigit():
                    t_str = f"{t_str}:00:00"
                elif len(t_str) == 5 and t_str[2] == ':':
                    t_str = f"{t_str}:00"
                t = _time_type.fromisoformat(t_str)
                return t.hour * 3600000 + t.minute * 60000 + t.second * 1000 + t.microsecond // 1000
            except (ValueError, TypeError):
                pass
        # Try date/datetime first so year-only dates like "2024" aren't
        # mistaken for integers.
        parsed = _parse_date_or_datetime(value)
        if parsed is not None:
            return parsed
        # Then try numeric parsing (integers/decimals)
        try:
            if '.' in value and 'T' not in value and '-' not in value[1:]:
                return float(value)
            if stripped.lstrip('-').isdigit():
                return int(stripped)
        except (ValueError, OverflowError):
            pass
    return value


def _parse_point(value: str | None) -> Any:
    """Parse a point value which may be a date, datetime, time, integer, decimal, or quantity."""
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return None
    # Quantity JSON: extract numeric value for comparison
    if stripped.startswith('{') and '"value"' in stripped:
        try:
            q = orjson.loads(stripped)
            bound = _quantity_bound(q) if isinstance(q, dict) else None
            if bound is not None:
                return bound
        except (JSONDecodeError, TypeError, ValueError):
            pass
    # Time-only values: full (HH:MM:SS) or partial (THH, THH:MM)
    if ((':' in stripped and '-' not in stripped and not stripped.startswith('{'))
            or (stripped.startswith('T') and len(stripped) >= 3 and stripped[1:3].isdigit())):
        from datetime import time as _time_type
        t_str = stripped.lstrip('T').strip()
        try:
            # Pad partial time strings
            if len(t_str) == 2 and t_str.isdigit():
                t_str = f"{t_str}:00:00"
            elif len(t_str) == 5 and t_str[2] == ':':
                t_str = f"{t_str}:00"
            # Normalize fractional seconds
            if '.' in t_str:
                base, frac = t_str.split('.', 1)
                frac = frac.ljust(6, '0')[:6]
                t_str = f"{base}.{frac}"
            t = _time_type.fromisoformat(t_str)
            return t.hour * 3600000 + t.minute * 60000 + t.second * 1000 + t.microsecond // 1000
        except (ValueError, TypeError):
            pass
    # Try numeric
    try:
        if '.' in stripped and 'T' not in stripped and '-' not in stripped[1:] and ':' not in stripped:
            return float(stripped)
        if stripped.lstrip('-').isdigit():
            return int(stripped)
    except (ValueError, OverflowError):
        pass
    # Then try date/datetime
    return _parse_date_or_datetime(stripped)


def _parse_interval(value: str) -> dict | None:
    """Parse interval JSON to dict with date objects.

    For discrete types (int, date, datetime), open bounds are normalized
    to equivalent closed bounds (CQL §2.17).  E.g. Interval(3, 10] for
    integers becomes effectively [4, 10] so that all comparison functions
    use a single closed-bound code path.
    """
    if not value:
        return None
    try:
        data = orjson.loads(value)
    except JSONDecodeError:
        # Upstream may return Python repr (single quotes) instead of JSON.
        # Use ast.literal_eval for safe parsing of Python dict literals.
        try:
            import ast
            data = ast.literal_eval(value)
        except (ValueError, SyntaxError) as e:
            _logger.warning("_parse_interval parse failed: %s", e)
            return None
    if not isinstance(data, dict):
        _logger.warning("_parse_interval structure parse failed: expected object, got %s", type(data).__name__)
        return None

    # Warn on common snake_case key mistakes and accept them
    _SNAKE_TO_CAMEL = {"low_closed": "lowClosed", "high_closed": "highClosed"}
    for snake, camel in _SNAKE_TO_CAMEL.items():
        if snake in data and camel not in data:
            _logger.warning(
                "_parse_interval: found '%s' (snake_case); use '%s' (camelCase) instead. "
                "Accepting the value.", snake, camel,
            )
            data[camel] = data[snake]

    # Support both CQL interval format (low/high) and FHIR Period (start/end)
    low_val = data.get("low") if "low" in data else data.get("start")
    high_val = data.get("high") if "high" in data else data.get("end")
    low = _parse_interval_bound(low_val)
    high = _parse_interval_bound(high_val)
    low_closed = data.get("lowClosed", True)
    high_closed = data.get("highClosed", True)

    # Normalize open bounds to closed for discrete (point) types.
    # Integer: successor/predecessor is ±1
    # Date/DateTime/Time: successor/predecessor steps at the authored precision
    # DateTime: successor/predecessor is ±1 millisecond
    low_raw = low_val
    high_raw = high_val
    low_was_open = low is not None and not low_closed
    high_was_open = high is not None and not high_closed
    if low is not None and not low_closed:
        # AMUX-168: a Time bound parses to integer milliseconds, so the plain
        # INTEGER branch below would step it by 1 ms and emit the raw
        # millisecond count as the effective bound (e.g. start of
        # Interval(@T12:00:00.000, ...) returned '43200001').  Step by the
        # AUTHORED precision and keep a Time spelling.
        if _is_time_like_string(low_val):
            stepped = _successor_for_bound(low, low_val)
            if stepped is not None:
                low = stepped
                low_closed = True
                low_raw = _format_time_bound_for_raw(stepped, low_val)
        elif isinstance(low, int):
            low = low + 1
            low_closed = True
            low_raw = str(low)
        elif isinstance(low, float):
            low = _decimal_step(low, 1)
            low_closed = True
            low_raw = _format_decimal(low)
        elif _is_quantity_bound(low):
            adjusted = _successor_for_bound(low, low_val)
            if adjusted is not None:
                low = adjusted
                low_closed = True
                low_raw = _quantity_json(adjusted) or adjusted
        elif isinstance(low, date) and not isinstance(low, datetime):
            # AMUX-287: a Date bound is stepped at its AUTHORED precision
            # (CQL 1.5 §§6.18 Successor: "adding a time-unit quantity for
            # the lowest specified precision of the value"), as DateTime
            # bounds already are.  Stepping a month-precision open bound by a
            # day made Interval(@2024-01, ...] start on @2024-01-02 instead of
            # @2024-02, and re-labelled it as day precision.
            stepped = _successor_for_bound(low, low_val)
            if stepped is not None:
                low = stepped
                low_closed = True
                low_raw = _format_adjusted_bound_for_raw(low, low_val)
        elif isinstance(low, datetime):
            low = _successor_for_bound(low, low_val)
            low_closed = True
            low_raw = _format_adjusted_bound_for_raw(low, low_val)
    if high is not None and not high_closed:
        if _is_time_like_string(high_val):
            stepped = _predecessor_for_bound(high, high_val)
            if stepped is not None:
                high = stepped
                high_closed = True
                high_raw = _format_time_bound_for_raw(stepped, high_val)
        elif isinstance(high, int):
            high = high - 1
            high_closed = True
            high_raw = str(high)
        elif isinstance(high, float):
            high = _decimal_step(high, -1)
            high_closed = True
            high_raw = _format_decimal(high)
        elif _is_quantity_bound(high):
            adjusted = _predecessor_for_bound(high, high_val)
            if adjusted is not None:
                high = adjusted
                high_closed = True
                high_raw = _quantity_json(adjusted) or adjusted
        elif isinstance(high, date) and not isinstance(high, datetime):
            # AMUX-287: see the open-low branch above.
            stepped = _predecessor_for_bound(high, high_val)
            if stepped is not None:
                high = stepped
                high_closed = True
                high_raw = _format_adjusted_bound_for_raw(high, high_val)
        elif isinstance(high, datetime):
            high = _predecessor_for_bound(high, high_val)
            high_closed = True
            high_raw = _format_adjusted_bound_for_raw(high, high_val)

    return {
        "low": low,
        "high": high,
        "low_closed": low_closed,
        "high_closed": high_closed,
        "low_raw": low_raw,
        "high_raw": high_raw,
        "low_was_open": low_was_open,
        "high_was_open": high_was_open,
    }


def _canonicalize_quantity_bound(raw_bound):
    """Canonicalize a structured interval bound to the canonical Quantity
    JSON shape (CQL-17 HISTORIAN QA-004).

    Quantity bounds round-trip with the full {"value","unit","code","system"}
    shape used by ``format_quantity_json`` (native) and the Width/Size UDFs;
    non-Quantity structured bounds pass through unchanged.
    """
    if isinstance(raw_bound, dict) and "value" in raw_bound:
        try:
            value = float(raw_bound["value"])
        except (TypeError, ValueError):
            return raw_bound
        unit = raw_bound.get("code") or raw_bound.get("unit") or "1"
        # Canonical key order (value, unit, code, system) matches the
        # native extension's format_quantity_json output byte-for-byte.
        return {
            "value": value,
            "unit": raw_bound.get("unit") or unit,
            "code": unit,
            "system": raw_bound.get("system") or "http://unitsofmeasure.org",
        }
    return raw_bound


def _raw_closed_bound(interval: str, primary_key: str, fhir_key: str, closed_key: str) -> str | None:
    """Return an explicit closed/default-closed raw interval bound.

    This avoids the full interval parser for common FHIR Period JSON such as
    {"start": "...", "end": "..."} while preserving fallback behavior for
    open bounds, null bounds, malformed JSON, and non-object values.
    """
    try:
        raw = orjson.loads(interval)
    except JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get(closed_key, True) is not True:
        return None
    raw_bound = raw.get(primary_key)
    if raw_bound is None:
        raw_bound = raw.get(fhir_key)
    if raw_bound is None:
        return None
    if raw_bound == "__null__":
        return None
    if isinstance(raw_bound, str):
        return raw_bound
    # CQL-17 SKEPTIC QA-002: structured bounds (Quantity interval points)
    # must serialize as JSON to match the native extension output;
    # str(dict) emits a Python repr that is not valid JSON.
    # CQL-17 HISTORIAN QA-004: Quantity dict bounds canonicalize to the
    # full Quantity JSON shape (value/unit/code/system) to match the
    # native extension and the Width/Size UDF output.
    if isinstance(raw_bound, (dict, list)):
        serialized = orjson.dumps(_canonicalize_quantity_bound(raw_bound)).decode("utf-8")
        return serialized
    return str(raw_bound)


def _authored_closed_temporal_raw(iv: dict, raw_key: str, closed_key: str, open_key: str) -> str | None:
    """Return an authored closed temporal bound for uncertainty-aware comparison.

    Bounds normalized from an authored open boundary are effective endpoints,
    so compare their parsed values instead of reclassifying the computed value
    as an authored partial-precision literal.
    """
    raw_value = iv.get(raw_key)
    if not iv.get(closed_key, True) or iv.get(open_key, False):
        return None
    return raw_value if _is_temporal_string(raw_value) else None


def _parse_date_or_datetime(value: str | date | datetime | None) -> date | datetime | None:
    """Parse date or datetime from ISO string.

    Handles partial-precision ISO 8601 strings (year-only, year-month)
    by padding to full date.  Precision information is lost — callers
    that need precision should use the dedicated cql* UDFs instead.
    """
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        _logger.warning("_parse_date_or_datetime expected str/date/datetime, got %s", type(value).__name__)
        return None
    try:
        # Normalize partial fractional seconds (.4 → .400000) for Python 3.10 compat
        val = value.strip()

        # Handle partial-precision ISO 8601 strings
        # Year-only: '2014' → date(2014, 1, 1)
        if len(val) == 4 and val.isdigit():
            return date(int(val), 1, 1)
        # Year-month: '2014-01' → date(2014, 1, 1)
        if len(val) == 7 and val[4] == '-' and val[:4].isdigit() and val[5:7].isdigit():
            return date(int(val[:4]), int(val[5:7]), 1)
        # Day-precision DateTime: '2014-01-15T' → datetime(2014, 1, 15)
        if _is_day_precision_datetime_string(val):
            parsed_date = date.fromisoformat(val[:10])
            return datetime(parsed_date.year, parsed_date.month, parsed_date.day)

        if '.' in val:
            # Find the fractional part and pad to 6 digits
            dot_idx = val.rindex('.')
            # Find end of fractional digits
            end = dot_idx + 1
            while end < len(val) and val[end].isdigit():
                end += 1
            frac = val[dot_idx+1:end]
            frac = frac.ljust(6, '0')[:6]
            val = val[:dot_idx+1] + frac + val[end:]
        if "T" in val:
            return datetime.fromisoformat(val.replace("Z", "+00:00"))
        # Handle space-separated datetime from DuckDB CAST(TIMESTAMP AS VARCHAR)
        # e.g. "2024-10-01 00:00:00"
        if " " in val and ":" in val:
            return datetime.fromisoformat(val.replace(" ", "T").replace("Z", "+00:00"))
        return date.fromisoformat(val)
    except ValueError as e:
        _logger.debug("_parse_date_or_datetime failed: %s", e)
        return None


def _quantity_unit_for_sentinel(peer: Any, raw_peer: Any) -> str:
    """Extract the UCUM unit of a quantity peer bound for sentinel construction.

    Falls back to the unitless '1' when no unit is recoverable.
    """
    for cand in (peer, raw_peer):
        if cand is None:
            continue
        qj = _quantity_json(cand)
        if qj:
            try:
                unit = orjson.loads(qj).get("unit")
                if isinstance(unit, str) and unit:
                    return unit
            except (JSONDecodeError, TypeError, ValueError):
                pass
    return "1"


#: The CQL Integer and Long maxima (§Types): the result of Size on an integer
#: interval has the point type, so a size above it cannot be represented.
_CQL_INTEGER_MAX = 2147483647
_CQL_LONG_MAX = 9223372036854775807


def _is_long_peer(peer: Any) -> bool:
    """True when an integer peer bound is outside the Integer (int32) range.

    Authored Long-ness (the `L` suffix) is erased at translation, so magnitude
    is the only recoverable Long signal; int32-range Long peers keep Integer
    sentinels (documented boundary, unpinned by fixtures).
    """
    return isinstance(peer, int) and not isinstance(peer, bool) and (
        peer > 2147483647 or peer < -2147483648
    )


def _cql_minimum_for_peer_bound(peer: Any, raw_peer: Any) -> str | None:
    """Return CQL point-type minimum for a closed null low boundary."""
    if _is_time_like_string(raw_peer):
        return "T00:00:00.000"
    if isinstance(peer, bool):
        return None
    if isinstance(peer, int):
        # §9.14 Start: minimum of the point type — Long (peer beyond int32)
        # sentinels at int64 min (reference Constants.MIN_LONG).
        return "-9223372036854775808" if _is_long_peer(peer) else "-2147483648"
    if isinstance(peer, float):
        return "-99999999999999999999.99999999"
    if _is_quantity_bound(peer):
        # Reference Interval.start getter: Quantity(MIN_DECIMAL, unit).
        unit = _quantity_unit_for_sentinel(peer, raw_peer)
        return orjson.dumps(
            {"value": -99999999999999999999.99999999, "unit": unit}
        ).decode("utf-8")
    if isinstance(peer, datetime):
        if isinstance(raw_peer, str) and ("T" in raw_peer or " " in raw_peer):
            return "0001-01-01T00:00:00.000+00:00"
        return "0001-01-01"
    if isinstance(peer, date):
        return "0001-01-01"
    return None


def _cql_maximum_for_peer_bound(peer: Any, raw_peer: Any) -> str | None:
    """Return CQL point-type maximum for a closed null high boundary."""
    if _is_time_like_string(raw_peer):
        return "T23:59:59.999"
    if isinstance(peer, bool):
        return None
    if isinstance(peer, int):
        # §9.15 End: maximum of the point type — Long sentinels at int64 max
        # (reference Constants.MAX_LONG).
        return "9223372036854775807" if _is_long_peer(peer) else "2147483647"
    if isinstance(peer, float):
        return "99999999999999999999.99999999"
    if _is_quantity_bound(peer):
        # Reference Interval.end getter: Quantity(MAX_DECIMAL, unit).
        unit = _quantity_unit_for_sentinel(peer, raw_peer)
        return orjson.dumps(
            {"value": 99999999999999999999.99999999, "unit": unit}
        ).decode("utf-8")
    if isinstance(peer, datetime):
        if isinstance(raw_peer, str) and ("T" in raw_peer or " " in raw_peer):
            return "9999-12-31T23:59:59.999+00:00"
        return "9999-12-31"
    if isinstance(peer, date):
        return "9999-12-31"
    return None


def intervalStart(interval: str | None) -> str | None:
    """Get the start of an interval.

    CQL §Start: a closed null low boundary is the minimum value of the point
    type; an OPEN null low boundary is the uncertainty from that minimum to
    the End of the interval, serialized as a closed interval's JSON.
    For non-interval point values, returns the value itself.
    """
    return _interval_start(interval)


def intervalStartWithPeer(interval: str | None, peer: str | None) -> str | None:
    """Start of `interval`, inferring the point type from `peer` when needed.

    FHIR4-41: CQL 1.5 §19.30 Starts / §19.13 Ends route boundary determination
    through §9.14 Start / §9.15 End, and Interval<T> is satisfied by BOTH
    operands — so an operand whose own bounds are ALL null (a closed
    `Interval[null, null]`) still resolves to the point-type extremum, with the
    type supplied by the peer interval. The precision-qualified lowering needs
    this seam because it cannot express the shared `T` any other way.
    """
    return _interval_start(interval, _parse_interval(peer) if peer else None)


def _interval_start(interval: str | None, peer_iv: dict | None = None) -> str | None:
    """Shared Start implementation (FHIR4-41 adds the optional peer)."""
    if not interval:
        return None
    # Non-JSON values that look like dates/numbers are point values
    stripped = interval.strip()
    if not stripped.startswith('{'):
        return stripped if _POINT_VALUE_RE.match(stripped) else None
    raw_low = _raw_closed_bound(interval, "low", "start", "lowClosed")
    if raw_low is not None:
        return raw_low
    iv = _parse_interval(interval)
    if not iv:
        return None
    if iv["low"] is None:
        try:
            raw = orjson.loads(interval)
            raw_low = raw.get("low") or raw.get("start")
            if raw_low is not None and raw_low != "__null__":
                return str(raw_low)
        except JSONDecodeError:
            pass
        if iv.get("low_closed", True):
            sentinel = None
            if iv["high"] is not None:
                sentinel = _cql_minimum_for_peer_bound(iv["high"], iv.get("high_raw"))
            if sentinel is None:
                # FHIR4-41: point type from the PEER interval (shared Interval<T>).
                sample = _peer_point_type_sample(peer_iv)
                if sample is not None:
                    sentinel = _cql_minimum_for_peer_bound(*sample)
            if sentinel is not None:
                return sentinel
        else:
            return _open_null_start_uncertainty(iv, peer_iv, interval)
        return None

    # Return raw bound values only when the authored boundary was closed.
    # _parse_interval normalizes open discrete bounds to closed effective
    # bounds, so iv["low_closed"] no longer tells us whether the source bound
    # was open.
    try:
        raw = orjson.loads(interval)
        raw_low = raw.get("low") or raw.get("start")
        if raw.get("lowClosed", True) is True and raw_low is not None:
            return str(raw_low) if not isinstance(raw_low, str) else raw_low
    except JSONDecodeError:
        pass
    v = _effective_start(iv)
    if v is None:
        return None
    if isinstance(v, float):
        return _format_decimal(v)
    formatted = _format_adjusted_bound_for_raw(
        v, _authored_bound_text(interval, "low", iv.get("low_raw"))
    )
    return formatted if isinstance(formatted, str) else str(formatted)


def _point_type_minimum_text(iv: dict, peer_iv: dict | None) -> str | None:
    """§Start: minimum of the interval's point type, inferred from the other
    bound of the interval and then from the peer operand (shared Interval<T>)."""
    if iv.get("high") is not None:
        return _cql_minimum_for_peer_bound(iv["high"], iv.get("high_raw"))
    sample = _peer_point_type_sample(peer_iv)
    return None if sample is None else _cql_minimum_for_peer_bound(*sample)


def _point_type_maximum_text(iv: dict, peer_iv: dict | None) -> str | None:
    """§End: maximum of the interval's point type (mirror of the minimum)."""
    if iv.get("low") is not None:
        return _cql_maximum_for_peer_bound(iv["low"], iv.get("low_raw"))
    sample = _peer_point_type_sample(peer_iv)
    return None if sample is None else _cql_maximum_for_peer_bound(*sample)


def _uncertainty_interval_json(low_text: str, high_text: Any) -> str:
    """Serialize a closed uncertainty ``Interval[low, high]`` (§Start/§End).

    Both bounds go through the same serializer ``intervalFromBounds`` uses
    (``_unwrap_bound_for_json``): an Integer, Long or Decimal bound is the
    QUOTED point text, a Quantity bound its object shape.  The text is the
    engine's interval text, so it round-trips as an interval value.
    """
    import json as _json

    return _json.dumps({
        "low": _unwrap_bound_for_json(low_text),
        "high": _unwrap_bound_for_json(high_text),
        "lowClosed": True,
        "highClosed": True,
    })


def _open_null_start_uncertainty(iv: dict, peer_iv: dict | None, interval: str) -> str | None:
    """§Start: "If the low boundary of the interval is open and null, this
    operator returns an uncertainty from the minimum value for the point type
    of the interval to the high boundary of the interval (using End operator
    semantics to determine the high boundary)."  None when either end of the
    uncertainty is itself unknown (open null high, or an unknown point type).
    """
    if iv.get("high") is None and not iv.get("high_closed", True):
        return None
    minimum = _point_type_minimum_text(iv, peer_iv)
    high = _interval_end(interval, peer_iv)
    if minimum is None or high is None:
        return None
    return _uncertainty_interval_json(minimum, high)


def _open_null_end_uncertainty(iv: dict, peer_iv: dict | None, interval: str) -> str | None:
    """§End: an open null high boundary is an uncertainty from the low boundary
    (Start semantics) to the point-type maximum."""
    if iv.get("low") is None and not iv.get("low_closed", True):
        return None
    maximum = _point_type_maximum_text(iv, peer_iv)
    low = _interval_start(interval, peer_iv)
    if maximum is None or low is None:
        return None
    return _uncertainty_interval_json(low, maximum)


def intervalEnd(interval: str | None) -> str | None:
    """Get the end of an interval.

    CQL §End: a closed null high boundary is the maximum value of the point
    type; an OPEN null high boundary is the uncertainty from the Start of the
    interval to that maximum, serialized as a closed interval's JSON.
    For non-interval point values, returns the value itself.
    """
    return _interval_end(interval)


def intervalEndWithPeer(interval: str | None, peer: str | None) -> str | None:
    """End of `interval`, inferring the point type from `peer` when needed.

    FHIR4-41: symmetric to `intervalStartWithPeer` — §9.15 End of a closed null
    high boundary is the point-type maximum, and the type may come from the
    other operand of the operator's shared Interval<T>.
    """
    return _interval_end(interval, _parse_interval(peer) if peer else None)


def _interval_end(interval: str | None, peer_iv: dict | None = None) -> str | None:
    """Shared End implementation (FHIR4-41 adds the optional peer)."""
    if not interval:
        return None
    # Non-JSON values that look like dates/numbers are point values
    stripped = interval.strip()
    if not stripped.startswith('{'):
        return stripped if _POINT_VALUE_RE.match(stripped) else None
    raw_high = _raw_closed_bound(interval, "high", "end", "highClosed")
    if raw_high is not None:
        return raw_high
    iv = _parse_interval(interval)
    if not iv:
        return None
    if iv["high"] is None:
        try:
            raw = orjson.loads(interval)
            raw_high = raw.get("high") or raw.get("end")
            if raw_high is not None and raw_high != "__null__":
                return str(raw_high)
        except JSONDecodeError:
            pass
        if iv.get("high_closed", True):
            sentinel = None
            if iv["low"] is not None:
                sentinel = _cql_maximum_for_peer_bound(iv["low"], iv.get("low_raw"))
            if sentinel is None:
                # FHIR4-41: point type from the PEER interval (shared Interval<T>).
                sample = _peer_point_type_sample(peer_iv)
                if sample is not None:
                    sentinel = _cql_maximum_for_peer_bound(*sample)
            if sentinel is not None:
                return sentinel
        else:
            return _open_null_end_uncertainty(iv, peer_iv, interval)
        return None
    try:
        raw = orjson.loads(interval)
        raw_high = raw.get("high") or raw.get("end")
        if raw.get("highClosed", True) is True and raw_high is not None:
            return str(raw_high) if not isinstance(raw_high, str) else raw_high
    except JSONDecodeError:
        pass
    v = _effective_end(iv)
    if v is None:
        return None
    if isinstance(v, float):
        return _format_decimal(v)
    formatted = _format_adjusted_bound_for_raw(
        v, _authored_bound_text(interval, "high", iv.get("high_raw"))
    )
    return formatted if isinstance(formatted, str) else str(formatted)


def pointFrom(interval: str | None) -> str | None:
    """CQL §19.22: Extract the single point from a unit interval.

    If the interval is a unit interval after applying CQL Start/End effective
    boundary semantics, returns the point value. Otherwise returns null.
    """
    iv = _parse_interval(interval)
    if not iv or iv["low"] is None or iv["high"] is None:
        return None

    low = _effective_start(iv)
    high = _effective_end(iv)
    if low is None or high is None:
        return None

    cmp_low, cmp_high = _normalize_for_compare(low, high)
    if isinstance(cmp_low, float) or isinstance(cmp_high, float):
        if abs(float(cmp_low) - float(cmp_high)) > 5e-13:
            return None
    elif cmp_low != cmp_high:
        return None

    # CQL-17 EXPLORER QA-001: When the raw bound is a Time string (e.g.
    # 'T12:30:00'), the parser converts it to integer ms-since-midnight at
    # `_parse_interval_bound:366`. `_format_adjusted_bound_for_raw` then
    # receives an int and returns it as-is via str(), losing the Time form.
    # Detect this case and return the raw Time string directly to match the
    # C++ extension's `start_string()` / `end_string()` behavior.
    low_raw = iv.get("low_raw")
    if isinstance(low_raw, str) and low_raw:
        rl = low_raw.strip()
        if rl.startswith('T') or rl.startswith('t') or (
            len(rl) >= 5 and rl[2:3] == ':' and rl[:2].isdigit()
        ):
            return low_raw

    formatted = _format_adjusted_bound_for_raw(low, iv.get("low_raw"))
    # CQL-17 HISTORIAN QA-004: Quantity points canonicalize to the full
    # Quantity JSON shape (value/unit/code/system), matching the native
    # extension and the Width/Size UDF output.
    if isinstance(formatted, str) and formatted.startswith("{"):
        try:
            parsed_bound = orjson.loads(formatted)
        except orjson.JSONDecodeError:
            parsed_bound = None
        if isinstance(parsed_bound, dict):
            formatted = orjson.dumps(
                _canonicalize_quantity_bound(parsed_bound)
            ).decode("utf-8")
    if isinstance(formatted, (date, datetime)):
        return formatted.isoformat()
    if isinstance(formatted, float):
        return _format_decimal(formatted)
    return str(formatted)


def intervalWidth(interval: str | None) -> str | None:
    """Get the width of an interval (numeric difference for integer/decimal/quantity).

    CQL §19.25: For date/time intervals, the width operator is not defined.
    Returns a JSON quantity string for quantity intervals, numeric string otherwise.
    """
    iv = _parse_interval(interval)
    if not iv or iv["low"] is None or iv["high"] is None:
        return None

    low = iv["low"]
    high = iv["high"]

    low_q = _quantity_json(low)
    high_q = _quantity_json(high)
    if low_q is not None and high_q is not None:
        try:
            from .quantity import _parse_quantity, _quantity_to_pint
            low_parsed = _parse_quantity(low_q)
            high_parsed = _parse_quantity(high_q)
            low_pint = _quantity_to_pint(low_parsed) if low_parsed else None
            high_pint = _quantity_to_pint(high_parsed) if high_parsed else None
            if low_pint is None or high_pint is None:
                return None
            high_converted = high_pint.to(low_pint.units)
            unit = (low_parsed or {}).get("code") or (low_parsed or {}).get("unit") or "1"
            # CQL-17 SKEPTIC QA-003: include the UCUM system to match
            # interval_size and the native extension's Quantity JSON shape.
            system = (low_parsed or {}).get("system") or "http://unitsofmeasure.org"
            import json as _json
            return _json.dumps({
                "value": float(high_converted.magnitude - low_pint.magnitude),
                "unit": unit,
                "code": unit,
                "system": system,
            })
        except Exception as e:
            _logger.debug("Unexpected error in UDF intervalWidth quantity comparison: %s", e)
            return None

    # CQL §19.25: "For date/time intervals, this operator is not defined."
    if isinstance(low, (datetime, date)) or isinstance(high, (datetime, date)):
        raise ValueError(
            "The Width operator is not defined for date/time intervals. "
            "Use 'duration in' instead (CQL §19.25)."
        )
    # Check the raw JSON bounds for time strings (parsed to ms integers)
    try:
        raw = orjson.loads(interval)
        raw_low = raw.get("low") or raw.get("start")
        if isinstance(raw_low, str):
            rl = raw_low.strip()
            # Time string: T-prefixed or HH:MM:SS pattern
            if rl.startswith('T') or rl.startswith('t') or (
                len(rl) >= 5 and rl[2:3] == ':' and rl[:2].isdigit()
            ):
                raise ValueError(
                    "The Width operator is not defined for time intervals. "
                    "Use 'duration in' instead (CQL §19.25)."
                )
            # Quantity JSON — return quantity width
            if rl.startswith('{') and '"value"' in rl:
                import json as _json
                q = _json.loads(rl)
                unit = q.get("unit") or q.get("code") or "1"
                width_val = float(high) - float(low)
                return _json.dumps({"value": width_val, "unit": unit, "code": unit})
    except ValueError:
        raise
    except Exception as e:
        _logger.debug("Unexpected error in UDF intervalWidth quantity parse: %s", e)

    # Numeric intervals
    if isinstance(low, (int, float)) and isinstance(high, (int, float)):
        result = high - low
        if isinstance(low, float) or isinstance(high, float):
            return _format_decimal(float(result))
        # CQL §Width: the result has the point type (Integer or Long), and
        # the §Arithmetic Operators header makes an unrepresentable result
        # null, exactly as for Size: `Width(Interval[minimum Long, maximum
        # Long])` is 2^64 - 1 and is null (`_is_long_peer` doctrine).
        limit = _CQL_LONG_MAX if (_is_long_peer(low) or _is_long_peer(high)) else _CQL_INTEGER_MAX
        return str(result) if result <= limit else None

    return str(high - low)


def interval_size(interval: str | None) -> str | None:
    """Get the size of an interval (number of discrete values).

    CQL §19.18: Size(I) = Width(I) + point-size, where point-size is the
    smallest meaningful difference for the point type.
    For integer intervals: Size = high - low + 1.
    For decimal intervals: Size = high - low + minimum precision.
    For date/time intervals: same limitation as Width (not defined).
    """
    if interval is None:
        return None
    iv = _parse_interval(interval)
    if not iv or iv["low"] is None or iv["high"] is None:
        return None

    low = iv["low"]
    high = iv["high"]

    if isinstance(low, (datetime, date)) or isinstance(high, (datetime, date)):
        raise ValueError(
            "The Size operator is not defined for date/time intervals. "
            "Use 'duration in' instead (CQL §19.18)."
        )
    # CQL-17 HISTORIAN QA-001: Check the raw JSON bounds for time strings
    # (parsed to ms integers by _parse_interval). Width already has this
    # check at lines 847-860; Size was missing it. Time intervals parse to
    # integer ms so the datetime check above doesn't catch them.
    try:
        raw = orjson.loads(interval)
        raw_low = raw.get("low") or raw.get("start")
        if isinstance(raw_low, str):
            rl = raw_low.strip()
            if rl.startswith('T') or rl.startswith('t') or (
                len(rl) >= 5 and rl[2:3] == ':' and rl[:2].isdigit()
            ):
                raise ValueError(
                    "The Size operator is not defined for time intervals. "
                    "Use 'duration in' instead (CQL §19.18)."
                )
    except ValueError:
        raise
    except Exception as e:
        _logger.debug("Unexpected error in UDF interval_size time-string detection: %s", e)

    low_q = _quantity_json(low)
    high_q = _quantity_json(high)
    if low_q is not None and high_q is not None:
        try:
            from .quantity import _parse_quantity, _quantity_to_pint
            low_parsed = _parse_quantity(low_q)
            high_parsed = _parse_quantity(high_q)
            low_pint = _quantity_to_pint(low_parsed) if low_parsed else None
            high_pint = _quantity_to_pint(high_parsed) if high_parsed else None
            if low_pint is None or high_pint is None:
                return None
            high_converted = high_pint.to(low_pint.units)
            unit = (low_parsed or {}).get("code") or (low_parsed or {}).get("unit") or "1"
            # CQL-17 HISTORIAN QA-002: Include the UCUM system field to match
            # the C++ extension's format_quantity_json output and preserve
            # backend parity for Size on Quantity intervals.
            system = (low_parsed or {}).get("system") or "http://unitsofmeasure.org"
            import json as _json
            return _json.dumps({
                "value": float(high_converted.magnitude - low_pint.magnitude + 1e-8),
                "unit": unit,
                "code": unit,
                "system": system,
            })
        except Exception as e:
            _logger.debug("Unexpected error in UDF interval_size quantity comparison: %s", e)
            return None

    if isinstance(low, int) and isinstance(high, int):
        size = high - low + 1
        # CQL §Size: the result has the point type (Integer or Long), and the
        # §Arithmetic Operators header makes an unrepresentable result null:
        # `Size(Interval[-2147483648, 2147483647])` is null (cql-tests
        # SizeOfIntegerRangeOverflow). Authored Long-ness is erased at
        # translation, so magnitude is the only recoverable Long signal
        # (`_is_long_peer`): an int32-range interval is an Integer interval.
        if _is_long_peer(low) or _is_long_peer(high):
            return str(size) if size <= _CQL_LONG_MAX else None
        return str(size) if size <= _CQL_INTEGER_MAX else None

    if isinstance(low, (int, float)) and isinstance(high, (int, float)):
        return _format_decimal(float(Decimal(str(high)) - Decimal(str(low)) + _DECIMAL_STEP))

    return str(high - low)


def intervalContains(interval: str | None, point: str | None) -> bool | None:
    """Check if interval contains a point or another interval.

    Per CQL spec:
    - ``Interval<T> contains T`` → point containment
    - ``Interval<T> contains Interval<T>`` → equivalent to ``includes``

    The translator emits ``intervalContains(B, A)`` for both ``A during B``
    (interval in interval) and point-in-interval checks.  When *point* is
    actually an interval JSON string, delegate to ``intervalIncludes``.

    CQL §19.3 Contains: "If the first argument is null, the result is
    **false**. If the second argument is null, the result is null."
    """
    # CQL §19.3: null first arg → False (short-circuits before second-arg-null)
    if interval is None:
        return False
    if point is None:
        return None

    # Detect whether the second argument is an interval (JSON object) or a
    # scalar point value. Interval JSON has "low"/"high" keys; quantity JSON
    # has "value"/"unit" keys and should be treated as a point.
    stripped = point.strip() if point else ""
    if stripped.startswith("{"):
        try:
            obj = orjson.loads(stripped)
            if isinstance(obj, dict) and (
                "low" in obj or "high" in obj or "lowClosed" in obj
                or "start" in obj or "end" in obj
            ):
                # Interval JSON (low/high or FHIR Period start/end) → use "includes" semantics
                return intervalIncludes(interval, point)
        except (JSONDecodeError, TypeError):
            pass

    iv = _parse_interval(interval)
    pt = _parse_point(point)

    if not iv or pt is None:
        return None

    # FHIR4-42: an OPEN null bound is an UNKNOWN boundary (§9.14/§9.15 Start
    # return null — they do not return the point-type extremum), so it
    # contributes an UNKNOWN operand to the conjunction instead of being
    # dropped as "unbounded". A CLOSED null bound IS the point-type extremum
    # and keeps satisfying its side. This is what makes the asymmetric
    # one-sided-FHIR-Period doctrine consistent: an unknown START
    # (``collapse_intervals`` renders it as an open null low) cannot be claimed
    # to contain a point, while an ONGOING end (closed null high) genuinely
    # extends past its start.
    low, high = iv["low"], iv["high"]

    # A temporal bound beside a temporal point compares with the point type's
    # own three-valued rule (CQL §In: "comparisons of values are performed with
    # the same semantics as specified for comparison of the point type";
    # Greater Or Equal: a precision one input has and the other does not stops
    # the comparison with null, seconds and milliseconds being one decimal
    # precision).  ``_compare_interval_values`` reads both as full datetimes,
    # which decided ``@2024-01-01T`` against a millisecond boundary where the
    # spec says null (cql-tests cbba01a).  The AUTHORED raw text carries the
    # precision; a bound stepped from an open bracket is the effective
    # Start/End at the authored precision (§Start / §End) and is compared the
    # same way.  A bound or a point written with a timezone offset compares
    # as an INSTANT (``_point_bound_compare``; CQL 1.5 §Greater Or Equal:
    # "When comparing DateTime values with different timezone offsets, the
    # values are normalized to the timezone offset of the evaluation request
    # timestamp, but only when the comparison precision is hours, minutes,
    # seconds, or milliseconds"), exactly as the native
    # ``contains_point_nullable`` does through ``compare_bounds_nullable``.
    point_is_temporal = _is_temporal_string(point)
    low_compare = _interval_bound(iv, "low", "low_raw") if point_is_temporal else low
    high_compare = _interval_bound(iv, "high", "high_raw") if point_is_temporal else high

    # None means unbounded (always satisfies that side), except for an OPEN
    # null bound, which is unknown (see FHIR4-42 above).
    low_ok: bool | None = True
    if low is not None:
        if point_is_temporal:
            cmp = _point_bound_compare(low_compare, point)
        else:
            cmp = _compare_interval_values(low, pt)
        if cmp is None:
            low_ok = None
        else:
            low_ok = cmp <= 0 if iv["low_closed"] else cmp < 0
    elif not iv["low_closed"]:
        low_ok = None
    high_ok: bool | None = True
    if high is not None:
        if point_is_temporal:
            cmp = _point_bound_compare(point, high_compare)
        else:
            cmp = _compare_interval_values(pt, high)
        if cmp is None:
            high_ok = None
        else:
            high_ok = cmp <= 0 if iv["high_closed"] else cmp < 0
    elif not iv["high_closed"]:
        high_ok = None

    return _and3(low_ok, high_ok)


def intervalProperlyContains(interval: str | None, point: str | None) -> bool | None:
    """Check if interval properly contains a point or another interval.

    When the second argument is an interval, delegates to
    ``intervalProperlyIncludes``.

    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    if not point:
        return None

    stripped = point.strip() if point else ""
    if stripped.startswith("{"):
        try:
            obj = orjson.loads(stripped)
            if isinstance(obj, dict) and (
                "low" in obj or "high" in obj or "lowClosed" in obj
                or "start" in obj or "end" in obj
            ):
                return intervalProperlyIncludes(interval, point)
        except (JSONDecodeError, TypeError):
            pass

    iv = _parse_interval(interval)
    pt = _parse_point(point)

    if not iv or pt is None:
        return None

    # AMUX-168: an OPEN null bound is an UNKNOWN boundary (Start/End are
    # null), so containment is uncertain.  intervalProperlyIncludes and the
    # other relationship predicates already apply this guard; the point
    # overload was missing it (native returns NULL, the fallback said true).
    if _open_null_bound_uncertain(iv):
        return None

    low, high = iv["low"], iv["high"]

    # CQL 1.5.3 Appendix B §Properly Includes (Interval<T>, T) is TWO clauses:
    # "returns true if the interval contains the point, and the interval is not
    # a unit interval [point, point]". Containment is therefore the referee -
    # a CLOSED boundary point is properly included, an OPEN one is not - which
    # is exactly intervalContains' brackets, so this delegates instead of
    # re-deriving them.
    #
    # FHIR4-135 SUPERSEDED the AMUX-168 rule here. That rule compared the point
    # STRICTLY against an authored-closed bound (cmp < 0), so a point equal to a
    # closed start or end was "not properly included"; it was pinned to the
    # then-current fixtures TimeProperContainsFalse / TimeProperInFalse.
    # cql-tests PR #159 (MERGED upstream 2026-12-08) renamed them ...Start and
    # flipped the oracle to true. Delegating also keeps
    # AMUX-168's real bug fixed: _parse_interval rewrites an open bound into its
    # closed effective successor, and intervalContains honours that, so
    # Interval(1, 5] properly includes 2 stays TRUE.
    contained = intervalContains(interval, point)
    if not contained:  # False, or None (unknown) - both are not "properly"
        return contained

    # "and the interval is not a unit interval [point, point]": a degenerate
    # interval is exactly the point it contains, so it does not PROPERLY
    # include it.
    if low is not None and high is not None:
        low_raw = _interval_bound(iv, "low", "low_raw")
        high_raw = _interval_bound(iv, "high", "high_raw")
        span = (
            _precision_aware_compare(low_raw, high_raw)
            if _is_temporal_string(low_raw) and _is_temporal_string(high_raw)
            else _compare_interval_values(low, high)
        )
        if span == 0:
            return False
    return True


def _normalize_datetime_str(s: str) -> str:
    """Normalize datetime string format for consistent comparison.

    TIMESTAMP→VARCHAR produces space-separated format ('2026-01-01 00:00:00')
    while FHIR dates use T-separator ('2026-01-01T00:00:00.000Z').
    Normalize both to the same format: T-separator, no trailing Z.
    """
    s = s.replace(' ', 'T')  # space → T separator
    if s.endswith('Z'):
        s = s[:-1]  # strip UTC 'Z' marker
    return s


def _normalize_timestamp_bound(s: str) -> str:
    """Normalize a TIMESTAMP-formatted bound string to ISO 8601.

    DuckDB ``CAST(... AS TIMESTAMP)`` → VARCHAR produces space-separated
    format without trailing ``.000`` milliseconds (e.g.
    ``'2026-01-01 00:00:00'``).  CQL literals use T-separator and preserve
    precision (``'2017-09-01T00:00:00'``).  The space separator is a
    reliable indicator of TIMESTAMP formatting — normalize these to full
    ISO 8601 with ``.000`` milliseconds so precision-aware comparison
    treats them as millisecond-precision (not second).
    """
    if len(s) >= 19 and s[4] == s[7] == '-' and s[10] == ' ' and s[13] == s[16] == ':':
        s = s[:10] + 'T' + s[11:]
        if len(s) == 19 or s[19] != '.':
            s = s[:19] + '.000' + s[19:]
    return s


def _precision_aware_compare(a, b, *, promote_date: bool = True) -> int | None:
    """Precision-aware comparison of two interval bounds.

    Returns -1 (a < b), 0 (a == b), 1 (a > b), or None (uncertain).
    Handles partial-precision ISO 8601 strings per the CQL interval operators.

    When two temporal bounds differ in precision (e.g. ``'2017-09-01'`` vs
    ``'2017-09-01T00'``), the comparison is uncertain: the coarser operand
    does not specify the finer components.

    The SECOND/MILLISECOND pair is the documented exception, for Time and
    DateTime alike.  Every interval operator says: "for the purposes of
    comparison of DateTime or Time values, seconds and milliseconds are
    combined as a single precision using a decimal, with decimal comparison
    semantics, and this combination is performed before any comparisons used
    in the operation" (CQL 1.4; cql-tests PR #184 for Time, a3cb48b for
    DateTime, whose ``DateTimeIncludedInNoMillisecondsTrue`` supersedes the
    pre-1.4 ``DateTimeIncludedInNull``).  A second-precision bound therefore
    reads as ``.000``.

    ``promote_date`` keeps the interval-boundary reading of a full Date
    beside a DateTime with time components (the Date is the start of its
    day).  The point path (``intervalContains``) passes ``False``: there a
    Date keeps its own day precision (CQL 1.5 §ToDateTime: "a DateTime with
    the time components unspecified"), so a Date on the boundary day is
    uncertain, like the day-precision ``@2024-01-01T`` of cql-tests
    ``DateTimeInDayPrecisionAtMillisecondStart``.
    """
    from .datetime import _compare_at_min_precision, _infer_precision
    # If both are strings and they're date/datetime values, use precision-aware comparison
    if isinstance(a, str) and isinstance(b, str):
        a_s = _normalize_datetime_str(a.strip())
        b_s = _normalize_datetime_str(b.strip())
        # Skip non-date strings (e.g., time strings, numeric strings)
        a_looks_date = (a_s and a_s[0].isdigit() and len(a_s) >= 4) or a_s.startswith('T')
        b_looks_date = (b_s and b_s[0].isdigit() and len(b_s) >= 4) or b_s.startswith('T')
        if a_looks_date and b_looks_date:
            try:
                a_prec = _infer_precision(a_s)
                b_prec = _infer_precision(b_s)
                if a_prec != b_prec:
                    cmp, certain = _compare_at_min_precision(
                        a_s,
                        b_s,
                        promote_date_to_datetime=promote_date,
                        combined_seconds_ms=True,
                    )
                    if not certain:
                        return None  # Uncertain due to precision mismatch
                    return cmp
            except (ValueError, KeyError):
                pass
    # Fall back to _normalize_for_compare for same-precision or non-string values
    na, nb = _normalize_for_compare(a, b)
    if isinstance(na, (dict, list)) or isinstance(nb, (dict, list)):
        return None
    try:
        if na < nb:
            return -1
        elif na > nb:
            return 1
    except TypeError:
        return None
    return 0


def _compare_interval_values(a: Any, b: Any) -> int | None:
    """Tri-valued comparison for interval bounds and points."""
    q_a = _quantity_json(a)
    q_b = _quantity_json(b)
    if q_a is not None and q_b is not None:
        from .quantity import quantityCompare

        less = quantityCompare(q_a, q_b, "<")
        if less is None:
            return None
        if less:
            return -1
        greater = quantityCompare(q_a, q_b, ">")
        if greater is None:
            return None
        if greater:
            return 1
        equal = quantityCompare(q_a, q_b, "==")
        if equal is None:
            return None
        return 0 if equal else None

    left, right = _normalize_for_compare(a, b)
    if isinstance(left, (dict, list)) or isinstance(right, (dict, list)):
        return None
    try:
        if left < right:
            return -1
        if left > right:
            return 1
    except TypeError:
        return None
    return 0


def _normalize_for_compare(a, b):
    """Normalize date/datetime pair for comparison.

    Per CQL spec, when comparing values of different precisions (date vs datetime),
    comparison is done at the precision of the less precise operand. So when one is
    a date and the other is a datetime, we truncate the datetime to date precision.
    """
    # Helper: convert a CQL Time string to millis-since-midnight
    def _time_str_to_millis(s: str) -> int | None:
        from datetime import time as _time_type
        stripped = s.strip().lstrip('T')
        try:
            # Pad partial time strings
            if len(stripped) == 2 and stripped.isdigit():
                stripped = f"{stripped}:00:00"
            elif len(stripped) == 5 and stripped[2] == ':':
                stripped = f"{stripped}:00"
            if '.' in stripped:
                base, frac = stripped.split('.', 1)
                frac = frac.ljust(6, '0')[:6]
                stripped = f"{base}.{frac}"
            t = _time_type.fromisoformat(stripped)
            return t.hour * 3600000 + t.minute * 60000 + t.second * 1000 + t.microsecond // 1000
        except (ValueError, TypeError):
            return None

    # Handle Time strings (start with 'T' or look like HH:MM:SS)
    def _is_time_str(v) -> bool:
        if not isinstance(v, str):
            return False
        s = v.strip()
        # Full: T10:00:00, 10:00:00; Partial: T10, T10:00
        return (s.startswith('T') and len(s) >= 3 and s[1:3].isdigit()) or (
            len(s) >= 5 and s[2] == ':' and s[:2].isdigit()
        )

    q_a = _quantity_json(a)
    q_b = _quantity_json(b)
    if q_a is not None and q_b is not None:
        try:
            from .quantity import _parse_quantity, _quantity_to_pint
            parsed_a = _parse_quantity(q_a)
            parsed_b = _parse_quantity(q_b)
            pint_a = _quantity_to_pint(parsed_a) if parsed_a else None
            pint_b = _quantity_to_pint(parsed_b) if parsed_b else None
            if pint_a is not None and pint_b is not None:
                return float(pint_a.magnitude), float(pint_b.to(pint_a.units).magnitude)
        except Exception as e:
            _logger.debug("Quantity interval comparison normalization failed: %s", e)
            return a, b
    if (q_a is not None) != (q_b is not None):
        return a, b

    # Coerce Time strings to millis for comparison with int time-millis
    if _is_time_str(a):
        m = _time_str_to_millis(a)
        if m is not None:
            a = m
    if _is_time_str(b):
        m = _time_str_to_millis(b)
        if m is not None:
            b = m

    # Normalize datetime string format (space→T, strip Z) before comparison
    if isinstance(a, str):
        a = _normalize_datetime_str(a)
    if isinstance(b, str):
        b = _normalize_datetime_str(b)

    # Coerce unparsed strings to date/datetime objects first
    if isinstance(a, str) and not isinstance(b, str):
        parsed = _parse_date_or_datetime(a)
        if parsed is not None:
            a = parsed
    if isinstance(b, str) and not isinstance(a, str):
        parsed = _parse_date_or_datetime(b)
        if parsed is not None:
            b = parsed
    # If both are still strings, try to parse both
    if isinstance(a, str) and isinstance(b, str):
        pa = _parse_date_or_datetime(a)
        pb = _parse_date_or_datetime(b)
        if pa is not None and pb is not None:
            a, b = pa, pb
        else:
            # Fall back to string comparison for ISO 8601
            return a, b

    # Guard: incompatible types (e.g. datetime vs int) cannot be compared.
    # Coerce the int to a date (treating it as a year) when the other is a date/datetime,
    # but only for valid year values (1-9999). Large ints are time-millis or other non-year values.
    if isinstance(a, (date, datetime)) and isinstance(b, int) and 1 <= b <= 9999:
        b = date(b, 1, 1)
    elif isinstance(b, (date, datetime)) and isinstance(a, int) and 1 <= a <= 9999:
        a = date(a, 1, 1)
    # For pure integer pairs (e.g., time millis), compare directly
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a, b
    # Handle datetime vs large-int (time millis) comparison:
    # Convert datetime to millis-since-midnight for comparison with time millis
    def _dt_to_millis(dt):
        return dt.hour * 3600000 + dt.minute * 60000 + dt.second * 1000 + dt.microsecond // 1000
    if isinstance(a, (date, datetime)) and isinstance(b, int) and b > 9999:
        a = _dt_to_millis(a) if isinstance(a, datetime) else 0
        return a, b
    elif isinstance(b, (date, datetime)) and isinstance(a, int) and a > 9999:
        b = _dt_to_millis(b) if isinstance(b, datetime) else 0
        return a, b

    if isinstance(a, datetime) and isinstance(b, date) and not isinstance(b, datetime):
        a = a.date() if isinstance(a, datetime) else a
    elif isinstance(b, datetime) and isinstance(a, date) and not isinstance(a, datetime):
        b = b.date() if isinstance(b, datetime) else b
    # Normalize timezone awareness: strip tzinfo if one is aware and other is naive
    if isinstance(a, datetime) and isinstance(b, datetime):
        if a.tzinfo is not None and b.tzinfo is None:
            a = a.replace(tzinfo=None)
        elif b.tzinfo is not None and a.tzinfo is None:
            b = b.replace(tzinfo=None)
    return a, b


def _normalize_bound(raw_val, is_closed: bool, is_high: bool, parsed) -> tuple:
    """Normalize an interval bound to closed form for discrete types.

    For discrete types (int, date, datetime), open bounds are converted
    to equivalent closed bounds by adjusting ±1 predecessor step.
    Returns (new_raw_val, new_is_closed).
    """
    if is_closed:
        return raw_val, True

    from decimal import Decimal as _Decimal

    if isinstance(parsed, int) and not isinstance(parsed, bool):
        if is_high:
            return parsed - 1, True
        else:
            return parsed + 1, True
    elif isinstance(parsed, float):
        if is_high:
            return float(_Decimal(str(parsed)) - _Decimal("0.00000001")), True
        else:
            return float(_Decimal(str(parsed)) + _Decimal("0.00000001")), True
    elif _is_quantity_bound(parsed):
        numeric = _quantity_numeric(parsed)
        if numeric is None:
            return raw_val, is_closed
        if is_high:
            adjusted = float(_Decimal(str(numeric)) - _Decimal("0.00000001"))
        else:
            adjusted = float(_Decimal(str(numeric)) + _Decimal("0.00000001"))
        return _quantity_bound_with_numeric(parsed, adjusted), True
    elif isinstance(parsed, date) and not isinstance(parsed, datetime):
        from datetime import timedelta
        if is_high:
            new_d = parsed - timedelta(days=1)
        else:
            new_d = parsed + timedelta(days=1)
        return new_d.isoformat(), True
    elif isinstance(parsed, datetime):
        if is_high:
            new_dt = _predecessor_for_bound(parsed, raw_val)
        else:
            new_dt = _successor_for_bound(parsed, raw_val)
        if new_dt is None:
            return raw_val, is_closed
        if _is_day_precision_datetime_string(raw_val):
            return _format_day_precision_datetime(new_dt), True
        return new_dt.isoformat(), True

    # Non-discrete type — keep as-is
    return raw_val, is_closed


def _millis_to_time_str(ms: int) -> str:
    """Convert milliseconds since midnight to a time string HH:MM:SS.mmm."""
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, millis = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{millis:03d}"


def _is_time_raw(raw_val) -> bool:
    """Check if a raw interval bound value is a time string."""
    return _is_time_like_string(raw_val)


def _normalize_bound_for_output(raw_val, is_closed: bool, is_high: bool, parsed) -> tuple:
    """Like _normalize_bound but preserves time/quantity format in output.

    When parsed is an integer from a time string, the result integer is
    converted back to a time string for JSON serialization.
    When the raw_val is a quantity JSON string, the result is wrapped back
    into quantity JSON.
    """
    new_val, new_closed = _normalize_bound(raw_val, is_closed, is_high, parsed)
    if _is_quantity_bound(new_val):
        new_val = new_val["__cql_quantity_json__"]
    # If original was a time string and result is an integer, convert back
    if isinstance(new_val, int) and _is_time_raw(raw_val):
        new_val = _millis_to_time_str(new_val)
    # If original was quantity JSON, wrap the numeric result back into quantity
    if isinstance(raw_val, str) and isinstance(new_val, (int, float)):
        stripped = raw_val.strip()
        if stripped.startswith('{') and '"value"' in stripped:
            try:
                q = orjson.loads(stripped)
                if isinstance(q, dict) and "value" in q:
                    q["value"] = new_val
                    import json as _json
                    new_val = _json.dumps(q)
            except (JSONDecodeError, TypeError, ValueError):
                pass
    return new_val, new_closed


def _unwrap_bound_for_json(val):
    """Unwrap a JSON-encoded bound value for proper nesting in output.

    If val is a string containing JSON (e.g., quantity), parse it to a dict
    so json.dumps produces properly nested output instead of double-encoding.
    The translator's closed-null-bound sentinel ``__null__`` (maximum /
    unbounded interval, e.g. ``Interval[null, null] union Interval[1, 10]`` →
    ``Interval[null, null]``) serializes as JSON null — the closedness flags
    carry the unbounded-vs-unknown distinction on re-parse.
    """
    if isinstance(val, str):
        if val == "__null__":
            return None
        stripped = val.strip()
        if stripped.startswith('{'):
            try:
                parsed = orjson.loads(stripped)
                if isinstance(parsed, dict) and "value" in parsed:
                    # CQL-17 HISTORIAN QA-004: canonical Quantity JSON shape
                    # (value/unit/code/system), matching the native
                    # extension and the Width/Size UDFs.
                    return _canonicalize_quantity_bound(parsed)
                return parsed
            except (JSONDecodeError, TypeError, ValueError):
                pass
    return val



def _open_null_bound_uncertain(iv: dict) -> bool:
    """CQL §2/§9.14/§9.15: a null bound with an OPEN boundary flag is an
    UNKNOWN boundary (Start/End return null), while a null CLOSED bound is
    unbounded (Start/End return the point-type extremum). Relationship
    predicates evaluate through Start/End, so an open null bound makes the
    result uncertain -> None (CMS133: prevalenceInterval [recordedDate,
    null) vs surgery — open-null high wrongly treated as definitely
    unbounded excluded patients the reference leaves in)."""
    if not iv:
        return False
    if iv.get("low") is None and not iv.get("low_closed", True):
        return True
    if iv.get("high") is None and not iv.get("high_closed", True):
        return True
    return False


def _and3(left: bool | None, right: bool | None) -> bool | None:
    """Three-valued AND for containment bound comparisons.

    FHIR4-42: an OPEN null bound contributes UNKNOWN rather than TRUE, so
    ``FALSE AND UNKNOWN`` must stay FALSE while ``TRUE AND UNKNOWN`` becomes
    NULL — exactly the conjunction ``_translate_in_op`` emits for the
    unqualified ``in`` form (FHIR4-40).
    """
    if left is False or right is False:
        return False
    if left is None or right is None:
        return None
    return True


# ---------------------------------------------------------------------------
# AMUX-287: no-precision interval relationships over temporal bounds, written
# the way CQL 1.5 defines them.  Every operator is Start/End plus comparison:
#   §9.28 Start / §9.5 End  - a closed bound is the bound; an open bound is its
#                          successor/predecessor at the bound's OWN precision.
#   §8.3 Before et al.   - components are compared in order down to the
#                          COARSER operand's precision: a difference there is
#                          a definite answer; running out of components with
#                          everything equal so far is null.
#   §5 logical operators - three-valued and/or (null and false is false).
# This mirrors the HL7 reference engine (cqframework/cql-engine
# Interval, InEvaluator, IncludedInEvaluator, MeetsEvaluator, OverlapsEvaluator).
# It handles finite Date/DateTime/Time bounds only; numeric, Quantity, null-
# bound and unparseable operands keep their existing paths below.
# ---------------------------------------------------------------------------
_NOT_TEMPORAL = object()


def _temporal_bound_text(iv: dict, which: str) -> str | None:
    """The effective bound as text at its authored precision, or None if it is
    not a finite temporal bound."""
    value = iv.get(which)
    raw = iv.get(f"{which}_raw")
    if value is None:
        return None
    if isinstance(raw, str) and _is_time_like_string(raw):
        if isinstance(value, int) and not isinstance(value, bool):
            return _format_time_bound_for_raw(value, raw)
        return value if isinstance(value, str) else None
    if isinstance(raw, str) and _temporal_precision_from_raw(raw) is not None:
        return raw if isinstance(value, (date, datetime)) else None
    return None


def _temporal_text_step(text: str, direction: int) -> str | None:
    """Successor (direction=1) / predecessor (-1) of a temporal bound at its
    own precision, rendered as text.  None when it leaves the point type."""
    try:
        if _is_time_like_string(text):
            millis = _parse_interval_bound(text)
            stepped = _add_temporal_precision_step(millis, text, direction)
            return None if stepped is None else _format_time_bound_for_raw(stepped, text)
        if _is_day_precision_datetime_string(text):
            # A CQL day-precision DateTime (``2012-01-05T``), the translator's
            # spelling for ``DateTime(2012, 1, 5)``: step by one day and keep
            # the marker.
            stepped = _add_temporal_precision_step(date.fromisoformat(text[:-1]), text[:-1], direction)
            return None if stepped is None else _format_day_precision_datetime(stepped)
        if "T" in text:
            # ``fromisoformat`` rejects a trailing ``Z`` before Python 3.11;
            # ``Z`` is UTC.
            parsed_text = text[:-1] + "+00:00" if text.endswith("Z") else text
            value: Any = datetime.fromisoformat(parsed_text)
        else:
            value = date.fromisoformat(text + "-01" * (2 - text.count("-")))
        stepped = _add_temporal_precision_step(value, text, direction)
    except (ValueError, OverflowError, TypeError):
        # Overflow is the intended case (successor of the point type's
        # maximum).  The other two mean a bound text this helper does not
        # know; the relationship stays uncertain rather than failing the row,
        # which is the UDF layer's standing contract.
        return None
    if stepped is None:
        return None
    return _format_adjusted_bound_for_raw(stepped, text)


def _temporal_bounds(iv1: dict | None, iv2: dict | None) -> tuple | None:
    """(start1, end1, start2, end2) as temporal text, or None when the
    reference-structured path does not apply."""
    if not iv1 or not iv2:
        return None
    texts = [_temporal_bound_text(iv, w) for iv in (iv1, iv2) for w in ("low", "high")]
    if any(t is None for t in texts):
        return None
    kinds = {"time" if t.startswith("T") else "datetime" if "T" in t else "date" for t in texts}
    if len(kinds) != 1:
        # A Date bound beside a DateTime one is a deliberate non-goal
        # (AMUX-287, Joel 2026-12-18): the spec does not say whether
        # ToDateTime raises a Date's precision and no official fixture states
        # the case, so those operands keep the behaviour they had on dev.
        return None
    return tuple(texts)


def _in_evaluation_zone(comps: dict, minutes: int) -> dict:
    """UTC components as wall-clock text in the evaluation zone.

    The reference normalizes with ``atZoneSameInstant(evaluationZone)``: the
    comparison then reads components in THAT zone, not in UTC.  For hour-or-
    finer comparisons the two differ only by a constant shift of both operands;
    for a DAY-precision comparison they can differ (a UTC day boundary is not
    the evaluation zone's), so the shift is put back.
    """
    if not minutes:
        return comps
    from datetime import datetime, timedelta

    moment = datetime(
        comps["year"], comps["month"], comps["day"], comps["hour"], comps["minute"],
        comps["second"], comps["millisecond"] * 1000,
    ) + timedelta(minutes=minutes)
    return {
        "year": moment.year, "month": moment.month, "day": moment.day,
        "hour": moment.hour, "minute": moment.minute, "second": moment.second,
        "millisecond": moment.microsecond // 1000, "tz": "",
    }


class _NotWithOffset:
    """Marker: the pair has no offset to respect; compare it as before."""

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return "<not with offset>"


_NOT_WITH_OFFSET = _NotWithOffset()


def _t_compare_with_offsets(a: str, b: str, *, promote_date: bool = False) -> int | None | _NotWithOffset:
    """Compare two DateTime bound texts as INSTANTS when either carries an offset.

    CQL 1.5 (2019May) Appendix B repeats for every temporal comparison:
    "comparisons are performed respecting the timezone offset", and for a
    value without one "the timezone offset of the evaluation request timestamp
    is assumed" (ToDateTime).  The reference engine decides the normalization
    by the FINER of the two precisions and only then drops to the coarser one
    (DateTime.compareToPrecision), so a day-precision bound beside an
    hour-precision offset-bearing one is normalized too.  Normalizing never
    moves a value that has no offset (it already means the evaluation offset);
    it only carries an offset-bearing value into the evaluation zone.

    Returns -1 / 0 / 1, None when the values are equal only up to the coarser
    precision, or ``_NOT_WITH_OFFSET`` when the pair is not this case (no
    offset on either side, a Time value, or both coarser than hour) and the
    caller compares the written components as before.

    ``Z`` is an offset here (UTC), not a spelling of "no offset": the format
    CQL gives for DateTime strings is ``hh:mm:ss.fff(Z | +/- hh:mm)``.

    ``promote_date`` is the interval-boundary reading (``_t_cmp``): a full
    Date beside a DateTime with time components is the start of its day at
    millisecond precision, decided when the pair is equal there, exactly as
    the native ``compare_bounds_nullable`` date-promotion branch.  The point
    path passes ``False`` (``_point_bound_compare``): a Date POINT keeps its
    day precision there.
    """
    from .datetime import (
        _HOUR_PRECISION_INDEX,
        _PRECISION_INDEX,
        _PRECISION_ORDER,
        _evaluation_request_offset_minutes,
        _infer_precision,
        _is_time_only_text,
        _normalize_to_utc,
        _parse_components,
    )

    if not (isinstance(a, str) and isinstance(b, str)):
        return _NOT_WITH_OFFSET
    a = a.strip().replace(" ", "T")
    b = b.strip().replace(" ", "T")
    if _is_time_only_text(a) or _is_time_only_text(b):
        return _NOT_WITH_OFFSET
    try:
        a_comps = _parse_components(a)
        b_comps = _parse_components(b)
    except ValueError:
        return _NOT_WITH_OFFSET
    if not (a_comps.get("tz") or b_comps.get("tz")):
        return _NOT_WITH_OFFSET
    a_rank = _PRECISION_INDEX[_infer_precision(a)]
    b_rank = _PRECISION_INDEX[_infer_precision(b)]
    if max(a_rank, b_rank) < _HOUR_PRECISION_INDEX:
        return _NOT_WITH_OFFSET
    assumed = _evaluation_request_offset_minutes()
    a_comps = _in_evaluation_zone(_normalize_to_utc(a_comps, assumed), assumed)
    b_comps = _in_evaluation_zone(_normalize_to_utc(b_comps, assumed), assumed)
    second_vs_millisecond = {a_rank, b_rank} == {
        _PRECISION_INDEX["second"], _PRECISION_INDEX["millisecond"]
    }
    # A full Date beside a DateTime with time components, on the boundary
    # path: midnight at millisecond precision (a Date's components are
    # already midnight in the evaluation zone, so nothing moves).
    date_promoted = False
    day_rank = _PRECISION_INDEX["day"]
    if promote_date and a_rank == day_rank and "T" not in a and b_rank > day_rank:
        a_rank = _PRECISION_INDEX["millisecond"]
        date_promoted = True
    elif promote_date and b_rank == day_rank and "T" not in b and a_rank > day_rank:
        b_rank = _PRECISION_INDEX["millisecond"]
        date_promoted = True
    if second_vs_millisecond or date_promoted:
        # One combined decimal precision (CQL 1.4, every interval operator),
        # exactly as the offset-less `_compare_at_min_precision` and the C++
        # `compare_bounds_nullable` read it: a null millisecond is 0.
        compared = _PRECISION_INDEX["millisecond"] + 1
    else:
        compared = min(a_rank, b_rank) + 1
    for field in _PRECISION_ORDER[:compared]:
        if a_comps[field] < b_comps[field]:
            return -1
        if a_comps[field] > b_comps[field]:
            return 1
    if date_promoted:
        return 0
    return 0 if a_rank == b_rank or second_vs_millisecond else None


def _t_cmp(a: str | None, b: str | None) -> int | None:
    with_offsets = _t_compare_with_offsets(a, b, promote_date=True)
    if with_offsets is not _NOT_WITH_OFFSET:
        return with_offsets
    return _precision_aware_compare(a, b)


def _point_bound_compare(a: str | None, b: str | None) -> int | None:
    """A point beside a temporal interval bound: the point type's comparison.

    An offset-bearing pair compares as instants (``_t_compare_with_offsets``);
    otherwise the precision-aware comparison WITHOUT Date promotion: a Date
    beside a DateTime with time components keeps its day precision, so a Date
    on the boundary day is uncertain (CQL 1.5 §ToDateTime, Date overload:
    "the result will be a DateTime with the time components unspecified";
    cql-tests cbba01a ``DateTimeInDayPrecisionAtMillisecondStart`` for the
    equivalent ``@2024-01-01T``).  Mirrors the native ``contains_point_nullable``
    through ``compare_bounds_nullable``.
    """
    with_offsets = _t_compare_with_offsets(a, b)
    if with_offsets is not _NOT_WITH_OFFSET:
        return with_offsets
    return _precision_aware_compare(a, b, promote_date=False)


def _t_same_as(a, b):
    r = _t_cmp(a, b)
    return None if r is None else r == 0


def _t_before(a, b):
    r = _t_cmp(a, b)
    return None if r is None else r < 0


def _t_after(a, b):
    r = _t_cmp(a, b)
    return None if r is None else r > 0


def _t_same_or_before(a, b):
    r = _t_cmp(a, b)
    return None if r is None else r <= 0


def _t_same_or_after(a, b):
    r = _t_cmp(a, b)
    return None if r is None else r >= 0


def _t_in(point, start, end) -> bool | None:
    if _t_same_as(point, start) is True or _t_same_as(point, end) is True:
        return True
    if _t_before(point, start) is True or _t_after(point, end) is True:
        return False
    return _and3(_t_same_or_after(point, start), _t_same_or_before(point, end))


def _t_included_in(s1, e1, s2, e2) -> bool | None:
    if _and3(_t_in(s1, s2, e2), _t_in(e1, s2, e2)) is True:
        return True
    if _t_before(s1, s2) is True or _t_after(e1, e2) is True:
        return False
    return _and3(_t_same_or_after(s1, s2), _t_same_or_before(e1, e2))


def _t_meets_operation(left_end, right_start) -> bool | None:
    successor = _temporal_text_step(left_end, 1)
    if successor is None:
        return None
    return _t_same_as(successor, right_start)


def _t_meets_before(s1, e1, s2, e2) -> bool | None:
    if _t_after(s1, e2) is True:
        return False
    if _t_in(e1, s2, e2) is True or _t_in(s1, s2, e2) is True:
        return False
    return _t_meets_operation(e1, s2)


def _t_meets_after(s1, e1, s2, e2) -> bool | None:
    if _t_after(s2, e1) is True:
        return False
    if _t_in(e1, s2, e2) is True or _t_in(s1, s2, e2) is True or _t_in(e2, s1, e1) is True:
        return False
    return _t_meets_operation(e2, s1)


def _t_or(left: bool | None, right: bool | None) -> bool | None:
    if left is True or right is True:
        return True
    if left is None or right is None:
        return None
    return False


_TEMPORAL_REF = {
    "intervalOverlaps": lambda s1, e1, s2, e2: _and3(_t_same_or_before(s1, e2), _t_same_or_before(s2, e1)),
    "intervalMeets": lambda s1, e1, s2, e2: (
        False if _t_in(s1, s2, e2) is True or _t_in(e1, s2, e2) is True
        else _t_or(_t_meets_before(s1, e1, s2, e2), _t_meets_after(s1, e1, s2, e2))
    ),
    "intervalMeetsBefore": _t_meets_before,
    "intervalMeetsAfter": _t_meets_after,
    "intervalOnOrBefore": lambda s1, e1, s2, e2: _t_same_or_before(e1, s2),
    "intervalOnOrAfter": lambda s1, e1, s2, e2: _t_same_or_after(s1, e2),
    "intervalIncludes": lambda s1, e1, s2, e2: _t_included_in(s2, e2, s1, e1),
    # `overlaps after` compares ENDS here, not starts as the reference engine
    # does: the measure fixtures settle it (CMS646, 11 CMS145 cells broke under
    # the start-based reading).  Only the Start/End comparison and the
    # three-valued `and` come from the reference.
    "intervalOverlapsBefore": lambda s1, e1, s2, e2: _and3(
        _t_before(s1, s2),
        _and3(_t_same_or_before(s1, e2), _t_same_or_before(s2, e1)),
    ),
    "intervalOverlapsAfter": lambda s1, e1, s2, e2: _and3(
        _t_after(e1, e2),
        _and3(_t_same_or_before(s1, e2), _t_same_or_before(s2, e1)),
    ),
}


def _temporal_ref(name: str, iv1: dict | None, iv2: dict | None):
    bounds = _temporal_bounds(iv1, iv2)
    return _NOT_TEMPORAL if bounds is None else _TEMPORAL_REF[name](*bounds)


def intervalOverlaps(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if two intervals overlap.

    CQL §19.22: Returns null when interval endpoints have insufficient
    precision for certain comparison (e.g., '2012-02-26' vs '2012-02').
    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    _temporal = _temporal_ref("intervalOverlaps", iv1, iv2)
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None

    if not iv1 or not iv2:
        return None

    # Use raw string values for precision-aware comparison only for temporal bounds
    h1_raw = _authored_closed_temporal_raw(iv1, "high_raw", "high_closed", "high_was_open")
    l2_raw = _authored_closed_temporal_raw(iv2, "low_raw", "low_closed", "low_was_open")
    h2_raw = _authored_closed_temporal_raw(iv2, "high_raw", "high_closed", "high_was_open")
    l1_raw = _authored_closed_temporal_raw(iv1, "low_raw", "low_closed", "low_was_open")

    # Intervals overlap if neither ends before the other starts
    # (end1 >= start2) AND (end2 >= start1)
    if iv1["high"] is None or iv2["low"] is None:
        end1_after_start2 = True
    else:
        cmp1 = _precision_aware_compare(
            h1_raw if h1_raw else iv1["high"],
            l2_raw if l2_raw else iv2["low"],
        )
        if cmp1 is None:
            return None
        if iv1["high_closed"] and iv2["low_closed"]:
            end1_after_start2 = cmp1 >= 0
        else:
            end1_after_start2 = cmp1 > 0
    if iv2["high"] is None or iv1["low"] is None:
        end2_after_start1 = True
    else:
        cmp2 = _precision_aware_compare(
            h2_raw if h2_raw else iv2["high"],
            l1_raw if l1_raw else iv1["low"],
        )
        if cmp2 is None:
            return None
        if iv2["high_closed"] and iv1["low_closed"]:
            end2_after_start1 = cmp2 >= 0
        else:
            end2_after_start1 = cmp2 > 0

    return end1_after_start2 and end2_after_start1


def intervalBefore(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if interval1 ends before interval2 starts.

    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None

    if not iv1 or not iv2:
        return None

    # iv1.high < iv2.low (strictly before)
    if iv1["high"] is None or iv2["low"] is None:
        return None
    h1, l2 = _normalize_for_compare(iv1["high"], iv2["low"])
    if iv1["high_closed"] and iv2["low_closed"]:
        return h1 < l2
    else:
        return h1 <= l2


def intervalAfter(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if interval1 starts after interval2 ends.

    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None

    if not iv1 or not iv2:
        return None

    # iv1.low > iv2.high (strictly after)
    if iv1["low"] is None or iv2["high"] is None:
        return None
    l1, h2 = _normalize_for_compare(iv1["low"], iv2["high"])
    if iv1["low_closed"] and iv2["high_closed"]:
        return l1 > h2
    else:
        return l1 >= h2


def intervalOnOrAfter(interval1: str | None, interval2: str | None) -> bool | None:
    """CQL §19.17 — on or after for intervals.

    - Interval on or after Interval: start(X) >= end(Y)
    - Point on or after Interval: point >= end(Y)  (point wrapped as degenerate interval)
    - Interval on or after Point: start(X) >= point

    Returns None for null inputs.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    _temporal = _temporal_ref("intervalOnOrAfter", iv1, iv2)
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    if not iv1 or not iv2:
        return None
    # start of first >= end of second; closed null bounds sentinelize to
    # the min/max of the point type (CQL §9.14 Start / §9.15 End) so
    # unbounded intervals produce determined results instead of null.
    start1 = _sentinel_effective_start(iv1)
    end2 = _sentinel_effective_end(iv2)
    if start1 is None or end2 is None:
        return None
    start1_raw = _authored_closed_temporal_raw(iv1, "low_raw", "low_closed", "low_was_open")
    end2_raw = _authored_closed_temporal_raw(iv2, "high_raw", "high_closed", "high_was_open")
    cmp = _precision_aware_compare(
        start1_raw if start1_raw else start1,
        end2_raw if end2_raw else end2,
    )
    if cmp is None:
        return None
    return cmp >= 0


def intervalOnOrBefore(interval1: str | None, interval2: str | None) -> bool | None:
    """CQL §19.18 — on or before for intervals.

    - Interval on or before Interval: end(X) <= start(Y)
    - Point on or before Interval: point <= start(Y)  (point wrapped as degenerate interval)
    - Interval on or before Point: end(X) <= point

    Returns None for null inputs.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    _temporal = _temporal_ref("intervalOnOrBefore", iv1, iv2)
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    if not iv1 or not iv2:
        return None
    # end of first <= start of second; closed null bounds sentinelize to
    # the min/max of the point type (CQL §9.14 Start / §9.15 End) so
    # unbounded intervals produce determined results instead of null.
    end1 = _sentinel_effective_end(iv1)
    start2 = _sentinel_effective_start(iv2)
    if end1 is None or start2 is None:
        return None
    end1_raw = _authored_closed_temporal_raw(iv1, "high_raw", "high_closed", "high_was_open")
    start2_raw = _authored_closed_temporal_raw(iv2, "low_raw", "low_closed", "low_was_open")
    cmp = _precision_aware_compare(
        end1_raw if end1_raw else end1,
        start2_raw if start2_raw else start2,
    )
    if cmp is None:
        return None
    return cmp <= 0


def intervalMeets(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if two intervals are contiguous (no gap, no overlap).

    Per CQL spec, meets is true when successor(end of X) == start of Y
    OR successor(end of Y) == start of X.

    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    _temporal = _temporal_ref("intervalMeets", iv1, iv2)
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    if not iv1 or not iv2:
        return None
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        # §Meets: "the first interval ends immediately before the second
        # starts, or ... starts immediately after the second ends" - the
        # three-valued OR of both directions over the uncertainties an open
        # null boundary makes of Start/End.
        return _t_or(
            _meets_before_with_uncertain_bounds(iv1, iv2),
            _meets_before_with_uncertain_bounds(iv2, iv1),
        )

    # Check iv1 meets iv2: successor(effective end of iv1) == effective start of iv2
    # Closed null bounds sentinelize to the min/max of the point type
    # (CQL §9.14 Start / §9.15 End), so unbounded intervals produce
    # determined results instead of null.
    end1 = _sentinel_effective_end(iv1)
    start2 = _sentinel_effective_start(iv2)
    if end1 is not None and start2 is not None:
        succ = _successor_for_bound(end1, iv1.get("high_raw"))
        if succ is not None:
            s, t = _normalize_for_compare(succ, start2)
            if s == t:
                return True

    # Check iv2 meets iv1: successor(effective end of iv2) == effective start of iv1
    end2 = _sentinel_effective_end(iv2)
    start1 = _sentinel_effective_start(iv1)
    if end2 is not None and start1 is not None:
        succ = _successor_for_bound(end2, iv2.get("high_raw"))
        if succ is not None:
            s, t = _normalize_for_compare(succ, start1)
            if s == t:
                return True

    if end1 is None or start2 is None or end2 is None or start1 is None:
        return None

    return False


def _is_temporal_string(s) -> bool:
    """Check if a string looks like a date/datetime ISO 8601 value."""
    if not isinstance(s, str):
        return False
    s = s.strip()
    if _is_time_like_string(s):
        return True
    # ISO 8601 date/datetime patterns: YYYY or YYYY-MM etc.
    return len(s) >= 4 and s[0:4].isdigit() and (len(s) == 4 or s[4] == '-' or s[4] == 'T')


_PRECISION_VALUES = frozenset((
    "year", "month", "day", "hour", "minute", "second", "millisecond",
))


def _compare_bound_at_precision(a: Any, b: Any, precision: str | None) -> int | None:
    """Compare interval bounds at an explicit CQL temporal precision."""
    if precision not in _PRECISION_VALUES:
        return None
    if _is_temporal_string(a) and _is_temporal_string(b):
        from .datetime import _compare_at_specified_precision
        cmp, certain = _compare_at_specified_precision(str(a), str(b), precision)
        return cmp if certain else None
    na, nb = _normalize_for_compare(a, b)
    if na < nb:
        return -1
    if na > nb:
        return 1
    return 0


def _interval_bound(iv: dict, parsed_key: str, raw_key: str) -> Any:
    raw = iv.get(raw_key)
    return raw if _is_temporal_string(raw) else iv.get(parsed_key)


def intervalBeforePrecise(interval1: str | None, interval2: str | None, precision: str | None) -> bool | None:
    """Precision-aware CQL interval before."""
    if interval1 is None or interval2 is None or precision is None:
        return None
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if not iv1 or not iv2 or iv1["high"] is None or iv2["low"] is None:
        return False
    cmp = _compare_bound_at_precision(
        _interval_bound(iv1, "high", "high_raw"),
        _interval_bound(iv2, "low", "low_raw"),
        str(precision),
    )
    if cmp is None:
        return None
    if iv1["high_closed"] and iv2["low_closed"]:
        return cmp < 0
    return cmp <= 0


def intervalAfterPrecise(interval1: str | None, interval2: str | None, precision: str | None) -> bool | None:
    """Precision-aware CQL interval after."""
    if interval1 is None or interval2 is None or precision is None:
        return None
    return intervalBeforePrecise(interval2, interval1, precision)


def _contains_point_precise(iv: dict, pt: Any, precision: str) -> bool | None:
    """Precision-aware containment of one parsed point in one parsed interval.

    Shared by ``intervalContainsPrecise`` (a point argument) and
    ``intervalIncludesPrecise`` (each bound of the inner interval), so a
    bound never round-trips through text: a Quantity bound is a parsed
    object, and its Python ``repr`` is not a point (FHIR4-149).

    Three-valued AND over the two boundary comparisons: a definitely-false
    side decides FALSE even when the other side is UNKNOWN (FALSE AND
    UNKNOWN is FALSE); the result is NULL only when no side is false and at
    least one is unknown.
    """
    # FHIR4-42: an OPEN null bound is an UNKNOWN boundary at EVERY precision
    # (§9.14/§9.15 Start/End return null for it), so it contributes an UNKNOWN
    # operand; a CLOSED null bound is the point-type extremum and keeps
    # satisfying its side. ``intervalIncludesPrecise`` /
    # ``intervalIncludedInPrecise`` share this core, so they agree with plain
    # ``intervalIncludes`` on an open-null container.
    low_ok: bool | None = True
    if iv["low"] is not None:
        cmp = _compare_bound_at_precision(_interval_bound(iv, "low", "low_raw"), pt, precision)
        if cmp is None:
            low_ok = None
        elif cmp > 0 or (cmp == 0 and not iv["low_closed"]):
            low_ok = False
    elif not iv["low_closed"]:
        low_ok = None
    high_ok: bool | None = True
    if iv["high"] is not None:
        cmp = _compare_bound_at_precision(_interval_bound(iv, "high", "high_raw"), pt, precision)
        if cmp is None:
            high_ok = None
        elif cmp < 0 or (cmp == 0 and not iv["high_closed"]):
            high_ok = False
    elif not iv["high_closed"]:
        high_ok = None
    if low_ok is False or high_ok is False:
        return False
    if low_ok is None or high_ok is None:
        return None
    return True


def intervalContainsPrecise(interval: str | None, point: str | None, precision: str | None) -> bool | None:
    """Precision-aware CQL interval contains point/interval."""
    if interval is None:
        return False
    if point is None or precision is None:
        return None
    iv = _parse_interval(interval)
    if not iv:
        return False
    stripped = point.strip()
    if stripped.startswith("{"):
        try:
           	obj = orjson.loads(stripped)
        except (JSONDecodeError, TypeError):
            obj = None
        if isinstance(obj, dict) and (
            "low" in obj or "high" in obj or "lowClosed" in obj
            or "start" in obj or "end" in obj
        ):
            return intervalIncludesPrecise(interval, point, precision)
    pt = point if _is_temporal_string(point) else _parse_point(point)
    if pt is None:
        return False
    return _contains_point_precise(iv, pt, str(precision))


def intervalOverlapsPrecise(interval1: str | None, interval2: str | None, precision: str | None) -> bool | None:
    """Precision-aware CQL interval overlaps."""
    if interval1 is None or interval2 is None or precision is None:
        return None
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if not iv1 or not iv2:
        return False
    if iv1["low"] is not None and iv2["high"] is not None:
        cmp = _compare_bound_at_precision(
            _interval_bound(iv2, "high", "high_raw"),
            _interval_bound(iv1, "low", "low_raw"),
            str(precision),
        )
        if cmp is None:
            return None
        if cmp < 0 or (cmp == 0 and (not iv2["high_closed"] or not iv1["low_closed"])):
            return False
    if iv1["high"] is not None and iv2["low"] is not None:
        cmp = _compare_bound_at_precision(
            _interval_bound(iv1, "high", "high_raw"),
            _interval_bound(iv2, "low", "low_raw"),
            str(precision),
        )
        if cmp is None:
            return None
        if cmp < 0 or (cmp == 0 and (not iv1["high_closed"] or not iv2["low_closed"])):
            return False
    return True


def intervalOverlapsBeforePrecise(interval1: str | None, interval2: str | None, precision: str | None) -> bool | None:
    """Precision-aware CQL interval overlaps before."""
    if interval1 is None or interval2 is None or precision is None:
        return None
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if not iv1 or not iv2 or iv1["low"] is None or iv2["low"] is None:
        return False
    low_cmp = _compare_bound_at_precision(
        _interval_bound(iv1, "low", "low_raw"),
        _interval_bound(iv2, "low", "low_raw"),
        str(precision),
    )
    if low_cmp is None:
        return None
    if low_cmp >= 0:
        return False
    if iv1["high"] is None:
        return True
    high_cmp = _compare_bound_at_precision(
        _interval_bound(iv1, "high", "high_raw"),
        _interval_bound(iv2, "low", "low_raw"),
        str(precision),
    )
    if high_cmp is None:
        return None
    if high_cmp == 0:
        return iv1["high_closed"] and iv2["low_closed"]
    return high_cmp > 0


def intervalOverlapsAfterPrecise(interval1: str | None, interval2: str | None, precision: str | None) -> bool | None:
    """Precision-aware CQL interval overlaps after."""
    if interval1 is None or interval2 is None or precision is None:
        return None
    return intervalOverlapsBeforePrecise(interval2, interval1, precision)


def intervalIncludes(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if interval1 fully includes interval2.

    CQL §19.10: Returns null when interval endpoints have insufficient
    precision for certain comparison.
    Respects open/closed boundaries per CQL spec.
    Null bounds are treated as unbounded (CQL §19.1).
    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    _temporal = _temporal_ref("intervalIncludes", iv1, iv2)
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None
    if not iv1 or not iv2:
        return None
    start1 = _effective_start(iv1)
    end1 = _effective_end(iv1)
    start2 = _effective_start(iv2)
    end2 = _effective_end(iv2)
    # Use raw string values for precision-aware comparison only for temporal bounds
    start1_raw = _authored_closed_temporal_raw(iv1, "low_raw", "low_closed", "low_was_open")
    end1_raw = _authored_closed_temporal_raw(iv1, "high_raw", "high_closed", "high_was_open")
    start2_raw = _authored_closed_temporal_raw(iv2, "low_raw", "low_closed", "low_was_open")
    end2_raw = _authored_closed_temporal_raw(iv2, "high_raw", "high_closed", "high_was_open")
    # Null bound = unbounded
    if start1 is None:
        start_ok = True
    elif start2 is None:
        start_ok = False
    else:
        # Offset-bearing bounds compare as instants on this fallback path too
        # (the native ``includes_nullable`` compares through
        # ``compare_bounds_nullable``); a pair without one keeps the
        # precision-aware comparison.
        cmp = _t_cmp(
            start1_raw if start1_raw else start1,
            start2_raw if start2_raw else start2,
        )
        if cmp is None:
            return None
        start_ok = cmp <= 0
    if end1 is None:
        end_ok = True
    elif end2 is None:
        end_ok = False
    else:
        cmp = _t_cmp(
            end1_raw if end1_raw else end1,
            end2_raw if end2_raw else end2,
        )
        if cmp is None:
            return None
        end_ok = cmp >= 0
    return start_ok and end_ok


def intervalIncludedIn(interval1: str | None, interval2: str | None) -> bool:
    """Check if interval1 is included in interval2."""
    return intervalIncludes(interval2, interval1)


def intervalIncludesPrecise(interval1: str | None, interval2: str | None, precision: str | None) -> bool | None:
    """Precision-aware CQL interval includes."""
    if interval1 is None or interval2 is None or precision is None:
        return None
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if not iv1 or not iv2:
        return False
    # An inner bound that is itself the typed-null sentinel is the point-type
    # extremum (CQL 1.5 9.14/9.15), so the outer bound at that side satisfies it
    # unless the outer bound is finite (a finite bound cannot include an
    # extremum) or is an OPEN null, which is an UNKNOWN boundary (FHIR4-42) and
    # makes that side unknown rather than satisfied. An unknown side is combined
    # below, so a definitely-false other side still decides FALSE.
    low_ok: bool | None = True
    if iv2["low"] is None:
        if iv1["low"] is not None:
            low_ok = False
        elif not iv1["low_closed"]:
            low_ok = None
    else:
        low_ok = _contains_point_precise(
            iv1, _interval_bound(iv2, "low", "low_raw"), str(precision)
        )
    high_ok: bool | None = True
    if iv2["high"] is None:
        if iv1["high"] is not None:
            high_ok = False
        elif not iv1["high_closed"]:
            high_ok = None
    else:
        high_ok = _contains_point_precise(
            iv1, _interval_bound(iv2, "high", "high_raw"), str(precision)
        )
    # FALSE AND UNKNOWN is FALSE; NULL only when no side is false
    if low_ok is False or high_ok is False:
        return False
    if low_ok is None or high_ok is None:
        return None
    return True


def _interval_effective_bounds(interval: str | None) -> tuple[Any, Any] | None:
    iv = _parse_interval(interval)
    if not iv:
        return None
    return _effective_start(iv), _effective_end(iv)


def _bounds_equal(left: Any, right: Any, *, nulls_equivalent: bool) -> bool | None:
    if left is None or right is None:
        return left is None and right is None
    left_norm, right_norm = _normalize_for_compare(left, right)
    return left_norm == right_norm


def _interval_bound_equals_nullable(
    iv1: dict, iv2: dict, side: str
) -> bool | None:
    """Precision-aware interval bound equality for temporal bounds.

    Per CQL 1.5.3 §Equal (Date/DateTime/Time): if one input has a value for
    a precision and the other does not, comparison stops and the result is
    null. For interval equality (which uses Start/End semantics), this means
    mixed-precision temporal bounds make the equality uncertain (null).

    ``side`` is "low" or "high". The comparison uses the authored raw
    temporal string when both bounds are closed authored temporal values,
    so that year/month/day/etc. precision is preserved. Falls back to
    ``_bounds_equal`` for non-temporal or open-boundary cases.
    """
    raw_key = f"{side}_raw"
    closed_key = f"{side}_closed"
    open_key = f"{side}_was_open"
    bound1 = iv1.get(side)
    bound2 = iv2.get(side)
    if bound1 is None or bound2 is None:
        if bound1 is None and bound2 is None:
            return True
        # CQL 1.5 §Equal (interval, via Start/End): a one-sided CLOSED null
        # bound is unknown, so the equality is uncertain (null). An OPEN null
        # bound is unbounded, which is definitely unequal to a finite bound.
        null_iv = iv1 if bound1 is None else iv2
        if null_iv.get(closed_key, True):
            return None
        return False
    raw1 = _authored_closed_temporal_raw(iv1, raw_key, closed_key, open_key)
    raw2 = _authored_closed_temporal_raw(iv2, raw_key, closed_key, open_key)
    if raw1 is not None and raw2 is not None:
        cmp = _precision_aware_compare(raw1, raw2)
        if cmp is None:
            return None
        return cmp == 0
    # Fall back to semantic bound equality for non-temporal / open-bound cases.
    if side == "low":
        left = _effective_start(iv1)
        right = _effective_start(iv2)
    else:
        left = _effective_end(iv1)
        right = _effective_end(iv2)
    return _bounds_equal(left, right, nulls_equivalent=False)


def intervalEquals(interval1: str | None, interval2: str | None) -> bool | None:
    """CQL interval equality using semantic Start/End boundaries.

    Per CQL 1.5.3 §Equal (interval) + §Equal (Date/DateTime/Time),
    mixed-precision temporal bounds make the equality uncertain (null),
    except seconds vs milliseconds, which are one combined decimal
    precision for every interval operator (CQL 1.4).
    """
    if interval1 is None or interval2 is None:
        return None
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    # D3-HISTORIAN lockstep (CQL-16 doctrine: intervalEquals must match native
    # Interval::equals_nullable, interval.cpp:1031). No blanket open-null
    # gate here: a BOTH-NULL side is equal per the reference EqualEvaluator
    # (point-level equal(null, null) -> true inside Start/End comparison),
    # and one-sided null bounds are already handled per-bound by
    # _interval_bound_equals_nullable (closed-null -> unknown, open-null ->
    # unbounded/unequal), which is the exact native table.
    if not iv1 or not iv2:
        return None
    starts_equal = _interval_bound_equals_nullable(iv1, iv2, "low")
    ends_equal = _interval_bound_equals_nullable(iv1, iv2, "high")
    if starts_equal is None or ends_equal is None:
        return None
    return starts_equal and ends_equal


def intervalEquivalent(interval1: str | None, interval2: str | None) -> bool:
    """CQL interval equivalence using semantic Start/End boundaries.

    Per CQL §Equivalent, always returns true or false (never null).
    Mixed-precision temporal bounds map uncertain → False.
    """
    if interval1 is None or interval2 is None:
        return interval1 is None and interval2 is None
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    # NOTE: open-null bounds are NOT uncertain here. CQL §9.7 defines
    # equivalence as two-valued (this signature is `-> bool`), and an open null
    # bound means "unbounded", which is perfectly comparable: Interval[1, null)
    # is equivalent to itself and not to Interval[1, 2]. Returning None here
    # made `~`/`!~` produce NULL, which no conversion can recover (REV-004).
    if not iv1 or not iv2:
        return False
    starts_equal = _interval_bound_equals_nullable(iv1, iv2, "low")
    ends_equal = _interval_bound_equals_nullable(iv1, iv2, "high")
    # Per Equivalent spec: null-bounds (closed-null high or low) count as
    # equivalent. Otherwise uncertain → False per always-true-or-false rule.
    if not _equivalent_nulls_ok(iv1, iv2, "low"):
        starts_equal = False
    if not _equivalent_nulls_ok(iv1, iv2, "high"):
        ends_equal = False
    return bool(starts_equal and ends_equal)


def _equivalent_nulls_ok(iv1: dict, iv2: dict, side: str) -> bool:
    """Return True if the side's bounds are mutually null (or both non-null).

    When both raw bounds are null, the CLOSEDNESS must also match: a closed
    null bound is the point-type extremum (known value) while an open null
    bound is UNKNOWN — CQL §Equivalent's "same value or both null" rule does
    not make an unknown equal to a known extremum, so `Interval[1, null]` is
    NOT equivalent to `Interval[1, null)` (B5 / REV-004 refined finding).
    """
    raw_key = f"{side}_raw"
    closed_key = f"{side}_closed"
    raw1 = iv1.get(raw_key)
    raw2 = iv2.get(raw_key)
    n1 = raw1 == "__null__" or raw1 is None
    n2 = raw2 == "__null__" or raw2 is None
    if n1 and n2:
        return bool(iv1.get(closed_key)) == bool(iv2.get(closed_key))
    return n1 == n2


def intervalIncludedInPrecise(interval1: str | None, interval2: str | None, precision: str | None) -> bool | None:
    """Precision-aware CQL interval included in."""
    if interval1 is None or interval2 is None or precision is None:
        return None
    return intervalIncludesPrecise(interval2, interval1, precision)


def intervalProperlyIncludes(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if interval1 properly includes interval2 (includes AND not equal).

    Respects open/closed boundaries per CQL spec.
    Null bounds are treated as unbounded (CQL §19.1).
    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None
    if not iv1 or not iv2:
        return None
    start1 = _effective_start(iv1)
    end1 = _effective_end(iv1)
    start2 = _effective_start(iv2)
    end2 = _effective_end(iv2)
    # Null bound = unbounded: null start is before everything, null end is after everything
    # start1 <= start2: True if start1 is null (unbounded below)
    if start1 is None:
        start_ok = True
    elif start2 is None:
        start_ok = False  # start2 unbounded, start1 is not → can't include
    else:
        s1, s2 = _normalize_for_compare(start1, start2)
        start_ok = s1 <= s2
    # end1 >= end2: True if end1 is null (unbounded above)
    if end1 is None:
        end_ok = True
    elif end2 is None:
        end_ok = False
    else:
        e1, e2 = _normalize_for_compare(end1, end2)
        end_ok = e1 >= e2
    includes = start_ok and end_ok
    # Check equality — both must have same effective bounds
    if start1 is None and start2 is None:
        starts_equal = True
    elif start1 is None or start2 is None:
        starts_equal = False
    else:
        s1, s2 = _normalize_for_compare(start1, start2)
        starts_equal = s1 == s2
    if end1 is None and end2 is None:
        ends_equal = True
    elif end1 is None or end2 is None:
        ends_equal = False
    else:
        e1, e2 = _normalize_for_compare(end1, end2)
        ends_equal = e1 == e2
    is_equal = starts_equal and ends_equal
    return includes and not is_equal


def intervalProperlyIncludedIn(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if interval1 is properly included in interval2 (CQL §19.14).

    Per CQL null propagation, a null interval value is not the same as an
    interval with typed-null bounds.  ``Interval[null, null]`` is unbounded;
    ``null as Interval<T>`` yields SQL NULL for this operator.
    """
    # Parse BEFORE probing the bounds: `iv1`/`iv2` were referenced before being
    # assigned, so every call raised NameError (11 official CQL interval tests:
    # intervalProperlyIncludedIn* across Integer/Decimal/Quantity/DateTime/Time).
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if not iv1 or not iv2:
        return None
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None
    return intervalProperlyIncludes(interval2, interval1)


def intervalOverlapsBefore(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if interval1 overlaps interval2 and starts before it (CQL overlaps before).

    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None
    if not iv1 or not iv2:
        return None
    _temporal = _temporal_ref("intervalOverlapsBefore", iv1, iv2)
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    # Must overlap AND iv1 starts before iv2
    overlaps = intervalOverlaps(interval1, interval2)
    if overlaps is None:
        return None
    if not overlaps:
        return False
    # Compare effective starts (accounts for open bounds via successor)
    s1 = _effective_start(iv1)
    s2 = _effective_start(iv2)
    if s1 is None:
        return True  # -infinity is before any start
    if s2 is None:
        return False  # can't start before -infinity
    cmp = _compare_interval_values(s1, s2)
    if cmp is None:
        return None
    return cmp < 0


def intervalOverlapsAfter(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if interval1 overlaps interval2 and ends after it (CQL overlaps after).

    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None
    if not iv1 or not iv2:
        return None
    _temporal = _temporal_ref("intervalOverlapsAfter", iv1, iv2)
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    # Must overlap AND iv1 ends after iv2
    overlaps = intervalOverlaps(interval1, interval2)
    if overlaps is None:
        return None
    if not overlaps:
        return False
    # Compare effective ends (accounts for open bounds via predecessor)
    e1 = _effective_end(iv1)
    e2 = _effective_end(iv2)
    if e1 is None:
        return True  # +infinity is after any end
    if e2 is None:
        return False  # can't end after +infinity
    cmp = _compare_interval_values(e1, e2)
    if cmp is None:
        return None
    return cmp > 0


def _interval_definitely_after(iv1: dict, iv2: dict) -> bool:
    """Return True when iv1 starts after iv2 ends with known bounds."""
    start1 = _effective_start(iv1)
    end2 = _effective_end(iv2)
    if start1 is None or end2 is None:
        return False
    start1_raw = _authored_closed_temporal_raw(iv1, "low_raw", "low_closed", "low_was_open")
    end2_raw = _authored_closed_temporal_raw(iv2, "high_raw", "high_closed", "high_was_open")
    cmp = _precision_aware_compare(
        start1_raw if start1_raw else start1,
        end2_raw if end2_raw else end2,
    )
    return cmp is not None and cmp > 0


def _end_range(iv: dict, peer_iv: dict | None = None):
    """(lowest, highest) possible End of ``iv`` per CQL §End: a known boundary
    is a point, a CLOSED null boundary is the point-type maximum, an OPEN
    null boundary is the uncertainty ``[Start, maximum]``.  None when the
    point type or the other end is unknown."""
    v = _effective_end(iv)
    if v is not None:
        return (v, v)
    maximum = _point_type_maximum_text(iv, peer_iv)
    if maximum is None:
        return None
    maximum = _parse_interval_bound(maximum)
    if iv.get("high_closed", True):
        return (maximum, maximum)
    if iv.get("low") is None and not iv.get("low_closed", True):
        return None
    low = _sentinel_effective_start(iv, peer_iv)
    return None if low is None else (low, maximum)


def _start_range(iv: dict, peer_iv: dict | None = None):
    """(lowest, highest) possible Start of ``iv`` per CQL §Start (mirror of
    ``_end_range``): an OPEN null low boundary is ``[minimum, End]``."""
    v = _effective_start(iv)
    if v is not None:
        return (v, v)
    minimum = _point_type_minimum_text(iv, peer_iv)
    if minimum is None:
        return None
    minimum = _parse_interval_bound(minimum)
    if iv.get("low_closed", True):
        return (minimum, minimum)
    if iv.get("high") is None and not iv.get("high_closed", True):
        return None
    high = _sentinel_effective_end(iv, peer_iv)
    return None if high is None else (minimum, high)


def _meets_before_with_uncertain_bounds(iv1: dict, iv2: dict) -> bool | None:
    """§Meets: "the ending point of the first interval is equal to the
    predecessor of the starting point of the second", evaluated over the
    uncertainties an OPEN null boundary makes of Start/End (§Start, §End).

    TRUE when every possible end1/predecessor equals every possible start2;
    FALSE when no possible pair can (cql-tests b6c8df1: ``Interval(null, 5]
    meets after Interval[11, null)`` is false, because the first start is at
    most 5 and the second end at least 11); otherwise unknown."""
    end_range = _end_range(iv1)
    start_range = _start_range(iv2)
    if end_range is None or start_range is None:
        # The range is unknowable (e.g. a String point type has no maximum,
        # so End of an open null high is unbounded): still FALSE when iv1
        # starts after iv2 ends, because then no end of iv1 can precede any
        # start of iv2.  Never TRUE here.  Same rule as the native
        # `meets_before_over_uncertainties` fallback.
        return False if _interval_definitely_after(iv1, iv2) else None
    # Predecessor of the possible starts; None means the step left the point
    # type, i.e. that side of the range is unbounded.
    pred_low = _bound_predecessor(start_range[0], iv2, "low")
    pred_high = _bound_predecessor(start_range[1], iv2, "low")
    if pred_low is None and pred_high is None:
        # start2 is exactly the point-type minimum: nothing can meet it from
        # before (existing behaviour for an unrepresentable predecessor).
        return False
    cmp_low = None if pred_high is None else _compare_interval_values(end_range[0], pred_high)
    cmp_high = None if pred_low is None else _compare_interval_values(end_range[1], pred_low)
    if (cmp_low is not None and cmp_low > 0) or (cmp_high is not None and cmp_high < 0):
        return False
    if cmp_low is None or cmp_high is None:
        return None
    if (
        end_range[0] == end_range[1]
        and start_range[0] == start_range[1]
        and cmp_low == 0
        and cmp_high == 0
    ):
        return True
    return None


def _bound_predecessor(value: Any, iv: dict, side: str) -> Any | None:
    raw = iv.get(f"{side}_raw")
    if raw is not None:
        return _predecessor_for_bound(value, raw)
    return _predecessor(value)


def intervalMeetsBefore(interval1: str | None, interval2: str | None) -> bool | None:
    """Check if interval1 meets interval2 from before (successor(end1) == start2).

    Uses CQL successor semantics for contiguity.
    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    _temporal = _temporal_ref("intervalMeetsBefore", iv1, iv2)
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    if not iv1 or not iv2:
        return None
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return _meets_before_with_uncertain_bounds(iv1, iv2)
    end1 = _sentinel_effective_end(iv1)
    start2 = _sentinel_effective_start(iv2)
    if end1 is None or start2 is None:
        if _interval_definitely_after(iv1, iv2):
            return False
        return None
    succ = _successor_for_bound(end1, iv1.get("high_raw"))
    if succ is None:
        # Successor overflow at the maximum point-type sentinel (Appendix C):
        # end1 is the maximum representable value, so no start2 can meet it —
        # mirror the native meets_before_nullable isMax guard (false, not null).
        return False
    s, t = _normalize_for_compare(succ, start2)
    return s == t


def intervalMeetsAfter(interval1: str | None, interval2: str | None) -> bool:
    """Check if interval2 ends exactly when interval1 starts (iv2 meets iv1 from before)."""
    _temporal = _temporal_ref("intervalMeetsAfter", _parse_interval(interval1), _parse_interval(interval2))
    if _temporal is not _NOT_TEMPORAL:
        return _temporal
    return intervalMeetsBefore(interval2, interval1)


def intervalStartsSame(interval1: str | None, interval2: str | None) -> bool | None:
    """CQL §19.30 Starts: iv1 starts iv2 iff iv1.start == iv2.start AND iv1.end <= iv2.end.

    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.

    FHIR4-38: Start/End follow the §9.14/§9.15 null-bound sentinel rule, so a
    CLOSED null bound is the point-type extremum (a definite value) and only an
    OPEN null bound is unknown. The point type is inferred from the operand's
    own opposite bound and then from the PEER interval (both operands are
    Interval<T>) — official fixtures TestMaxIntervalStartsFalse (false) vs
    TestUnknownIntervalStartsNull (null).
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None
    if not iv1 or not iv2:
        return None
    start1 = _sentinel_effective_start(iv1, iv2)
    start2 = _sentinel_effective_start(iv2, iv1)
    if start1 is None or start2 is None:
        return None
    l1, l2 = _normalize_for_compare(start1, start2)
    if l1 != l2:
        return False
    # CQL Starts also requires iv1.end <= iv2.end (containment at end)
    end1 = _sentinel_effective_end(iv1, iv2)
    end2 = _sentinel_effective_end(iv2, iv1)
    if end1 is None or end2 is None:
        return None
    e1, e2 = _normalize_for_compare(end1, end2)
    return e1 <= e2


def intervalEndsSame(interval1: str | None, interval2: str | None) -> bool | None:
    """CQL §19.13 Ends: iv1 ends iv2 iff iv1.start >= iv2.start AND iv1.end == iv2.end.

    Returns None (NULL) for null/unparseable inputs per CQL three-valued logic.

    FHIR4-38: symmetric to `intervalStartsSame` — a CLOSED null bound is the
    §9.14/§9.15 point-type extremum (definite), only an OPEN null bound is
    unknown. Official fixtures TestMaxIntervalEndsFalse (false) vs
    TestUnknownIntervalEndsNull (null).
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if _open_null_bound_uncertain(iv1) or _open_null_bound_uncertain(iv2):
        return None
    if not iv1 or not iv2:
        return None
    high1 = _sentinel_effective_end(iv1, iv2)
    high2 = _sentinel_effective_end(iv2, iv1)
    if high1 is None or high2 is None:
        return None
    h1, h2 = _normalize_for_compare(high1, high2)
    if h1 != h2:
        return False
    # CQL Ends also requires iv1.start >= iv2.start (containment at start)
    start1 = _sentinel_effective_start(iv1, iv2)
    start2 = _sentinel_effective_start(iv2, iv1)
    if start1 is None or start2 is None:
        return None
    s1, s2 = _normalize_for_compare(start1, start2)
    return s1 >= s2


def intervalFromBounds(low: str | None, high: str | None, lowClosed: bool = True, highClosed: bool = False) -> str | None:
    """Create an interval from bounds.

    If both bounds are null and no type annotation exists, result is null.
    (Typed null bounds like ``null as Integer`` are passed as ``'__null__'``
    string by the translator to indicate unbounded intervals.)

    Raises ValueError if the interval is invalid (low > high after bound
    normalization), per CQL §2.17.
    """
    if low is None and high is None:
        return None
    # Normalize TIMESTAMP-formatted bounds (space separator → ISO 8601 T + .000)
    # so interval JSON preserves millisecond precision for downstream comparison.
    if isinstance(low, str):
        low = _normalize_timestamp_bound(low)
    if isinstance(high, str):
        high = _normalize_timestamp_bound(high)
    # Validate that low <= high for non-null bounds (CQL §2.17)
    if low is not None and high is not None:
        parsed_low = _parse_interval_bound(low)
        parsed_high = _parse_interval_bound(high)
        if parsed_low is not None and parsed_high is not None:
            try:
                pl, ph = _normalize_for_compare(parsed_low, parsed_high)
                if pl > ph:
                    raise ValueError(
                        f"Invalid Interval - the ending boundary must be greater "
                        f"than or equal to the starting boundary: [{low}, {high}]"
                    )
                if pl == ph and not (lowClosed and highClosed):
                    raise ValueError(
                        f"Invalid Interval - the ending boundary must be greater "
                        f"than or equal to the starting boundary: [{low}, {high}]"
                    )
            except TypeError:
                pass  # incomparable types — let downstream handle
    import json
    return json.dumps({
        "low": _unwrap_bound_for_json(low),
        "high": _unwrap_bound_for_json(high),
        "lowClosed": lowClosed,
        "highClosed": highClosed
    })


def intervalIntersect(interval1: str | None, interval2: str | None) -> str | None:
    """Compute the intersection of two intervals (CQL §19.15).

    Returns the interval where both intervals overlap, or NULL if they
    don't overlap.  Uses _normalize_for_compare for type-safe comparison.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if not iv1 or not iv2:
        return None

    # Also parse raw JSON to preserve original string representations
    import json as _json
    try:
        raw1 = orjson.loads(interval1) if interval1 else {}
        raw2 = orjson.loads(interval2) if interval2 else {}
    except Exception as e:
        _logger.debug("Unexpected error in UDF intervalIntersect JSON parse: %s", e)
        return None
    # Use parser-normalized raw bounds so discrete open endpoints compare and
    # serialize through their effective CQL Start/End values.
    raw1_low = iv1.get("low_raw")
    raw1_high = iv1.get("high_raw")
    raw2_low = iv2.get("low_raw")
    raw2_high = iv2.get("high_raw")
    raw1_low = None if raw1_low == "__null__" else raw1_low
    raw1_high = None if raw1_high == "__null__" else raw1_high
    raw2_low = None if raw2_low == "__null__" else raw2_low
    raw2_high = None if raw2_high == "__null__" else raw2_high

    # Find the greater of the two lows
    if iv1["low"] is None and iv2["low"] is None:
        new_low_raw = None
        new_low_closed = iv1["low_closed"] and iv2["low_closed"]
    elif iv1["low"] is None:
        if iv1["low_closed"]:
            # Closed null low is unbounded below; the finite low wins.
            new_low_raw = raw2_low
            new_low_closed = iv2["low_closed"]
        else:
            # Open null low is an unknown effective start; preserve it.
            new_low_raw = raw1_low
            new_low_closed = iv1["low_closed"]
    elif iv2["low"] is None:
        if iv2["low_closed"]:
            new_low_raw = raw1_low
            new_low_closed = iv1["low_closed"]
        else:
            new_low_raw = raw2_low
            new_low_closed = iv2["low_closed"]
    else:
        # CQL §9.3 / §19.15: incompatible quantity dimensions must yield NULL.
        # Use _compare_interval_values (not _normalize_for_compare) so pint
        # DimensionalityError / non-orderable dict bounds propagate to NULL
        # instead of raising TypeError on `>` / `<`.
        low_cmp = _compare_interval_values(iv1["low"], iv2["low"])
        if low_cmp is None:
            return None
        if low_cmp > 0:
            new_low_raw = raw1_low
            new_low_closed = iv1["low_closed"]
        elif low_cmp < 0:
            new_low_raw = raw2_low
            new_low_closed = iv2["low_closed"]
        else:
            new_low_raw = raw1_low
            new_low_closed = iv1["low_closed"] and iv2["low_closed"]

    # Find the lesser of the two highs
    if iv1["high"] is None and iv2["high"] is None:
        new_high_raw = None
        new_high_closed = iv1["high_closed"] and iv2["high_closed"]
    elif iv1["high"] is None:
        if iv1["high_closed"]:
            # Closed null high is unbounded above; the finite high wins.
            new_high_raw = raw2_high
            new_high_closed = iv2["high_closed"]
        else:
            # Open null high has no effective end; preserve the unknown bound.
            new_high_raw = raw1_high
            new_high_closed = iv1["high_closed"]
    elif iv2["high"] is None:
        if iv2["high_closed"]:
            new_high_raw = raw1_high
            new_high_closed = iv1["high_closed"]
        else:
            new_high_raw = raw2_high
            new_high_closed = iv2["high_closed"]
    else:
        # See low_cmp note: route through _compare_interval_values so
        # incompatible quantity dimensions return NULL instead of crashing.
        high_cmp = _compare_interval_values(iv1["high"], iv2["high"])
        if high_cmp is None:
            return None
        if high_cmp < 0:
            new_high_raw = raw1_high
            new_high_closed = iv1["high_closed"]
        elif high_cmp > 0:
            new_high_raw = raw2_high
            new_high_closed = iv2["high_closed"]
        else:
            new_high_raw = raw1_high
            new_high_closed = iv1["high_closed"] and iv2["high_closed"]

    # Check if result is valid (non-empty) using parsed values for comparison
    new_low_parsed = _parse_interval_bound(new_low_raw)
    new_high_parsed = _parse_interval_bound(new_high_raw)
    if new_low_parsed is not None and new_high_parsed is not None:
        valid_cmp = _compare_interval_values(new_low_parsed, new_high_parsed)
        if valid_cmp is None:
            return None
        if valid_cmp > 0:
            return None
        if valid_cmp == 0 and not (new_low_closed and new_high_closed):
            return None

    return _json.dumps({
        "low": _unwrap_bound_for_json(new_low_raw),
        "high": _unwrap_bound_for_json(new_high_raw),
        "lowClosed": new_low_closed,
        "highClosed": new_high_closed,
    })


def intervalUnion(interval1: str | None, interval2: str | None) -> str | None:
    """Compute the union of two intervals (CQL §19.31).

    If the intervals overlap or meet, returns their union.
    If they do not overlap or meet, returns NULL.
    """
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if not iv1 or not iv2:
        return None

    import json as _json

    # Determine whether intervals overlap or meet.
    # Two intervals overlap/meet if max(low) <= min(high) (considering closedness).
    # Also handle null bounds (unbounded).
    def _effective_low(iv):
        return iv["low"]

    def _effective_high(iv):
        return iv["high"]

    # Check overlap or adjacency using successor/predecessor for meets.
    overlap = False

    low1 = _effective_low(iv1)
    high1 = _effective_high(iv1)
    low2 = _effective_low(iv2)
    high2 = _effective_high(iv2)

    # If either interval has unbounded side towards the other, they overlap.
    # iv1.high is None (unbounded above) → overlaps with iv2 regardless of iv2's low
    # iv2.low is None (unbounded below) → overlaps with iv1 regardless of iv1's high
    if high1 is None or low2 is None or low1 is None or high2 is None:
        overlap = True
    else:
        # Both intervals have finite bounds.
        # They overlap if iv1.high >= iv2.low and iv2.high >= iv1.low.
        try:
            h1, l2 = _normalize_for_compare(high1, low2)
            h2, l1 = _normalize_for_compare(high2, low1)

            # Check if iv1 is entirely before iv2
            if h1 < l2:
                # Before concluding no overlap, check for adjacency (meets)
                # via successor: if successor(iv1.high) == iv2.low, they meet
                try:
                    succ = _successor_for_bound(high1, iv1.get("high_raw"))
                    if succ is not None:
                        s, l2n = _normalize_for_compare(succ, low2)
                        if s == l2n:
                            overlap = True
                except Exception as e:
                    _logger.debug("Unexpected error in UDF union successor check: %s", e)
                if not overlap:
                    # Also check reverse direction
                    pass
            elif h1 > l2:
                # iv1.high > iv2.low → must also check iv2.high >= iv1.low
                if h2 < l1:
                    # Check successor for reverse adjacency
                    try:
                        succ = _successor_for_bound(high2, iv2.get("high_raw"))
                        if succ is not None:
                            s, l1n = _normalize_for_compare(succ, low1)
                            if s == l1n:
                                overlap = True
                    except Exception as e:
                        _logger.debug("Unexpected error in UDF union reverse successor check: %s", e)
                else:
                    overlap = True
            else:
                # h1 == l2: overlap only if at least one side is closed
                if iv1["high_closed"] or iv2["low_closed"]:
                    overlap = True
                else:
                    # Check for adjacency (meets): successor(iv1.high) == iv2.low
                    # For integer types, successor is +1
                    try:
                        succ = _successor_for_bound(high1, iv1.get("high_raw"))
                        s, l2n = _normalize_for_compare(succ, low2)
                        if s == l2n:
                            overlap = True
                    except Exception as e:
                        _logger.debug("Unexpected error in UDF union adjacency check: %s", e)

            # Also check the reverse direction if not yet overlapping
            if not overlap and h2 == l1:
                if iv2["high_closed"] or iv1["low_closed"]:
                    overlap = True
                else:
                    try:
                        succ = _successor_for_bound(high2, iv2.get("high_raw"))
                        s, l1n = _normalize_for_compare(succ, low1)
                        if s == l1n:
                            overlap = True
                    except Exception as e:
                        _logger.debug("Unexpected error in UDF union reverse adjacency check: %s", e)
        except Exception as e:
            _logger.debug("Unexpected error in UDF intervalUnion overlap detection: %s", e)
            return None

    if not overlap:
        return None

    # Compute the union from effective Start/End boundaries. _parse_interval()
    # normalizes finite open bounds to equivalent closed effective bounds.
    raw1_low = iv1.get("low_raw")
    raw1_high = iv1.get("high_raw")
    raw2_low = iv2.get("low_raw")
    raw2_high = iv2.get("high_raw")

    # Min of lows
    if low1 is None:
        new_low_raw = raw1_low
        new_low_closed = iv1["low_closed"]
    elif low2 is None:
        new_low_raw = raw2_low
        new_low_closed = iv2["low_closed"]
    else:
        l1n, l2n = _normalize_for_compare(low1, low2)
        if l1n < l2n:
            new_low_raw = raw1_low
            new_low_closed = iv1["low_closed"]
        elif l2n < l1n:
            new_low_raw = raw2_low
            new_low_closed = iv2["low_closed"]
        else:
            new_low_raw = raw1_low
            new_low_closed = iv1["low_closed"] or iv2["low_closed"]

    # Max of highs
    if high1 is None:
        new_high_raw = raw1_high
        new_high_closed = iv1["high_closed"]
    elif high2 is None:
        new_high_raw = raw2_high
        new_high_closed = iv2["high_closed"]
    else:
        h1n, h2n = _normalize_for_compare(high1, high2)
        if h1n > h2n:
            new_high_raw = raw1_high
            new_high_closed = iv1["high_closed"]
        elif h2n > h1n:
            new_high_raw = raw2_high
            new_high_closed = iv2["high_closed"]
        else:
            new_high_raw = raw1_high
            new_high_closed = iv1["high_closed"] or iv2["high_closed"]

    return _json.dumps({
        "low": _unwrap_bound_for_json(new_low_raw),
        "high": _unwrap_bound_for_json(new_high_raw),
        "lowClosed": new_low_closed,
        "highClosed": new_high_closed,
    })


def intervalExcept(interval1: str | None, interval2: str | None) -> str | None:
    """CQL §19.12: Compute the set difference of two intervals.

    Returns the portion of interval1 not in interval2.
    If they don't overlap, returns interval1.
    If interval2 completely contains interval1, returns null.
    """
    import json as _json
    iv1 = _parse_interval(interval1)
    iv2 = _parse_interval(interval2)
    if not iv1:
        return None
    if not iv2:
        return interval1

    low1 = iv1["low"]
    high1 = iv1["high"]
    low2 = iv2["low"]
    high2 = iv2["high"]

    # CQL §9.3 / §19.12: incompatible quantity dimensions must yield NULL.
    # The downstream _normalize_for_compare path returns the original dicts
    # when pint raises DimensionalityError, which then crashes on `<` / `>`.
    # Short-circuit any cross-bound comparison that would be non-orderable.
    for a, b in (
        (low1, low2),
        (low1, high2),
        (high1, low2),
        (high1, high2),
    ):
        if a is None or b is None:
            continue
        if _compare_interval_values(a, b) is None:
            return None

    # Check if intervals overlap
    overlap = False
    if (low1 is None or high2 is None) and (high1 is None or low2 is None):
        overlap = True
    elif low1 is None or high2 is None:
        # iv1 starts at -∞ or iv2 ends at +∞
        if low2 is not None and high1 is not None:
            l2, h1 = _normalize_for_compare(low2, high1)
            overlap = l2 <= h1
        else:
            overlap = True
    elif high1 is None or low2 is None:
        if low1 is not None and high2 is not None:
            l1, h2 = _normalize_for_compare(low1, high2)
            overlap = l1 <= h2
        else:
            overlap = True
    else:
        h1, l2 = _normalize_for_compare(high1, low2)
        l1, h2 = _normalize_for_compare(low1, high2)
        if h1 < l2 or h2 < l1:
            overlap = False
        elif h1 == l2 and not (iv1["high_closed"] and iv2["low_closed"]):
            overlap = False
        elif h2 == l1 and not (iv2["high_closed"] and iv1["low_closed"]):
            overlap = False
        else:
            overlap = True

    if not overlap:
        return interval1

    # Parse raw JSON for output
    try:
        raw1 = orjson.loads(interval1) if interval1 else {}
        raw2 = orjson.loads(interval2) if interval2 else {}
    except Exception as e:
        _logger.debug("Unexpected error in UDF intervalExcept JSON parse: %s", e)
        return None
    raw1_low = raw1.get("low") or raw1.get("start")
    raw1_high = raw1.get("high") or raw1.get("end")
    raw2_low = raw2.get("low") or raw2.get("start")
    raw2_high = raw2.get("high") or raw2.get("end")

    # Check if iv2 completely contains iv1 → result is null
    # iv2 contains iv1 if iv2.low <= iv1.low and iv2.high >= iv1.high
    iv2_contains_iv1 = True
    if low1 is not None and low2 is not None:
        l1n, l2n = _normalize_for_compare(low1, low2)
        if l2n > l1n:
            iv2_contains_iv1 = False
        elif l2n == l1n and not iv2["low_closed"] and iv1["low_closed"]:
            iv2_contains_iv1 = False
    elif low2 is not None and low1 is None:
        iv2_contains_iv1 = False
    if high1 is not None and high2 is not None:
        h1n, h2n = _normalize_for_compare(high1, high2)
        if h2n < h1n:
            iv2_contains_iv1 = False
        elif h2n == h1n and not iv2["high_closed"] and iv1["high_closed"]:
            iv2_contains_iv1 = False
    elif high2 is not None and high1 is None:
        iv2_contains_iv1 = False

    if iv2_contains_iv1:
        return None

    # iv2 partially overlaps iv1 — determine which portion of iv1 remains.
    # If iv2.low > iv1.low AND iv2.high < iv1.high → iv2 splits iv1 → null
    # If iv2.low > iv1.low (only) → left portion: [iv1.low, predecessor(iv2.low)]
    # If iv2.high < iv1.high (only) → right portion: [successor(iv2.high), iv1.high]
    has_left = False
    has_right = False
    if low2 is not None and low1 is not None:
        l1n, l2n = _normalize_for_compare(low1, low2)
        if l2n > l1n:
            has_left = True
    elif low2 is not None and low1 is None:
        has_left = True  # iv1 starts at -∞, so iv2.low is always > iv1.low
    if high2 is not None and high1 is not None:
        h1n, h2n = _normalize_for_compare(high1, high2)
        if h2n < h1n:
            has_right = True
    elif high2 is not None and high1 is None:
        has_right = True  # iv1 ends at +∞, so iv2.high is always < iv1.high

    # CQL except returns only one contiguous interval; if iv2 splits iv1, return null.
    if has_left and has_right:
        return None

    if has_left:
        new_high_raw = raw2_low
        new_high_closed = not iv2["low_closed"]
        new_high_raw, new_high_closed = _normalize_bound_for_output(
            new_high_raw, new_high_closed, is_high=True, parsed=low2)
        return _json.dumps({
            "low": _unwrap_bound_for_json(raw1_low),
            "high": _unwrap_bound_for_json(new_high_raw),
            "lowClosed": iv1["low_closed"],
            "highClosed": new_high_closed,
        })

    if has_right:
        new_low_raw = raw2_high
        new_low_closed = not iv2["high_closed"]
        new_low_raw, new_low_closed = _normalize_bound_for_output(
            new_low_raw, new_low_closed, is_high=False, parsed=high2)
        return _json.dumps({
            "low": _unwrap_bound_for_json(new_low_raw),
            "high": _unwrap_bound_for_json(raw1_high),
            "lowClosed": new_low_closed,
            "highClosed": iv1["high_closed"],
        })

    return None


def _parse_collapse_per(per_json: Any) -> Any:
    """Parse the Collapse ``per`` quantity JSON into (value, unit).

    Returns None when per is null (default per semantics: no extension).
    Returns "INVALID" when per is present but unparseable or non-positive
    in a way that cannot drive merge semantics (→ SQL NULL result).
    """
    if per_json is None:
        return None
    try:
        payload = orjson.loads(per_json) if isinstance(per_json, str) else per_json
    except (JSONDecodeError, TypeError, ValueError):
        return "INVALID"
    if not isinstance(payload, dict):
        return "INVALID"
    value = payload.get("value")
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "INVALID"
    if value < 0:
        return "INVALID"
    unit = payload.get("unit") or payload.get("code") or ""
    return (float(value), str(unit))


# Whole days in one sub-day unit: a sub-day collapse per on a Date-precision
# bound is restated in days (24 hours = 1 day).
_SUB_DAY_PER_IN_DAYS = {
    "hour": 24, "hours": 24, "h": 24,
    "minute": 24 * 60, "minutes": 24 * 60, "min": 24 * 60,
    "second": 24 * 3600, "seconds": 24 * 3600, "s": 24 * 3600,
    "millisecond": 24 * 3600 * 1000, "milliseconds": 24 * 3600 * 1000, "ms": 24 * 3600 * 1000,
}


def _extend_bound_by_per(iv: dict, per_ext: tuple) -> tuple | str | None:
    """Extend an interval's high bound by the Collapse per quantity.

    Returns ``(extended_value, extended_raw)`` for the merge-window decision,
    the sentinel ``"PRECISION_MEETS"`` for a temporal per of exactly 0 or 1
    unit (per reference CollapseEvaluator, the interval is NOT extended but the
    overlaps/meets decision runs at the per-unit precision), or ``None`` when no
    extension applies:

    * a per whose unit is not the bound's kind (a temporal per on a Quantity or
      numeric bound, a non-temporal per on a Date/DateTime bound, the unitless
      ``'1'`` on a Quantity bound);
    * a temporal per VALUE the date engine does not support (the zero probe
      answers None too);
    * a sub-day per on a Date bound that is shorter than a day (48 hours is
      restated as 2 days; 6 hours as none);
    * a per of value 0 on a numeric bound, or a numeric bound that is not a
      whole number beside an integral per.

    An extension past the type maximum (year 0001..9999, CQL 1.5 §1.6/§1.7) is
    CLAMPED to it: the window is ``[low, high + per]`` (§9.1 Collapse) and every
    point of the type lies within ``per`` of such a high bound. The native
    ``extend_high`` (``MaxCqlDateTimeLike``) answers the same point.
    """
    per_value, per_unit = per_ext
    high = iv["high"]
    if high is None:
        return None
    unit_l = per_unit.strip().lower()
    is_temporal_unit = unit_l in {
        "year", "years", "a", "month", "months", "mo", "week", "weeks", "wk",
        "day", "days", "d", "hour", "hours", "h", "minute", "minutes", "min",
        "second", "seconds", "s", "millisecond", "milliseconds", "ms",
    }
    if isinstance(high, (date, datetime)):
        # Temporal per with value 1 (or 0): no extension — the merge
        # decision runs at the per-unit precision (reference
        # CollapseEvaluator: applyPer = interval unchanged, precision =
        # per.unit). Weeks have no native comparison precision, so they
        # extend numerically by 7 days per unit instead.
        if not is_temporal_unit:
            return None
        if per_value in (0.0, 1.0):
            if unit_l in ("week", "weeks", "wk"):
                return _extend_bound_by_per(
                    iv, (7.0 * (per_value if per_value else 1.0), "days")
                )
            return "PRECISION_MEETS"
        from .datetime import (
            _format_result_at_input_precision,
            _is_supported_date_quantity_value,
            dateAddQuantity,
        )
        raw = iv.get("high_raw")
        raw_str = str(raw) if raw is not None else str(high)
        # The window size is stated in the per VALUE: a value past the
        # supported cap cannot be applied at all, so no extension applies
        # (the bound is kept apart; the same check as the native extend_high,
        # before any range arithmetic).
        if not _is_supported_date_quantity_value(per_value, unit_l):
            return None
        # CQL 1.5 §9.1: for Date-valued intervals the per must carry a
        # temporal unit, and it partitions the Date value-space in units of
        # size `per`; a sub-day per is that many whole days (48 hours = 2
        # days), as the Add scalars convert a finer unit to the input
        # precision. The Date Add scalar rejects sub-day units (§8.1), so
        # restate the per in days before it runs.
        if "T" not in raw_str and unit_l in _SUB_DAY_PER_IN_DAYS:
            per_value = int(int(per_value) / _SUB_DAY_PER_IN_DAYS[unit_l])
            if per_value == 0:
                return None
            per_unit = "days"
        per_json_text = orjson.dumps(
            {"value": per_value, "unit": per_unit}
        ).decode("utf-8")
        extended_raw = dateAddQuantity(raw_str, per_json_text)
        if extended_raw is None:
            # dateAddQuantity answers None for an unsupported operand too, and
            # only an unsupported operand means "no extension". Adding ZERO of
            # the same unit passes every operand check and never leaves the
            # range, so a None probe is the unsupported case.
            zero_per = orjson.dumps({"value": 0, "unit": per_unit}).decode("utf-8")
            if dateAddQuantity(raw_str, zero_per) is None:
                return None
            # The extension left the Date/DateTime range (CQL 1.5 §1.6/§1.7
            # ... @9999-12-31T23:59:59.999). The merge window is [low,
            # high + per] (§9.1 Collapse): every point of the type lies
            # within `per` of such a high bound, so the window stops at the
            # range maximum - it is neither an error nor the unextended
            # bound, which would keep @9999-12-29 and @9999-12-31 apart
            # under a 3-day per. The native extend_high answers the same
            # point (MaxCqlDateTimeLike).
            maximum = datetime(9999, 12, 31, 23, 59, 59, 999000)
            extended_raw = _format_result_at_input_precision(maximum, raw_str)
        extended_val = _parse_interval_bound(extended_raw)
        if extended_val is None:
            return None
        return (extended_val, extended_raw)
    if _is_quantity_bound(high):
        if is_temporal_unit or unit_l in ("", "1"):
            return None
        numeric = _quantity_numeric(high)
        if numeric is None:
            return None
        extended = _quantity_bound_with_numeric(high, numeric + per_value)
        return (extended, None)
    # Numeric bounds (int/float): per must use the default unit '1'
    if is_temporal_unit:
        return None
    if per_value == 0.0:
        return None
    if isinstance(high, int) and float(per_value).is_integer():
        return (high + int(per_value), None)
    return (high + per_value, None)


_TEMPORAL_UNIT_TRUNC_LEN = {
    "year": 4, "years": 4, "a": 4,
    "month": 7, "months": 7, "mo": 7,
    "week": 10, "weeks": 10, "wk": 10,
    "day": 10, "days": 10, "d": 10,
    "hour": 13, "hours": 13, "h": 13,
    "minute": 16, "minutes": 16, "min": 16,
    "second": 19, "seconds": 19, "s": 19,
}


def _temporal_precision_meets_or_overlaps(
    high_bound: Any, low_bound: Any, unit: str
) -> bool | None:
    """Collapse per 0/1 merge decision at the per-unit precision.

    Reference CollapseEvaluator keeps the interval unextended for a
    temporal per of 0 or 1 but passes ``precision = per.unit`` to the
    Overlaps/Meets evaluators. Equivalent formulation: truncate both
    bounds to the per-unit precision; the intervals overlap-or-meet iff
    the truncated low is <= the successor (at that precision) of the
    truncated high. Returns None when the bounds are not comparable
    temporal strings (caller should not merge).
    """
    n = _TEMPORAL_UNIT_TRUNC_LEN.get(str(unit).strip().lower())
    if n is None:
        return None

    def _iso(bound: Any) -> str | None:
        if bound is None:
            return None
        s = str(bound).strip().replace(" ", "T")
        if s.startswith("T") or len(s) < 4:
            return None
        # Reject timezone-suffixed values: naive prefix truncation is
        # unsafe across offsets.
        core = s[10:] if len(s) > 10 else ""
        if any(c in core for c in ("+", "Z", "z")):
            return None
        return s

    h = _iso(high_bound)
    l = _iso(low_bound)
    if h is None or l is None:
        return None
    h_t = h[:n]
    l_t = l[:n]
    if len(h) < n or len(l) < n:
        # A bound coarser than the requested precision: reference
        # comparisons at a precision finer than a boundary are
        # uncertain — do not merge on uncertain data.
        return None
    unit_l = str(unit).strip().lower()
    if unit_l in ("year", "years", "a"):
        # The year successor of the type maximum (@9999) lies beyond every
        # representable point, exactly like the day-or-finer one below: the
        # window reaches the range maximum and the intervals merge (native
        # TemporalPrecisionMeetsOrOverlaps answers the same; QA-D03-004).
        if int(h_t) >= 9999:
            return True
        succ = f"{int(h_t) + 1:04d}"
    elif unit_l in ("month", "months", "mo"):
        y, m = int(h_t[:4]), int(h_t[5:7])
        m += 1
        if m > 12:
            y, m = y + 1, 1
        if y > 9999:
            return True
        succ = f"{y:04d}-{m:02d}"
    else:
        # day/week/hour/minute/second successor at the truncated
        # precision: convert to the parsed precision just coarser and
        # use the datetime successor.
        try:
            if unit_l in ("day", "days", "d", "week", "weeks", "wk"):
                base = date.fromisoformat(h_t)
                succ = (base + timedelta(days=1)).isoformat()
            elif unit_l in ("hour", "hours", "h"):
                base = datetime.fromisoformat(h_t)
                succ = (base + timedelta(hours=1)).isoformat()
            elif unit_l in ("minute", "minutes", "min"):
                base = datetime.fromisoformat(h_t)
                succ = (base + timedelta(minutes=1)).isoformat()
            else:
                base = datetime.fromisoformat(h_t)
                succ = (base + timedelta(seconds=1)).isoformat()
        except OverflowError:
            # The successor of the type maximum (CQL 1.5 §1.6/§1.7) lies
            # beyond every representable point, so no later low can fail
            # `low <= successor`: the window reaches the range maximum and
            # the intervals merge (native TemporalPrecisionMeetsOrOverlaps is
            # pure arithmetic and answers the same).
            return True
        except ValueError:
            return None
    return l_t <= succ[:n]


def _period_dict_to_interval(item: dict) -> Optional[dict]:
    """Parse an interval-shaped OR period-shaped dict into a collapse entry.

    Interval shape: {low, high, lowClosed, highClosed}. Period shape:
    {start, end}. Missing sides follow the asymmetric FHIR Period doctrine:
    a missing START is UNKNOWN (open null bound → ``start of`` is null, so
    Min/Max ignore it) while a missing END is ONGOING (closed null bound →
    the point-type maximum, so ``overlaps`` stays determined). See the
    inline comment for the fixture that pins each side.

    Delegates to :func:`_parse_interval` so the standard bound normalization
    (discrete open→closed, quantity/time detection) stays in one place.
    """
    is_period_shape = "low" not in item and "high" not in item
    if is_period_shape:
        low_val = item.get("start")
        high_val = item.get("end")
        payload: dict = {}
        if low_val is not None:
            payload["low"] = low_val
        if high_val is not None:
            payload["high"] = high_val
        # FHIR Period semantics for a MISSING side:
        #   * missing END  -> the period is ONGOING: unbounded high. Keep the
        #     CLOSED null bound so `end of` yields the point-type maximum and
        #     `overlaps` is determined (CMS145 active-beta-blocker intervals).
        #   * missing START -> the start is UNKNOWN: represent it as an OPEN
        #     null bound so `start of` is null and Min/Max ignore it instead of
        #     picking up the 0001-01-01 sentinel (CMS645 eeea0041).
        payload["lowClosed"] = item.get("lowClosed", True) if low_val is not None else False
        payload["highClosed"] = item.get("highClosed", True) if high_val is not None else True
        item = payload
    return _parse_interval(orjson.dumps(item).decode())


_INTERVAL_BOUND_KEYS = ("low", "high", "start", "end")


def _collapse_cmp(a: Any, b: Any) -> int:
    """Ordering used by ``collapse`` to sort and to merge intervals.

    A temporal pair compares as its point type does (``_t_cmp``): instants
    when either carries an offset (CQL 1.5 §9 Collapse merges intervals that
    "either overlap or meet", and meets is decided by the DateTime
    comparison), otherwise at the shared precision.  An UNCERTAIN pair
    (equal down to the coarser precision) keeps its authored order, as the
    sort always did.  Every other point type compares as before
    (``_normalize_for_compare``).
    """
    def _as_text(value: Any) -> Any:
        # A stepped Date/DateTime bound is a datetime object; the engine's
        # own ISO text of it (offset included) lets the temporal comparison
        # read it beside the authored text of the other bound.
        return value.isoformat() if isinstance(value, (date, datetime)) else value

    a_text, b_text = _as_text(a), _as_text(b)
    if isinstance(a_text, str) and isinstance(b_text, str) and _is_temporal_string(a_text) and _is_temporal_string(b_text):
        cmp = _t_cmp(a_text, b_text)
        return 0 if cmp is None else cmp
    left, right = _normalize_for_compare(a, b)
    try:
        if left < right:
            return -1
        if left > right:
            return 1
    except TypeError:
        return 0
    return 0


def collapse_intervals(intervals_json: str | None, per_json: Any = None) -> str | None:
    """Collapse a list of intervals into non-overlapping, merged intervals.

    In CQL, ``collapse`` merges overlapping or adjacent intervals into a
    minimal set of disjoint intervals. With ``per`` (CQL 1.5 §9), each
    interval's end is extended by ``per`` for the merge decision only;
    output intervals keep their original boundaries.

    Args:
        intervals_json: JSON array of interval objects, each with
            ``low``, ``high``, ``lowClosed``, ``highClosed`` keys.
        per_json: optional quantity JSON for the per argument.

    Returns:
        JSON array of collapsed interval objects, or None on invalid input.
    """
    import json as _json

    per_ext = _parse_collapse_per(per_json)
    if per_ext == "INVALID":
        return None
    if not intervals_json:
        return None
    try:
        raw_list = orjson.loads(intervals_json)
    except JSONDecodeError as e:
        _logger.warning("collapse_intervals JSON parse failed: %s", e)
        return None
    if isinstance(raw_list, dict):
        # Single-interval transport: query-define value columns can carry one
        # interval object (not wrapped in an array) when the patient has a
        # single element — the translator's scalar/list duality guard
        # (`ends_with(typeof(x), '[]')`) only converts list-typed values.
        # Collapse of a single interval is the interval itself.
        raw_list = [raw_list]
    if not isinstance(raw_list, list):
        return None
    if len(raw_list) == 0:
        return "[]"

    # Detect input type for output formatting
    input_type = "numeric"  # default
    quantity_unit = None
    for item in raw_list:
        # Parse string items (JSON-encoded intervals) into dicts for detection
        check_item = item
        if isinstance(item, str):
            try:
                check_item = orjson.loads(item)
            except (JSONDecodeError, TypeError, ValueError):
                continue
        if isinstance(check_item, dict):
            low_val = check_item.get("low") if "low" in check_item else check_item.get("start")
            high_val = check_item.get("high") if "high" in check_item else check_item.get("end")
            for bv in (low_val, high_val):
                if isinstance(bv, str):
                    bv_s = bv.strip()
                    if bv_s.startswith('{') and '"value"' in bv_s:
                        try:
                            q = orjson.loads(bv_s)
                            if isinstance(q, dict) and "value" in q:
                                input_type = "quantity"
                                quantity_unit = q.get("unit") or q.get("code")
                        except (JSONDecodeError, TypeError, ValueError):
                            pass
                    elif ':' in bv_s and '-' not in bv_s and not bv_s.startswith('{'):
                        input_type = "time"
                    elif _is_day_precision_datetime_string(bv_s):
                        input_type = "datetime_day"
            if input_type != "numeric":
                break

    parsed = []
    for item in raw_list:
        if isinstance(item, str):
            # Period-shaped JSON strings ({"start":...}/{"end":...}) with a
            # missing side are VALID one-sided intervals — route them through
            # the period parser so the missing side keeps the asymmetric
            # semantics instead of being dropped (CMS645 end-only dosage
            # bounds were previously discarded entirely).
            try:
                decoded = orjson.loads(item)
            except (JSONDecodeError, TypeError, ValueError):
                decoded = None
            if isinstance(decoded, dict) and "low" not in decoded and "high" not in decoded:
                iv = _period_dict_to_interval(decoded)
            else:
                iv = _parse_interval(item)
        elif isinstance(item, dict) and any(key in item for key in _INTERVAL_BOUND_KEYS):
            iv = _period_dict_to_interval(item)
        else:
            iv = None
        # Keep every interval VALUE, one-sided and unbounded alike: a missing
        # FHIR Period side is a VALID unknown bound (CMS645), and
        # ``Interval[null, null]`` is the whole point-type range, which
        # collapse returns as the one interval that "completely covers the
        # ranges present in the given list" (CQL 1.5 §9.3; QA-D22-008 - it
        # used to be dropped, taking the covering interval with it).  Only a
        # null ELEMENT is excluded: "If the list of intervals contains
        # nulls, they will be excluded from the resulting list."
        if iv is not None:
            parsed.append(iv)

    if not parsed:
        return "[]"

    from functools import cmp_to_key

    def _bound_text(iv: dict, side: str):
        """A bound's AUTHORED text when it is temporal, else its parsed value."""
        value = iv.get(side)
        raw = _interval_bound(iv, side, f"{side}_raw")
        return raw if value is not None and raw is not None else value

    def _compare_lows(left_iv, right_iv) -> int:
        left_low = _bound_text(left_iv, "low")
        right_low = _bound_text(right_iv, "low")
        if left_low is None and right_low is None:
            return 0
        if left_low is None:
            return -1
        if right_low is None:
            return 1
        return _collapse_cmp(left_low, right_low)

    parsed.sort(key=cmp_to_key(_compare_lows))

    merged: list[dict] = [parsed[0]]
    for current in parsed[1:]:
        last = merged[-1]
        if last["high"] is None:
            continue
        if current["low"] is None:
            current_extends = current["high"] is None
            if not current_extends and last["high"] is not None:
                current_extends = _collapse_cmp(
                    _bound_text(current, "high"), _bound_text(last, "high")
                ) >= 0
            if current_extends:
                last["high"] = current["high"]
                last["high_closed"] = current.get("high_closed", True)
                last["high_raw"] = current.get("high_raw")
            continue
        # CQL 1.5 §9 Collapse(argument, per): the per argument widens the
        # merge window — each interval's end is extended by `per` for the
        # overlap/meets decision only; the output intervals keep their
        # ORIGINAL boundaries (reference CollapseEvaluator.
        # getIntervalWithPerApplied). Temporal per with value 1 (or 0)
        # performs precision-based meets/overlaps instead of extension.
        adj_value, adj_raw = last["high"], last.get("high_raw")
        precision_unit = None
        if per_ext is not None:
            extended = _extend_bound_by_per(last, per_ext)
            if extended == "PRECISION_MEETS":
                precision_unit = per_ext[1]
            elif extended is not None:
                adj_value, adj_raw = extended
        if precision_unit is not None:
            cur_raw = current.get("low_raw")
            cur_raw = cur_raw if cur_raw is not None else current["low"]
            adjacent_or_overlap = bool(
                _temporal_precision_meets_or_overlaps(
                    adj_raw if adj_raw is not None else adj_value,
                    cur_raw,
                    precision_unit,
                )
            )
        else:
            succ_high = _successor_for_bound(adj_value, adj_raw)
            if succ_high is not None:
                adjacent_or_overlap = _collapse_cmp(succ_high, _bound_text(current, "low")) >= 0
            else:
                adjacent_or_overlap = _collapse_cmp(adj_value, _bound_text(current, "low")) >= 0
        if adjacent_or_overlap:
            if current["high"] is None:
                last["high"] = None
                last["high_closed"] = current.get("high_closed", True)
                last["high_raw"] = current.get("high_raw")
            else:
                cmp_high = _collapse_cmp(_bound_text(current, "high"), _bound_text(last, "high"))
                if cmp_high > 0:
                    last["high"] = current["high"]
                    last["high_closed"] = current["high_closed"]
                    last["high_raw"] = current.get("high_raw")
                elif cmp_high == 0:
                    last["high_closed"] = last["high_closed"] or current["high_closed"]
        else:
            merged.append(current)

    def _format_bound(val, raw=None):
        """Format a bound value back to its original type representation."""
        if val is None:
            return None
        is_time_bound = input_type == "time" and isinstance(val, (int, float)) and not isinstance(val, bool)
        if (isinstance(val, (date, datetime)) or is_time_bound) and isinstance(raw, str):
            # Temporal bound: the AUTHORED text at the authored precision,
            # the way ``intervalFromBounds`` serializes a bound of that
            # point type and the native ``Interval::to_json`` round-trips it
            # (a TIMESTAMP-written bound is normalized to ISO 8601 with
            # ``.000`` exactly as ``intervalFromBounds`` does).  A length
            # whitelist used to exclude millisecond and offset spellings and
            # send them through ``str(datetime)`` (``2024-05-01
            # 23:59:59.500000``, a lost ``.000``, a ``T10:30`` widened to
            # ``T10:30:00.000``) (QA-D03-004).
            if _is_temporal_string(raw.strip()):
                return _normalize_timestamp_bound(raw.strip().replace(" ", "T")) if " " in raw.strip() else raw.strip()
            if is_time_bound:
                return _format_time_bound_for_raw(int(val), raw)
            return _format_bound_output(val)
        if isinstance(val, (date, datetime)):
            return _format_bound_output(val)
        if input_type == "time" and isinstance(val, (int, float)):
            ms = int(val)
            h = ms // 3600000
            m = (ms % 3600000) // 60000
            s = (ms % 60000) // 1000
            frac = ms % 1000
            return f"T{h:02d}:{m:02d}:{s:02d}.{frac:03d}"
        if _is_quantity_bound(val):
            try:
                return orjson.loads(val["__cql_quantity_json__"])
            except (JSONDecodeError, TypeError, ValueError):
                return val["__cql_quantity_json__"]
        if input_type == "quantity" and isinstance(val, (int, float)):
            return {"value": val, "unit": quantity_unit}
        if input_type == "datetime_day" and isinstance(val, datetime):
            return _format_day_precision_datetime(val)
        return str(val)

    result = []
    for iv in merged:
        result.append({
            "low": _format_bound(iv["low"], iv.get("low_raw")),
            "high": _format_bound(iv["high"], iv.get("high_raw")),
            "lowClosed": iv["low_closed"],
            "highClosed": iv["high_closed"],
        })
    return _json.dumps(result)


# ========================================
# expand (CQL §19.25)
# ========================================


def expand(interval_or_list, per: str | None = None) -> str | None:
    """Expand an interval or list of intervals into unit intervals.

    CQL §19.25: The expand operator returns the set of intervals of size per
    for all the ranges in the input. If per is null, a default step is used
    based on the point type of the interval.

    Args:
        interval_or_list: JSON interval string, JSON list of interval strings,
            or Python list of strings (from DuckDB VARCHAR[])
        per: Optional Quantity JSON with the step size, e.g. '{"value":1,"unit":"day"}'

    Returns:
        JSON list of unit interval strings
    """
    return _expand_impl(interval_or_list, per)


def expand1(interval_or_list) -> str | None:
    """1-arg overload of expand for DuckDB UDF registration."""
    return _expand_impl(interval_or_list, None)


def expand_points(interval_or_list, per: str | None = None) -> str | None:
    """Expand a single interval into a list of point values (CQL §19.25 single-interval overload)."""
    return _expand_points_impl(interval_or_list, per)


def expand_points1(interval_or_list) -> str | None:
    """1-arg overload of expand_points."""
    return _expand_points_impl(interval_or_list, None)


def _expand_points_impl(interval_or_list, per) -> str | None:
    """Expand and return only the starting points (not unit intervals).

    CQL §19.25: When given a single interval (not a list), expand returns
    the list of points starting at the lower bound, stepping by *per*.
    """
    raw = _expand_impl(interval_or_list, per)
    if raw is None or raw == "[]":
        return raw
    try:
        intervals = orjson.loads(raw)
    except Exception as e:
        _logger.debug("Unexpected error in UDF expand JSON parse: %s", e)
        return raw
    if not isinstance(intervals, list):
        return raw
    # Extract 'low' from each unit interval
    points = []
    for iv in intervals:
        if isinstance(iv, dict):
            val = iv.get("low") or iv.get("start")
            if val is not None:
                # CQL §19.10 Expand (interval overload) returns a list of
                # points at the per-precision. Temporal points (Date,
                # DateTime, Time) must remain strings — a year-precision date
                # like "2024" must NOT be coerced to integer 2024 (that would
                # change the type from Date to Integer). Only numeric
                # expansions should attempt int/float coercion.
                val_is_temporal = isinstance(val, str) and (
                    # Date / DateTime / Time shapes
                    re.match(r"^\d{4}(-\d{2}(-\d{2}(T\d{2}(:\d{2}(:\d{2}?)?)?)?)?)?$", val)
                    or val.startswith("T")
                )
                if not val_is_temporal:
                    # Try to preserve original numeric type
                    try:
                        ival = int(val)
                        if str(ival) == str(val):
                            points.append(ival)
                            continue
                    except (ValueError, TypeError):
                        pass
                    try:
                        fval = float(val)
                        points.append(fval)
                        continue
                    except (ValueError, TypeError):
                        pass
                points.append(val)
        else:
            points.append(iv)
    return orjson.dumps(points).decode("utf-8")


def _parse_expand_per(per):
    """Parse the per (step size) argument for expand."""
    if per is None:
        return None, None, True
    if not isinstance(per, str):
        return None, None, False
    per_stripped = per.strip()
    if not per_stripped.startswith('{'):
        return None, None, False
    try:
        q = orjson.loads(per_stripped)
    except (JSONDecodeError, TypeError, ValueError):
        return None, None, False
    if not isinstance(q, dict):
        return None, None, False
    raw_value = q.get("value")
    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
        return None, None, False
    step_value = float(raw_value)
    if not math.isfinite(step_value):
        return None, None, False
    # CQL 1.5 §Expand: the per "determines the size of the resulting
    # intervals" and its value "may be any valid positive decimal".  A zero
    # or negative value sizes no interval, so there is nothing to expand
    # into: the result is null on both engines (the native
    # ``ExpandTemporalInterval`` / ``ExpandIntervalUnits`` refuse a
    # non-positive step; Python used to emit a capped list of degenerate
    # intervals) (QA-D03-006).
    if step_value <= 0:
        return None, None, False
    step_unit = q.get("unit", "") or q.get("code", "") or ""
    return step_value, step_unit, True


_TEMPORAL_EXPAND_UNITS = {
    "year", "years", "a",
    "month", "months", "mo",
    "week", "weeks", "wk",
    "day", "days", "d",
    "hour", "hours", "h",
    "minute", "minutes", "min",
    "second", "seconds", "s",
    "millisecond", "milliseconds", "ms",
}


def _is_default_expand_unit(unit: str | None) -> bool:
    return unit is None or str(unit).strip().lower() in {"", "1"}


def _is_temporal_expand_unit(unit: str | None) -> bool:
    return str(unit or "").strip().lower() in _TEMPORAL_EXPAND_UNITS


def _expand_quantity(
    low,
    high,
    low_closed: bool,
    high_closed: bool,
    step_value,
    step_unit: str | None,
) -> list:
    low_json = _quantity_json(low)
    high_json = _quantity_json(high)
    if low_json is None or high_json is None:
        return []

    try:
        from .quantity import _parse_quantity, quantityConvert
        low_q = _parse_quantity(low_json)
        if not low_q or low_q.get("value") is None:
            return []
        target_unit = low_q.get("code") or low_q.get("unit") or "1"
        high_converted = quantityConvert(high_json, target_unit)
        high_q = _parse_quantity(high_converted) if high_converted else None
        if not high_q or high_q.get("value") is None:
            return []
        step = Decimal(str(step_value if step_value is not None else 0.00000001))
        if step_unit:
            step_json = orjson.dumps({
                "value": float(step),
                "unit": step_unit,
                "code": step_unit,
                "system": "http://unitsofmeasure.org",
            }).decode("utf-8")
            step_converted = quantityConvert(step_json, target_unit)
            step_q = _parse_quantity(step_converted) if step_converted else None
            if not step_q or step_q.get("value") is None:
                return []
            step = Decimal(str(step_q["value"]))
        if step <= 0:
            return []

        start = Decimal(str(low_q["value"]))
        end = Decimal(str(high_q["value"]))
        if not low_closed:
            start += Decimal("0.00000001")
        if not high_closed:
            end -= Decimal("0.00000001")
        if end < start:
            return []

        result = []
        current = start
        while current <= end:
            if len(result) >= EXPAND_MAX_POINTS:
                raise ExpandLimitError(_expand_limit_message(_expand_what(start, end, step, target_unit)))
            value = float(current)
            quantity = {
                "value": value,
                "unit": target_unit,
                "code": target_unit,
                "system": "http://unitsofmeasure.org",
            }
            result.append({
                "low": quantity,
                "high": dict(quantity),
                "lowClosed": True,
                "highClosed": True,
            })
            current += step
        return result
    except (ArithmeticError, JSONDecodeError, TypeError, ValueError):
        return []


def _expand_impl(interval_or_list, per) -> str | None:
    """Core expand implementation."""
    if interval_or_list is None:
        return None

    # Handle Python list from DuckDB VARCHAR[]
    if isinstance(interval_or_list, list):
        if len(interval_or_list) == 0:
            return "[]"
        # Filter out None entries
        items = [item for item in interval_or_list if item is not None]
        if not items:
            return "[]"
        # Parse step
        step_value, step_unit, valid_per = _parse_expand_per(per)
        if not valid_per:
            return None
        # Expand each interval
        result = []
        for item in items:
            if isinstance(item, str) and item.strip().startswith('{'):
                try:
                    parsed = orjson.loads(item.strip())
                    low_raw = parsed.get("low") or parsed.get("start")
                    high_raw = parsed.get("high") or parsed.get("end")
                    low_closed = parsed.get("lowClosed", True)
                    high_closed = parsed.get("highClosed", True)
                    if low_raw is None or high_raw is None:
                        continue
                    low_parsed = _parse_interval_bound(low_raw)
                    high_parsed = _parse_interval_bound(high_raw)
                    if low_parsed is None or high_parsed is None:
                        continue
                    expanded = _expand_single_interval(
                        low_raw, high_raw, low_parsed, high_parsed,
                        low_closed, high_closed, step_value, step_unit
                    )
                    if expanded is None:
                        return None
                    if expanded:
                        result.extend(expanded)
                        if len(result) > EXPAND_MAX_POINTS:
                            raise ExpandLimitError(_expand_limit_message(
                                f"expand of {len(items)} intervals"))
                except (JSONDecodeError, TypeError, ValueError):
                    pass
        return orjson.dumps(result).decode("utf-8") if result else "[]"

    if isinstance(interval_or_list, str):
        stripped = interval_or_list.strip()
    else:
        return None

    if not stripped:
        return None

    # Parse per (step size)
    step_value, step_unit, valid_per = _parse_expand_per(per)
    if not valid_per:
        return None

    # Parse input: could be a list of intervals or a single interval
    intervals = []
    try:
        parsed = orjson.loads(stripped)
    except (JSONDecodeError, TypeError, ValueError):
        return "[]"

    if isinstance(parsed, list):
        if len(parsed) == 0:
            return "[]"
        for item in parsed:
            if item is None:
                continue
            if isinstance(item, dict):
                intervals.append(item)
            elif isinstance(item, str):
                iv = _parse_interval(item)
                if iv:
                    intervals.append(iv)
    elif isinstance(parsed, dict):
        intervals.append(parsed)
    else:
        return "[]"

    if not intervals:
        return "[]"

    # CQL §19.10 Expand: an interval with null bounds (e.g.,
    # Interval[null, null]) is not a usable interval. Both null and empty-list
    # are spec-permissive ("implementations are allowed to not return results
    # for such an interval"); we align with the native C++ extension which
    # returns null when both bounds are null. A list of intervals where SOME
    # elements have null bounds continues to exclude those elements (spec:
    # "If the list of intervals contains nulls, they will be excluded").
    if len(intervals) == 1:
        only = intervals[0]
        low_raw = only.get("low") or only.get("start")
        high_raw = only.get("high") or only.get("end")
        # Translator may emit JSON null OR the sentinel string "__null__"
        # (used by intervalFromBounds to represent CQL null bounds).
        low_is_null = low_raw is None or low_raw == "__null__"
        high_is_null = high_raw is None or high_raw == "__null__"
        if low_is_null and high_is_null:
            return None
        # CQL 1.5 §9 Expand: "For intervals with null boundaries..., if
        # the boundary is open (e.g., Interval[0, null)), the interval
        # will not contribute any results to the output." A single
        # interval with an OPEN null bound therefore yields an empty
        # list. If the null boundary is CLOSED, "implementations are
        # allowed to not return results for such an interval"; we
        # return null, matching the native C++ extension (the two
        # engines must not diverge on this surface).
        if low_is_null or high_is_null:
            low_closed = only.get("lowClosed", True)
            high_closed = only.get("highClosed", True)
            if (low_is_null and not low_closed) or (high_is_null and not high_closed):
                return "[]"
            return None

    result = []
    for iv in intervals:
        low_raw = iv.get("low") or iv.get("start")
        high_raw = iv.get("high") or iv.get("end")
        low_closed = iv.get("lowClosed", True)
        high_closed = iv.get("highClosed", True)

        if low_raw is None or high_raw is None:
            continue

        low_parsed = _parse_interval_bound(low_raw)
        high_parsed = _parse_interval_bound(high_raw)

        if low_parsed is None or high_parsed is None:
            continue

        expanded = _expand_single_interval(
            low_raw, high_raw, low_parsed, high_parsed,
            low_closed, high_closed, step_value, step_unit
        )
        if expanded is None:
            return None
        result.extend(expanded)
        if len(result) > EXPAND_MAX_POINTS:
            raise ExpandLimitError(_expand_limit_message(f"expand of {len(intervals)} intervals"))

    return orjson.dumps(result).decode("utf-8")


def _expand_single_interval(
    low_raw, high_raw, low_parsed, high_parsed,
    low_closed: bool, high_closed: bool,
    step_value, step_unit: str | None
) -> list | None:
    """Expand a single interval into unit intervals (None: a specified null)."""
    from decimal import Decimal

    # Determine type category
    if _is_quantity_bound(low_parsed) or _is_quantity_bound(high_parsed):
        if step_unit is not None and _is_temporal_expand_unit(step_unit):
            return []
        return _expand_quantity(
            low_parsed, high_parsed, low_closed, high_closed, step_value, step_unit
        )
    # Check for time values first: they are parsed as millis (integers) but raw values are time strings.
    # Use _is_time_like_string so hour-only time strings like 'T10' (no colon) are correctly
    # dispatched to _expand_time. The previous ':' in raw_str check missed hour-precision
    # bounds, causing the spec example `expand { Interval[@T10, @T12] } per hour` to return
    # [] on the Python fallback while the C++ extension correctly returned 3 intervals.
    if isinstance(low_parsed, (int, float)) and not isinstance(low_parsed, bool):
        if _is_time_like_string(low_raw):
            return _expand_time(low_raw, high_raw, low_parsed, high_parsed,
                                low_closed, high_closed, step_value, step_unit)
    if isinstance(low_parsed, (date, datetime)):
        if step_unit is not None and not _is_temporal_expand_unit(step_unit):
            return []
        return _expand_temporal(low_raw, high_raw, low_parsed, high_parsed,
                                low_closed, high_closed, step_value, step_unit)
    elif isinstance(low_parsed, int) and not isinstance(low_parsed, bool):
        if not _is_default_expand_unit(step_unit):
            return []
        # REV2B-003: a Decimal bound promotes the point type to Decimal
        # (CQL 1.5 §Arithmetic Operators header), so a mixed pair follows the
        # Decimal rule whatever the order of the bounds (the native
        # `ExpandIntervalUnits` numeric-pair branch).
        if isinstance(high_parsed, float):
            return _expand_numeric(low_parsed, high_parsed, low_closed, high_closed,
                                   step_value, is_int=False)
        # If step_value is fractional, promote integer to decimal.
        # Integer Interval[10, 10] spans [10.0, 10.99999999] in decimal space.
        if step_value is not None and float(step_value) != int(float(step_value)):
            promoted_low = float(low_parsed) if low_closed else float(low_parsed + 1)
            promoted_high = float(high_parsed + 1) - 1e-8 if high_closed else float(high_parsed) - 1e-8
            return _expand_numeric(promoted_low, promoted_high,
                                   True, True, step_value, is_int=False)
        return _expand_numeric(low_parsed, high_parsed, low_closed, high_closed,
                               step_value, is_int=True)
    elif isinstance(low_parsed, float):
        if not _is_default_expand_unit(step_unit):
            return []
        return _expand_numeric(low_parsed, high_parsed, low_closed, high_closed,
                               step_value, is_int=False)
    else:
        # Could be time (stored as millis) — check if raw values look like times.
        # Use _is_time_like_string so hour-only bounds like 'T10' are correctly
        # dispatched (consistent with the int-millis branch above).
        if _is_time_like_string(low_raw):
            if step_unit is not None and not _is_temporal_expand_unit(step_unit):
                return []
            return _expand_time(low_raw, high_raw, low_parsed, high_parsed,
                                low_closed, high_closed, step_value, step_unit)
        return []


def _expand_numeric(low, high, low_closed, high_closed, step_value, is_int=True):
    """Expand a numeric interval into unit intervals.

    CQL §19.25: Each sub-interval has size = per.
    For integers per N: [start, start+N-1] (N integer points).
    For decimals per X: [start, start] (unit interval at per-precision).
    """
    from decimal import Decimal, ROUND_HALF_UP

    if step_value is None:
        step = 1 if is_int else Decimal("0.00000001")
    else:
        step = int(step_value) if is_int and float(step_value) == int(float(step_value)) else float(step_value)

    # Adjust for open boundaries using predecessor step (not per step)
    start = low
    end = high
    if not low_closed:
        start = start + 1 if is_int else start + 1e-8
    if not high_closed:
        end = end - 1 if is_int else end - 1e-8

    if is_int:
        start = int(start)
        end = int(end)
        step = int(step) if step == int(step) else step
    else:
        start = Decimal(str(start))
        end = Decimal(str(end))
        step = Decimal(str(step))

    result = []
    current = start
    what = _expand_what(low, high, step_value, None)
    while current <= end:
        if is_int:
            iv_end = int(current + step - 1)
            if iv_end > int(end):
                break  # Drop partial interval at end per CQL §19.25
            if len(result) >= EXPAND_MAX_POINTS:
                raise ExpandLimitError(_expand_limit_message(what))
            result.append({
                "low": int(current),
                "high": int(iv_end),
                "lowClosed": True,
                "highClosed": True,
            })
        else:
            if len(result) >= EXPAND_MAX_POINTS:
                raise ExpandLimitError(_expand_limit_message(what))
            # Decimal: unit (point) intervals
            result.append({
                "low": float(current),
                "high": float(current),
                "lowClosed": True,
                "highClosed": True,
            })
        current = current + step

    return result


def _expand_temporal(low_raw, high_raw, low_parsed, high_parsed,
                     low_closed, high_closed, step_value, step_unit):
    """Expand a date/datetime interval into unit intervals."""
    # Determine default step
    if step_unit is None:
        # CQL §9 Expand: "If the per argument is null, a per value will be
        # constructed based on the coarsest precision of the boundaries of
        # the intervals in the input set." (CQL-15 EXPLORER QA-002: this
        # replaces the previous type-based millisecond/day default.)
        _rank_units = {0: "year", 1: "month", 2: "day", 3: "hour",
                       4: "minute", 5: "second", 6: "millisecond"}

        def _raw_dt_rank_default(raw: Any) -> int:
            s = str(raw).strip()
            rank = 0
            if len(s) >= 7 and s[4] == "-":
                rank = 1
            else:
                return 0
            if len(s) >= 10 and s[7] == "-":
                rank = 2
            if "T" in s or " " in s:
                t_part = s.replace(" ", "T").split("T", 1)[1]
                rank = 3
                if ":" in t_part:
                    rank = 4
                    rest = t_part.split(":", 1)[1]
                    if ":" in rest:
                        rank = 5
                    if "." in t_part:
                        rank = 6
            return rank

        _coarsest = min(_raw_dt_rank_default(low_raw), _raw_dt_rank_default(high_raw))
        step_unit = _rank_units.get(_coarsest, "day")
        step_value = 1.0
    elif not _is_temporal_expand_unit(step_unit):
        return []
    if step_value is None:
        step_value = 1.0

    unit_map = {
        "year": "years", "years": "years",
        "month": "months", "months": "months",
        "week": "weeks", "weeks": "weeks",
        "day": "days", "days": "days",
        "hour": "hours", "hours": "hours",
        "minute": "minutes", "minutes": "minutes",
        "second": "seconds", "seconds": "seconds",
        "millisecond": "milliseconds", "milliseconds": "milliseconds",
    }
    td_unit = unit_map.get(step_unit.lower(), "days")

    from dateutil.relativedelta import relativedelta

    def _add_step(dt, n=1):
        count = int(step_value * n)
        if td_unit in ("years",):
            return dt + relativedelta(years=count)
        elif td_unit in ("months",):
            return dt + relativedelta(months=count)
        elif td_unit in ("weeks",):
            return dt + timedelta(weeks=count)
        elif td_unit in ("days",):
            return dt + timedelta(days=count)
        elif td_unit in ("hours",):
            return dt + timedelta(hours=count)
        elif td_unit in ("minutes",):
            return dt + timedelta(minutes=count)
        elif td_unit in ("seconds",):
            return dt + timedelta(seconds=count)
        elif td_unit in ("milliseconds",):
            return dt + timedelta(milliseconds=count)
        return dt + timedelta(days=count)

    def _sub_step(dt, n=1):
        count = int(step_value * n)
        if td_unit in ("years",):
            return dt - relativedelta(years=count)
        elif td_unit in ("months",):
            return dt - relativedelta(months=count)
        elif td_unit in ("weeks",):
            return dt - timedelta(weeks=count)
        elif td_unit in ("days",):
            return dt - timedelta(days=count)
        elif td_unit in ("hours",):
            return dt - timedelta(hours=count)
        elif td_unit in ("minutes",):
            return dt - timedelta(minutes=count)
        elif td_unit in ("seconds",):
            return dt - timedelta(seconds=count)
        elif td_unit in ("milliseconds",):
            return dt - timedelta(milliseconds=count)
        return dt - timedelta(days=count)

    # Ensure both are same type
    if isinstance(low_parsed, date) and not isinstance(low_parsed, datetime):
        if isinstance(high_parsed, datetime):
            low_parsed = datetime(low_parsed.year, low_parsed.month, low_parsed.day)
    if isinstance(high_parsed, date) and not isinstance(high_parsed, datetime):
        if isinstance(low_parsed, datetime):
            high_parsed = datetime(high_parsed.year, high_parsed.month, high_parsed.day)
    # CQL 1.5 §Expand: the partitions are compared "on or after the lower
    # boundary and ... on or before the upper boundary" with the DateTime
    # comparison semantics, and "If no timezone offset is supplied, the
    # timezone offset of the evaluation request timestamp is assumed"
    # (§ToDateTime).  An offset-less bound beside an offset-bearing one is
    # therefore another zone of the same timeline, not an incomparable
    # value: both are read in the evaluation zone (a bound written in
    # another offset is carried there), so the loop compares instants and
    # every contributed boundary is written in one zone.  It used to raise
    # ``TypeError: can't compare offset-naive and offset-aware datetimes``
    # (QA-D22-007).
    # An offset-less bound is still WRITTEN without one: the outputs that
    # come from it keep that spelling (``_low_offset`` / ``_high_offset``).
    _low_offset = _high_offset = False
    if isinstance(low_parsed, datetime) and isinstance(high_parsed, datetime):
        from .datetime import _assume_request_offset, _request_tzinfo
        _low_offset = low_parsed.tzinfo is not None
        _high_offset = high_parsed.tzinfo is not None
        low_parsed = _assume_request_offset(low_parsed)
        high_parsed = _assume_request_offset(high_parsed)
        if low_parsed.tzinfo != high_parsed.tzinfo:   # both carry an AUTHORED or the REQUEST offset
            from .datetime import _CQL_MAX_YEAR, _CQL_MIN_YEAR
            try:
                low_parsed = low_parsed.astimezone(_request_tzinfo())
                high_parsed = high_parsed.astimezone(_request_tzinfo())
            except OverflowError:
                # The evaluation-zone spelling leaves the calendar
                # (`@0001-01-01T00:30:00+05:00` in UTC is year 0): not a CQL
                # DateTime (§1.7 range @0001..@9999), so the expansion is
                # null, like the native range check (REV2A-007).
                return None
            if not (_CQL_MIN_YEAR <= low_parsed.year <= _CQL_MAX_YEAR
                    and _CQL_MIN_YEAR <= high_parsed.year <= _CQL_MAX_YEAR):
                return None

    # CQL §9 Expand: "If the interval boundaries are more precise than the
    # per quantity, the more precise values will be truncated to the
    # precision specified by the per quantity." And: for Date/DateTime
    # values "where the lack of precision indicates uncertainty, the
    # interval will not contribute any results to the output, because
    # adding the per to the lower boundary of the input interval results
    # in null" (boundaries LESS precise than per → no contribution).
    # CQL-15 EXPLORER QA-002: mirror the Time-overload behavior for
    # Date/DateTime boundaries (spec examples use exactly these rules).
    _per_rank_map = {
        "years": 0, "months": 1, "weeks": 2, "days": 2,
        "hours": 3, "minutes": 4, "seconds": 5, "milliseconds": 6,
    }
    _per_rank = _per_rank_map.get(td_unit, 2)

    def _raw_dt_rank(raw: Any) -> int:
        s = str(raw).strip()
        rank = 0
        if len(s) >= 7 and s[4] == "-":
            rank = 1
        else:
            return 0
        if len(s) >= 10 and s[7] == "-":
            rank = 2
        if "T" in s or " " in s:
            t_part = s.replace(" ", "T").split("T", 1)[1]
            rank = 3
            if ":" in t_part:
                rank = 4
                rest = t_part.split(":", 1)[1]
                if ":" in rest:
                    rank = 5
                if "." in t_part:
                    rank = 6
        return rank

    def _truncate_dt_to_rank(dt: Any, rank: int) -> Any:
        if not isinstance(dt, datetime):
            # Plain date: only month/day components exist.
            if rank <= 0:
                return dt.replace(month=1, day=1)
            if rank == 1:
                return dt.replace(day=1)
            return dt
        if rank <= 0:
            return dt.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        if rank == 1:
            return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if rank == 2:
            return dt.replace(hour=0, minute=0, second=0, microsecond=0)
        if rank == 3:
            return dt.replace(minute=0, second=0, microsecond=0)
        if rank == 4:
            return dt.replace(second=0, microsecond=0)
        if rank == 5:
            return dt.replace(microsecond=0)
        return dt

    if _raw_dt_rank(low_raw) < _per_rank:
        # Boundary less precise than per: adding per to the lower boundary
        # is null → the interval contributes nothing.
        return []
    if _raw_dt_rank(low_raw) > _per_rank:
        low_parsed = _truncate_dt_to_rank(low_parsed, _per_rank)

    start = low_parsed
    end = high_parsed
    if not low_closed:
        start = _add_step(start)
    # When the high boundary is MORE precise than the per, keep the
    # ORIGINAL bound for the loop comparison: only the low boundary is
    # truncated to the per grid, and partitions on the grid compare
    # against the authored high (official fixture: expand
    # Interval[@T10:00, @T12:30) per hour -> {T10, T11, T12}). The
    # predecessor (_sub_step) rule applies only when the high boundary is
    # at or coarser than the per precision.
    _high_more_precise = _raw_dt_rank(high_raw) > _per_rank
    if not high_closed and not _high_more_precise:
        end = _sub_step(end)

    def _format_dt(dt, with_offset: bool):
        # CQL §19.10 Expand: "If the interval boundaries are more precise
        # than the per quantity, the more precise values will be truncated
        # to the precision specified by the per quantity." Format the
        # resulting point at the per-precision, not the input precision.
        if isinstance(dt, datetime):
            # The year is written with four digits (`%Y` prints `1` for
            # year 1 on glibc; native `DateTimeValue::to_string` writes
            # `0001`, CQL 1.5 §1.7 `YYYY`, REV2A-007).
            year = f"{dt.year:04d}"
            if td_unit == "years":
                text = year
            elif td_unit == "months":
                text = f"{year}-{dt.month:02d}"
            elif td_unit == "days":
                text = f"{year}-{dt.month:02d}-{dt.day:02d}"
            elif td_unit == "hours":
                text = f"{year}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}"
            elif td_unit == "minutes":
                text = f"{year}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}"
            elif td_unit == "seconds":
                text = f"{year}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}"
            else:  # milliseconds
                text = (f"{year}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:"
                        f"{dt.second:02d}.{dt.microsecond // 1000:03d}")
            if td_unit not in ("years", "months", "days") and with_offset and dt.tzinfo is not None:
                # A contributed boundary written in a zone keeps its offset
                # (CQL 1.5 §1.7 DateTime representation; native
                # ``DateTimeValue::to_string`` writes ``Z`` for UTC).
                # The offset is read from the value's fixed-offset zone (an
                # AUTHORED offset or the evaluation request's, FHIR4-167).
                offset_text = dt.strftime("%z")
                total = (1 if offset_text[0] == "+" else -1) * (
                    int(offset_text[1:3]) * 60 + int(offset_text[3:5])
                )
                if total == 0:
                    return text + "Z"
                sign = "+" if total >= 0 else "-"
                total = abs(total)
                return f"{text}{sign}{total // 60:02d}:{total % 60:02d}"
            return text
        if isinstance(dt, date):
            year = f"{dt.year:04d}"
            if td_unit == "years":
                return year
            if td_unit == "months":
                return f"{year}-{dt.month:02d}"
            # weeks/days for date-typed input
            return f"{year}-{dt.month:02d}-{dt.day:02d}"
        return str(dt)

    result = []
    current = start
    what = _expand_what(low_raw, high_raw, step_value, step_unit)
    while current <= end:
        if len(result) >= EXPAND_MAX_POINTS:
            raise ExpandLimitError(_expand_limit_message(what))
        iv_end = _add_step(current)
        # The unit interval ends just before the next step
        # For dates: predecessor is -1 day, for datetime: -1 ms
        if isinstance(current, datetime):
            iv_end_actual = iv_end - timedelta(milliseconds=1)
        elif isinstance(current, date):
            iv_end_actual = iv_end - timedelta(days=1)
        else:
            iv_end_actual = iv_end

        if iv_end_actual > end:
            iv_end_actual = end

        result.append({
            "low": _format_dt(current, _low_offset),
            "high": _format_dt(
                iv_end_actual,
                _high_offset if iv_end_actual is end else _low_offset,
            ),
            "lowClosed": True,
            "highClosed": True,
        })
        current = iv_end

    return result


def _time_raw_rank(raw: object) -> int:
    """The written precision rank of a Time bound: 0 hour, 1 minute, 2 second, 3 millisecond."""
    parts = str(raw).strip().lstrip("T").split(":")
    if len(parts) == 1:
        return 0
    if len(parts) == 2:
        return 1
    return 3 if "." in parts[-1] else 2


def _expand_time(low_raw, high_raw, low_parsed_millis, high_parsed_millis,
                 low_closed, high_closed, step_value, step_unit):
    """Expand a time interval into unit intervals.

    CQL §Expand: If per is more precise than the boundary precision, return
    empty; a step that would cross midnight is null and contributes nothing;
    each contributed interval is a whole number of per-units.  Output times
    are formatted at the per unit's precision.

    With no ``per``: "If the per argument is null, a per value will be
    constructed based on the coarsest precision of the boundaries of the
    intervals in the input set" (CQL 1.5 §9.10) — one unit of the COARSEST
    written precision of the two bounds (``Interval[@T00:00:00.000,
    @T00:00:02.000]`` steps by a millisecond, ``Interval[@T00:30, @T02]`` by
    an hour). It was the hour at every precision (REV2B-002); the native
    ``ExpandTimeInterval`` derives the same unit.
    """
    if step_unit is None:
        step_unit = {0: "hour", 1: "minute", 2: "second", 3: "millisecond"}[
            min(_time_raw_rank(low_raw), _time_raw_rank(high_raw))
        ]
        step_value = 1.0
    elif not _is_temporal_expand_unit(step_unit):
        return []
    if step_value is None:
        step_value = 1.0

    millis_per = {
        "hour": 3600000, "hours": 3600000,
        "minute": 60000, "minutes": 60000,
        "second": 1000, "seconds": 1000,
        "millisecond": 1, "milliseconds": 1,
    }
    # Precision levels: higher = more precise
    precision_rank = {"hour": 0, "hours": 0, "minute": 1, "minutes": 1,
                      "second": 2, "seconds": 2, "millisecond": 3, "milliseconds": 3}

    # Determine input precision from raw time string
    input_rank = _time_raw_rank(low_raw)

    per_rank = precision_rank.get(step_unit.lower(), 0)

    # If per is more precise than boundary, return empty
    if per_rank > input_rank:
        return []

    # CQL 1.5 §9 Expand: "If the interval boundaries are more precise than
    # the per quantity, the more precise values will be truncated to the
    # precision specified by the per quantity." (CQL-15 EXPLORER QA-002;
    # mirrors _expand_temporal's _raw_dt_rank handling.) Truncate to ONE
    # per-unit boundary (precision truncation, not step-grid alignment):
    # Interval[@T10:30, @T12:00] per hour -> {T10, T11, T12}.
    if input_rank > per_rank:
        _unit_ms = millis_per.get(step_unit.lower(), 3600000)
        # Only the LOW boundary is truncated to the per grid; the loop
        # compares grid starts against the ORIGINAL high bound (official
        # fixture: expand Interval[@T10:00, @T12:30) per hour ->
        # {T10, T11, T12}).
        low_parsed_millis = (int(low_parsed_millis) // _unit_ms) * _unit_ms

    step_ms = int(step_value * millis_per.get(step_unit.lower(), 3600000))
    # One unit of the per PRECISION (a `3 hours` step is three of these).
    unit_ms = millis_per.get(step_unit.lower(), 3600000)

    start_ms = int(low_parsed_millis)
    end_ms = int(high_parsed_millis)
    # Open low boundary: a partition whose start equals the low is excluded
    # (the low value itself is not contained); advance start_ms to the next
    # partition boundary.
    if not low_closed:
        remainder = start_ms % step_ms
        if remainder == 0:
            start_ms = start_ms + step_ms
        else:
            start_ms = ((start_ms // step_ms) + 1) * step_ms

    def _ms_to_time(ms, rank):
        h = ms // 3600000
        m = (ms % 3600000) // 60000
        s = (ms % 60000) // 1000
        ml = ms % 1000
        if rank == 0:
            return f"T{h:02d}"
        elif rank == 1:
            return f"T{h:02d}:{m:02d}"
        elif rank == 2:
            return f"T{h:02d}:{m:02d}:{s:02d}"
        else:
            return f"T{h:02d}:{m:02d}:{s:02d}.{ml:03d}"

    DAY_MS = 86400000
    result = []
    current = start_ms
    what = _expand_what(low_raw, high_raw, step_value, step_unit)
    # CQL §Expand: "contribute all the intervals of size per that start on or
    # after the lower boundary and end on or before the upper boundary" (the
    # comparison exclusive when the boundary is open). Two Time-domain
    # consequences the corpus pins (cql-tests #210/#211):
    #  * a Time plus a `per` that leaves the day is null, so a step that would
    #    cross midnight contributes nothing and the loop stops there;
    #  * the partition is a whole number of per-units, so its last point is one
    #    per-unit short of the next start: `Interval[@T20, @T22]` for
    #    `per 3 hours`, `Interval[@T10, @T10]` for `per hour` (Reference).
    while True:
        if len(result) >= EXPAND_MAX_POINTS:
            raise ExpandLimitError(_expand_limit_message(what))
        next_start = current + step_ms
        if next_start > DAY_MS:
            break
        iv_end = (next_start // unit_ms) * unit_ms - unit_ms
        if iv_end < current:
            iv_end = current
        if iv_end > end_ms or (iv_end == end_ms and not high_closed):
            break
        result.append({
            "low": _ms_to_time(current, per_rank),
            "high": _ms_to_time(iv_end, per_rank),
            "lowClosed": True,
            "highClosed": True,
        })
        current = next_start

    return result


# ========================================
# Registration
# ========================================

def registerIntervalUdfs(con: "duckdb.DuckDBPyConnection") -> None:
    """Register all interval UDFs."""
    # Many interval UDFs legitimately return None (e.g. intervalStart on
    # malformed input), so use null_handling="special" for all of them.
    con.create_function("intervalStart", intervalStart, null_handling="special")
    con.create_function("intervalEnd", intervalEnd, null_handling="special")
    # FHIR4-41: peer-aware Start/End — the precision-qualified starts/ends
    # lowering passes the other operand so an all-null operand can still infer
    # the shared Interval<T> point type (§9.14/§9.15).
    con.create_function("intervalStartWithPeer", intervalStartWithPeer, null_handling="special")
    con.create_function("intervalEndWithPeer", intervalEndWithPeer, null_handling="special")
    con.create_function("intervalWidth", intervalWidth, null_handling="special")
    con.create_function("interval_size", interval_size, null_handling="special")
    con.create_function("intervalContains", intervalContains, null_handling="special")
    con.create_function("intervalProperlyContains", intervalProperlyContains, null_handling="special")
    con.create_function("intervalOverlaps", intervalOverlaps, null_handling="special")
    con.create_function("intervalBefore", intervalBefore, null_handling="special")
    con.create_function("intervalAfter", intervalAfter, null_handling="special")
    con.create_function("intervalOnOrAfter", intervalOnOrAfter, null_handling="special")
    con.create_function("intervalOnOrBefore", intervalOnOrBefore, null_handling="special")
    con.create_function("intervalMeets", intervalMeets, null_handling="special")
    con.create_function("intervalIncludes", intervalIncludes, null_handling="special")
    con.create_function("intervalIncludedIn", intervalIncludedIn, null_handling="special")
    con.create_function("intervalProperlyIncludes", intervalProperlyIncludes, null_handling="special")
    con.create_function("intervalProperlyIncludedIn", intervalProperlyIncludedIn, null_handling="special")
    con.create_function("intervalOverlapsBefore", intervalOverlapsBefore, null_handling="special")
    con.create_function("intervalOverlapsAfter", intervalOverlapsAfter, null_handling="special")
    con.create_function("intervalMeetsBefore", intervalMeetsBefore, null_handling="special")
    con.create_function("intervalMeetsAfter", intervalMeetsAfter, null_handling="special")
    con.create_function("intervalStartsSame", intervalStartsSame, null_handling="special")
    con.create_function("intervalEndsSame", intervalEndsSame, null_handling="special")
    con.create_function("intervalEquals", intervalEquals, null_handling="special")
    con.create_function("intervalEquivalent", intervalEquivalent, null_handling="special")
    con.create_function("intervalContainsPrecise", intervalContainsPrecise, null_handling="special")
    con.create_function("intervalOverlapsPrecise", intervalOverlapsPrecise, null_handling="special")
    con.create_function("intervalIncludesPrecise", intervalIncludesPrecise, null_handling="special")
    con.create_function("intervalIncludedInPrecise", intervalIncludedInPrecise, null_handling="special")
    con.create_function("intervalBeforePrecise", intervalBeforePrecise, null_handling="special")
    con.create_function("intervalAfterPrecise", intervalAfterPrecise, null_handling="special")
    con.create_function("intervalOverlapsBeforePrecise", intervalOverlapsBeforePrecise, null_handling="special")
    con.create_function("intervalOverlapsAfterPrecise", intervalOverlapsAfterPrecise, null_handling="special")
    con.create_function("intervalFromBounds", intervalFromBounds, null_handling="special")
    con.create_function("intervalIntersect", intervalIntersect, null_handling="special")
    con.create_function("intervalUnion", intervalUnion, null_handling="special")
    con.create_function("intervalExcept", intervalExcept, null_handling="special")
    con.create_function("pointFrom", pointFrom, null_handling="special")
    def _collapse_intervals_single(intervals_json):  # noqa: ANN001
        return collapse_intervals(intervals_json, None)

    con.create_function(
        "collapse_intervals",
        _collapse_intervals_single,
        parameters=["VARCHAR"],
        return_type="VARCHAR",
        null_handling="special",
    )
    con.create_function(
        "collapse_intervals_per",
        collapse_intervals,
        parameters=["VARCHAR", "VARCHAR"],
        return_type="VARCHAR",
        null_handling="special",
    )
    con.create_function("expand", expand, parameters=["VARCHAR[]", "VARCHAR"], return_type="VARCHAR", null_handling="special")
    con.create_function("expand1", expand1, parameters=["VARCHAR[]"], return_type="VARCHAR", null_handling="special")
    con.create_function("expand_points", expand_points, parameters=["VARCHAR", "VARCHAR"], return_type="VARCHAR", null_handling="special")
    con.create_function("expand_points1", expand_points1, parameters=["VARCHAR"], return_type="VARCHAR", null_handling="special")


__all__ = [
    "registerIntervalUdfs",
    "intervalStart",
    "intervalEnd",
    "intervalStartWithPeer",
    "intervalEndWithPeer",
    "intervalWidth",
    "interval_size",
    "intervalContains",
    "intervalProperlyContains",
    "intervalOverlaps",
    "intervalBefore",
    "intervalAfter",
    "intervalMeets",
    "intervalIncludes",
    "intervalIncludedIn",
    "intervalProperlyIncludes",
    "intervalProperlyIncludedIn",
    "intervalOverlapsBefore",
    "intervalOverlapsAfter",
    "intervalMeetsBefore",
    "intervalMeetsAfter",
    "intervalStartsSame",
    "intervalEndsSame",
    "intervalEquals",
    "intervalEquivalent",
    "intervalContainsPrecise",
    "intervalOverlapsPrecise",
    "intervalIncludesPrecise",
    "intervalIncludedInPrecise",
    "intervalBeforePrecise",
    "intervalAfterPrecise",
    "intervalOverlapsBeforePrecise",
    "intervalOverlapsAfterPrecise",
    "intervalFromBounds",
    "intervalIntersect",
    "collapse_intervals",
]
