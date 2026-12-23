"""``fhir4ds.duckdb_version``: one parser for the DuckDB version string."""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.duckdb_version import DuckDBVersion, parse_version, running_version


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.5.6", DuckDBVersion(1, 5, 6)),
        ("2.0.1", DuckDBVersion(2, 0, 1)),
        ("2.0.0-dev4121", DuckDBVersion(2, 0, 0)),
        ("1.5.6-dev12", DuckDBVersion(1, 5, 6)),
        ("10.20.30", DuckDBVersion(10, 20, 30)),
        ("", None),
        (None, None),
        ("garbage", None),
        ("2", None),
        ("2.0", None),
        ("v2.0.1", None),
    ],
)
def test_parse_version(text: str | None, expected: DuckDBVersion | None) -> None:
    assert parse_version(text) == expected


def test_forced_python_fallback_switch_is_a_release_triple() -> None:
    """The suite's forced-Python switch must parse, so a version-gated feature
    switches off through the same comparison instead of an unparsed string."""
    assert parse_version("0.0.0-forced-python-fallback") == DuckDBVersion(0, 0, 0)


def test_running_version_follows_the_live_attribute(monkeypatch: pytest.MonkeyPatch) -> None:
    """The version is read on every call: the test suite switches it at runtime."""
    monkeypatch.setattr(duckdb, "__version__", "9.9.9")
    assert running_version() == DuckDBVersion(9, 9, 9)
    monkeypatch.setattr(duckdb, "__version__", "not-a-release")
    assert running_version() is None


def test_parse_is_cached() -> None:
    parse_version.cache_clear()
    try:
        parse_version("2.0.1")
        first = parse_version.cache_info()
        parse_version("2.0.1")
        parse_version("2.0.1")
        again = parse_version.cache_info()
    finally:
        parse_version.cache_clear()
    assert (first.hits, first.misses) == (0, 1)
    assert (again.hits, again.misses, again.currsize) == (2, 1, 1)


def test_native_slots_reads_versions_through_the_same_pattern() -> None:
    """One pattern decides what a release string is, for slots and for dispatch."""
    from fhir4ds import native_slots
    from fhir4ds.duckdb_version import VERSION_PREFIX_RE

    assert native_slots._VERSION_RE is VERSION_PREFIX_RE
