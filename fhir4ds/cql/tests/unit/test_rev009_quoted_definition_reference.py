"""REV-009 — a QUOTED identifier names a library definition, never a query alias.

CQL 1.5.3 §Queries / §Lexical: a query's ``<alias>`` is an *unquoted* identifier and binds
that spelling only; a **double-quoted** identifier always names a library-level definition.
So a definition and an alias may share a spelling and the two references stay apart:

    define "Obs": [Observation]
    define "Q": (from [Encounter] Obs return all Count("Obs"))   -- the DEFINE
    define "R": (from [Encounter] Obs return all Obs.id)         -- the ALIAS

``6ed9e64f0ee`` (QA-D08-002) put ``and not self.context.is_alias(name)`` in front of the
promote-to-CTE lookup in ``_core._translate_identifier`` so the ``aggregate`` accumulator
would win over a same-named define. The guard ignored ``Identifier.quoted``, so the QUOTED
reference was captured by the alias as well:

    -- cc14b06849d (correct)
    SELECT Obs.patient_id,
           (SELECT COUNT(*) FROM "Obs" AS sub WHERE sub.patient_id = Obs.patient_id) AS value
      FROM "Encounter" AS Obs
    -- HEAD (a silent wrong answer, no error)
    SELECT Obs.patient_id, COUNT(Obs.resource) AS value
      FROM "Encounter" AS Obs GROUP BY Obs.patient_id

The measure still *ran* — it simply answered the number of ENCOUNTERS where the CQL asked
for the number of OBSERVATIONS. Both halves are pinned here: the quoted reference reaches
the define, and the unquoted spelling keeps the lexical binding the accumulator rule needs.
"""

from __future__ import annotations

import json

import pytest

import fhir4ds
from fhir4ds.cql import evaluate_measure
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator, translate_library_to_sql

_HEADER = (
    "library Rev009\nusing FHIR version '4.0.1'\n"
    "include FHIRHelpers version '4.0.1'\ncontext Patient\n"
    "define \"Initial Population\": exists (Patient)\n"
)

#: Per patient: (number of Observations, number of Encounters). The defines below answer
#: the OBSERVATION count per encounter element, so "nothing" (p3) and "one" (p2) are
#: distinct from the encounter count in every row — an alias-captured reference answers
#: 2 and 1 for them, the define answers 0 against a real observation count.
_PATIENTS = {"p1": (2, 3), "p2": (1, 1), "p3": (0, 2)}


@pytest.fixture()
def conn():
    """A connection with one resources table, populated per ``_PATIENTS``."""
    con = fhir4ds.create_connection()
    fhir4ds.register(con)
    con.execute(
        "CREATE TABLE resources (resourceType VARCHAR, id VARCHAR, "
        "patient_ref VARCHAR, resource JSON)"
    )
    for pid, (observations, encounters) in _PATIENTS.items():
        con.execute(
            "INSERT INTO resources VALUES ('Patient', ?, ?, ?::JSON)",
            [pid, pid, json.dumps({"resourceType": "Patient", "id": pid})],
        )
        for index in range(observations):
            rid = f"{pid}-o{index}"
            con.execute(
                "INSERT INTO resources VALUES ('Observation', ?, ?, ?::JSON)",
                [
                    rid,
                    pid,
                    json.dumps(
                        {
                            "resourceType": "Observation",
                            "id": rid,
                            "status": "final",
                            "subject": {"reference": f"Patient/{pid}"},
                        }
                    ),
                ],
            )
        for index in range(encounters):
            rid = f"{pid}-e{index}"
            con.execute(
                "INSERT INTO resources VALUES ('Encounter', ?, ?, ?::JSON)",
                [
                    rid,
                    pid,
                    json.dumps(
                        {
                            "resourceType": "Encounter",
                            "id": rid,
                            "status": "finished",
                            "subject": {"reference": f"Patient/{pid}"},
                        }
                    ),
                ],
            )
    try:
        yield con
    finally:
        con.close()


def _population_sql(cql: str) -> str:
    return CQLToSQLTranslator().translate_library_to_population_sql(parse_cql(cql))


def _answers(conn, tmp_path, cql: str, define: str) -> dict[str, object]:
    """The define's value for every patient (the CQL list, parsed)."""
    library = tmp_path / f"{define.replace(' ', '_')}.cql"
    library.write_text(cql)
    frame = evaluate_measure(str(library), conn=conn, output_columns={define: define})
    answers: dict[str, object] = {}
    for _, row in frame.iterrows():
        value = row[define]
        if value is None:
            answers[str(row["patient_id"])] = None
        elif isinstance(value, str):
            answers[str(row["patient_id"])] = json.loads(value)
        elif hasattr(value, "tolist"):  # a list-valued define arrives as a numpy array
            answers[str(row["patient_id"])] = value.tolist()
        else:
            answers[str(row["patient_id"])] = value
    return answers


