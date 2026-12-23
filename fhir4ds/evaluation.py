"""The evaluation request: the one timestamp (and its timezone offset) an evaluation runs against.

CQL 1.5.3 (2019May STU4), Appendix B, defines every "current" date and time
through the *evaluation request timestamp*, and an evaluation must answer the
same thing wherever it runs.  This module holds that one value for the Python
engine, the FHIRPath engine and the translator:

The module is deliberately NEUTRAL: it imports nothing from ``fhir4ds.cql``,
``fhir4ds.fhirpath``, DuckDB or the translator, so both engines (and the
translator) can import it without the FHIRPath core importing CQL
(``operations/tests/test_api_surface_contract.py`` keeps that graph one-way).

* ``EvaluationRequest`` is immutable: an offset in MINUTES from UTC (the
  CQL ``hh:mm`` offset is always whole minutes, so ``+05:30`` and ``+09:45``
  are representable) plus an optional fixed, timezone-aware timestamp.
* ``current_evaluation_request()`` returns the request in force.  Its default
  is ``EvaluationRequest()``: UTC on the live clock.  The fhir4ds EVALUATION
  POLICY is that the default evaluation is UTC; nothing in an evaluation reads
  the host clock for the OFFSET.  (``datetime.now()`` without a zone, and
  ``datetime.now().astimezone()``, would silently make answers depend on the
  host's ``TZ`` - that was FHIR4-167: the DQM gate was 47/47 in UTC and
  44/47 in America/Chicago.)

``fhir4ds.set_evaluation_request(connection, ...)`` (``fhir4ds/core.py``) is the public way to set
it; ``fhir4ds.evaluation.set_evaluation_request`` is the
process-wide setter the public function uses.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# CQL 1.5.3 §DateTime / §Time zone offset: offsets lie in [-14:00, +14:00].
MAX_OFFSET_MINUTES = 14 * 60

_lock = threading.Lock()


def _validate_offset_minutes(offset_minutes: int) -> int:
    if isinstance(offset_minutes, bool) or not isinstance(offset_minutes, int):
        raise TypeError(
            "evaluation offset_minutes must be an int number of minutes, "
            f"got {type(offset_minutes).__name__}"
        )
    if not -MAX_OFFSET_MINUTES <= offset_minutes <= MAX_OFFSET_MINUTES:
        raise ValueError(
            f"evaluation offset_minutes must be within -{MAX_OFFSET_MINUTES}..{MAX_OFFSET_MINUTES} "
            f"(CQL offsets are at most +/-14:00), got {offset_minutes}"
        )
    return offset_minutes


@dataclass(frozen=True)
class EvaluationRequest:
    """One evaluation's request timestamp.

    Attributes:
        offset_minutes: The timezone offset, in minutes from UTC, that
            offset-less DateTime values inherit and that ``Now()`` is rendered
            in.  ``0`` (the default) is UTC.
        timestamp: When set, the fixed, timezone-aware instant ``Now()``,
            ``Today()`` and ``TimeOfDay()`` denote (an evaluation is then
            repeatable).  ``None`` means the live clock.
    """

    offset_minutes: int = 0
    timestamp: datetime | None = None

    def __post_init__(self) -> None:
        _validate_offset_minutes(self.offset_minutes)
        if self.timestamp is None:
            return
        if not isinstance(self.timestamp, datetime):
            raise TypeError(
                "evaluation timestamp must be a datetime, "
                f"got {type(self.timestamp).__name__}"
            )
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError(
                "evaluation timestamp must be timezone-aware: CQL 1.5.3 derives the "
                "evaluation request offset from the request timestamp (Appendix B, "
                "ToDateTime: 'If no timezone offset is supplied, the timezone offset "
                "of the evaluation request timestamp is assumed'), so a naive timestamp "
                "names no offset. Pass tzinfo=timezone.utc or an explicit offset."
            )
        if self.timestamp.utcoffset().total_seconds() % 60:
            raise ValueError(
                "evaluation timestamp offset must be whole minutes (CQL writes it hh:mm): "
                f"{self.timestamp.tzinfo!r}"
            )
        # Normalize the fixed instant to UTC storage; it is rendered at
        # ``offset_minutes`` on demand.
        object.__setattr__(self, "timestamp", self.timestamp.astimezone(timezone.utc))

    @property
    def tzinfo(self) -> timezone:
        return timezone(timedelta(minutes=self.offset_minutes))

    def offset_suffix(self) -> str:
        """The CQL/ISO written form of the offset: ``+05:30``, ``-06:00``."""
        sign = "+" if self.offset_minutes >= 0 else "-"
        minutes = abs(self.offset_minutes)
        return f"{sign}{minutes // 60:02d}:{minutes % 60:02d}"

    def now(self) -> datetime:
        """``Now()`` as an aware datetime at the request offset.

        The clock is read ONCE per call and, with a fixed timestamp, not at
        all.  CQL's DateTime model stops at milliseconds (CQL-14), so
        microseconds are truncated.
        """
        if self.timestamp is not None:
            current = self.timestamp
        else:
            current = datetime.now(timezone.utc)
        current = current.replace(microsecond=(current.microsecond // 1000) * 1000)
        return current.astimezone(self.tzinfo)

    def now_text(self) -> str:
        """``Now()`` in the CQL form ``YYYY-MM-DDTHH:MM:SS.fff+HH:MM``."""
        return self.now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + self.offset_suffix()

    def today_text(self) -> str:
        """``Today()``: the calendar date of ``Now()`` AT THE REQUEST OFFSET."""
        return self.now().date().isoformat()

    def timeofday_text(self) -> str:
        """``TimeOfDay()``: ``THH:MM:SS`` (CQL time precision, with the ``T`` marker)."""
        return self.now().strftime("T%H:%M:%S")


def evaluation_request_from(
    timestamp: datetime | None = None,
    *,
    offset_minutes: int | None = None,
) -> EvaluationRequest:
    """Build a request from a caller's arguments.

    * an aware ``timestamp`` carries its own offset; ``offset_minutes`` may
      only be passed when it agrees with it (otherwise the two disagree),
    * ``offset_minutes`` alone fixes the offset and keeps the live clock,
    * neither gives the default: UTC on the live clock.
    """
    if timestamp is None:
        return EvaluationRequest(offset_minutes=0 if offset_minutes is None else offset_minutes)
    if not isinstance(timestamp, datetime):
        raise TypeError(
            f"evaluation timestamp must be a datetime, got {type(timestamp).__name__}"
        )
    own = timestamp.utcoffset()
    if own is None or timestamp.tzinfo is None:
        raise ValueError(
            "evaluation timestamp must be timezone-aware: CQL 1.5.3 derives the "
            "evaluation request offset from the request timestamp (Appendix B, "
            "ToDateTime: 'If no timezone offset is supplied, the timezone offset "
            "of the evaluation request timestamp is assumed'), so a naive timestamp "
            "names no offset. Pass tzinfo=timezone.utc or an explicit offset."
        )
    if own.total_seconds() % 60:
        raise ValueError(
            "evaluation timestamp offset must be whole minutes (CQL writes it hh:mm): "
            f"{timestamp.tzinfo!r}"
        )
    own_minutes = int(own.total_seconds() // 60)
    if offset_minutes is not None and _validate_offset_minutes(offset_minutes) != own_minutes:
        raise ValueError(
            f"offset_minutes={offset_minutes} contradicts the timestamp's own offset "
            f"({own_minutes} minutes); pass one or the other"
        )
    return EvaluationRequest(offset_minutes=own_minutes, timestamp=timestamp)


def current_evaluation_request() -> EvaluationRequest:
    """The request in force (default ``EvaluationRequest()``: UTC, live clock)."""
    return _current


def set_evaluation_request(request: EvaluationRequest | None) -> EvaluationRequest:
    """Make ``request`` the process-wide request (``None`` restores the UTC default)."""
    global _current
    if request is None:
        request = EvaluationRequest()
    if not isinstance(request, EvaluationRequest):
        raise TypeError(
            f"evaluation request must be an EvaluationRequest, got {type(request).__name__}"
        )
    with _lock:
        _current = request
    return request


_current = EvaluationRequest()
__all__ = ["EvaluationRequest", "current_evaluation_request", "evaluation_request_from",
           "set_evaluation_request", "MAX_OFFSET_MINUTES"]
