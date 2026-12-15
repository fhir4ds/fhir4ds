"""Materialize the IPS ViewDefinitions and run the IPS SQLQueries.

The IPS library is package data (``fhir4ds/viewdef/resources/ips``), the same
shape as the OMOP library: a manifest plus bare ViewDefinition bodies plus
SQLQuery ``Library`` resources whose bodies are base64 SQL.

Two things are worth knowing before reading the views:

* ``resolve()`` is INERT inside a ViewDefinition in this engine (the DuckDB
  FHIRPath UDF never sets the data root), so a section entry's
  ``Reference.reference`` cannot be traversed. The views emit reference STRINGS
  and keys; the ``ips_section_content`` query joins them.
* A ``urn:uuid`` fullUrl is unique only WITHIN a document. Every content view
  therefore carries ``document_id``, and the join is scoped to it - two documents
  in one corpus routinely reuse the same uuid.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .runner import run_composition

#: Package directory holding the manifest, views and queries.
IPS_DIR = Path(__file__).parent / "resources" / "ips"

#: The manifest the runner composes from.
MANIFEST = IPS_DIR / "manifest.json"


def create_ips_views(con: Any, source_table: str = "resources") -> dict[str, str]:
    """Create every ``ips.*`` view and query over ``source_table``.

    Args:
        con: A connection with the fhir4ds UDFs registered.
        source_table: Table/view holding one row per resource, with the
            ``resource`` column holding the JSON.

    Returns:
        Mapping of output name to the qualified view the runner created.
    """
    return run_composition(con, MANIFEST, source_table)
