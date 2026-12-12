"""A define that is a set operation on other defines must be a usable CTE.

``define "U": "A" union "B"`` names a set of rows. Its CTE used to be built as
``SELECT (SELECT patient_id, resource FROM "A") UNION (SELECT ...)`` - the union wrapped
as a single COLUMN, because the CTE builder only recognised ``SQLSelect`` and
``SQLSubquery`` as query-shaped. The stray leading ``SELECT`` makes the first operand a
scalar subquery, so every consumer that reached the define through its CTE failed with
``Subquery returns 2 columns - expected 1``: ``exists``, ``is not null``, ``First``,
``is empty``, a query over it, ``distinct``, ``in``. Only ``Count`` worked, because it
inlines the operands instead of reading the CTE.

The same applies to ``intersect`` and ``except``, which are rendered by sibling nodes.

Referee: the official CQL semantics. Union, intersect and except are defined on lists and
deduplicate; ``except`` removes every element of the second list from the first.
"""

import json

import pytest

import fhir4ds
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator

LIBRARY = """
library SetOfDefines version '0.1.0'
using FHIR
context Patient
define "Active":   [Condition] C where C.clinicalStatus.coding.code.first() = 'active'
define "Resolved": [Condition] C where C.clinicalStatus.coding.code.first() = 'resolved'
define "Both":     [Condition] C
define "U": "Active" union "Resolved"
define "I": "Both" intersect "Active"
define "E": "Both" except "Active"
"""

#: (define, expression over it, expected value for the patient below).
#:
#: CQL does not define an ORDER for the result of a set operation, so nothing here asserts
#: which element comes first: ``First`` is checked by membership, never by identity.
CONSUMERS = [
    ("U", 'Count("U")', 3),
    ("U", 'exists "U"', True),
    ("U", '"U" is empty', False),
    ("U", "First(\"U\").id in ('c0', 'c1', 'c2')", True),
    ("U", 'First("U") is not null', True),
    ("U", 'Count((from "U" E return E.id))', 3),
    ("U", 'Count(distinct "U")', 3),
    ("U", "'c2' in (\"U\" E return E.id)", True),
    ("U", "'c9' in (\"U\" E return E.id)", False),
    ("I", 'Count("I")', 2),
    ("I", 'exists "I"', True),
    ("I", "First(\"I\").id in ('c0', 'c1')", True),
    ("E", 'Count("E")', 1),
    ("E", 'First("E").id', "c2"),
    ("E", "exists (\"E\" E where E.id = 'c0')", False),
    ("E", "exists (\"E\" E where E.id = 'c2')", True),
]

# Deliberately NOT asserted: `"U" is not null` over a multi-element define. Its SQL is a
# scalar subquery over every row, which fails with "More than one row returned by a
# subquery used as an expression" - and a PLAIN define fails identically
# (`define "Active": [Condition]...` then `"Active" is not null`). That is the strict
# scalar-subquery class tracked as FHIR4-48, not part of this defect.

@pytest.fixture(scope="module")
def connection():
    con = fhir4ds.create_connection()
    con.execute(
        "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    con.execute(
        "INSERT INTO resources VALUES ('p1', 'Patient', ?, 'p1')",
        [json.dumps({"resourceType": "Patient", "id": "p1"})],
    )
    # two active conditions and one resolved one, all for the same patient
    for index, status in enumerate(["active", "active", "resolved"]):
        con.execute(
            "INSERT INTO resources VALUES (?, 'Condition', ?, 'p1')",
            [f"c{index}",
             json.dumps({"resourceType": "Condition", "id": f"c{index}",
                         "subject": {"reference": "Patient/p1"},
                         "clinicalStatus": {"coding": [{"code": status}]}})],
        )
    return con


@pytest.mark.parametrize("define, expression, expected", CONSUMERS,
                         ids=[f"{d}: {e}" for d, e, _ in CONSUMERS])
def test_consumers_of_a_set_operation_define(connection, define, expression, expected):
    sql = CQLToSQLTranslator().translate_library_to_sql(
        parse_cql(LIBRARY + f'define "Probe": {expression}\n'), final_definition="Probe"
    )
    assert connection.execute(sql).fetchone()[0] == expected


