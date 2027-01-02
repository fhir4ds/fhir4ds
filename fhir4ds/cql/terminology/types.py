"""Public data types for the terminology abstraction layer.

These dataclasses are the wire format returned by
:class:`fhir4ds.cql.terminology.endpoint.TerminologyEndpoint` implementations.
They are deliberately minimal so the Protocol can be implemented by both an
HTTP sidecar adapter and an in-process library adapter without coupling.

References:
    FHIR R4 ValueSet $expand operation:
        https://hl7.org/fhir/R4/valueset-operation-expand.html
    FHIR R4 ValueSet.expansion.contains:
        https://hl7.org/fhir/R4/valueset-definitions.html#ValueSet.expansion.contains
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class CodeRef:
    """A single normalized code reference.

    Attributes:
        system: Canonical code system URL (already normalized via
            :meth:`fhir4ds.cql.terminology.system_resolver.SystemResolver.normalize`).
            SNOMED module-specific URLs (e.g.
            ``http://snomed.info/sct/731000124108``) MUST be reduced to their
            base form (``http://snomed.info/sct``) before construction.
        code: The code value as a string.
        display: Optional human-readable display string.
    """

    system: str
    code: str
    display: Optional[str] = None


#: The match-grade vocabulary medterm4ds EMITS into search results and into the
#: ``match-grade`` sub-extension of an auto-coded Coding. Authoritative order is
#: medterm4ds's ``services/extraction.py::_GRADE_ORDER`` — ``certain`` and
#: ``exact`` are equally strong (rank 0), then ``probable``, ``possible``,
#: ``broader``. Consumers filtering results by grade should use
#: :data:`MATCH_GRADE_RANK` (or :data:`MATCH_GRADE_ALIASES`) rather than a
#: hard-coded name list, so no emitted grade is silently dropped.
MATCH_GRADES: tuple[str, ...] = ("certain", "exact", "probable", "possible", "broader")

#: Rank of every EMITTED grade (lower = stronger, per medterm4ds).
MATCH_GRADE_RANK: dict[str, int] = {
    "certain": 0,
    "exact": 0,
    "probable": 1,
    "possible": 2,
    "broader": 3,
}

#: Legacy grade spellings accepted on READ (pre-medterm4ds-0.0.9 cache rows and
#: older fhir4ds adapters) mapped to the emitted grade they rank as. No in-tree
#: producer emits these; ``ambiguous`` is additionally the unranked sentinel
#: below.
MATCH_GRADE_ALIASES: dict[str, str] = {
    "ambiguous": "possible",
    "no-match": "broader",
}

#: Grade reported when an endpoint supplies none — "unranked", deliberately not
#: one of :data:`MATCH_GRADES` (it is also the legacy alias of ``possible``).
UNRANKED_MATCH_GRADE = "ambiguous"


def match_grade_rank(grade: str | None, default: int = 3) -> int:
    """Rank a match grade for threshold filtering (lower = stronger).

    Accepts every emitted grade plus the legacy aliases. An unknown or missing
    grade ranks as ``default`` (the weakest grade) — callers filtering on a
    threshold keep the value rather than discarding an unrecognised bucket.
    """
    if not grade:
        return default
    canonical = MATCH_GRADE_ALIASES.get(grade, grade)
    return MATCH_GRADE_RANK.get(canonical, default)


@dataclass(frozen=True)
class SearchResult(CodeRef):
    """A ranked terminology-discovery result.

    Returned by ``TerminologyEndpoint.search_text`` /
    ``TerminologyEndpoint.search_batch``. Extends :class:`CodeRef` with
    search metadata from medterm4ds's ``$search`` operation (a medterm4ds
    extension to FHIR R4).

    Attributes:
        score: Relevance score from the underlying ranking engine.
            Higher is more relevant.
        match_grade: Coarse-grained match bucket, one of
            :data:`MATCH_GRADES` — ``"certain"``, ``"exact"``, ``"probable"``,
            ``"possible"`` or ``"broader"`` (medterm4ds's own grade
            vocabulary, ranked by :data:`MATCH_GRADE_RANK`). A grade is
            whatever the endpoint reported; when an endpoint reports none,
            adapters fall back to :data:`UNRANKED_MATCH_GRADE`
            (``"ambiguous"``), which is NOT an emitted grade. Consumers that
            filter on a grade should compare through
            :func:`match_grade_rank` / :data:`MATCH_GRADE_ALIASES` so the two
            legacy spellings keep working.
        search_mode: Ranking strategy used. One of ``"lexical"``,
            ``"hybrid"``, or ``"semantic"``.
        index_version: Optional version tag of the underlying terminology
            index at search time. Propagated for audit / reproducibility.
    """

    score: float = 0.0
    match_grade: str = UNRANKED_MATCH_GRADE
    search_mode: str = "hybrid"
    index_version: Optional[str] = None


@dataclass(frozen=True)
class TerminologyConfig:
    """Configuration for :func:`get_terminology_endpoint`.

    All fields have safe defaults so a freshly-constructed
    ``TerminologyConfig()`` describes the disabled (zero-dependency) mode.
    The factory reads this from environment variables when no explicit
    config is supplied.

    Attributes:
        mode: Adapter selection. One of ``"disabled"`` (default),
            ``"http"``, or ``"in_process"``.
        url: Base URL for the HTTP sidecar (HTTP mode only). The adapter
            appends FHIR R4 paths (e.g. ``/fhir/ValueSet/$expand``).
        timeout_seconds: Bounded HTTP timeout in seconds. Every ``httpx``
            call uses ``timeout=timeout_seconds`` (never ``None``).
        medterm4ds_db_path: Optional DuckDB path for the in-process
            medterm4ds engine. When ``None`` the engine uses its default.
        search_index_dir: Optional directory containing prebuilt search
            indexes for the in-process adapter.
    """

    mode: str = "disabled"
    url: Optional[str] = None
    timeout_seconds: float = 5.0
    medterm4ds_db_path: Optional[str] = None
    search_index_dir: Optional[str] = None
