"""Compare a workload contract with independently written expected requirements (plan §8, AC2).

Pure: no pytest, no I/O. :func:`compare_requirements` matches every expected
requirement to a contract requirement by WHAT it names, then sorts the
disagreements into ``correct`` / ``missing`` / ``misleading``. The value text
of a predicate is informational only.

The expected-file format (``tests/fixtures/expected_*.json``) lists, per
requirement: ``kind``, ``resource_type``, ``profile`` (a profile name or
null), ``terminology`` (``{kind, name, url, code, system}``), ``element_path``
and ``predicate`` (``{kind, element_path, operator, value}``), plus the
``dependency`` paths it was reached through. It has no ``context`` kind, so
contract ``context`` requirements are outside its scope.
"""

from __future__ import annotations

import typing as _t
from dataclasses import dataclass, field

from .contract import Requirement, RequirementKind, WorkloadContract

__all__ = ["Comparison", "Disagreement", "Match", "compare_requirements", "requirement_key"]

#: Requirement kinds the expected-file format cannot describe.
KINDS_OUTSIDE_EXPECTED_FORMAT = frozenset({RequirementKind.CONTEXT.value})

#: "value[x]" matches every concrete choice spelling (``valueQuantity`` ...).
_CHOICE_PLACEHOLDER = "value[x]"


def _name_of(definition: str) -> str:
    """``Alias."Name"`` and ``"Name"`` -> ``Name`` (the alias is not compared)."""
    name = definition.rsplit(".", 1)[-1] if "." in definition.replace('"', "") else definition
    return name.strip('"')


def is_pseudo_path(element_path: str | None) -> bool:
    """True for a path that is not a FHIR element path (``prevalenceInterval()``)."""
    if element_path is None:
        return False
    return any(ch in element_path for ch in "() ")


def _paths_equal(expected: str | None, extracted: str | None) -> bool:
    """``value[x]`` and a choice spelled raw (``performed``) match every
    concrete choice spelling (``performedDateTime``): the contract expands a
    choice, the expected files may keep the choice's own name."""
    if expected is None or extracted is None:
        return expected == extracted
    if expected == extracted:
        return True
    if expected == _CHOICE_PLACEHOLDER:
        return extracted.startswith("value") and len(extracted) > len("value")
    tail = extracted[len(expected):]
    return extracted.startswith(expected) and tail[:1].isupper() and "(" not in extracted


def _profile_name(profile: dict[str, _t.Any] | _t.Any | None) -> str | None:
    if profile is None:
        return None
    if isinstance(profile, dict):
        return profile.get("name")
    return getattr(profile, "name", str(profile))


def _terminology_key(terminology: _t.Any | None) -> tuple[str, ...] | None:
    """``("url", url)`` for a value set, ``("code", code, system)`` for a code."""
    if terminology is None:
        return None
    get = terminology.get if isinstance(terminology, dict) else (
        lambda k: getattr(terminology, k, None)
    )
    kind = get("kind")
    kind = getattr(kind, "value", kind)
    if kind == "code":
        return ("code", get("code"), get("system"))
    url = get("url") or get("name") or get("id")
    return (str(kind), url)


def _predicate_key(kind: str, item: _t.Any) -> tuple[str, str | None, str | None] | None:
    get = item.get if isinstance(item, dict) else (lambda k: getattr(item, k, None))
    predicate = get("predicate")
    if predicate is None:
        return None
    pget = predicate.get if isinstance(predicate, dict) else (lambda k: getattr(predicate, k, None))
    if isinstance(predicate, dict) and "kind" not in predicate and kind == "predicate":
        pred_kind = "comparison"
    else:
        pred_kind = pget("kind")
    pred_path = pget("element_path") or get("element_path")
    operator = pget("operator")
    return (str(pred_kind), pred_path, str(operator) if operator is not None else None)


