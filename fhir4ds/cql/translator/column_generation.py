"""
Helpers for mapping FHIRPath properties to precomputed column metadata.

This module centralizes the logic that was previously split across
`cte_builder.py` and the hardcoded `CHOICE_TYPE_COLUMNS` dictionary.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Optional, Set

from ..translator.fhir_schema import FHIRSchemaRegistry

if TYPE_CHECKING:
    from ..translator.profile_registry import ProfileRegistry

# -------------------------------------------------------------------
# Column mapping utilities
# -------------------------------------------------------------------

def property_to_column_name(
    property_path: str,
    resource_type: Optional[str] = None,
    fhir_schema: Optional[FHIRSchemaRegistry] = None,
    column_mappings: Optional[Dict[str, str]] = None,
) -> str:
    """
    Convert a FHIRPath property to the precomputed column name.

    Prioritizes the JSON mapping first, then falls back to schema-driven heuristics.
    """
    mappings = column_mappings or (fhir_schema.column_mappings if fhir_schema else {})
    if property_path in mappings:
        return mappings[property_path]

    last_segment = property_path.split(".")[-1]
    if fhir_schema and resource_type:
        element_type = fhir_schema.get_element_type(resource_type, property_path)
        if element_type in {"dateTime", "date", "instant", "Period"}:
            base = last_segment
            if base.endswith("DateTime"):
                base = base[:-8]
            return camel_to_snake(base) + "_date"

    return camel_to_snake(last_segment)


def camel_to_snake(name: str) -> str:
    """Convert CamelCase to snake_case.

    Kept here to avoid circular imports (types -> column_generation -> ast_utils -> types).
    """
    import re
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


# -------------------------------------------------------------------
# Component.where (BP) helpers - loaded from configuration
# -------------------------------------------------------------------

def _load_component_codes() -> dict:
    """Load component LOINC code mappings from config."""
    config_path = (
        Path(__file__).parent.parent
        / "resources" / "terminology" / "component_codes.json"
    )
    if config_path.exists():
        with open(config_path) as f:
            data = json.load(f)
            data.pop("_comment", None)
            return data
    return {}

_COMPONENT_CODES = _load_component_codes()

# FHIRPath strings and column names for component.where patterns, loaded from config
BP_COMPONENT_PROPERTY_PATHS = {
    entry["fhirpath"]
    for entry in _COMPONENT_CODES.values()
    if "fhirpath" in entry
}

_COMPONENT_FHIRPATH_TO_COLUMN: Dict[str, str] = {
    entry["fhirpath"]: entry["column"]
    for entry in _COMPONENT_CODES.values()
    if "fhirpath" in entry and "column" in entry
}

def is_component_where_pattern(property_path: str) -> bool:
    return "component.where(" in property_path

def resolve_component_column_name(property_path: str) -> Optional[str]:
    return _COMPONENT_FHIRPATH_TO_COLUMN.get(property_path)


def _is_plain_element_path(path: str) -> bool:
    """True for a plain dotted FHIR element path (no synthetic selector)."""
    return bool(path) and all(part.isidentifier() for part in path.split("."))


def _sanctioned_paths_for_column(
    fhir_schema: Optional[FHIRSchemaRegistry],
    column_name: str,
    paths: List[str],
) -> List[str]:
    """Keep only the paths this column is authorised to answer.

    ``property_to_column_name`` reduces a property to its LAST segment, so
    unrelated nested elements collide onto one column name: ``gender`` and
    ``contact.gender`` both map to column ``gender``; ``code.coding.code`` and
    ``component.code.coding.code`` both map to ``code``.
    ``is_valid_precomputed_column`` cannot catch this — it validates the column
    NAME for the resource type, not whether the PATH belongs to that name.

    Left alone, such a group becomes ``COALESCE(fhirpath_text(r,
    'contact.gender'), fhirpath_text(r, 'gender'))``: a column whose value is
    whichever path happens to be non-null first, i.e. the CONTACT's gender
    under the name ``gender``. It answers no member path correctly.

    ``fhir_schema._type_config["column_to_fhir_paths"]`` is the authoritative
    column -> element map (it already records the choice wildcard form
    ``value[x]``), so it decides membership. A path survives only if the map
    lists it, or lists its ``[x]`` choice wildcard.

    COMPONENT-WHERE COLUMNS ARE EXEMPT. Their paths are
    ``component.where(...).valueQuantity`` selectors whose column name comes
    from the SAME map for a DIFFERENT purpose (``value_quantity`` there means
    the ``value[x]`` choice, not "the component selected by this where"). The
    map cannot judge them, and dropping an arm silently changes the column's
    meaning: measured on CMS22, filtering
    ``COALESCE(where(8462-4), where(8480-6))`` down to one arm made the column
    single-path, hence newly reachable, hence read as DOUBLE where the caller
    needed text (``intervalContains(VARCHAR, DOUBLE)`` Binder Error). So the
    filter applies only to plain dotted element paths, which is the collision
    class it exists for.

    A group whose paths are ALL foreign keeps its first path: those columns are
    single-path already (the reason they are reachable today), and dropping the
    group would only move the column to the caller's fallback branch without
    changing what it computes.
    """
    if not paths:
        return paths
    if any(not _is_plain_element_path(path) for path in paths):
        # A synthetic selector (component.where(...), etc.) — not ours to judge.
        return paths
    sanctioned = (
        fhir_schema._type_config.get("column_to_fhir_paths", {}).get(column_name)
        if fhir_schema is not None
        else None
    )
    if not sanctioned:
        # No authority for this name (e.g. component.where columns): unchanged.
        return paths

    kept: List[str] = []
    for path in paths:
        for entry in sanctioned:
            if entry.endswith("[x]"):
                # 'value[x]' authorises every concrete arm: valueQuantity, ...
                base = entry[:-3]
                if path == base or (
                    path.startswith(base)
                    and len(path) > len(base)
                    and path[len(base)].isupper()
                ):
                    kept.append(path)
                    break
            elif path == entry:
                kept.append(path)
                break
    return kept or paths[:1]

# -------------------------------------------------------------------
# Column definition helpers
# -------------------------------------------------------------------

def is_choice_type_column(
    column_name: str,
    choice_type_prefixes: Optional[Set[str]] = None,
    fhir_schema: Optional[FHIRSchemaRegistry] = None,
) -> bool:
    prefixes = (
        choice_type_prefixes
        or (fhir_schema.choice_type_prefixes if fhir_schema else None)
        or {"value", "onset", "effective", "performed"}
    )
    lower = column_name.lower()
    return any(lower.startswith(prefix) or lower == prefix for prefix in prefixes)

def infer_sql_type_from_function(name: str) -> str:
    lower = name.lower()
    if "date" in lower:
        # CQL temporal values are now VARCHAR ISO 8601 strings to preserve
        # precision.  Using DATE here would cause type mismatches in COALESCE
        # and comparisons with VARCHAR CQL datetime literals.
        return "VARCHAR"
    if "bool" in lower:
        return "BOOLEAN"
    if "quantity" in lower or "number" in lower:
        return "DECIMAL"
    return "VARCHAR"

def infer_fhirpath_function(
    property_path: str,
    resource_type: Optional[str] = None,
    fhir_schema: Optional[FHIRSchemaRegistry] = None,
) -> str:
    """
    Infer the fhirpath_* function name for a property.

    Falls back to `fhirpath_text`.
    """
    if fhir_schema and resource_type:
        udf = fhir_schema.get_precomputed_udf_for_element(resource_type, property_path)
        if udf:
            return udf
    return "fhirpath_text"

@dataclass
class ColumnDefinition:
    column_name: str
    paths: List[str]
    fhirpath_function: str
    sql_type: str
    is_choice_type: bool

def build_column_definitions(
    resource_type: str,
    property_paths: Set[str],
    fhir_schema: Optional[FHIRSchemaRegistry] = None,
    column_mappings: Optional[Dict[str, str]] = None,
    choice_type_prefixes: Optional[Set[str]] = None,
) -> Dict[str, ColumnDefinition]:
    """
    Build column metadata for the given properties.
    """
    if fhir_schema is None:
        raise ValueError(
            "build_column_definitions requires fhir_schema. "
            "Ensure translator initializes FHIRSchemaRegistry via ModelConfig."
        )

    grouped: Dict[str, List[str]] = {}
    for prop in sorted(property_paths):
        col_name = resolve_component_column_name(prop)
        if col_name is None:
            col_name = property_to_column_name(
                prop, resource_type=resource_type,
                fhir_schema=fhir_schema, column_mappings=column_mappings,
            )
            if not fhir_schema.is_valid_precomputed_column(resource_type, col_name):
                continue
        grouped.setdefault(col_name, []).append(prop)

    result: Dict[str, ColumnDefinition] = {}
    for col_name, paths in grouped.items():
        paths = _sanctioned_paths_for_column(fhir_schema, col_name, paths)
        fhirpath_function = infer_fhirpath_function(paths[0], resource_type=resource_type, fhir_schema=fhir_schema)
        if any(is_component_where_pattern(p) for p in paths):
            fhirpath_function = "fhirpath_number"
        sql_type = infer_sql_type_from_function(fhirpath_function)
        result[col_name] = ColumnDefinition(
            column_name=col_name,
            paths=paths,
            fhirpath_function=fhirpath_function,
            sql_type=sql_type,
            is_choice_type=is_choice_type_column(
                col_name,
                choice_type_prefixes=choice_type_prefixes,
                fhir_schema=fhir_schema,
            ),
        )
    return result

def get_default_property_paths(
    resource_type: str,
    profile_url: Optional[str] = None,
    fhir_schema: Optional[FHIRSchemaRegistry] = None,
    profile_registry: Optional["ProfileRegistry"] = None,
) -> Set[str]:
    """
    Default property paths to precompute for translator-managed CTEs.
    """
    column_mappings = fhir_schema.column_mappings if fhir_schema else {}
    paths = set(column_mappings.keys())
    if profile_url and profile_registry:
        component_resource_types = profile_registry.component_resource_types
        if resource_type in component_resource_types:
            # Profile keywords (e.g., "blood-pressure") are loaded from JSON config.
            keywords = profile_registry.component_profile_keywords
            if any(kw in profile_url for kw in keywords):
                paths |= BP_COMPONENT_PROPERTY_PATHS
    return paths
