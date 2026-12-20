"""Declarative mapping configuration for claims ingestion (AMUX-314).

Pure: parsing happens at the edge (``load_mapping_file`` is the only I/O and
lives here for lack of a better edge module — it opens exactly one file).
JSON always works; YAML is accepted only when ``pyyaml`` is installed and
raises a typed error otherwise — never a silent reinterpretation (design
finding A-010). Configs carry no raw SQL; only column names and literals.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .contract import CONTRACT_TABLES, CONTRACT_VERSION

_MAPPING_FORMAT_ERROR = (
    "mapping config must be a JSON object with a 'mapping_id', a 'source_system'"
    " and a 'tables' block mapping contract tables to column bindings"
)


class MappingError(ValueError):
    """Typed error for an invalid mapping configuration."""


class _Literal:
    pass


_NO_LITERAL = _Literal()


@dataclass(frozen=True)
class Binding:
    """One contract field bound to a source column or a literal value."""

    field: str
    column: str | None = None
    literal: Any = _NO_LITERAL

    def __post_init__(self) -> None:
        if (self.column is None) == (self.literal is _NO_LITERAL):
            raise MappingError(
                f"Binding for {self.field!r} must set exactly one of "
                "'column' or 'literal'"
            )

    @classmethod
    def from_spec(cls, fname: str, spec: Any) -> "Binding":
        if isinstance(spec, str):
            return cls(field=fname, column=spec)
        if isinstance(spec, dict):
            keys = set(spec)
            if keys == {"column"}:
                return cls(field=fname, column=str(spec["column"]))
            if keys == {"literal"}:
                return cls(field=fname, literal=spec["literal"])
        raise MappingError(
            f"Binding for {fname!r} must be a column name string or "
            "{'column': ...} or {'literal': ...}; got "
            f"{spec!r}"
        )


@dataclass(frozen=True)
class MappingConfig:
    """A validated, versioned mapping from a source feed to the contract."""

    mapping_id: str
    mapping_version: str
    source_system: str
    contract_version: str
    delivery_id: str
    tables: dict[str, dict[str, Binding]]
    source: dict[str, Any] = field(default_factory=dict)
    code_systems: dict[str, dict[str, str]] = field(default_factory=dict)
    claim_type_codings: dict[str, dict[str, str]] = field(default_factory=dict)
    claim_type_bindings: dict[str, str] = field(default_factory=dict)

    def bindings(self, table: str) -> dict[str, Binding]:
        return self.tables.get(table, {})


def mapping_from_dict(data: Any) -> MappingConfig:
    if not isinstance(data, dict):
        raise MappingError(_MAPPING_FORMAT_ERROR)
    for key in ("mapping_id", "source_system", "tables"):
        if key not in data:
            raise MappingError(f"mapping config is missing required key {key!r}")

    contract_version = str(data.get("contract_version", CONTRACT_VERSION))
    if contract_version != CONTRACT_VERSION:
        raise MappingError(
            f"mapping targets contract version {contract_version!r} but the "
            f"installed claims contract is {CONTRACT_VERSION!r}; regenerate "
            "the mapping against the installed contract"
        )

    tables_raw = data["tables"]
    if not isinstance(tables_raw, dict):
        raise MappingError("'tables' must be an object of table -> bindings")

    source = data.get("source") or {}
    if not isinstance(source, dict):
        raise MappingError("'source', when present, must be an object describing the input provider")

    tables: dict[str, dict[str, Binding]] = {}
    for table_name, bindings_raw in tables_raw.items():
        if table_name not in CONTRACT_TABLES:
            raise MappingError(
                f"mapping binds unknown contract table {table_name!r}; "
                f"valid tables: {sorted(CONTRACT_TABLES)}"
            )
        if not isinstance(bindings_raw, dict):
            raise MappingError(
                f"bindings for table {table_name!r} must be an object"
            )
        contract_table = CONTRACT_TABLES[table_name]
        bindings: dict[str, Binding] = {}
        for fname, spec in bindings_raw.items():
            if contract_table.field(fname) is None:
                raise MappingError(
                    f"mapping binds unknown field {fname!r} on contract table "
                    f"{table_name!r}; valid fields: {contract_table.field_names}"
                )
            bindings[fname] = Binding.from_spec(fname, spec)
        missing = [
            f
            for f in contract_table.required_fields
            if f not in bindings and f not in _DERIVED_FIELDS.get(table_name, ())
        ]
        if missing:
            raise MappingError(
                f"mapping for table {table_name!r} does not bind required "
                f"fields {missing}"
            )
        tables[table_name] = bindings

    if "medical_header" not in tables and "pharmacy_claim" not in tables:
        raise MappingError(
            "a claims mapping must bind at least one of "
            "'medical_header' or 'pharmacy_claim'"
        )

    return MappingConfig(
        mapping_id=str(data["mapping_id"]),
        mapping_version=str(data.get("mapping_version", "1")),
        source_system=str(data["source_system"]),
        contract_version=contract_version,
        delivery_id=str(data.get("delivery_id", "delivery-1")),
        tables=tables,
        source=source,
        code_systems={
            str(k): {str(k2): str(v2) for k2, v2 in v.items()}
            for k, v in (data.get("code_systems") or {}).items()
        },
        claim_type_codings={
            str(k): {str(k2): str(v2) for k2, v2 in v.items()}
            for k, v in (data.get("claim_type_codings") or {}).items()
        },
        claim_type_bindings={
            str(k): str(v) for k, v in (data.get("claim_type_bindings") or {}).items()
        },
    )


def load_mapping_file(path: str | Path) -> MappingConfig:
    """Load a JSON or YAML mapping config. YAML requires ``pyyaml``."""
    p = Path(path)
    suffix = p.suffix.lower()
    text = p.read_text(encoding="utf-8")
    if suffix in (".yaml", ".yml"):
        try:
            import yaml  # optional dependency by design
        except ImportError as exc:
            raise MappingError(
                f"mapping config {p.name} is YAML but no YAML library is "
                "installed; install pyyaml or use a .json mapping"
            ) from exc
        data = yaml.safe_load(text)
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise MappingError(f"mapping config {p.name} is not valid JSON: {exc}") from exc
    return mapping_from_dict(data)


# Fields the converter/lifecycle derive — they may be left unbound even when
# the contract marks them required for output shape.
_DERIVED_FIELDS: dict[str, tuple[str, ...]] = {}


def _coerce(field_type: str, value: Any) -> Any:
    """Canonical scalar coercion so every source kind yields identical rows.

    CSV auto-typing, Parquet and database columns arrive with different
    Python types (int vs str, Decimal vs float, '' vs NULL); the contract
    field type is the single authority.
    """
    from datetime import date, datetime
    from decimal import Decimal, InvalidOperation

    if value is None:
        return None
    if field_type == "integer":
        if isinstance(value, bool):
            return int(value)
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if field_type == "decimal":
        try:
            return str(Decimal(str(value)).normalize())
        except (InvalidOperation, ValueError, TypeError):
            return None
    if field_type == "date":
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        text = str(value).strip()
        return text or None
    if field_type == "boolean":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "y", "yes"):
            return True
        if text in ("0", "false", "n", "no"):
            return False
        return None
    # string
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    return text or None


def normalize_rows(
    table: str, raw_rows: list[dict[str, Any]], mapping: MappingConfig
) -> list[dict[str, Any]]:
    """Apply bindings: source columns/literals -> contract field names.

    Pure transformation. Missing optional columns read as ``None``; unknown
    extra source columns are dropped. Values are coerced to the contract
    field's canonical type so every input source yields identical rows.
    """
    from .contract import get_table

    contract_table = get_table(table)
    bindings = mapping.tables.get(table)
    if bindings is None:
        return []
    normalized: list[dict[str, Any]] = []
    for row in raw_rows:
        out: dict[str, Any] = {}
        for fname, binding in bindings.items():
            if binding.column is not None:
                raw = row.get(binding.column)
            else:
                raw = binding.literal
            field = contract_table.field(fname)
            out[fname] = _coerce(field.type if field else "string", raw)
        normalized.append(out)
    return normalized


__all__ = [
    "Binding",
    "MappingConfig",
    "MappingError",
    "load_mapping_file",
    "mapping_from_dict",
    "normalize_rows",
]
