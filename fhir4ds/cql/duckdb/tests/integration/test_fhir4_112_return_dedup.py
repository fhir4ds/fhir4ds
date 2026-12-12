"""FHIR4-112 — a plain `return` de-duplicates, for EVERY query define.

CQL 1.5 §Query: ``return all`` keeps duplicates, while plain ``return`` and
``return distinct`` eliminate them.  Only the EXPLICIT spelling worked for a
definition whose body is a query:

    define "D": from ({3, 1, 3, 2}) D return D     -- answered [3,1,3,2]

``_return_clause_is_distinct`` honours the implicit default only at a
definition ROOT, and it tested that with ``root_ast is node``.  The PARSER wraps
a ``from``-led definition body in an outer single-source ``Query`` (the ``from``
keyword is reached through ``parse_query_source`` → ``parse_primary_expression``
→ ``parse_from_query``), so the node that IS the definition root carries no
``return`` clause and the node that carries it is never identity-equal to the
root.  A wrapper the parser adds defeated an identity test — for EVERY query
define written with ``from``.

The suppression that identity test implements is load-bearing and is NOT
weakened here: de-duplication lands where the define MATERIALISES, never on a
nested query's select.  ``intervalStart((SELECT DISTINCT … FROM "THA" AS
THAProcedure))`` over a multi-row set changes a scalar's shape and breaks
``with … such that`` correlation (CMS56 54/58, QI gate 46/47), and that query is
an EXPRESSION inside ``exists(...)``, not a definition body — the pinned
``TestTheSuppressionStaysForNestedQueries`` cases below hold it in place.

ORDER IS NOT PART OF THE CONTRACT (FHIR4-109): a multi-row define's list is
materialised per consumer and ``list()`` over an unordered source may return any
permutation, so every assertion here compares MULTISETS.
"""

from __future__ import annotations

import json
from collections import Counter
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEAD = """library F112 version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Initial Population": exists (Patient)
define "Denominator": "Initial Population"
define "Numerator": "Initial Population"
"""

#: p1 carries THREE Observations, two of which share a status, so a
#: de-duplicated projection is distinguishable from an un-de-duplicated one.
#: p2 carries one, p3 none, and p4 carries TWO that share ONE status — the
#: CMS136 shape, where de-duplication turns `Count(…) >= 2` off.  `status` is a
#: FHIR `code`, so the element is a plain string rather than a JSON blob.
_FINAL = "final"
_AMENDED = "amended"
_PRELIM = "preliminary"
_OBSERVATIONS = {
    "p1": [("o1", _FINAL), ("o2", _FINAL), ("o3", _AMENDED)],
    "p2": [("o4", _FINAL)],
    "p3": [],
    "p4": [("o5", _PRELIM), ("o6", _PRELIM)],
}
_PATIENTS = tuple(_OBSERVATIONS)


@contextmanager
def _python_connection():
    from fhir4ds.cql.duckdb.extension import _register_python_supplements

    con = duckdb.connect()
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    try:
        yield con
    finally:
        con.close()


def _engines():
    for build in (_python_connection, no_python_connection):
        with build() as con:
            yield con


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, "
        "patient_ref VARCHAR)"
    )
    for pid in _PATIENTS:
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [pid, "Patient", json.dumps({"resourceType": "Patient", "id": pid}), pid],
        )
    for pid, observations in _OBSERVATIONS.items():
        for oid, status in observations:
            con.execute(
                "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                [
                    oid,
                    "Observation",
                    json.dumps(
                        {
                            "resourceType": "Observation",
                            "id": oid,
                            "status": status,
                            "subject": {"reference": f"Patient/{pid}"},
                        }
                    ),
                    pid,
                ],
            )


