"""View-as-join-target (rev 2, S6a): Join.view root joins.

The join target is a MATERIALIZED VIEW (another ViewDefinition's flat
output) per the spec's composition semantics — SQLView-notes: "each
referenced result acts as a virtual table for the referencing query";
"The executing engine may materialise the view's result or inline it;
either approach conforms to this specification."

Pins: parse/validate (view vs resource exclusivity), column-ref routing
(alias.column paths emit SQL column references, not FHIRPath), ON pairs
comparing base FHIRPath to view columns, table resolution (view_tables
map + schema convention), and the monolithic-ConceptMap → flattened
view → event join chain that replaces the element-per-resource form.
"""

import json

import pytest

import fhir4ds
from fhir4ds.viewdef.parser import parse_view_definition
from fhir4ds.viewdef.generator import SQLGenerator
from fhir4ds.viewdef.errors import ValidationError


MONOLITHIC_CONCEPTMAP = {
    "resourceType": "ConceptMap", "id": "supplements", "status": "active",
    "group": [
        {"source": "http://hl7.org/fhir/administrative-gender", "element": [
            {"code": "male", "target": [{"code": "8507", "equivalence": "equivalent"}]},
            {"code": "female", "target": [{"code": "8532", "equivalence": "equivalent"}]}]},
        {"source": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "element": [
            {"code": "IMP", "target": [{"code": "9201", "equivalence": "equivalent"}]},
            {"code": "AMB", "target": [{"code": "9202", "equivalence": "equivalent"}]}]},
    ],
}

PERSON_VIEW_JOIN = {
    "resource": "Patient",
    "select": [{"column": [
        {"name": "person_id", "path": "id", "type": "id"},
        {"name": "gender_concept_id", "path": "cm.concept_id", "type": "string"},
        {"name": "gender_source_value", "path": "gender", "type": "code"},
    ]}],
    "joins": [{
        "name": "cm", "view": "omop_conceptmap", "type": "left",
        "on": [{"path": "gender"}, {"path": "cm.concept_code"}],
    }],
}

# Flattening VD in the S1 conceptmap-view SHAPE: vocabulary at group level,
# concept_code at element level, concept_id at target level (cross-product
# semantics give exactly one row per mapping; %resource re-navigation from
# nested scopes would cross-match ALL elements — the scoping lesson).
CONCEPTMAP_VD = {
    "resource": "ConceptMap",
    "select": [
        {"forEach": "group", "select": [
            {"forEach": "element", "column": [
                {"name": "concept_code", "path": "code", "type": "string"},
            ], "select": [
                {"forEach": "target", "column": [
                    {"name": "concept_id", "path": "code", "type": "string"},
                ]},
            ]},
        ], "column": [
            {"name": "vocabulary_id", "path": "source", "type": "string"},
        ]},
    ],
}


@pytest.fixture()
def conn():
    con = fhir4ds.create_connection()
    con.execute("CREATE OR REPLACE TABLE resources (resource JSON)")
    con.execute("CREATE SCHEMA IF NOT EXISTS omop")
    # flatten the monolithic ConceptMap via a VD, materialize as a view
    cm_vd = parse_view_definition(CONCEPTMAP_VD)
    cm_sql = SQLGenerator(source_table="resources").generate(cm_vd)
    con.execute(f"CREATE OR REPLACE VIEW omop.omop_conceptmap AS\n{cm_sql}")
    return con


class TestJoinViewParsing:
    def test_view_target_parses(self):
        vd = parse_view_definition(PERSON_VIEW_JOIN)
        assert vd.joins[0].view == "omop_conceptmap"
        assert vd.joins[0].resource == ""

    def test_resource_and_view_mutually_exclusive(self):
        with pytest.raises(Exception, match="both"):
            parse_view_definition({
                **PERSON_VIEW_JOIN,
                "joins": [{**PERSON_VIEW_JOIN["joins"][0], "resource": "ConceptMap"}],
            })

    def test_neither_rejected(self):
        bad = {**PERSON_VIEW_JOIN}
        bad["joins"] = [{k: v for k, v in PERSON_VIEW_JOIN["joins"][0].items() if k not in ("view",)}]
        bad["joins"][0].pop("resource", None)
        with pytest.raises(Exception, match="resource.*or.*view|view.*or.*resource"):
            parse_view_definition(bad)

    def test_roundtrip(self):
        vd = parse_view_definition(PERSON_VIEW_JOIN)
        d = vd.joins[0].to_dict()
        assert d["view"] == "omop_conceptmap" and "resource" not in d


