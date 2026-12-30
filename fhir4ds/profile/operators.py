"""DuckDB ``EXPLAIN ANALYZE`` JSON -> operator rows, families, repeated
predicates and fanout (plan 5.4, "Operator metrics").

Two shapes are read, and a document of neither raises
:class:`UnsupportedProfileError` naming the keys it found; the operator
section is never an empty success.

DuckDB 1.5 (measured on 1.5.6): the document root holds the query-level totals
(``latency``, ``cpu_time``, ...) and an ``operator`` tree under ``children``; a node has
``operator_name``, ``operator_type``, ``operator_timing`` (the node's OWN
thread-summed time: the sum over all nodes equals the root ``cpu_time``),
``cpu_time`` (the node's thread-summed cpu INCLUDING its children: 484 of 484
inner nodes of the recorded CMS50 plan are >= the sum of their children's),
``operator_cardinality``, ``operator_rows_scanned``, ``extra_info`` and
``children``.

DuckDB 2.0 (measured on 2.0.1, M0): the document has ``io``, ``operator`` (a
list of root trees), ``optimizer``, ``physical_planner``, ``planner``,
``query`` and ``system``. A node has ``name`` (e.g. ``SEQ_SCAN``), ``type``
(e.g. ``TABLE_SCAN``), ``timing``, ``intermediate_rows``, ``rows_scanned``,
``intermediate_size_bytes``, ``extra_info`` and ``children`` (absent on a
leaf). Node ``timing`` is the node's own thread time: over the recorded
2.0.1 fixture it adds up to ``query.cpu_time`` exactly, so family shares are
taken of it on both shapes.

Both are read here without DuckDB (INV-7).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field

from .schema import (
    MEASURED,
    TIMING_NOTE,
    FamilyRow,
    FanoutRow,
    JsonObject,
    JsonValue,
    Metric,
    OperatorRow,
    OperatorSection,
    RepeatedFilter,
    unavailable,
)

__all__ = [
    "SHAPE_15",
    "SHAPE_20",
    "FAMILIES",
    "TOP_LIMIT",
    "UnsupportedProfileError",
    "QueryTotals",
    "detect_shape",
    "read_query_totals",
    "PlanCte",
    "plan_ctes",
    "total_own_time_ms",
    "analyze",
    "family_of",
]

SHAPE_15 = "duckdb-1.5"
SHAPE_20 = "duckdb-2.0"

#: The families of plan 5.4, in the order every table shows them.
FAMILIES = (
    "scan",
    "join",
    "delim join",
    "filter",
    "aggregation",
    "window",
    "projection",
    "udf",
    "cte",
    "other",
)

TOP_LIMIT = 15

_SOURCE_15 = "EXPLAIN ANALYZE JSON node (DuckDB 1.5 shape)"
_SOURCE_20 = "EXPLAIN ANALYZE JSON node (DuckDB 2.0 shape)"
_NO_CPU_20 = "the DuckDB 2.0 profile JSON has no per-node cpu_time (own time is exclusive_ms)"
_CPU_SHARE_SOURCE = "share of the node own times, which add up to the query cpu_time"
_FILTER_KEYS = ("Filters", "Dynamic Filters", "Expression")


class UnsupportedProfileError(ValueError):
    """The profile JSON is neither the DuckDB 1.5 nor the 2.0 shape."""


@dataclass(frozen=True)
class QueryTotals:
    """Query-level figures of the profile JSON (``None`` where the shape has none)."""

    latency_s: float | None
    cpu_s: float | None
    rows_scanned: int | None
    peak_buffer_bytes: int | None
    peak_temp_dir_bytes: int | None
    total_allocated_bytes: int | None


@dataclass
class _Node:
    name: str
    type: str
    timing: float | None
    cpu: float | None
    cardinality: int | None
    rows_scanned: int | None
    extra: JsonObject
    depth: int
    children: list[_Node] = field(default_factory=list)


def detect_shape(doc: Mapping[str, JsonValue]) -> str:
    """``duckdb-1.5`` or ``duckdb-2.0``; anything else is refused by name."""
    if not isinstance(doc, dict):
        raise UnsupportedProfileError(
            f"the profile JSON is not an object (it is {type(doc).__name__}); keys found: none"
        )
    keys = sorted(str(k) for k in doc)
    if isinstance(doc.get("operator"), list) and doc["operator"]:
        return SHAPE_20
    if "children" in doc and "latency" in doc and "cpu_time" in doc:
        return SHAPE_15
    raise UnsupportedProfileError(
        "the profile JSON is neither the DuckDB 1.5 shape (root node with 'children', 'latency' "
        f"and 'cpu_time') nor the DuckDB 2.0 shape (an 'operator' list); keys found: {keys}"
    )


def _number(node: Mapping[str, JsonValue], key: str, where: str) -> float | None:
    value = node.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UnsupportedProfileError(f"{where}: '{key}' is {value!r}, not a number")
    return float(value)


def _extra(node: Mapping[str, JsonValue], where: str) -> JsonObject:
    extra = node.get("extra_info")
    if extra is None or extra == {}:
        return {}
    if not isinstance(extra, dict):
        raise UnsupportedProfileError(
            f"{where}: 'extra_info' is {type(extra).__name__}, not an object"
        )
    return extra


def _read_15(node: Mapping[str, JsonValue], depth: int, out: list[_Node]) -> _Node:
    """The node, appended to ``out`` before its subtree (pre-order)."""
    if "operator_type" not in node or "operator_timing" not in node:
        raise UnsupportedProfileError(
            f"a node at depth {depth} of the DuckDB 1.5 shape has keys {sorted(str(k) for k in node)}; "
            "'operator_type' and 'operator_timing' are required"
        )
    current = _Node(
        name=str(node.get("operator_name")),
        type=str(node.get("operator_type")),
        timing=_number(node, "operator_timing", "node"),
        cpu=_number(node, "cpu_time", "node"),
        cardinality=node.get("operator_cardinality"),
        rows_scanned=node.get("operator_rows_scanned"),
        extra=_extra(node, "node"),
        depth=depth,
    )
    out.append(current)
    current.children = [_read_15(child, depth + 1, out) for child in node.get("children") or []]
    return current


def _read_20(node: Mapping[str, JsonValue], depth: int, out: list[_Node]) -> _Node:
    if "type" not in node or "timing" not in node:
        raise UnsupportedProfileError(
            f"a node at depth {depth} of the DuckDB 2.0 shape has keys {sorted(str(k) for k in node)}; "
            "'type' and 'timing' are required"
        )
    current = _Node(
        name=str(node.get("name")),
        type=str(node.get("type")),
        timing=_number(node, "timing", "node"),
        cpu=None,
        cardinality=node.get("intermediate_rows"),
        rows_scanned=node.get("rows_scanned"),
        extra=_extra(node, "node"),
        depth=depth,
    )
    out.append(current)
    current.children = [_read_20(child, depth + 1, out) for child in node.get("children", [])]
    return current


def _flatten(doc: Mapping[str, JsonValue], shape: str) -> list[_Node]:
    nodes: list[_Node] = []
    if shape == SHAPE_15:
        # The document root holds the query-level totals and has no operator name; the
        # operators are its children (the recorded CMS50 plan: 672 nodes under the root).
        for root in doc.get("children", []):
            _read_15(root, 0, nodes)
    else:
        for root in doc["operator"]:
            _read_20(root, 0, nodes)
    return nodes


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def read_query_totals(doc: Mapping[str, JsonValue]) -> QueryTotals:
    """Latency, cpu, rows scanned and memory of the whole statement."""
    shape = detect_shape(doc)
    if shape == SHAPE_15:
        query, system = doc, doc
        latency_key, cpu_key, rows_key = "latency", "cpu_time", "cumulative_rows_scanned"
        peak_key, temp_key, alloc_key = (
            "system_peak_buffer_memory",
            "system_peak_temp_dir_size",
            "total_memory_allocated",
        )
    else:
        query = doc.get("query") if isinstance(doc.get("query"), dict) else {}
        system = doc.get("system") if isinstance(doc.get("system"), dict) else {}
        latency_key, cpu_key, rows_key = "total_time", "cpu_time", "total_rows_scanned"
        peak_key, temp_key, alloc_key = (
            "peak_buffer_memory",
            "peak_temp_dir_size",
            "total_memory_allocated",
        )
    return QueryTotals(
        latency_s=_number(query, latency_key, "query"),
        cpu_s=_number(query, cpu_key, "query"),
        rows_scanned=_int_or_none(query.get(rows_key)),
        peak_buffer_bytes=_int_or_none(system.get(peak_key)),
        peak_temp_dir_bytes=_int_or_none(system.get(temp_key)),
        total_allocated_bytes=_int_or_none(system.get(alloc_key)),
    )


def family_of(operator_type: str) -> str:
    """The family of an ``operator_type`` (``SEQ_SCAN`` arrives as ``TABLE_SCAN``)."""
    t = operator_type.upper()
    if t.endswith("_SCAN"):
        return "scan"
    if "DELIM_JOIN" in t:
        return "delim join"
    if "JOIN" in t:
        return "join"
    if "GROUP_BY" in t or "AGGREGATE" in t or "DISTINCT" in t:
        return "aggregation"
    if "WINDOW" in t:
        return "window"
    if "FILTER" in t:
        return "filter"
    if "PROJECTION" in t:
        return "projection"
    if "CTE" in t:
        return "cte"
    if "FUNCTION" in t or "UDF" in t:
        return "udf"
    return "other"


def _normalize_filter(value: object) -> list[str]:
    items = value if isinstance(value, list) else [value]
    return [
        " ".join(str(item).split())
        for item in items
        if isinstance(item, (str, int, float)) and str(item).strip()
    ]


def _ratio_of(row: FanoutRow) -> float:
    """A fanout row's ratio, an infinite ratio (children produced no rows) last."""
    return float(row.ratio.value) if isinstance(row.ratio.value, (int, float)) else float("inf")


