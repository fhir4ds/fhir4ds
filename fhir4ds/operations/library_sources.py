"""Library resolution chain (FDD §3.3.1).

Includes resolve: inline ``libraries[]`` → bundled standards via
``importlib.resources`` → adapter extras → typed NOT_FOUND. Explicit
beats implicit: an inline LibraryText always wins over a bundled
library of the same name.

An include names its library by an identifier that may be qualified
(CQL 1.5 Developer's Guide 2 "Libraries": "Library identifiers may be
qualified to any degree"). Every tier answers for the identifier as
written and then for its unqualified form, which is the convention the
translator's include loader and the ``<Name>.cql`` include directories
already follow.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import resources as importlib_resources
from pathlib import Path

from fhir4ds.cql.errors import CQLError
from fhir4ds.cql.parser import parse_cql

from .envelopes import LibraryText
from .errors import not_found

_BUNDLED_ANCHOR = "fhir4ds.cql.resources.cql"

# Parse cache keyed by resource name (process lifetime).
_BUNDLED_CACHE: dict[str, object] = {}
# Standard libraries shipped in the wheel's resources/cql directory.
# Files are named <Name>.cql or <Name>-<version>.cql; resolution is
# name-first, version-suffixed fallback (dynamic listing at first use,
# cached for process lifetime — no static drift).
_BUNDLED_NAMES: list[str] | None = None
_BUNDLED_FILE_INDEX: dict[str, str] = {}


def _bundled_index() -> dict[str, str]:
    global _BUNDLED_NAMES, _BUNDLED_FILE_INDEX
    if _BUNDLED_NAMES is not None:
        return _BUNDLED_FILE_INDEX
    index: dict[str, str] = {}
    names: list[str] = []
    try:
        for entry in importlib_resources.files(_BUNDLED_ANCHOR).iterdir():
            fname = str(entry.name)
            if not fname.endswith(".cql"):
                continue
            stem = fname[: -len(".cql")]
            lib_name = stem.split("-")[0] if "-" in stem else stem
            # Prefer the versionless/<Name>.cql form when present.
            if lib_name not in index or "-" not in stem:
                index[lib_name] = fname
            if lib_name not in names:
                names.append(lib_name)
    except (ModuleNotFoundError, OSError, AttributeError):
        pass
    _BUNDLED_NAMES = names
    _BUNDLED_FILE_INDEX = index
    return _BUNDLED_FILE_INDEX


def library_name_candidates(name: str) -> list[str]:
    """The names an include identifier resolves under: as written, then unqualified.

    One rule, shared: the unqualified form is the translator's own
    (``IncludeHandlerMixin._short_library_name``), not a second spelling of it.
    """
    from fhir4ds.cql.translator.include_handler import IncludeHandlerMixin

    short = IncludeHandlerMixin._short_library_name(name)
    return [name] if short == name else [name, short]


class LibraryParseError(ValueError):
    """An include source file exists but does not parse. The message names the file."""


class DirectoryLibrarySource:
    """Resolve include identifiers to ``<Name>.cql`` files in the given directories.

    The file convention of ``evaluate_measure(include_paths=...)``: the first
    directory holding the file wins. Every text it resolved is kept in
    ``texts`` (keyed by file stem) so a caller can hand the directory's copies
    on as explicit, inline libraries.

    A file that does not parse raises ``LibraryParseError`` naming it; an
    identifier with no file in any directory returns None (the caller reports
    what was looked for).
    """

    def __init__(self, directories: list[str]) -> None:
        self.directories = [Path(d) for d in directories]
        self.texts: dict[str, LibraryText] = {}

    def find(self, name: str) -> Path | None:
        for directory in self.directories:
            candidate = directory / f"{name}.cql"
            if candidate.is_file():
                return candidate
        return None

    def __call__(self, name: str) -> object | None:
        for candidate in library_name_candidates(name):
            path = self.find(candidate)
            if path is None:
                continue
            text = path.read_text(encoding="utf-8-sig")
            try:
                library = parse_cql(text)
            except CQLError as exc:
                raise LibraryParseError(
                    f"included library '{name}' does not parse: {path} ({exc})"
                ) from exc
            self.texts.setdefault(path.stem, LibraryText(name=path.stem, text=text))
            return library
        return None


def bundled_library_names() -> list[str]:
    """Standard libraries shipped in the wheel (FHIRHelpers et al.)."""
    _bundled_index()
    return list(_BUNDLED_NAMES or [])


def _bundled_text(name: str) -> str | None:
    """Raw CQL text of a bundled library by name (or None)."""
    index = _bundled_index()
    fname = index.get(name)
    if fname is None:
        return None
    try:
        return (
            importlib_resources.files(_BUNDLED_ANCHOR)
            .joinpath(fname)
            .read_text(encoding="utf-8")
        )
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        return None


def _load_bundled(name: str) -> object | None:
    if name in _BUNDLED_CACHE:
        return _BUNDLED_CACHE[name]
    index = _bundled_index()
    fname = index.get(name)
    if fname is None:
        return None
    try:
        text = (
            importlib_resources.files(_BUNDLED_ANCHOR)
            .joinpath(fname)
            .read_text(encoding="utf-8")
        )
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        return None
    library = parse_cql(text)
    _BUNDLED_CACHE[name] = library
    return library


class LibraryResolver:
    """Resolve a library alias through the §3.3.1 chain.

    ``extra_loaders`` are adapter-specific sources (CLI --include-dir,
    MCP session cache) consulted AFTER the bundled tier.
    """

    def __init__(
        self,
        inline: list[LibraryText] | None = None,
        extra_loaders: list[Callable[[str], object | None]] | None = None,
    ) -> None:
        self._inline: dict[str, LibraryText] = {lib.name: lib for lib in (inline or [])}
        self._inline_cache: dict[str, object] = {}
        self._extra_loaders = list(extra_loaders or [])
        self.consulted: list[str] = []

    def resolve(self, alias: str) -> object | None:
        """Return a parsed Library for ``alias`` or None (caller emits NOT_FOUND)."""
        self.consulted = []
        for name in library_name_candidates(alias):
            library = self._resolve_name(name)
            if library is not None:
                return library
        return None

    def _resolve_name(self, name: str) -> object | None:
        # Tier 1: inline (explicit beats implicit).
        lib = self._inline.get(name)
        if lib is not None:
            self.consulted.append(f"inline:{name}")
            if name not in self._inline_cache:
                self._inline_cache[name] = parse_cql(lib.text)
            return self._inline_cache[name]
        # Tier 2: bundled standards (dynamic index — see _bundled_index).
        if name in _bundled_index():
            library = _load_bundled(name)
            if library is not None:
                self.consulted.append(f"bundled:{name}")
                return library
        # Tier 3: adapter extras.
        for loader in self._extra_loaders:
            library = loader(name)
            if library is not None:
                self.consulted.append(f"adapter:{name}")
                return library
        return None

    def unresolved_diagnostic(self, alias: str, path: str | None = None):
        tiers = ["inline libraries[]", "bundled standards ("
                 + ", ".join(bundled_library_names()) + ")", "adapter sources"]
        name = f"{path or alias}" + (f" (alias '{alias}')" if path and path != alias else "")
        return not_found(
            f"Could not resolve included library '{name}'.",
            detail=(
                f"tiers consulted: {'; '.join(tiers)}; names looked for: "
                + ", ".join(library_name_candidates(path or alias))
            ),
        )
