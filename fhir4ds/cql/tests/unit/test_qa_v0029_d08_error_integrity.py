"""v0.0.29 QA wave 3, Domain 8 — error integrity of the cyclic-definition guard and the
aggregate accumulator's lexical binding.

Four findings from the v0.0.29 QA sweep:

``QA-D08-002`` (HIGH) The ``aggregate <identifier> starting <init>: <body>`` accumulator is a
CQL scope nested inside the library's (CQL 1.5.3 §Queries), so it shadows a library definition
of the same name. It was not a lexical binding in the fold lowering: the identifier resolved to
the promote-to-CTE lookup for the *define* of that name. ``({1,2,3}) X aggregate Result starting
0: Result + X`` therefore answered **102** with ``define "Result": 99`` in scope (every step
added 99 instead of the running total), and the ``final_definition`` shape bind-failed with
``Referenced table "sub" not found``.

``QA-D08-001`` (MEDIUM) ``_check_definition_cycles`` was wired into ``translate_library`` only.
``translate_library_to_population_sql`` — the entry point ``evaluate_measure`` and the DQM
pipeline use — never called it, so a cyclic library surfaced as
``CatalogException: Table with name B does not exist!`` or as the misleading
``CQL expression exceeds maximum nesting depth``.

``QA-D08-003`` (LOW) A cycle closed through a **parameter default** was not an edge of the
definition graph (only ``Definition`` statements were scanned), so ``parameter P Integer default
"A"`` + ``define "A": P + 1`` emitted a self-referential CTE and DuckDB answered
``Circular reference to CTE "A"``.

``QA-D08-004`` (LOW) ``serve/errors.py::from_diagnostics`` copied the capability layer's internal
severity vocabulary (``error | warning | info``) into ``OperationOutcome.issue.severity``, which
has a REQUIRED binding to ``http://hl7.org/fhir/issue-severity`` — ``fatal | error | warning |
information``. ``info`` is not a member.
"""

from __future__ import annotations

import pytest

import fhir4ds
from fhir4ds.cql import evaluate_measure
from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator
from fhir4ds.serve.errors import from_diagnostics, operation_outcome
from fhir4ds.operations.envelopes import Diagnostics

_HEADER = (
    "library Qa\nusing FHIR version '4.0.1'\n"
    "include FHIRHelpers version '4.0.1'\ncontext Patient\n"
)


@pytest.fixture()
def empty_conn():
    """A connection with the ``resources`` table and one patient, no observations."""
    con = fhir4ds.create_connection()
    fhir4ds.register(con)
    con.execute(
        "CREATE TABLE resources (resourceType VARCHAR, id VARCHAR, "
        "patient_ref VARCHAR, resource JSON)"
    )
    con.execute(
        "INSERT INTO resources VALUES ('Patient','p1','p1', "
        "'{\"resourceType\":\"Patient\",\"id\":\"p1\"}')"
    )
    return con


def _population_sql(cql: str) -> str:
    return CQLToSQLTranslator().translate_library_to_population_sql(
        parse_cql(cql), output_columns={}, patient_ids=["p1"]
    )


