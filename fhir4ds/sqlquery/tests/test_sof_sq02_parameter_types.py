"""QA-11-002 — `parameter.type` is bound to FHIRTypes, so the PARSER accepts every FHIR type.

The profile's differential: `parameter.type 1..1 code … Binding: FHIRTypes (required): a FHIR
type, including resources and data types`. The parser refused anything outside a 22-entry
primitive registry, so a conformant shared Library declaring `Quantity`/`Coding`/`Reference`/
`Patient` could not even be parsed here. Binding is the point where this runtime states its own
capability — a typed `SQLQueryTypeError` naming the parameter and the declared type, never a
silent pass-through.
"""

from __future__ import annotations

import base64
import json

import pytest

from .. import SQLQuery, SQLQueryParseError, SQLQueryRunner, SQLQueryTypeError, parse_library

OFFICIAL_Q = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _lib(*, sql: str = "SELECT 1 AS x", **extra):
    lib = {
        "resourceType": "Library",
        "id": "t",
        "meta": {"profile": [OFFICIAL_Q]},
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "content": [{"contentType": "application/sql", "data": _b64(sql)}],
    }
    lib.update(extra)
    return lib



WIDER_FHIR_TYPES = [
    "Quantity", "CodeableConcept", "Coding", "HumanName", "Ratio",
    "Reference", "Patient", "Age", "Period", "Annotation",
]


class TestParameterTypeBindingIsFhirTypes:
    """``parameter.type`` is bound to FHIRTypes: resources and data types are legal."""

    @pytest.mark.parametrize("ptype", WIDER_FHIR_TYPES)
    def test_wider_fhir_type_parses(self, ptype):
        parsed = parse_library(
            _lib(parameter=[{"name": "p", "type": ptype, "use": "in"}])
        )
        assert parsed.parameter[0].type == ptype

    def test_unknown_type_is_still_refused_at_parse(self):
        with pytest.raises(SQLQueryParseError, match="FHIR type"):
            parse_library(
                _lib(parameter=[{"name": "p", "type": "not-a-fhir-type", "use": "in"}])
            )

    def test_primitive_types_still_parse(self):
        parsed = parse_library(_lib(parameter=[{"name": "p", "type": "dateTime", "use": "in"}]))
        assert parsed.parameter[0].type == "dateTime"

    def test_a_type_the_runtime_cannot_bind_is_a_typed_refusal_naming_it(self, duckdb_con):
        """Never a silent pass-through: the declared type is what the error names."""
        lib = parse_library(
            _lib(sql="SELECT $p AS v", parameter=[{"name": "p", "type": "Quantity", "use": "in"}])
        )
        runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda canonical: None)
        with pytest.raises(SQLQueryTypeError) as exc:
            runner.execute(lib, {"p": {"value": 1}})
        assert "'p'" in str(exc.value)
        assert "Quantity" in str(exc.value)
        assert "cannot be bound" in str(exc.value)

    def test_a_primitive_binds(self, duckdb_con):
        lib = parse_library(
            _lib(sql="SELECT $p AS v", parameter=[{"name": "p", "type": "integer", "use": "in"}])
        )
        runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda canonical: None)
        assert runner.execute(lib, {"p": 7}) == [(7,)]


