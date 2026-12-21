"""The statement's CTEs and the CQL definition each belongs to (plan 5.5).

Pure analysis (INV-7): the SQL text, the plan's ``CTE`` nodes (as
:func:`fhir4ds.profile.operators.plan_ctes` read them) and the public
``DefinitionMeta`` fields are passed in as plain values; nothing here imports
DuckDB or the translator.

``split_ctes`` cuts the statement's top-level ``WITH`` list into ranges
(``sql[start:end]`` is one CTE, from its name to the closing parenthesis of its
body). INV-8: ``reconstruct`` puts the text back from those ranges and the
gaps between them, and never from anything else.

``map_ctes`` gives every CTE a ``kind`` (``definition``: its name is a
definition; ``retrieve``: ``_rt_…`` or ``<Type>: …``; ``helper``: anything
else) and its ``consumers`` (the CTEs, or the main query, whose text references
it), and every definition an **attribution status**:

``measured``
    the plan has a ``CTE`` node of that name and exactly one consumer reads it.
``shared``
    a ``CTE`` node of that name, but two or more consumers read it, or two or
    more definitions list it in ``source_resource_ctes``.
``estimated``
    no ``CTE`` node of that name (inlined or eliminated); the figures are the
    sum over the source retrieve CTEs the definition lists.
``unavailable``
    none of the above; nothing is guessed.

Every figure is the thread-summed cpu_time of a plan subtree and its SHARE of
the statement's thread-summed time, never wall time (INV-4).
"""

from __future__ import annotations

import dataclasses
import typing as _t

from ._sqlscan import IDENT, cte_entries, tokenize
from .operators import PlanCte
from .schema import (
    ESTIMATED_ATTRIBUTION,
    MEASURED,
    MEASURED_ATTRIBUTION,
    SHARED_ATTRIBUTION,
    UNAVAILABLE_ATTRIBUTION,
    CteRow,
    DefinitionRow,
    Metric,
    unavailable,
)

__all__ = [
    "MAIN_QUERY",
    "KIND_DEFINITION",
    "KIND_RETRIEVE",
    "KIND_HELPER",
    "CteSpan",
    "DefinitionInfo",
    "CteMapping",
    "split_ctes",
    "reconstruct",
    "kind_of",
    "consumers_of",
    "map_ctes",
]

#: The consumer name of the statement's final query (after the ``WITH`` list).
MAIN_QUERY = "<main query>"
KIND_DEFINITION = "definition"
KIND_RETRIEVE = "retrieve"
KIND_HELPER = "helper"
RETRIEVE_PREFIX = "_rt_"

_SOURCE = "EXPLAIN ANALYZE JSON: own time of the CTE node and every node under it (thread-summed)"
_SHARE_SOURCE = "subtree own time / the statement's total own time (thread-summed)"
_ESTIMATED_SOURCE = (
    "sum of the thread-summed own time of the source retrieve CTEs' plan subtrees "
    "(an upper bound of this definition's input cost)"
)
_ESTIMATED_SHARE_SOURCE = (
    "the summed source retrieve subtrees' own time / the statement's total own time (thread-summed)"
)
_BYTES_SOURCE = "len of the CTE's text in the statement (UTF-8)"
#: What ``rows`` counts: the CTE node itself reports 0 on both engines (see
#: ``operators.PlanCte``), so the rows are those a consumer read from it.
_ROWS_SOURCE = (
    "cardinality of every CTE_SCAN node that reads the CTE in the plan (rows a consumer read; "
    "the CTE node itself reports 0)"
)


@dataclasses.dataclass(frozen=True)
class CteSpan:
    name: str
    start: int
    end: int

    def text(self, sql: str) -> str:
        return sql[self.start : self.end]


@dataclasses.dataclass(frozen=True)
class DefinitionInfo:
    """The public ``DefinitionMeta`` fields of one define, as plain values."""

    name: str
    shape: str | None
    cql_type: str | None
    has_resource: bool | None
    source_resource_ctes: tuple[str, ...]
    referenced_definitions: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class CteMapping:
    ctes: list[CteRow]
    definitions: list[DefinitionRow]
    unattributed_cpu_share: Metric
    unattributed_cpu_ms: Metric


def split_ctes(sql: str) -> list[CteSpan]:
    """The statement's own ``WITH`` list as ranges, in order."""
    return [CteSpan(name, start, end) for name, start, end, _body in cte_entries(sql)]


def reconstruct(sql: str, spans: _t.Sequence[CteSpan]) -> str:
    """``sql`` rebuilt from the CTE ranges and the text between them (INV-8).
    Raises when the ranges overlap or run out of order."""
    position = 0
    parts: list[str] = []
    for span in spans:
        if span.start < position or span.end < span.start:
            raise ValueError(f"CTE range {span.name!r} [{span.start}, {span.end}) overlaps or precedes {position}")
        parts.append(sql[position : span.start])
        parts.append(span.text(sql))
        position = span.end
    parts.append(sql[position:])
    return "".join(parts)


