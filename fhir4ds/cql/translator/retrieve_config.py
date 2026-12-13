"""Configuration-backed defaults for terminology-bearing retrieve paths.

Loaded once from the packaged JSON under ``resources/terminology/``:

* ``TERMINOLOGY_PROPERTY_DEFAULTS`` — resource type -> default code property
  (``None`` keys the default).
* ``MEDICATION_REFERENCE_ALTERNATIVES`` — ``medication[x]`` reference
  alternatives for choice-type handling.
* ``CODESYSTEM_PREFIXES`` / ``VALUESET_PREFIX_CONFIG`` — short name -> URL
  prefix resolution for code systems and value sets.

Extracted from the deprecated legacy ``patterns/retrieve.py`` so the live
translator does not import legacy code (AMUX-123).
"""

from __future__ import annotations

import json

from ..paths import get_resource_path

__all__ = [
    "TERMINOLOGY_PROPERTY_DEFAULTS",
    "MEDICATION_REFERENCE_ALTERNATIVES",
    "CODESYSTEM_PREFIXES",
    "VALUESET_PREFIX_CONFIG",
]

# Load terminology property defaults from configuration file.
def _load_terminology_property_defaults() -> dict:
    """Load resource type to terminology property mappings from config."""
    config_path = get_resource_path("terminology", "terminology_property_defaults.json")
    if config_path.exists():
        with open(config_path) as f:
            data = json.load(f)
            data.pop("_comment", None)
            data.pop("_medication_reference_alternatives", None)
            default = data.pop("_default", "code")
            data[None] = default
            return data
    return {None: "code"}

def _load_medication_reference_alternatives() -> dict:
    """Load medication[x] reference alternative config for choice type handling."""
    config_path = get_resource_path("terminology", "terminology_property_defaults.json")
    if config_path.exists():
        with open(config_path) as f:
            data = json.load(f)
            alts = data.get("_medication_reference_alternatives", {})
            alts.pop("_comment", None)
            return alts
    return {}

TERMINOLOGY_PROPERTY_DEFAULTS = _load_terminology_property_defaults()
MEDICATION_REFERENCE_ALTERNATIVES = _load_medication_reference_alternatives()

# Load code system URL prefixes from configuration file
def _load_codesystem_prefixes() -> dict:
    """Load code system name-to-URL mappings from config."""
    config_path = get_resource_path("terminology", "codesystem_prefixes.json")
    if config_path.exists():
        with open(config_path) as f:
            data = json.load(f)
            data.pop("_comment", None)
            return data
    # Fallback if config file is missing
    return {
        "LOINC": "http://loinc.org",
        "SNOMED-CT": "http://snomed.info/sct",
        "SNOMED": "http://snomed.info/sct",
    }

CODESYSTEM_PREFIXES = _load_codesystem_prefixes()


# Load valueset URL prefix configuration
def _load_valueset_prefixes() -> dict:
    """Load valueset URL prefix configuration from config."""
    config_path = get_resource_path("terminology", "valueset_prefixes.json")
    if config_path.exists():
        with open(config_path) as f:
            return json.load(f)
    return {
        "prefixes": ["http://cts.nlm.nih.gov/fhir/ValueSet/"],
        "default_prefix": "http://cts.nlm.nih.gov/fhir/ValueSet/",
    }

VALUESET_PREFIX_CONFIG = _load_valueset_prefixes()