def _extra_text(extra: JsonObject) -> str:
    return json.dumps(extra, sort_keys=True, ensure_ascii=False, default=str)


def analyze(doc: Mapping[str, JsonValue], *, top_limit: int = TOP_LIMIT) -> OperatorSection:
    """The operator section of a profile JSON document."""
    shape = detect_shape(doc)
    nodes = _flatten(doc, shape)
    source = _SOURCE_15 if shape == SHAPE_15 else _SOURCE_20
    for node in nodes:
        node.type = node.type if node.type not in ("", "None") else "unknown"
        node.name = node.name if node.name not in ("", "None") else "unknown"
        node.cardinality = _int_or_none(node.cardinality)
        node.rows_scanned = _int_or_none(node.rows_scanned)
    families = {name: {"timing": 0.0, "nodes": 0, "timed": 0} for name in FAMILIES}
    for node in nodes:
        bucket = families[family_of(node.type)]
        bucket["nodes"] += 1
        if node.timing is not None:
            bucket["timing"] += node.timing
            bucket["timed"] += 1
    total_timing = sum(b["timing"] for b in families.values())
    has_time = total_timing > 0
    no_time = unavailable("the profile JSON records no operator time", source, unit="share")
    family_rows: list[FamilyRow] = []
    for name in FAMILIES:
        bucket = families[name]
        thread = (
            Metric(bucket["timing"] * 1000.0, MEASURED, source, unit="ms")
            if bucket["timed"]
            else unavailable("no operator of this family was timed", source, unit="ms")
        )
        timing_share = (
            Metric(bucket["timing"] / total_timing, MEASURED, source, unit="share")
            if has_time
            else no_time
        )
        # A node's own time is its share of the thread-summed cpu: the own times of
        # all nodes add up to the query cpu_time (measured on 1.5.6 and 2.0.1).
        cpu_share = (
            Metric(bucket["timing"] / total_timing, MEASURED, _CPU_SHARE_SOURCE, unit="share")
            if has_time
            else no_time
        )
        family_rows.append(
            FamilyRow(
                name,
                cpu_share,
                timing_share,
                thread,
                Metric(bucket["nodes"], MEASURED, source + " nodes of this family", unit="nodes"),
            )
        )

    def row_of(node: _Node) -> OperatorRow:
        return OperatorRow(
            name=node.name,
            type=node.type,
            family=family_of(node.type),
            depth=node.depth,
            cardinality=(
                Metric(node.cardinality, MEASURED, source, unit="rows")
                if node.cardinality is not None
                else unavailable("the node reports no cardinality", source, unit="rows")
            ),
            rows_scanned=(
                Metric(node.rows_scanned, MEASURED, source, unit="rows")
                if node.rows_scanned is not None
                else unavailable("the node reports no rows scanned", source, unit="rows")
            ),
            cpu_ms=(
                Metric(
                    node.cpu * 1000.0, MEASURED, source + " cpu_time (includes children)", unit="ms"
                )
                if node.cpu is not None
                else unavailable(
                    _NO_CPU_20
                    if shape == SHAPE_20
                    else "the root node carries no cpu_time of its own",
                    source,
                    unit="ms",
                )
            ),
            exclusive_ms=(
                Metric(
                    node.timing * 1000.0,
                    MEASURED,
                    source + " own time (operator_timing / timing)",
                    unit="ms",
                )
                if node.timing is not None
                else unavailable("the node reports no timing", source, unit="ms")
            ),
            extra_info=_extra_text(node.extra),
        )

    rows = [row_of(node) for node in nodes]
    timed = sorted(
        (r for r in rows if isinstance(r.exclusive_ms.value, (int, float))),
        key=lambda r: (-float(r.exclusive_ms.value), -r.depth, r.type, r.name),  # noqa: E501 - value is a number here
    )
    top = timed[:top_limit]

    counts: dict[str, int] = {}
    for node in nodes:
        for key in _FILTER_KEYS:
            for text in _normalize_filter(node.extra.get(key, [])):
                counts[text] = counts.get(text, 0) + 1
    repeated = [
        RepeatedFilter(
            text,
            Metric(count, MEASURED, "plan nodes whose filter text equals this, whitespace-normalised", unit="nodes"),
        )
        for text, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if count >= 2
    ]

    fanout: list[FanoutRow] = []
    for node in nodes:
        if family_of(node.type) not in ("join", "delim join") or not node.children:
            continue
        if (
            node.cardinality is None
            or node.cardinality == 0
            or any(c.cardinality is None for c in node.children)
        ):
            continue
        child_sum = sum(int(c.cardinality) for c in node.children)
        if child_sum > 0 and node.cardinality < 2 * child_sum:
            continue
        ratio = (
            Metric(
                node.cardinality / child_sum,
                MEASURED,
                "node cardinality / sum of children cardinality",
                unit="x",
            )
            if child_sum > 0
            else unavailable("the children produced no rows", "plan node", unit="x")
        )
        fanout.append(
            FanoutRow(
                name=node.name,
                type=node.type,
                cardinality=Metric(node.cardinality, MEASURED, source, unit="rows"),
                children_cardinality_sum=Metric(child_sum, MEASURED, source, unit="rows"),
                ratio=ratio,
                extra_info=_extra_text(node.extra),
            )
        )
    fanout.sort(key=lambda r: (-_ratio_of(r), r.type, r.name))

    return OperatorSection(
        shape=shape,
        families=family_rows,
        top=top,
        repeated_filters=repeated,
        fanout=fanout,
        node_count=Metric(len(nodes), MEASURED, source, unit="nodes"),
        timing_note=TIMING_NOTE,
    )


