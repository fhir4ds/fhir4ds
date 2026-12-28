"""Which bundled native engine a running DuckDB gets, and what happens when
none matches (FHIR4-151, release 0.0.31).

DuckDB selects a bundled extension purely by filename suffix and compares the
binary's embedded build tag against the client version EXACTLY, so a wheel can
only serve the DuckDB releases it carries a binary for. fhir4ds supports the
latest patch of each supported minor series and no others.

This module is the single authority for that decision; the FHIRPath and CQL
loaders both ask it, so the two cannot disagree.
"""

from __future__ import annotations

import os

from fhir4ds.duckdb_version import parse_release as _parse_release

#: Supported DuckDB release -> bundled filename suffix.
SUPPORTED_SLOTS: dict[str, str] = {
    "1.5.6": ".duckdb156_extension",
    "2.0.1": ".duckdb201_extension",
}

#: Supported releases, oldest series first, for messages and docs.
SUPPORTED_DUCKDB_VERSIONS: tuple[str, ...] = tuple(SUPPORTED_SLOTS)

#: Setting this makes ``register()`` run on the Python implementation even
#: though the running DuckDB has no bundled native engine. The engine is much
#: slower; a WARNING says so on every registration.
ALLOW_PYTHON_FALLBACK_ENV = "FHIR4DS_ALLOW_PYTHON_FALLBACK"

#: The test suite forces the Python engine by reporting this as
#: ``duckdb.__version__``. It is a deliberate switch, not an unknown release,
#: so it never raises the no-matching-slot error.
FORCED_PYTHON_FALLBACK_VERSION = "0.0.0-forced-python-fallback"

#: The only values of ``FHIR4DS_ALLOW_PYTHON_FALLBACK`` that turn it on. Anything
#: else, including ``false``, ``no`` and ``0``, leaves it off: an override must be
#: an unmistakable act.
_OVERRIDE_VALUES = frozenset({"1", "true", "yes", "on"})

# Outcomes for a DuckDB release that has no bundled engine.
NO_SLOT_ERROR = "error"
NO_SLOT_OVERRIDE = "override"
NO_SLOT_SILENT = "silent"


def suffix_for(version: str) -> str | None:
    """The bundled filename suffix for ``version``, or None when none matches.

    Only an exact supported release matches. A pre-release or development build
    of a supported release (``2.0.1-dev1234``, ``2.0.1rc1``) gets None like any
    other string: DuckDB compares a bundle's build tag against the whole version
    string, so that build cannot load the bundle, and the loader then raises the
    explicit no-native-engine error instead of a failed LOAD and a warning.
    """
    release = _parse_release(version or "")
    if release is None:
        return None
    return SUPPORTED_SLOTS.get(f"{release.major}.{release.minor}.{release.patch}")


def no_slot_outcome(version: str) -> str:
    """What a caller does when ``version`` has no bundled engine.

    ``NO_SLOT_ERROR`` for every version string other than the test suite's
    forced-Python switch: a dropped release (1.5.5, 2.0.0), a future patch
    (1.5.7), another line, and a string that is not a release triple at all
    (a stub, a dev build). Silent fallback hid all of these.
    ``NO_SLOT_OVERRIDE`` when ``FHIR4DS_ALLOW_PYTHON_FALLBACK`` is one of
    ``1``/``true``/``yes``/``on``. ``NO_SLOT_SILENT`` only for the switch.
    """
    if (version or "") == FORCED_PYTHON_FALLBACK_VERSION:
        return NO_SLOT_SILENT
    if os.environ.get(ALLOW_PYTHON_FALLBACK_ENV, "").strip().lower() in _OVERRIDE_VALUES:
        return NO_SLOT_OVERRIDE
    return NO_SLOT_ERROR


def required_versions_text() -> str:
    """The supported DuckDB releases as prose, for error and warning messages."""
    return " and ".join(SUPPORTED_DUCKDB_VERSIONS)


def no_slot_error_message(version: str) -> str:
    return (
        f"fhir4ds has no native engine for DuckDB {version}: this release bundles engines "
        f"for DuckDB {required_versions_text()} only. Move DuckDB to one of those versions "
        "(`pip install --upgrade duckdb`, or install the exact version), or set "
        f"{ALLOW_PYTHON_FALLBACK_ENV}=1 to run anyway on the much slower Python implementation."
    )


def no_slot_override_warning(version: str) -> str:
    return (
        f"fhir4ds {ALLOW_PYTHON_FALLBACK_ENV} override is active: DuckDB {version} has no "
        "bundled native engine, so fhir4ds is running on the much slower Python "
        f"implementation. Supported DuckDB versions: {required_versions_text()}."
    )


def resolve_no_matching_slot(logger, version: str, log_prefix: str) -> bool:
    """Apply ``no_slot_outcome`` for a loader that found no bundled engine.

    Raises ``RuntimeError`` for ``NO_SLOT_ERROR``, warns and returns False for
    the override and for the silent cases, so every loader answers the same way.
    ``FHIR4DS_REQUIRE_CPP=1`` keeps its meaning: an override, and the test
    suite's forced-Python switch, do not satisfy it.
    """
    outcome = no_slot_outcome(version)
    require_cpp = os.environ.get("FHIR4DS_REQUIRE_CPP") == "1"
    if outcome == NO_SLOT_ERROR:
        raise RuntimeError(no_slot_error_message(version))
    if require_cpp:
        raise RuntimeError(require_cpp_message(version))
    message = (
        no_slot_override_warning(version)
        if outcome == NO_SLOT_OVERRIDE
        else f"no bundled native engine for DuckDB {version}; using the Python implementation."
    )
    logger.warning("%s: %s", log_prefix, message)
    return False


def require_cpp_message(version: str) -> str:
    """Why ``FHIR4DS_REQUIRE_CPP=1`` refused: the native engine was required, and
    this DuckDB has none (the override, or the forced-Python switch, was active)."""
    return (
        f"fhir4ds: FHIR4DS_REQUIRE_CPP=1 requires the native engine, but DuckDB "
        f"{version} has none in this release (supported: {required_versions_text()}). "
        f"Unset {ALLOW_PYTHON_FALLBACK_ENV} to see the full remedy."
    )
