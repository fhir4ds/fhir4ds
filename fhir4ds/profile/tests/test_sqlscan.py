"""The statement scanner: WITH names, base relations, literal masking."""

from __future__ import annotations

import pytest

from fhir4ds.profile import _sqlscan as scan


@pytest.mark.parametrize(
    ("sql", "tables", "ctes"),
    [
        ("SELECT 1 FROM resources r", ["resources"], []),
        ('SELECT 1 FROM main.res AS "R" WHERE EXISTS (SELECT 1 FROM v)', ["main.res", "v"], []),
        ("SELECT * FROM a JOIN b ON a.x IS NOT DISTINCT FROM b.y LEFT JOIN c USING (id)", ["a", "b", "c"], []),
        ("WITH t AS (SELECT 1), u(k) AS MATERIALIZED (SELECT 2) SELECT * FROM t, u", [], ["t", "u"]),
        ("WITH RECURSIVE t AS (SELECT 1 UNION ALL SELECT 2 FROM t) SELECT * FROM t", [], ["t"]),
        ("SELECT * FROM read_csv('a.csv') z, LATERAL (SELECT z.x) y", [], []),
        ("SELECT 'FROM ghost' AS a -- JOIN commented\n/* FROM x */ FROM real", ["real"], []),
        ("SELECT * FROM a AS \"from\" JOIN \"select\" ON 1", ["a", "select"], []),
        ("SELECT 1 FROM a, b WHERE 1", ["a", "b"], []),
    ],
)
def test_base_tables_and_cte_names(sql: str, tables: list[str], ctes: list[str]) -> None:
    assert scan.base_tables(sql) == tables
    assert scan.cte_names(sql) == ctes


def test_mask_literals_keeps_length_and_hides_content() -> None:
    sql = "SELECT 'a  from b' AS x, 'it''s FROM t', c -- JOIN x\nFROM d /* e */ WHERE s = 'f(g)'"
    masked = scan.mask_literals(sql)
    assert len(masked) == len(sql)
    assert "'a  from b'" not in masked and "'it''s FROM t'" not in masked
    assert "FROM d" in masked and "WHERE s =" in masked and masked.count("\n") == sql.count("\n")


def test_unterminated_literal_is_an_error() -> None:
    with pytest.raises(ValueError, match="unterminated string literal"):
        scan.tokenize("SELECT 'abc")
    with pytest.raises(ValueError, match="unterminated quoted identifier"):
        scan.tokenize('SELECT "abc')
    with pytest.raises(ValueError, match="unbalanced parentheses"):
        scan.cte_names("WITH t AS (SELECT 1")
