"""Shared helpers for CQL integration tests."""

import logging
import traceback
from pathlib import Path

from ...parser import parse_cql

_LOGGER = logging.getLogger(__name__)


_INCLUDE_ALIAS_TO_FILENAME = {
    "AHA": "AdvancedIllnessandFrailty.cql",
    "AdultOutpatientEncounters": "AdultOutpatientEncounters.cql",
    "CumulativeMedicationDuration": "CumulativeMedicationDuration.cql",
    "FHIRHelpers": "FHIRHelpers.cql",
    "Hospice": "Hospice.cql",
    "PalliativeCare": "PalliativeCare.cql",
    "QICoreCommon": "QICoreCommon.cql",
    "SDE": "SupplementalDataElements.cql",
    "SupplementalDataElements": "SupplementalDataElements.cql",
    "Status": "Status.cql",
}


def make_cql_library_loader(cql_dir: Path):
    """Return a library_loader callable for CQLToSQLTranslator integration tests."""
    cache = {}

    def load(alias: str):
        filename = _INCLUDE_ALIAS_TO_FILENAME.get(alias, f"{alias}.cql")
        path = cql_dir / filename
        if not path.exists():
            return None
        if alias not in cache:
            try:
                cache[alias] = parse_cql(path.read_text())
            except Exception as exc:
                # FHIR4-185: the translator keeps only str(exc) of a loader failure. Log what
                # was actually raised, with its traceback, before the exception travels on.
                _LOGGER.error(
                    "CQL library loader failed on %s: %s.%s: %s\n%s",
                    path,
                    type(exc).__module__,
                    type(exc).__qualname__,
                    exc,
                    "".join(traceback.format_exception(exc)),
                )
                raise
        return cache[alias]

    return load
