"""Structured, secondary-failure-proof error reporting for DQM conformance runs.

AMUX-116: A measure failure in ``conformance/scripts/run_dqm.py`` or
``fhir4ds/dqm/tests/conformance/cli.py`` previously recorded only ``str(e)``,
dropping the exception class, causal chain, and traceback — and ran
``db.unscope_resources()`` unguarded in ``finally:``, allowing a secondary
cleanup failure to replace the primary diagnosis or abort the run.

Every function in this module is fail-safe: a secondary failure while
stringifying an exception, formatting a traceback, or cleaning up the measure
view must never replace or hide the original exception.
"""

from __future__ import annotations

import traceback
from typing import Any, TypedDict


class ErrorChainEntry(TypedDict):
    relation: str
    type: str
    message: str


class MeasureErrorInfo(TypedDict):
    error_type: str
    error: str
    error_chain: list[ErrorChainEntry]
    traceback: str


def _safe_exception_type(exc: BaseException) -> str:
    try:
        return type(exc).__name__
    except Exception:  # noqa: BLE001 - secondary failure must not mask primary error
        return "BaseException"


def _safe_exception_message(exc: BaseException) -> str:
    """Return a readable string for *exc* without ever raising."""
    try:
        return str(exc)
    except Exception:  # noqa: BLE001 - secondary __str__ failure
        pass
    try:
        return repr(exc)
    except Exception:  # noqa: BLE001 - secondary __repr__ failure
        return f"<unprintable {_safe_exception_type(exc)}>"


def _format_single(error_type: str, message: str) -> str:
    return f"{error_type}: {message}" if message else error_type


def _safe_link_attrs(
    exc: BaseException,
) -> tuple[BaseException | None, BaseException | None, bool]:
    try:
        raw_cause = getattr(exc, "__cause__", None)
        raw_context = getattr(exc, "__context__", None)
        suppress_context = bool(getattr(exc, "__suppress_context__", False))
    except Exception:  # noqa: BLE001 - broken descriptor must not mask primary error
        return None, None, True
    cause = raw_cause if isinstance(raw_cause, BaseException) else None
    context = raw_context if isinstance(raw_context, BaseException) else None
    return cause, context, suppress_context


def _collect_error_chain(exc: BaseException) -> list[ErrorChainEntry]:
    """Walk ``__cause__`` / implicit ``__context__`` links with cycle protection."""
    chain: list[ErrorChainEntry] = []
    seen: set[int] = {id(exc)}
    current: BaseException = exc

    while True:
        cause, context, suppress_context = _safe_link_attrs(current)
        if cause is not None:
            relation = "cause"
            nxt: BaseException = cause
        elif context is not None and not suppress_context:
            relation = "context"
            nxt = context
        else:
            break

        if id(nxt) in seen:
            break
        seen.add(id(nxt))
        chain.append(
            {
                "relation": relation,
                "type": _safe_exception_type(nxt),
                "message": _safe_exception_message(nxt),
            }
        )
        current = nxt

    return chain


def format_measure_error(exc: BaseException) -> MeasureErrorInfo:
    """Capture primary class, message, causal chain, and traceback for *exc*.

    Never raises, even if ``str(exc)`` or ``traceback.format_exception`` fails.
    """
    error_type = _safe_exception_type(exc)
    message = _safe_exception_message(exc)
    chain = _collect_error_chain(exc)

    summary = _format_single(error_type, message)
    if chain:
        parts = []
        for entry in chain:
            prefix = "caused by" if entry["relation"] == "cause" else "during handling of"
            parts.append(f"{prefix} {_format_single(entry['type'], entry['message'])}")
        summary = f"{summary} ({'; '.join(parts)})"

    try:
        tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    except Exception as tb_exc:  # noqa: BLE001 - never let traceback formatting mask exc
        tb_text = (
            f"<traceback unavailable: "
            f"{_format_single(_safe_exception_type(tb_exc), _safe_exception_message(tb_exc))}>\n"
        )

    return {
        "error_type": error_type,
        "error": summary,
        "error_chain": chain,
        "traceback": tb_text,
    }


def safe_unscope_resources(db: Any) -> str | None:
    """Call ``db.unscope_resources()`` without letting cleanup mask a measure error.

    Returns ``None`` on success, or ``"<Type>: <message>"`` if cleanup raised.
    Intentionally reports only the cleanup exception itself (not its implicit
    ``__context__`` from an unwinding measure error / ``SystemExit``) so the
    cleanup warning does not duplicate the primary error text.
    """
    try:
        db.unscope_resources()
    except Exception as exc:  # noqa: BLE001 - cleanup failure must not mask primary error
        return _format_single(_safe_exception_type(exc), _safe_exception_message(exc))
    return None