class TestTheAggregateAccumulatorIsALexicalBinding:
    """QA-D08-002 — the fold's accumulator shadows a same-named define."""

    def test_a_same_named_define_does_not_replace_the_accumulator(self, tmp_path, empty_conn):
        """The integer fold answers 6, not ``starting + 3 * 99``."""
        lib = tmp_path / "Fold.cql"
        lib.write_text(
            _HEADER
            + 'define "Result": 99\n'
            + 'define "Fold": ({ 1, 2, 3 }) X aggregate Result starting 0: Result + X\n'
        )
        df = evaluate_measure(str(lib), conn=empty_conn, output_columns={"fold": "Fold"})
        assert int(df.iloc[0]["fold"]) == 6

        # The control: no same-named define is in scope.
        control = tmp_path / "FoldControl.cql"
        control.write_text(
            _HEADER
            + 'define "Fold": ({ 1, 2, 3 }) X aggregate Acc starting 0: Acc + X\n'
        )
        df_control = evaluate_measure(
            str(control), conn=empty_conn, output_columns={"fold": "Fold"}
        )
        assert int(df_control.iloc[0]["fold"]) == 6

    def test_a_same_named_define_does_not_replace_a_list_accumulator(
        self, tmp_path, empty_conn
    ):
        """The list fold collects every element once, not the define N times."""
        lib = tmp_path / "ListFold.cql"
        lib.write_text(
            _HEADER
            + 'define "Collected": { 9 }\n'
            + 'define "Fold": ({ 1, 2, 3 }) X aggregate Collected starting { 0 }: '
            "if Collected contains X then Collected else Collected union { X }\n"
        )
        df = evaluate_measure(str(lib), conn=empty_conn, output_columns={"fold": "Fold"})
        assert sorted(int(v) for v in df.iloc[0]["fold"]) == [0, 1, 2, 3]

    def test_the_same_named_define_is_still_reachable_outside_the_aggregate(
        self, tmp_path, empty_conn
    ):
        """Shadowing is scoped to the fold body — the define keeps its own value."""
        lib = tmp_path / "Outside.cql"
        lib.write_text(
            _HEADER
            + 'define "Result": 99\n'
            + 'define "Fold": ({ 1, 2, 3 }) X aggregate Result starting 0: Result + X\n'
            + 'define "Outside": "Result" + 1\n'
        )
        df = evaluate_measure(
            str(lib),
            conn=empty_conn,
            output_columns={"fold": "Fold", "outside": "Outside"},
        )
        assert int(df.iloc[0]["fold"]) == 6
        assert int(df.iloc[0]["outside"]) == 100

    def test_a_nested_aggregate_inner_alias_shadows_the_outer(self, tmp_path, empty_conn):
        """The inner fold's accumulator wins inside the inner body."""
        lib = tmp_path / "Nested.cql"
        lib.write_text(
            _HEADER
            + 'define "Result": 99\n'
            + 'define "Fold": ({ 1, 2 }) X aggregate Result starting 0: '
            "Result + Coalesce((({ 10, 20 }) Y aggregate Result starting 0: Result + Y), 0)\n"
        )
        df = evaluate_measure(str(lib), conn=empty_conn, output_columns={"fold": "Fold"})
        # inner folds answer 30 each; outer accumulates 30 + 30.
        assert int(df.iloc[0]["fold"]) == 60

    def test_the_final_definition_shape_translates_and_runs(self, empty_conn):
        """The pre-fix BinderException: ``Referenced table "sub" not found!``."""
        from fhir4ds.cql.translator import translate_library_to_sql

        sql = translate_library_to_sql(
            parse_cql(
                _HEADER
                + 'define "Result": 99\n'
                + 'define "Fold": ({ 1, 2, 3 }) X aggregate Result starting 0: Result + X\n'
            ),
            final_definition="Fold",
        )
        assert int(empty_conn.execute(sql).fetchone()[0]) == 6

    def test_the_cycle_detector_does_not_reject_an_accumulator_that_shadows_a_define(self):
        """The false positive: ``define "Result": "S"`` + ``S: aggregate Result`` is legal."""
        cql = (
            _HEADER
            + 'define "Result": "S"\n'
            + 'define "S": ({ 1, 2, 3 }) X aggregate Result starting 0: Result + X\n'
        )
        assert _population_sql(cql)  # must not raise


class TestTheCyclicGuardRunsOnThePopulationPath:
    """QA-D08-001 / QA-D08-003 — one guard, every entry point, every edge."""

    def test_a_two_cycle_raises_the_typed_error_on_the_population_path(self):
        cql = _HEADER + 'define "A": "B" + 1\ndefine "B": "A" + 1\n'
        with pytest.raises(TranslationError, match="Circular definition reference detected"):
            _population_sql(cql)

    def test_a_boolean_cycle_raises_the_typed_error_on_the_population_path(self):
        cql = (
            _HEADER
            + 'define "Initial Population": true\n'
            + 'define "A": if "B" then 1 else 0\n'
            + 'define "B": "A" > 0\n'
        )
        with pytest.raises(TranslationError, match="Circular definition reference detected"):
            _population_sql(cql)

    def test_a_cycle_through_a_parameter_default_is_a_graph_edge(self):
        cql = _HEADER + 'parameter P Integer default "A"\ndefine "A": P + 1\n'
        with pytest.raises(
            TranslationError, match=r'Circular definition reference detected: "A" → "P" → "A"'
        ):
            _population_sql(cql)

    def test_the_cycle_names_the_path(self):
        cql = _HEADER + 'define "A": "B" + 1\ndefine "B": "A" + 1\n'
        with pytest.raises(TranslationError) as excinfo:
            _population_sql(cql)
        assert '"A" → "B" → "A"' in str(excinfo.value)


class TestTheIssueSeverityBinding:
    """QA-D08-004 — ``issue.severity`` must stay inside the FHIR code system."""

    FHIR_SEVERITIES = {"fatal", "error", "warning", "information"}

    def _issues(self):
        return from_diagnostics(
            (
                Diagnostics("evaluation-error", "boom"),
                Diagnostics("input-error", "skipped unknown population codes", severity="info"),
            )
        ).issues

    def test_the_internal_info_severity_maps_to_information(self):
        issues = self._issues()
        assert [issue.severity for issue in issues] == ["error", "information"]

    def test_every_published_severity_is_a_member_of_the_required_binding(self):
        for issue in self._issues():
            assert issue.severity in self.FHIR_SEVERITIES, issue.severity

    def test_the_operation_outcome_serialises_a_member_code(self):
        outcome = operation_outcome(self._issues())
        severities = [issue["severity"] for issue in outcome["issue"]]
        assert severities == ["error", "information"]
        assert set(severities) <= self.FHIR_SEVERITIES