class TestViewJoinEmission:
    def test_column_ref_not_fhirpath(self):
        vd = parse_view_definition(PERSON_VIEW_JOIN)
        sql = SQLGenerator(source_table="resources").generate(vd)
        assert '"cm"."concept_id"' in sql
        # the column ref must NOT be wrapped in a fhirpath UDF call
        import re
        assert not re.search(r"fhirpath_text\(\s*\"cm\"", sql)

    def test_on_compares_projection_to_column(self):
        vd = parse_view_definition(PERSON_VIEW_JOIN)
        sql = SQLGenerator(source_table="resources").generate(vd)
        assert "fhirpath_text(t.resource, 'gender')" in sql
        assert 'NULLIF("cm"."concept_code"' in sql or '"cm"."concept_code"' in sql

    def test_default_schema_convention(self):
        vd = parse_view_definition(PERSON_VIEW_JOIN)
        sql = SQLGenerator(source_table="resources").generate(vd)
        assert 'LEFT JOIN "omop"."omop_conceptmap"' in sql

    def test_view_tables_map_overrides(self):
        gen = SQLGenerator(source_table="resources")
        gen._view_tables = {"omop_conceptmap": '"my_schema"."cm_flat"'}
        vd = parse_view_definition(PERSON_VIEW_JOIN)
        sql = gen.generate(vd)
        assert 'LEFT JOIN "my_schema"."cm_flat"' in sql

    def test_where_can_reference_view_column(self):
        con = fhir4ds.create_connection()
        con.execute("CREATE OR REPLACE TABLE resources (resource JSON)")
        con.execute("CREATE SCHEMA IF NOT EXISTS omop")
        cm_vd = parse_view_definition(CONCEPTMAP_VD)
        con.execute(f"CREATE OR REPLACE VIEW omop.omop_conceptmap AS\n"
                    f"{SQLGenerator(source_table='resources').generate(cm_vd)}")
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(MONOLITHIC_CONCEPTMAP)])
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(
            {"resourceType": "Patient", "id": "p1", "gender": "male"})])
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(
            {"resourceType": "Patient", "id": "p2", "gender": "unknown"})])
        vd = parse_view_definition({
            **PERSON_VIEW_JOIN,
            "where": [{"path": "cm.concept_id = '8507'"}],
        })
        sql = SQLGenerator(source_table="resources").generate(vd)
        rows = con.execute(sql).fetchall()
        assert [r[0] for r in rows] == ["p1"]


class TestMonolithicChain:
    """The rev-2 chain: monolithic ConceptMap → flattened view → event join."""

    def test_person_gender_resolution(self, conn):
        conn.execute("INSERT INTO resources VALUES (?)", [json.dumps(MONOLITHIC_CONCEPTMAP)])
        conn.execute("INSERT INTO resources VALUES (?)", [json.dumps(
            {"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1974-12-25"})])
        conn.execute("INSERT INTO resources VALUES (?)", [json.dumps(
            {"resourceType": "Patient", "id": "p2", "gender": "female", "birthDate": "1985-05-06"})])
        vd = parse_view_definition(PERSON_VIEW_JOIN)
        sql = SQLGenerator(source_table="resources").generate(vd)
        rows = sorted(conn.execute(sql).fetchall())
        assert rows == [("p1", "8507", "male"), ("p2", "8532", "female")]

    def test_unmatched_left_join_keeps_row(self, conn):
        conn.execute("INSERT INTO resources VALUES (?)", [json.dumps(MONOLITHIC_CONCEPTMAP)])
        conn.execute("INSERT INTO resources VALUES (?)", [json.dumps(
            {"resourceType": "Patient", "id": "p3", "gender": "other"})])
        vd = parse_view_definition(PERSON_VIEW_JOIN)
        rows = conn.execute(
            SQLGenerator(source_table="resources").generate(vd)).fetchall()
        assert rows == [("p3", None, "other")]

    def test_duplicate_alias_rejected(self):
        with pytest.raises(ValidationError, match="Duplicate join name"):
            parse_and_gen_twice()

    def test_base_alias_conflict_rejected(self):
        vd = parse_view_definition({
            **PERSON_VIEW_JOIN,
            "joins": [{**PERSON_VIEW_JOIN["joins"][0], "name": "t"}],
        })
        with pytest.raises(ValidationError, match="base table alias"):
            SQLGenerator(source_table="resources").generate(vd)