# ---------------------------------------------------------------------------
# The plan's CTE nodes (definition and CTE mapping, plan 5.5)
# ---------------------------------------------------------------------------

CTE_SCAN = "CTE_SCAN"
CTE = "CTE"


@dataclass(frozen=True)
class PlanCte:
    """One ``CTE`` node of the plan. ``subtree_ms`` is the thread-summed OWN time
    of the node and of every node under it that is not itself a ``CTE`` node:
    on DuckDB 1.5 the CTE nodes form a nested chain (a CTE node's children are
    its body and the NEXT CTE node, and the final projection sits under the
    last one), so a CTE's subtree is its body only - with one exception: a
    nested ``WITH`` inside a CTE body makes the inner CTE a child ``CTE`` node
    of the outer one, and the outer CTE's time then EXCLUDES the inner CTE's
    body (it lands in the not-attributed share while the outer CTE is still
    ``measured``). The translator emits a flat ``WITH`` list, so no translated
    statement reaches this today; ``tests/test_operators.py`` pins it. ``rows`` its cardinality;
    ``scans`` how many ``CTE_SCAN`` nodes read it. ``cpu_ms`` is the subtree
    time (the 1.5 node ``cpu_time`` includes the chain of later CTEs and is
    not used). ``rows`` is None when no ``CTE_SCAN`` reads the CTE or its
    scans disagree (``scan_rows`` holds what each scan reported).

    Measured on 1.5.6 and 2.0.1 (recorded CMS50 plans): the ``CTE`` node itself
    reports ``operator_cardinality`` 0 whatever it holds (it is the operator
    that registers the result, not the one that produces it), and a body root
    that is a delim join reports 0 too. The rows a CTE holds are therefore read
    from the ``CTE_SCAN`` nodes that read it, never from the ``CTE`` node.
    """

    name: str
    index: str
    cpu_ms: float | None
    rows: int | None
    scan_rows: tuple[int, ...]
    subtree_ms: float
    subtree_size: int
    scans: int


