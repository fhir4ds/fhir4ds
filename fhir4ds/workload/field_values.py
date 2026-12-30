"""The value of a field, validated against the field's FHIR type (FHIR4-191 §3.2, §3.3).

:func:`validate_field_value` is the ONE check that a value is valid for a
field. Both the candidate generator (before it proposes) and the ``add_field``
replay operation (at apply time, where the op carries no requirement) call it,
so a proposal is never something the operation would refuse.

The field's type is READ from ``FHIRSchemaRegistry`` by ``(resource_type,
element_path)``; no element is named here. What this module pins is a set of
FHIR TYPE codes and the JSON shape each accepts (:data:`FIELD_VALUE_SHAPES`).
Anything else is refused: no predicate on a ``Period``, a ``Quantity``, a
``Reference`` ... is evaluable today, so the generator can never derive a
value for one, and a hand-written one would be validation with no caller.
When a temporal predicate becomes evaluable, extend the table deliberately
with a pinned test (``test_inv10_the_fhir_knowledge_in_logic_is_the_sanctioned_set``).
"""

from __future__ import annotations

import datetime as _dt
import math
import re
import typing as _t

from .contract import _ISO_DATETIME

__all__ = [
    "FIELD_VALUE_SHAPES",
    "FIELD_VALUE_TYPES",
    "FieldValueError",
    "InvalidFieldValue",
    "UnknownFieldType",
    "UnsupportedFieldType",
    "field_type_code",
    "validate_field_value",
]

#: FHIR type code -> the JSON shape ``add_field`` accepts for it
FIELD_VALUE_SHAPES: dict[str, str] = {
    "code": "string",
    "string": "string",
    "uri": "string",
    "url": "string",
    "canonical": "string",
    "oid": "string",
    "uuid": "string",
    "id": "string",
    "markdown": "string",
    "boolean": "boolean",
    "integer": "integer",
    "unsignedInt": "integer",
    "positiveInt": "integer",
    "decimal": "decimal",
    "date": "date",
    "dateTime": "datetime",
    "time": "time",
    "Coding": "coding",
    "CodeableConcept": "codeable_concept",
}
#: the type codes the table names, in the order the listing prints them
FIELD_VALUE_TYPES: tuple[str, ...] = tuple(FIELD_VALUE_SHAPES)

_INTEGER_RANGES: dict[str, tuple[int, int]] = {
    "integer": (-(2 ** 31), 2 ** 31 - 1),
    "unsignedInt": (0, 2 ** 31 - 1),
    "positiveInt": (1, 2 ** 31 - 1),
}
#: a FHIR ``date``: no time part (the contract's dateTime pattern, cut at the day)
_ISO_DATE = re.compile(r"[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?")
#: a FHIR ``time``: the CQL literal's text without its ``T``
_ISO_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]+)?")
#: FHIR R4 ``code``: a string with no leading/trailing whitespace and no internal
#: runs of whitespace (``[^\s]+( [^\s]+)*``)
_FHIR_CODE = re.compile(r"[^\s]+( [^\s]+)*")
#: FHIR R4 ``id``: ``[A-Za-z0-9\-.]{1,64}``
_FHIR_ID = re.compile(r"[A-Za-z0-9\-.]{1,64}")
#: the uri family (uri, url, canonical, oid, uuid): no whitespace at all
_NO_WHITESPACE = re.compile(r"\S+")
_LEXICAL: dict[str, tuple[_t.Pattern[str], str]] = {
    "code": (_FHIR_CODE, "a code (no leading, trailing or doubled whitespace)"),
    "id": (_FHIR_ID, "an id ([A-Za-z0-9-.]{1,64})"),
}
for _name in ("uri", "url", "canonical", "oid", "uuid"):
    _LEXICAL[_name] = (_NO_WHITESPACE, "a uri with no whitespace")
_CODING_KEYS = frozenset({"code", "system", "display", "version"})
_CONCEPT_KEYS = frozenset({"coding", "text"})


class FieldValueError(ValueError):
    """A value that is not valid for the field's FHIR type, or a field whose
    type is unknown or not supported. The three subclasses say which, so a
    caller branches on the TYPE of error, never on its text."""


class UnknownFieldType(FieldValueError):
    """The schema registry gives the element path no type (a choice path, or a
    path inside a datatype it does not hold)."""


class UnsupportedFieldType(FieldValueError):
    """The field's type is known but is not in :data:`FIELD_VALUE_SHAPES`."""


class InvalidFieldValue(FieldValueError):
    """The field's type is supported; the value does not have its shape."""


def _json_name(value: _t.Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, list):
        return "an array"
    if isinstance(value, dict):
        return "an object"
    return type(value).__name__


def _check_calendar(text: str, type_code: str) -> str | None:
    """Why ``text`` is not a real date / dateTime / time, else ``None``. The
    lexical shape was matched by the caller (``+HH:MM`` offsets included)."""
    try:
        if type_code == "time":
            _dt.time.fromisoformat(text)
            return None
        day, _, clock = text.partition("T")
        numbers = [int(part) for part in day.split("-")] + [1, 1]  # ``YYYY`` and ``YYYY-MM`` are FHIR dates
        _dt.date(numbers[0], numbers[1], numbers[2])  # raises for a day the month does not have
        if clock:
            sign = max(clock.rfind("+"), clock.rfind("-"))
            if sign > 0 and ":" not in clock[sign:]:  # ``+HH``: the minute part was omitted
                clock += ":00"
            _dt.datetime.fromisoformat(day + "T" + clock)  # raises for hour 24, minute 60 ...
        return None
    except ValueError as exc:
        return f"not a calendar date or time ({exc})"