def parse_and_gen_twice():
    vd = parse_view_definition({
        **PERSON_VIEW_JOIN,
        "joins": [PERSON_VIEW_JOIN["joins"][0], PERSON_VIEW_JOIN["joins"][0]],
    })
    return SQLGenerator(source_table="resources").generate(vd)


class TestViewJoinTypedOn:
    """A ``Join.view`` ON over a TYPED view column (v0.0.28 QA-01-001).

    A target ViewDefinition materialises ``column.type``, so its columns are
    real SQL types (INTEGER, DATE, ...), not the VARCHAR text a FHIRPath
    projection produces. The ``NULLIF(<col>, '')`` empty-collection idiom is a
    FHIRPath-text rule and must not be applied to the typed side: doing so asks
    DuckDB to cast the ``''`` literal to the column type and every such join
    failed at bind time with ``Could not convert string '' to INT32``.
    """

    @pytest.fixture()
    def typed_conn(self):
        con = fhir4ds.create_connection()
        con.execute("CREATE OR REPLACE TABLE resources (resource JSON)")
        con.execute(
            "INSERT INTO resources VALUES (?), (?), (?)",
            [
                json.dumps({"resourceType": "Patient", "id": "1",
                            "birthDate": "1990-01-01"}),
                json.dumps({"resourceType": "Patient", "id": "2",
                            "birthDate": "1980-05-05"}),
                # id 3 has no key in the target view: LEFT JOIN keeps it NULL
                json.dumps({"resourceType": "Patient", "id": "3",
                            "birthDate": "2001-12-31"}),
            ],
        )
        con.execute("CREATE SCHEMA IF NOT EXISTS omop")
        con.execute(
            "CREATE OR REPLACE VIEW omop.target_typed AS "
            "SELECT TRY_CAST(json_extract_string(resource, '$.id') AS INTEGER) AS pid, "
            "TRY_CAST(json_extract_string(resource, '$.birthDate') AS DATE) AS bdate, "
            "json_extract_string(resource, '$.id') AS label "
            "FROM resources WHERE json_extract_string(resource, '$.id') <> '3'"
        )
        return con

    @staticmethod
    def _sql(key_path: str, key_column: str, collection: bool = False) -> str:
        column = {"name": "twin", "path": f"tgt.{key_column}"}
        if collection:
            column["collection"] = True
        return SQLGenerator(source_table="resources").generate(parse_view_definition({
            "resource": "Patient",
            "select": [{"column": [{"name": "pid", "path": "id"}, column]}],
            "joins": [{
                "name": "tgt", "view": "target_typed", "type": "left",
                "on": [{"path": key_path}, {"path": f"tgt.{key_column}"}],
            }],
        }))

    def test_join_on_integer_key_column(self, typed_conn):
        # Pre-fix: ConversionException "Could not convert string '' to INT32"
        rows = sorted(typed_conn.execute(self._sql("id", "pid")).fetchall())
        assert rows == [("1", 1), ("2", 2), ("3", None)]

    def test_join_on_date_key_column(self, typed_conn):
        # Pre-fix: "invalid date field format: \"\"" from the same idiom
        rows = sorted(
            (r[0], r[1].isoformat() if r[1] else None)
            for r in typed_conn.execute(self._sql("birthDate", "bdate")).fetchall()
        )
        assert rows == [("1", "1990-01-01"), ("2", "1980-05-05"), ("3", None)]

    def test_empty_string_null_idiom_kept_for_text_side_only(self):
        sql = self._sql("id", "label")
        assert "NULLIF(fhirpath_text(t.resource, 'id'), '')" in sql
        assert "NULLIF(\"tgt\"" not in sql

    def test_a_key_that_cannot_be_cast_is_a_non_match_not_an_abort(self, typed_conn):
        # ARCH-028: the typed side stays bare so DuckDB can coerce, which means
        # a base key that cannot take the column's type raised
        # ConversionException and killed the whole query. A NULL join key
        # matches no row, so TRY() turns it into a non-match. `id` here is the
        # routing key against an INTEGER view column, and 'x1' is not numeric.
        typed_conn.execute(
            "INSERT INTO resources VALUES (?)",
            [json.dumps({"resourceType": "Patient", "id": "x1"})],
        )
        sql = self._sql("id", "pid")
        assert "TRY(" in sql
        rows = sorted(typed_conn.execute(sql).fetchall(), key=lambda r: r[0])
        # Pre-fix this raised: Could not convert string 'x1' to INT32.
        assert rows == [("1", 1), ("2", 2), ("3", None), ("x1", None)]


