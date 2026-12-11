"""Fast synthetic coverage for function CTE promotion behavior.

These tests intentionally avoid DQM measure discovery and execution. They use
tiny CQL libraries to exercise the SQL-size optimization path directly.
"""

import json
import re

import pytest

from fhir4ds import create_connection
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator
from fhir4ds.cql.translator.cte_manager import generate_function_cte_name


def _translate(cql: str) -> tuple[str, CQLToSQLTranslator]:
    library = parse_cql(cql)
    translator = CQLToSQLTranslator()
    sql = translator.translate_library_to_population_sql(
        library,
        output_columns={"A": "A"},
    )
    return sql, translator


def test_relationship_reuses_interval_starts_for_each_patient_pair() -> None:
    sql, _ = _translate(
        """library Test version '1.0.0'
using FHIR version '4.0.1'
parameter Window Interval<Date> default Interval[@2025-01-01, @2025-12-31]
context Patient

define fluent function Span(O FHIR.Observation):
  Interval[date from O.issued, date from O.issued]

define A: exists (
  [Observation] L with [Observation] R such that
    L.status = 'amended'
    or (L.status = 'final'
      and date from start of L.Span() !~ date from start of R.Span()
      and start of L.Span() during Window
      and start of R.Span() during Window)
)
"""
    )
    assert "lambda _relationship_values:" in sql
    with create_connection() as con:
        con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)")
        rows = []
        for patient, observations in (
            ("paired", [("final", "2025-01-15"), ("final", "2025-02-15")]),
            ("same-day", [("final", "2025-01-15"), ("final", "2025-01-15")]),
            ("outside", [("final", "2025-01-15"), ("final", "2026-01-15")]),
            ("alternative", [("amended", None)]),
            ("isolated", [("final", "2025-01-15")]),
        ):
            rows.append((patient, "Patient", json.dumps({"resourceType": "Patient", "id": patient}), patient))
            for i, (status, day) in enumerate(observations):
                identifier = f"{patient}-{i}"
                observation = {"resourceType": "Observation", "id": identifier, "status": status}
                if day is not None:
                    observation["issued"] = f"{day}T12:00:00Z"
                rows.append((identifier, "Observation", json.dumps(observation), patient))
        con.executemany("INSERT INTO resources VALUES (?, ?, ?::JSON, ?)", rows)
        assert sorted(con.execute(sql).fetchall()) == [
            ("alternative", True), ("isolated", False), ("outside", False),
            ("paired", True), ("same-day", False),
        ]


def test_promoted_function_cte_can_depend_on_another_definition() -> None:
    """A promoted function CTE may be emitted after the definition it reads."""
    sql, translator = _translate(
        """library Test version '1.0.0'
using FHIR version '4.0.1'

define "Other":
  [Condition]

define "Obs":
  [Observation]

define function Foo(o FHIR.Observation):
  exists("Other")

define "A":
  "Obs" O where Foo(O) or Foo(O) or Foo(O)
"""
    )

    assert ("Foo", "Obs") in translator._context._promoted_cte_keys
    assert translator._context._function_cte_deps[("Foo", "Obs")] == {"Other"}

    other_pos = sql.index('"Other" AS')
    fn_pos = sql.index('"_fn_Foo_Obs_5f33f7" AS')
    consumer_pos = sql.index('"A" AS')
    assert other_pos < fn_pos < consumer_pos
    assert 'FROM "Other" AS sub' in sql


def test_promotes_repeated_calls_on_with_clause_alias() -> None:
    """Repeated function calls on a relationship alias should be promotion candidates."""
    sql, translator = _translate(
        """library Test version '1.0.0'
using FHIR version '4.0.1'

define "Source":
  [Encounter]

define "Related":
  [Encounter]

define function Foo(e FHIR.Encounter):
  e.status = 'finished'

define "A":
  "Source" S
    with "Related" R such that Foo(R) or Foo(R) or Foo(R)
"""
    )

    assert ("Foo", "Related") in translator._context.promoted_functions
    assert ("Foo", "Related") in translator._context._promoted_cte_keys
    assert '"_fn_Foo_Related_978079" AS' in sql
    assert "_fv.patient_id = R.patient_id" in sql
    assert "_fv._row_key = fhirpath_text(R.resource, 'id')" in sql


def test_promotes_repeated_calls_on_retrieve_alias() -> None:
    """Retrieve-backed aliases can be function promotion sources."""
    sql, translator = _translate(
        """library Test version '1.0.0'
using FHIR version '4.0.1'

define function Foo(e FHIR.Encounter):
  e.status = 'finished'

define "A":
  [Encounter] E
    where Foo(E) or Foo(E) or Foo(E)
"""
    )

    assert ("Foo", "Encounter") in translator._context.promoted_functions
    assert ("Foo", "Encounter") in translator._context._promoted_cte_keys
    assert '"_fn_Foo_Encounter_d1e9f9" AS' in sql
    assert "_fv.patient_id = E.patient_id" in sql
    assert "_fv._row_key = fhirpath_text(E.resource, 'id')" in sql