def _body_children(node: _Node) -> list[_Node]:
    return [child for child in node.children if child.type.upper() != CTE]


def _subtree_ms(node: _Node) -> float:
    return (node.timing or 0.0) * 1000.0 + sum(_subtree_ms(child) for child in _body_children(node))


def _subtree_size(node: _Node) -> int:
    return 1 + sum(_subtree_size(child) for child in _body_children(node))


def _cte_name(node: _Node) -> str | None:
    if node.type.upper() != CTE:
        return None
    value = node.extra.get("CTE Name")
    return None if value is None else str(value)


def plan_ctes(doc: Mapping[str, JsonValue]) -> list[PlanCte]:
    """Every ``CTE`` node of the plan in pre-order, with its subtree's own time."""
    shape = detect_shape(doc)
    nodes = _flatten(doc, shape)
    scans: dict[str, list[int]] = {}
    for node in nodes:
        if node.type.upper() == CTE_SCAN and node.cardinality is not None:
            scans.setdefault(str(node.extra.get("CTE Index")), []).append(int(node.cardinality))
    out: list[PlanCte] = []
    for node in nodes:
        name = _cte_name(node)
        if name is None:
            continue
        read = scans.get(str(node.extra.get("Table Index")), [])
        out.append(
            PlanCte(
                name=name,
                index=str(node.extra.get("Table Index")),
                cpu_ms=_subtree_ms(node),
                rows=read[0] if read and len(set(read)) == 1 else None,
                scan_rows=tuple(read),
                subtree_ms=_subtree_ms(node),
                subtree_size=_subtree_size(node),
                scans=len(scans.get(str(node.extra.get("Table Index")), [])),
            )
        )
    return out


def total_own_time_ms(doc: Mapping[str, JsonValue]) -> float:
    """The sum of every node's own thread time (the query ``cpu_time`` on both shapes)."""
    shape = detect_shape(doc)
    return sum((node.timing or 0.0) * 1000.0 for node in _flatten(doc, shape))
