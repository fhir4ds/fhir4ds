"""Declarative mapping configuration for claims ingestion (AMUX-314).

Pure: parsing happens at the edge (``load_mapping_file`` is the only I/O and
lives here for lack of a better edge module — it opens exactly one file).
JSON always works; YAML is accepted only when ``pyyaml`` is installed and
raises a typed error otherwise — never a silent reinterpretation (design
finding A-010). Configs carry no raw SQL; only column names and literals.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal, localcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .contract import CONTRACT_TABLES, CONTRACT_VERSION
from .lifecycle import LifecycleError, LifecycleRules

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
        if self.column is not None and (not isinstance(self.column, str) or not self.column):
            raise MappingError(f"Binding for {self.field!r} requires a nonempty column name")
        if (self.column is None) == (self.literal is _NO_LITERAL):
            raise MappingError(
                f"Binding for {self.field!r} must set exactly one of "
                "'column' or 'literal'"
            )

    @classmethod
    def from_spec(cls, fname: str, spec: Any) -> Binding:
        if isinstance(spec, str):
            return cls(field=fname, column=spec)
        if isinstance(spec, dict):
            keys = set(spec)
            if keys == {"column"}:
                if not isinstance(spec["column"], str):
                    raise MappingError(f"Binding for {fname!r} requires a column name string")
                return cls(field=fname, column=spec["column"])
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
    lifecycle_rules: LifecycleRules = field(default_factory=LifecycleRules)
    gender_codes: dict[str, str] = field(default_factory=dict)

    def bindings(self, table: str) -> dict[str, Binding]:
        return self.tables.get(table, {})


def _coding_map(data: dict, name: str, required: tuple[str, ...]) -> dict[str, dict[str, str]]:
    mappings = data.get(name)
    if mappings is None:
        return {}
    if not isinstance(mappings, dict):
        raise MappingError(f"'{name}' must be an object")
    result = {}
    for key, coding in mappings.items():
        if not isinstance(coding, dict) or not all(
            isinstance(coding.get(field), str) and coding[field].strip()
            for field in required
        ):
            raise MappingError(f"'{name}' entry {key!r} must specify {', '.join(required)}")
        if any(
            field not in ("system", "code", "display", "version")
            or not isinstance(value, (str, int)) or isinstance(value, bool)
            or not str(value).strip()
            for field, value in coding.items()
        ):
            raise MappingError(f"'{name}' entry {key!r} has an invalid coding field")
        result[str(key)] = {field: str(value) for field, value in coding.items()}
    return result


def mapping_from_dict(data: Any) -> MappingConfig:
    """Validate a mapping configuration (a decoded JSON/YAML object) into a
    :class:`MappingConfig`.

    Raises:
        MappingError: the document is not an object, a required key is missing,
        a table or column is unknown to the contract, or the declared
        ``contract_version`` is not this converter's.
    """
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

    source = data.get("source", {})
    if source is None:
        source = {}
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

    if not {"medical_header", "pharmacy_claim", "eligibility"}.intersection(tables):
        raise MappingError(
            "a claims mapping must bind at least one of "
            "'medical_header', 'pharmacy_claim' or 'eligibility'"
        )

    if not {"medical_header", "pharmacy_claim"}.intersection(tables) and {"medical_line", "diagnosis", "procedure"}.intersection(tables):
        raise MappingError("medical claim children require medical_header")

    rules_data = data.get("lifecycle_rules")
    if rules_data is not None and not isinstance(rules_data, dict):
        raise MappingError("'lifecycle_rules' must be an object")
    try:
        lifecycle_rules = LifecycleRules.from_mapping(rules_data)
    except (LifecycleError, TypeError, ValueError) as exc:
        raise MappingError(f"Invalid lifecycle rules: {exc}") from exc
    for table in ("medical_header", "pharmacy_claim"):
        if table not in tables:
            continue
        for field_name in (
            lifecycle_rules.version_field,
            lifecycle_rules.adjustment_field,
            lifecycle_rules.final_action_field,
            lifecycle_rules.cancel_field,
        ):
            if CONTRACT_TABLES[table].field(field_name) is None:
                raise MappingError(f"Lifecycle rule references unknown {table} field {field_name!r}")

    gender_codes = data.get("gender_codes", {})
    if not isinstance(gender_codes, dict) or any(
        value not in ("male", "female", "other", "unknown")
        for value in gender_codes.values()
    ):
        raise MappingError(
            "'gender_codes' must map source codes to male, female, other or unknown"
        )

    claim_type_bindings = data.get("claim_type_bindings")
    if claim_type_bindings is None:
        claim_type_bindings = {}
    if not isinstance(claim_type_bindings, dict) or any(
        not isinstance(value, str) or not value.strip() for value in claim_type_bindings.values()
    ):
        raise MappingError("'claim_type_bindings' must map source codes to profile names")
    identity = {
        "mapping_id": data["mapping_id"],
        "mapping_version": data.get("mapping_version", "1"),
        "source_system": data["source_system"],
        "delivery_id": data.get("delivery_id", "delivery-1"),
    }
    for name, value in identity.items():
        if not isinstance(value, (str, int)) or isinstance(value, bool) or not str(value).strip():
            raise MappingError(f"'{name}' must be a nonempty string or integer")

    return MappingConfig(
        mapping_id=str(identity["mapping_id"]),
        mapping_version=str(identity["mapping_version"]),
        source_system=str(identity["source_system"]),
        contract_version=contract_version,
        delivery_id=str(identity["delivery_id"]),
        tables=tables,
        source=source,
        code_systems=_coding_map(data, "code_systems", ("system",)),
        claim_type_codings=_coding_map(data, "claim_type_codings", ("system", "code")),
        claim_type_bindings={str(k): v for k, v in claim_type_bindings.items()},
        lifecycle_rules=lifecycle_rules,
        gender_codes={str(k).strip().lower(): v for k, v in gender_codes.items()},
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
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise MappingError(f"mapping config {p.name} is not valid YAML") from exc
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise MappingError(f"mapping config {p.name} is not valid JSON: {exc}") from exc
    return mapping_from_dict(data)


#: digits with an optional sign and fraction: the decimal lexical form of an authored value
_NUMBER_TEXT = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$")

# Fields the converter/lifecycle derive — they may be left unbound even when
# the contract marks them required for output shape.
_DERIVED_FIELDS: dict[str, tuple[str, ...]] = {}


def _coerce(field_type: str, value: Any) -> Any:
    """Canonical scalar coercion across input providers.

    Empty values remain absent; malformed nonempty values fail before resource
    generation. Codes and identifiers are strings, including leading zeroes.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if field_type in ("integer", "decimal"):
        if isinstance(value, str):
            # QA-D17-004 (v0.0.33): authored text is read with the decimal
            # lexical form only. ``Decimal`` itself accepts ``1_250`` and
            # ``1e2``, which a claims feed never writes as a decimal (the FHIR
            # ``decimal`` lexical form has no exponent and no digit grouping),
            # and ``1,250.00`` already failed for the same reason. An engine
            # number (int, float, Decimal) is the engine's own value.
            if _NUMBER_TEXT.fullmatch(value.strip()) is None:
                raise ValueError("invalid decimal value")
        number = Decimal(str(value).strip())
        if not number.is_finite():
            raise ValueError("nonfinite number")
        if field_type == "integer":
            if number != number.to_integral_value():
                raise ValueError("nonintegral number")
            if not -(2**31) <= number <= 2**31 - 1:
                raise ValueError("integer outside FHIR R4 integer range")
            return int(number)
        # Decimal.normalize() rounds at the active decimal context precision.
        # Preserve all source digits even when a warehouse uses DECIMAL(38, n).
        with localcontext() as context:
            context.prec = max(context.prec, len(number.as_tuple().digits))
            return str(number.normalize())
    if field_type == "date":
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        text = str(value).strip()
        if len(text) == 8 and text.isascii() and text.isdigit():
            text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
        return date.fromisoformat(text).isoformat()
    if field_type == "boolean":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "y", "yes"):
            return True
        if text in ("0", "false", "n", "no"):
            return False
        raise ValueError("invalid Boolean")
    if not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("expected scalar string value")
    return str(value).strip() or None


def normalize_rows(
    table: str, raw_rows: Iterable[dict[str, Any]], mapping: MappingConfig
) -> list[dict[str, Any]]:
    """Apply bindings: source columns/literals -> contract field names.

    Pure transformation. Missing optional values read as ``None`` and unknown
    extra source columns are dropped. Malformed nonempty scalars raise a typed
    mapping error rather than silently disappearing. Source schema validation
    is performed by the table provider before calling this function.
    """
    from .contract import get_table

    contract_table = get_table(table)
    bindings = mapping.tables.get(table)
    if bindings is None:
        return []
    normalized: list[dict[str, Any]] = []
    from decimal import DecimalException

    for row_number, row in enumerate(raw_rows, start=1):
        out: dict[str, Any] = {}
        for fname, binding in bindings.items():
            if binding.column is not None:
                raw = row.get(binding.column)
            else:
                raw = binding.literal
            field = contract_table.field(fname)
            try:
                out[fname] = _coerce(field.type if field else "string", raw)
            except (TypeError, ValueError, DecimalException, OverflowError) as exc:
                raise MappingError(
                    f"table {table!r}, row {row_number}: field {fname!r} "
                    f"has invalid {field.type if field else 'string'} value"
                ) from exc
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
