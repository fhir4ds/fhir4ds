"""Code-format normalisation before lookup (AMUX-315, Joel's decision of 2026-12-20).

Claims feeds spell codes in their own formats: CCLF writes ICD-10-CM without its decimal
(``E119``). medterm4ds does not join that spelling to the terminology (measured: ``E119``
is ``unresolved``). It does normalise hyphenated NDCs itself, so NDC needs nothing here.
This module derives the *lookup* spelling only: the source coding is never changed, the
original code stays on the record, and the normalised spelling is written into the
provenance of anything the lookup adds.

Every function is total and conservative: a code it does not recognise is returned
unchanged, never guessed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .contract import RELATIONSHIPS

ICD10CM_SYSTEMS = frozenset({"ICD10CM", "http://hl7.org/fhir/sid/icd-10-cm"})


def normalize_icd10cm(code: str) -> str:
    """Insert the decimal of an undotted ICD-10-CM code: ``E119`` -> ``E11.9``.

    An ICD-10-CM code has three characters, then a decimal, then up to four more. A code
    that already has its decimal, or is too short to need one, is returned unchanged.
    """
    if "." in code or len(code) < 4 or not code[:3].isalnum():
        return code
    return f"{code[:3]}.{code[3:]}"


#: system (SAB or FHIR URI) -> the normaliser of that vocabulary's code formats.
#: NDC is deliberately absent: medterm4ds already normalises every hyphenated NDC
#: format to the 11-digit spelling (measured: ``0002-0821-01`` resolves).
NORMALIZERS: Mapping[str, Callable[[str], str]] = dict.fromkeys(ICD10CM_SYSTEMS, normalize_icd10cm)


def lookup_code(system: str, code: str) -> str:
    """The spelling to send to the engine for ``code`` in ``system`` (unchanged if unknown)."""
    normalizer = NORMALIZERS.get(system)
    return normalizer(code) if normalizer else code


def nullable_sort_key(key: tuple[str, str, str | None]) -> tuple[str, str, bool, str]:
    """A total order over ``(system, code, version)`` keys whose version may be ``None``."""
    system, code, version = key
    return system, code, version is not None, version or ""


class PolicyError(ValueError):
    """A supplied enrichment policy is not well-formed; nothing was evaluated with it."""


#: Mirrors of the medterm4ds policy vocabulary; a test asserts they agree when it is installed.
POLICY_FIELDS = frozenset({"catalogue", "automatic_max_targets", "resolve_mode"})
CATALOGUE_ENTRY_FIELDS = frozenset({"source", "target", "mode", "automatic_relationships"})
ENTRY_MODES = frozenset({"automatic", "candidates_only"})
RESOLVE_MODES = frozenset({"active_only", "resolve_current", "historical"})


def validate_policy(data: Any) -> None:
    """Reject anything but a well-formed policy object, naming the offending field.

    Strict by design: an unknown key is a misspelled safety knob, and falling back to
    the default (which permits automatic mapping) would silently re-enable it.
    """
    if not isinstance(data, Mapping):
        raise PolicyError(f"policy must be a JSON object, got {type(data).__name__}")
    unknown = sorted(set(data) - POLICY_FIELDS)
    if unknown:
        raise PolicyError(
            f"unknown policy fields {unknown}; expected one of {sorted(POLICY_FIELDS)}"
        )
    cap = data.get("automatic_max_targets", 1)
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        raise PolicyError(f"policy.automatic_max_targets must be an integer >= 1, got {cap!r}")
    mode = data.get("resolve_mode", "historical")
    if mode not in RESOLVE_MODES:
        raise PolicyError(
            f"policy.resolve_mode must be one of {sorted(RESOLVE_MODES)}, got {mode!r}"
        )
    if "catalogue" not in data:
        return
    catalogue = data["catalogue"]
    if not isinstance(catalogue, list) or not catalogue:
        raise PolicyError("policy.catalogue must be a non-empty list of objects")
    seen: dict[tuple[str, str | None], int] = {}
    for position, entry in enumerate(catalogue):
        pair = _validate_catalogue_entry(entry, position)
        if pair in seen:
            raise PolicyError(
                f"policy.catalogue[{position}] repeats the (source, target) pair {pair!r} "
                f"already defined at policy.catalogue[{seen[pair]}]"
            )
        seen[pair] = position


def _validate_catalogue_entry(entry: Any, position: int) -> tuple[str, str | None]:
    name = f"policy.catalogue[{position}]"
    if not isinstance(entry, Mapping):
        raise PolicyError(f"{name} must be an object, got {type(entry).__name__}")
    unknown = sorted(set(entry) - CATALOGUE_ENTRY_FIELDS)
    if unknown:
        raise PolicyError(
            f"unknown catalogue entry fields {unknown} in {name}; expected one of "
            f"{sorted(CATALOGUE_ENTRY_FIELDS)}"
        )
    source = entry.get("source")
    if not isinstance(source, str) or not source.strip():
        raise PolicyError(f"{name}.source must be a non-empty string")
    target = entry.get("target")
    if target is not None and (not isinstance(target, str) or not target.strip()):
        raise PolicyError(f"{name}.target must be a non-empty string or null")
    mode = entry.get("mode", "automatic")
    if mode not in ENTRY_MODES:
        raise PolicyError(f"{name}.mode must be one of {sorted(ENTRY_MODES)}, got {mode!r}")
    if "automatic_relationships" in entry:
        relationships = entry["automatic_relationships"]
        if (
            not isinstance(relationships, list)
            or not relationships
            or not all(isinstance(r, str) and r for r in relationships)
        ):
            raise PolicyError(
                f"{name}.automatic_relationships must be a non-empty list of relationship names"
            )
        for relationship in relationships:
            if relationship not in RELATIONSHIPS:
                raise PolicyError(
                    f"{name}.automatic_relationships: unknown relationship {relationship!r}; "
                    f"expected values of {sorted(RELATIONSHIPS)}"
                )
    if mode == "candidates_only" and entry.get("automatic_relationships"):
        raise PolicyError(
            f"{name} is 'candidates_only' and names automatic_relationships: a pair is either "
            "automatic or not"
        )
    return source, target


def policy_from_dict(data: Mapping[str, Any]):
    """Build medterm4ds's ``EnrichmentPolicy`` from a validated JSON object (lazy import).

    ``{"automatic_max_targets": 1, "resolve_mode": "historical", "catalogue": [
    {"source": "NDC", "target": "RXNORM", "mode": "automatic"}]}`` — an omitted key takes
    medterm4ds's default; a missing ``catalogue`` is the default catalogue. Anything the
    strict parser :func:`validate_policy` or medterm4ds rejects raises :class:`PolicyError`
    naming the field, before any evaluation.
    """
    validate_policy(data)
    try:
        from medterm4ds.services.enrichment import CatalogueEntry, EnrichmentPolicy
    except ImportError as exc:  # pragma: no cover - the enricher fails first in practice
        raise RuntimeError(
            "terminology enrichment needs medterm4ds with the enrichment service"
        ) from exc

    fields = {k: v for k, v in data.items() if k in ("automatic_max_targets", "resolve_mode")}
    if "catalogue" in data:
        built = []
        for position, entry in enumerate(data["catalogue"]):
            kwargs = dict(entry)
            if "automatic_relationships" in kwargs:
                kwargs["automatic_relationships"] = frozenset(kwargs["automatic_relationships"])
            try:
                built.append(CatalogueEntry(**kwargs))
            except (TypeError, ValueError) as exc:
                raise PolicyError(f"policy.catalogue[{position}]: {exc}") from exc
        fields["catalogue"] = tuple(built)
    try:
        return EnrichmentPolicy(**fields)
    except (TypeError, ValueError) as exc:
        raise PolicyError(f"policy: {exc}") from exc
