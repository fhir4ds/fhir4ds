"""Deprecated shim: ``resolve_code_ref_for_library`` moved to ``terminology/code_refs.py``.

.. deprecated::
    Import from ``fhir4ds.cql.terminology.code_refs``. This shim is scheduled
    for removal (AMUX-123).
"""

from __future__ import annotations

import warnings

__all__ = ["resolve_code_ref_for_library"]


def __getattr__(name: str):
    if name == "resolve_code_ref_for_library":
        from ..terminology.code_refs import resolve_code_ref_for_library

        warnings.warn(
            "fhir4ds.cql.translator.code_resolver is deprecated; import "
            "resolve_code_ref_for_library from fhir4ds.cql.terminology.code_refs",
            DeprecationWarning,
            stacklevel=2,
        )
        return resolve_code_ref_for_library
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return ["resolve_code_ref_for_library"]
