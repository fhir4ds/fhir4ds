"""The packaged CARIN BB profile and code-system registry of the claims mapping (WP-66).

The mapping layer needs three pieces of implementation-guide knowledge: which CARIN BB
ExplanationOfBenefit profile each claim kind maps to, which claim-type coding each kind
carries, and which code system a contract column name denotes. They used to be literals in
``convert.py``. They are data, so they live in a packaged JSON file next to this module
(``resources/cbb_registry.json``) and are loaded, validated and frozen here.

A mapping configuration always wins over the registry: ``convert.py`` looks up the mapping
first and falls back to these tables, exactly as it fell back to the literals before.

The file is hand-maintained (the values come from the CARIN BB implementation guide and
HL7 terminology; nothing here is generated). ``tests/test_registry.py`` holds independently
authored copies of the values, so an accidental edit fails a test.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

_REGISTRY_PATH = Path(__file__).parent / "resources" / "cbb_registry.json"
SCHEMA_VERSION = 1
_IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_URI = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


class RegistryError(ValueError):
    """The packaged registry is malformed: the mapping layer cannot run on it."""


def _absolute_uri(value: Any) -> bool:
    return isinstance(value, str) and _URI.match(value) is not None


def _section(document: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    section = document.get(name)
    if not isinstance(section, dict) or not section:
        raise RegistryError(f"{name}: must be a non-empty object")
    for key in section:
        if _IDENTIFIER.match(str(key)) is None:
            raise RegistryError(f"{name}: key {key!r} is not a lowercase identifier")
    return section


def _validate(document: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise RegistryError("schema_version: the registry must be a JSON object")
    if document.get("schema_version") != SCHEMA_VERSION:
        raise RegistryError(
            f"schema_version: {document.get('schema_version')!r} is not {SCHEMA_VERSION}"
        )
    base = document.get("base")
    if not _absolute_uri(base):
        raise RegistryError(f"base: {base!r} is not an absolute URI")
    profiles = _section(document, "profiles")
    for key, value in profiles.items():
        if not isinstance(value, str) or not value.startswith(base + "/"):
            raise RegistryError(
                f"profiles: {key!r} must be a canonical under {base!r}, got {value!r}"
            )
    claim_types = _section(document, "claim_types")
    for key, value in claim_types.items():
        if not isinstance(value, dict) or not _absolute_uri(value.get("system")):
            raise RegistryError(f"claim_types: {key!r}.system must be an absolute URI")
        if not isinstance(value.get("code"), str) or not value["code"]:
            raise RegistryError(f"claim_types: {key!r}.code must be a non-empty string")
        if not isinstance(value.get("display"), str):
            raise RegistryError(f"claim_types: {key!r}.display must be a string")
    code_systems = _section(document, "code_systems")
    for key, value in code_systems.items():
        if not isinstance(value, dict) or not _absolute_uri(value.get("system")):
            raise RegistryError(f"code_systems: {key!r}.system must be an absolute URI")
    diagnosis_types = _section(document, "diagnosis_types")
    for key, value in diagnosis_types.items():
        if not isinstance(value, dict) or not isinstance(value.get("code"), str) or not value["code"]:
            raise RegistryError(f"diagnosis_types: {key!r}.code must be a non-empty string")
        if value.get("system") not in code_systems:
            raise RegistryError(
                f"diagnosis_types: {key!r}.system {value.get('system')!r} names no code_systems entry"
            )
    return {
        "base": base,
        "profiles": profiles,
        "claim_types": claim_types,
        "code_systems": code_systems,
        "diagnosis_types": diagnosis_types,
    }


def _freeze(section: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType(
        {
            key: MappingProxyType(value) if isinstance(value, dict) else value
            for key, value in section.items()
        }
    )


@functools.lru_cache(maxsize=1)
def _registry() -> dict[str, Any]:
    """The validated registry, its sections frozen (loaded once per process)."""
    try:
        text = _REGISTRY_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        raise RegistryError(f"{_REGISTRY_PATH.name}: cannot be read: {exc}") from exc
    try:
        document = json.loads(text)
    except ValueError as exc:
        raise RegistryError(f"{_REGISTRY_PATH.name}: is not valid JSON: {exc}") from exc
    validated = _validate(document)
    return {
        name: _freeze(section) if isinstance(section, dict) else section
        for name, section in validated.items()
    }


#: Canonical base of the CARIN BB profile structure definitions.
CBB_BASE: str = _registry()["base"]
#: Claim kind -> CARIN BB ExplanationOfBenefit profile canonical.
CBB_PROFILES: Mapping[str, str] = _registry()["profiles"]
#: Claim kind -> the claim-type coding a converted ExplanationOfBenefit carries.
DEFAULT_CLAIM_TYPE_CODINGS: Mapping[str, Mapping[str, str]] = _registry()["claim_types"]
#: Contract column name (lower-cased) -> the code system it denotes.
DEFAULT_CODE_SYSTEMS: Mapping[str, Mapping[str, str]] = _registry()["code_systems"]
#: ``diagnosis_type`` value -> the coding CARIN BB's Claim Diagnosis Type value set
#: defines for it (a value outside this table stays source text).
DEFAULT_DIAGNOSIS_TYPES: Mapping[str, Mapping[str, str]] = _registry()["diagnosis_types"]

__all__ = [
    "CBB_BASE",
    "CBB_PROFILES",
    "DEFAULT_CLAIM_TYPE_CODINGS",
    "DEFAULT_CODE_SYSTEMS",
    "DEFAULT_DIAGNOSIS_TYPES",
    "RegistryError",
]
