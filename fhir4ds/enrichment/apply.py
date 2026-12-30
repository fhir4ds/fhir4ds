"""Apply enrichment answers to resources (AMUX-315, design §5.4) — the safety-critical part.

Authored codings are never modified. A coding is appended only for an ``auto_enriched``
answer, with provenance, and never twice under the same terminology release and policy.
Everything else is recorded, not applied.

Two phases, always in this order: :func:`_plan` validates every answer and builds the
complete set of codings to add (nothing is written); only then are they appended. A
malformed answer anywhere in the batch therefore leaves every resource byte-identical.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .collect import CODING_PATHS, CodingRef, collect_codings, concept_at
from .contract import (
    AUTOMATIC_OUTCOME,
    RELEASE_VERIFICATION_VALUES,
    UNVERIFIED_RELEASE,
    EnrichedCoding,
    EnrichmentContractError,
    parse_result,
    parse_results,
)
from .normalize import lookup_code, nullable_sort_key
from .provenance import build_enriched_coding, enrichment_identity
from .records import EnrichmentEntry, EnrichmentRun, entry_from
from .service import Enricher, enrich_tuples
from .strategies import run_strategies, specs_by_source

#: The v0 policy: a claimed automatic answer is admissible only when every target is
#: an ``equivalent`` mapping. Pass the catalogue's ``automatic_relationships`` to widen.
DEFAULT_AUTOMATIC_RELATIONSHIPS = frozenset({"equivalent"})

#: The v0 policy on release verification (AMUX-349): a batch whose release stamp the
#: producer's manifest contradicts (``manifest_mismatch``) is refused before anything
#: is written, because the appended codings' provenance would record a release label
#: known to be wrong. ``manifest_verified`` and ``unverified`` apply; pass a different
#: set to :func:`apply_enrichment` where policy requires otherwise.
DEFAULT_REFUSED_VERIFICATIONS = frozenset({"manifest_mismatch"})


def apply_enrichment(
    resources: list[dict[str, Any]],
    results: Iterable[EnrichedCoding],
    *,
    paths: Mapping[str, tuple[str, ...]] = CODING_PATHS,
    normalize_formats: bool = False,
    automatic_relationships: Iterable[str] = DEFAULT_AUTOMATIC_RELATIONSHIPS,
    refused_verifications: Iterable[str] = DEFAULT_REFUSED_VERIFICATIONS,
) -> EnrichmentRun:
    """Apply validated answers to ``resources`` in place and return the run record.

    With ``normalize_formats`` the answers were asked for the vocabulary's own spelling
    of each code, so they are matched by that spelling; each entry still records the
    code as the source wrote it. The batch must answer every collected coding exactly
    once and nothing else, carry one terminology release, one policy digest and one
    release verification state, and an automatic answer must relate to its targets by
    one of ``automatic_relationships``. A batch whose release verification state is in
    ``refused_verifications`` (default: a manifest-mismatched release) raises before a
    resource is touched. Any violation raises before a resource is touched.
    """
    refused = frozenset(refused_verifications)
    unknown = sorted(refused - RELEASE_VERIFICATION_VALUES)
    if unknown:
        raise ValueError(
            f"refused_verifications must be release verification values, got {unknown}; "
            f"expected subsets of {sorted(RELEASE_VERIFICATION_VALUES)}"
        )
    plan = _plan(
        resources,
        results,
        paths=paths,
        normalize_formats=normalize_formats,
        automatic_relationships=frozenset(automatic_relationships),
        refused_verifications=refused,
    )
    for ref, codings in plan.additions:
        concept_at(resources[ref.resource_index], ref.path)["coding"].extend(codings)
    return plan.run


def enrich_resources(
    resources: list[dict[str, Any]],
    enricher: Enricher,
    *,
    paths: Mapping[str, tuple[str, ...]] = CODING_PATHS,
    normalize_formats: bool = True,
    automatic_relationships: Iterable[str] = DEFAULT_AUTOMATIC_RELATIONSHIPS,
    policy_data: Mapping[str, Any] | None = None,
    strategy_engine: Any = None,
    refused_verifications: Iterable[str] = DEFAULT_REFUSED_VERIFICATIONS,
) -> EnrichmentRun:
    """Collect, ask the enricher once per distinct lookup key, validate, apply, then (when
    the policy names strategies) gather candidates with them. Nothing a strategy finds
    is applied."""
    refs = collect_codings(resources, paths=paths)
    payloads = enrich_tuples(
        [ref.key for ref in refs], enricher, normalize_formats=normalize_formats
    )
    run = apply_enrichment(
        resources,
        (parse_result(p) for p in payloads),
        paths=paths,
        normalize_formats=normalize_formats,
        automatic_relationships=automatic_relationships,
        refused_verifications=refused_verifications,
    )
    groups = specs_by_source(policy_data)
    if not groups:
        return run
    if strategy_engine is None:
        raise ValueError("the policy names strategies but no strategy engine was given")
    return run_strategies(run, groups=groups, engine=strategy_engine)


def lookup_key(ref: CodingRef, normalize_formats: bool) -> tuple[str, str, str | None]:
    """The ``(system, code, version)`` an answer is matched by: the lookup spelling."""
    lookup = lookup_code(ref.system, ref.code) if normalize_formats else ref.code
    return ref.system, lookup, ref.version


@dataclass(frozen=True)
class _Plan:
    """Everything an application will do, computed before anything is written."""

    run: EnrichmentRun
    additions: tuple[tuple[CodingRef, tuple[dict[str, Any], ...]], ...]


def _plan(
    resources: list[dict[str, Any]],
    results: Iterable[EnrichedCoding],
    *,
    paths: Mapping[str, tuple[str, ...]],
    normalize_formats: bool,
    automatic_relationships: frozenset[str],
    refused_verifications: frozenset[str] = DEFAULT_REFUSED_VERIFICATIONS,
) -> _Plan:
    answers = parse_results(results)
    refs = collect_codings(resources, paths=paths)
    by_key: dict[tuple[str, str, str | None], EnrichedCoding] = {}
    for answer in answers:
        if answer.key in by_key:
            raise EnrichmentContractError(f"two results for {answer.key}")
        by_key[answer.key] = answer
    requested = {lookup_key(ref, normalize_formats) for ref in refs}
    missing = sorted(requested - set(by_key), key=nullable_sort_key)
    if missing:
        raise EnrichmentContractError(f"no enrichment result for {missing[:3]}")
    extra = sorted(set(by_key) - requested, key=nullable_sort_key)
    if extra:
        raise EnrichmentContractError(f"results without a collected coding: {extra[:3]}")
    releases = sorted({a.terminology_release for a in answers})
    if len(releases) > 1:
        raise EnrichmentContractError(
            f"the batch carries more than one terminology release: {releases}"
        )
    digests = sorted({a.policy_digest for a in answers})
    if len(digests) > 1:
        raise EnrichmentContractError(f"the batch carries more than one policy digest: {digests}")
    verifications = sorted({a.release_verification for a in answers})
    if len(verifications) > 1:
        raise EnrichmentContractError(
            "the batch carries more than one release verification state: "
            f"{verifications} (one engine call has one manifest state)"
        )
    refused = sorted(set(verifications) & refused_verifications)
    if refused:
        raise EnrichmentContractError(
            f"the batch's release verification state {refused} is refused by policy; "
            "the release stamp cannot be trusted for this batch, so nothing is applied"
        )

    entries: list[EnrichmentEntry] = []
    additions: list[tuple[CodingRef, list[dict[str, Any]]]] = []
    planned: dict[tuple[int, str], set[tuple[str, str, str, str]]] = {}
    for ref in refs:
        lookup = lookup_key(ref, normalize_formats)[1]
        answer = by_key[(ref.system, lookup, ref.version)]
        codings: list[dict[str, Any]] = []
        if answer.outcome == AUTOMATIC_OUTCOME:
            location = (ref.resource_index, ref.concept_path)
            codings = _planned_codings(
                resources, ref, answer, lookup, automatic_relationships, planned, location
            )
            if codings:
                additions.append((ref, codings))
        entries.append(
            entry_from(ref, answer, tuple(c["code"] for c in codings), lookup_code=lookup)
        )
    return _Plan(
        run=EnrichmentRun(
            entries=tuple(entries),
            terminology_release=answers[0].terminology_release if answers else "",
            policy_digest=answers[0].policy_digest if answers else "",
            contract_version=answers[0].contract_version if answers else "",
            release_verification=answers[0].release_verification if answers else UNVERIFIED_RELEASE,
        ),
        additions=tuple((ref, tuple(codings)) for ref, codings in additions),
    )


def _planned_codings(
    resources: list[dict[str, Any]],
    ref: CodingRef,
    answer: EnrichedCoding,
    lookup: str,
    automatic_relationships: frozenset[str],
    planned: dict[tuple[int, str], set[tuple[str, str, str, str]]],
    location: tuple[int, str],
) -> list[dict[str, Any]]:
    """The codings an automatic answer adds at ``ref``, after its admissibility checks.

    ``planned[location]`` carries the identities already planned for the same
    CodeableConcept (``location`` is keyed by :attr:`CodingRef.concept_path`), so two
    source codings in one concept cannot add one target twice.
    """
    unsafe = sorted({t.relationship for t in answer.targets} - automatic_relationships)
    if unsafe:
        raise EnrichmentContractError(
            f"{ref.resource_ref}: {ref.path}: auto_enriched with relationship(s) {unsafe} "
            f"outside the automatic set {sorted(automatic_relationships)}"
        )
    if not answer.policy_digest:
        raise EnrichmentContractError(
            f"{ref.resource_ref}: {ref.path}: auto_enriched without a policy digest"
        )
    for target in answer.targets:
        if target.system_uri is not None and not _is_absolute_uri(target.system_uri):
            raise EnrichmentContractError(
                f"{ref.resource_ref}: {ref.path}: target system_uri {target.system_uri!r} "
                "is not an absolute URI"
            )
        if target.provenance is None:
            raise EnrichmentContractError(
                f"{ref.resource_ref}: {ref.path}: auto_enriched target {target.source} "
                f"{target.code} carries no provenance"
            )
    concept = concept_at(resources[ref.resource_index], ref.path)
    if concept is None:
        raise EnrichmentContractError(f"{ref.resource_ref}: {ref.path} no longer exists")
    existing = {
        identity
        for coding in concept.get("coding", ())
        if isinstance(coding, dict) and (identity := enrichment_identity(coding)) is not None
    } | planned.get(location, set())
    codings: list[dict[str, Any]] = []
    for target in answer.targets:
        if target.system_uri is None:
            continue  # never a coding without a system
        if target.system_uri == ref.system and target.code == ref.code:
            continue  # the source already says this
        identity = (
            target.system_uri,
            target.code,
            answer.terminology_release,
            answer.policy_digest,
        )
        if identity in existing:
            continue  # idempotent under the same release and policy
        codings.append(
            build_enriched_coding(
                target_system=target.system_uri,
                target_code=target.code,
                target_display=target.display,
                relationship=target.relationship,
                fhir_equivalence=target.fhir_equivalence,
                match_type=target.match_type,
                provenance=target.provenance,
                outcome=answer.outcome,
                contract_version=answer.contract_version,
                terminology_release=answer.terminology_release,
                policy_digest=answer.policy_digest,
                source_system=ref.system,
                source_code=ref.code,
                source_version=ref.version,
                lookup_code=lookup if lookup != ref.code else None,
            )
        )
        existing.add(identity)
    planned[location] = existing
    return codings


def _is_absolute_uri(value: str) -> bool:
    """A FHIR ``uri`` that names a code system: ``scheme:hier-part`` (RFC 3986)."""
    scheme, separator, rest = value.partition(":")
    return (
        bool(scheme and separator and rest)
        and scheme[0].isalpha()
        and all(character.isalnum() or character in "+-." for character in scheme)
    )