def _translate(con, definitions: str, outputs: list[str]):
    """Translate a library body and return (sql, translator)."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_HEAD + definitions)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *a: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library,
        output_columns={"Initial Population": "Initial Population", **{n: n for n in outputs}},
    )
    return sql, translator


def _results(con, definitions: str, outputs: list[str]) -> dict[str, dict]:
    """{output name: {patient id: value}} for a library body."""
    sql, _translator = _translate(con, definitions, outputs)
    _load(con)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    rows = [dict(zip(names, row)) for row in cursor.fetchall()]
    return {n: {str(r["patient_id"]): r[n] for r in rows} for n in outputs}


def _elements(value, pid: str) -> Counter:
    """A list value as a multiset (order is not part of the contract)."""
    assert value is not None, f"{pid}: answered NULL, so the query did not run"
    items = json.loads(value) if isinstance(value, str) else value
    if not isinstance(items, list):
        items = [items]
    return Counter(
        json.dumps(item, sort_keys=True) if isinstance(item, dict) else str(item)
        for item in items
    )


def _cte_body(sql: str, name: str) -> str:
    """The parenthesised body of ``"<name>" AS [MATERIALIZED] ( … )``.

    Scoped to the definition's OWN CTE on purpose: the ``_patients`` CTE
    legitimately carries ``SELECT DISTINCT ON (p.id)``, so a bare
    ``"SELECT DISTINCT" in sql`` test cannot tell the two apart.
    """
    marker = f'"{name}" AS '
    start = sql.index(marker)
    open_at = sql.index("(", start)
    depth = 0
    for index in range(open_at, len(sql)):
        char = sql[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return sql[open_at + 1 : index]
    raise AssertionError(f"unbalanced CTE body for {name!r}")


class TestTheImplicitDefaultNowFiresForAFromLedDefine:
    """The card's repro: `from (…) D return D` answered the duplicate."""

    def test_a_plain_return_de_duplicates(self):
        for con in _engines():
            answered = _results(con, 'define "R": from ({3, 1, 3, 2}) D return D\n', ["R"])
            for pid in _PATIENTS:
                assert _elements(answered["R"][pid], pid) == Counter(["1", "2", "3"]), pid

    def test_return_all_still_keeps_duplicates(self):
        """The one place CQL differs from the suppression default must not be conflated."""
        for con in _engines():
            answered = _results(con, 'define "R": from ({3, 1, 3, 2}) D return all D\n', ["R"])
            for pid in _PATIENTS:
                assert _elements(answered["R"][pid], pid) == Counter(["1", "2", "3", "3"]), pid

    def test_return_distinct_is_unchanged(self):
        """The explicit spelling worked before this card and must keep working."""
        for con in _engines():
            answered = _results(con, 'define "R": from ({3, 1, 3, 2}) D return distinct D\n', ["R"])
            for pid in _PATIENTS:
                assert _elements(answered["R"][pid], pid) == Counter(["1", "2", "3"]), pid

    def test_a_multi_source_from_define_de_duplicates(self):
        """CONTROL: the multi-source lowering path already carried this.

        The parser lifts a multi-source `from` query's clauses onto the OUTER
        query, so that path was already the definition root and `_return_clause_is_distinct`
        already answered True. Pinned because the same helper serves both
        lowering paths — a fix in one and not the other would leave half the
        card done, and this is the half that was already right.
        """
        for con in _engines():
            answered = _results(
                con, 'define "R": from ({10, 20}) N, [Observation] O return N\n', ["R"]
            )
            for pid in _PATIENTS:
                # A multi-source query is a CROSS PRODUCT, so a patient with no
                # Observations contributes no rows at all; the two list elements
                # would otherwise appear once per Observation.
                expected = Counter() if pid == "p3" else Counter(["10", "20"])
                assert _elements(answered["R"][pid], pid) == expected, pid

    def test_the_alias_only_wrapper_de_duplicates(self):
        """`( <query> ) X` applies no clause of its own, so the inner query is the root."""
        for con in _engines():
            answered = _results(
                con,
                'define "R": ([Observation] O return O.status) X\n',
                ["R"],
            )
            expected = {
                "p1": Counter([_FINAL, _AMENDED]),
                "p2": Counter([_FINAL]),
                "p3": Counter(),
                "p4": Counter([_PRELIM]),
            }
            for pid in _PATIENTS:
                assert _elements(answered["R"][pid], pid) == expected[pid], pid


