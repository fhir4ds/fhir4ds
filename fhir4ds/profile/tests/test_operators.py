"""Operator analysis (plan section 8, "Operators") over the recorded profiles."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fhir4ds.profile.operators import (
    FAMILIES,
    SHAPE_15,
    SHAPE_20,
    TIMING_NOTE,
    UnsupportedProfileError,
    analyze,
    detect_shape,
    family_of,
    plan_ctes,
    read_query_totals,
)

FIXTURES = Path(__file__).parent / "fixtures"
#: CMS50 on the QI-Core 2025 fixture database, DuckDB 1.5.6, native engines (M0 design probe).
CMS50 = FIXTURES / "CMS50_explain_analyze_duckdb-1.5.6.json"
#: A trivial aggregation with ``json_each`` on DuckDB 2.0.1 (M0, real engine output).
TRIVIAL_20 = FIXTURES / "trivial_explain_analyze_duckdb-2.0.1.json"


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def _nodes(node: dict, out: list[dict]) -> None:
    out.append(node)
    for child in node.get("children", []):
        _nodes(child, out)


class TestRecordedDuckdb15:
    """The recorded CMS50 profile: 672 operator nodes under the totals root
    (the plan's "673 nodes" counted that root, which has no operator name)."""

    @pytest.fixture(scope="class")
    def doc(self) -> dict:
        return _load(CMS50)

    def test_shape_and_node_count(self, doc: dict) -> None:
        section = analyze(doc)
        assert section.shape == SHAPE_15 == detect_shape(doc)
        assert section.node_count.status == "measured" and section.node_count.value == 672
        assert section.timing_note == TIMING_NOTE

    def test_node_types_the_plan_recorded(self, doc: dict) -> None:
        section = analyze(doc)
        assert len(section.families) == len(FAMILIES)
        nodes: list[dict] = []
        for root in doc["children"]:
            _nodes(root, nodes)
        types = [str(node.get("operator_type")) for node in nodes]
        assert types.count("CTE") == 31
        assert types.count("CTE_SCAN") == 67
        assert types.count("INOUT_FUNCTION") == 36
        assert types.count("HASH_JOIN") == 71
        assert types.count("LEFT_DELIM_JOIN") == 33

    def test_family_shares_sum_to_one(self, doc: dict) -> None:
        section = analyze(doc)
        assert [row.family for row in section.families] == list(FAMILIES)
        assert all(row.cpu_share.status == "measured" for row in section.families if row.nodes.value)
        total = sum(float(row.cpu_share.value) for row in section.families if row.cpu_share.value is not None)
        assert total == pytest.approx(1.0, abs=0.001)
        assert sum(int(row.nodes.value) for row in section.families) == 672

    def test_own_times_add_up_to_the_query_cpu_time(self, doc: dict) -> None:
        """The shares are taken of the node own times, which sum to ``cpu_time``."""
        section = analyze(doc)
        nodes: list[dict] = []
        for root in doc["children"]:
            _nodes(root, nodes)
        own = sum(float(node["operator_timing"]) for node in nodes)
        assert own == pytest.approx(doc["cpu_time"], rel=1e-9)
        assert sum(float(row.thread_ms.value) for row in section.families if row.thread_ms.value is not None) == pytest.approx(doc["cpu_time"] * 1000.0, rel=1e-9)

    def test_top_nodes_by_own_time(self, doc: dict) -> None:
        section = analyze(doc)
        assert len(section.top) == 15
        times = [float(row.exclusive_ms.value) for row in section.top]
        assert times == sorted(times, reverse=True)
        assert all(row.family == family_of(row.type) for row in section.top)

    def test_repeated_filters_are_found(self, doc: dict) -> None:
        section = analyze(doc)
        assert section.repeated_filters, "the CMS50 plan repeats scan filters"
        first = section.repeated_filters[0]
        assert first.count.status == "measured" and int(first.count.value) >= 2
        counts = [int(row.count.value) for row in section.repeated_filters]
        assert counts == sorted(counts, reverse=True)

    def test_query_totals(self, doc: dict) -> None:
        totals = read_query_totals(doc)
        assert totals.rows_scanned == doc["cumulative_rows_scanned"]
        assert totals.peak_buffer_bytes == doc["system_peak_buffer_memory"]
        assert totals.latency_s == doc["latency"]


class TestRecordedDuckdb20:
    """Real DuckDB 2.0.1 output (M0): root ``operator`` list; nodes carry
    ``name``/``type``/``timing``/``intermediate_rows``/``rows_scanned``."""

    @pytest.fixture(scope="class")
    def doc(self) -> dict:
        return _load(TRIVIAL_20)

    def test_shape_and_nodes(self, doc: dict) -> None:
        section = analyze(doc)
        assert section.shape == SHAPE_20 == detect_shape(doc)
        assert section.node_count.value == 17
        scan = next(row for row in section.top if row.type == "TABLE_SCAN")
        assert scan.name == "SEQ_SCAN"
        assert scan.rows_scanned.status == "measured" and scan.cpu_ms.status == "unavailable"
        assert all(row.cpu_share.status == "measured" for row in section.families if row.nodes.value)

    def test_own_times_add_up_to_the_query_cpu_time(self, doc: dict) -> None:
        nodes: list[dict] = []
        for root in doc["operator"]:
            _nodes(root, nodes)
        assert sum(float(node["timing"]) for node in nodes) == pytest.approx(doc["query"]["cpu_time"], rel=1e-9)
        totals = read_query_totals(doc)
        assert totals.latency_s == doc["query"]["total_time"]
        assert totals.rows_scanned == doc["query"]["total_rows_scanned"]
        assert totals.peak_buffer_bytes == doc["system"]["peak_buffer_memory"]


class TestRefusals:
    def test_a_document_of_neither_shape_is_refused_naming_the_keys(self) -> None:
        with pytest.raises(UnsupportedProfileError, match=r"keys found: \['a', 'plan'\]") as caught:
            analyze({"plan": {}, "a": 1})
        assert "neither the DuckDB 1.5 shape" in str(caught.value)

    def test_not_an_object(self) -> None:
        with pytest.raises(UnsupportedProfileError, match="keys found: none"):
            detect_shape([1])  # type: ignore[arg-type]

    def test_a_node_without_the_shape_keys(self) -> None:
        with pytest.raises(UnsupportedProfileError, match="'operator_type' and 'operator_timing' are required"):
            analyze({"children": [{"operator_name": "X"}], "latency": 1, "cpu_time": 1})
        with pytest.raises(UnsupportedProfileError, match="'type' and 'timing' are required"):
            analyze({"operator": [{"name": "X"}]})

    def test_a_non_numeric_timing(self) -> None:
        with pytest.raises(UnsupportedProfileError, match="not a number"):
            analyze({"operator": [{"name": "X", "type": "PROJECTION", "timing": "fast"}]})


def test_family_table() -> None:
    assert family_of("SEQ_SCAN") == "scan"
    assert family_of("TABLE_SCAN") == "scan"
    assert family_of("LEFT_DELIM_JOIN") == "delim join"
    assert family_of("HASH_JOIN") == "join"
    assert family_of("HASH_GROUP_BY") == "aggregation"
    assert family_of("WINDOW") == "window"
    assert family_of("FILTER") == "filter"
    assert family_of("PROJECTION") == "projection"
    assert family_of("CTE") == "cte"
    assert family_of("INOUT_FUNCTION") == "udf"
    assert family_of("EXPLAIN_ANALYZE") == "other"


def _node(kind: str, timing: float, card: int, children: list[dict] | None = None) -> dict:
    node: dict = {"operator_name": kind, "operator_type": kind, "operator_timing": timing, "cpu_time": timing, "operator_cardinality": card}
    if children:
        node["children"] = children
    return node


def test_fanout_and_untimed_nodes_on_a_built_document() -> None:
    """A join producing 4x the rows its children have is listed; one producing
    fewer is not; a node without a timing makes no share, not a zero share."""
    doc = {
        "latency": 0.01,
        "cpu_time": 0.03,
        "children": [
            _node("HASH_JOIN", 0.02, 400, [_node("SEQ_SCAN", 0.01, 50), _node("SEQ_SCAN", 0.0, 50)]),
            _node("HASH_JOIN", None, 10, [_node("SEQ_SCAN", 0.0, 40), _node("SEQ_SCAN", 0.0, 40)]),
        ],
    }
    section = analyze(doc)
    assert [(row.type, row.ratio.value) for row in section.fanout] == [("HASH_JOIN", 4.0)]
    other = next(row for row in section.families if row.family == "other")
    assert other.nodes.status == "measured" and other.thread_ms.status == "unavailable"


def test_a_document_without_any_time_has_no_zero_share() -> None:
    doc = {"latency": 0.0, "cpu_time": 0.0, "children": [_node("SEQ_SCAN", 0.0, 0)]}
    section = analyze(doc)
    assert all(row.cpu_share.status == "unavailable" for row in section.families)


def test_a_nested_with_is_excluded_from_the_enclosing_cte_and_pinned_as_such() -> None:
    """REV-005 (disclosed in ``PlanCte``): a ``WITH`` inside a CTE body makes the inner CTE a
    child ``CTE`` node of the outer one, and the outer CTE's subtree time excludes the inner
    body. Not reachable from the translator's flat ``WITH`` list; pinned, not changed."""
    inner = _node("CTE", 0.0325, 0, [_node("SEQ_SCAN", 0.001, 10)])
    inner["extra_info"] = {"CTE Name": "inner", "Table Index": 1}
    outer_body = _node("SEQ_SCAN", 0.0104, 10)
    outer = _node("CTE", 0.0, 10, [outer_body, inner])
    outer["extra_info"] = {"CTE Name": "outer", "Table Index": 0}
    doc = {"latency": 0.043, "cpu_time": 0.043, "children": [outer]}
    ctes = {c.name: c for c in plan_ctes(doc)}
    assert set(ctes) == {"outer", "inner"}
    # the outer CTE: its own time (0) and its body, NOT the inner CTE's body
    assert ctes["outer"].subtree_ms == pytest.approx(10.4)
    assert ctes["inner"].subtree_ms == pytest.approx(32.5 + 1.0)
