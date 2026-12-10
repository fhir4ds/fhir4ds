"""OMOP CDM v5.5 mapping — thin configuration over the generic runner.

The composition lives entirely in ``resources/omop/manifest.json``
(``views``, ``materialize``, ``sql_queries``) and executes through
:mod:`fhir4ds.viewdef.runner`. The monolithic ConceptMap is the standard
converter contract; the conceptmap VD flattens it into the
``omop.omop_conceptmap`` table the Queries read.

Since 0.0.29 the Views only EXTRACT (no vocabulary, no OMOP constant, no
classification) and every ``sqlqueries/<table>-omop`` Query owns the mapping:
the map join, the integer keys, the type concepts, the vocabulary priority
and the coding reduction. There is no ``Join.view`` in this library.
"""

from pathlib import Path
from typing import Dict

from .runner import run_composition

OMOP_DIR = Path(__file__).parent / "resources" / "omop"
MANIFEST = OMOP_DIR / "manifest.json"


def create_omop_views(con, source_table: str = "resources") -> Dict[str, str]:
    """Create the omop.* view schema over the staged resources table.

    Returns a mapping of OMOP table name -> materialized view name.
    """
    return run_composition(con, MANIFEST, source_table)


__all__ = ["create_omop_views", "OMOP_DIR", "MANIFEST"]
