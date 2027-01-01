"""FHIR ``Parameters`` request parsing for the operation endpoints.

SQL-on-FHIR v2 operations take their input as a ``Parameters`` resource in the
request body (``Content-Type: application/fhir+json``), with parameter values
in the ``value[x]`` element matching each parameter's declared type. This
module turns that body into a typed bag and validates it against a per-
operation parameter table.

Design rules:

* FHIR resources stay plain dicts — no pydantic FHIR models.
* Only the parameters an operation declares are accepted. Unknown names and
  known-but-unsupported names are rejected with the IG's 400 forms.
* Type checking is structural against the declared ``value[x]``; a value in
  the wrong ``value[x]`` element is a 400 ``value``/``invalid`` error naming
  what was supplied.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from fastapi import Request
from starlette.requests import ClientDisconnect

from .errors import bad_request, missing, unsupported

#: ``value[x]`` element(s) accepted for each declared parameter type.
#: ``reference`` accepts the reference-ish primitives because servers commonly
#: receive a bare URL where a Reference is declared; ``resource``/``parameters``
#: carry the nested resource in ``Parameters.parameter.resource``.
VALUE_FIELDS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "code": ("valueCode",),
    "boolean": ("valueBoolean",),
    "integer": ("valueInteger",),
    "string": ("valueString",),
    "instant": ("valueInstant",),
    "date": ("valueDate",),
    "reference": ("valueReference", "valueCanonical", "valueUri", "valueString"),
    "resource": (),
    "parameters": (),
}

RESOURCE_VALUED_TYPES = frozenset({"resource", "parameters"})


#: Types whose value is one text field. DERIVED from ``VALUE_FIELDS_BY_TYPE``: a second,
#: hand-kept list of types meant that a type added to the table was still rejected here.
TEXT_VALUED_TYPES = frozenset(
    t for t, fields in VALUE_FIELDS_BY_TYPE.items()
    if fields and t not in ("boolean", "integer", "reference")
)


def _check_date_text(name: str, text: str) -> None:
    """Reject anything that is not a FHIR date: YYYY, YYYY-MM or a real YYYY-MM-DD."""
    parts = text.split("-")
    if not re.fullmatch(r"\d{4}(-\d{2}){0,2}", text, re.ASCII) or not _is_calendar_day(
        parts[0],
        parts[1] if len(parts) >= 2 else "01",
        parts[2] if len(parts) == 3 else "01",
    ):
        raise bad_request(
            f"parameter {name!r} must be a FHIR date (YYYY, YYYY-MM or YYYY-MM-DD); "
            f"got {text!r}",
            expression=[name],
        )


def _is_calendar_day(year: str, month: str, day: str) -> bool:
    try:
        date(int(year), int(month), int(day))
    except ValueError:
        return False
    return True


def _coerce_query_value(raw: Any, spec: ParameterSpec) -> Any:
    """Coerce one query-string scalar to its declared FHIR value type."""
    text = raw if isinstance(raw, str) else str(raw)
    if spec.value_type == "integer":
        try:
            return int(text)
        except ValueError:
            raise bad_request(
                f"query parameter {spec.name!r} must be an integer; got {text!r}",
                expression=[spec.name],
            ) from None
    if spec.value_type == "date":
        _check_date_text(spec.name, text)
    if spec.value_type == "boolean":
        lowered = text.lower()
        if lowered in ("true", "false"):
            return lowered == "true"
        raise bad_request(
            f"query parameter {spec.name!r} must be true/false; got {text!r}",
            expression=[spec.name],
        )
    return text


@dataclass(frozen=True)
class ParameterSpec:
    """One declared operation parameter."""

    name: str
    value_type: str
    supported: bool = True
    documentation: str = ""

    def __post_init__(self) -> None:
        if self.value_type not in VALUE_FIELDS_BY_TYPE:
            raise ValueError(
                f"Unsupported parameter type {self.value_type!r} for {self.name!r}; "
                f"expected one of {sorted(VALUE_FIELDS_BY_TYPE)}"
            )


class ParametersBag:
    """Parsed, validated access to a request ``Parameters`` resource."""

    def __init__(self, entries: Mapping[str, dict]) -> None:
        self._entries: dict[str, dict] = dict(entries)

    # -- construction ----------------------------------------------------

    @classmethod
    def from_body(cls, body: Any, *, label: str = "request body") -> ParametersBag:
        """Parse a request body into a bag.

        Accepts ``None``/empty (no parameters), raw bytes (any content type),
        a JSON string, or an already-decoded dict (FastAPI decodes
        ``application/json`` / ``application/fhir+json`` bodies itself).
        """
        payload = decode_json_body(body, label=label)
        if payload is None:
            return cls({})
        if not isinstance(payload, dict):
            raise bad_request(
                f"{label} must be a FHIR Parameters resource; got {type(payload).__name__}",
                code="structure",
            )
        resource_type = payload.get("resourceType")
        if resource_type != "Parameters":
            raise bad_request(
                f"{label} must be a FHIR Parameters resource; got resourceType "
                f"{resource_type!r}",
                code="structure",
            )
        raw_parameters = payload.get("parameter")
        if raw_parameters is None:
            return cls({})
        if not isinstance(raw_parameters, list):
            raise bad_request(
                "Parameters.parameter must be an array", expression=["parameter"], code="structure"
            )
        entries: dict[str, dict] = {}
        for index, entry in enumerate(raw_parameters):
            where = [f"parameter[{index}]"]
            if not isinstance(entry, dict):
                raise bad_request(
                    f"{label} parameter[{index}] must be an object",
                    expression=where,
                    code="structure",
                )
            name = entry.get("name")
            if not isinstance(name, str) or not name:
                raise bad_request(
                    f"{label} parameter[{index}].name must be a non-empty string",
                    expression=where + ["name"],
                    code="structure",
                )
            if name in entries:
                raise bad_request(
                    f"parameter {name!r} appears more than once in {label}",
                    expression=where,
                    code="invalid",
                )
            entries[name] = entry
        return cls(entries)

    def merge_query(
        self, query: Any, specs: tuple[ParameterSpec, ...]
    ) -> ParametersBag:
        """Overlay query-string operation parameters onto this bag.

        FHIR convention: operation parameters may arrive in the query string
        (``?_format=csv&_limit=2&status=free``). A name present in both the
        body and the query string is an ambiguity and a 400 — the body does
        not silently win. Values are strings, coerced to the parameter's
        declared type; resource-valued parameters (``queryResource`` etc.)
        cannot arrive by query string and are rejected. Unknown and
        known-but-unsupported query names are rejected exactly like their
        body-path counterparts — a typo'd name (``?limitt=``) must surface as
        a 400 naming the mistake, never silently change the result set.
        """
        spec_by_name = {spec.name: spec for spec in specs}
        additions: dict[str, dict] = {}
        for raw_name, raw_value in query.multi_items() if hasattr(query, "multi_items") else query.items():
            name = str(raw_name)
            if name in additions:
                raise bad_request(
                    f"query parameter {name!r} appears more than once; "
                    "operation parameters are single-valued",
                    expression=[name],
                    code="invalid",
                )
            if name in self._entries:
                raise bad_request(
                    f"parameter {name!r} appears in both the body and the "
                    "query string; specify it once",
                    expression=[name],
                )
            spec = spec_by_name.get(name)
            if spec is None:
                raise bad_request(
                    f"Unknown parameter {name!r}. Supported parameters: "
                    f"{', '.join(sorted(spec_by_name))}",
                    expression=[name],
                )
            if not spec.supported:
                raise unsupported(
                    f"The server does not support the {name} parameter", expression=[name]
                )
            if not VALUE_FIELDS_BY_TYPE[spec.value_type]:
                raise bad_request(
                    f"parameter {name!r} carries a resource and cannot be "
                    "passed in the query string",
                    expression=[name],
                )
            value_field = VALUE_FIELDS_BY_TYPE[spec.value_type][0]
            additions[name] = {value_field: _coerce_query_value(raw_value, spec)}
        return ParametersBag({**self._entries, **additions})

    @classmethod
    def _from_body_impl(cls, body: Any, label: str) -> ParametersBag:
        payload = decode_json_body(body, label=label)
        if payload is None:
            return cls({})
        if not isinstance(payload, dict):
            raise bad_request(
                f"{label} must be a FHIR Parameters resource; got {type(payload).__name__}",
                code="structure",
            )
        resource_type = payload.get("resourceType")
        if resource_type != "Parameters":
            raise bad_request(
                f"{label} must be a FHIR Parameters resource; got resourceType "
                f"{resource_type!r}",
                code="structure",
            )
        raw_parameters = payload.get("parameter")
        if raw_parameters is None:
            return cls({})
        if not isinstance(raw_parameters, list):
            raise bad_request(
                "Parameters.parameter must be an array", expression=["parameter"], code="structure"
            )
        entries: dict[str, dict] = {}
        for index, entry in enumerate(raw_parameters):
            where = [f"parameter[{index}]"]
            if not isinstance(entry, dict):
                raise bad_request(
                    "Parameters.parameter entries must be objects",
                    expression=where,
                    code="structure",
                )
            name = entry.get("name")
            if not isinstance(name, str) or not name:
                raise bad_request(
                    "Parameters.parameter entries require a non-empty string name",
                    expression=where,
                    code="structure",
                )
            if name in entries:
                raise bad_request(
                    f"Parameter {name!r} appears more than once; "
                    f"operation parameters are single-valued",
                    expression=[name],
                    code="structure",
                )
            entries[name] = entry
        return cls(entries)

    # -- validation ------------------------------------------------------

    def names(self) -> frozenset[str]:
        return frozenset(self._entries)

    def has(self, name: str) -> bool:
        return name in self._entries

    def validate(self, specs: Sequence[ParameterSpec]) -> None:
        """Reject unknown and known-but-unsupported parameter names."""
        known = {spec.name: spec for spec in specs}
        for name in self._entries:
            spec = known.get(name)
            if spec is None:
                raise bad_request(
                    f"Unknown parameter {name!r}. Supported parameters: "
                    f"{', '.join(sorted(known))}",
                    expression=[name],
                )
            if not spec.supported:
                raise unsupported(
                    f"The server does not support the {name} parameter", expression=[name]
                )

    def require_one_of(self, names: Sequence[str]) -> str:
        """Return the single supplied name from ``names``.

        Raises the IG's 400 ``required`` error when none is supplied and a 400
        ``invalid`` when more than one is.
        """
        supplied = [name for name in names if name in self._entries]
        if not supplied:
            joined = " or ".join(names)
            raise missing(
                f"Either {joined} parameter is required when invoking this operation "
                f"at type or system level",
                expression=list(names),
            )
        if len(supplied) > 1:
            raise bad_request(
                f"Parameters {' and '.join(supplied)} are mutually exclusive; supply exactly one",
                expression=supplied,
            )
        return supplied[0]

    def forbid(self, names: Sequence[str]) -> None:
        """Reject parameters the instance level must not accept."""
        supplied = [name for name in names if name in self._entries]
        if supplied:
            raise bad_request(
                f"Parameter {supplied[0]!r} is not allowed when invoking this operation "
                f"at instance level; the resource is identified by the request path",
                expression=supplied,
            )

    # -- typed accessors -------------------------------------------------

    def _raw(self, name: str) -> dict | None:
        return self._entries.get(name)

    def _entry(self, spec: ParameterSpec) -> dict | None:
        return self._entries.get(spec.name)

    def value(self, spec: ParameterSpec) -> Any:
        """Return the typed value for ``spec``, or ``None`` when not supplied."""
        entry = self._entry(spec)
        if entry is None:
            return None
        if spec.value_type in RESOURCE_VALUED_TYPES:
            resource = entry.get("resource")
            if not isinstance(resource, dict):
                raise bad_request(
                    f"Parameter {spec.name!r} must supply a nested resource in "
                    f"Parameters.parameter.resource",
                    expression=[spec.name],
                    code="structure",
                )
            return resource
        accepted = VALUE_FIELDS_BY_TYPE[spec.value_type]
        for field in accepted:
            if field in entry:
                return _coerce_value(spec, field, entry[field])
        supplied = sorted(key for key in entry if key.startswith("value"))
        raise bad_request(
            f"Parameter {spec.name!r} expects a {spec.value_type} value "
            f"({accepted[0]}); got {', '.join(supplied) or 'no value element'}",
            expression=[spec.name],
            code="value",
        )

    def code(self, spec: ParameterSpec) -> str | None:
        value = self.value(spec)
        return None if value is None else str(value)

    def boolean(self, spec: ParameterSpec) -> bool | None:
        return self.value(spec)

    def integer(self, spec: ParameterSpec) -> int | None:
        return self.value(spec)

    def text(self, spec: ParameterSpec) -> str | None:
        value = self.value(spec)
        return None if value is None else str(value)


def _coerce_value(spec: ParameterSpec, field: str, raw: Any) -> Any:
    """Validate one ``value[x]`` payload against the declared type."""
    name = spec.name
    if spec.value_type == "boolean":
        if not isinstance(raw, bool):
            raise _type_error(name, spec, field, raw, "a JSON boolean")
        return raw
    if spec.value_type == "integer":
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise _type_error(name, spec, field, raw, "a JSON integer")
        return raw
    if spec.value_type in TEXT_VALUED_TYPES:
        if not isinstance(raw, str):
            raise _type_error(name, spec, field, raw, "a JSON string")
        if spec.value_type == "date":
            _check_date_text(name, raw)
        return raw
    if spec.value_type == "reference":
        if field == "valueReference":
            if not isinstance(raw, dict):
                raise _type_error(name, spec, field, raw, "a Reference object")
            reference = raw.get("reference")
            if not isinstance(reference, str) or not reference:
                raise bad_request(
                    f"Parameter {name!r} valueReference requires a non-empty reference",
                    expression=[name],
                    code="value",
                )
            return reference
        if not isinstance(raw, str):
            raise _type_error(name, spec, field, raw, "a reference string")
        return raw
    raise bad_request(  # pragma: no cover - ParameterSpec blocks this
        f"Parameter {name!r} has unsupported type {spec.value_type!r}",
        expression=[name],
        code="structure",
    )


def _type_error(
    name: str, spec: ParameterSpec, field: str, raw: Any, expected: str
) -> Exception:
    return bad_request(
        f"Parameter {name!r} expects {expected} in {field}; "
        f"got {type(raw).__name__}",
        expression=[name],
        code="value",
    )


def _refuse_non_finite(payload: Any, label: str) -> None:
    """RFC 8259 §6: ``NaN``, ``Infinity`` and ``-Infinity`` are not JSON. Python's
    decoder accepts the tokens, so a body that reached a dict is walked too."""
    stack = [payload]
    while stack:
        value = stack.pop()
        if isinstance(value, float) and not math.isfinite(value):
            raise bad_request(
                f"{label} contains {value!r}: NaN and Infinity are not JSON numbers "
                "(RFC 8259 §6)",
                code="structure",
            )
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)


def _refuse_constant(token: str) -> Any:
    raise ValueError(f"{token} is not a JSON number (RFC 8259 §6)")


class DuplicateJsonKey(ValueError):
    """A JSON object repeated one of its keys; ``key`` names it."""

    def __init__(self, key: str) -> None:
        super().__init__(f"duplicate JSON object key {key!r}")
        self.key = key


def _refuse_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """``json.loads`` hook: a repeated object key is an error, not last-wins.

    RFC 8259 §7: "The names within an object SHOULD be unique." On a clinical
    write surface a duplicated field is a client bug the server must not turn
    into stored data.
    """
    decoded: dict[str, Any] = {}
    for key, value in pairs:
        if key in decoded:
            raise DuplicateJsonKey(key)
        decoded[key] = value
    return decoded


#: The media types whose request bodies are JSON on this surface.
JSON_CONTENT_TYPES = ("application/fhir+json", "application/json")

#: ASGI ``scope["state"]`` key under which ``GuardMiddleware`` publishes the
#: document it parsed from the raw request body (see :func:`parsed_json_body`).
JSON_BODY_SCOPE_KEY = "fhir4ds.json_body"


def parse_json_body(raw: bytes, *, label: str = "request body") -> Any:
    """Decode the RAW request bytes into a JSON document — the one parse.

    RFC 8259 §8.1: JSON text is Unicode; the ``json`` module's encoding
    detection (BOM, then the pattern of NULs in the first four bytes —
    UTF-8, UTF-16-LE/BE, UTF-32-LE/BE) is applied to the bytes, so a body
    in any of those encodings is read the same way, never last-wins through
    a framework decode. §6: ``NaN`` / ``Infinity`` are not JSON. §7: "The
    names within an object SHOULD be unique" — a repeated key is a 400
    ``structure`` naming it, not a silent overwrite of stored data.
    """
    encoding = json.detect_encoding(raw)
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError as exc:
        raise bad_request(
            f"{label} is not valid {encoding}: {exc.reason} at byte {exc.start}",
            code="structure",
        ) from None
    if not text.strip():
        return None
    try:
        return json.loads(
            text, parse_constant=_refuse_constant, object_pairs_hook=_refuse_duplicate_pairs
        )
    except DuplicateJsonKey as exc:
        raise bad_request(
            f"{label} repeats the JSON object key {exc.key!r}", code="structure"
        ) from None
    except json.JSONDecodeError as exc:
        raise bad_request(
            f"{label} is not valid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}",
            code="structure",
        ) from None
    except ValueError as exc:  # _refuse_constant: a non-finite token
        raise bad_request(f"{label}: {exc}", code="structure") from None
    except RecursionError:
        raise bad_request(f"{label} is nested too deeply to decode", code="structure") from None


def is_json_content_type(content_type: str | None) -> bool:
    """``application/json`` or ``application/fhir+json`` (any parameters)."""
    if content_type is None:
        return False
    return content_type.split(";", 1)[0].strip().lower() in JSON_CONTENT_TYPES


async def parsed_json_body(request: Request) -> Any:
    """FastAPI dependency: the JSON document the guard already parsed from
    the raw body, or — when no guard ran (a bare router in a test) — the
    same parse of the body here.

    Routes take ``body: Any = Depends(parsed_json_body)`` instead of
    ``Body(default=None)``: the framework's own (last-wins, UTF-8-agnostic)
    decode is bypassed, so the validation happens at the parse the route
    consumes. ``None`` for an absent or blank body. A body under another
    content type is handed over as the raw bytes: the route answers it
    (generic writes refuse it with 415 before reading).
    """
    state = request.scope.get("state", {})
    if JSON_BODY_SCOPE_KEY in state:
        return state[JSON_BODY_SCOPE_KEY]
    try:
        raw = await request.body()
    except ClientDisconnect:
        # The guard already answered this request (400/413) and cut the
        # stream; the route sees no body and its own response is dropped.
        return None
    if not is_json_content_type(request.headers.get("content-type")):
        return raw
    return parse_json_body(raw)


def decode_json_body(body: Any, *, label: str = "request body") -> Any:
    """Normalize a request body to a decoded JSON value (or ``None``).

    An already-decoded value (what :func:`parsed_json_body` hands a route)
    is checked for non-finite numbers; raw bytes or text go through
    :func:`parse_json_body`, the one hook-bearing parse."""
    if body is None:
        return None
    if isinstance(body, (bytes, bytearray, memoryview)):
        return parse_json_body(bytes(body), label=label)
    if isinstance(body, str):
        return parse_json_body(body.encode("utf-8"), label=label)
    _refuse_non_finite(body, label)
    return body


__all__ = [
    "ParameterSpec",
    "ParametersBag",
    "VALUE_FIELDS_BY_TYPE",
    "RESOURCE_VALUED_TYPES",
    "decode_json_body",
    "parse_json_body",
    "parsed_json_body",
    "is_json_content_type",
    "JSON_CONTENT_TYPES",
]