def validate_field_value(resource_type: str, path: str, value: _t.Any, registry: _t.Any) -> str:
    """Check ``value`` against the type of ``resource_type.path``; return that type code.

    ``path`` is the element path without indexes. ``registry`` is the
    ``FHIRSchemaRegistry`` (read; its resource is loaded when needed). Raises
    :class:`FieldValueError` naming the field, the type and what was got when
    the type is unknown, is not in :data:`FIELD_VALUE_SHAPES`, or the value
    does not have that type's shape. What is checked per type: the JSON type;
    non-empty strings; the FHIR lexical shape of ``code``, ``id`` and the uri
    family (``uri``, ``url``, ``canonical``, ``oid``, ``uuid``: no whitespace);
    integer ranges; finite decimals; real calendar dates and times; the exact
    keys of a ``Coding`` / ``CodeableConcept``. ``string`` and ``markdown`` are
    checked for JSON type and non-emptiness only. Unknown keys on a ``Coding``
    or a ``CodeableConcept`` are refused: the tool writes only what it
    validated.
    """
    type_code = field_type_code(resource_type, path, registry)
    shape = FIELD_VALUE_SHAPES[type_code]
    problem = _shape_problem(shape, value)
    if problem is None and type_code in _LEXICAL and isinstance(value, str):
        pattern, expected = _LEXICAL[type_code]
        if pattern.fullmatch(value) is None:
            problem = f"expected {expected}"
    if problem is None and type_code in _INTEGER_RANGES:
        low, high = _INTEGER_RANGES[type_code]
        if not low <= value <= high:
            problem = f"expected an integer in the {type_code} range {low} to {high}"
    if problem is not None:
        raise InvalidFieldValue(
            f"value is not valid for {resource_type}.{path} ({type_code}): {problem}, got {_json_name(value)}"
        )
    return type_code


def field_type_code(resource_type: str, path: str, registry: _t.Any) -> str:
    """The FHIR type code of ``resource_type.path`` (``path`` without indexes),
    read from ``FHIRSchemaRegistry``. Raises :class:`UnknownFieldType` when the
    registry gives no type and :class:`UnsupportedFieldType` when the type is
    not in :data:`FIELD_VALUE_SHAPES`; returns a code the table names."""
    from ..cql.translator.fhir_schema import FHIRSchemaRegistry

    if not isinstance(registry, FHIRSchemaRegistry):
        raise TypeError(f"registry must be a FHIRSchemaRegistry, got {type(registry).__name__}")
    registry.load_resource(resource_type)
    type_code = registry.get_element_type(resource_type, path)
    if type_code is None:
        raise UnknownFieldType(
            f"the type of {resource_type}.{path} is unknown (the schema registry holds resource-level "
            f"elements and choice elements only); add_field cannot validate a value for it"
        )
    if type_code not in FIELD_VALUE_SHAPES:
        raise UnsupportedFieldType(
            f"add_field does not support the type {type_code!r} of {resource_type}.{path}"
        )
    return type_code


def _shape_problem(shape: str, value: _t.Any) -> str | None:
    """What is wrong with ``value`` for a shape, in the words the error carries."""
    if shape == "string":
        if not isinstance(value, str):
            return "expected a non-empty string"
        return None if value else "expected a non-empty string"
    if shape == "boolean":
        return None if isinstance(value, bool) else "expected a Boolean"
    if shape == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return "expected an integer"
        return None
    if shape == "decimal":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "expected a number"
        return None if math.isfinite(value) else "expected a finite number"
    if shape in ("date", "datetime", "time"):
        if not isinstance(value, str):
            return (
                "expected a date" if shape == "date" else "expected a time"
                if shape == "time" else "expected a dateTime"
            ) + " as a string"
        pattern = {"date": _ISO_DATE, "datetime": _ISO_DATETIME, "time": _ISO_TIME}[shape]
        if pattern.fullmatch(value) is None:
            return (
                "expected a date as YYYY, YYYY-MM or YYYY-MM-DD" if shape == "date"
                else "expected a time as HH:mm:ss with optional fraction" if shape == "time"
                else "expected an ISO dateTime"
            )
        return _check_calendar(value, shape)
    if shape == "coding":
        return _coding_problem(value)
    return _concept_problem(value)


def _string_elements(value: dict[str, _t.Any], optional: tuple[str, ...]) -> str | None:
    for key in optional:
        if key in value and (not isinstance(value[key], str) or not value[key]):
            return f"expected a non-empty string for {key!r}"
    return None


def _coding_problem(value: _t.Any) -> str | None:
    if not isinstance(value, dict):
        return "expected a Coding object"
    extra = sorted(set(value) - _CODING_KEYS)
    if extra:
        return f"a Coding takes code, system, display and version only, not {extra[0]!r}"
    if not isinstance(value.get("code"), str) or not value["code"]:
        return "expected a non-empty string code"
    return _string_elements(value, ("system", "display", "version"))


def _concept_problem(value: _t.Any) -> str | None:
    if not isinstance(value, dict):
        return "expected a CodeableConcept object"
    extra = sorted(set(value) - _CONCEPT_KEYS)
    if extra:
        return f"a CodeableConcept takes coding and text only, not {extra[0]!r}"
    coding = value.get("coding")
    if not isinstance(coding, list) or not coding:
        return "expected a non-empty coding array"
    for item in coding:
        problem = _coding_problem(item)
        if problem is not None:
            return problem
    return _string_elements(value, ("text",))
