"""Element cardinality for FHIR COMPLEX DATATYPES (and primitives).

``FHIRSchemaRegistry`` builds its element tables from **RESOURCE**
StructureDefinitions, so it answers for a path rooted at a loaded resource
(``Patient.name`` is ``0..*``) but is SILENT for an element of a datatype:
``HumanName.given`` and ``Extension.url`` have no entry, and
``is_multi_valued_element`` reports ``False`` for an unknown type.

Navigation shape needs that answer. ``First(Patient.name).given`` is a
``List<String>`` (``given`` is ``0..*``) while ``First(Patient.name).family`` is a
``String`` (``0..1``) — the SELECTOR fixes how many elements, the TAIL fixes
whether each of those is a list. This module supplies the tail half from the
first-level cardinality of the 47 FHIR R4 4.0.1 datatype StructureDefinitions
(``datatype_cardinality.json``, generated from the copies vendored at
``fhir4ds/operations/resources/schemas/datatypes/``).

``None`` means UNKNOWN (a type this table does not carry, e.g. a profile type),
and callers must then PRESERVE THE LIST: dropping elements is a wrong answer,
while an unexpected list is a loud misuse. Closing the general metadata gap —
teaching the schema registry to load datatype StructureDefinitions so this table
is derived instead of committed — is a separate card.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Optional

from ..paths import get_resource_path

_logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _cardinality() -> dict:
    """Load (once) the committed datatype cardinality table."""
    path = get_resource_path("fhir", "r4", "datatype_cardinality.json")
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):  # pragma: no cover - packaging defect
        _logger.warning(
            "datatype cardinality metadata is unavailable (%s); navigation shapes "
            "fall back to preserving lists",
            path,
        )
        return {"element_types": {}, "multi_valued_elements": {}}


def datatype_element_cardinality(datatype: Optional[str], element: str) -> Optional[bool]:
    """Is *element* multi-valued (``0..*``) on *datatype*?

    Returns ``True`` for a known multi-valued element, ``False`` for an element of
    a known datatype that is not (so it is ``0..1`` -- the StructureDefinition
    snapshots are complete), and ``None`` when the datatype itself is unknown to
    this table.
    """
    if not datatype:
        return None
    name = str(datatype).split(".")[-1]
    table = _cardinality()
    elements = table.get("element_types", {})
    if name not in elements:
        return None
    if str(element) not in elements[name]:
        # A datatype we know, an element it does not declare: not this table's
        # answer to give (bogus or choice-suffixed spelling) -- unknown.
        return None
    return str(element) in table.get("multi_valued_elements", {}).get(name, [])