class TestTheDeDuplicatedLengthIsWhatConsumersSee:
    """CMS136's `Count(…) >= 2` shape: an un-de-duplicated length over-counts."""

    def test_count_of_a_query_define_is_the_de_duplicated_length(self):
        for con in _engines():
            answered = _results(
                con,
                'define "Q": from ({3, 1, 3, 2}) D return D\n'
                'define "N": Count("Q")\n'
                'define "NAll": Count("QAll")\n'
                'define "QAll": from ({3, 1, 3, 2}) D return all D\n',
                ["N", "NAll"],
            )
            for pid in _PATIENTS:
                assert answered["N"][pid] == 3, pid
                assert answered["NAll"][pid] == 4, pid

    def test_count_at_least_two_does_not_over_count(self):
        """The population predicate the CMS136 cell `fcd9a2f3` turned on."""
        for con in _engines():
            answered = _results(
                con,
                'define "Q": ([Observation] O return O.status) X\n'
                'define "AtLeastTwo": Count("Q") >= 2\n'
                'define "QAll": ([Observation] O return all O.status) X\n'
                'define "AtLeastTwoAll": Count("QAll") >= 2\n',
                ["AtLeastTwo", "AtLeastTwoAll"],
            )
            # p1 has three Observations but only TWO distinct statuses, so the
            # de-duplicated count is 2 — `>= 2` is a genuine two.
            assert answered["AtLeastTwo"]["p1"] is True
            assert answered["AtLeastTwoAll"]["p1"] is True
            # p2 has one Observation: 1 under both readings, so no de-duplication
            # is involved and the control must agree.
            assert answered["AtLeastTwo"]["p2"] is False
            assert answered["AtLeastTwoAll"]["p2"] is False
            # p4 has TWO Observations that share ONE status: de-duplicated the count
            # is 1 (`>= 2` false), un-de-duplicated it is 2 (`>= 2` true). This is
            # the CMS136 `fcd9a2f3` cell — "two more encounters during C&M phase
            # but on the same day" — where an un-de-duplicated count flipped
            # Numerator to true.
            assert answered["AtLeastTwo"]["p4"] is False
            assert answered["AtLeastTwoAll"]["p4"] is True
            # p3 carries no Observations, so both readings are 0.
            assert answered["AtLeastTwo"]["p3"] is False
            assert answered["AtLeastTwoAll"]["p3"] is False


class TestWhereTheDistinctIsEmitted:
    """The shape IS the answer: DISTINCT on the define's body select only."""

    def test_the_definition_body_carries_the_distinct(self):
        con = next(iter(_engines()))
        sql, _t = _translate(
            con,
            'define "D": from ({3, 1, 3, 2}) D return D\n'
            'define "A": from ({3, 1, 3, 2}) D return all D\n'
            'define "X": from ({3, 1, 3, 2}) D return distinct D\n',
            ["D", "A", "X"],
        )
        assert _cte_body(sql, "D").lstrip().upper().startswith("SELECT DISTINCT")
        assert _cte_body(sql, "X").lstrip().upper().startswith("SELECT DISTINCT")
        assert not _cte_body(sql, "A").lstrip().upper().startswith("SELECT DISTINCT")


class TestTheSuppressionStaysForNestedQueries:
    """NOT weakened: a query that is not a definition body keeps its suppression.

    Each test requests its target define in ``output_columns`` (``["R"]`` /
    ``["Hip"]``): population-SQL CTE pruning (PR #74, ``prune_unreferenced_ctes``)
    intentionally drops defines that no requested output projection reaches.
    """

    def test_a_wrapper_with_a_clause_of_its_own_is_not_transparent(self):
        con = next(iter(_engines()))
        sql, _t = _translate(
            con,
            'define "R": ([Observation] O return O.status) X where X is not null\n',
            ["R"],
        )
        body = _cte_body(sql, "R")
        assert not body.lstrip().upper().startswith("SELECT DISTINCT"), body
        assert "SELECT DISTINCT" not in body.upper(), body

    def test_a_query_inside_an_expression_keeps_its_suppression(self):
        """The CMS56 shape: the query is an operand of `exists`, not a define body."""
        con = next(iter(_engines()))
        sql, _t = _translate(
            con,
            'define "Hip": exists (\n'
            '  ([Observation] O return O.status) TotalHip\n'
            '    where TotalHip is not null\n'
            ')\n',
            ["Hip"],
        )
        body = _cte_body(sql, "Hip")
        assert "DISTINCT" not in body.upper(), body


def test_an_inline_query_argument_de_duplicates_at_the_list_boundary():
    """FHIR4-115 replaced the boundary this test used to record as OPEN.

    It was ``xfail(strict=False)`` with the reason "a query written INLINE as a function
    argument is not a definition body, so it keeps the suppression: ``Count(from ({3,1,3,2})
    D return D)`` counts 4 where CQL's answer is 3. The spec-correct fix would put DISTINCT
    on an inner query select, which is exactly the CMS56 shape".

    That premise was wrong: the fix does NOT need a DISTINCT on the inner select. The
    de-duplication belongs to the LIST BOUNDARY — the consumer that materialises the query's
    result as a list — which is what FHIR4-115 added (``_dedup_query_result_list``). So the
    inline spelling now answers the spec value with the CMS56 suppression still in place,
    and the `return all` control proves the de-duplication is the `return` clause's doing.
    """
    for con in _engines():
        answered = _results(
            con,
            'define "N": Count(from ({3, 1, 3, 2}) D return D)\n'
            'define "NAll": Count(from ({3, 1, 3, 2}) D return all D)\n',
            ["N", "NAll"],
        )
        for pid in _PATIENTS:
            assert answered["N"][pid] == 3, pid
            assert answered["NAll"][pid] == 4, pid