@pytest.mark.parametrize("extra_overload", [False, True])
def test_fluent_wrapper_reuses_an_unambiguous_lookup_for_the_passed_resource_row(
    extra_overload: bool,
) -> None:
    sql, translator = _translate(
        """library Test version '1.0.0'
using FHIR version '4.0.1'
context Patient

define "Encounters": [Encounter]
define "Related": [Encounter] R where R.status = 'in-progress'

define fluent function Foo(enc Encounter):
  enc.status

define fluent function Wrapped(other Encounter, enc Encounter):
  other.status = 'in-progress' and enc.Foo() = 'finished'

define "A":
  "Encounters" E
    with "Related" R such that R.Wrapped(E) or R.Wrapped(E) or R.Wrapped(E)
"""
        + (
            "\ndefine fluent function Foo(obs Observation): obs.status = 'final'\n"
            if extra_overload else ""
        )
    )

    assert ("Foo", "Encounters") in translator.context._promoted_cte_keys
    lookup = generate_function_cte_name("Foo", "Encounters")
    correlation = f'FROM "{lookup}" AS _fv WHERE _fv.patient_id IS NOT DISTINCT FROM E.patient_id'
    if extra_overload:
        assert correlation not in sql
    else:
        assert correlation in sql
        assert "_fv._resource_key IS NOT DISTINCT FROM CAST(E.resource AS VARCHAR)" in sql
        with create_connection() as con:
            con.execute(
                "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            encounters = [
                ("duplicate", "finished"),
                ("duplicate", "finished"),
                ("duplicate", "cancelled"),
                (None, "finished"),
                ("related", "in-progress"),
            ]
            patient = {"resourceType": "Patient", "id": "p1"}
            resources = [patient]
            for identifier, status in encounters:
                encounter = {"resourceType": "Encounter", "status": status}
                if identifier is not None:
                    encounter["id"] = identifier
                resources.append(encounter)
            con.executemany(
                "INSERT INTO resources VALUES (?, ?, ?::JSON, 'p1')",
                [(r.get("id"), r["resourceType"], json.dumps(r)) for r in resources],
            )
            [(patient_id, values)] = con.execute(sql).fetchall()
            assert patient_id == "p1"
            assert len(values) == 2
            assert set(values) == {"Encounter/duplicate", None}


def test_source_resource_type_inference_uses_query_row_shape_not_relationship_retrieves() -> None:
    """A with-clause retrieve should not decide the source definition's row type."""
    library = parse_cql(
        """library Test version '1.0.0'
using FHIR version '4.0.1'

define "Base Encounter":
  [Encounter]

define "Encounter With Procedure":
  "Base Encounter" E
    with [Procedure] P such that P.status = 'completed'
"""
    )
    translator = CQLToSQLTranslator()

    assert translator._get_source_definition_resource_type(library, "Encounter With Procedure") == "Encounter"


def test_choice_case_prunes_dead_temporal_branch_for_concrete_source_type() -> None:
    """Choice-type case expressions should skip incompatible resource branches."""
    sql, _translator = _translate(
        """library Test version '1.0.0'
using FHIR version '4.0.1'

context Patient

define "Procedures":
  [Procedure]

define fluent function ChoiceDate(choice Choice<Procedure, Observation>):
  case
    when choice is Procedure then (choice as Procedure).performed
    when choice is Observation then (choice as Observation).effective
    else null
  end

define "A":
  "Procedures" P
    return P.ChoiceDate()
"""
    )

    assert "= 'Observation'" not in sql
    assert "effective" not in sql
    assert "performed" in sql


def test_promoted_function_emits_transitive_let_ctes_with_resource_row_key() -> None:
    """Let CTEs inside promoted function bodies must be emitted and row-correlated."""
    sql, translator = _translate(
        """library Test version '1.0.0'
using FHIR version '4.0.1'

context Patient

define "Encounters":
  [Encounter]

define function Chain(e FHIR.Encounter):
  e E
    let PeriodValue: E.period,
        PeriodStart: start of PeriodValue,
        PeriodStartCopy: PeriodStart
    return PeriodStartCopy = PeriodStart
      or PeriodStartCopy = PeriodStart
      or PeriodStartCopy = PeriodStart

define "A":
  "Encounters" E
    where Chain(E) or Chain(E) or Chain(E)
"""
    )

    assert ("Chain", "Encounters") in translator._context._promoted_cte_keys

    # Let CTEs may keep MATERIALIZED under the nesting rule (their single
    # reference sits inside the promoted _fn_ Chain CTE body — a nested
    # consumer; see SQLFragment._resolve_materialization, CMS133 guard).
    let_defs = set(re.findall(r'"(_let_[^"]+)" AS (?:MATERIALIZED )?\(', sql))
    let_refs = set(re.findall(r'"(_let_[^"]+)"', sql))
    assert let_refs
    assert let_refs == let_defs

    period_value = next(name for name in let_defs if "PeriodValue" in name)
    function_cte = re.search(r'"(_fn_Chain_Encounters_[^"]+)" AS', sql)
    assert function_cte is not None
    assert sql.index(f'"{period_value}" AS') < function_cte.start()
    assert "AS _row_key" in sql
    assert "_lv._row_key = COALESCE(fhirpath_text(_fns.resource, 'id')" in sql
