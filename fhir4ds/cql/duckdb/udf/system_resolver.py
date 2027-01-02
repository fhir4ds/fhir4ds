"""Terminology System Resolver (DuckDB-side name).

The class lives in ``fhir4ds.cql.terminology.system_resolver`` (no DuckDB
dependency); this module keeps the historical import path working.
"""

from __future__ import annotations

from ...terminology.system_resolver import SystemResolver

__all__ = ["SystemResolver"]