def requirement_key(item: _t.Any) -> tuple[_t.Any, ...]:
    """The comparison key of an expected or an extracted requirement.

    ``(kind, resource_type, profile name, terminology key, element path,
    predicate key)``. The element-path part of a predicate key is compared
    too, so a predicate on ``status`` and one on ``status.value`` differ.
    """
    is_dict = isinstance(item, dict)
    get = item.get if is_dict else (lambda k: getattr(item, k, None))
    kind = get("kind")
    kind = getattr(kind, "value", kind)
    if kind is None:
        raise ValueError(f"requirement without kind: {item!r}")
    resource_type = get("resource_type")
    profile = _profile_name(get("profile"))
    terminology = _terminology_key(get("terminology"))
    element_path = get("element_path")
    predicate = _predicate_key(kind, item)
    return (kind, resource_type, profile, terminology, element_path, predicate)


def _paths_overlap(expected: str | None, extracted: str | None) -> bool:
    """Element paths name the same read when one extends the other: the
    expected files name the element (``dispenseRequest.quantity``), the
    contract may name the leaf inside it (``dispenseRequest.quantity.value``)."""
    if expected is None or extracted is None:
        return expected == extracted
    return (
        _paths_equal(expected, extracted)
        or extracted.startswith(str(expected) + ".")
        or (str(expected).startswith(str(extracted) + ".")
            and not is_pseudo_path(expected) and expected != _CHOICE_PLACEHOLDER)
    )


def _matches(expected_key: tuple[_t.Any, ...], extracted_key: tuple[_t.Any, ...]) -> bool:
    """Whether an extracted requirement names what an expected item names.

    - a terminology requirement is matched by what it names, not by the
      element it filters (the expected files leave that path empty);
    - an element requirement carries no terminology in the contract, so the
      expected item's terminology is not compared;
    - a predicate is matched by (kind, element path, operator): its value and
      the terminology it tests are informational;
    - an expected ``element`` is also satisfied by a contract ``reference`` on
      the same path: a reference requirement is that element read.
    """
    e_kind, e_type, e_profile, e_term, e_path, e_pred = expected_key
    x_kind, x_type, x_profile, x_term, x_path, x_pred = extracted_key
    if e_kind == "terminology" and x_kind == "terminology":
        return (e_type, e_profile, e_term) == (x_type, x_profile, x_term)
    if e_kind in ("element", "reference") and x_kind in ("element", "reference") and (
            e_pred is None and x_pred is None
            or (e_kind == "reference" and x_kind == "reference")
            or (e_kind == "element" and x_kind == "reference" and e_pred is None)):
        return e_type == x_type and e_profile == x_profile and _paths_overlap(e_path, x_path)
    if e_kind == "predicate" and x_kind == "predicate" and e_pred is not None and x_pred is not None:
        return (
            e_type == x_type and e_profile == x_profile
            and e_pred[0] == x_pred[0] and _operators_equal(e_pred[2], x_pred[2])
            and _paths_equal(e_pred[1], x_pred[1]) and _paths_equal(e_path, x_path)
        )
    return expected_key == extracted_key


def _operators_equal(expected: str, extracted: str) -> bool:
    """``during`` and ``during day of`` are one comparison: the CQL grammar
    spells the precision inside some timing phrases and the expected files
    keep it in the operator for some and in the value for others."""
    return expected.removesuffix(" day of") == extracted.removesuffix(" day of")


def _dependency_covers(entry: dict[str, _t.Any], dep: _t.Any) -> bool:
    """Does one expected dependency entry justify one contract dependency?

    A contract dependency that no population reaches (``population`` None)
    lies outside the expected file's scope (it lists what the populations
    use) and is judged by the caller separately, never by this predicate.
    """
    if dep.population is None:
        return True
    if dep.population not in set(entry.get("populations") or []):
        return False
    # the callees walked through (``via``) are detail: the definition the
    # dependency starts from is what the expected file lists
    names = {_name_of(d) for d in entry.get("definitions") or []}
    return dep.definition in names


def _reached_from_population(requirement: Requirement) -> bool:
    return any(dep.population is not None for dep in requirement.dependency)


