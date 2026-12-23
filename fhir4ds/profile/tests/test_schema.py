"""Schema tests (plan section 8, "Schema"): round trip, a status on every
metric, another major version refused by name."""

from __future__ import annotations

import json
import typing as _t

import pytest

from fhir4ds.profile.schema import (
    LIMITATIONS,
    MEASURED,
    PROFILE_SCHEMA_VERSION,
    STAGE_OVERLAP_NOTE,
    STATUSES,
    UNAVAILABLE,
    Metric,
    Profile,
    ProfileSchemaError,
    Tool,
    measured,
    record_fields,
    unavailable,
)


def _metric(status: str = MEASURED, value: _t.Any = 1) -> dict[str, _t.Any]:
    data = {"value": value, "status": status, "source": "test", "reason": None, "unit": None}
    if status == UNAVAILABLE:
        data.update(value=None, reason="not measured in this test")
    return data


def _profile_document(version: str = PROFILE_SCHEMA_VERSION, **overrides: _t.Any) -> dict[str, _t.Any]:
    """A complete schema document of a profile whose statement never ran."""
    section: dict[str, _t.Any] = {
        "shape": None,
        "families": [],
        "top": [],
        "repeated_filters": [],
        "fanout": [],
        "node_count": _metric(UNAVAILABLE),
        "timing_note": "cpu_time and operator timing are summed across worker threads; only shares are comparable",
    }
    doc: dict[str, _t.Any] = {
        "schema_version": version,
        "captured_at": "2026-12-21T00:00:00.000+00:00",
        "capture_duration_ms": _metric(),
        "tool": {"fhir4ds_version": "0", "profile_version": "0"},
        "identity": {
            # what the capture executed (run.populations) and what the identity claims agree (PR124-R02)
            "workload": {"identity_version": "1", "populations": {"IP": ["IP"]}},
            "engine": {
                "duckdb_version": "0",
                "platform": "test",
                "mode": "fallback",
                "native": {"fhirpath_cpp": False, "cql_cpp": False},
                "extensions_loaded": [],
                "bundles": {
                    name: {"slot": _metric(UNAVAILABLE), "sha256": _metric(UNAVAILABLE)}
                    for name in ("cql", "fhirpath")
                },
                "python_preferred_functions": [],
            },
            "settings": {
                "threads": _metric(UNAVAILABLE),
                "memory_limit": _metric(UNAVAILABLE),
                "temp_directory": _metric(UNAVAILABLE),
                "scalar_subquery_error_on_multiple_rows": _metric(UNAVAILABLE),
                "TimeZone": _metric(UNAVAILABLE),
                "settings_changed_by_capture": [],
            },
            "sql": {
                "raw_sha256": _metric(UNAVAILABLE),
                "normalized_sha256": _metric(UNAVAILABLE),
                "bytes": _metric(UNAVAILABLE),
                "cte_count": _metric(UNAVAILABLE),
            },
            "run": {
                "repeats": 0,
                "warmup": 0,
                "mode": "translate-only",
                "patient_count": _metric(UNAVAILABLE),
                "parameters": None,
                "populations": {"IP": "IP"},
                "requested_engine": "as-is",
                "execution_prefixes": {"plan": "PREPARE _fhir4ds_profile AS ", "profile": "EXPLAIN ANALYZE "},
                "identity_verification": "populations and parameters checked at capture entry",
                "prepared_statement": "",
                "prepared_statement_cleanup": "the plan stage did not run: translate-only capture",
            },
        },
        "stages": {
            "parse_ms": _metric(UNAVAILABLE),
            "prepare_metadata_ms": _metric(UNAVAILABLE),
            "generate_sql_ms": _metric(UNAVAILABLE),
            "translate_ms": _metric(UNAVAILABLE),
            "plan_ms": _metric(UNAVAILABLE),
            "execute_ms": {
                "samples": [],
                "median": _metric(UNAVAILABLE),
                "min": _metric(UNAVAILABLE),
                "max": _metric(UNAVAILABLE),
                "first_run_ms": _metric(UNAVAILABLE),
                "samples_requested": _metric(),
                "samples_completed": _metric(),
                "completion": "not run",
            },
            "execute_prepared_ms": {
                "samples": [],
                "median": _metric(UNAVAILABLE),
                "min": _metric(UNAVAILABLE),
                "max": _metric(UNAVAILABLE),
                "first_run_ms": _metric(UNAVAILABLE),
                "samples_requested": _metric(),
                "samples_completed": _metric(),
                "completion": "not run",
            },
            "profile_run_ms": _metric(UNAVAILABLE),
            "latency_ms": _metric(UNAVAILABLE),
            "noise_band_ms": _metric(),
            "overlap_note": STAGE_OVERLAP_NOTE,
        },
        "inputs": {
            "tables": [],
            "patient_scoped": [],
            "rows_scanned_engine": _metric(UNAVAILABLE),
            "eligible_rows": _metric(UNAVAILABLE),
        },
        "memory": {
            "query": {
                "peak_buffer_bytes": _metric(UNAVAILABLE),
                "peak_temp_dir_bytes": _metric(UNAVAILABLE),
                "total_allocated_bytes": _metric(UNAVAILABLE),
                "source": "EXPLAIN ANALYZE JSON",
            },
            "duckdb_memory_after": {"tags": [], "status": _metric(UNAVAILABLE)},
            "process_hwm_bytes": _metric(UNAVAILABLE),
            "process_hwm_scope": "process",
        },
        "operators": section,
        "function_backends": [],
        "catalogs": {"bare_read_ms": _metric(UNAVAILABLE), "bare_names": _metric(UNAVAILABLE),
                     "bundle_names": _metric(UNAVAILABLE), "profiled_names": _metric(UNAVAILABLE)},
        "definitions": [],
        "ctes": [],
        "mapping_status": _metric(UNAVAILABLE),
        "unattributed_cpu_share": _metric(UNAVAILABLE),
        "sql": None,
        "results": {"columns": [], "rows": [], "content": None, "status": _metric(UNAVAILABLE), "stable_across_samples": _metric(UNAVAILABLE)},
        "limitations": list(LIMITATIONS),
        "error": {"stage": "parse", "exception_type": "ParseError", "message": "unexpected token"},
    }
    doc.update(overrides)
    return doc


