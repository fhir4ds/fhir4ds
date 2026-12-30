"""Named, seeded clinical mutations over a FHIR fixture (AMUX-309, plan §5.3).

Methodology adapted from ``fhir4ds/realism/corrupt.py`` (seeded RNG, named
dispatch, recorded provenance); every mutation here is *clinical*, not
identity-based. Contract:

- one mutation per call, one ``random.Random(seed)`` shared by the caller;
- ``apply_mutation`` returns ``None`` when the mutation is not applicable
  (surfaced by callers as a no-op candidate, never a guess);
- every change is recorded as an ``Edit`` (resource id, JSON pointer,
  before, after) so a candidate can be replayed and diffed exactly;
- a mutation that would break reference integrity is ``blocked`` with the
  evidence, not silently applied (plan A-004);
- validity is **by construction**: mutations only write values known valid for
  their element (``final``/``preliminary`` statuses, ISO dates, codings from a
  caller-supplied pool, deep copies of existing resources). The engine's
  ``validate_resource`` is a shallow structural check (it does not enforce the
  FHIR schema: an Observation without ``code`` or ``status`` passes), so the
  post-mutation gate in :func:`apply_mutation` only catches gross breakage such
  as a resource without ``resourceType``; that gate restores the fixture.
"""

from __future__ import annotations

import copy
import hashlib
import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

MUTATION_NAMES = (
    "observation_status_to_preliminary",
    "observation_status_to_final",
    "shift_across_period_start",
    "shift_across_period_end",
    "remove_optional_value",
    "delete_qualifying_event",
    "add_qualifying_event",
    "change_coding",
    "add_exclusion_condition",
)

Fixture = dict[str, dict[str, Any]]


@dataclass(frozen=True)
class Edit:
    """One recorded change: ``resource[pointer]`` went from ``before`` to ``after``."""

    resource_id: str
    pointer: str  # JSON pointer; "" means the whole resource
    before: Any
    after: Any  # None with pointer "" means the resource was removed

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "pointer": self.pointer,
            "before": self.before,
            "after": self.after,
        }


@dataclass(frozen=True)
class MutationResult:
    """Outcome of one mutation attempt."""

    name: str
    edits: tuple[Edit, ...] = ()
    blocked_reason: str | None = None

    @property
    def applied(self) -> bool:
        return bool(self.edits) and self.blocked_reason is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "applied": self.applied,
            "edits": [e.to_dict() for e in self.edits],
            "blocked_reason": self.blocked_reason,
        }


@dataclass(frozen=True)
class MutationContext:
    """What a mutation may use. Anything missing makes it not applicable."""

    rng: random.Random
    resource_type: str | None = None
    resource_id: str | None = None
    # JSON pointer inside the target resource (date element, optional value,
    # CodeableConcept) — required by the element-level mutations (never guessed).
    element: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    # (system, code, display) alternatives for change_coding; never invented.
    code_pool: tuple[tuple[str, str, str], ...] = ()
    # Resource to clone for add_exclusion_condition / add_qualifying_event.
    template: dict[str, Any] | None = None


# -- JSON pointer helpers -------------------------------------------------


def pointer_get(resource: dict[str, Any], pointer: str) -> Any:
    node: Any = resource
    for token in _tokens(pointer):
        node = node[int(token)] if isinstance(node, list) else node[token]
    return node


def pointer_set(resource: dict[str, Any], pointer: str, value: Any) -> None:
    tokens = _tokens(pointer)
    node: Any = resource
    for token in tokens[:-1]:
        node = node[int(token)] if isinstance(node, list) else node[token]
    last = tokens[-1]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value


def pointer_delete(resource: dict[str, Any], pointer: str) -> None:
    tokens = _tokens(pointer)
    node: Any = resource
    for token in tokens[:-1]:
        node = node[int(token)] if isinstance(node, list) else node[token]
    last = tokens[-1]
    if isinstance(node, list):
        del node[int(last)]
    else:
        del node[last]