@pytest.mark.parametrize("operator, expected", [("union", 3), ("intersect", 2), ("except", 1)],
                         ids=["union", "intersect", "except"])
def test_the_define_cte_itself_is_a_valid_query(connection, operator, expected):
    """Read the CTE directly, the way a downstream materialization would."""
    sql = CQLToSQLTranslator().translate_library_to_sql(
        parse_cql(LIBRARY + f'define "S": "Both" {operator} "Active"\ndefine "Probe": Count("S")\n')
    )
    with_clause = sql[: sql.rfind("\nSELECT ")]
    assert connection.execute(with_clause + '\nSELECT count(*) FROM "S"').fetchone()[0] == expected


def test_a_set_operation_cte_is_not_the_union_wrapped_as_a_column():
    """The defect in one line: a union is rows, so the CTE must not SELECT it as a value."""
    sql = CQLToSQLTranslator().translate_library_to_sql(parse_cql(LIBRARY))
    body = sql.split('"U" AS (\n', 1)[1].split("\n),", 1)[0]
    assert not body.lstrip("(").upper().startswith("SELECT (SELECT"), body


def test_first_over_a_set_operation_define_is_a_scalar_not_a_one_element_list(connection):
    """The shape matters, not just the value.

    Fixing the CTE exposed a second defect: ``.id`` over ``First("U")`` was typed as
    list-valued and lowered to ``from_json(fhirpath(...))``. It then answered
    ``['c0']`` - the right value wrapped in a one-element list - where the same
    expression over a plain define answers the String ``'c0'``. A count cannot see that
    difference; a length can: the id is 2 characters, a one-element list has length 1.

    Cause: the tail-cardinality walk resolved a define reference to its body and
    recognised a Retrieve or a Query there, but stopped at a set operation, so the owner
    type was unknown and the list was preserved.
    """
    def _translate(expression):
        return CQLToSQLTranslator().translate_library_to_sql(
            parse_cql(LIBRARY + f'define "Probe": {expression}\n'), final_definition="Probe"
        )

    over_set_operation = connection.execute(_translate('Length(First("U").id)')).fetchone()[0]
    over_plain_define = connection.execute(_translate('Length(First("Active").id)')).fetchone()[0]
    assert over_set_operation == over_plain_define == 2


def test_a_union_of_different_resource_types_keeps_an_unknown_tail():
    """The tail walk answers only when both operands name the SAME element type.

    A union of a Condition and an Observation has no single owner type, so ``.id`` over
    ``First`` of it stays "unknown" and keeps the list (FHIR4-111: dropping elements
    would be a wrong answer). The set operation itself is still a usable CTE.
    """
    library = (
        LIBRARY.replace('define "U": "Active" union "Resolved"',
                        'define "Other": [Observation] O\ndefine "U": "Active" union "Other"')
        .replace('define "I": "Both" intersect "Active"\n', "")
        .replace('define "E": "Both" except "Active"\n', "")
    )
    assert '"U": "Active" union "Other"' in library and '"I"' not in library
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)")
    con.execute("INSERT INTO resources VALUES ('p1','Patient',?, 'p1')",
                [json.dumps({"resourceType": "Patient", "id": "p1"})])
    for rid, rtype in (("c0", "Condition"), ("c1", "Condition"), ("o0", "Observation")):
        con.execute(
            "INSERT INTO resources VALUES (?,?,?, 'p1')",
            [rid, rtype, json.dumps({"resourceType": rtype, "id": rid,
                                     "subject": {"reference": "Patient/p1"},
                                     "clinicalStatus": {"coding": [{"code": "active"}]}})],
        )
    sql = CQLToSQLTranslator().translate_library_to_sql(parse_cql(library), final_definition="U")
    with_clause = sql[: sql.rfind("\nSELECT ")]
    assert con.execute(with_clause + '\nSELECT count(*) FROM "U"').fetchone()[0] == 3
