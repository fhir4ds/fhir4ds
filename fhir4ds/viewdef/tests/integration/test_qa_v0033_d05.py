"""v0.0.33 QA, Domain 5 — ViewDefinition generation defects (QA-D05-001/002/003/005).

Every test EXECUTES the generated SQL on a real DuckDB connection: both
MEDIUM findings generated successfully and failed only at execution.

``QA-D05-001`` ``collection: true`` on a bare ``$this`` / ``%context`` column
returned the scalar focus. SQL-on-FHIR v2 ``column.collection`` makes the
column "a list of the values" whatever the path; a ``unionAll`` with a real
list branch then failed at bind time.

``QA-D05-002`` a Decimal literal in a ``forEach`` expression made the unnest
alias start with a digit (DuckDB ``ParserException`` at execution).

``QA-D05-003`` a scalar column yielding several primitive values reported
"non-primitive outputs require column.type"; the error must name the
cardinality.

``QA-D05-005`` a root join whose ON key is multi-valued silently joined on
the first value; the S0 bound is equality of scalar FHIRPath projections.
"""

import json

import duckdb
import pytest

import fhir4ds
from fhir4ds.viewdef import SQLGenerator, parse_view_definition

PATIENT = {
    "resourceType": "Patient",
    "id": "p1",
    "name": [{"family": "A", "prefix": ["Dr"]}],
}
BARE_PATIENT = {"resourceType": "Patient", "id": "p2", "gender": "male"}
OBSERVATION = {
    "resourceType": "Observation",
    "id": "o1",
    "status": "final",
    "code": {"text": "x"},
    "component": [
        {"code": {"text": "a"}, "valueQuantity": {"value": 2.5}},
        {"code": {"text": "b"}, "valueQuantity": {"value": 1}},
    ],
}
MULTI_CODE_OBSERVATION = {
    "resourceType": "Observation",
    "id": "o2",
    "status": "final",
    "code": {"text": "x"},
    "category": [{"coding": [{"code": "c1"}, {"code": "c2"}]}],
}


def _connection(*resources: dict) -> duckdb.DuckDBPyConnection:
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    for resource in resources:
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(resource)])
    return con


def _run(view_definition: dict, *resources: dict) -> list[tuple]:
    con = _connection(*resources)
    parsed = parse_view_definition(view_definition)
    sql = SQLGenerator(source_table="resources").generate(parsed)
    return con.execute(sql).fetchall()


def _this_column() -> dict:
    return {"path": "$this", "name": "c", "collection": True, "type": "string"}


class TestQAD05001CollectionOnBareThis:
    @pytest.mark.parametrize("iterator", ["forEach", "forEachOrNull"])
    @pytest.mark.parametrize("path", ["$this", "%context"])
    def test_bare_focus_collection_is_a_one_element_list(self, iterator, path):
        column = {**_this_column(), "path": path}
        view = {
            "resource": "Patient",
            "select": [{iterator: "name.prefix", "column": [column]}],
        }
        rows = _run(view, PATIENT, BARE_PATIENT)
        assert rows[0] == (["Dr"],)
        if iterator == "forEachOrNull":
            assert rows[1] == (None,)  # SOF-VD-05: a null row keeps NULL, not []

    def test_union_with_a_list_branch_binds(self):
        """The QA reproducer: the scalar branch made the union VARCHAR vs VARCHAR[]."""
        view = {
            "resource": "Patient",
            "select": [{
                "forEachOrNull": "name",
                "column": [{"path": "%rootResource.id", "name": "pid"}],
                "select": [{
                    "forEachOrNull": "given",
                    "column": [{"path": "$this", "name": "g"}],
                    "unionAll": [{
                        "column": [
                            {"path": "%rootResource.gender", "name": "r", "collection": True},
                        ],
                    }],
                }],
            }],
        }
        patient = {
            "resourceType": "Patient", "id": "u1",
            "name": [{"family": "A", "given": ["g1"]}],
            "gender": "male",
        }
        rows = _run(view, patient, BARE_PATIENT)
        assert sorted(rows, key=str) == [("p2", None, ["male"]), ("u1", "g1", ["male"])]

    def test_collection_this_of_complex_elements_needs_a_type(self):
        """Same rule as every other collection path: complex elements need column.type."""
        base = {"resource": "Observation", "select": [{"forEach": "component", "column": []}]}
        typed = {
            **base,
            "select": [{
                "forEach": "component",
                "column": [
                    {"path": "$this", "name": "c", "collection": True, "type": "BackboneElement"},
                ],
            }],
        }
        rows = _run(typed, OBSERVATION)
        assert len(rows) == 2
        assert all(isinstance(row[0], list) and len(row[0]) == 1 for row in rows)
        untyped = {
            **base,
            "select": [{
                "forEach": "component",
                "column": [{"path": "$this", "name": "c", "collection": True}],
            }],
        }
        with pytest.raises(duckdb.InvalidInputException, match="require column.type"):
            _run(untyped, OBSERVATION)


