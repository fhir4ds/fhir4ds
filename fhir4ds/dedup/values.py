"""Value normalization for the temporal-dedup pipeline (AMUX-142 slice 1).

The value partition key (design §9 revision): canonicalize the Quantity unit
per dimension through the ENGINE'S EXISTING UCUM machinery — the pure-Python
``quantityConvert`` in ``fhir4ds/cql/duckdb/udf/quantity.py`` (pint-backed,
called directly, never through a DuckDB connection) — and key
``<value at scale 8>|<canonical unit>`` — the canonical unit whose converted
value is closest to 1 (preferring >= 1), so the grid is never coarser than
the value needs.

Why scale 8 (QA-D15-001, v0.0.33): the CQL engine's rule — a Quantity value
is a Decimal compared at scale 8 after exact conversion
(``_CQL_DECIMAL_SCALE`` in ``quantity.py``). Rounding to 2 decimals AFTER
conversion into the first canonical unit collapsed every mass below 5 mg
onto ``0.00|g`` — a false merge.

Identity follows FHIR R4 ``Observation.value[x]``:

- ``valueQuantity``: ``comparator`` is part of the fact (a threshold is not a
  measurement); the key is ``<comparator>|<quantity key>``.
- ``valueCodeableConcept``: the canonical ``(system, code)`` SET exactly as
  :func:`fhir4ds.dedup.codes.normalize_codes` keys resource codes — a code is
  meaningless without its system; ``display`` / ``text`` are not identity.
  System-only codings win; a value with no usable system keys on its bare
  codes in a separate ``concept:nosystem:`` namespace.

Incommensurable / non-UCUM / failed conversions fall back to
``<value at scale 8>|<raw unit lowercased>`` — a conservative miss, never a
false merge. Absent values key on a dataAbsentReason sentinel; a present but
unkeyable value keys on a ``DAR:malformed:*`` sentinel so it never merges
with a value-absent row.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from typing import Optional

__all__ = ["normalize_value", "CANONICAL_UNITS"]

#: Per-dimension canonical UCUM candidate units. The key uses the one whose
#: converted value is closest to 1 (see :func:`_quantity_key`), so the
#: table order carries no meaning. Temperature is deliberately absent: pint
#: refuses offset-unit conversion (OffsetUnitCalculusError), so temperatures
#: take the fallback key.
CANONICAL_UNITS: tuple[str, ...] = ("cm", "g", "mg", "ug", "ng", "mL", "s",
                                    "min", "h", "mm[Hg]", "1")

# Observation value[x] arms in fixed preference order (Quantity preferred).
_VALUE_ARMS: tuple[str, ...] = ("valueQuantity", "valueCodeableConcept",
                                "valueString", "valueBoolean")

_DAR_NULL = "DAR:null"


#: Decimal scale of every quantity key — the CQL engine's Decimal rule.
_DECIMAL_SCALE = 8
_SCALE_QUANTUM = Decimal(1).scaleb(-_DECIMAL_SCALE)

#: FHIR R4 Quantity.comparator required binding (4.1.2-1). Any other value is
#: malformed data, not a threshold.
_COMPARATORS = frozenset({"<", "<=", ">=", ">"})

_MALFORMED_CONCEPT = "DAR:malformed:concept"


def _scale8(value) -> Optional[Decimal]:
    """Exact ``value`` (int, float or its shortest repr) at scale 8, or None
    when it is not a finite number."""
    try:
        with localcontext() as ctx:
            # Wide enough for a 38-digit integer part plus the 8 fraction digits.
            ctx.prec = 60
            result = Decimal(str(value)).quantize(_SCALE_QUANTUM,
                                                  rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not result.is_finite():
        # Decimal('NaN') quantizes to NaN without raising; Decimal('Infinity')
        # raises. Both are malformed values, not a rounded quantity.
        return None
    return result


def _quantity_key(value, code: str) -> str:
    # Imported lazily: quantity.py pulls orjson (and guards pint); keeping
    # the import out of module scope keeps `import fhir4ds.dedup` light.
    from fhir4ds.cql.duckdb.udf.quantity import quantityConvert

    q_json = json.dumps({"value": value, "unit": code, "code": code,
                         "system": "http://unitsofmeasure.org"})
    candidates: list[tuple[str, Decimal]] = []
    for canonical in CANONICAL_UNITS:
        converted = quantityConvert(q_json, canonical)
        if converted is None:
            continue
        try:
            result = json.loads(converted)
            result_value = result.get("value")
        except (ValueError, AttributeError):
            continue
        if result_value is None:
            continue
        rounded = _scale8(result_value)
        if rounded is None:
            continue
        candidates.append((canonical, rounded))
    if candidates:
        # Unit chosen by MAGNITUDE, never by table order: the converted value
        # closest to 1, preferring >= 1. The scale-8 grid of the chosen unit
        # is then at least 10 significant digits wide for every lab value; a
        # fixed order put every mass in g, where the grid is 10 pg and
        # 1 ug vs 1.001 ug collapsed (QA-D15-001, v0.0.33). The choice
        # depends only on the quantity, so the same quantity authored in mg
        # or in g lands on the same unit and the same key.
        at_or_above = [c for c in candidates if abs(c[1]) >= 1]
        pool = at_or_above or candidates
        canonical, rounded = min(pool, key=lambda c: abs(c[1])) \
            if at_or_above else max(pool, key=lambda c: abs(c[1]))
        return f"{format(rounded, 'f')}|{canonical}"
    # Fallback: value at scale 8 + raw unit lowercased (conservative miss).
    rounded = _scale8(value)
    if rounded is None:
        return _DAR_NULL
    return f"{format(rounded, 'f')}|{code.lower()}"


def _concept_key(value: dict) -> str:
    """Key of a ``valueCodeableConcept``.

    Canonical ``(system, code)`` SET — the identity rule of resource codes
    (:func:`fhir4ds.dedup.codes.normalize_codes`); ``display`` / ``text`` are
    not identity (FHIR R4 Coding: a code is meaningful only with its system;
    the display follows the code). Imported lazily like ``quantityConvert``
    (codes.py loads the CQL system resolver).

    A coding without a usable system has no identity: it never bridges with
    a system-ful value (it is simply not in the set), and a value carrying
    ONLY such codings keys on its bare codes under a namespace of its own —
    distinct from every system-ful key and from the absent-value sentinel.
    """
    from .codes import concept_keys

    keys = sorted(concept_keys(value))
    if keys:
        return "concept:" + json.dumps(keys)
    codings = value.get("coding")
    bare = sorted({coding["code"] for coding in codings
                   if isinstance(coding, dict)
                   and isinstance(coding.get("code"), str) and coding["code"]}) \
        if isinstance(codings, list) else []
    if not bare:
        return _MALFORMED_CONCEPT
    return "concept:nosystem:" + json.dumps(bare)


def _normalize_text(raw: str) -> str:
    return " ".join(raw.casefold().split())


def normalize_value(resource: dict) -> str:
    """Compute the deterministic value partition key for a resource.

    Non-Observation resources key on ``'n/a'``. Observations without a
    supported value arm key on ``'DAR:<code>'`` when a dataAbsentReason is
    present, else ``'DAR:null'``.
    """
    if not isinstance(resource, dict):
        return _DAR_NULL
    rtype = resource.get("resourceType")
    if rtype != "Observation":
        return "n/a"

    for arm in _VALUE_ARMS:
        if arm not in resource or resource[arm] is None:
            continue
        value = resource[arm]
        if arm == "valueQuantity":
            if not isinstance(value, dict):
                continue
            q_value = value.get("value")
            if isinstance(q_value, bool) or not isinstance(q_value, (int, float)):
                continue
            if isinstance(q_value, float) and not math.isfinite(q_value):
                # D15 SKEPTIC (v0.0.25): non-finite values are MALFORMED, not
                # absent — a per-repr sentinel keeps them out of the DAR:null
                # partition (an inf-valued row must never merge with a
                # value-absent row) and keeps NaN / inf / -inf distinct.
                return f"DAR:malformed:{q_value!r}"
            unit = value.get("code") or value.get("unit")
            if not isinstance(unit, str) or not unit:
                unit = "1"
            quantity_key = _quantity_key(q_value, unit)
            # FHIR R4 Observation.valueQuantity.comparator: when present the
            # value is a threshold ("<" means the real value is BELOW it), a
            # different clinical fact from the bare measurement.
            comparator = value.get("comparator")
            if comparator is not None:
                if comparator not in _COMPARATORS:
                    return f"DAR:malformed:comparator:{comparator!r}"
                return f"{comparator}|{quantity_key}"
            return quantity_key
        if arm == "valueCodeableConcept":
            if not isinstance(value, dict):
                continue
            return _concept_key(value)
        if arm == "valueString":
            if not isinstance(value, str) or value == "":
                continue
            return f"str:{_normalize_text(value)}"
        if arm == "valueBoolean":
            if isinstance(value, bool):
                return f"bool:{'true' if value else 'false'}"

    dar = resource.get("dataAbsentReason")
    if isinstance(dar, dict) and isinstance(dar.get("coding"), list):
        for coding in dar["coding"]:
            if isinstance(coding, dict) and isinstance(coding.get("code"), str) \
                    and coding["code"]:
                return f"DAR:{coding['code']}"
    return _DAR_NULL
