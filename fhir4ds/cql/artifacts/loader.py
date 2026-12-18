"""Adapter from a resolved closure to the translator's library seam (FDD §4.8).

``CQLToSQLTranslator`` takes ``library_loader: Callable[[str], Optional[Library]]``
(``translator.py:203``). This class drops a resolved closure into that seam::

    translator = CQLToSQLTranslator(library_loader=PackageLibraryLoader(closure))

Two deliberate decisions, stated so a future maintainer does not "fix" them:

1. **It RAISES for an unknown include** instead of returning ``None``.
   ``include_handler._load_required_library`` (``include_handler.py:55-70``)
   already catches per candidate and folds the message into the final
   ``TranslationError``, so raising produces a *more* diagnostic failure than
   the current ``return None`` → bare "could not be loaded". The raising is
   pinned by a test asserting the translator's error names the include.
2. **It deviates from the declared seam type** (``Optional[Library]``). The
   public seam is NOT changed (out of scope, FDD §4.8): a raising callable
   satisfies Python and the deviation is documented here.

**The closure is resolved eagerly and the loader is version-blind.** The seam
carries one ``str`` and cannot express a version — which is the architectural
point: closure walking is what resolves versions, and the loader is a lookup
into an already-pinned closure. Anything else would make reproducibility depend
on include order.
"""

from __future__ import annotations

from collections.abc import Mapping

from .errors import ArtifactAmbiguityError, ArtifactResolutionError
from .types import ClosureGraph, LibraryNode, MaterializedClosure

__all__ = ["PackageLibraryLoader"]


class PackageLibraryLoader:
    """Callable ``include name -> parsed Library AST`` over a resolved closure."""

    def __init__(self, closure: MaterializedClosure | ClosureGraph) -> None:
        graph = closure.graph if isinstance(closure, MaterializedClosure) else closure
        self._graph = graph
        self._by_name: dict[str, list[LibraryNode]] = {}
        for node in graph.nodes:
            self._by_name.setdefault(node.name, []).append(node)
        self._cache: dict[str, object] = {}

    # -- seam ----------------------------------------------------------------

    def __call__(self, name: str):
        """Return the parsed ``Library`` for ``name``; raise when it is absent."""
        candidate = self._resolve_name(name)
        if candidate in self._cache:
            return self._cache[candidate]

        node = next(n for n in self._by_name[candidate])
        text = _cql_text(node)
        if text is None:
            raise ArtifactResolutionError(
                f"included library {name!r} resolves to {node.url}|{node.version}, "
                "which carries no readable CQL/ELM (an opaque leaf); it cannot be "
                "translated. The closure walk reports this as "
                "unresolved_opaque_required when the edge is required.",
                edge_url=node.url,
                version=node.version,
                available=[f"{n.name}|{n.version}" for n in self._graph.nodes],
            )
        from ..parser import parse_cql

        try:
            library = parse_cql(text)
        except Exception as exc:  # noqa: BLE001 - re-raised as a typed artifact error
            raise ArtifactResolutionError(
                f"included library {name!r} ({node.url}|{node.version}) does not parse: {exc}",
                edge_url=node.url,
                version=node.version,
            ) from exc
        self._cache[candidate] = library
        return library

    # -- helpers -------------------------------------------------------------

    def _resolve_name(self, name: str) -> str:
        """Map the seam's single string to a unique closure node name.

        ``include_handler`` tries the declared path and then its short name, so
        both spellings must land on the same node. Ambiguity (one name, several
        versions actually present) is an error rather than a pick: the seam
        cannot express which one was meant.
        """
        if not isinstance(name, str):
            raise ArtifactResolutionError(
                f"include name must be a str, got {type(name).__name__}",
                edge_url=str(name),
                available=sorted(self._by_name),
            )
        direct = self._by_name.get(name)
        if direct:
            return self._unique_version(name, direct)
        short = name.rsplit(".", 1)[-1]
        if short != name and short in self._by_name:
            # QA-D11-001 (v0.0.30): a dotted include (`Pkg.Helper`) lands on the
            # same nodes as the short name, so the multi-version ambiguity check
            # applies here too — the seam carries no version either way.
            return self._unique_version(short, self._by_name[short])
        raise ArtifactResolutionError(
            f"include {name!r} is not in the resolved closure "
            f"(closure holds: {', '.join(sorted(self._by_name)) or 'no libraries'})",
            edge_url=name,
            available=sorted(self._by_name),
        )

    def _unique_version(self, name: str, nodes: list[LibraryNode]) -> str:
        """Refuse a name whose nodes disagree on version; return the name."""
        if len({n.version for n in nodes}) > 1:
            raise ArtifactAmbiguityError(
                f"include {name!r} names {len(nodes)} libraries in the closure "
                f"({', '.join(sorted(str(n.version) for n in nodes))}) and the "
                "library-loader seam carries no version; resolve a closure whose "
                "edges pin one of them",
                url=name,
                candidates=[n.url for n in nodes],
            )
        return name

    @property
    def names(self) -> Mapping[str, list[LibraryNode]]:
        """The lookup table, for diagnostics and tests."""
        return self._by_name


def _cql_text(node: LibraryNode) -> str | None:
    """Decode ``text/cql`` from a node, or None when it carries none."""
    for entry in node.source.contents():
        if entry.content_type == "text/cql":
            return entry.data.decode("utf-8", errors="replace")
    return None
