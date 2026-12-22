"""SQL for the CQL "current time" family: Now(), Today(), TimeOfDay().

CQL 1.5.3 (2019May STU4) Appendix B:

* Now: "Now returns the date and time in the evaluation request timestamp.
  Now is defined in the DateTime context."
* Today: "Today returns the date in the evaluation request timestamp."
* TimeOfDay: "TimeOfDay returns the time of day in the evaluation request
  timestamp."

The request is the explicit ``EvaluationRequest`` (default UTC, live clock;
FHIR4-167).  With a live clock the instant is DuckDB's ``CURRENT_TIMESTAMP``
- a TIMESTAMPTZ, i.e. an instant - shifted to the request offset with INTEGER
millisecond arithmetic and rendered with ``strftime`` over a plain TIMESTAMP,
so the session ``TimeZone`` setting and the host's zone take no part:

    CAST(epoch_ms(epoch_ms(CURRENT_TIMESTAMP) + <offset_minutes> * 60000) AS TIMESTAMP)

(verified on DuckDB 1.5.6 and 2.0.1 under UTC, America/Chicago, Asia/Tokyo
and Australia/Lord_Howe).  With a fixed timestamp the family renders as
literals of that instant, which makes the evaluation repeatable.
"""

from __future__ import annotations

from fhir4ds.cql.duckdb.evaluation import EvaluationRequest

__all__ = ["evaluation_request", "now_sql", "timeofday_sql", "today_date_sql", "today_sql"]


def _shifted_instant(request: EvaluationRequest) -> str:
    return f"CAST(epoch_ms(epoch_ms(CURRENT_TIMESTAMP) + {request.offset_minutes} * 60000) AS TIMESTAMP)"


def _live_millis(request: EvaluationRequest) -> str:
    return f"(epoch_ms(CURRENT_TIMESTAMP) + {request.offset_minutes} * 60000)"


def now_sql(request: EvaluationRequest) -> str:
    """``YYYY-MM-DDTHH:MM:SS.fff+HH:MM`` (VARCHAR; CQL stops at milliseconds)."""
    if request.timestamp is not None:
        return f"'{request.now_text()}'"
    return (
        f"(strftime({_shifted_instant(request)}, '%Y-%m-%dT%H:%M:%S') || '.' || "
        f"printf('%03d', {_live_millis(request)} % 1000) || '{request.offset_suffix()}')"
    )


def today_sql(request: EvaluationRequest) -> str:
    """``Today()`` as VARCHAR ``YYYY-MM-DD``: the calendar date AT THE REQUEST OFFSET."""
    if request.timestamp is not None:
        return f"'{request.today_text()}'"
    return f"CAST(strftime({_shifted_instant(request)}, '%Y-%m-%d') AS VARCHAR)"


def today_date_sql(request: EvaluationRequest) -> str:
    """``Today()`` with SQL type DATE."""
    if request.timestamp is not None:
        return f"DATE '{request.today_text()}'"
    return f"CAST(strftime({_shifted_instant(request)}, '%Y-%m-%d') AS DATE)"


def timeofday_sql(request: EvaluationRequest) -> str:
    """``THH:MM:SS`` - second precision with the CQL ``T`` marker."""
    if request.timestamp is not None:
        return f"'{request.timeofday_text()}'"
    return f"'T' || strftime({_shifted_instant(request)}, '%H:%M:%S')"


def evaluation_request(context: object) -> EvaluationRequest:
    """The request of the translation ``context`` (default: the one in force)."""
    from fhir4ds.cql.duckdb.evaluation import current_evaluation_request

    request = getattr(context, "evaluation_request", None)
    return request if request is not None else current_evaluation_request()