class TestMetric:
    def test_an_unavailable_metric_carries_no_value_and_a_reason(self) -> None:
        metric = unavailable("no probe", "src", unit="ms")
        assert (metric.value, metric.status, metric.reason, metric.unit) == (None, UNAVAILABLE, "no probe", "ms")

    def test_an_unavailable_metric_with_a_value_is_refused(self) -> None:
        with pytest.raises(ProfileSchemaError, match="never 0"):
            Metric(0, UNAVAILABLE, "src", "reason")

    def test_an_unavailable_metric_without_a_reason_is_refused(self) -> None:
        with pytest.raises(ProfileSchemaError, match="names the reason"):
            Metric(None, UNAVAILABLE, "src")

    def test_a_measured_metric_needs_a_value_and_a_source(self) -> None:
        with pytest.raises(ProfileSchemaError, match="has a value"):
            Metric(None, MEASURED, "src")
        with pytest.raises(ProfileSchemaError, match="names its source"):
            Metric(1, MEASURED, "")
        with pytest.raises(ProfileSchemaError, match="not one of"):
            Metric(1, "guessed", "src")
        assert measured(0, "src").value == 0  # a real zero is a measurement

    def test_provisional_is_not_a_status(self) -> None:
        """REV-003: nothing produces ``provisional`` (the noise band is ``measured``); the reader refuses it."""
        with pytest.raises(ProfileSchemaError, match="not one of"):
            Metric(1, "provisional", "src")
        with pytest.raises(ProfileSchemaError, match="not one of"):
            Metric.from_dict({"value": 1, "status": "provisional", "source": "src"})
        assert STATUSES == (MEASURED, UNAVAILABLE)


