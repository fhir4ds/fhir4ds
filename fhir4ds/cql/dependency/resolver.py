"""Dependency resolver for CQL libraries and FHIR resources."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Dict, Any, Set, TYPE_CHECKING
import json
import base64
import logging
import re

_logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    # Structural Protocol — only needed for type annotations. The module is
    # imported at runtime below for the pure helpers `is_fhir_vs_url` (it pulls
    # in neither HTTP client nor medterm4ds; the adapter modules are separate).
    from ..terminology.endpoint import TerminologyEndpoint

from .types import (
    DependencyType,
    ResolvedLibrary,
    ResolvedValueSet,
    ResolvedCodeSystem,
    ResolvedMeasure,
    ResolutionContext,
)
from .errors import ResolutionError
from .cache import DependencyCache
from ..terminology.endpoint import is_fhir_vs_url
from ..terminology.errors import TerminologyCapabilityError


def _is_intensional_valueset(data: dict[str, Any]) -> bool:
    """Classify an unexpanded ValueSet's compose rules.

    Returns True when some rule cannot be evaluated without a terminology
    endpoint, so the local code list is not an authoritative answer: it is
    empty, or a strict subset (enumerated concepts beside an ``include``
    filter, or an exclusion the local enumerator cannot evaluate).

    ``compose.exclude`` filters count only when they are NOT the exact-match
    form the local enumerator can evaluate (shared predicate).

    Per FHIR R4, a present ``expansion`` object is authoritative (even when
    empty), so ValueSets that already carry ``expansion`` are never intensional.
    """
    from ..valueset_codes import is_locally_enumerable_exclude_filter

    if isinstance(data.get("expansion"), dict):
        return False
    compose = data.get("compose")
    if not isinstance(compose, dict):
        return False
    needs_server = False
    for clause_key in ("include", "exclude"):
        entries = compose.get(clause_key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if entry.get("valueSet"):
                needs_server = True
                continue
            filters = entry.get("filter")
            if not isinstance(filters, list):
                # A malformed filter list is the enumerator's TypeError to
                # report (recorded in valueset_index_errors), not a crash here.
                filters = []
            if filters:
                if clause_key == "include":
                    needs_server = True
                elif any(
                    not isinstance(flt, dict)
                    or not is_locally_enumerable_exclude_filter(flt)
                    for flt in filters
                ):
                    needs_server = True
            # System-only include (no explicit concept enumeration) requires a server.
            if clause_key == "include" and entry.get("system") and not entry.get("concept"):
                needs_server = True
    return needs_server


class DependencyResolver:
    """
    Unified resolver for CQL/FHIR dependencies.

    Resolves from file system:
    - .cql files (CQL libraries)
    - .json files (FHIR resources: Library, ValueSet, CodeSystem, Measure, Bundle)

    Example:
        resolver = DependencyResolver(paths=[
            Path("./cql-libraries"),
            Path("./fhir-resources"),
        ])

        # Resolve a library by name
        lib = resolver.resolve_library("FHIRHelpers")

        # Resolve a valueset by URL
        vs = resolver.resolve_valueset("http://hl7.org/fhir/ValueSet/diabetes")

        # Build context for translation
        context = resolver.build_context("http://example.org/Library/MyMeasure")
    """

    def __init__(
        self,
        paths: List[Path],
        cache_parsed: bool = True,
        terminology_endpoint: "Optional[TerminologyEndpoint]" = None,
    ):
        self.paths = [Path(p) for p in paths]
        self.cache_parsed = cache_parsed
        # Optional terminology endpoint used as a fallback when
        # ``resolve_valueset`` cannot find a local match. ``None``
        # preserves existing behavior exactly (INV-2).
        self._terminology_endpoint = terminology_endpoint

        # Indexes
        self._libraries: Dict[str, ResolvedLibrary] = {}
        self._valuesets: Dict[str, ResolvedValueSet] = {}
        # Raw local ValueSet bodies that could not be enumerated locally
        # (intensional compose filters/excludes) so resolve_valueset() can
        # fall back to endpoint.expand_intensional(body) when a backend
        # refuses canonical url= expansion (AMUX-115). Presence means the local
        # enumeration is empty or a strict SUBSET of the true membership.
        self._intensional_valuesets: dict[str, tuple[Path, dict[str, Any]]] = {}
        # Local files that carry neither ``expansion`` nor ``compose``: a bare
        # metadata stub whose (empty) code list is not an answer, so an
        # endpoint is still consulted for them (AMUX-115).
        self._unexpanded_stub_urls: set[str] = set()
        self._codesystems: Dict[str, ResolvedCodeSystem] = {}
        # ValueSet URLs that failed to index (malformed/unenumerable files).
        # Populated instead of aborting the corpus; surface it in diagnostics.
        self.valueset_index_errors: Dict[str, str] = {}
        self._measures: Dict[str, ResolvedMeasure] = {}

        # Cache
        self._cache = DependencyCache() if cache_parsed else None

        # Scan on init
        self._scan_all_paths()

    def _scan_all_paths(self) -> None:
        """Scan all configured paths and index resources."""
        for base_path in self.paths:
            if not base_path.exists():
                continue
            self._scan_path(base_path)

    def _scan_path(self, base_path: Path) -> None:
        """Scan a single path recursively."""
        for file_path in base_path.glob("**/*"):
            if file_path.is_file():
                self._index_file(file_path)

    def _index_file(self, file_path: Path) -> None:
        """Index a single file by type."""
        suffix = file_path.suffix.lower()

        if suffix == ".cql":
            self._index_cql_file(file_path)
        elif suffix == ".json":
            self._index_json_file(file_path)

    def _index_cql_file(self, file_path: Path) -> None:
        """Index a raw CQL file."""
        try:
            content = file_path.read_text()
            # Extract library name from CQL
            name = self._extract_library_name(content)
            if name:
                # Extract dependencies (using include/using statements)
                dependencies = self._extract_cql_dependencies(content)
                self._libraries[name] = ResolvedLibrary(
                    name=name,
                    source_path=file_path,
                    cql_text=content,
                    dependencies=dependencies,
                )
        except (UnicodeDecodeError, IOError, OSError) as e:
            _logger.warning("Failed to index CQL file %s: %s", file_path, e)

    def _index_json_file(self, file_path: Path) -> None:
        """Index a FHIR resource JSON file."""
        try:
            data = json.loads(file_path.read_text())
            resource_type = data.get("resourceType")

            if resource_type == "Library":
                self._index_fhir_library(file_path, data)
            elif resource_type == "ValueSet":
                self._index_valueset(file_path, data)
            elif resource_type == "CodeSystem":
                self._index_codesystem(file_path, data)
            elif resource_type == "Measure":
                self._index_measure(file_path, data)
            elif resource_type == "Bundle":
                self._index_bundle(file_path, data)
        except (json.JSONDecodeError, UnicodeDecodeError, IOError, OSError) as e:
            _logger.warning("Failed to index JSON file %s: %s", file_path, e)

    def _index_fhir_library(self, file_path: Path, data: Dict) -> None:
        """Index a FHIR Library resource."""
        url = data.get("url")
        name = data.get("name")

        # Extract CQL from content.attachment.data
        cql_text = self._extract_cql_from_library(data)

        lib = ResolvedLibrary(
            name=name or "",
            version=data.get("version"),
            url=url,
            source_path=file_path,
            cql_text=cql_text,
            dependencies=self._extract_dependencies(data),
        )

        if url:
            self._libraries[url] = lib
        if name:
            self._libraries[name] = lib

    def _index_valueset(self, file_path: Path, data: Dict) -> None:
        """Index a FHIR ValueSet resource."""
        url = data.get("url")
        if not url:
            return

        # A later file overrides an earlier one for the same URL: no map may
        # keep a stale view of it (e.g. an intensional body surviving a later
        # authoritative expansion, which would re-expand an authoritative set).
        self._valuesets.pop(url, None)
        self._intensional_valuesets.pop(url, None)
        self._unexpanded_stub_urls.discard(url)
        self.valueset_index_errors.pop(url, None)
        needs_server = _is_intensional_valueset(data)

        # Shared FHIR R4 extraction (expansion is authoritative and recursive;
        # compose.exclude removes codes). Do not re-implement this here — the
        # duplication previously drifted from the loader's copy.
        from ..valueset_codes import ValueSetExpansionError, extract_codes_from_valueset_resource

        try:
            codes = extract_codes_from_valueset_resource(data)
        except (TypeError, ValueError) as e:
            # A malformed or unenumerable ValueSet file must not abort indexing
            # of the whole corpus (the sibling JSON/CQL indexers warn and skip),
            # but a silent skip would under-report membership, so the failure is
            # recorded where callers can see it.
            _logger.warning(
                "Failed to index ValueSet %s from %s: %s — membership checks "
                "against it will be false until it is fixed",
                url,
                file_path,
                e,
            )
            self.valueset_index_errors[url] = f"{file_path}: {e}"
            # If the failure is specifically an unenumerable intensional
            # compose rule (e.g. compose.exclude filter), keep the raw resource
            # so a configured TerminologyEndpoint can still expand it via
            # expand_intensional() at resolve time (AMUX-115).
            if isinstance(e, ValueSetExpansionError) and needs_server:
                self._intensional_valuesets[url] = (file_path, data)
            return

        self._valuesets[url] = ResolvedValueSet(
            url=url,
            version=data.get("version"),
            name=data.get("name"),
            source_path=file_path,
            codes=codes,
        )
        if needs_server:
            self._intensional_valuesets[url] = (file_path, data)
        elif (
            not codes
            and not isinstance(data.get("expansion"), dict)
            and not isinstance(data.get("compose"), dict)
        ):
            # QA-D12-006: FHIR R4 JSON treats `"expansion": null` as absent.
            self._unexpanded_stub_urls.add(url)

    def _index_codesystem(self, file_path: Path, data: Dict) -> None:
        """Index a FHIR CodeSystem resource."""
        url = data.get("url")
        if not url:
            return

        self._codesystems[url] = ResolvedCodeSystem(
            url=url,
            version=data.get("version"),
            name=data.get("name"),
            source_path=file_path,
        )

    def _index_measure(self, file_path: Path, data: Dict) -> None:
        """Index a FHIR Measure resource."""
        url = data.get("url")
        if not url:
            return

        # Extract library references
        library_urls = data.get("library", [])

        # Extract population criteria
        populations = []
        for group in data.get("group", []):
            for pop in group.get("population", []):
                populations.append({
                    "code": pop.get("code", {}).get("coding", [{}])[0].get("code"),
                    "criteria": pop.get("criteria", {}).get("expression"),
                })

        self._measures[url] = ResolvedMeasure(
            url=url,
            version=data.get("version"),
            name=data.get("name"),
            source_path=file_path,
            library_urls=library_urls,
            population_criteria=populations,
        )

    def _index_bundle(self, file_path: Path, data: Dict) -> None:
        """Index resources within a FHIR Bundle."""
        for entry in data.get("entry", []):
            resource = entry.get("resource")
            if resource:
                self._index_resource(resource, file_path)

    def _index_resource(self, resource: Dict, source_path: Path) -> None:
        """Index a single resource from a bundle."""
        resource_type = resource.get("resourceType")

        if resource_type == "Library":
            self._index_fhir_library(source_path, resource)
        elif resource_type == "ValueSet":
            self._index_valueset(source_path, resource)
        elif resource_type == "CodeSystem":
            self._index_codesystem(source_path, resource)
        elif resource_type == "Measure":
            self._index_measure(source_path, resource)

    def _extract_library_name(self, content: str) -> Optional[str]:
        """Extract library name from CQL text."""
        # Match: library <name> version '<version>'
        # or: library <name>
        match = re.search(r'^\s*library\s+([A-Za-z_][A-Za-z0-9_]*)', content, re.MULTILINE)
        if match:
            return match.group(1)
        return None

    def _extract_cql_dependencies(self, content: str) -> List[str]:
        """Extract dependencies from CQL include/using statements."""
        dependencies = []

        # Match: include <name> version '<version>'
        # or: include <name>
        for match in re.finditer(r'^\s*include\s+([A-Za-z_][A-Za-z0-9_]*)', content, re.MULTILINE):
            dependencies.append(match.group(1))

        return dependencies

    def _extract_cql_from_library(self, data: Dict) -> Optional[str]:
        """Extract CQL from FHIR Library content.attachment.data."""
        contents = data.get("content", [])
        for content in contents:
            content_type = content.get("contentType", "")
            # Check for CQL content type
            if content_type in ("text/cql", "application/cql"):
                # CQL may be in attachment.data (base64) or directly
                attachment = content.get("attachment", {})
                raw_data = attachment.get("data")
                if raw_data:
                    try:
                        return base64.b64decode(raw_data).decode("utf-8")
                    except (base64.binascii.Error, UnicodeDecodeError) as e:
                        _logger.warning("Failed to decode base64 attachment data: %s", e)
                # Also check for direct CQL in content
                if "data" in content:
                    try:
                        return base64.b64decode(content["data"]).decode("utf-8")
                    except (base64.binascii.Error, UnicodeDecodeError) as e:
                        _logger.warning("Failed to decode base64 content data: %s", e)
        return None

    def _extract_dependencies(self, data: Dict) -> List[str]:
        """Extract dependencies from FHIR Library."""
        dependencies = []

        # Check relatedArtifact for dependencies
        for artifact in data.get("relatedArtifact", []):
            if artifact.get("type") == "depends-on":
                # URL reference to another library
                url = artifact.get("url")
                if url:
                    dependencies.append(url)
                # Also check resource reference
                resource = artifact.get("resource")
                if resource:
                    dependencies.append(resource)

        # Check parameter for data requirements
        for param in data.get("parameter", []):
            # ValueSet references
            if param.get("type") == "ValueSet":
                vs_url = param.get("valueSet")
                if vs_url:
                    # This is a valueset dependency, not a library one
                    pass

        return dependencies

    def resolve_library(
        self,
        name_or_url: str,
        version: Optional[str] = None
    ) -> Optional[ResolvedLibrary]:
        """Resolve a library by name or URL."""
        # Try exact match
        if name_or_url in self._libraries:
            return self._libraries[name_or_url]

        # Try with version
        if version:
            key = f"{name_or_url}|{version}"
            if key in self._libraries:
                return self._libraries[key]

        return None

    def resolve_valueset(
        self,
        url: str,
        *,
        value_set: dict[str, Any] | None = None,
    ) -> ResolvedValueSet | None:
        """Resolve a valueset by URL (or SNOMED ``fhir_vs`` implicit URL).

        Strategy:
            1. Local index lookup (existing behavior, unchanged when
               ``terminology_endpoint is None`` — INV-2). A local ValueSet whose
               compose rules were fully enumerated, or that carries an
               authoritative ``expansion`` block, always wins without contacting
               the endpoint. One whose rules were left unenumerated (no codes, or
               a strict subset) is treated as unexpanded.
            2. On local miss — or when the local file is an unexpanded
               intensional ValueSet (unenumerated compose rules and no
               ``expansion``) and
               a :class:`TerminologyEndpoint` is configured — call
               ``endpoint.expand(url)`` (passing canonical URLs and ``fhir_vs``
               implicit URLs verbatim).
            3. If ``endpoint.expand(url)`` raises
               :class:`TerminologyCapabilityError` (e.g. medterm4ds refusing
               stored canonical ``url=`` lookup) and an intensional ValueSet
               body is available (explicit ``value_set=`` or indexed local
               intensional file), fall back to
               ``endpoint.expand_intensional(body)`` (AMUX-115).

        Failure-mode scoping (INV-8):
            TRANSIENT endpoint failures (timeouts, 5xx, connection errors) are
            caught and degraded to a WARNING log + ``None`` (or the unexpanded
            local entry) return.

            CAPABILITY mismatches (:class:`TerminologyCapabilityError`) are
            deliberately NOT degraded when no fallback body can serve the
            request — owner ruling 2026-11-12 (AMUX-115): a backend that cannot
            serve the request at all must fail loudly to the measure author.
        """
        if not isinstance(url, str):
            # QA-D08-008: validate caller type up front instead of letting
            # `except Exception` swallow the endpoint's TypeError into None.
            raise TypeError(
                f"url must be a str, got {type(url).__name__}"
            )
        if value_set is not None and not isinstance(value_set, dict):
            raise TypeError(
                f"value_set must be a dict or None, got {type(value_set).__name__}"
            )

        vs = self._valuesets.get(url)
        intensional_entry = self._intensional_valuesets.get(url)
        # The local file is NOT authoritative when a rule was left unenumerated,
        # or when it is only a metadata stub with nothing to enumerate.
        is_unexpanded_local = (
            intensional_entry is not None or url in self._unexpanded_stub_urls
        )

        # Authoritative local hit: complete codes or an explicit expansion block.
        # QA-D12-003: an explicit `value_set=` body is the caller's definition of
        # record and must not be silently shadowed by an indexed local file.
        if vs is not None and not is_unexpanded_local and value_set is None:
            return vs

        if self._terminology_endpoint is None:
            # Second code review (v0.0.30): an explicit ``value_set=`` body can
            # only be served through the endpoint (expand / expand_intensional).
            # With no endpoint there is no way to honour it, and returning the
            # indexed local file would silently shadow the caller's definition
            # of record - the exact thing the guard above exists to prevent.
            # Return None so the caller sees an unresolved ValueSet instead.
            if value_set is not None:
                _logger.warning(
                    "terminology: explicit value_set body for %s cannot be used "
                    "without a terminology endpoint; returning unresolved",
                    url,
                )
                return None
            return vs

        # On a legitimate empty expansion (no error), keep the existing AMUX-115
        # local fallback contract when no explicit body was passed.
        # On a TRANSIENT endpoint failure for an unexpanded local ValueSet
        # (QA-D12-005 / REV-007), return None rather than the partial strict-
        # subset local entry so callers never silently under-match.
        empty_fallback = None if value_set is not None else vs
        transient_fallback = None if (value_set is not None or is_unexpanded_local) else vs

        # An explicit ``value_set=`` body is the caller's definition of record;
        # otherwise use the indexed local body. Metadata (version/name/source)
        # is attributed to whichever body actually served the expansion.
        if value_set is not None:
            fallback_body: dict[str, Any] | None = value_set
            fallback_source_path: Path | None = None
        elif intensional_entry is not None:
            fallback_source_path, fallback_body = intensional_entry
        else:
            fallback_body = None
            fallback_source_path = vs.source_path if vs is not None else None
        # A local entry without a usable body (bare metadata stub) lends its
        # identity to a direct expand(url) result.
        if vs is not None and fallback_body is None:
            version, name = vs.version, vs.name
        elif fallback_body is not None:
            version = fallback_body.get("version")
            name = fallback_body.get("name")
        else:
            version = name = None

        try:
            codes = self._terminology_endpoint.expand(url)
        except TerminologyCapabilityError:
            # AMUX-115: when a backend refuses canonical url= expansion and we
            # have an intensional ValueSet body, POST it via expand_intensional.
            # Implicit fhir_vs URLs carry their own definition and do not fall
            # back to a body.
            if fallback_body is None or is_fhir_vs_url(url):
                raise
            try:
                codes = self._terminology_endpoint.expand_intensional(fallback_body)
            except TerminologyCapabilityError:
                raise
            except Exception as intensional_err:  # INV-8: transient -> degrade + WARN
                _logger.warning(
                    "terminology endpoint expand_intensional fallback failed for %s: %s",
                    url,
                    intensional_err,
                )
                return transient_fallback
        except Exception as e:  # INV-8: transient -> degrade to None + WARNING.
            _logger.warning(
                "terminology endpoint expand failed for %s: %s", url, e
            )
            return transient_fallback

        if not codes:
            return empty_fallback


        return ResolvedValueSet(
            url=url,
            version=version,
            name=name,
            source_path=fallback_source_path,
            codes=[
                {"system": c.system, "code": c.code, "display": c.display}
                for c in codes
            ],
            provenance="terminology_endpoint",
        )

    def resolve_measure(self, url: str) -> Optional[ResolvedMeasure]:
        """Resolve a measure by URL."""
        return self._measures.get(url)

    def build_context(
        self,
        library_name_or_url: str,
        recursive: bool = True
    ) -> ResolutionContext:
        """
        Build complete translation context for a library.

        Recursively resolves all dependencies (included libraries, valuesets).
        """
        context = ResolutionContext()

        # Resolve the main library
        lib = self.resolve_library(library_name_or_url)
        if not lib:
            raise ResolutionError(f"Library not found: {library_name_or_url}")

        context.libraries[lib.name] = lib

        # Recursively resolve dependencies with cycle detection
        if recursive:
            self._resolve_dependencies(lib, context, visiting=set())

        return context

    def _resolve_dependencies(
        self,
        library: ResolvedLibrary,
        context: ResolutionContext,
        visiting: Optional[Set[str]] = None
    ) -> None:
        """Recursively resolve library dependencies with cycle detection."""
        if visiting is None:
            visiting = set()

        # Track the current library in the visiting path
        # Use library name as the key for cycle detection
        current_key = library.name

        for dep_ref in library.dependencies:
            # Cycle detection - check if we're trying to visit something
            # that's already in the current resolution path
            if dep_ref in visiting:
                cycle_path = " -> ".join(sorted(visiting)) + f" -> {dep_ref}"
                raise ResolutionError(
                    f"Circular dependency detected: {cycle_path}"
                )

            # Try to resolve as library
            dep_lib = self.resolve_library(dep_ref)
            if dep_lib:
                # Check if already fully resolved (in context)
                if dep_lib.name in context.libraries:
                    continue

                # Add to context and track visiting path for cycle detection
                context.libraries[dep_lib.name] = dep_lib
                visiting.add(current_key)
                self._resolve_dependencies(dep_lib, context, visiting)
                visiting.remove(current_key)