class TestViewJoinColumnContract:
    """The OUTER column declaration still owns the output schema (QA-01-004).

    A ``<join alias>.<column>`` path is a plain SQL column reference, so the
    projection used to emit it verbatim: ``collection: true`` produced a
    SCALAR (declared schema said array) and a declared ``type`` was a silent
    ``TRY_CAST`` (a mistyped target value became NULL with no error).
    """

    @pytest.fixture()
    def joinable(self):
        con = fhir4ds.create_connection()
        con.execute("CREATE OR REPLACE TABLE resources (resource JSON)")
        con.execute("INSERT INTO resources VALUES (?), (?), (?)", [
            json.dumps({"resourceType": "Patient", "id": "1"}),
            json.dumps({"resourceType": "Patient", "id": "2"}),
            json.dumps({"resourceType": "Patient", "id": "3"}),
        ])
        con.execute("CREATE SCHEMA IF NOT EXISTS omop")
        con.execute(
            "CREATE OR REPLACE VIEW omop.join_target AS SELECT * FROM (VALUES "
            "('1', 'one', 1), ('2', 'two', 2)) AS v(pid_key, pid_text, pid_int)"
        )
        con.execute(
            "CREATE OR REPLACE VIEW omop.join_mistyped AS SELECT * FROM (VALUES "
            "('1', 'oops')) AS v(pid_key, pid_int)"
        )
        return con

    @staticmethod
    def _sql(key_column: str, target_view: str, **column_kwargs) -> str:
        column = {"name": "v", "path": f"tgt.{key_column}", **column_kwargs}
        return SQLGenerator(source_table="resources").generate(parse_view_definition({
            "resource": "Patient",
            "select": [{"column": [{"name": "pid", "path": "id"}, column]}],
            "joins": [{
                "name": "tgt", "view": target_view, "type": "left",
                "on": [{"path": "id"}, {"path": "tgt.pid_key"}],
            }],
        }))

    def test_collection_true_emits_a_list(self, joinable):
        # Pre-fix: VARCHAR scalar ('one', 'two'), not a list
        sql = self._sql("pid_text", "join_target", collection=True)
        assert joinable.execute(sql).description[1][1] == "VARCHAR[]"
        rows = sorted(joinable.execute(sql).fetchall())
        assert rows == [("1", ["one"]), ("2", ["two"]), ("3", [])]

    def test_collection_true_typed_elements(self, joinable):
        sql = self._sql("pid_int", "join_target", collection=True, type="integer")
        assert joinable.execute(sql).description[1][1] == "INTEGER[]"
        rows = sorted(joinable.execute(sql).fetchall())
        assert rows == [("1", [1]), ("2", [2]), ("3", [])]

    def test_declared_type_is_enforced_not_silently_nulled(self, joinable):
        # Pre-fix: TRY_CAST('oops' AS INTEGER) -> NULL with no error
        sql = self._sql("pid_int", "join_mistyped", type="integer")
        with pytest.raises(Exception, match="violates collection=false / declared type integer"):
            joinable.execute(sql).fetchall()

    def test_collection_declared_type_is_enforced_like_the_scalar_branch(self, joinable):
        # ARCH-029: the two cardinalities answered 'a value that cannot carry
        # the declared type' differently — the scalar branch raised, the
        # collection branch let TRY_CAST turn the element into NULL.
        sql = self._sql("pid_int", "join_mistyped", collection=True, type="integer")
        with pytest.raises(Exception, match="violates collection=true / declared type integer"):
            joinable.execute(sql).fetchall()


