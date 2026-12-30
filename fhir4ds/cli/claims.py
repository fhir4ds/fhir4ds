"""CLI command module for claims ingestion (AMUX-314).

Thin registration surface; the implementation lives in
``fhir4ds/claims/cli.py`` so the claims package owns its workflow.
"""

from __future__ import annotations

from fhir4ds.claims.cli import configure_parser, run

__all__ = ["configure_parser", "run"]
