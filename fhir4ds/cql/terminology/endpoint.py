"""The TerminologyEndpoint structural Protocol.

This is a ``typing.Protocol`` so test doubles and adapter implementations
do not need to inherit from it — they only need to provide the four
methods with matching signatures (structural / duck typing).

Design rationale:
    * All ``expand`` variants return ``list[CodeRef]`` (not generators) so
      Phase 3's closure-table loader can iterate the result multiple
      times without re-invoking the endpoint.
    * System URIs returned by adapters MUST be normalized via
      :class:`fhir4ds.cql.terminology.system_resolver.SystemResolver` so
      SNOMED module URLs (``http://snomed.info/sct/731000124108``) reduce
      to ``http://snomed.info/sct`` and join cleanly with rows from
      ``loader.load_valuesets()``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable
from urllib.parse import parse_qs, urlparse

from .system_mappings import normalize_system_url
from .types import CodeRef, SearchResult


@runtime_checkable
class TerminologyEndpoint(Protocol):
    """Structural protocol for terminology service adapters.

    Two reference implementations ship with fhir4ds:

    * :class:`fhir4ds.cql.terminology.http_adapter.HTTPTerminologyEndpoint`
      — talks to a medterm4ds (or any FHIR R4-compatible) HTTP sidecar.
    * :class:`fhir4ds.cql.terminology.in_process_adapter.InProcessTerminologyEndpoint`
      — calls ``medterm4ds`` services in-process.

    Test doubles may implement this protocol with stubbed returns.
    """

    def expand(self, valueset_url: str) -> list[CodeRef]:
        """Expand a ValueSet by its canonical URL.

        Covers three medterm4ds expansion modes:
            1. Plain canonical (``url=http://example.org/ValueSet/Foo``).
            2. ``fhir_vs`` shorthand (e.g.
               ``http://snomed.info/sct?fhir_vs=isa/73211009``).
            3. Filter expansion (text autocomplete).

        Args:
            valueset_url: Canonical ValueSet URL (or ``fhir_vs`` pattern).

        Returns:
            Bounded list of normalized :class:`CodeRef`. Empty list when
            the endpoint returns no codes.

        Raises:
            Exception: Network / parse / timeout failures. The
                :class:`~fhir4ds.cql.dependency.resolver.DependencyResolver`
                fallback path catches and degrades these to ``None``;
                direct callers decide their own error policy.
        """
        ...

    def expand_intensional(self, value_set: dict) -> list[CodeRef]:
        """Expand an intensional ValueSet resource.

        Used when the caller already has a ValueSet resource with
        ``compose.include[].filter[op=is-a|descendant-of]`` rules.

        Args:
            value_set: A FHIR R4 ValueSet resource dict (must contain a
                ``compose`` key).

        Returns:
            Bounded list of normalized :class:`CodeRef`.
        """
        ...

    def search_text(
        self,
        query: str,
        category: str,
        *,
        mode: str = "hybrid",
    ) -> list[SearchResult]:
        """Search terminology names by free text.

        Backed by medterm4ds's ``$search`` operation on
        ``/fhir/CodeSystem/$search``. NOT a FHIR R4 standard operation —
        medterm4ds extension for auto-coding (Phase 2) and NER (Phase 4).

        Args:
            query: Free-text search query (e.g. ``"diabetes"``).
            category: Coarse category hint (e.g. ``"condition"``,
                ``"medication"``, ``"lab"``). Mapped to source filters
                inside the adapter.
            mode: Ranking mode (``"lexical"``, ``"hybrid"``,
                ``"semantic"``). Defaults to ``"hybrid"``.

        Returns:
            Bounded list of ranked :class:`SearchResult`.
        """
        ...

    def search_batch(
        self,
        queries: list[tuple[str, str]],
        *,
        mode: str = "hybrid",
    ) -> list[list[SearchResult]]:
        """Run multiple ``search_text`` calls efficiently.

        Args:
            queries: List of ``(query, category)`` pairs.
            mode: Ranking mode (forwarded to ``search_text``).

        Returns:
            Parallel list of result lists (one per input query).
        """
        ...


# ----------------------------------------------------------------------
# Shared argument-type guards (QA-D8H-002, INV-8).
#
# Protocol methods must reject wrong-type arguments with a TypeError at
# the boundary — BEFORE the circuit breaker check. Without these, the
# HTTP adapter performed a live network call with ``url=None``, and the
# in-process adapter swallowed medterm4ds's own TypeError and returned
# ``[]`` (silently empty membership — the worst failure mode).
# Implementations should call these as the first statement of the
# public method body.
# ----------------------------------------------------------------------
def require_str_arg(value: object, name: str) -> None:
    """Raise ``TypeError`` when ``value`` is not a non-optional ``str``."""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str, got {type(value).__name__}")


def require_query_pairs(queries: object) -> None:
    """Raise ``TypeError`` unless ``queries`` is a list of (str, str) pairs."""
    if not isinstance(queries, list) or not all(
        isinstance(q, tuple)
        and len(q) == 2
        and isinstance(q[0], str)
        and isinstance(q[1], str)
        for q in queries
    ):
        raise TypeError(
            "queries must be a list of (query, category) str tuples, got "
            f"{type(queries).__name__}"
        )


def require_dict_arg(value: object, name: str) -> None:
    """Raise ``TypeError`` when ``value`` is not a ``dict``.

    QA-D8E-001 (D8 EXPLORER, INV-8): ``expand_intensional`` missed the
    QA-D8H-002 guard family — the HTTP adapter POSTed wrong-typed bodies
    on a live network call, and the in-process adapter's degrade path
    crashed with a raw ``AttributeError`` from inside its own except
    handler (``value_set.get(...)``) after swallowing the upstream
    ``TypeError`` as ``[]``.
    """
    if not isinstance(value, dict):
        raise TypeError(f"{name} must be a dict, got {type(value).__name__}")


def coderef_from_item(system: object, code: object, display: object) -> CodeRef | None:
    """The ONE rule that reads a ``(system, code, display)`` item of a server answer.

    Both adapters convert through this function (v0.0.33 QA-D12-006: the HTTP
    adapter used to coerce ``code=7`` to ``"7"``, keep a blank code, keep a
    non-string display and leave a source mnemonic as the ``system``; the
    in-process adapter dropped or normalized each one). FHIR R4
    ``ValueSet.expansion.contains.code`` and ``CodeSystem.code`` are 1..1
    ``code`` (a string): a non-string system, a non-string or blank code is a
    malformed item and is dropped, never coerced into a CodeRef that would
    join no ``valueset_codes`` row; a non-string or empty display is no
    display; the system is normalized by :func:`normalize_system_url`.
    """
    if not isinstance(system, str) or not isinstance(code, str) or not code.strip():
        return None
    normalized_system = normalize_system_url(system)
    if normalized_system is None:
        return None
    return CodeRef(
        system=normalized_system,
        code=code,
        display=display if isinstance(display, str) and display else None,
    )


def expansion_shape_error(payload: object) -> str | None:
    """Why ``payload`` cannot be read as a FHIR ValueSet ``$expand`` result.

    ``None`` means well formed. Both adapters read the same shape — an object
    whose ``expansion`` (when present) is an object whose ``contains`` (when
    present) is a list — so the judgement lives here, in ONE place
    (v0.0.29 QA-D12-003).

    A wrong-shaped 200 used to be indistinguishable from a legitimate empty
    expansion: the adapters answered ``[]`` with no log line, no counter
    increment and a closed breaker, which is the AMUX-115 "silently empty
    membership" failure mode one layer below the capability-refusal guard.

    Deliberate tolerances (pinned by QA-D12E-001/002/003): item-level junk
    INSIDE ``contains[]`` is skipped by the callers, and an ``expansion`` with
    no ``contains`` is a legitimately empty expansion.
    """
    if not isinstance(payload, dict):
        return f"expand body is not a JSON object (got {type(payload).__name__})"
    if "expansion" not in payload:
        return "expand body has no 'expansion' member (not a ValueSet $expand result)"
    expansion = payload["expansion"]
    if expansion is None:
        return "expand body has a null 'expansion' member"
    if not isinstance(expansion, dict):
        return f"expand body's 'expansion' is {type(expansion).__name__}, not an object"
    contains = expansion.get("contains")
    if contains is not None and not isinstance(contains, list):
        return f"expand body's 'expansion.contains' is {type(contains).__name__}, not an array"
    return None


#: FHIR R4 ValueSet $expand: an incomplete expansion carries this extension
#: (valueset-operation-expand.html, "Limited Expansion").
VALUESET_TOO_COSTLY_EXTENSION = "http://hl7.org/fhir/StructureDefinition/valueset-toocostly"


def _extension_text(extension: dict) -> list[str]:
    """The text one ``valueset-toocostly`` extension carries.

    FHIR R4 ``extensibility.html``: an extension may nest other extensions, and
    medterm4ds 0.0.18 puts its reason there (``valueBoolean`` on the outer
    extension, ``extension[url=reason].valueString`` inside it). A server may
    also write ``valueString`` on the outer extension itself, so both are read.
    """
    texts: list[str] = []
    own = extension.get("valueString")
    if isinstance(own, str) and own.strip():
        texts.append(own.strip())
    nested = extension.get("extension")
    if isinstance(nested, list):
        for inner in nested:
            if isinstance(inner, dict):
                text = inner.get("valueString")
                if isinstance(text, str) and text.strip():
                    texts.append(text.strip())
    return texts


def expansion_truncation(payload: object) -> str | None:
    """Why a ``$expand`` result is incomplete, or ``None`` when it is complete.

    FHIR R4 ``valueset-operation-expand.html``: an expansion the server could
    not finish carries ``expansion.extension`` with the
    ``valueset-toocostly`` URL, and ``expansion.total`` (when present) is the
    number of codes the complete expansion would hold. Both adapters read the
    judgement here so a truncated answer never looks complete on one transport
    and incomplete on the other.

    The server's reason travels with the flag (``_extension_text``): it names
    the remedy ("set FHIR_VS_MAX_DEPTH to override"). With no text at all the
    reason is ``"too costly"`` once, never ``"too costly: too costly"``.
    """
    if not isinstance(payload, dict):
        return None
    expansion = payload.get("expansion")
    if not isinstance(expansion, dict):
        return None
    texts: list[str] = []
    marked = False
    for extension in expansion.get("extension") or []:
        if isinstance(extension, dict) and extension.get("url") == VALUESET_TOO_COSTLY_EXTENSION:
            marked = True
            texts.extend(_extension_text(extension))
    if texts:
        return f"too costly: {'; '.join(texts)}"
    if marked:
        return "too costly"
    total = expansion.get("total")
    contains = expansion.get("contains")
    if isinstance(total, int) and not isinstance(total, bool) and isinstance(contains, list):
        if total > len(contains):
            return f"count-limited: {len(contains)} of {total} codes returned"
    return None


def is_fhir_vs_url(url: str) -> bool:
    """Return True when *url* carries a FHIR implicit ValueSet ``fhir_vs`` query parameter.

    Recognises all standard FHIR R4 / medterm4ds SNOMED CT implicit forms
    (e.g. ``http://snomed.info/sct/404684003?fhir_vs=isa``,
    ``http://snomed.info/sct?fhir_vs=isa/404684003``,
    ``http://snomed.info/sct/404684003?fhir_vs``) via stdlib URL parsing.
    """
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        # Malformed URL (e.g. an invalid IPv6 bracket): not an implicit URL.
        return False
    if not parsed.query:
        return False
    params = parse_qs(parsed.query, keep_blank_values=True)
    return "fhir_vs" in params
