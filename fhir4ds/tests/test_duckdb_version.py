"""``fhir4ds.duckdb_version``: one parser for the DuckDB version string."""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds import duckdb_version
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
    """One parser decides what an exact release string is: the slot table and
    everything else ask ``duckdb_version`` (QA-D10-004 / REV-C-003)."""
    from fhir4ds import native_slots
    from fhir4ds.duckdb_version import parse_release

    assert native_slots._parse_release is parse_release


@pytest.mark.parametrize(
    "version, expected",
    [("2.0.1", (2, 0, 1)), ("1.5.6", (1, 5, 6)), ("10.20.30", (10, 20, 30))],
)
def test_parse_release_accepts_an_exact_release(version, expected):
    assert tuple(duckdb_version.parse_release(version)) == expected


@pytest.mark.parametrize(
    "version", ["2.0.1-dev1234", "2.0.1rc1", "2.0.1+local", "01.5.6", "1.5", "", None, "v2.0.1"]
)
def test_parse_release_refuses_any_other_string(version):
    """A build of a release is not the release (native_slots matches bundles on this)."""
    assert duckdb_version.parse_release(version) is None
