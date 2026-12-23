"""The CTE scanner and the definition attribution (plan 5.5; INV-8, INV-4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fhir4ds.profile.ctemap import (
    MAIN_QUERY,
    CteMapping,
    CteSpan,
    DefinitionInfo,
    consumers_of,
    kind_of,
    map_ctes,
    reconstruct,
    split_ctes,
)
from fhir4ds.profile.operators import PlanCte, plan_ctes, total_own_time_ms
from fhir4ds.profile.schema import ATTRIBUTION_STATUSES, MEASURED, UNAVAILABLE

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# A statement whose CTE names and bodies contain "AS (", commas and quotes inside strings.
SQL = (
    "WITH \"A (x)\" AS (SELECT 'AS ( NOT a cte' AS s, 1 AS v),\n"
    '  "B" AS MATERIALIZED (SELECT v FROM "A (x)" WHERE s = \'"C" AS (\'),\n'
    '  "C" AS (SELECT (SELECT 2) AS n FROM "A (x)"), _rt_Obs AS (SELECT 3), "Obs: VS" AS (SELECT 4)\n'
    'SELECT * FROM "B", "C" -- trailing\n'
)
NAMES = ["A (x)", "B", "C", "_rt_Obs", "Obs: VS"]
TOTAL = 10.0


def _node(name: str, index: int, own: float, rows: int | None = 1, body: float = 0.0) -> PlanCte:
    return PlanCte(name, str(index), own + body, rows, (rows,) if rows is not None else (), own + body, 1 + bool(body), 1 if rows is not None else 0)


def _definitions() -> list[DefinitionInfo]:
    return [
        DefinitionInfo("A (x)", "PATIENT_SCALAR", "Boolean", False, (), ()),
        DefinitionInfo("B", "PATIENT_SCALAR", "Boolean", False, ("A (x)",), ()),
        DefinitionInfo("C", "PATIENT_SCALAR", "Integer", False, ("A (x)", "_rt_Obs"), ()),
        DefinitionInfo("Inlined", "PATIENT_SCALAR", "Boolean", False, ("_rt_Obs", "Obs: VS"), ("B",)),
        DefinitionInfo("Orphan", "PATIENT_SCALAR", "Boolean", False, ("Nope",), ()),
        DefinitionInfo("NoSource", None, "Any", None, (), ()),
    ]


def _mapping(plan: list[PlanCte], total: float | None = TOTAL, reason: str | None = None) -> CteMapping:
    return map_ctes(SQL, definitions=_definitions(), plan=plan, total_cpu_ms=total, no_plan_reason=reason)


# -- the scanner (INV-8) ---------------------------------------------------------------


def test_the_ranges_reconstruct_the_statement() -> None:
    spans = split_ctes(SQL)
    assert [s.name for s in spans] == NAMES
    assert reconstruct(SQL, spans) == SQL
    for span in spans:
        text = span.text(SQL)
        assert (text.startswith('"' + span.name + '"') or text.startswith(span.name)) and text.endswith(")")
        assert " AS " in text
    # "AS (" inside a string, inside the body of another CTE, and a nested subquery are not CTEs.
    positions = [s.start for s in spans]
    assert positions == sorted(positions)
    assert "'AS ( NOT a cte'" in spans[0].text(SQL)


def test_reconstruct_refuses_overlapping_ranges() -> None:
    with pytest.raises(ValueError, match="overlaps"):
        reconstruct(SQL, [CteSpan("x", 10, 40), CteSpan("y", 20, 50)])
    with pytest.raises(ValueError, match="overlaps"):
        reconstruct(SQL, [CteSpan("x", 10, 5)])


def test_a_statement_without_a_with_list_has_no_ctes() -> None:
    sql = "SELECT 1 AS (x)"  # not valid SQL, but the scanner must not see a CTE in it
    assert split_ctes(sql) == [] and reconstruct(sql, []) == sql
    assert split_ctes("SELECT * FROM t WHERE s = 'WITH a AS ('") == []


def test_kinds_and_consumers() -> None:
    spans = split_ctes(SQL)
    by_name = {s.name: s for s in spans}
    assert [kind_of(n, {"A (x)", "B", "C"}) for n in NAMES] == [
        "definition", "definition", "definition", "retrieve", "retrieve",
    ]
    assert kind_of("_patients", set()) == "helper" and kind_of("_fn_x", set()) == "helper"
    consumers = consumers_of(SQL, spans)
    # "A (x)" is read by B and by C; a mention inside a string is not a read.
    assert consumers == {
        "A (x)": ["B", "C"],
        "B": [MAIN_QUERY],
        "C": [MAIN_QUERY],
        "_rt_Obs": [],
        "Obs: VS": [],
    }
    assert by_name["B"].text(SQL).count('"A (x)"') == 1


# -- the attribution statuses ----------------------------------------------------------


def test_measured_shared_estimated_and_unavailable_are_each_reached() -> None:
    plan = [
        _node("A (x)", 0, 1.0, rows=5, body=1.0),
        _node("B", 1, 2.0, rows=2),
        _node("_rt_Obs", 2, 0.5, rows=7, body=0.5),
    ]
    mapping = _mapping(plan)
    rows = {d.name: d for d in mapping.definitions}
    assert set(rows) == {"A (x)", "B", "C", "Inlined", "Orphan", "NoSource"}
    assert {d.attribution_status for d in mapping.definitions} == set(ATTRIBUTION_STATUSES)

    a, b = rows["A (x)"], rows["B"]
    assert a.attribution_status == "shared" and "2 consumers" in a.reason
    assert a.ctes == ["A (x)"] and a.consumers == ["B", "C"]
    assert b.attribution_status == "measured" and b.cpu_ms.value == 2.0 and b.cpu_share.value == pytest.approx(0.2)
    assert b.rows.value == 2 and b.bytes.status == MEASURED

    c = rows["C"]
    assert c.attribution_status == "estimated" and "upper bound" in c.reason
    # "A (x)" subtree 2.0 (own 1.0 + body 1.0) + "_rt_Obs" subtree 1.0
    assert c.cpu_ms.value == pytest.approx(3.0) and c.cpu_share.value == pytest.approx(0.30)
    # 5 + 7: a sum, not a count; its CTE is in the statement (bytes known) but has no plan node
    assert c.rows.value == 12 and c.bytes.status == MEASURED
    assert c.source_resource_ctes == ["A (x)", "_rt_Obs"] and c.referenced_definitions == []

    assert rows["Inlined"].attribution_status == "unavailable" and "no plan node" in rows["Inlined"].reason
    assert rows["Orphan"].attribution_status == "unavailable" and "Nope" in rows["Orphan"].reason
    assert rows["NoSource"].attribution_status == "unavailable"
    for row in (rows["Inlined"], rows["Orphan"], rows["NoSource"]):
        assert row.cpu_ms.status == UNAVAILABLE and row.cpu_ms.value is None and row.cpu_share.value is None
        assert row.rows.status == UNAVAILABLE and row.bytes.status == UNAVAILABLE


def test_a_cte_listed_by_two_definitions_is_shared() -> None:
    sql = 'WITH "Pop" AS (SELECT 1), "Other" AS (SELECT 2) SELECT * FROM "Pop"'
    plan = [_node("Pop", 0, 1.0), _node("Other", 1, 1.0)]
    infos = [
        DefinitionInfo("Pop", "PATIENT_SCALAR", "Boolean", False, (), ()),
        DefinitionInfo("Other", "PATIENT_SCALAR", "Boolean", False, ("Pop",), ()),
        DefinitionInfo("Third", "PATIENT_SCALAR", "Boolean", False, ("Pop",), ()),
    ]
    rows = {d.name: d for d in map_ctes(sql, definitions=infos, plan=plan, total_cpu_ms=4.0).definitions}
    row = rows["Pop"]
    assert rows["Other"].attribution_status == "measured"
    assert row.attribution_status == "shared" and "listed as a source by 2 definitions" in row.reason


def test_the_unattributed_share_is_the_complement_of_the_measured_ctes() -> None:
    plan = [_node("A (x)", 0, 1.0), _node("B", 1, 2.0), _node("_rt_Obs", 2, 0.5)]
    mapping = _mapping(plan)
    measured = [d for d in mapping.definitions if d.attribution_status == "measured"]
    assert [d.name for d in measured] == ["B"]
    assert mapping.unattributed_cpu_share.value == pytest.approx(1.0 - 2.0 / TOTAL)
    assert mapping.unattributed_cpu_share.status == MEASURED
    # No definition CTE with one consumer: everything measured lies outside the definitions.
    only_shared = _mapping([_node("A (x)", 0, 1.0)])
    assert only_shared.unattributed_cpu_share.value == 1.0
    # a shared CTE is never counted as attributed to one definition
    both = _mapping([_node("A (x)", 0, 1.0), _node("B", 1, 2.0)])
    assert both.unattributed_cpu_share.value == pytest.approx(0.8)


def test_without_a_plan_nothing_is_guessed() -> None:
    mapping = _mapping([], total=None, reason="repeats=0: the profile stage is not run in this mode")
    for row in mapping.definitions:
        assert row.attribution_status == "unavailable"
        assert row.cpu_ms.status == UNAVAILABLE and row.bytes.status in (MEASURED, UNAVAILABLE)
    assert all(c.plan_node is None and c.cpu_ms.status == UNAVAILABLE for c in mapping.ctes)
    assert mapping.unattributed_cpu_share.status == UNAVAILABLE
    assert "repeats=0" in mapping.unattributed_cpu_share.reason
    with pytest.raises(ValueError, match="either the plan"):
        _mapping([], TOTAL, "a reason")


def test_no_operator_time_makes_shares_unavailable() -> None:
    mapping = _mapping([_node("B", 1, 2.0)], total=0.0)
    row = next(d for d in mapping.definitions if d.name == "B")
    assert row.attribution_status == "measured" and row.cpu_ms.value == 2.0
    assert row.cpu_share.status == UNAVAILABLE


# -- the recorded plan: a CTE's subtree is its body, not the chain of later CTEs ---------


def test_the_recorded_plan_ctes_exclude_the_chain_of_later_ctes() -> None:
    """DuckDB 1.5 nests the CTE nodes: each CTE node's children are its body and
    the NEXT CTE node (measured on the recorded CMS50 plan, 31 nested CTE nodes)."""
    doc = json.loads((FIXTURES / "CMS50_explain_analyze_duckdb-1.5.6.json").read_text())
    ctes = plan_ctes(doc)
    assert len(ctes) == 31
    total = total_own_time_ms(doc)
    assert total == pytest.approx(doc["cpu_time"] * 1000.0)
    # The first CTE node's own cpu_time covers the whole chain (the statement total)...
    assert ctes[0].cpu_ms < total and ctes[0].cpu_ms < doc["children"][0]["cpu_time"] * 1000.0
    # ...and the bodies are disjoint parts of the statement.
    assert sum(c.subtree_ms for c in ctes) <= total * 1.001
    assert ctes[0].subtree_size >= 1 and all(c.index != "" for c in ctes)


def _cte_nodes(doc: dict) -> list[dict]:
    stack = list(doc.get("children", doc.get("operator", [])))
    out: list[dict] = []
    while stack:
        node = stack.pop()
        stack.extend(node.get("children", []))
        if node.get("operator_type") == "CTE" or node.get("type") == "CTE":
            out.append(node)
    return out


def _scan_cards(node: dict, out: dict[str, list[int | None]], shape: str) -> None:
    kind = node.get("operator_type") if shape == "duckdb-1.5" else node.get("type")
    if kind == "CTE_SCAN":
        out.setdefault(str(node["extra_info"].get("CTE Index")), []).append(
            node.get("operator_cardinality") if shape == "duckdb-1.5" else node.get("intermediate_rows")
        )
    for child in node.get("children", []):
        _scan_cards(child, out, shape)


@pytest.mark.parametrize("fixture, shape", [
    ("CMS50_explain_analyze_duckdb-1.5.6.json", "duckdb-1.5"),
    ("CMS50_explain_analyze_duckdb-2.0.1.json", "duckdb-2.0"),
])
def test_cte_rows_are_what_consumers_read_not_the_cte_node(fixture: str, shape: str) -> None:
    """On both engines the ``CTE`` node itself reports 0 rows whatever it holds
    (recorded CMS50 plans, 31 CTE nodes each); a body root that is a delim join
    also reports 0. The row count of a CTE is therefore the cardinality of the
    ``CTE_SCAN`` nodes that read it (AMUX-312 M3 fix)."""
    doc = json.loads((FIXTURES / fixture).read_text())
    cards: dict[str, list[int | None]] = {}
    for root in doc.get("children", doc.get("operator", [])):
        _scan_cards(root, cards, shape)
    ctes = plan_ctes(doc)
    assert len(ctes) == 31
    # A CTE that holds nothing reads 0 on every scan and has an empty body root: a measurement.
    def body_root(node: dict) -> dict | None:
        kind = "operator_type" if shape == "duckdb-1.5" else "type"
        body = [c for c in node.get("children", []) if c.get(kind) != "CTE"]
        return body[0] if body else None

    empty: set[str] = set()
    for root in doc.get("children", doc.get("operator", [])):
        stack = [root]
        while stack:
            node = stack.pop()
            stack.extend(node.get("children", []))
            if node.get("operator_type") == "CTE" or node.get("type") == "CTE":
                top = body_root(node)
                if top is not None and "DELIM" not in (top.get("operator_type") or top.get("type")):
                    card = top.get("operator_cardinality", top.get("intermediate_rows"))
                    if card == 0:
                        empty.add(node["extra_info"]["CTE Name"])
    assert {c.name for c in ctes if c.rows == 0} == empty == {
        "Encounter: Behavioral/Neuropsych Assessment", "Encounter: Psych Visit Diagnostic Evaluation", "Encounter",
    }
    for cte in ctes:
        node = next(n for n in _cte_nodes(doc) if n["extra_info"].get("CTE Name") == cte.name)
        top = body_root(node)
        if top is not None and "DELIM" not in (top.get("operator_type") or top.get("type")):
            assert cte.rows == top.get("operator_cardinality", top.get("intermediate_rows")), cte.name
    by_name = {c.name: c for c in ctes}
    assert by_name["_patients"].rows == 33
    assert by_name["_rt_Encounter"].rows == 25
    assert by_name["Initial Population"].rows == 33
    # every figure equals the scans' cardinality, and every scan of one CTE agrees
    for cte in ctes:
        counts = cards.get(cte.index)
        assert counts, cte.name
        assert set(counts) == {cte.rows}, (cte.name, counts)


def test_cte_rows_without_a_scan_or_with_disagreeing_scans_is_unavailable() -> None:
    def scan(index: str, card: int) -> dict:
        return {"operator_name": "CTE_SCAN", "operator_type": "CTE_SCAN", "operator_timing": 0.0,
                "cpu_time": 0.0, "operator_cardinality": card, "extra_info": {"CTE Index": index}}

    def cte(name: str, index: str, body: list[dict]) -> dict:
        return {"operator_name": "CTE", "operator_type": "CTE", "operator_timing": 0.0, "cpu_time": 0.0,
                "operator_cardinality": 0, "extra_info": {"CTE Name": name, "Table Index": index},
                "children": body}

    doc = {"latency": 0.0, "cpu_time": 0.0, "children": [
        cte("Read", "0", [scan("0", 4), scan("0", 4)]),
        cte("Skewed", "1", [scan("1", 4), scan("1", 9)]),
        cte("Unread", "2", [{"operator_name": "PROJECTION", "operator_type": "PROJECTION",
                            "operator_timing": 0.0, "cpu_time": 0.0, "operator_cardinality": 7}]),
    ]}
    rows = {c.name: c.rows for c in plan_ctes(doc)}
    assert rows["Read"] == 4
    assert rows["Skewed"] is None
    assert rows["Unread"] is None


# -- REV-007: consumers_of is linear in the tokens ----------------------------------------


def _reference_consumers(sql: str, spans: list[CteSpan]) -> dict[str, list[str]]:
    """The definition of "consumer", written as the straightforward quadratic scan every
    token against every CTE range. The optimised function must equal it."""
    from fhir4ds.profile._sqlscan import IDENT, tokenize

    tokens = tokenize(sql)
    owner = [next((s.name for s in spans if s.start <= t.start < s.end), None) for t in tokens]
    tail = spans[-1].end if spans else 0
    found: dict[str, list[str]] = {s.name: [] for s in spans}
    for token, holder in zip(tokens, owner, strict=True):
        if token.kind != IDENT or token.text not in found or holder == token.text:
            continue
        reader = holder if holder is not None else (MAIN_QUERY if token.start >= tail else None)
        if reader is not None and reader not in found[token.text]:
            found[token.text].append(reader)
    for readers in found.values():
        readers.sort(key=lambda r: (r == MAIN_QUERY, r))
    return found


def _wide_statement(ctes: int, target_bytes: int) -> str:
    """``ctes`` top-level CTEs (each reading the two before it) and a main query of short
    tokens adding up to about ``target_bytes`` (about 450 tokens per KB), so a scan
    that is quadratic in the CTEs shows."""
    columns = ", ".join(f"{k} AS c{k}" for k in range(40))
    line = f"SELECT {columns}, 'literal text that takes space' AS t UNION ALL SELECT {columns}, 'x' AS t\n"
    parts = []
    for i in range(ctes):
        readers = [f'"cte_{j}"' for j in (i - 1, i - 2) if j >= 0]
        reads = (" FROM " + ", ".join(readers)) if readers else " FROM (SELECT 1 AS v)"
        parts.append(f'"cte_{i}" AS (SELECT v{reads})')
    head = "WITH " + ",\n".join(parts) + "\n"
    body = 'SELECT count(*) FROM "cte_0", (\n' + line * 4 + ") AS _wide\n"
    while len(head) + len(body) < target_bytes:
        body = body.replace(") AS _wide", line * 8 + ") AS _wide", 1)
    return head + body


def test_consumers_of_is_linear_on_a_wide_statement() -> None:
    """The work grows with the token count, not with tokens x CTEs.

    The old scan compared every token with every CTE: 12 s for 650 CTEs on 2 MB against
    2 s for 65 CTEs on 200 KB, a ratio near 100 for ten times the input. One pass over the
    tokens gives a ratio near 10. The ratio of CPU times is used, not a wall-clock bound:
    it does not depend on what else the machine is doing (a 12-way sweep, a slow CI
    runner), so the test cannot go red because the host was busy. PR #124 review, REV-007.
    """
    import time

    def cpu_seconds(ctes: int, target_bytes: int) -> tuple[float, dict[str, list[str]]]:
        sql = _wide_statement(ctes, target_bytes)
        spans = split_ctes(sql)
        assert len(spans) == ctes
        start = time.process_time()
        found = consumers_of(sql, spans)
        return time.process_time() - start, found

    small_seconds, _ = cpu_seconds(65, 200_000)
    big_seconds, found = cpu_seconds(650, 2_000_000)
    assert found["cte_0"] == ["cte_1", "cte_2", MAIN_QUERY] and found["cte_649"] == []
    assert found["cte_300"] == ["cte_301", "cte_302"]
    ratio = big_seconds / small_seconds
    # Measured: 11.7 for the one-pass implementation, 69.5 for a tokens x CTEs scan.
    assert ratio < 30, f"ten times the input took {ratio:.0f} times the CPU time: not linear"


def test_consumers_of_equals_the_reference_scan_on_kinds_of_statements() -> None:
    spans = split_ctes(SQL)
    assert consumers_of(SQL, spans) == _reference_consumers(SQL, spans)
    middle = "WITH \"a\" AS (SELECT 1), \"b\" AS (SELECT x FROM \"a\"), \"a\" AS (SELECT 2)\nSELECT * FROM \"a\", \"b\""
    assert consumers_of(middle, split_ctes(middle)) == _reference_consumers(middle, split_ctes(middle))
    # ranges given out of order are matched by position, as before
    unordered = [split_ctes(middle)[1], split_ctes(middle)[0], split_ctes(middle)[2]]
    assert consumers_of(middle, unordered) == _reference_consumers(middle, unordered)
    assert consumers_of("SELECT 1", []) == {}
