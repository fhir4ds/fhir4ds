"""The CQL include closure — a PURE walk over already-fetched artifacts.

FDD §4.5 / F-1. This module is the one layer with no incumbent in the
ecosystem: nothing else walks `relatedArtifact[type=depends-on]` across package
boundaries, verifies that an edge target resolves, or classifies the mixed
target kinds `relatedArtifact` actually carries.

Two properties are load-bearing and must survive any refactor:

1. **It is pure.** Inputs are ``manifests`` and ``libraries`` that the
   infrastructure layer already fetched, so every error case (dangling edge,
   ambiguity, cycle, opaque requirement) is reachable with no network and no
   disk — which is what makes ``test_closure.py`` a pure test (F-1).
2. **It reads the DECLARED graph first.** `Library.relatedArtifact[depends-on]`
   is authoritative and covers the `$data-requirements` contract; deriving the
   edge set from the CQL is a FALLBACK for a ``logic-library`` that declares
   nothing (F-9 correction, measured in E11).

Resolution is by ``(canonical url, version)`` across the whole closure — never
by package id, never by name, never "nearest version". FDD §3.2 shows why: HL7's
own `hl7.fhir.uv.cql` 2.0.0 ships ``FHIRHelpers`` at 4.0.1 while ``ELMExample``
declares ``…/Library/FHIRHelpers|2.0.0``, and that is exactly the shape in
which a name-based fallback silently *succeeds* while being wrong.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .errors import ArtifactAmbiguityError, ArtifactResolutionError
from .types import (
    ArtifactKind,
    ClosureGraph,
    EdgeKind,
    LibraryNode,
    LibrarySource,
    PackageManifest,
    PackageRef,
    TerminologyRef,
    ValueSetSource,
    parse_canonical,
    split_canonical_version,
)

__all__ = ["Edge", "walk_closure"]

_READABLE_TYPES = ("text/cql", "application/elm+json")
_MODEL_DEFINITION = "model-definition"


@dataclass(frozen=True)
class Edge:
    """One outgoing edge of a library, before resolution.

    ``url`` is a canonical for a declared edge and a library NAME for a derived
    (CQL/ELM) edge, because an include names a library while a `depends-on`
    edge names a canonical (FDD §4.5.3). ``kind`` is the FDD §4.5.2
    classification.
    """

    kind: str
    url: str
    version: str | None
    declared: bool = True
    alias: str | None = None

    @property
    def display(self) -> str:
        return f"{self.url}|{self.version}" if self.version else self.url


def _sha(text: bytes) -> str:
    return hashlib.sha256(text).hexdigest()


@dataclass(frozen=True)
class _Reading:
    """One pass over a Library's content: what it IS and what it declares.

    Parsing once matters for more than speed. A library whose ``text/cql`` does
    not parse used to be classified ``readable`` from its content TYPE while its
    edges silently vanished, so a typo'd library looked like a leaf and an edge
    targeting it looked resolved. Folding the parse into classification makes such
    a library ``opaque``, which routes it to the existing
    ``unresolved_opaque_required`` diagnostic instead of a silent success.
    """

    classification: str
    includes: tuple[tuple[str, str | None, str | None], ...] = ()
    valuesets: tuple[str, ...] = ()


def _read_source(source: LibrarySource) -> _Reading:
    """Classify a Library by CONTENT and extract its derived edges (FDD §4.5.1)."""
    for entry in source.contents():
        if entry.content_type != "text/cql":
            continue
        try:
            from ..parser import parse_cql

            library = parse_cql(entry.data.decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - unparseable CQL makes the node opaque
            return _Reading(classification=ArtifactKind.OPAQUE)
        return _Reading(
            classification=ArtifactKind.READABLE,
            includes=tuple(
                (i.path, i.version, i.alias) for i in getattr(library, "includes", []) or []
            ),
            valuesets=tuple(str(v.id) for v in getattr(library, "valuesets", []) or []),
        )
    for entry in source.contents():
        if entry.content_type != "application/elm+json":
            continue
        try:
            payload = json.loads(entry.data.decode("utf-8", errors="replace"))
        except (ValueError, UnicodeDecodeError):
            continue
        library = payload.get("library") if isinstance(payload, Mapping) else None
        if not isinstance(library, Mapping):
            continue
        includes: list[tuple[str, str | None, str | None]] = []
        for include in library.get("includes") or []:
            if not isinstance(include, Mapping):
                continue
            path = include.get("path")
            if not isinstance(path, str):
                continue
            version = include.get("version")
            alias = include.get("localIdentifier")
            includes.append(
                (path, str(version) if version else None, str(alias) if alias else None)
            )
        return _Reading(classification=ArtifactKind.READABLE, includes=tuple(includes))
    return _Reading(classification=ArtifactKind.OPAQUE)


def _classify_edge(url: str, *, known_library_urls: Mapping[str, LibrarySource]) -> str:
    """FDD §4.5.2 target-kind classification. Never raises."""
    resource_type, _ = parse_canonical(url)
    if resource_type == "Library":
        target = known_library_urls.get(url)
        if target is not None and target.library_type == _MODEL_DEFINITION:
            return EdgeKind.MODEL_INFO
        return EdgeKind.LIBRARY
    if resource_type == "ValueSet":
        return EdgeKind.VALUE_SET
    if resource_type in ("CodeSystem", "CodeSystemSupplement"):
        return EdgeKind.CODE_SYSTEM
    # FHIR's own code systems are canonicals without a resource segment:
    # ``http://hl7.org/fhir/observation-status``, ``…/request-intent``, and the
    # external-code-system tree ``…/fhir/sid/icd-10-cm`` (all measured present in
    # hl7.fhir.uv.cql 2.0.0's depends-on edges).
    if resource_type == "fhir" or "/fhir/sid/" in url:
        return EdgeKind.CODE_SYSTEM
    # Terminology canonicals are not all ``.../<Type>/<id>``: LOINC, SNOMED and
    # ICD-11 are bare hosts, and VSAC uses ``urn:oid:``/``urn:uuid:`` (E12).
    lowered = url.lower()
    # urn:oid: alone cannot say which it is, so HL7's own OID registry branches
    # decide: `2.16.840.1.113883.6.*` is the code-system tree (SNOMED, LOINC, ICD,
    # CDC race/ethnicity - E12 lists `…6.238` as a CodeSystem) and `…3.*` is the
    # VSAC value-set tree. Anything else defaults to ValueSet, the safer reading
    # because a value set is what readiness reports on.
    if lowered.startswith("urn:oid:2.16.840.1.113883.6."):
        return EdgeKind.CODE_SYSTEM
    if lowered.startswith(("urn:oid:", "urn:uuid:")):
        return EdgeKind.VALUE_SET
    if any(
        host in lowered
        for host in ("loinc.org", "snomed.info", "who.int/icd", "icd.who.int")
    ):
        return EdgeKind.CODE_SYSTEM
    return EdgeKind.UNRECOGNISED


def _declared_edges(source: LibrarySource) -> list[Edge]:
    """Declared ``relatedArtifact[type=depends-on]`` targets (PRIMARY, E11)."""
    edges: list[Edge] = []
    for artifact in source.resource.get("relatedArtifact") or []:
        if not isinstance(artifact, Mapping):
            continue
        if str(artifact.get("type") or "") != "depends-on":
            continue
        url, version = split_canonical_version(str(artifact.get("resource") or ""))
        if url:
            edges.append(Edge(kind=EdgeKind.LIBRARY, url=url, version=version, declared=True))
    return edges


def _derived_includes(source: LibrarySource) -> list[tuple[str, str | None, str | None]] | None:
    """Derived ``include`` edges (FALLBACK), or None when unreadable.

    CQL first, then ELM. A library with neither is an opaque leaf, not an error
    (FDD §4.5.1): a ``model-definition`` is a legitimate terminal.
    """
    contents = source.contents()
    for entry in contents:
        if entry.content_type != "text/cql":
            continue
        try:
            from ..parser import parse_cql

            library = parse_cql(entry.data.decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - malformed CQL degrades to "no derived edges"
            return None
        return [(i.path, i.version, i.alias) for i in getattr(library, "includes", []) or []]
    for entry in contents:
        if entry.content_type != "application/elm+json":
            continue
        try:
            payload = json.loads(entry.data.decode("utf-8", errors="replace"))
        except (ValueError, UnicodeDecodeError):
            return None
        library = payload.get("library") if isinstance(payload, Mapping) else None
        if not isinstance(library, Mapping):
            return None
        out: list[tuple[str, str | None, str | None]] = []
        for include in library.get("includes") or []:
            if not isinstance(include, Mapping):
                continue
            path = include.get("path")
            if not isinstance(path, str):
                continue
            version = include.get("version")
            alias = include.get("localIdentifier")
            out.append(
                (path, str(version) if version else None, str(alias) if alias else None)
            )
        return out
    return None


def _ast_valuesets(source: LibrarySource) -> list[str]:
    """Value-set ids from the parsed CQL, as the terminology FALLBACK (E10)."""
    for entry in source.contents():
        if entry.content_type != "text/cql":
            continue
        try:
            from ..parser import parse_cql

            library = parse_cql(entry.data.decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            return []
        return [str(v.id) for v in getattr(library, "valuesets", []) or []]
    return []


def _declared_terminology(source: LibrarySource) -> list[tuple[str, str, str | None]]:
    """Declared terminology references: depends-on ValueSet/CodeSystem + dataRequirement."""
    out: list[tuple[str, str, str | None]] = []
    for artifact in source.resource.get("relatedArtifact") or []:
        if not isinstance(artifact, Mapping):
            continue
        if str(artifact.get("type") or "") != "depends-on":
            continue
        url, version = split_canonical_version(str(artifact.get("resource") or ""))
        if not url:
            continue
        kind = _classify_edge(url, known_library_urls={})
        if kind in (EdgeKind.VALUE_SET, EdgeKind.CODE_SYSTEM):
            out.append((url, kind, version))
    for requirement in source.resource.get("dataRequirement") or []:
        if not isinstance(requirement, Mapping):
            continue
        for code_filter in requirement.get("codeFilter") or []:
            if not isinstance(code_filter, Mapping):
                continue
            value_set = code_filter.get("valueSet")
            if isinstance(value_set, str) and value_set:
                out.append((value_set, EdgeKind.VALUE_SET, None))
    return out


def _index_libraries(
    libraries: Sequence[LibrarySource],
) -> tuple[dict[str, LibrarySource], dict[str, dict[str | None, list[LibrarySource]]]]:
    """Index by canonical url and by library name (both point at the same sources)."""
    by_url: dict[str, LibrarySource] = {}
    by_name: dict[str, dict[str | None, list[LibrarySource]]] = {}
    for source in libraries:
        if source.url:
            by_url.setdefault(source.url, source)
        if source.name:
            by_name.setdefault(source.name, {}).setdefault(source.version, []).append(source)
    return by_url, by_name


def _ambiguity(
    url: str,
    version: str | None,
    candidates: Iterable[LibrarySource],
) -> ArtifactAmbiguityError | None:
    """One identity resolving to two different byte contents (FDD step 4c)."""
    shas = {c.sha256 for c in candidates}
    if len(shas) <= 1:
        return None
    return ArtifactAmbiguityError(
        f"{url}|{version or '?'} resolves to {len(shas)} different contents "
        f"(sha256 {', '.join(sorted(s[:12] for s in shas))}); refusing to guess",
        url=url,
        version=version,
        candidates=tuple(sorted(shas)),
    )


def walk_closure(
    root: PackageRef,
    manifests: Mapping[PackageRef, PackageManifest],
    libraries: Sequence[LibrarySource],
    valuesets: Sequence[ValueSetSource] = (),
) -> ClosureGraph:
    """Walk the include closure of ``root`` from already-fetched artifacts.

    Seeds are every ``Library`` in the ROOT package (a package-level artifact
    such as ``hl7.fhir.uv.cql#2.0.0`` ships 13 of them, E11); their edges are
    followed transitively across package boundaries.

    Authoring defects are COLLECTED, not raised (FDD §4.10.1): a dangling edge
    or an ambiguous identity populates a diagnostic and the walk continues, so
    ``package readiness`` can report the defect and exit non-zero — which is
    what acceptance criterion §10.4 requires for HL7's own package. The two
    conditions that make a graph meaningless do raise: an unresolvable CYCLE
    (no finite closure exists) and a malformed input.
    """
    by_url, by_name = _index_libraries(libraries)
    seeds = [s for s in libraries if s.package == root]

    nodes: dict[tuple[str, str | None], LibraryNode] = {}
    terminology: dict[tuple[str, str], TerminologyRef] = {}
    dangling: list[Mapping[str, Any]] = []
    ambiguities: list[Mapping[str, Any]] = []
    unclassified: list[Mapping[str, Any]] = []
    opaque_required: list[Mapping[str, Any]] = []

    # queue entries: (source, edge_kind, declared_in, path_within_walk)
    queue: list[tuple[LibrarySource, str, tuple[str, ...]]] = [
        (seed, EdgeKind.LIBRARY, ()) for seed in seeds
    ]
    visited: set[str] = set()
    #: (from_url, to_url) for every edge that RESOLVED, used for cycle detection.
    resolved_edges: list[tuple[str, str]] = []

    def record_terminology(url: str, kind: str, version: str | None, source: LibrarySource) -> None:
        key = (url, kind)
        if key in terminology:
            return
        terminology[key] = TerminologyRef(
            url=url,
            kind=kind,
            declared_in=source.name or None,
            package=source.package,
            version=version,
        )

    def fail_edge(edge: Edge, source: LibrarySource, message: str, available: Iterable[str]) -> None:
        dangling.append(
            ArtifactResolutionError(
                message,
                edge_url=edge.url,
                version=edge.version,
                declared_in=source.name or source.path,
                available=available,
                package=str(source.package),
            ).as_diagnostic()
        )

    while queue:
        source, edge_kind, declared_in = queue.pop(0)
        node_key = (source.url or source.name, source.version)
        if node_key in nodes:
            continue
        if source.sha256 in visited:
            continue
        visited.add(source.sha256)

        reading = _read_source(source)
        kind = reading.classification
        derived = reading.includes
        declared_edges = _declared_edges(source)

        library_edges: list[Edge] = []
        for edge in declared_edges:
            target_kind = _classify_edge(edge.url, known_library_urls=by_url)
            if target_kind in (EdgeKind.LIBRARY, EdgeKind.MODEL_INFO):
                library_edges.append(
                    Edge(kind=target_kind, url=edge.url, version=edge.version, declared=True)
                )
            elif target_kind in (EdgeKind.VALUE_SET, EdgeKind.CODE_SYSTEM):
                record_terminology(edge.url, target_kind, edge.version, source)
            else:
                unclassified.append(
                    {
                        "target": edge.display,
                        "declared_in": source.name or source.path,
                        "package": str(source.package),
                        "message": (
                            "depends-on target is neither a Library/ModelInfo canonical "
                            "nor a recognisable ValueSet/CodeSystem url"
                        ),
                    }
                )

        if not library_edges and derived:
            # FALLBACK: an include names a library, so resolve by name inside the
            # closure (FDD §4.5.3), still version-aware and still without guessing.
            for path, version, alias in derived:
                library_edges.append(
                    Edge(
                        kind=EdgeKind.LIBRARY,
                        url=path,
                        version=version,
                        declared=False,
                        alias=alias,
                    )
                )

        node = LibraryNode(
            source=source,
            kind=kind,
            url=source.url or source.name,
            version=source.version,
            edge_kind=edge_kind,
            declared_in=declared_in,
            includes=reading.includes,
        )
        nodes[node_key] = node

        # FDD §4.5 step 7 spells this as a UNION of declared references,
        # dataRequirement code filters and the AST's value sets, so a reference
        # the author wrote in CQL but forgot in relatedArtifact is still reported.
        # Declared entries are recorded FIRST, so they win the (url, kind) key and
        # keep their version; the AST can only add, never overwrite.
        for url, ref_kind, version in _declared_terminology(source):
            record_terminology(url, ref_kind, version, source)
        for url in reading.valuesets:
            record_terminology(url, EdgeKind.VALUE_SET, None, source)

        for edge in library_edges:
            if edge.declared:
                candidates = [
                    s for s in libraries if s.url == edge.url and s.version == edge.version
                ]
                if len(candidates) > 1:
                    ambiguity = _ambiguity(edge.url, edge.version, candidates)
                    if ambiguity is not None:
                        ambiguities.append(
                            {
                                "url": edge.url,
                                "version": edge.version,
                                "declared_in": source.name or source.path,
                                "message": str(ambiguity),
                            }
                        )
                        continue
                if not candidates and edge.version is None:
                    # An edge that pins NO version and whose url exists at exactly
                    # one version resolves: there is no constraint to violate and
                    # nothing to guess. Two versions makes it ambiguous (E4: the
                    # version strings are not identity).
                    unversioned = [s for s in libraries if s.url == edge.url]
                    if len({s.sha256 for s in unversioned}) == 1:
                        candidates = unversioned[:1]
                    elif unversioned:
                        ambiguities.append(
                            {
                                "url": edge.url,
                                "version": None,
                                "declared_in": source.name or source.path,
                                "message": (
                                    f"edge {edge.display} pins no version and the closure "
                                    f"holds {sorted({s.version for s in unversioned}, key=str)}"
                                ),
                            }
                        )
                        continue
                if not candidates:
                    versions = sorted(
                        {s.version for s in libraries if s.url == edge.url and s.version}, key=str
                    )
                    if versions:
                        fail_edge(
                            edge,
                            source,
                            f"edge {edge.display} is not resolvable: "
                            f"{(source.name or source.path)!r} declares version "
                            f"{edge.version!r} but the closure holds "
                            f"{', '.join(versions)}",
                            [f"{edge.url}|{v}" for v in versions],
                        )
                    else:
                        fail_edge(
                            edge,
                            source,
                            f"edge {edge.display} resolves nowhere in the closure "
                            f"(declared by {source.name or source.path})",
                            [n.url for n in nodes.values()],
                        )
                    continue
                target = candidates[0]
                if _read_source(target).classification == ArtifactKind.OPAQUE and (
                    target.library_type != _MODEL_DEFINITION
                ):
                    opaque_required.append(
                        {
                            "url": target.url,
                            "version": target.version,
                            "declared_in": source.name or source.path,
                            "message": (
                                "edge targets a Library with no readable CQL/ELM and its "
                                "type is not model-definition, so the walk cannot continue"
                            ),
                        }
                    )
                    continue
                resolved_edges.append((_key_url(source), _key_url(target)))
                queue.append(
                    (
                        target,
                        edge.kind,
                        declared_in + ((source.name or source.path),),
                    )
                )
            else:
                # `_load_required_library` tries the declared path and then its
                # SHORT name (include_handler.py:45-48), so the closure walker must
                # accept both spellings or a qualified include (`HL7.FHIRHelpers`)
                # is reported dangling while the translator would load it happily.
                by_version = by_name.get(edge.url) or by_name.get(
                    edge.url.rsplit(".", 1)[-1], {}
                )
                if not by_version:
                    fail_edge(
                        edge,
                        source,
                        f"include {edge.url!r} (declared by {source.name or source.path}) "
                        f"names no library in the closure",
                        [n.name for n in nodes.values()],
                    )
                    continue
                if edge.version:
                    matches = by_version.get(edge.version, [])
                    if not matches:
                        fail_edge(
                            edge,
                            source,
                            f"include {edge.url!r} version {edge.version!r} is not in the closure "
                            f"(declared by {source.name or source.path})",
                            [f"{edge.url}|{v}" for v in by_version if v],
                        )
                        continue
                else:
                    all_matches = [s for group in by_version.values() for s in group]
                    shas = {s.sha256 for s in all_matches}
                    if len(shas) > 1:
                        ambiguities.append(
                            {
                                "url": edge.url,
                                "version": None,
                                "declared_in": source.name or source.path,
                                "message": (
                                    f"include {edge.url!r} names {len(shas)} different libraries "
                                    "with no version to choose between them"
                                ),
                            }
                        )
                        continue
                    matches = all_matches
                resolved_edges.append((_key_url(source), _key_url(matches[0])))
                queue.append(
                    (
                        matches[0],
                        EdgeKind.LIBRARY,
                        declared_in + ((source.name or source.path),),
                    )
                )

    # Cycle detection over the RESOLVED edges (FDD step 6). A cycle makes the
    # include closure infinite, so there is no meaningful graph to report.
    adjacency: dict[str, list[str]] = {}
    for from_url, to_url in resolved_edges:
        adjacency.setdefault(from_url, []).append(to_url)
        adjacency.setdefault(to_url, [])
    cycle = _find_cycle(adjacency)
    if cycle:
        raise ArtifactResolutionError(
            "circular include reference detected: " + " → ".join(cycle),
            edge_url=cycle[0],
        )

    return ClosureGraph(
        root=root,
        valuesets=tuple(sorted(valuesets, key=lambda v: (v.url, v.version or ""))),
        nodes=tuple(sorted(nodes.values(), key=lambda n: (n.url, n.version or ""))),
        terminology=tuple(
            sorted(terminology.values(), key=lambda t: (t.kind, t.url, t.version or ""))
        ),
        dangling_edges=tuple(dangling),
        ambiguities=tuple(ambiguities),
        unclassified_edges=tuple(unclassified),
        unresolved_opaque_required=tuple(opaque_required),
    )


def _key_url(source: LibrarySource) -> str:
    """The url a node is known by (falls back to its name for a url-less Library)."""
    return source.url or source.name


def _find_cycle(adjacency: Mapping[str, Sequence[str]]) -> list[str] | None:
    """Return one cycle as a path of node urls, or None.

    Iterative DFS so a deep chain cannot exhaust the interpreter stack: a
    package graph is attacker-influenced input in exactly the same way a feed is.
    """
    WHITE, GREY, BLACK = 0, 1, 2
    colour = dict.fromkeys(adjacency, WHITE)
    for start in adjacency:
        if colour.get(start) != WHITE:
            continue
        stack: list[tuple[object, int]] = [(start, 0)]
        path: list[object] = []
        while stack:
            node, index = stack.pop()
            if index == 0:
                colour[node] = GREY
                path.append(node)
            children = adjacency.get(node, ())
            if index < len(children):
                stack.append((node, index + 1))
                child_url = children[index]
                child = next((n for n in adjacency if _node_url(n) == child_url), None)
                if child is None:
                    continue
                if colour.get(child) == GREY:
                    try:
                        cut = path.index(child)
                    except ValueError:
                        cut = 0
                    return [_node_url(n) for n in path[cut:]] + [_node_url(child)]
                if colour.get(child) == WHITE:
                    stack.append((child, 0))
            else:
                colour[node] = BLACK
                if path:
                    path.pop()
    return None


def _node_url(key: object) -> str:
    """The url part of a ``(url, version)`` node key."""
    if isinstance(key, tuple) and key:
        return str(key[0])
    return str(key)