class TestProfileRoundTrip:
    def test_round_trip_through_dict_and_json_text(self) -> None:
        profile = Profile.from_dict(_profile_document())
        data = profile.to_dict()
        assert Profile.from_dict(json.loads(json.dumps(data, sort_keys=True))) == profile
        assert json.dumps(data, sort_keys=True) == json.dumps(profile.to_dict(), sort_keys=True)

    def test_a_stable_document_has_its_top_level_keys_sorted(self) -> None:
        profile = Profile.from_dict(_profile_document(sql="SELECT 1"))
        keys = list(profile.to_dict())
        assert keys == sorted(keys)
        assert profile.sql == "SELECT 1"

    def test_field_names_are_part_of_the_schema(self) -> None:
        assert record_fields(Tool) == ("fhir4ds_version", "profile_version")
        with pytest.raises(ProfileSchemaError, match=r"unknown field\(s\) \['stages_ms'\]"):
            Profile.from_dict(_profile_document(stages_ms={}))
        document = _profile_document()
        del document["stages"]
        with pytest.raises(ProfileSchemaError, match=r"missing field\(s\) \['stages'\]"):
            Profile.from_dict(document)


class TestVersion:
    @pytest.mark.parametrize("version", ["3", "3.0", "10.1", "4-beta"])
    def test_another_major_version_is_refused_by_name(self, version: str) -> None:
        with pytest.raises(ProfileSchemaError) as caught:
            Profile.from_dict(_profile_document(version=version))
        message = str(caught.value)
        assert repr(version) in message
        assert f"major version {PROFILE_SCHEMA_VERSION!r}" in message

    def test_the_same_major_with_another_minor_is_read(self) -> None:
        assert Profile.from_dict(_profile_document(version="2.9")).schema_version == "2.9"

    def test_a_document_without_a_version_is_refused(self) -> None:
        with pytest.raises(ProfileSchemaError, match="schema_version"):
            Profile.from_dict({"captured_at": "x"})
        with pytest.raises(ProfileSchemaError, match="expected an object"):
            Profile.from_dict([1, 2])


def _walk(node: _t.Any) -> _t.Iterator[Metric]:
    if isinstance(node, Metric):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk(value)
    elif hasattr(node, "__dataclass_fields__"):
        for name in node.__dataclass_fields__:
            yield from _walk(getattr(node, name))


def assert_every_number_is_labelled(profile: Profile) -> int:
    """INV-3: every metric names a status and a source; an unavailable one has no
    value; a measured one has a value that is not ``None``. Returns the count."""
    metrics = list(profile.iter_metrics())
    assert metrics, "a profile carries metrics"
    for _, metric in metrics:
        assert metric.status in STATUSES
        assert metric.source
        if metric.status == UNAVAILABLE:
            assert metric.value is None and metric.reason
        else:
            assert metric.value is not None
    # The raw values outside ``Metric`` are what the metrics describe, never a lone number.
    for path, value in _plain_numbers(profile.to_dict()):
        raise AssertionError(f"{path} is a bare number {value!r} without a status")
    return len(metrics)


#: Integers that say HOW the capture was run or WHERE a node sits, not what was
#: measured, and the one embedded document that is not the profiler's (the
#: harness's content digest, embedded unchanged). Everything else is a Metric.
STRUCTURAL_FIELDS = frozenset({"repeats", "warmup", "depth", "start", "end"})
EMBEDDED_DOCUMENTS = frozenset({"content"})


def _plain_numbers(node: _t.Any, path: str = "") -> _t.Iterator[tuple[str, _t.Any]]:
    """Numbers that sit outside every Metric (a Metric's own ``value`` is allowed)."""
    if isinstance(node, dict):
        if node.get("status") in STATUSES and set(node) == {"value", "status", "source", "reason", "unit"}:
            return
        for key, value in node.items():
            if key in STRUCTURAL_FIELDS or key in EMBEDDED_DOCUMENTS:
                continue
            yield from _plain_numbers(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _plain_numbers(value, f"{path}[{index}]")
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        yield path, node


def test_the_reference_document_has_no_bare_number() -> None:
    profile = Profile.from_dict(_profile_document())
    assert_every_number_is_labelled(profile)
    assert list(_plain_numbers(profile.to_dict())) == []
