"""fhir4ds.claims — claims-to-FHIR mapping and ingestion (AMUX-314).

Public surface. The pure modules (contract, mapping, identity, lifecycle,
convert, report) carry the domain; ``sources``/``preflight``/``cli`` are the
infrastructure. See ``fhir4ds/claims/README.md``.
"""

from __future__ import annotations

from .contract import CONTRACT_TABLES, CONTRACT_VERSION, ContractTable, get_table
from .convert import ConversionResult, convert_tables
from .identity import resource_id
from .lifecycle import ClaimVersion, LifecycleRules, active_state
from .mapping import (
    Binding,
    MappingConfig,
    MappingError,
    load_mapping_file,
    mapping_from_dict,
    normalize_rows,
)
from .report import ConversionReport, CoverageItem, Finding, PreflightReport
from .sources import (
    DuckDBProvider,
    FileProvider,
    PostgresProvider,
    ProviderError,
    TableProvider,
    fetch_tables,
    provider_from_spec,
)

__all__ = [
    "CONTRACT_TABLES",
    "CONTRACT_VERSION",
    "Binding",
    "ClaimVersion",
    "ConversionReport",
    "ConversionResult",
    "ContractTable",
    "CoverageItem",
    "DuckDBProvider",
    "FileProvider",
    "Finding",
    "LifecycleRules",
    "MappingConfig",
    "MappingError",
    "PostgresProvider",
    "PreflightReport",
    "ProviderError",
    "TableProvider",
    "active_state",
    "convert_tables",
    "fetch_tables",
    "get_table",
    "load_mapping_file",
    "mapping_from_dict",
    "normalize_rows",
    "provider_from_spec",
    "resource_id",
]
