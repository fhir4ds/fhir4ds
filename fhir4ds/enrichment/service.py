"""The enricher: the one place fhir4ds calls medterm4ds for enrichment (design §5.3).

The protocol keeps the rest of the package free of medterm4ds; the single implementation
imports it lazily, so ``import fhir4ds`` is unchanged.
"""

from __future__ import annotations

from typing import Any, Protocol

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
    """Open a medterm4ds terminology database read-only for enrichment."""
    try:
        import medterm4ds
    except ImportError as exc:  # pragma: no cover - guarded by _enrich_function in practice
        raise EnrichmentUnavailable("terminology enrichment needs medterm4ds") from exc
    import duckdb

    return medterm4ds.LocalDuckDBEngine(duckdb.connect(db_path, read_only=True))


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