def kind_of(name: str, definition_names: _t.Container[str]) -> str:
    if name in definition_names:
        return KIND_DEFINITION
    if name.startswith(RETRIEVE_PREFIX) or (": " in name and name[:1].isupper()):
        return KIND_RETRIEVE
    return KIND_HELPER


def consumers_of(sql: str, spans: _t.Sequence[CteSpan]) -> dict[str, list[str]]:
    """``{CTE name -> [consumers]}``: the OTHER CTEs (then ``MAIN_QUERY`` last)
    whose text references the name as a quoted or bare identifier. Linear in the
    number of tokens; ``reconstruct`` requires ordered ranges, but out-of-order
    or unsorted ``spans`` are matched by position all the same."""
    tokens = tokenize(sql)
    # Tokens and CTE ranges are both ordered by position, so ONE walk over the tokens with a
    # moving range index names every token's owner. (A scan of every token against every range
    # is quadratic in the CTEs: 15 s for 650 CTEs on a 2 MB statement.) Ranges given out of
    # order are sorted by position; a token inside no range has no owner.
    ordered = sorted(spans, key=lambda s: (s.start, s.end))
    owner: list[str | None] = []
    index = 0
    for token in tokens:
        while index < len(ordered) and token.start >= ordered[index].end:
            index += 1
        span = ordered[index] if index < len(ordered) else None
        owner.append(span.name if span is not None and span.start <= token.start else None)
    tail = max((s.end for s in ordered), default=0)
    found: dict[str, list[str]] = {span.name: [] for span in spans}
    names = set(found)
    for token, holder in zip(tokens, owner, strict=True):
        if token.kind != IDENT or token.text not in names or holder == token.text:
            continue
        reader = holder if holder is not None else (MAIN_QUERY if token.start >= tail else None)
        if reader is not None and reader not in found[token.text]:
            found[token.text].append(reader)
    for readers in found.values():
        readers.sort(key=lambda r: (r == MAIN_QUERY, r))
    return found


def _rows_reason(scan_rows: _t.Sequence[int]) -> str:
    if not scan_rows:
        return "no CTE_SCAN node reads this CTE in the plan: the engine reports no row count for it"
    return (
        "the CTE_SCAN nodes that read this CTE report different row counts "
        f"({', '.join(str(r) for r in scan_rows)}): no single figure"
    )


def _plan_index(plan: _t.Sequence[PlanCte]) -> dict[str, list[PlanCte]]:
    index: dict[str, list[PlanCte]] = {}
    for node in plan:
        index.setdefault(node.name, []).append(node)
    return index


