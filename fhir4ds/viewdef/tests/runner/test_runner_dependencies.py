"""The SQLQuery dependency scan of the composition runner (PR121-R05).

The same resolver orders SQLQuery tables in ``run_composition`` and declares the
DAG of the dbt project template, so its notion of "reads" is pinned here.
"""

import pytest

from fhir4ds.viewdef.runner import (
    _referenced_views,
    reads_relation,
    referenced_tables,
    sql_without_literals,
)

KNOWN = ["person_source", "death_source"]


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT * FROM "omop"."person_source"',
        "SELECT * FROM omop.PERSON_SOURCE",
        "SELECT * FROM Omop.Person_Source p JOIN omop.death_source d ON p.id = d.id",
        "select (select count(*) from omop.person_source) as n",
        'select * from "omop".person_source',
    ],
    ids=["quoted-both", "upper", "mixed-join", "subquery", "quoted-schema"],
)
def test_relation_references_are_recognized_in_every_identifier_spelling(sql):
    assert "person_source" in _referenced_views(sql, "omop", KNOWN)


@pytest.mark.parametrize(
    "sql",
    [
        "-- reads omop.person_source\nSELECT 1",
        "/* omop.person_source */ SELECT 1",
        "SELECT 'omop.person_source' AS note",
        "SELECT * FROM omop2.person_source",
        "SELECT * FROM main.person_source",
        'SELECT * FROM omop."PERSON_SOURCE"',  # quoted identifiers are case-sensitive
    ],
    ids=["line-comment", "block-comment", "string", "other-schema", "default-schema", "quoted-case"],
)
def test_text_that_is_not_a_relation_reference_is_ignored(sql):
    assert _referenced_views(sql, "omop", KNOWN) == set()


def test_results_are_canonical_names_and_the_public_wrapper_delegates():
    assert _referenced_views("select * from OMOP.Death_Source", "omop", KNOWN) == {"death_source"}
    assert referenced_tables("select * from omop.person_source", "omop", KNOWN) == {"person_source"}


def test_literals_are_blanked_with_their_shape_kept():
    sql = "select 'a''b' as s, \"Keep Me\" -- omop.person_source\nfrom t /* x\ny */"
    blanked = sql_without_literals(sql)
    assert len(blanked) == len(sql) and blanked.count("\n") == sql.count("\n")
    assert "Keep Me" in blanked and "omop" not in blanked and "x" not in blanked.replace(" ", "")


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT * FROM resources", True),
        ("SELECT * FROM main.RESOURCES", True),
        ('SELECT * FROM "main"."resources" r', True),
        ("resources", True),
        ("select resources_id from t", False),
        ("-- resources", False),
        ("select 'resources'", False),
        ("select * from raw.resources", False),
    ],
)
def test_reads_relation_matches_qualified_or_bare_spellings_only(sql, expected):
    assert reads_relation(sql, "main", "resources") is expected


def test_reads_relation_can_insist_on_the_qualified_name():
    assert reads_relation("select * from resources", "main", "resources", qualified_only=True) is False
