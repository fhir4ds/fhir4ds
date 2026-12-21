"""Apply enrichment answers to resources (AMUX-315, design §5.4) — the safety-critical part.

Authored codings are never modified. A coding is appended only for an ``auto_enriched``
answer, with provenance, and never twice under the same terminology release and policy.
Everything else is recorded, not applied.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .collect import CODING_PATHS, CodingRef, collect_codings, concept_at
from .contract import AUTOMATIC_OUTCOME, EnrichedCoding, EnrichmentContractError, parse_results
from .normalize import lookup_code
from .provenance import build_enriched_coding, enrichment_identity
from .records import EnrichmentEntry, EnrichmentRun, entry_from
from .service import Enricher, enrich_tuples


def apply_enrichment(
    resources: list[dict[str, Any]],
    results: Iterable[EnrichedCoding],
    *,
    paths: Mapping[str, tuple[str, ...]] = CODING_PATHS,
    normalize_formats: bool = False,
) -> EnrichmentRun:
    """Apply validated answers to ``resources`` in place and return the run record.

    With ``normalize_formats`` the answers were asked for the vocabulary's own spelling
    of each code, so they are matched by that spelling. Every collected coding must have
    an answer; a missing one is a contract violation, and because that check runs before
    anything is written, nothing is applied then.
    """
    answers = list(results)
    refs = collect_codings(resources, paths=paths)
    by_key: dict[tuple[str, str, str | None], EnrichedCoding] = {}
    for answer in answers:
        if answer.key in by_key:
            raise EnrichmentContractError(f"two results for {answer.key}")
        by_key[answer.key] = answer
    missing = [ref.key for ref in refs if _lookup_key(ref, normalize_formats) not in by_key]
    if missing:
        raise EnrichmentContractError(f"no enrichment result for {missing[:3]}")

    entries: list[EnrichmentEntry] = []
    for ref in refs:
        lookup = lookup_code(ref.system, ref.code) if normalize_formats else ref.code
        answer = by_key[(ref.system, lookup, ref.version)]
        applied: tuple[str, ...] = ()
        if answer.outcome == AUTOMATIC_OUTCOME:
            applied = _append(resources[ref.resource_index], ref, answer, lookup)
        entries.append(entry_from(ref, answer, applied, lookup_code=lookup))

    return EnrichmentRun(
        entries=tuple(entries),
        terminology_release=_joined(a.terminology_release for a in answers),
        policy_digest=_joined(a.policy_digest for a in answers),
        contract_version=_joined(a.contract_version for a in answers),
    )


def enrich_resources(
    resources: list[dict[str, Any]],
    enricher: Enricher,
    *,
    paths: Mapping[str, tuple[str, ...]] = CODING_PATHS,
    normalize_formats: bool = True,
) -> EnrichmentRun:
    """Collect, ask the enricher once per distinct tuple, validate, then apply."""
    refs = collect_codings(resources, paths=paths)
    payloads = enrich_tuples(
        [ref.key for ref in refs], enricher, normalize_formats=normalize_formats
    )
    return apply_enrichment(
        resources, parse_results(payloads), paths=paths, normalize_formats=normalize_formats
    )


def _lookup_key(ref: CodingRef, normalize_formats: bool) -> tuple[str, str, str | None]:
    lookup = lookup_code(ref.system, ref.code) if normalize_formats else ref.code
    return ref.system, lookup, ref.version


def _joined(values: Iterable[str]) -> str:
    return ",".join(sorted(set(values)))


def _append(
    resource: dict[str, Any],
    ref: CodingRef,
    answer: EnrichedCoding,
    lookup: str,
) -> tuple[str, ...]:
    concept = concept_at(resource, ref.path)
    if concept is None:
        raise EnrichmentContractError(f"{ref.resource_ref}: {ref.path} no longer exists")
    codings = concept.setdefault("coding", [])
    applied: list[str] = []
    existing = {enrichment_identity(c) for c in codings if isinstance(c, dict)}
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
        applied.append(target.code)
    return tuple(applied)