class TestViewJoinQuotedSchema:
    """A quoting-needing ``view_schema`` must be QUOTED, not rejected (QA-01-003).

    The runner materialises views into any schema name (``"OMOP Schema"`` is
    pinned by ``viewdef/tests/runner/test_runner.py::
    test_run_composition_quoting_needing_schema``), so the generator must be
    able to REFERENCE that schema. A join table reference is a physical
    identifier to quote, not a ``sql-name`` to validate; pre-fix every
    ``Join.view`` under such a schema raised ``ValidationError: Invalid SQL
    identifier: 'OMOP Schema'``.
    """

    VD = {
        "resource": "Patient",
        "select": [{"column": [
            {"name": "pid", "path": "id"},
            {"name": "cm_id", "path": "tgt.concept_id"},
        ]}],
        "joins": [{
            "name": "tgt", "view": "target_view", "type": "left",
            "on": [{"path": "gender"}, {"path": "tgt.concept_code"}],
        }],
    }

    @pytest.mark.parametrize("schema", ["OMOP Schema", "OmopMixed", "select"])
    def test_quoting_needing_schema_generates_and_executes(self, schema):
        import fhir4ds as _fhir4ds
        from fhir4ds.viewdef.utils import quote_sql_identifier

        con = _fhir4ds.create_connection()
        con.execute("CREATE OR REPLACE TABLE resources (resource JSON)")
        con.execute("INSERT INTO resources VALUES (?), (?)", [
            json.dumps({"resourceType": "Patient", "id": "p1", "gender": "male"}),
            json.dumps({"resourceType": "Patient", "id": "p2", "gender": "other"}),
        ])
        quoted_schema = quote_sql_identifier(schema)
        con.execute(f"CREATE SCHEMA IF NOT EXISTS {quoted_schema}")
        con.execute(
            f"CREATE OR REPLACE VIEW {quoted_schema}.\"target_view\" AS "
            "SELECT * FROM (VALUES ('male', '8507'), ('female', '8532')) "
            "AS v(concept_code, concept_id)"
        )

        gen = SQLGenerator(source_table="resources")
        gen.view_schema = schema
        sql = gen.generate(parse_view_definition(self.VD))
        assert f"LEFT JOIN {quoted_schema}.\"target_view\"" in sql
        rows = sorted(con.execute(sql).fetchall())
        assert rows == [("p1", "8507"), ("p2", None)]

class TestViewJoinReviewHardening:
    """Release v0.0.19 code-review hardening: identifier validation on
    view-column references (columns + ON sides) and typed rejection of
    mixed view+base where expressions (previously emitted an operand that
    could not bind, surfacing as an opaque execution error)."""

    def test_view_column_reference_validates_identifier(self):
        from fhir4ds.viewdef.errors import ValidationError
        vd = parse_view_definition({
            "resource": "Patient",
            "select": [{"column": [
                {"name": "x", "path": "cm.concept_id", "type": "string"},
            ]}],
            "joins": [{"name": "cm", "view": "omop_conceptmap", "type": "left",
                       "on": [{"path": "gender"}, {"path": "cm.vocabulary_id"}]}],
        })
        sql = SQLGenerator(source_table="resources").generate(vd)
        assert '"cm"."concept_id"' in sql

    def test_mixed_view_base_where_rejected_typed(self):
        from fhir4ds.viewdef.errors import ValidationError
        vd = parse_view_definition({
            "resource": "Patient",
            "select": [{"column": [{"name": "id", "path": "id"}]}],
            "where": [{"path": "cm.concept_id = gender"}],
            "joins": [{"name": "cm", "view": "omop_conceptmap", "type": "left",
                       "on": [{"path": "gender"}, {"path": "cm.vocabulary_id"}]}],
        })
        with pytest.raises(ValidationError, match="mixes view-join columns"):
            SQLGenerator(source_table="resources").generate(vd)

    def test_view_column_vs_literal_where_still_works(self):
        vd = parse_view_definition({
            "resource": "Patient",
            "select": [{"column": [{"name": "id", "path": "id"}]}],
            "where": [{"path": "cm.concept_id = '8507'"}],
            "joins": [{"name": "cm", "view": "omop_conceptmap", "type": "left",
                       "on": [{"path": "gender"}, {"path": "cm.vocabulary_id"}]}],
        })
        sql = SQLGenerator(source_table="resources").generate(vd)
        assert "\"cm\".\"concept_id\" = '8507'" in sql
