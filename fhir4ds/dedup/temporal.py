"""Temporal normalization for the temporal-dedup pipeline (AMUX-142 slice 1).

Pure, deterministic extraction of the primary temporal field per resource
type (v1 scope: Observation, Procedure, Condition, Immunization) into a
:class:`NormalizedDate` carrying the authored-precision signature, the
authored-local partition date, and UTC instants where the authored value
determines them.

Design grounding: FEATURE_TEMPORAL_DEDUP.md §1.2 (extraction map), §2a
(authored-local partition keys; a default TZ is used ONLY where no authored
offset exists — Z-suffixed instants and naive-bound span derivation), §9
(checkpoint resolution).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

__all__ = [
    "Signature",
    "NormalizedDate",
    "DEFAULT_TZ",
    "MIN_INSTANT",
    "MAX_INSTANT",
    "normalize_temporal",
    "secondary_timestamp",
    "period_overlap",
    "overlap_fraction",
]


class Signature:
    """Authored-precision signature of a temporal value (plain str constants)."""

    YEAR = "YEAR"
    MONTH = "MONTH"
    DATE_ONLY = "DATE_ONLY"
    DT_NAIVE = "DT_NAIVE"
    DT_Z = "DT_Z"
    DT_OFFSET = "DT_OFFSET"


#: Default timezone used to derive ``local_date`` for Z-suffixed instants and
#: to extend date-level values to UTC spans. Explicit config surface per
#: design §2a — never a wall-clock read.
DEFAULT_TZ = "America/Chicago"

# Precision rank for "more precise bound" decisions (all DT_* share rank 3;
# the DT flavor tie-break is handled separately).
_PRECISION_RANK = {
    Signature.YEAR: 0,
    Signature.MONTH: 1,
    Signature.DATE_ONLY: 2,
    Signature.DT_NAIVE: 3,
    Signature.DT_Z: 3,
    Signature.DT_OFFSET: 3,
}

# Primary temporal choice fields per resource type, in COALESCE preference
# order (design §1.2). Non-temporal variants (performedString, onsetAge,
# onsetRange, occurrenceString) are deliberately absent: they get signature
# NULL and never escalate (v1 scope decision).
_TEMPORAL_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "Observation": (
        ("effectiveDateTime", "datetime"),
        ("effectivePeriod", "period"),
        ("effectiveInstant", "datetime"),
    ),
    "Procedure": (
        ("performedDateTime", "datetime"),
        ("performedPeriod", "period"),
    ),
    "Condition": (
        ("onsetDateTime", "datetime"),
        ("onsetPeriod", "period"),
    ),
    "Immunization": (("occurrenceDateTime", "datetime"),),
    # AMUX-150 chunk A coded-type extension (FEATURE_NON_CODED_DEDUP §2.1).
    # MedicationRequest.authoredOn is the EVENT anchor;
    # dispenseRequest.validityPeriod is deliberately NOT the primary field
    # (validity windows span refills).
    "MedicationRequest": (("authoredOn", "datetime"),),
    "MedicationDispense": (("whenHandedOver", "datetime"),),
    "MedicationAdministration": (
        ("effectiveDateTime", "datetime"),
        ("effectivePeriod", "period"),
    ),
    "DiagnosticReport": (
        ("effectiveDateTime", "datetime"),
        ("effectivePeriod", "period"),
    ),
}

# Secondary scalar timestamps (cross-field checks arrive in a later slice).
_SECONDARY_FIELDS: dict[str, str] = {
    "Observation": "issued",
    "Condition": "recordedDate",
}

_MONTH_DAYS = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30,
               7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}


@dataclass(frozen=True)
class NormalizedDate:
    """Normalized temporal value.

    Attributes:
        signature: authored precision (one of the :class:`Signature` constants).
        local_date: authored-local date prefix ``YYYY[-MM[-DD]]`` — the Stage-1
            partition key. For Z-suffixed instants (no authored offset) the
            instant rendered in the configured default TZ.
        dt_utc: exact UTC instant (``...Z``) for offset-bearing datetimes;
            None otherwise (design §2a: naive values never get a partition
            instant).
        start_utc / end_utc: bounded UTC span. Precise instants collapse to a
            point span; YEAR/MONTH/DATE_ONLY extend to the full calendar span
            in the default TZ; naive datetimes stay None (Stage-2 concern).
    """

    signature: str
    local_date: str
    dt_utc: Optional[str] = None
    start_utc: Optional[str] = None
    end_utc: Optional[str] = None


def _tz(name: str) -> ZoneInfo:
    return ZoneInfo(name)


# Datetime-domain sentinels (same values as MIN_INSTANT / MAX_INSTANT below;
# defined here because span derivation runs before their definition).
_DOMAIN_MIN_INSTANT = "0001-01-01T00:00:00.000Z"
_DOMAIN_MAX_INSTANT = "9999-12-31T23:59:59.999Z"


def _format_instant(dt: datetime) -> str:
    """Format an aware datetime as a deterministic UTC string with Z suffix."""
    utc = dt.astimezone(timezone.utc)
    # Always render exactly 3 fraction digits and a 4-digit year: a uniform
    # format keeps lexicographic ordering of these strings equal to
    # chronological ordering (a fraction-less "...:00Z" would sort AFTER
    # "...:00.500Z" because 'Z' > '.'; strftime %Y is not zero-padded on
    # glibc, so year 1 rendered as "1-01-01T..." — QA-D15-005, v0.0.33).
    text = f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}"
    text += f"T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}"
    text += f".{utc.microsecond // 1000:03d}"
    return text + "Z"


def _utc_instant(dt: datetime) -> str:
    """UTC rendering of an aware instant, clamped to the datetime domain.

    FHIR R4 dates run over years 0001..9999; a calendar span END at the top
    of that range (``9999-12-31``) or a span start at the bottom in a TZ
    east of UTC has no ``datetime`` representation, which used to abort the
    whole corpus (QA-D15-005, v0.0.33). The true instant lies beyond the
    bound, so the domain sentinel is the faithful rendering: an instant
    behind UTC (positive offset) leaves through the bottom, one ahead of
    UTC (negative or Z) through the top.
    """
    try:
        return _format_instant(dt)
    except (OverflowError, ValueError):
        behind_utc = dt.utcoffset() > timedelta(0)
        return _DOMAIN_MIN_INSTANT if behind_utc else _DOMAIN_MAX_INSTANT


def _local_midnight_utc(local_date: date, tz: ZoneInfo) -> datetime:
    # fold=0 fixed: DST-ambiguous local midnights resolve deterministically.
    return datetime(local_date.year, local_date.month, local_date.day,
                    tzinfo=tz, fold=0)


def _parse_parts(raw: str) -> Optional[tuple[int, int, int, Optional[int]]]:
    """Strictly parse the date component prefix of a FHIR date/dateTime.

    Returns (year, month, day, day_precision) where day_precision is False
    for partial dates (the tuple still carries 1/1 placeholders). None on
    any lexical or calendar violation.
    """
    date_part = raw[:10] if len(raw) > 10 else raw
    pieces = date_part.split("-")
    try:
        if len(pieces) == 1:
            if len(pieces[0]) != 4 or not pieces[0].isdigit():
                return None
            return int(pieces[0]), 1, 1, False
        if len(pieces) == 2:
            if len(pieces[0]) != 4 or len(pieces[1]) != 2:
                return None
            y, m = int(pieces[0]), int(pieces[1])
            if not 1 <= m <= 12:
                return None
            return y, m, 1, False
        if len(pieces) == 3:
            if len(pieces[0]) != 4 or len(pieces[1]) != 2 or len(pieces[2]) != 2:
                return None
            y, m, d = int(pieces[0]), int(pieces[1]), int(pieces[2])
            if not 1 <= m <= 12:
                return None
            max_d = _MONTH_DAYS[m]
            if m == 2 and (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)):
                max_d = 29
            if not 1 <= d <= max_d:
                return None
            return y, m, d, True
    except ValueError:
        return None
    return None


def _parse_time_and_offset(raw: str) -> Optional[tuple]:
    """Parse ``[T]hh[:mm[:ss[.f*]]][Z|±hh:mm]``.

    Returns (tzinfo|None-marker, hour, minute, second, microsecond, has_z,
    has_offset). The naive marker is None for tzinfo with has_offset False.
    """
    if not raw or raw[0] not in "Tt":
        return None
    body = raw[1:]
    if not body:
        return None
    # split offset
    has_z = has_offset = False
    tz = None
    if body.endswith(("Z", "z")):
        has_z = True
        tz = timezone.utc
        body = body[:-1]
    else:
        for i in range(len(body) - 1, max(len(body) - 7, -1), -1):
            c = body[i]
            if c in "+-":
                off = body[i + 1:]
                parts = off.split(":")
                if len(parts) != 2 or len(parts[0]) != 2 or len(parts[1]) != 2:
                    return None
                try:
                    oh, om = int(parts[0]), int(parts[1])
                except ValueError:
                    return None
                if om > 59 or abs(oh) > 14 or (abs(oh) == 14 and om != 0):
                    return None
                if c == "-" and oh == 0 and om == 0:
                    return None  # -00:00 is not a FHIR-authored offset
                delta = timedelta(hours=oh, minutes=om)
                if c == "-":
                    delta = -delta
                tz = timezone(delta)
                has_offset = True
                body = body[:i]
                break
            if c == ":" or c.isdigit() or c == ".":
                continue
            return None
    comps = body.split(":")
    if not 1 <= len(comps) <= 3:
        return None
    try:
        hour = int(comps[0])
        minute = int(comps[1]) if len(comps) > 1 else 0
        sec = 0
        micro = 0
        if len(comps) > 2:
            sec_part = comps[2]
            if "." in sec_part:
                sec_str, frac = sec_part.split(".", 1)
                if not frac or len(frac) > 9 or not frac.isdigit():
                    return None
                sec = int(sec_str)
                micro = int((frac + "000000")[:6])
            else:
                sec = int(sec_str := sec_part)
        else:
            sec_str = None
    except ValueError:
        return None
    if hour > 23 or minute > 59 or sec > 59:
        return None
    if len(comps) < 3 and ("." in body):
        return None
    return tz, hour, minute, sec, micro, has_z, has_offset


def _classify_datetime(raw: str) -> Optional[tuple[str, datetime, str]]:
    """Classify a dateTime/instant string.

    Returns (signature, aware-or-naive datetime, local_date_prefix) or None
    on malformed input.
    """
    if not isinstance(raw, str) or not raw:
        return None
    parsed = _parse_parts(raw)
    if parsed is None:
        return None
    y, m, d, day_prec = parsed
    if y < 1:
        return None  # year 0000 is outside the datetime domain (no year 0)
    time_part = raw[10:] if len(raw) > 10 else ""
    if not day_prec:
        # Partial dates cannot carry a time component.
        if time_part:
            return None
        if len(raw) == 4:
            return Signature.YEAR, datetime(y, 1, 1), raw
        return Signature.MONTH, datetime(y, m, 1), raw
    if time_part == "":
        return Signature.DATE_ONLY, datetime(y, m, d), raw
    t = _parse_time_and_offset(time_part)
    if t is None:
        return None
    tz, hour, minute, sec, micro, has_z, has_offset = t
    naive = datetime(y, m, d, hour, minute, sec, micro)
    if has_z:
        sig = Signature.DT_Z
    elif has_offset:
        sig = Signature.DT_OFFSET
    else:
        sig = Signature.DT_NAIVE
    return sig, (naive.replace(tzinfo=tz) if tz is not None else naive), raw[:10]


def _span_for_date_level(signature: str, local: date,
                         tz: ZoneInfo) -> tuple[str, str]:
    start = _utc_instant(_local_midnight_utc(local, tz))
    if signature == Signature.YEAR:
        next_y, next_m, next_d = local.year + 1, 1, 1
    elif signature == Signature.MONTH:
        next_y, next_m = (local.year + 1, 1) if local.month == 12 \
            else (local.year, local.month + 1)
        next_d = 1
    else:  # DATE_ONLY
        next_local = local + timedelta(days=1)
        next_y, next_m, next_d = (next_local.year, next_local.month,
                                  next_local.day)
    if (next_y, next_m, next_d) > (date.max.year, date.max.month, date.max.day):
        # The exclusive end (e.g. 10000-01-01) is outside the datetime
        # domain: the span runs to the top of representable time.
        return start, _DOMAIN_MAX_INSTANT
    end = _utc_instant(_local_midnight_utc(date(next_y, next_m, next_d), tz))
    return start, end


def _build(signature: str, local_date: str, dt: datetime,
           tz: ZoneInfo) -> NormalizedDate:
    if signature in (Signature.DT_Z, Signature.DT_OFFSET):
        dt_utc = _utc_instant(dt)
        return NormalizedDate(signature=signature, local_date=local_date,
                              dt_utc=dt_utc, start_utc=dt_utc, end_utc=dt_utc)
    if signature == Signature.DT_NAIVE:
        # Design §2a: naive datetimes never get partition instants; the
        # default TZ applies only inside Stage-2 comparisons.
        return NormalizedDate(signature=signature, local_date=local_date)
    # Date-level: extend to the full calendar span in the default TZ.
    parts = local_date.split("-") + ["1"] * (3 - local_date.count("-") - 1)
    y, m, d = (int(p) for p in parts)
    local = date(y, m, d)
    start_utc, end_utc = _span_for_date_level(signature, local, tz)
    return NormalizedDate(signature=signature, local_date=local_date,
                          start_utc=start_utc, end_utc=end_utc)


def _local_date_for(signature: str, dt: datetime, authored_prefix: str,
                    tz: ZoneInfo) -> str:
    if signature == Signature.DT_Z:
        # No authored offset: render the instant in the configured default TZ.
        try:
            local = dt.astimezone(tz)
        except (OverflowError, ValueError):
            # The local rendering falls outside years 0001..9999 (an instant
            # at the very bottom of the domain): keep the authored UTC date.
            return authored_prefix
        return f"{local.year:04d}-{local.month:02d}-{local.day:02d}"
    # Authored-local (offset-applied wall clock or naive wall clock).
    return authored_prefix


def _classify_bound(raw) -> Optional[tuple[str, datetime, str]]:
    if not isinstance(raw, str) or not raw:
        return None
    return _classify_datetime(raw)


def _dt_flavor(signature: str) -> int:
    # Deterministic tie-break among equally-precise DT flavors.
    return {Signature.DT_NAIVE: 0, Signature.DT_Z: 1,
            Signature.DT_OFFSET: 2}.get(signature, 0)


def _normalize_period(period: dict, tz: ZoneInfo) -> Optional[NormalizedDate]:
    start = _classify_bound(period.get("start"))
    if start is None:
        return None
    end = _classify_bound(period.get("end"))
    if "end" in period and period.get("end") not in (None, "") and end is None:
        return None  # strict: a malformed bound invalidates the period
    bounds = [b for b in (start, end) if b is not None]
    # The PAIR's signature is the more precise bound (design slice spec).
    best = max(bounds, key=lambda b: (_PRECISION_RANK[b[0]], _dt_flavor(b[0])))
    pair_sig = best[0]

    def bound_utc(bound) -> Optional[str]:
        sig, dt, _ = bound
        if sig in (Signature.DT_Z, Signature.DT_OFFSET):
            return _format_instant(dt)
        return None  # naive/date-level bounds carry no authored instant

    start_utc = bound_utc(start)
    end_utc = bound_utc(end) if end is not None else None
    local_date = _local_date_for(start[0], start[1], start[2], tz)
    return NormalizedDate(signature=pair_sig, local_date=local_date,
                          dt_utc=None, start_utc=start_utc, end_utc=end_utc)


def normalize_temporal(resource: dict, *,
                       default_tz: str = DEFAULT_TZ) -> Optional[NormalizedDate]:
    """Extract and normalize the primary temporal field of a resource.

    Returns None when the resource type has no v1 temporal mapping, the
    primary field is absent, or the authored value is malformed (strict
    parsing — never a guess, never wall-clock).
    """
    if not isinstance(resource, dict):
        return None
    rtype = resource.get("resourceType")
    fields = _TEMPORAL_FIELDS.get(rtype) if isinstance(rtype, str) else None
    if not fields:
        return None
    tz = _tz(default_tz)
    for field_name, kind in fields:
        value = resource.get(field_name)
        if value is None or value == "":
            continue
        if kind == "period":
            if not isinstance(value, dict):
                continue
            result = _normalize_period(value, tz)
            if result is not None:
                return result
            continue
        classified = _classify_bound(value)
        if classified is None:
            continue  # malformed variant — try the next choice arm
        signature, dt, prefix = classified
        local_date = _local_date_for(signature, dt, prefix, tz)
        return _build(signature, local_date, dt, tz)
    return None


def secondary_timestamp(resource: dict, *,
                        default_tz: str = DEFAULT_TZ) -> Optional[NormalizedDate]:
    """Extract the secondary scalar timestamp (Observation.issued,
    Condition.recordedDate) for later cross-field checks. Same strict
    contract as :func:`normalize_temporal`; None when absent/invalid."""
    if not isinstance(resource, dict):
        return None
    rtype = resource.get("resourceType")
    field_name = _SECONDARY_FIELDS.get(rtype) if isinstance(rtype, str) else None
    if not field_name:
        return None
    classified = _classify_bound(resource.get(field_name))
    if classified is None:
        return None
    tz = _tz(default_tz)
    signature, dt, prefix = classified
    local_date = _local_date_for(signature, dt, prefix, tz)
    return _build(signature, local_date, dt, tz)


# ---------------------------------------------------------------------------
# AMUX-150 chunk C — the period_overlap primitive (FDD §4.2)
# ---------------------------------------------------------------------------

#: Open-bound sentinels (same uniform ms format as :func:`_format_instant`,
#: so lexicographic comparison == chronological comparison).
MIN_INSTANT = "0001-01-01T00:00:00.000Z"
MAX_INSTANT = "9999-12-31T23:59:59.999Z"

_GAP_RE = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h|d)$")
_GAP_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def _parse_gap_seconds(max_gap: str) -> float:
    """Parse a ``<n><s|m|h|d>`` gap specification to seconds."""
    if not isinstance(max_gap, str):
        raise ValueError(f"max_gap must be a string like '15m', got {max_gap!r}")
    match = _GAP_RE.fullmatch(max_gap.strip())
    if match is None:
        raise ValueError(f"malformed max_gap {max_gap!r} (expected e.g. '0s', '15m')")
    return float(match.group(1)) * _GAP_UNITS[match.group(2)]


def _effective_bounds(nd: NormalizedDate) -> Optional[tuple[str, str]]:
    """Effective (start, end) UTC bounds with open-end sentinel extension.

    None when the value is not a usable period: both bounds missing, or a
    YEAR/MONTH signature (span too coarse to arbitrate encounter
    overlap).
    """
    if nd is None:
        return None
    if nd.signature in (Signature.YEAR, Signature.MONTH):
        return None
    if nd.start_utc is None and nd.end_utc is None:
        return None
    if nd.start_utc is not None and nd.end_utc is not None \
            and nd.start_utc > nd.end_utc:
        return None  # malformed span
    return (nd.start_utc or MIN_INSTANT, nd.end_utc or MAX_INSTANT)


def _instant_seconds(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def period_overlap(a: Optional[NormalizedDate],
                   b: Optional[NormalizedDate],
                   *, max_gap: str = "0s") -> str:
    """Classify the relationship of two period-shaped values.

    Returns ``"overlap" | "adjacent" | "disjoint" | "unknown"``:

    - ``overlap``: the spans intersect;
    - ``adjacent``: disjoint with a gap <= ``max_gap`` (HEDIS
      continuous-enrollment doctrine: adjacent coverage collapses);
    - ``unknown``: either side lacks a usable period (never unions);
    - ``disjoint``: everything else.

    Open ends extend to the type sentinels (:data:`MIN_INSTANT` /
    :data:`MAX_INSTANT`).
    """
    bounds_a = _effective_bounds(a)
    bounds_b = _effective_bounds(b)
    if bounds_a is None or bounds_b is None:
        return "unknown"
    (a_start, a_end), (b_start, b_end) = bounds_a, bounds_b
    if a_start <= b_end and b_start <= a_end:
        return "overlap"
    # gap between the later start and the earlier end (they do not overlap)
    gap = _instant_seconds(max(a_start, b_start)) - _instant_seconds(
        min(a_end, b_end))
    return "adjacent" if gap <= _parse_gap_seconds(max_gap) else "disjoint"


def overlap_fraction(a: Optional[NormalizedDate],
                     b: Optional[NormalizedDate]) -> Optional[float]:
    """Containment-style overlap fraction:
    ``overlap_seconds / min(a_span, b_span)`` (FDD §4.2).

    None when the relationship is unknown; 0.0 when disjoint/adjacent.
    """
    relationship = period_overlap(a, b)
    if relationship == "unknown":
        return None
    if relationship != "overlap":
        return 0.0
    bounds_a = _effective_bounds(a)
    bounds_b = _effective_bounds(b)
    (a_start, a_end), (b_start, b_end) = bounds_a, bounds_b
    span_a = max(_instant_seconds(a_end) - _instant_seconds(a_start), 1e-9)
    span_b = max(_instant_seconds(b_end) - _instant_seconds(b_start), 1e-9)
    overlap = _instant_seconds(min(a_end, b_end)) - _instant_seconds(
        max(a_start, b_start))
    if overlap <= 0:
        return 0.0
    return min(overlap / min(span_a, span_b), 1.0)
