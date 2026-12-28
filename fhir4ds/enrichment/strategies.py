"""Configurable matching strategies beyond the identifier path (WP-69).

The identifier step (`enrich_codes` → `apply_enrichment`) answers with a contract outcome.
This module adds review material for the codes it could not settle (recall) and for every
code (breadth), by calling services medterm4ds already has: name search and hierarchy
walks. It never ranks (it takes the engine's order), never changes a contract outcome and
never adds a coding: what a strategy finds is a *candidate* for review.

Each strategy reports one outcome per code: ``found`` (candidates kept), ``not_found``
(searched, nothing), ``not_indexed`` (the target vocabulary is outside the search index —
never presented as "no such concept"), ``unavailable`` (the mode cannot run here: its model
or index is not installed), ``no_display`` (nothing to search on) or ``error`` (one failing
call, recorded and reported, never stopping the run).

Design: `FEATURE_TERMINOLOGY_ENRICHMENT_STRATEGIES.md` (§3–§5, §11).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .normalize import strategies_of
from .records import EnrichmentEntry, EnrichmentRun

#: Fallback for an installed medterm4ds without ``index_coverage`` (published by PR #38):
#: vocabulary -> what the search index covers. Measured against UMLS 2026AA on 2026-12-21:
#: LOINC's answer (`LA…`) and form (`LP…`) codes are outside the index, CPT is not in the
#: public data. With engine metadata the coverage is read from the serving index instead.
INDEX_COVERAGE: Mapping[str, str] = {
    "SNOMEDCT_US": "indexed",
    "ICD10CM": "indexed",
    "RXNORM": "indexed",
    "LNC": "observation codes only; answer (LA) and form (LP) codes are not indexed",
}
MATCH_GRADE_RANK = {"certain": 3, "probable": 2, "possible": 1}
OUTCOMES = ("found", "not_found", "not_indexed", "unavailable", "no_display", "error")
UNRESOLVED_OUTCOMES = frozenset({"unresolved", "invalid_code"})


class StrategyEngine(Protocol):
    """What the strategies need from the terminology engine (fhir4ds never ranks)."""

    def resolve_system(self, system_uri: str) -> str | None: ...

    def system_uri(self, source: str) -> str | None: ...

    def search(self, query: str, *, mode: str, sources: list[str], count: int) -> list[Any]: ...

    def ancestors(self, source: str, code: str, *, max_depth: int) -> list[Any]: ...

    def descendants(self, source: str, code: str, *, max_depth: int) -> list[Any]: ...

    def covered(self, mode: str, source: str) -> bool | None: ...

    @property
    def index_version(self) -> str | None: ...


@dataclass(frozen=True)
class StrategySpec:
    kind: str
    when: str
    target: str | None
    mode: str = "semantic"
    min_match_grade: str = "certain"
    max_candidates: int = 3
    directions: tuple[str, ...] = ("ancestors", "descendants")
    max_depth: int = 1

    @property
    def name(self) -> str:
        return f"{self.kind}->{self.target}" if self.target else self.kind


def specs_by_source(policy_data: Mapping[str, Any] | None) -> dict[str, list[StrategySpec]]:
    """Validated strategy specs of a policy, grouped by catalogue source (normalized names)."""
    groups: dict[str, list[StrategySpec]] = {}
    for entry in (policy_data or {}).get("catalogue", ()):
        if "strategies" not in entry:
            continue
        for filled in strategies_of(entry):
            groups.setdefault(str(entry["source"]).upper(), []).append(
                StrategySpec(
                    kind=filled["kind"],
                    when=filled["when"],
                    target=(
                        str(entry["target"]).upper() if entry.get("target") is not None else None
                    ),
                    mode=filled.get("mode", "semantic"),
                    min_match_grade=filled.get("min_match_grade", "certain"),
                    max_candidates=filled.get("max_candidates", 3),
                    directions=tuple(filled.get("directions", ("ancestors", "descendants"))),
                    max_depth=filled.get("max_depth", 1),
                )
            )
    return groups


def run_strategies(
    run: EnrichmentRun,
    *,
    groups: Mapping[str, Iterable[StrategySpec]],
    engine: StrategyEngine,
) -> EnrichmentRun:
    """Extend every run entry with strategy outcomes and candidates (nothing is applied).

    Work is done once per distinct ``(system, code, version)`` and replicated over its
    occurrences. A run with no strategy specs, or none matching a code's vocabulary,
    returns entries equal to the input.
    """
    specs = {source: list(items) for source, items in groups.items()}
    answers: dict[
        tuple[str, str, str | None], tuple[dict[str, str], tuple[dict[str, Any], ...]]
    ] = {}
    for entry in run.entries:
        key = (entry.system, entry.code, entry.version)
        if key in answers:
            continue
        applicable = specs.get(engine.resolve_system(entry.system) or "", [])
        answers[key] = _strategy_answer(entry, applicable, engine) if applicable else ({}, ())
    if not any(specs.values()):
        return run
    entries = tuple(
        replace(
            e,
            strategy_outcomes=dict(answers[(e.system, e.code, e.version)][0]),
            candidates=answers[(e.system, e.code, e.version)][1],
        )
        for e in run.entries
    )
    return replace(run, entries=entries)


def _strategy_answer(
    entry: EnrichmentEntry, specs: list[StrategySpec], engine: StrategyEngine
) -> tuple[dict[str, str], tuple[dict[str, Any], ...]]:
    outcomes: dict[str, str] = {}
    candidates: list[dict[str, Any]] = []
    resolved = entry.outcome not in UNRESOLVED_OUTCOMES
    for spec in specs:
        if spec.when == "unresolved" and resolved:
            continue  # problem A only: the identifier path already settled this code
        if candidates:
            continue  # an earlier strategy already found something to review
        outcome, found = _RUN[spec.kind](entry, spec, engine)
        outcomes[spec.name] = outcome
        candidates.extend(found)
    return outcomes, tuple(candidates)


def _search(entry: EnrichmentEntry, spec: StrategySpec, engine: StrategyEngine):
    if spec.target is None:
        raise ValueError(f"strategy {spec.mode!r} has no target system")
    try:
        served = engine.covered(spec.mode, spec.target)
    except ImportError as exc:
        return f"unavailable: {exc}", ()  # the mode's stack is not installed here
    indexed = served if served is not None else spec.target in INDEX_COVERAGE
    if not indexed:
        return "not_indexed", ()
    query = entry.display or entry.canonical_display
    if not query or not query.strip():
        return "no_display", ()
    try:
        hits = engine.search(
            query, mode=spec.mode, sources=[spec.target], count=spec.max_candidates
        )
    except ImportError as exc:
        return f"unavailable: {exc}", ()
    except Exception as exc:  # one failing call must not stop the run (design D-8)
        return (
            f"error: {type(exc).__name__}: {str(exc).splitlines()[0][:160] if str(exc) else ''}",
            (),
        )
    kept = []
    floor = MATCH_GRADE_RANK[spec.min_match_grade]
    for rank, hit in enumerate(hits, start=1):
        fields = _fields(hit)
        grade = fields.get("match_grade")
        if fields.get("code") is None or (
            grade is not None and MATCH_GRADE_RANK.get(grade, 0) < floor
        ):
            continue
        kept.append(
            {
                "strategy": "search",
                "mode": spec.mode,
                "rank": rank,
                "source": spec.target,
                "system_uri": engine.system_uri(spec.target),
                "code": fields["code"],
                "display": fields.get("display"),
                "relationship": "related-to",
                "match_grade": grade,
                "score": fields.get("score"),
                "index_version": fields.get("index_version")
                or getattr(engine, "index_version", None),
            }
        )
    return ("found" if kept else "not_found"), tuple(kept)


def _hierarchy(entry: EnrichmentEntry, spec: StrategySpec, engine: StrategyEngine):
    """Walk the UMLS hierarchy around a code.

    On a pair entry the walk starts from the code's equivalent in the target vocabulary
    (breadth across vocabularies: there is nothing to walk when no bridge exists). On a
    target-less entry it starts from the code itself, in its own vocabulary.
    """
    if spec.target is not None:
        vocabulary = spec.target
        seeds = [str(t.get("code")) for t in entry.targets if t.get("source") == spec.target]
    else:
        vocabulary = engine.resolve_system(entry.system)
        seeds = [entry.code] if vocabulary else []
    if vocabulary is None or not seeds:
        return "not_found", ()
    kept: list[dict[str, Any]] = []
    for direction in spec.directions:
        for seed in seeds:
            try:
                relations = getattr(engine, direction)(vocabulary, seed, max_depth=spec.max_depth)
            except Exception as exc:  # one failing call must not stop the run (design D-8)
                return (
                    f"error: {type(exc).__name__}: {str(exc).splitlines()[0][:160] if str(exc) else ''}",
                    (),
                )
            kept.extend(_relation_candidates(relations, direction, vocabulary, engine))
    return ("found" if kept else "not_found"), tuple(kept)


def _relation_candidates(
    relations: Iterable[Any], direction: str, vocabulary: str, engine: StrategyEngine
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for relation in relations:
        fields = _fields(relation)
        target = _fields(fields["target"]) if fields.get("target") is not None else {}
        if target.get("code") is None or target.get("code") == fields.get("source"):
            continue
        out.append(
            {
                "strategy": "umls_hierarchy",
                "direction": direction,
                "depth": fields.get("depth"),
                "source": target.get("source") or vocabulary,
                "system_uri": engine.system_uri(target.get("source") or vocabulary),
                "code": target["code"],
                "display": fields.get("target_display") or target.get("display"),
                "relationship": (
                    "source-is-narrower-than-target"
                    if direction == "ancestors"
                    else "source-is-broader-than-target"
                ),
            }
        )
    return out


_RUN = {"search": _search, "umls_hierarchy": _hierarchy}


def _fields(item: Any) -> dict[str, Any]:
    """Attributes of an engine result object, or the keys of a mapping."""
    if isinstance(item, Mapping):
        return dict(item)
    return {
        k: getattr(item, k)
        for k in dir(item)
        if not k.startswith("_") and not callable(getattr(item, k))
    }


def strategy_counters(run: EnrichmentRun) -> dict[str, dict[str, int]]:
    """Per strategy: how many distinct codes ended in each outcome."""
    counters: dict[str, Counter[str]] = {}
    seen: set[tuple[str, str, str, str | None]] = set()
    for entry in run.entries:
        for name, outcome in entry.strategy_outcomes.items():
            key = (entry.system, entry.code, entry.version, name)
            if key in seen:
                continue
            seen.add(key)
            counters.setdefault(name, Counter())[outcome.split(":", 1)[0]] += 1
    return {
        name: {outcome: counter.get(outcome, 0) for outcome in OUTCOMES}
        for name, counter in sorted(counters.items())
    }