class TestAQuotedReferenceReachesTheDefine:
    """The defect: a quoted reference was captured by a same-named query alias."""

    def test_count_of_a_quoted_define_inside_a_query_is_the_defines_count(self, conn, tmp_path):
        """``Count("Obs")`` inside a query over ``Obs`` counts the DEFINE, not the alias."""
        cql = (
            _HEADER
            + 'define "Obs": [Observation]\n'
            + 'define "Q": (from [Encounter] Obs return all Count("Obs"))\n'
        )
        answers = _answers(conn, tmp_path, cql, "Q")
        assert answers == {
            pid: [observations] * encounters for pid, (observations, encounters) in _PATIENTS.items()
        }

    def test_the_emitted_sql_reads_the_define_and_not_the_alias_row(self):
        """The shape at HEAD was ``COUNT(Obs.resource)`` — a row aggregate over the alias."""
        sql = _population_sql(
            _HEADER
            + 'define "Obs": [Observation]\n'
            + 'define "Q": (from [Encounter] Obs return all Count("Obs"))\n'
        )
        assert 'FROM "Obs" AS sub' in sql
        assert "COUNT(Obs.resource)" not in sql

    def test_a_quoted_define_in_a_query_where_clause_still_filters_on_the_define(self, conn, tmp_path):
        """The same rule in a WHERE clause: a patient with no Observation is filtered out."""
        cql = (
            _HEADER
            + 'define "Obs": [Observation]\n'
            + 'define "Q": (from [Encounter] Obs where Count("Obs") > 0 return all Obs.id)\n'
        )
        answers = _answers(conn, tmp_path, cql, "Q")
        assert sorted(answers) == ["p1", "p2", "p3"]
        assert answers["p3"] in (None, [], "[]"), (
            "p3 has no Observation, so the query yields nothing; an alias-bound Count "
            f"passed on p3's two Encounters: {answers['p3']!r}"
        )
        assert sorted(answers["p1"]) == [f"p1-e{index}" for index in range(3)]
        assert sorted(answers["p2"]) == ["p2-e0"]

    def test_a_quoted_define_reference_without_any_alias_is_unchanged(self, conn, tmp_path):
        """The control for the rule: no collision, the define is read as it always was."""
        cql = _HEADER + 'define "Obs": [Observation]\ndefine "Q": Count("Obs")\n'
        answers = _answers(conn, tmp_path, cql, "Q")
        assert answers == {pid: observations for pid, (observations, _) in _PATIENTS.items()}


class TestTheUnquotedSpellingKeepsItsLexicalBinding:
    """The other half of the rule — QA-D08-002 must keep working."""

    def test_an_unquoted_reference_to_a_same_named_alias_binds_the_alias(self, conn, tmp_path):
        """``Obs.id`` beside ``define "Obs": [Observation]`` is the ALIAS's Encounter id."""
        cql = (
            _HEADER
            + 'define "Obs": [Observation]\n'
            + 'define "Q": (from [Encounter] Obs return all Obs.id)\n'
        )
        answers = _answers(conn, tmp_path, cql, "Q")
        assert sorted(answers["p1"]) == [f"p1-e{index}" for index in range(3)]
        assert answers["p3"] is not None

    def test_the_aggregate_accumulator_wins_unquoted_and_the_define_wins_quoted(
        self, conn, tmp_path
    ):
        """``aggregate Result starting 0: Result + X`` is 6; the quoted body is the define's 102."""
        unquoted = (
            _HEADER
            + 'define "Result": 99\n'
            + 'define "Fold": ({ 1, 2, 3 }) X aggregate Result starting 0: Result + X\n'
        )
        assert int(_answers(conn, tmp_path, unquoted, "Fold")["p1"]) == 6

        quoted = (
            _HEADER
            + 'define "Result": 99\n'
            + 'define "Fold": ({ 1, 2, 3 }) X aggregate Result starting 0: "Result" + X\n'
        )
        # The accumulator name is `Result`; the QUOTED body reference is not it, so every
        # step starts from the define: 99 + 1, then (a fresh 99) + 2, then 99 + 3.
        assert int(_answers(conn, tmp_path, quoted, "Fold")["p1"]) == 102

    def test_the_list_fold_and_nested_aggregate_shapes_still_answer(self, conn, tmp_path):
        """The QA-D08-002 list-fold and nested-fold shapes, with the define in scope."""
        list_fold = (
            _HEADER
            + 'define "Collected": { 9 }\n'
            + 'define "Fold": ({ 1, 2, 3 }) X aggregate Collected starting { 0 }: '
            "if Collected contains X then Collected else Collected union { X }\n"
        )
        answered = _answers(conn, tmp_path, list_fold, "Fold")["p1"]
        assert sorted(int(value) for value in answered) == [0, 1, 2, 3]

        nested = (
            _HEADER
            + 'define "Result": 99\n'
            + 'define "Fold": ({ 1, 2 }) X aggregate Result starting 0: '
            "Result + Coalesce((({ 10, 20 }) Y aggregate Result starting 0: Result + Y), 0)\n"
        )
        assert int(_answers(conn, tmp_path, nested, "Fold")["p1"]) == 60

    def test_the_final_definition_shape_translates_and_runs(self, conn):
        """The pre-QA-D08-002 BinderException: ``Referenced table "sub" not found!``."""
        sql = translate_library_to_sql(
            parse_cql(
                _HEADER
                + 'define "Result": 99\n'
                + 'define "Fold": ({ 1, 2, 3 }) X aggregate Result starting 0: Result + X\n'
            ),
            final_definition="Fold",
        )
        assert int(conn.execute(sql).fetchone()[0]) == 6