class TestQAD05002AliasFromDecimalLiteral:
    def test_decimal_comparison_in_iterator_executes(self):
        view = {
            "resource": "Observation",
            "select": [{
                "forEach": "component.where(valueQuantity.value > 1.5)",
                "column": [{"path": "code.text", "name": "w"}],
            }],
        }
        assert _run(view, OBSERVATION) == [("a",)]

    def test_decimal_literal_in_iterator_executes(self):
        view = {
            "resource": "Patient",
            "select": [{"forEach": "name.where(1.5 > 1).given", "column": [_this_column()]}],
        }
        patient = {"resourceType": "Patient", "id": "g", "name": [{"given": ["a", "b"]}]}
        rows = _run(view, patient)
        assert [row[0][0] for row in rows] == ["a", "b"]

    def test_alias_is_always_a_valid_identifier(self):
        view = {
            "resource": "Observation",
            "select": [{
                "forEach": "component.where(valueQuantity.value > 1.5)",
                "column": [{"path": "code.text", "name": "w"}],
            }],
        }
        generator = SQLGenerator(source_table="resources")
        sql = generator.generate(parse_view_definition(view))
        assert "AS path5__elem_0," in sql
        assert "AS path5__elem_0__row_index" in sql


class TestQAD05003CardinalityMessage:
    def test_multiple_primitives_name_the_cardinality(self):
        view = {
            "resource": "Observation",
            "select": [{"column": [{"path": "category.coding.code", "name": "c"}]}],
        }
        with pytest.raises(duckdb.InvalidInputException, match="yields more than one value") as excinfo:
            _run(view, MULTI_CODE_OBSERVATION)
        assert "non-primitive outputs require column.type" not in str(excinfo.value)
        assert "collection=true" in str(excinfo.value)

    def test_single_value_still_passes(self):
        view = {
            "resource": "Observation",
            "select": [{"column": [{"path": "category.coding.code", "name": "c"}]}],
        }
        assert _run(view, OBSERVATION) == [(None,)]


def _join(join_type: str) -> dict:
    return {
        "resource": "Patient",
        "select": [{"column": [{"path": "id", "name": "i"}, {"path": "obs.id", "name": "o"}]}],
        "joins": [{
            "name": "obs",
            "resource": "Observation",
            "type": join_type,
            "on": [{"path": "identifier.value"}, {"path": "obs.identifier.value"}],
        }],
    }


def _patient(pid: str, *values: str) -> dict:
    return {"resourceType": "Patient", "id": pid, "identifier": [{"value": v} for v in values]}


def _observation(oid: str, *values: str) -> dict:
    return {
        "resourceType": "Observation", "id": oid, "status": "final", "code": {"text": "x"},
        "identifier": [{"value": v} for v in values],
    }


class TestQAD05005ScalarJoinKey:
    @pytest.mark.parametrize("join_type", ["inner", "left"])
    def test_scalar_keys_join(self, join_type):
        assert _run(_join(join_type), _patient("a", "i1"), _observation("o", "i1")) == [("a", "o")]

    @pytest.mark.parametrize("join_type", ["inner", "left"])
    @pytest.mark.parametrize(
        "patient, observation",
        [
            (_patient("a", "i1", "i2"), _observation("o", "i1")),  # base side, matching
            (_patient("a", "i1"), _observation("o", "i1", "i2")),  # joined side, matching
            (_patient("a", "i1"), _observation("o", "i9", "i8")),  # joined side, NO match
            (_patient("a", "i7", "i8"), _observation("o", "i1")),  # base side, NO match
        ],
    )
    def test_multi_valued_key_aborts_even_when_it_matches_nothing(self, join_type, patient, observation):
        with pytest.raises(duckdb.InvalidInputException, match="yields more than one value"):
            _run(_join(join_type), patient, observation)

    def test_error_names_the_join_and_the_key(self):
        with pytest.raises(duckdb.InvalidInputException, match=r"Join 'obs' ON key 'identifier.value'"):
            _run(_join("inner"), _patient("a", "i1", "i2"), _observation("o", "i1"))

    def test_singleton_accessor_is_a_scalar_key(self):
        view = _join("inner")
        view["joins"][0]["on"] = [
            {"path": "identifier.first().value"}, {"path": "obs.identifier.value"},
        ]
        # .first() of [i1, i2] is i1: the scalar key matches.
        assert _run(view, _patient("a", "i1", "i2"), _observation("o", "i1")) == [("a", "o")]

    def test_view_target_join_keeps_its_typed_comparison(self):
        """A view column side is a typed SQL column: the ON stays the TRY(...) form."""
        generator = SQLGenerator(source_table="resources")
        generator._view_join_aliases = {"tgt"}
        on_sql = generator._generate_join_on(
            [{"path": "id"}, {"path": "tgt.pid_key"}], "tgt",
        )
        assert on_sql.startswith("TRY(")
        assert "error(" not in on_sql