def _tokens(pointer: str) -> list[str]:
    if not pointer.startswith("/"):
        raise ValueError(
            "element pointer must start with /; empty pointer addresses the whole resource"
        )
    return [t.replace("~1", "/").replace("~0", "~") for t in pointer.split("/")[1:]]


def _has_pointer(resource: dict[str, Any], pointer: str) -> bool:
    try:
        pointer_get(resource, pointer)
    except (KeyError, IndexError, ValueError, TypeError):
        return False
    return True


# -- reference integrity --------------------------------------------------


_REFERENCE_IDENTITY = re.compile(
    r"(?:https?://[^?#]+/)?([A-Z][A-Za-z0-9]*)/([A-Za-z0-9.-]{1,64})(?:/_history/[A-Za-z0-9.-]+)?\Z"
)


def reference_identity(reference: str) -> tuple[str, str] | None:
    match = _REFERENCE_IDENTITY.fullmatch(reference)
    return (match[1], match[2]) if match else None


def inbound_references(fixture: Fixture, target_id: str) -> list[str]:
    """Ids of resources referencing ``target_id`` (``Type/id`` or bare id)."""

    resource = fixture[target_id]
    rid = str(resource["id"])
    unique_bare = sum(r.get("id") == rid for r in fixture.values()) == 1

    def mentions(node: Any) -> bool:
        if isinstance(node, dict):
            return any(
                (
                    (
                        reference_identity(value) == (resource["resourceType"], rid)
                        or (unique_bare and value == rid)
                    )
                    if key == "reference" and isinstance(value, str)
                    else mentions(value)
                )
                for key, value in node.items()
            )
        if isinstance(node, list):
            return any(mentions(value) for value in node)
        return False

    return sorted(key for key, res in fixture.items() if key != target_id and mentions(res))


# -- dates ----------------------------------------------------------------