def map_ctes(
    sql: str,
    *,
    definitions: _t.Sequence[DefinitionInfo],
    plan: _t.Sequence[PlanCte],
    total_cpu_ms: float | None,
    no_plan_reason: str | None = None,
) -> CteMapping:
    """CTE rows, definition rows and the unattributed share of one statement.

    ``plan`` / ``total_cpu_ms`` are the plan's ``CTE`` nodes and the sum of every
    node's own time; pass ``no_plan_reason`` instead when no plan was taken.
    """
    if not sql:
        raise ValueError("map_ctes needs the statement text")
    if (plan or total_cpu_ms is not None) and no_plan_reason is not None:
        raise ValueError("pass either the plan or the reason there is none")
    spans = split_ctes(sql)
    consumers = consumers_of(sql, spans)
    by_name = _plan_index(plan)
    infos = sorted(definitions, key=lambda d: d.name)
    definition_names = {d.name for d in infos}
    listing: dict[str, int] = {}
    for info in infos:
        for cte in set(info.source_resource_ctes):
            listing[cte] = listing.get(cte, 0) + 1
    has_plan = no_plan_reason is None
    total = total_cpu_ms if has_plan and total_cpu_ms else None

    def subtree_ms(names: _t.Iterable[str]) -> float:
        return sum(node.subtree_ms for name in names for node in by_name.get(name, ()))

    def ms(value: float, source: str) -> Metric:
        return Metric(round(value, 6), MEASURED, source, unit="ms")

    def share(value: float, source: str) -> Metric:
        if not total:
            return unavailable("the plan records no operator time", source, unit="share")
        return Metric(round(value / total, 6), MEASURED, source, unit="share")

    def why() -> str:
        return no_plan_reason if not has_plan else "the plan records no operator time"

    cte_rows: list[CteRow] = []
    for span in spans:
        nodes = by_name.get(span.name, []) if has_plan else []
        text = span.text(sql)
        if nodes:
            cpu = ms(sum(n.subtree_ms for n in nodes), _SOURCE)
            cpu_share = share(float(cpu.value), _SHARE_SOURCE)
            rows = (
                Metric(nodes[0].rows, MEASURED, _ROWS_SOURCE, unit="rows")
                if nodes[0].rows is not None
                else unavailable(_rows_reason(nodes[0].scan_rows), _ROWS_SOURCE, unit="rows")
            )
        else:
            reason = why() if not has_plan else "no CTE node of this name in the plan (inlined or eliminated)"
            cpu = unavailable(reason, _SOURCE, unit="ms")
            cpu_share = unavailable(reason, _SHARE_SOURCE, unit="share")
            rows = unavailable(reason, _ROWS_SOURCE, unit="rows")
        cte_rows.append(
            CteRow(
                name=span.name,
                kind=kind_of(span.name, definition_names),
                start=span.start,
                end=span.end,
                bytes=Metric(len(text.encode("utf-8")), MEASURED, _BYTES_SOURCE, unit="bytes"),
                plan_node=True if nodes else (False if has_plan else None),
                consumers=list(consumers[span.name]),
                cpu_ms=cpu,
                cpu_share=cpu_share,
                rows=rows,
            )
        )
    row_by_name = {row.name: row for row in cte_rows}

    definition_rows: list[DefinitionRow] = []
    measured_subtrees: list[PlanCte] = []
    for info in infos:
        own = row_by_name.get(info.name)
        readers = list(own.consumers) if own else []
        sources = sorted(dict.fromkeys(info.source_resource_ctes))
        status, reason = UNAVAILABLE_ATTRIBUTION, "no CTE of this definition in the statement and no source retrieve CTE"
        cpu = share_metric = rows = None
        if own is not None and own.plan_node:
            listers = listing.get(own.name, 0)
            if len(readers) >= 2:
                status = SHARED_ATTRIBUTION
                reason = f"its CTE is read by {len(readers)} consumers"
            elif listers >= 2:
                status = SHARED_ATTRIBUTION
                reason = f"its CTE is listed as a source by {listers} definitions"
            else:
                status = MEASURED_ATTRIBUTION
                reason = "its CTE has a plan node and one consumer"
                measured_subtrees.extend(by_name.get(own.name, ()))
            cpu, share_metric, rows = own.cpu_ms, own.cpu_share, own.rows
        elif sources:
            if own is not None:
                status = UNAVAILABLE_ATTRIBUTION
                reason = "its CTE is in the statement but has no plan node"
            if all(name in row_by_name and row_by_name[name].plan_node for name in sources):
                status = ESTIMATED_ATTRIBUTION
                reason = (
                    "no CTE of this definition in the plan; the figures sum its source retrieve CTEs "
                    f"({', '.join(sources)}): an upper bound of its input cost"
                )
                value = subtree_ms(sources)
                cpu = ms(value, _ESTIMATED_SOURCE)
                share_metric = share(value, _ESTIMATED_SHARE_SOURCE)
                counts = [row_by_name[n].rows.value for n in sources]
                source_nodes = [node for name in sources for node in by_name.get(name, ())]
                rows = (
                    Metric(sum(int(c) for c in counts), MEASURED, _ESTIMATED_SOURCE, unit="rows")
                    if all(c is not None for c in counts)
                    else unavailable(
                        "a source retrieve CTE has no single row count: "
                        + _rows_reason(source_nodes[0].scan_rows if source_nodes else ()),
                        _ESTIMATED_SOURCE,
                        unit="rows",
                    )
                )
            else:
                status = UNAVAILABLE_ATTRIBUTION
                missing = [n for n in sources if n not in row_by_name]
                reason = (
                    "no CTE of this definition in the plan; "
                    + (
                        f"its source CTEs are not in the statement: {', '.join(missing)}"
                        if missing
                        else "its source retrieve CTEs have no plan node"
                    )
                )
        if cpu is None:
            cpu = unavailable(reason, _SOURCE, unit="ms")
            share_metric = unavailable(reason, _SHARE_SOURCE, unit="share")
            rows = unavailable(reason, _ROWS_SOURCE, unit="rows")
        definition_rows.append(
            DefinitionRow(
                name=info.name,
                shape=info.shape,
                cql_type=info.cql_type,
                has_resource=info.has_resource,
                source_resource_ctes=sources,
                referenced_definitions=sorted(dict.fromkeys(info.referenced_definitions)),
                ctes=[own.name] if own else [],
                consumers=readers,
                attribution_status=status,
                reason=reason,
                cpu_ms=cpu,
                cpu_share=share_metric,
                rows=rows,
                bytes=own.bytes if own else unavailable("no CTE of this definition in the statement", _BYTES_SOURCE, unit="bytes"),
            )
        )

    if has_plan and total:
        # A measured CTE never lies inside another (the statement's WITH list is flat), so
        # the subtrees are disjoint and the rest of the statement is the complement.
        unattributed_ms = max(total - sum(node.subtree_ms for node in measured_subtrees), 0.0)
        outside = _SHARE_SOURCE + ", outside every 'measured' CTE subtree"
        unattributed_ms_metric = Metric(round(unattributed_ms, 6), MEASURED, outside, unit="ms")
        unattributed = Metric(round(unattributed_ms / total, 6), MEASURED, outside, unit="share")
    else:
        unattributed = unavailable(why(), _SHARE_SOURCE, unit="share")
        unattributed_ms_metric = unavailable(why(), _SOURCE, unit="ms")
    return CteMapping(cte_rows, definition_rows, unattributed, unattributed_ms_metric)
