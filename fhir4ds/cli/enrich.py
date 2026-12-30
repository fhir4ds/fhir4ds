"""CLI command module for terminology enrichment (AMUX-315).

Thin registration surface; the implementation lives in ``fhir4ds/enrichment/cli.py``.
"""

from __future__ import annotations

from fhir4ds.enrichment.cli import configure_parser, run

__all__ = ["configure_parser", "run"]