def _describe(item: _t.Any, key: tuple[_t.Any, ...]) -> dict[str, _t.Any]:
    is_dict = isinstance(item, dict)
    get = item.get if is_dict else (lambda k: getattr(item, k, None))
    predicate = get("predicate")
    return {
        "kind": key[0],
        "resource_type": key[1],
        "profile": key[2],
        "terminology": key[3],
        "element_path": key[4],
        "predicate": key[5],
        "predicate_value": None if predicate is None else (
            predicate.get("value") if isinstance(predicate, dict) else predicate.value.text
        ),
    }


@dataclass(frozen=True)
class Match:
    """An expected requirement the contract also contains."""

    expected: dict[str, _t.Any]
    requirement: Requirement

    @property
    def key(self) -> tuple[_t.Any, ...]:
        return requirement_key(self.requirement)


@dataclass(frozen=True)
class Disagreement:
    """One disagreement: an expected item, a contract item, or both."""

    #: ``missing`` (expected, not extracted) or ``misleading`` (extracted, not justified)
    side: str
    #: the comparison key of the side that names the item
    key: tuple[_t.Any, ...]
    expected: dict[str, _t.Any] | None
    requirement: Requirement | None
    #: for ``misleading``: the contract dependencies no expected entry justifies
    unjustified: tuple[str, ...] = ()

    def identifier(self) -> str:
        """Stable text naming the disagreement (used by adjudication allowlists)."""
        parts = [self.side, str(self.key)]
        if self.requirement is not None:
            parts.append(self.requirement.id)
        return " | ".join(parts)


@dataclass(frozen=True)
class Comparison:
    """Per measure: ``correct``, ``missing``, ``misleading``; plus what lies
    outside the expected file's scope (``unreached``, ``outside_format``)."""

    measure: str
    expected_total: int
    correct: list[Match] = field(default_factory=list)
    missing: list[Disagreement] = field(default_factory=list)
    misleading: list[Disagreement] = field(default_factory=list)
    #: contract requirements no population reaches; the expected files list
    #: only what the populations use, so these are neither correct nor misleading
    unreached: list[Requirement] = field(default_factory=list)
    #: contract requirements of a kind the expected format cannot describe
    outside_format: list[Requirement] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        return {
            "expected_total": self.expected_total,
            "correct": len(self.correct),
            "missing": len(self.missing),
            "misleading": len(self.misleading),
            "unreached": len(self.unreached),
            "outside_format": len(self.outside_format),
        }