def _as_date(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _shifted_value(value: Any, target: date) -> str | None:
    """The same date/datetime string with its date part replaced by ``target``."""
    if not isinstance(value, str) or len(value) < 10 or _as_date(value) is None:
        return None
    return target.isoformat() + value[10:]


# -- selection ------------------------------------------------------------


def _pick(
    fixture: Fixture,
    ctx: MutationContext,
    resource_type: str,
    predicate: Callable[[dict[str, Any]], bool] | None = None,
) -> tuple[str, dict[str, Any]] | None:
    if ctx.resource_id is not None:
        res = fixture.get(ctx.resource_id)
        if res is None or res.get("resourceType") != resource_type:
            return None
        return (ctx.resource_id, res) if predicate is None or predicate(res) else None
    candidates = [
        (rid, res)
        for rid, res in sorted(fixture.items())
        if res.get("resourceType") == resource_type and (predicate is None or predicate(res))
    ]
    if not candidates:
        return None
    return ctx.rng.choice(candidates)


def derived_id(resource_id: str, suffix: str) -> str:
    """Derive a valid, stable FHIR id even when the seed uses all 64 characters."""
    if len(resource_id) + len(suffix) <= 64:
        return resource_id + suffix
    digest = hashlib.sha256(resource_id.encode()).hexdigest()[:12]
    return resource_id[: 64 - len(suffix) - len(digest) - 1] + "-" + digest + suffix


def _clone_id(fixture: Fixture, base_id: str) -> str:
    n = 1
    ids = {r.get("id") for r in fixture.values()}
    while derived_id(base_id, f"-tg{n}") in ids:
        n += 1
    return derived_id(base_id, f"-tg{n}")


# -- the catalogue --------------------------------------------------------


def _mut_status_flip(fixture: Fixture, ctx: MutationContext, target: str) -> MutationResult | None:
    if ctx.resource_type not in (None, "Observation"):
        return None
    picked = _pick(
        fixture,
        ctx,
        "Observation",
        lambda r: r.get("status") in ("final", "preliminary") and r.get("status") != target,
    )
    if picked is None:
        return None
    rid, res = picked
    before = res["status"]
    res["status"] = target
    name = (
        "observation_status_to_final" if target == "final" else "observation_status_to_preliminary"
    )
    return MutationResult(name, (Edit(rid, "/status", before, target),))


def _mut_shift(
    fixture: Fixture, ctx: MutationContext, *, before_period: bool
) -> MutationResult | None:
    boundary = ctx.period_start if before_period else ctx.period_end
    if ctx.resource_type is None or ctx.element is None or boundary is None:
        return None  # no comparison context -> not applicable (plan A-003)
    picked = _pick(
        fixture,
        ctx,
        ctx.resource_type,
        lambda r: _has_pointer(r, ctx.element)
        and _as_date(pointer_get(r, ctx.element)) is not None,
    )
    if picked is None:
        return None
    rid, res = picked
    value = pointer_get(res, ctx.element)
    current = _as_date(value)
    target = boundary - timedelta(days=1) if before_period else boundary + timedelta(days=1)
    if current == target:
        return None
    new_value = _shifted_value(value, target)
    if new_value is None:
        return None
    pointer_set(res, ctx.element, new_value)
    name = "shift_across_period_start" if before_period else "shift_across_period_end"
    return MutationResult(name, (Edit(rid, ctx.element, value, new_value),))


@lru_cache(maxsize=128)
def _resource_fields(resource_type: str) -> tuple[dict[str, Any], ...]:
    from fhir4ds.operations.capabilities.schema import resource_schema

    if not isinstance(resource_type, str) or not re.fullmatch(r"[A-Z][A-Za-z0-9]*", resource_type):
        return ()
    schema = resource_schema(resource_type)
    return schema.fields if schema.ok else ()


def _field_schema(resource: dict[str, Any], element: str) -> dict[str, Any] | None:
    for field in _resource_fields(resource["resourceType"]):
        name = field["name"]
        if name == element or (
            field["choice"]
            and any(
                element == name[:-3] + kind[0].upper() + kind[1:] for kind in field["types"] if kind
            )
        ):
            return field
    return None


def _mut_remove_optional_value(fixture: Fixture, ctx: MutationContext) -> MutationResult | None:
    if ctx.resource_type is None or ctx.element is None:
        return None
    picked = _pick(fixture, ctx, ctx.resource_type, lambda r: _has_pointer(r, ctx.element))
    if picked is None:
        return None
    rid, res = picked
    tokens = _tokens(ctx.element)
    schema = _field_schema(res, tokens[0]) if len(tokens) == 1 else None
    if (
        schema is None
        or not schema["cardinality"].startswith("0..")
        or tokens[0] in ("id", "resourceType")
    ):
        return MutationResult(
            "remove_optional_value",
            blocked_reason="element is required or its optional cardinality cannot be established",
        )
    before = pointer_get(res, ctx.element)
    pointer_delete(res, ctx.element)
    edits = [Edit(rid, ctx.element, before, None)]
    # FHIR choice shape: the primitive-extension sibling goes with its element.
    sibling = ctx.element.rsplit("/", 1)[0] + "/_" + ctx.element.rsplit("/", 1)[1]
    if _has_pointer(res, sibling):
        edits.append(Edit(rid, sibling, pointer_get(res, sibling), None))
        pointer_delete(res, sibling)
    return MutationResult("remove_optional_value", tuple(edits))


def _mut_delete_event(fixture: Fixture, ctx: MutationContext) -> MutationResult | None:
    if ctx.resource_type is None:
        return None
    picked = _pick(fixture, ctx, ctx.resource_type, lambda r: r.get("resourceType") != "Patient")
    if picked is None:
        return None
    rid, res = picked
    referrers = inbound_references(fixture, rid)
    if referrers:
        return MutationResult(
            "delete_qualifying_event",
            blocked_reason=f"inbound references from {', '.join(referrers)}",
        )
    removed = fixture.pop(rid)
    return MutationResult("delete_qualifying_event", (Edit(rid, "", removed, None),))


def _mut_add_event(fixture: Fixture, ctx: MutationContext) -> MutationResult | None:
    if ctx.resource_type is None or ctx.resource_type == "Patient":
        return None
    source = ctx.template
    if source is None:
        picked = _pick(fixture, ctx, ctx.resource_type)
        if picked is None:
            return None
        source = picked[1]
    if source.get("resourceType") != ctx.resource_type:
        return MutationResult(
            "add_qualifying_event",
            blocked_reason="template resource type does not match the target retrieve",
        )
    clone = copy.deepcopy(source)
    if ctx.template is not None:
        patient = next(
            (r["id"] for r in fixture.values() if r.get("resourceType") == "Patient"), None
        )
        if patient is None:
            return None
        for key in ("subject", "patient", "beneficiary"):
            if isinstance(clone.get(key), dict) and str(clone[key].get("reference", "")).startswith(
                "Patient/"
            ):
                clone[key]["reference"] = f"Patient/{patient}"
    base_id = str(source.get("id") or f"tg-{ctx.resource_type}")
    new_id = _clone_id(fixture, base_id)
    clone["id"] = new_id
    # Land the added event inside the measurement period when the context
    # names both a date element and the period start (plan §5.3).
    if ctx.element and ctx.period_start and _has_pointer(clone, ctx.element):
        shifted = _shifted_value(pointer_get(clone, ctx.element), ctx.period_start)
        if shifted is not None:
            pointer_set(clone, ctx.element, shifted)
    fixture[new_id] = clone
    return MutationResult("add_qualifying_event", (Edit(new_id, "", None, clone),))


def _mut_change_coding(fixture: Fixture, ctx: MutationContext) -> MutationResult | None:
    if ctx.resource_type is None or ctx.element is None or not ctx.code_pool:
        return None
    coding_pointer = ctx.element if ctx.element.endswith("/coding") else ctx.element + "/coding"
    picked = _pick(
        fixture, ctx, ctx.resource_type, lambda r: _has_pointer(r, coding_pointer + "/0")
    )
    if picked is None:
        return None
    rid, res = picked
    current = pointer_get(res, coding_pointer)[0]
    system = str(current.get("system", ""))
    alternatives = sorted(
        c for c in ctx.code_pool if c[0] == system and c[1] != current.get("code")
    )
    if not alternatives:
        return None  # no same-system sibling available; codes are never invented
    new_system, new_code, new_display = ctx.rng.choice(alternatives)
    updated = {**current, "system": new_system, "code": new_code, "display": new_display}
    pointer_set(res, coding_pointer + "/0", updated)
    return MutationResult("change_coding", (Edit(rid, coding_pointer + "/0", current, updated),))


def _mut_add_exclusion(fixture: Fixture, ctx: MutationContext) -> MutationResult | None:
    if ctx.template is None:
        return None
    patient_id = next(
        (res["id"] for res in fixture.values() if res.get("resourceType") == "Patient"),
        None,
    )
    if patient_id is None:
        return None
    if ctx.template.get("resourceType") not in (None, "Condition"):
        return MutationResult(
            "add_exclusion_condition", blocked_reason="exclusion template must be a Condition"
        )
    clone = copy.deepcopy(ctx.template)
    clone["resourceType"] = "Condition"
    clone["subject"] = {"reference": f"Patient/{patient_id}"}
    new_id = _clone_id(fixture, str(clone.get("id") or "exclusion-condition"))
    clone["id"] = new_id
    fixture[new_id] = clone
    return MutationResult("add_exclusion_condition", (Edit(new_id, "", None, clone),))


_DISPATCH: dict[str, Callable[[Fixture, MutationContext], MutationResult | None]] = {
    "observation_status_to_preliminary": lambda f, c: _mut_status_flip(f, c, "preliminary"),
    "observation_status_to_final": lambda f, c: _mut_status_flip(f, c, "final"),
    "shift_across_period_start": lambda f, c: _mut_shift(f, c, before_period=True),
    "shift_across_period_end": lambda f, c: _mut_shift(f, c, before_period=False),
    "remove_optional_value": _mut_remove_optional_value,
    "delete_qualifying_event": _mut_delete_event,
    "add_qualifying_event": _mut_add_event,
    "change_coding": _mut_change_coding,
    "add_exclusion_condition": _mut_add_exclusion,
}


def apply_edits(fixture: Fixture, edits: tuple[Edit, ...]) -> None:
    """Replay recorded edits onto a fixture (the inverse of what produced them).

    Raises ``KeyError`` when the fixture lacks a resource or element an edit
    addresses — replay never invents state to make an edit fit.
    """
    updated = copy.deepcopy(fixture)
    for edit in edits:
        if edit.pointer == "":
            if edit.before is None:
                if edit.resource_id in updated:
                    raise ValueError(f"resource already exists: {edit.resource_id}")
            elif updated[edit.resource_id] != edit.before:
                raise ValueError(f"recorded original resource changed: {edit.resource_id}")
            if edit.after is None:
                updated.pop(edit.resource_id)
            else:
                updated[edit.resource_id] = copy.deepcopy(edit.after)
            continue
        resource = updated[edit.resource_id]
        if pointer_get(resource, edit.pointer) != edit.before:
            raise ValueError(f"recorded original value changed: {edit.resource_id}{edit.pointer}")
        if edit.after is None:
            pointer_delete(resource, edit.pointer)
        else:
            pointer_set(resource, edit.pointer, copy.deepcopy(edit.after))
    fixture.clear()
    fixture.update(updated)


def validate_fixture(fixture: Fixture) -> list[str]:
    """Resources in ``fixture`` that would not load cleanly, as ``id: reason`` strings."""
    from fhir4ds.operations.capabilities.validate import validate_resource

    problems: list[str] = []
    for rid, resource in sorted(fixture.items()):
        result = validate_resource(resource)
        if not getattr(result, "passed", getattr(result, "valid", False)):
            diagnostics = getattr(result, "diagnostics", ()) or ()
            first = diagnostics[0] if diagnostics else None
            reason = getattr(first, "message", None) or str(first) or "invalid"
            problems.append(f"{rid}: {reason}")
    return problems


def _new_resource_problems(resource: dict[str, Any], fixture: Fixture) -> list[str]:
    """Check base R4 required elements and newly introduced local references."""
    fields = _resource_fields(resource["resourceType"])
    if not fields:
        return ["no R4 schema metadata for the added resource"]
    missing = []
    for field in fields:
        if field["cardinality"].startswith("0.."):
            continue
        names = [field["name"]]
        if field["choice"]:
            names = [
                field["name"][:-3] + kind[0].upper() + kind[1:] for kind in field["types"] if kind
            ]
        if not any(
            resource.get(name) not in (None, "", [], {}) or resource.get("_" + name)
            for name in names
        ):
            missing.append(field["name"])
    problems = [f"required field missing: {name}" for name in missing]
    identities = {f"{r.get('resourceType')}/{r.get('id')}" for r in fixture.values()}

    def check_references(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if (
                    key == "reference"
                    and isinstance(value, str)
                    and value.count("/") == 1
                    and value not in identities
                ):
                    problems.append(f"unresolved local reference: {value}")
                else:
                    check_references(value)
        elif isinstance(node, list):
            for value in node:
                check_references(value)

    check_references(resource)
    return problems


def apply_mutation(name: str, fixture: Fixture, ctx: MutationContext) -> MutationResult | None:
    """Apply one named mutation in place; ``None`` when not applicable.

    Raises ``ValueError`` for an unknown name. When the mutated fixture fails
    validation the fixture is restored and the result is ``blocked``.
    """
    if name not in _DISPATCH:
        raise ValueError(f"unknown mutation {name!r}; supported: {', '.join(MUTATION_NAMES)}")
    snapshot = copy.deepcopy(fixture)
    result = _DISPATCH[name](fixture, ctx)
    if result is None:
        fixture.clear()
        fixture.update(snapshot)
        return None
    if result.blocked_reason is not None:
        fixture.clear()
        fixture.update(snapshot)
        return result
    problems = validate_fixture(fixture)
    for edit in result.edits:
        if edit.pointer == "" and edit.before is None and isinstance(edit.after, dict):
            problems.extend(_new_resource_problems(edit.after, fixture))
    if problems:
        fixture.clear()
        fixture.update(snapshot)
        return MutationResult(name, blocked_reason="invalid after mutation: " + "; ".join(problems))
    return result
