"""Which DuckDB is running: the one place the version string is parsed.

Code that must behave differently on a DuckDB line asks this module instead of
reading or comparing the version string itself, so there is one parser and one
answer. ``native_slots`` remains the authority for which of those versions has
a bundled native engine; this module only reports the version.
"""

from __future__ import annotations

import re
from functools import cache
from typing import NamedTuple

#: Leading ``major.minor.patch`` of a release string. Trailing text is
#: tolerated (``"1.5.6-dev12"`` is 1.5.6). For planner and feature checks
#: that read the line a build belongs to.
VERSION_PREFIX_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)")

#: A released DuckDB version and nothing else: ``major.minor.patch`` with no
#: pre-release, dev or local suffix. ``native_slots`` matches a bundle only on
#: this, because DuckDB compares a bundle's build tag against the WHOLE version
#: string, so ``2.0.1-dev1234`` cannot load the 2.0.1 bundle.
VERSION_RELEASE_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


class DuckDBVersion(NamedTuple):
    """A parsed DuckDB release."""

    major: int
    minor: int
    patch: int


@cache
def parse_version(version: str) -> DuckDBVersion | None:
    """Parse a DuckDB version string, or return None when it is not a release.

    The result is cached per input string, so asking about the same release
    again costs a dictionary lookup.
    """
    match = VERSION_PREFIX_RE.match(version or "")
    if match is None:
        return None
    return DuckDBVersion(int(match.group(1)), int(match.group(2)), int(match.group(3)))


@cache
def parse_release(version: str) -> DuckDBVersion | None:
    """Parse an exact release string, or return None for anything else.

    ``"2.0.1"`` is a release; ``"2.0.1-dev1234"``, ``"2.0.1rc1"`` and
    ``"2.0.1+local"`` are builds of that release and answer None.
    """
    match = VERSION_RELEASE_RE.match(version or "")
    if match is None:
        return None
    return DuckDBVersion(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def running_version() -> DuckDBVersion | None:
    """The DuckDB that ``import duckdb`` loaded, or None when it is not a release.

    The Python module and the in-process engine are one binary, so the module's
    version is the engine's. The attribute is read on every call (it is cheap)
    rather than cached, because the test suite switches it at runtime to force
    the Python engine.
    """
    return parse_version(version_text())


def version_text() -> str:
    """The version string of the DuckDB that is running, verbatim and unparsed.

    For a message, a recorded fact, or a hand-off to ``native_slots`` (which
    matches the string itself). Read on every call, like ``running_version``.
    """
    import duckdb

    return duckdb.__version__ or ""
