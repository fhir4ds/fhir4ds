"""In-process adapter for the terminology endpoint abstraction.

Calls ``medterm4ds`` services directly without going through HTTP.
``medterm4ds`` is imported lazily inside ``__init__`` so that simply
having ``fhir4ds`` installed does NOT require ``medterm4ds``.

The module body itself only imports stdlib + fhir4ds internals; the
factory only imports this module when the user explicitly opts into
``in_process`` mode.

Circuit breaker:
    Tracks consecutive failures per-instance. After ``breaker_threshold``
    failures in a row, subsequent calls are short-circuited (returning
    ``[]``) for ``breaker_cooldown_seconds``. The in_process adapter
    catches underlying exceptions and returns ``[]`` by contract; the
    breaker is fed via an internal instrumented call wrapper so failure
    counting still works.

Concurrency (FHIR4-25):
    medterm4ds' threading guide (``docs/threading-and-embedding.md``, PR
    #24) states the contract the HOST must enforce: **one thread per
    DuckDB connection** — the DuckDB Python connection is not thread-safe
    under concurrent use, and breaching it surfaces row-shape errors
    (``ValueError: not enough values to unpack``). The engine this adapter
    owns holds exactly one such connection, so every engine-touching
    method (``expand``, ``expand_intensional``, ``search_text``) runs
    under ONE re-entrant lock: concurrent callers queue instead of
    sharing the connection. That is the guide's documented remedy ("an
    external lock around engine calls that share a connection"), applied
    inside the adapter so no host has to remember it. The circuit-breaker
    counters ride the same lock, so they are race-free too.

    medterm4ds also serializes its own native inference (``_infer_lock``,
    0.0.14+), which is why torch and DuckDB now coexist in one process —
    in-process embedding is the SUPPORTED pattern. The HTTP sidecar
    remains useful for process isolation and independent scaling, not for
    correctness.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

import duckdb

from ..duckdb.udf.system_resolver import SystemResolver
from .endpoint import expansion_shape_error
from .errors import TerminologyCapabilityError
from .system_mappings import (
    CATEGORY_TO_SOURCES,
    SOURCE_MNEMONIC_TO_URL,
    category_to_source_mnemonics,
)
from .types import CodeRef, SearchResult

_logger = logging.getLogger(__name__)


def prefer_terminology_layout(cache_root=None) -> str:
    """Choose the medterm4ds artifact layout for in-process search.

    Provenance rule (Joel, 2026-11-01): medterm4ds searches must serve
    from the HuggingFace ``fhir4ds/terminology`` release. When that
    release is cached locally (``<cache_root>/terminology/<release>``)
    we pin ``MEDTERM4DS_LAYOUT=terminology`` so serving binds the
    fhir4ds/terminology artifacts explicitly instead of silently
    falling through to the legacy revision-keyed cache or a stale
    auto-provisioned lookup database. When the release is NOT cached we
    leave medterm4ds's ``auto`` resolution untouched (terminology ->
    split -> legacy) so environments without the release keep working.

    IMPORTANT: this function must NOT import medterm4ds — the package
    ``__init__`` imports ``services.search``, which reads
    ``MEDTERM4DS_LAYOUT`` at import time. The release check is therefore
    purely filesystem-based (manifest.json presence).

    Returns the layout value that was (or would be) pinned: never mutates
    the environment if the operator already set ``MEDTERM4DS_LAYOUT``.
    """
    import json
    import os
    from pathlib import Path

    if os.environ.get("MEDTERM4DS_LAYOUT"):
        return os.environ["MEDTERM4DS_LAYOUT"]
    if cache_root is None:
        # Mirror medterm4ds.core.paths.cache_dir() without importing
        # medterm4ds: MEDTERM4DS_CACHE_DIR (operator-managed, used as-is,
        # with ~ expanded) wins over the default ~/.cache/medterm4ds root
        # (QA-005 — operator caches must also receive the terminology
        # release pin).
        env_root = os.getenv("MEDTERM4DS_CACHE_DIR")
        if env_root:
            cache_root = Path(env_root).expanduser()
        else:
            cache_root = Path.home() / ".cache" / "medterm4ds"
    layout = "auto"
    term_dir = Path(cache_root) / "terminology"
    if term_dir.is_dir():
        for release_dir in sorted(term_dir.iterdir()):
            manifest = release_dir / "manifest.json"
            if not manifest.is_file():
                continue
            try:
                repo = (json.loads(manifest.read_text()) or {}).get("repo")
            except (OSError, ValueError):
                continue
            if repo == "fhir4ds/terminology":
                layout = "terminology"
                break
    os.environ["MEDTERM4DS_LAYOUT"] = layout
    return layout

# ----------------------------------------------------------------------
# medterm4ds source-mnemonic -> FHIR canonical URL translation.
#
# The map now lives in its canonical home at
# :mod:`fhir4ds.cql.terminology.system_mappings` so it can be shared
# with Phase 4's notes-pipeline without private-import coupling. The
# backward-compat alias below keeps existing internal references working.
# ----------------------------------------------------------------------

#: Backward-compat alias for code that pre-dates the system_mappings
#: refactor. New code should import ``SOURCE_MNEMONIC_TO_URL`` from
#: :mod:`fhir4ds.cql.terminology.system_mappings`.
_SOURCE_MNEMONIC_TO_URL: dict[str, str] = SOURCE_MNEMONIC_TO_URL


def _build_expand_capability_error(valueset_url: str, e: Exception) -> TerminologyCapabilityError:
    """Map a medterm4ds capability refusal (``ValueError``) to a typed error.

    One message for both ``expand`` branches (``expand_url_pattern`` and the
    facade's ``expand_url``), distinguishing an implicit ``fhir_vs`` URL (which
    medterm4ds does serve, so the refusal is about the code or qualifier) from
    a stored canonical URL (which medterm4ds cannot look up at all).
    """
    from .endpoint import is_fhir_vs_url

    if is_fhir_vs_url(valueset_url):
        return TerminologyCapabilityError(
            f"in-process medterm4ds refused implicit fhir_vs "
            f"ValueSet expansion for {valueset_url!r}: {e}. "
            "Check the code system, concept code, and fhir_vs "
            "qualifier supported by medterm4ds, or expand a "
            "ValueSet body via expand_intensional()."
        )
    return TerminologyCapabilityError(
        f"in-process medterm4ds refused ValueSet expansion "
        f"for {valueset_url!r}: {e}. The medterm4ds engine "
        "resolves only SNOMED CT fhir_vs implicit URLs — it "
        "has no registry of stored ValueSets by canonical "
        "URL. Load the ValueSet locally, POST its definition "
        "via expand_intensional(), or point the endpoint at "
        "a full terminology server."
    )


#: The count sent with every intensional expansion (both transports).
_EXPANSION_COUNT = 1000


class TerminologyDatabaseUnavailable(RuntimeError):
    """The in-process engine could not be built because medterm4ds has no usable
    terminology database (none built, or the configured path is missing).

    A ``RuntimeError``, so existing callers that catch that are unaffected. It is
    its own type so callers can tell this configuration condition apart from any
    other engine failure: a test suite should SKIP on it, never on other errors.
    """


class InProcessTerminologyEndpoint:
    """Terminology adapter that calls ``medterm4ds`` in-process.

    Holds a single shared ``DiscoveryEngine`` so the underlying DuckDB
    connection and search indexes are constructed once per adapter
    instance.

    Args:
        medterm4ds_db_path: Optional path to a medterm4ds DuckDB file.
            When ``None`` medterm4ds's own default discovery applies.
        search_index_dir: Optional directory of prebuilt search indexes.
        breaker_threshold: Consecutive failures before the circuit breaker
            trips. Once tripped, protocol methods short-circuit to ``[]``
            for ``breaker_cooldown_seconds``. Defaults to 5.
        breaker_cooldown_seconds: Seconds the breaker stays tripped before
            a half-open probe call is permitted. Defaults to 60.0.

    Raises:
        ImportError: ``medterm4ds`` is not installed. The factory wraps
            this in a clearer install hint, but the same error is raised
            here for callers that construct the adapter directly.

    Thread safety:
        Safe for concurrent use. All engine-touching methods are
        serialized through one re-entrant lock because the medterm4ds
        engine owns a single DuckDB connection (the one-thread-per-
        connection contract in medterm4ds ``docs/threading-and-
        embedding.md``). Concurrent callers queue; throughput is bounded
        by that connection, not by this class.
    """

    def __init__(
        self,
        medterm4ds_db_path: Optional[str] = None,
        search_index_dir: Optional[str] = None,
        *,
        breaker_threshold: int = 5,
        breaker_cooldown_seconds: float = 60.0,
    ) -> None:
        # Lazy import — INV-1 / INV-3: top-level `import fhir4ds` must
        # never pull medterm4ds. Only opt-in callers pay this cost.
        #
        # The published medterm4ds wheel exposes LocalDuckDBEngine via
        # the top-level re-export (``medterm4ds.LocalDuckDBEngine``) and
        # also at ``medterm4ds.engines.duckdb.engine.LocalDuckDBEngine``.
        # We try the canonical top-level path first; the full path is a
        # safety net in case a future medterm4ds drops the re-export.
        # Provenance rule first: pin the artifact layout BEFORE any
        # medterm4ds import — importing the medterm4ds package (even just
        # a submodule) pulls services.search, which reads
        # MEDTERM4DS_LAYOUT at import time.
        # A blank path is no path (the medterm4ds convention): passing it on
        # opened the process working directory as a database.
        medterm4ds_db_path = medterm4ds_db_path or None
        if medterm4ds_db_path is None and search_index_dir is None:
            _layout = prefer_terminology_layout()
            _logger.debug("medterm4ds artifact layout: %s", _layout)
        try:
            from medterm4ds import LocalDuckDBEngine  # type: ignore
        except ImportError:
            try:
                from medterm4ds.engines.duckdb.engine import (  # type: ignore
                    LocalDuckDBEngine,
                )
            except ImportError as e:  # pragma: no cover
                raise ImportError(
                    "Could not import LocalDuckDBEngine from medterm4ds. "
                    "Install with: pip install 'fhir4ds-v2[terminology]'"
                ) from e

        self._medterm4ds_db_path = medterm4ds_db_path
        self._search_index_dir = search_index_dir
        self._breaker_threshold = int(breaker_threshold)
        self._breaker_cooldown_seconds = float(breaker_cooldown_seconds)
        # Breaker state — mutated only while ``_engine_lock`` is held.
        self._consecutive_failures: int = 0
        self._tripped_until: float = 0.0
        # FHIR4-54: CUMULATIVE swallowed-failure counters. The breaker's
        # ``_consecutive_failures`` resets on success, so it cannot answer
        # "did this run degrade?" — a leg that swallowed thousands of search
        # errors looks identical to a clean one from the outside, which is how
        # a benchmark reported 0% coverage as a successful run.
        self._swallowed_failures: int = 0
        # An expansion the engine could not finish (depth cap, count limit)
        # still answers its partial code list; it is counted and logged so a
        # subset never reads as the whole ValueSet (same contract as HTTP).
        self._truncated_expansions: int = 0
        self.last_expansion_truncated: str | None = None
        self._first_swallowed_error: str = ""
        # FHIR4-25: the engine below owns ONE DuckDB connection, which is
        # not thread-safe (medterm4ds threading guide). Every engine call
        # is serialized through this lock. Re-entrant so a protocol method
        # may call a sibling helper without deadlocking.
        self._engine_lock = threading.RLock()

        # Construct the shared engine. The published medterm4ds wheel
        # exposes ``connect(db_path=...)`` as the stable public entry
        # point — it provisions the cache, builds/loads indexes, and
        # returns a Terminology whose ``.engine`` is a DiscoveryEngine
        # we can drive. Constructing LocalDuckDBEngine directly was the
        # older pattern but the published 0.0.1 wheel changed its
        # signature to require a DuckDB connection, so going through
        # ``connect()`` is the supported path.
        #
        # We keep references to BOTH ``term`` (the Terminology facade)
        # and ``term.engine`` (the DiscoveryEngine). expand() goes
        # through the facade (Option B per the medterm4ds team —
        # ``term.expand_url(url)`` returns a flat list of CodeRefs);
        # search_text / search_batch drive the engine directly because
        # the facade does not expose them.
        self._terminology: Any = None
        try:
            import medterm4ds as _m  # type: ignore
            if search_index_dir is not None:
                # medterm4ds 0.0.2 connect() has no search_index_dir
                # param (indexes live inside the prepared cache). Kept
                # only for the TypeError fallback path below.
                _logger.debug(
                    "search_index_dir=%r ignored: medterm4ds connect() "
                    "does not accept it (only used on the legacy "
                    "LocalDuckDBEngine fallback path)",
                    search_index_dir,
                )
            try:
                # D12 SKEPTIC (v0.0.26): no cache_indexes kwarg. Since
                # medterm4ds 0.0.12, connect()'s cache_indexes only takes
                # effect together with prepare_cache=True, and medterm4ds's
                # own QC-470 recommends NOT preparing read-mostly workloads
                # (index creation adds ~28s + ~0.8GB at startup for little
                # gain). The former ``cache_indexes=True`` call was a
                # silent no-op under the pinned >=0.0.14 contract.
                self._terminology = _m.connect(
                    db_path=medterm4ds_db_path,
                )
            except TypeError:
                # medterm4ds without the db_path kwarg (pre-0.0.2 drift).
                self._terminology = _m.connect()
            # Terminology.engine is a LocalDuckDBEngine (subclass of
            # DiscoveryEngine via the runtime-checkable Protocol). The
            # engine is intentionally NOT prepared at connect time (see
            # the D12 note above): search serves directly off the lookup
            # database, matching medterm4ds's own server defaults.
            self._engine = self._terminology.engine
        except duckdb.Error as e:
            # The path names no DuckDB database (missing, a directory, another
            # file format): the same configuration condition as a missing
            # database, not an engine failure. DuckDB's own exception classes
            # are not RuntimeErrors, so this wrap keeps the class contract.
            raise TerminologyDatabaseUnavailable(
                f"medterm4ds terminology database unavailable: "
                f"{medterm4ds_db_path!r}: {str(e).splitlines()[0]}. "
                "Check FHIR4DS_TERMINOLOGY_DB (must point to a DuckDB "
                "file built by medterm4ds)."
            ) from e
        except RuntimeError as e:
            # medterm4ds 0.0.2 raises RuntimeError when db_path is set
            # but missing. This is a configuration error the user must
            # fix — surface a hint instead of the raw message.
            # factory.py intentionally leaves adapter errors uncaught,
            # so this re-raise IS the user-facing error.
            raise TerminologyDatabaseUnavailable(
                f"medterm4ds terminology database unavailable: {e}. "
                "Check FHIR4DS_TERMINOLOGY_DB (must point to a DuckDB "
                "file built by medterm4ds). Remediation: build one via "
                "'medterm4ds data build-duckdb', auto-provision by "
                "omitting the db path, or — if the DB was provisioned "
                "by medterm4ds 0.0.1 — rebuild it for prepared-schema "
                "0.9 via 'medterm4ds data prepare-derived --db <path>'."
            ) from e
        except TypeError:
            # Older medterm4ds: ``connect()`` may not accept db_path
            # as kwarg. Fall back to direct engine construction.
            engine_kwargs: dict[str, Any] = {}
            if medterm4ds_db_path is not None:
                engine_kwargs["db_path"] = medterm4ds_db_path
            if search_index_dir is not None:
                engine_kwargs["search_index_dir"] = search_index_dir
            try:
                self._engine = LocalDuckDBEngine(**engine_kwargs)
            except TypeError:
                # Engine signature drift: fall back to no-kwargs construction
                # so a medterm4ds version that doesn't accept these kwargs
                # still works. Phase 1 favors robustness over strictness.
                self._engine = LocalDuckDBEngine()
        except ImportError as e:  # pragma: no cover - exercised via factory tests
            raise ImportError(
                "medterm4ds is required for InProcessTerminologyEndpoint. "
                "Install with: pip install 'fhir4ds-v2[terminology]'"
            ) from e

    # ------------------------------------------------------------------
    # Circuit breaker helpers (single-threaded — see class docstring).
    # ------------------------------------------------------------------

    def _is_breaker_open(self, now: float) -> bool:
        """Return True when the breaker is fully open (skip the call)."""
        if self._consecutive_failures < self._breaker_threshold:
            return False
        if now >= self._tripped_until:
            return False
        return True

    def _on_call_success(self) -> None:
        """Reset failure counters on a successful call."""
        self._consecutive_failures = 0
        self._tripped_until = 0.0

    def _on_call_failure(
        self,
        reason: "BaseException | str | None" = None,
        *,
        count_breaker: bool = True,
    ) -> None:
        """Increment failure counters and trip the breaker when threshold met.

        Every swallowed engine failure must come through here so the
        coordinates survive into the caller's report (FHIR4-54). ``reason``
        is recorded for the FIRST failure only: one representative cause is
        what distinguishes "the whole leg was broken" from "a few codes
        missed".

        ``count_breaker=False`` feeds the CUMULATIVE counter only. That is for
        degradations that are not faults of the backend (a missing optional
        helper): the leg must still report that it degraded, while the breaker
        must not trip and start fast-failing healthy calls (v0.0.29 QA-D12-004
        — the ``expand_intensional`` helper-missing branch used to feed
        neither).
        """
        self._swallowed_failures += 1
        if reason is not None and not self._first_swallowed_error:
            if isinstance(reason, BaseException):
                self._first_swallowed_error = (
                    f"{type(reason).__name__}: {reason}")
            else:
                self._first_swallowed_error = str(reason)
        if not count_breaker:
            return
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._breaker_threshold:
            self._tripped_until = time.monotonic() + self._breaker_cooldown_seconds
            _logger.error(
                "terminology circuit breaker tripped after %d consecutive failures; "
                "fast-failing subsequent calls for %.1fs",
                self._consecutive_failures,
                self._breaker_cooldown_seconds,
            )

    # ------------------------------------------------------------------
    # Degradation reporting (FHIR4-54)
    # ------------------------------------------------------------------

    @property
    def swallowed_failure_count(self) -> int:
        """Cumulative engine-call failures swallowed since construction."""
        return int(self._swallowed_failures)

    @property
    def first_swallowed_error(self) -> str:
        """Text of the first swallowed failure, or ``''`` when none."""
        return self._first_swallowed_error

    def degradation_report(self) -> dict:
        """Swallowed-failure coordinates for a caller's run report.

        A caller that must distinguish "clean run" from "every search failed
        and we degraded to no codings" reads this instead of the logs.
        """
        return {
            "endpoint_errors": int(self._swallowed_failures),
            "first_endpoint_error": self._first_swallowed_error or None,
        }

    @property
    def truncated_expansion_count(self) -> int:
        """Expansions answered incomplete (a strict subset of the ValueSet)."""
        return int(self._truncated_expansions)

    def _note_truncated(self, url: object, reason: str) -> None:
        self.last_expansion_truncated = reason
        self._truncated_expansions += 1
        _logger.warning(
            "in-process terminology expansion for %s is INCOMPLETE (%s): membership "
            "against it matches a subset of the ValueSet",
            url,
            reason,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_system(system: Any) -> Optional[str]:
        """Normalize a system value to its FHIR canonical URL (INV-5).

        Two-pass normalization:
        1. If ``system`` is a medterm4ds source mnemonic
           (``SNOMEDCT_US``, ``RXNORM``, ``LNC``, ...), expand it to its
           FHIR canonical URL. medterm4ds exposes ``code.source`` as a
           UMLS mnemonic, not a URL, so without this pass CodeRef.system
           would silently fail to join against valueset_codes rows that
           use ``http://snomed.info/sct``.
        2. Flow the result through ``SystemResolver.normalize`` so OID
           and SNOMED module URL variants also reduce to canonical form.
        Unknown mnemonics pass through unchanged with a DEBUG log line.
        """
        if system is None:
            return None
        s = str(system)
        mapped = _SOURCE_MNEMONIC_TO_URL.get(s)
        if mapped is None:
            # Heuristic: medterm4ds source mnemonics are typically ALL-CAPS
            # with no scheme. If it looks like a mnemonic (ALL-CAPS, no
            # colon/slash) but isn't in the map, log for visibility.
            if s.isupper() and "/" not in s and ":" not in s and len(s) > 2:
                _logger.debug(
                    "Unknown medterm4ds source mnemonic %r — passing through "
                    "unchanged; add to _SOURCE_MNEMONIC_TO_URL if a FHIR "
                    "canonical URL exists.",
                    s,
                )
            mapped = s
        return SystemResolver.normalize(mapped)

    @classmethod
    def _to_coderef(cls, system: Any, code: Any, display: Any) -> Optional[CodeRef]:
        # The same tolerance as the HTTP adapter: a non-string system, a
        # non-string or blank code is a malformed item and is skipped, never
        # coerced into a CodeRef that would join nothing.
        if not isinstance(system, str) or not isinstance(code, str) or not code.strip():
            return None
        normalized_system = cls._normalize_system(system)
        if normalized_system is None:
            return None
        return CodeRef(
            system=normalized_system,
            code=code,
            display=display if isinstance(display, str) and display else None,
        )

    @classmethod
    def _to_coderefs(cls, items: Any) -> list[CodeRef]:
        """Convert every ``(system, code, display)`` of a result, dropping malformed ones.

        A dropped item can join no valueset_codes row, so membership would read
        "no match" for it. Nothing disappears quietly: the drop is counted and
        logged at WARNING with the types that caused it (the HTTP adapter's
        report of the same condition).
        """
        refs: list[CodeRef] = []
        seen = dropped = 0
        dropped_types: set[str] = set()
        for system, code, display in items:
            seen += 1
            ref = cls._to_coderef(system, code, display)
            if ref is None:
                dropped += 1
                dropped_types.add(f"system={type(system).__name__}, code={type(code).__name__}")
            else:
                refs.append(ref)
        if dropped:
            _logger.warning(
                "terminology result: dropped %d of %d items with a non-string system, "
                "a non-string or blank code or an unmappable system (%s)",
                dropped,
                seen,
                ", ".join(sorted(dropped_types)),
            )
        return refs

    # ------------------------------------------------------------------
    # Protocol surface
    # ------------------------------------------------------------------

    def expand(self, valueset_url: str) -> list[CodeRef]:
        """Expand a ValueSet canonical URL via medterm4ds.

        Implements the same three modes as the HTTP adapter (plain
        canonical, ``fhir_vs`` shorthand, filter) by delegating to
        medterm4ds's FHIR $expand logic.

        Preferred path (MT-004):
        ``medterm4ds.apps.fhir_api.expand_url_pattern(engine, url,
        count=1000, include_retired=True)`` — the Terminology facade's
        ``expand_url()`` has no ``include_retired`` opt-in and medterm4ds
        0.0.2 defaults to active-only, which would silently drop codes
        retired since they were recorded in historical patient data.
        Expansion feeds membership resolution (CQL ``in ValueSet``,
        terminology_closure), so retired codes are included per the
        settled retired-code policy. Fallback: facade
        ``Terminology.expand_url(url)`` (flat CodeRefs; no
        include_retired — acceptable degradation) when the
        ``expand_url_pattern`` helper is unavailable.

        Short-circuits to ``[]`` when the circuit breaker is open.
        """
        from .endpoint import require_str_arg

        require_str_arg(valueset_url, "valueset_url")  # QA-D8H-002
        # FHIR4-25: serialized with every other engine call on this
        # endpoint — the engine owns ONE DuckDB connection (module
        # docstring, medterm4ds threading guide).
        with self._engine_lock:
            return self._expand_locked(valueset_url)

    def _expand_locked(self, valueset_url: str) -> list[CodeRef]:
        now = time.monotonic()
        if self._is_breaker_open(now):
            _logger.warning(
                "terminology circuit breaker open; skipping expand() call "
                "(failures=%d, cooldown_remaining=%.1fs)",
                self._consecutive_failures,
                max(0.0, self._tripped_until - now),
            )
            return []

        # Preferred: apps.fhir_api.expand_url_pattern with retired codes
        # included (membership/expansion path — settled policy).
        try:
            from medterm4ds.apps.fhir_api import (  # type: ignore
                expand_url_pattern,
            )
        except ImportError:
            expand_url_pattern = None  # fall back to the facade below

        if expand_url_pattern is not None:
            try:
                expanded = expand_url_pattern(
                    self._engine, valueset_url, count=1000, include_retired=True
                )
                # QA-D12-003 (v0.0.29): a wrong-shaped body (None, a list, a
                # bare string, or a ValueSet without 'expansion') is a BACKEND
                # failure, not an empty expansion. It used to be swallowed into
                # [] with no log, no counter and a closed breaker — the
                # AMUX-115 silently-empty-membership mode.
                shape = expansion_shape_error(expanded)
                if shape is not None:
                    _logger.warning(
                        "in_process expand for %s returned an unusable body: %s",
                        valueset_url,
                        shape,
                    )
                    self._on_call_failure(f"expand body shape: {shape}")
                    return []
                contains = expanded.get("expansion", {}).get("contains") or []
            except ValueError as e:
                # QA-D12S-001 (v0.0.26 Domain 12 SKEPTIC): medterm4ds's
                # expand_url_pattern raises ValueError precisely for
                # capability refusals (unsupported URL form / unrecognized
                # system / unsupported fhir_vs value) — the sidecar maps
                # these to HTTP 400, and the HTTP adapter escalates those
                # to TerminologyCapabilityError. Escalate here too so the
                # in-process surface cannot silently degrade a canonical-
                # URL expansion to empty membership (AMUX-115 ruling: a
                # backend that cannot serve the request AT ALL must fail
                # loudly). Capability refusals are not faults: they do NOT
                # count toward the circuit breaker.
                raise _build_expand_capability_error(valueset_url, e) from e
            except Exception as e:  # pragma: no cover - medterm4ds drift guard
                _logger.warning(
                    "in_process expand failed for %s: %s", valueset_url, e
                )
                self._on_call_failure(e)
                return []
            try:
                from ..valueset_codes import iter_expansion_codes

                # QA-D12-004 (v0.0.30): walk nested expansion.contains.contains
                # via iter_expansion_codes and drop blank/non-string codes and
                # non-string systems — parity with HTTPTerminologyEndpoint.
                # FHIR-payload ``system`` values are canonical URLs;
                # _normalize_system passes them through unchanged.
                refs = self._to_coderefs(iter_expansion_codes(contains))
            except Exception as e:  # pragma: no cover - medterm4ds drift guard
                _logger.warning(
                    "in_process expand conversion failed for %s: %s",
                    valueset_url, e,
                )
                self._on_call_failure(e)
                return []
            self._on_call_success()
            return refs

        # Fallback: Terminology facade (no include_retired — acceptable
        # degradation on medterm builds without expand_url_pattern).
        if self._terminology is not None and hasattr(
            self._terminology, "expand_url"
        ):
            try:
                mt_refs = self._terminology.expand_url(valueset_url)
            except ValueError as e:
                # QA-D12S-001: facade fallback — same capability-refusal
                # class as the helper path.
                raise _build_expand_capability_error(valueset_url, e) from e
            except Exception as e:  # pragma: no cover - medterm4ds drift guard
                _logger.warning(
                    "in_process expand_url failed for %s: %s", valueset_url, e
                )
                self._on_call_failure(e)
                return []
            if mt_refs is not None and not isinstance(mt_refs, (list, tuple)):
                # QA-D12-003: the facade answers a flat list of CodeRefs. Any
                # other container is drift, and iterating it yields items that
                # silently convert to nothing.
                _logger.warning(
                    "in_process expand_url returned a %s (expected a list); "
                    "degrading to [].",
                    type(mt_refs).__name__,
                )
                self._on_call_failure(
                    f"expand_url result shape ({type(mt_refs).__name__}); degraded to []"
                )
                return []
            # medterm4ds CodeRef has (source, code). ``source`` is a
            # UMLS mnemonic (SNOMEDCT_US); _to_coderef runs it
            # through _normalize_system to expand to the FHIR
            # canonical URL (http://snomed.info/sct).
            refs = self._to_coderefs(
                (
                    (getattr(r, "source", None), getattr(r, "code", None), getattr(r, "display", None))
                    for r in mt_refs or []
                )
            )
            self._on_call_success()
            return refs

        _logger.warning(
            "medterm4ds expand helpers unavailable; "
            "in_process.expand returns [] for %s",
            valueset_url,
        )
        self._on_call_failure(
            "medterm4ds expand helpers unavailable (in_process.expand "
            "degraded to [])"
        )
        return []

    def expand_intensional(self, value_set: dict) -> list[CodeRef]:
        """Expand an intensional ValueSet in-process (MT-005).

        Preferred path: ``medterm4ds.apps.fhir_api.
        expand_intensional_value_set(engine, value_set, 1000,
        include_retired=True)`` — note ``count`` is POSITIONAL and the
        result is NOT truncated (depth-cap only). Returns
        ``{"system","code","display"}`` dicts converted via
        ``_to_coderef``. Retired codes included per the settled policy
        (expansion feeds membership). Fallback: facade
        ``Terminology.expand_intensional(value_set, count=1000)``
        (CodeRefs, no include_retired — acceptable degradation).

        Short-circuits to ``[]`` when the circuit breaker is open.
        """
        from .endpoint import require_dict_arg

        require_dict_arg(value_set, "value_set")  # QA-D8E-001
        # FHIR4-25: serialized with every other engine call (one DuckDB
        # connection — module docstring).
        with self._engine_lock:
            return self._expand_intensional_locked(value_set)

    def _expand_intensional_locked(self, value_set: dict) -> list[CodeRef]:
        self.last_expansion_truncated = None
        now = time.monotonic()
        if self._is_breaker_open(now):
            _logger.warning(
                "terminology circuit breaker open; skipping expand_intensional() call "
                "(failures=%d, cooldown_remaining=%.1fs)",
                self._consecutive_failures,
                max(0.0, self._tripped_until - now),
            )
            return []

        # Preferred: apps.fhir_api helper with retired codes included.
        try:
            from medterm4ds.apps.fhir_api import (  # type: ignore
                expand_intensional_value_set,
            )
        except ImportError:
            expand_intensional_value_set = None  # fall back to the facade

        if expand_intensional_value_set is not None:
            try:
                result = expand_intensional_value_set(
                    self._engine, value_set, _EXPANSION_COUNT, include_retired=True
                )
                # medterm4ds 0.0.10 returns the code list directly. Later
                # builds return ``(codes, depth_cap_hit)``. Accept BOTH: a
                # strict 2-tuple unpack raised "not enough values to unpack"
                # against 0.0.10 for every intensional ValueSet, and the
                # exception was swallowed by the degrade path below — so
                # expand_intensional() silently returned [] for every call.
                # QA-D12E-002: a tuple of ANY OTHER arity is a hostile/
                # drifted shape — degrade + breaker, never a raw crash.
                if isinstance(result, tuple):
                    if len(result) != 2:
                        _logger.warning(
                            "in_process expand_intensional got a %d-tuple "
                            "result from medterm4ds (expected list or "
                            "(codes, depth_cap_hit)); degrading to [].",
                            len(result),
                        )
                        self._on_call_failure(
                            f"unexpected intensional result shape "
                            f"({len(result)}-tuple); degraded to []"
                        )
                        return []
                    expanded, _depth_cap_hit = result
                else:
                    expanded, _depth_cap_hit = result, False
                # medterm4ds returns the list untruncated (the count + the BFS
                # probe rows); the FHIR handler slices it and marks the answer
                # valueset-toocostly. Do the same here, so both transports
                # return the same codes and both say when the answer is partial.
                if _depth_cap_hit:
                    self._note_truncated(
                        value_set.get("url", "<intensional>"),
                        "too costly: depth-limited by FHIR_VS_MAX_DEPTH",
                    )
                if isinstance(expanded, (list, tuple)) and len(expanded) > _EXPANSION_COUNT:
                    self._note_truncated(
                        value_set.get("url", "<intensional>"),
                        f"count-limited: {_EXPANSION_COUNT} of {len(expanded)} codes returned",
                    )
                    expanded = list(expanded[:_EXPANSION_COUNT])
                # QA-D12-003 (v0.0.29): a code list is a list (or None for a
                # legitimately empty answer). A dict/str/number here is drift —
                # iterating a string yields characters that are all skipped, so
                # the bug surfaced as a silent [].
                if expanded is not None and not isinstance(expanded, (list, tuple)):
                    _logger.warning(
                        "in_process expand_intensional got a %s as the code "
                        "list (expected list); degrading to [].",
                        type(expanded).__name__,
                    )
                    self._on_call_failure(
                        f"unexpected intensional result shape "
                        f"({type(expanded).__name__}); degraded to []"
                    )
                    return []
            except ValueError as e:
                # QA-D12S-001: QC-252 (unresolvable compose system) and
                # QC-246 (null concept code) ValueErrors are request-form
                # refusals — the sidecar maps them to HTTP 400. Escalate
                # per the AMUX-115 ruling; do not degrade to [].
                raise TerminologyCapabilityError(
                    f"in-process medterm4ds refused intensional ValueSet "
                    f"expansion for {value_set.get('url', '<intensional>')!r}: "
                    f"{e}. The ValueSet definition itself cannot be served "
                    "by this backend. Remediation: fix the compose "
                    "system/code definitions, or point the endpoint at a "
                    "full terminology server."
                ) from e
            except Exception as e:  # pragma: no cover - medterm4ds drift guard
                _logger.warning(
                    "in_process expand_intensional failed for %s: %s",
                    value_set.get("url", "<intensional>"),
                    e,
                )
                self._on_call_failure(e)
                return []
            try:
                # QA-D12E-002: hostile result shapes (non-dict items)
                # are skipped — never a raw AttributeError past the
                # adapter boundary.
                refs = self._to_coderefs(
                    (item.get("system"), item.get("code"), item.get("display"))
                    for item in expanded or []
                    if isinstance(item, dict)
                )
            except Exception as e:  # pragma: no cover - medterm4ds drift guard
                _logger.warning(
                    "in_process expand_intensional conversion failed for %s: %s",
                    value_set.get("url", "<intensional>"),
                    e,
                )
                self._on_call_failure(e)
                return []
            self._on_call_success()
            return refs

        # Fallback: Terminology facade (no include_retired — acceptable
        # degradation on medterm builds without the helper).
        if self._terminology is not None and hasattr(
            self._terminology, "expand_intensional"
        ):
            try:
                mt_refs = self._terminology.expand_intensional(
                    value_set, count=1000
                )
            except ValueError as e:
                # QA-D12S-001: facade fallback — capability refusal class.
                raise TerminologyCapabilityError(
                    f"in-process medterm4ds refused intensional ValueSet "
                    f"expansion for {value_set.get('url', '<intensional>')!r}: "
                    f"{e}. Remediation: fix the compose system/code "
                    "definitions, or point the endpoint at a full "
                    "terminology server."
                ) from e
            except Exception as e:  # pragma: no cover - medterm4ds drift guard
                _logger.warning(
                    "in_process expand_intensional failed for %s: %s",
                    value_set.get("url", "<intensional>"),
                    e,
                )
                self._on_call_failure(e)
                return []
            if mt_refs is not None and not isinstance(mt_refs, (list, tuple)):
                _logger.warning(
                    "in_process expand_intensional returned a %s (expected a "
                    "list); degrading to [].",
                    type(mt_refs).__name__,
                )
                self._on_call_failure(
                    f"expand_intensional result shape ({type(mt_refs).__name__}); "
                    "degraded to []"
                )
                return []
            refs = self._to_coderefs(
                (
                    (getattr(r, "source", None), getattr(r, "code", None), getattr(r, "display", None))
                    for r in mt_refs or []
                )
            )
            self._on_call_success()
            return refs

        _logger.warning(
            "expand_intensional is not supported by the installed "
            "medterm4ds; use HTTP mode (FHIR4DS_TERMINOLOGY_MODE=http) "
            "for intensional ValueSet expansion. Returning []."
        )
        # QA-D12-004 (v0.0.29): the counter, not the breaker. A missing
        # optional helper is not a fault of the backend — tripping the breaker
        # would start fast-failing healthy calls — but the leg DID degrade, the
        # report has to be able to say so (FHIR4-54 doctrine: a cumulative
        # counter alongside the breaker). Its sibling ``expand()`` already fed
        # the counter here; this branch fed nothing.
        self._on_call_failure(
            "medterm4ds expand_intensional helpers unavailable "
            "(in_process.expand_intensional degraded to [])",
            count_breaker=False,
        )
        return []

    #: Modes accepted by medterm4ds 0.0.9 ``SearchService.search``.
    #: Mirrors the HTTP ``$search`` ``searchMode`` surface (MT-002).
    _SEARCH_MODES = frozenset({"lexical", "semantic", "hybrid", "canonical"})

    def _service_artifact_available(self, service: Any, kind: str) -> bool:
        """Mirror the sidecar's availability gate for one artifact family.

        Prefers ``ensure_lexical()``/``ensure_semantic()`` (0.0.8+):
        read-PROVISIONING probes that attempt first-use loading when the
        dirs are unpinned (a fresh install serves its first $search
        instead of erroring). Pinned dirs keep the plain unavailable
        contract. Falls back to the read-only ``*_available`` properties
        (no download) on older/patched builds where the ensure* methods
        are missing; both probes never raise.
        """
        try:
            ensure = getattr(service, f"ensure_{kind}", None)
            if callable(ensure):
                return bool(ensure())
        except Exception:  # pragma: no cover - provisioning best-effort
            pass
        try:
            return bool(getattr(service, f"{kind}_available"))
        except Exception:  # pragma: no cover - availability probe best-effort
            return False

    def _availability_error(self, mode: str, service: Any) -> RuntimeError:
        """Actionable error for a mode whose artifacts are not local."""
        lexical_ok = semantic_ok = False
        try:
            lexical_ok = bool(service.lexical_available)
            semantic_ok = bool(service.semantic_available)
        except Exception:  # pragma: no cover - availability probe best-effort
            pass
        missing = (
            "SapBERT model + FAISS/lexical indexes"
            if not (lexical_ok or semantic_ok)
            else ("SapBERT model" if not semantic_ok else "BM25 lexical indexes")
        )
        return RuntimeError(
            f"medterm4ds search artifacts unavailable for mode={mode!r} "
            f"(lexical_available={lexical_ok}, semantic_available={semantic_ok}; "
            f"missing: {missing}). Semantic/hybrid search require the SapBERT "
            "model; lexical search requires the BM25 indexes. Remediation: "
            "provision artifacts via 'medterm4ds data cache-refresh "
            "--terminology', point MEDTERM4DS_CACHE_DIR at an operator-managed "
            "cache holding the release, or use mode='lexical' when only BM25 "
            "indexes are present."
        )

    def search_text(
        self,
        query: str,
        category: str,
        *,
        mode: str = "hybrid",
    ) -> list[SearchResult]:
        """Search terminology via medterm4ds's unified search service.

        Routes through ``medterm4ds.services.search.get_search_service().
        search(query, mode=..., sources=..., count=25, engine=...)`` —
        the SAME entry point the HTTP sidecar uses — so in-process search
        gets medterm4ds 0.0.9's RRF hybrid fusion and agreement-aware
        ``match_grade`` (certain/exact/probable/possible/broader). The
        legacy ``services.discovery.search_names`` LIKE path is used only
        as a fallback for medterm4ds builds without ``services.search``.

        Mode semantics (mirroring the HTTP adapter, MT-002):
            ``lexical`` — BM25 only; works with NO SapBERT model.
            ``semantic`` / ``hybrid`` — require the SapBERT model. When
            the artifacts are not available locally this raises an
            actionable ``RuntimeError`` (mirroring medterm4ds's own
            FHIR-side 503 availability gate) instead of silently
            returning ``[]``.
            ``canonical`` — canonical value-set search; anchor code/system
            is mapped like any other result.

        Unknown modes raise ``ValueError``.

        Short-circuits to ``[]`` when the circuit breaker is open.
        """
        from .endpoint import require_str_arg

        require_str_arg(query, "query")  # QA-D8H-002
        require_str_arg(category, "category")
        # FHIR4-25: serialized with every other engine call on this
        # endpoint. The search index ALSO carries medterm4ds' own
        # ``_infer_lock`` for native inference; this outer lock additionally
        # covers the engine's DuckDB connection (one thread per connection).
        with self._engine_lock:
            return self._search_text_locked(query, category, mode=mode)

    def _search_text_locked(
        self,
        query: str,
        category: str,
        *,
        mode: str = "hybrid",
    ) -> list[SearchResult]:
        now = time.monotonic()
        if self._is_breaker_open(now):
            _logger.warning(
                "terminology circuit breaker open; skipping search_text() call "
                "(failures=%d, cooldown_remaining=%.1fs)",
                self._consecutive_failures,
                max(0.0, self._tripped_until - now),
            )
            return []

        if mode not in self._SEARCH_MODES:
            raise ValueError(
                f"Unknown search mode: {mode!r}. Use one of "
                f"{sorted(self._SEARCH_MODES)}."
            )

        try:
            # Imported lazily so module load stays cheap and isolated.
            # Re-imported on every call so tests that monkeypatch
            # medterm4ds.services.search take effect.
            from medterm4ds.services.search import (  # type: ignore
                get_search_service,
            )
        except ImportError:
            get_search_service = None  # fall back to the legacy LIKE path

        # Category maps to medterm4ds source filter (e.g. "condition" ->
        # SNOMEDCT_US); None means all sources (the medterm semantic).
        sources = _category_to_sources(category)
        source_list = list(sources) if sources else None

        if get_search_service is not None:
            service = get_search_service()
            # Actionable degradation (QA-001): a mode whose artifacts are
            # missing must NOT silently return []. medterm4ds's own FHIR
            # $search availability gate (apps/fhir_api.py $search) calls
            # ensure_lexical()/ensure_semantic() FIRST — first-use
            # provisioning (downloading the terminology release when the
            # dirs are unpinned) — and 503s when still unavailable. We
            # mirror that gate with a RuntimeError naming the remediation.
            needs_semantic = mode in ("semantic", "hybrid")
            needs_lexical = mode in ("lexical", "hybrid")
            try:
                if needs_lexical and not self._service_artifact_available(
                    service, "lexical"
                ):
                    raise self._availability_error(mode, service)
                if needs_semantic and not self._service_artifact_available(
                    service, "semantic"
                ):
                    raise self._availability_error(mode, service)
            except RuntimeError:
                raise
            try:
                raw_results = service.search(
                    query,
                    mode=mode,
                    sources=source_list,
                    count=25,
                    # engine= canonicalizes displays to the preferred term
                    # (medterm4ds QC-400) exactly like the HTTP sidecar.
                    engine=self._engine,
                )
            except ValueError as e:
                # medterm4ds refuses blank, over-long and lone-surrogate text
                # with a ValueError its FHIR handler maps to 400/422. A refused
                # request is deterministic: raise (as the HTTP adapter does),
                # never [] (which reads as "no match") and never a breaker count.
                raise TerminologyCapabilityError(
                    f"in-process medterm4ds refused terminology search for "
                    f"{query!r} (mode={mode!r}): {e}"
                ) from e
            except ImportError as e:
                # QA-D12S-002 (v0.0.26 Domain 12 SKEPTIC): the availability
                # gate above is FILE-based — cached SapBERT artifacts pass
                # ``ensure_semantic()`` even when the ML runtime (torch /
                # transformers) is not importable in this environment. An
                # unimportable dependency is a PERMANENT condition, not a
                # transient fault: raise the actionable error (same class
                # as the QA-001 artifact gate) instead of silently
                # returning [] and poisoning the breaker for the modes
                # that DO work (lexical).
                raise RuntimeError(
                    f"medterm4ds search stack not importable for "
                    f"mode={mode!r}: {e}. The model artifacts are cached "
                    "but the ML runtime they require is not installed. "
                    "Remediation: install the extraction stack "
                    "(pip install 'fhir4ds-v2[ner]'), or use "
                    "mode='lexical' when only the BM25 indexes are needed."
                ) from e
            except Exception as e:  # pragma: no cover - medterm4ds drift guard
                _logger.warning(
                    "in_process search_text failed for %r (mode=%s): %s",
                    query,
                    mode,
                    e,
                )
                self._on_call_failure(e)
                return []
        else:
            # Legacy fallback: medterm4ds without services.search (pre-0.0.9
            # drift). Keeps the old LIKE-path behavior including its
            # degraded metadata (no score/grade available there).
            from medterm4ds.services.discovery import (  # type: ignore
                search_names,
            )
            try:
                raw_results = search_names(
                    query,
                    engine=self._engine,
                    sources=sources,
                    limit=25,
                )
            except Exception as e:  # pragma: no cover - medterm4ds drift guard
                _logger.warning(
                    "in_process search_text failed for %r: %s", query, e
                )
                self._on_call_failure(e)
                return []

        results: list[SearchResult] = []
        try:
            for r in raw_results:
                if get_search_service is not None:
                    # SearchService SearchResult exposes code / source
                    # (mnemonic or URL) / display / score / match_grade.
                    # CanonicalSearchResult (mode='canonical') carries
                    # canonical_id / anchor_system / anchor_code /
                    # patient_friendly_name instead — map the ANCHOR row
                    # exactly like the HTTP sidecar's $search canonical
                    # branch (apps/fhir_api.py: anchor code/system/display
                    # with score + match_grade), so in-process and HTTP
                    # return the same codes for canonical mode.
                    # index_version is not part of the 0.0.9 contract
                    # (None -> AutoCoder pins "unknown").
                    if getattr(r, "canonical_id", None) is not None:
                        system = getattr(r, "anchor_system", None)
                        code = getattr(r, "anchor_code", None)
                        display = getattr(r, "patient_friendly_name", None)
                    else:
                        system = getattr(r, "source", None)
                        code = getattr(r, "code", None)
                        display = getattr(r, "display", None)
                    score = getattr(r, "score", None)
                    match_grade = getattr(r, "match_grade", None)
                else:
                    code_obj = getattr(r, "code", None)
                    system = (
                        getattr(code_obj, "source", None)
                        if code_obj is not None
                        else None
                    )
                    code = getattr(code_obj, "code", None)
                    display = getattr(r, "name", None)
                    score = getattr(r, "score", 0.0)
                    match_grade = getattr(r, "match_grade", "ambiguous")
                found = self._to_coderefs([(system, code, display)])
                if not found:
                    continue
                ref = found[0]
                # QA-D12E-002: hostile score values (non-float strings)
                # coerce to 0.0 — parity with the HTTP adapter's
                # _extract_score — instead of raising ValueError past
                # the adapter boundary.
                try:
                    safe_score = float(score) if score is not None else 0.0
                except (TypeError, ValueError):
                    safe_score = 0.0
                results.append(
                    SearchResult(
                        system=ref.system,
                        code=ref.code,
                        display=ref.display,
                        score=safe_score,
                        match_grade=str(match_grade) if match_grade else "ambiguous",
                        search_mode=mode,
                        index_version=getattr(r, "index_version", None),
                    )
                )
        except Exception as e:  # pragma: no cover - medterm4ds drift guard
            _logger.warning(
                "in_process search_text conversion failed for %r (mode=%s): %s",
                query,
                mode,
                e,
            )
            self._on_call_failure(e)
            return []
        self._on_call_success()
        return results

    def search_batch(
        self,
        queries: list[tuple[str, str]],
        *,
        mode: str = "hybrid",
    ) -> list[list[SearchResult]]:
        """Sequential per-query loop over ``search_text``.

        Note: the breaker is checked per-query inside ``search_text``.
        """
        from .endpoint import require_query_pairs

        require_query_pairs(queries)  # QA-D8H-002
        return [self.search_text(q, cat, mode=mode) for q, cat in queries]

    # ------------------------------------------------------------------
    # Health probe
    # ------------------------------------------------------------------

    def is_healthy(self) -> bool:
        """Probe the underlying medterm4ds engine without going through HTTP.

        Returns ``True`` when the adapter has a usable engine, ``False``
        otherwise. Never raises — failures are caught and logged at
        ``WARNING``.

        For the in_process adapter the simplest stable probe is to
        confirm the engine is present and exposes the
        ``search_codes``/``search_names`` service entry points the
        protocol methods rely on. Catching "data not loaded" without
        false positives across medterm4ds versions is risky; instead
        we probe the surface we actually use.
        """
        try:
            engine = getattr(self, "_engine", None)
            if engine is None:
                _logger.warning(
                    "in_process terminology probe: engine not constructed"
                )
                return False
            # The protocol methods call search_names / expand_* against
            # this engine. If the engine advertises neither of the
            # common discovery surfaces, downstream calls will fail.
            if not (
                hasattr(engine, "search_codes")
                or hasattr(engine, "search_names")
                or hasattr(engine, "lookup_code")
            ):
                _logger.warning(
                    "in_process terminology probe: engine missing discovery surface"
                )
                return False
            return True
        except Exception as e:  # broad: probe must never raise
            _logger.warning(
                "in_process terminology probe failed: %s: %s",
                type(e).__name__,
                e,
            )
            return False


# ----------------------------------------------------------------------
# Category mapping
# ----------------------------------------------------------------------

# The category->source mapping now lives in its canonical home at
# :mod:`fhir4ds.cql.terminology.system_mappings` (shared with the HTTP
# adapter's $search ``system`` parameter, MT-002). Backward-compat
# aliases below keep existing internal references working.

_category_to_sources = category_to_source_mnemonics
_CATEGORY_TO_SOURCES: dict[str, tuple[str, ...]] = CATEGORY_TO_SOURCES
