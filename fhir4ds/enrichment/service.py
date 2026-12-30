"""The enricher: the one place fhir4ds calls medterm4ds for enrichment (design §5.3).

The protocol keeps the rest of the package free of medterm4ds; the single implementation
imports it lazily, so ``import fhir4ds`` is unchanged.
"""

from __future__ import annotations

from typing import Any, Protocol
from pathlib import Path

from .normalize import lookup_code, nullable_sort_key

ENRICHMENT_MODULE = "medterm4ds.services.enrichment"


class EnrichmentUnavailable(RuntimeError):
    """medterm4ds, or its enrichment service, is not installed."""


class Enricher(Protocol):
    def enrich(self, inputs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Answer a batch of ``{"system","code","declared_source_version"}`` dicts."""
        ...


class MedtermEnricher:
    """``enrich_codes`` from medterm4ds over an open terminology engine."""

    def __init__(self, engine: Any, *, policy: Any = None) -> None:
        self._enrich = _enrich_function()
        self._engine = engine
        self._policy = policy

    def enrich(self, inputs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        results = self._enrich(inputs, self._engine, policy=self._policy)
        return [r.to_dict() for r in results]


def _enrich_function():
    try:
        from importlib import import_module

        module = import_module(ENRICHMENT_MODULE)
    except ImportError as exc:
        raise EnrichmentUnavailable(
            "terminology enrichment needs medterm4ds with the enrichment service "
            "(medterm4ds 0.0.18 or later): pip install 'fhir4ds-v2[terminology]' "
            f"once that release is published ({exc})"
        ) from exc
    return module.enrich_codes


def open_terminology_engine(db_path: str) -> Any:
    """Open a medterm4ds terminology database read-only for enrichment.

    Raises:
        EnrichmentUnavailable: medterm4ds is not installed.
        ValueError: ``db_path`` names no regular file, or not a DuckDB database.
    """
    try:
        import medterm4ds
    except ImportError as exc:  # pragma: no cover - guarded by _enrich_function in practice
        raise EnrichmentUnavailable("terminology enrichment needs medterm4ds") from exc
    import duckdb

    path = Path(db_path) if db_path else None
    if path is None or not path.is_file():
        raise ValueError(f"terminology database not found: {db_path!r}")
    try:
        connection = duckdb.connect(str(path), read_only=True)
    except duckdb.IOException as exc:
        raise ValueError(
            f"terminology database {db_path!r} is not a DuckDB database: "
            f"{str(exc).splitlines()[0]}"
        ) from exc
    return medterm4ds.LocalDuckDBEngine(connection)


def enrich_tuples(
    tuples: list[tuple[str, str, str | None]],
    enricher: Enricher,
    *,
    normalize_formats: bool = True,
) -> list[dict[str, Any]]:
    """Answer the distinct lookup keys of ``tuples`` in one batch call.

    With ``normalize_formats`` the engine is asked for the vocabulary's own spelling of
    each code (``normalize.lookup_code``): two spellings of one code are one question.
    The answer keeps the input it was asked for, so callers match results by that key.
    """
    keys = sorted(
        {
            (
                system,
                lookup_code(system, code) if normalize_formats else code,
                version,
            )
            for system, code, version in tuples
        },
        key=nullable_sort_key,
    )
    if not keys:
        return []
    inputs = [
        {"system": system, "code": code, "declared_source_version": version}
        for system, code, version in keys
    ]
    answers = enricher.enrich(inputs)
    if len(answers) != len(inputs):
        raise EnrichmentUnavailable(f"the enricher answered {len(answers)} of {len(inputs)} inputs")
    return answers


class MedtermStrategyEngine:
    """The strategy services of medterm4ds over an open terminology engine (lazy import)."""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def resolve_system(self, system_uri: str) -> str | None:
        from medterm4ds.engines.fhir import fhir_uri_to_system

        return fhir_uri_to_system(system_uri)

    def system_uri(self, source: str) -> str | None:
        from medterm4ds.engines.fhir import system_to_fhir_uri

        return system_to_fhir_uri(source)

    def search(self, query: str, *, mode: str, sources: list[str], count: int) -> list[Any]:
        from medterm4ds.services.search import get_search_service

        return list(
            get_search_service().search(
                query, mode=mode, sources=sources, count=count, engine=self._engine
            )
        )

    def ancestors(self, source: str, code: str, *, max_depth: int) -> list[Any]:
        from medterm4ds.core.models import CodeRef
        from medterm4ds.services.hierarchy import get_ancestors

        return list(get_ancestors([CodeRef(source, code)], self._engine, max_depth=max_depth))

    def descendants(self, source: str, code: str, *, max_depth: int) -> list[Any]:
        from medterm4ds.core.models import CodeRef
        from medterm4ds.services.hierarchy import get_descendants

        return list(get_descendants([CodeRef(source, code)], self._engine, max_depth=max_depth))

    def covered(self, mode: str, source: str) -> bool | None:
        """Whether the serving index holds ``source`` (medterm4ds PR #38, WP-68 item 3), or
        None when the installed medterm4ds cannot say."""
        from medterm4ds.services.search import get_search_service

        service = get_search_service()
        if not hasattr(service, "index_coverage"):
            return None
        modes = ("lexical", "semantic") if mode == "hybrid" else (mode,)
        return any(str(source).upper() in service.index_coverage(m)["vocabularies"] for m in modes)

    @property
    def index_version(self) -> str | None:
        return None  # each hit carries its own index version (WP-68 item 2); no run-wide one