def compare_requirements(contract: WorkloadContract, expected: _t.Mapping[str, _t.Any]) -> Comparison:
    """Match ``expected["requirements"]`` against ``contract.requirements``.

    Matching is by WHAT is required (see :func:`requirement_key`). A matched
    requirement is ``correct`` only when every one of its dependency paths is
    justified by an expected dependency entry (same population, a definition
    or callee named in the expected chain); otherwise it is ``misleading``.
    An extracted requirement that matches no expected item is ``misleading``
    when a population reaches it, and ``unreached`` otherwise. Dependencies
    that no population reaches are never held against a requirement.
    """
    if not isinstance(expected, _t.Mapping) or not isinstance(expected.get("requirements"), list):
        raise ValueError(
            "the expected requirements document must be a JSON object with a "
            f"'requirements' list, got {type(expected).__name__}"
        )
    expected_items: list[dict[str, _t.Any]] = list(expected["requirements"])
    extracted = [
        r for r in contract.requirements
        if r.kind.value not in KINDS_OUTSIDE_EXPECTED_FORMAT
    ]
    result = Comparison(
        measure=str(expected.get("measure", "")),
        expected_total=len(expected_items),
        outside_format=[
            r for r in contract.requirements if r.kind.value in KINDS_OUTSIDE_EXPECTED_FORMAT
        ],
    )
    extracted_keys = {r.id: requirement_key(r) for r in extracted}
    used: set[str] = set()
    flagged: set[str] = set()
    #: expected items grouped by comparison key: the contract merges one
    #: requirement's dependencies over every path that reaches it, so a
    #: dependency is justified by ANY expected item that names the same thing
    groups: dict[tuple[_t.Any, ...], list[tuple[dict[str, _t.Any], list[dict[str, _t.Any]]]]] = {}
    for item in expected_items:
        e_key = requirement_key(item)
        if e_key[0] in ("element", "predicate"):
            # the contract's element requirement carries no terminology and a
            # predicate's terminology is informational: expected items that
            # differ only in terminology are one group
            e_key = e_key[:3] + (None,) + e_key[4:]
        groups.setdefault(e_key, []).append((item, list(item.get("dependency") or [])))
    pseudo_keys = {
        key for key in groups
        if is_pseudo_path(key[4]) or (key[5] is not None and is_pseudo_path(key[5][1]))
    }
    #: expected element paths per (resource type, profile), for the prefix rule
    expected_paths: dict[tuple[str | None, str | None], set[str]] = {}
    for key in groups:
        if key[0] == "element" and key[4] and key not in pseudo_keys:
            expected_paths.setdefault((key[1], key[2]), set()).add(str(key[4]))
    reported: set[tuple[_t.Any, ...]] = set()

    for e_key, members in groups.items():
        entries = [entry for _item, entries in members for entry in entries]
        first = members[0][0]
        if e_key in pseudo_keys:
            # not a FHIR path: nothing in the contract can name it
            for item, _entries in members:
                result.missing.append(
                    Disagreement("missing", e_key, _describe(item, e_key), None))
            continue
        candidates = [
            r for r in extracted
            if _matches(e_key, extracted_keys[r.id][:3] + (None,) + extracted_keys[r.id][4:]
                         if e_key[3] is None and e_key[0] in ("element", "predicate")
                         else extracted_keys[r.id])
        ]
        if not candidates:
            for item, _entries in members:
                result.missing.append(
                    Disagreement("missing", e_key, _describe(item, e_key), None))
            continue
        justified = [
            r for r in candidates
            if all(any(_dependency_covers(entry, dep) for entry in entries)
                   for dep in r.dependency if dep.population is not None)
        ]
        if not justified:
            r = candidates[0]
            flagged.add(r.id)
            unjustified = tuple(sorted(
                f"{dep.population or '-'}: {dep.definition}" + (f" via {list(dep.via)}" if dep.via else "")
                for dep in r.dependency if dep.population is not None
                and not any(_dependency_covers(e, dep) for e in entries)
            ))
            result.misleading.append(
                Disagreement("misleading", extracted_keys[r.id], _describe(first, e_key), r, unjustified))
            continue
        r = justified[0]
        used.update(c.id for c in candidates if all(
            any(_dependency_covers(entry, dep) for entry in entries)
            for dep in c.dependency if dep.population is not None
        ))
        if e_key not in reported:
            reported.add(e_key)
            result.correct.append(Match(_describe(first, e_key), r))

    for r in extracted:
        if r.id in used or r.id in flagged:
            continue
        key = extracted_keys[r.id]
        if key[0] == "terminology":
            # a code or value set tested by a predicate: the expected files keep
            # it inside that predicate instead of a separate requirement
            covered = any(
                pkind == "predicate" and (ptype, pprofile) == (key[1], key[2])
                and ppred is not None and _paths_equal(ppred[1], key[4])
                for pkind, ptype, pprofile, _pterm, _ppath, ppred in groups
            )
            if covered:
                result.correct.append(Match({
                    "note": "terminology of an expected predicate", "kind": key[0],
                    "resource_type": key[1], "profile": key[2], "terminology": key[3],
                    "element_path": key[4], "predicate": None, "predicate_value": None,
                }, r))
                continue
        if key[0] == "element" and key[4]:
            # a path the CQL navigates through on its way to a longer path
            # (``task.basedOn`` on the way to ``basedOn.reference``)
            longer = any(
                p.startswith(str(key[4]) + ".")
                for p in expected_paths.get((key[1], key[2]), ())
            )
            if longer:
                result.correct.append(Match({
                    "note": f"prefix of an expected path on {key[1]}",
                    "kind": key[0], "resource_type": key[1], "profile": key[2],
                    "terminology": key[3], "element_path": key[4], "predicate": None,
                    "predicate_value": None,
                }, r))
                continue
        reached = _reached_from_population(r)
        if reached:
            result.misleading.append(Disagreement("misleading", key, None, r))
        else:
            result.unreached.append(r)
    return result
