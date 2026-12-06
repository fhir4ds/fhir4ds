"""A ``joins[].view`` names a ViewDefinition NAME, not its label (ARCH-027).

The runner materialises each dependency as a relation named by its
``relatedArtifact.label``, but the generator resolves ``joins[].view`` by the
target ViewDefinition's ``name`` (SQL-on-FHIR ViewDefinition.Joining). The
planner's ``view_tables`` map was keyed by LABEL, so the two agreed only when a
document chose ``label == name`` — exactly what the pinned test did — and any
other naming silently fell back to the ``<view_schema>.<name>`` convention and
failed loud with a Catalog Error.

The map now answers BOTH spellings: the resolved ViewDefinition's ``name`` (what
the generator asks for) and the label (the relation the plan created, and the
only way to reference a target whose ViewDefinition declares no name). Keys are
folded, because the engine folds identifiers.
"""

from __future__ import annotations

import base64
import json

import pytest

from .. import SQLQueryValidationError
from ..runner import plan_sqlquery, plan_sqlquery_parts
from .builders import sqlquery_dict

PATIENT_ROWS = [
    {"resourceType": "Patient", "id": "p1", "gender": "male"},
    {"resourceType": "Patient", "id": "p2", "gender": "female"},
]


def _sqlview_dict(*, url: str, sql: str, related) -> dict:
    return {
        "resourceType": "Library",
        "id": url.split("/")[-1],
        "url": url,
        "meta": {"profile": [
            "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"]},
        "status": "active",
        "type": {"coding": [{"code": "sql-view"}]},
        "content": [{
            "contentType": "application/sql",
            "data": base64.b64encode(sql.encode()).decode("ascii"),
        }],
        "relatedArtifact": related,
    }


def _genders_view(*, name: str | None) -> dict:
    vd = {
        "url": "https://example.org/vd/genders",
        "resource": "Patient",
        "select": [{"column": [
            {"name": "code", "path": "gender", "type": "string"},
            {"name": "label", "path": "gender", "type": "string"},
        ]}],
    }
    if name is not None:
        vd["name"] = name
    return vd


def _base_view(*, view_ref: str) -> dict:
    return {
        "url": "https://example.org/vd/base",
        "resource": "Patient",
        "select": [{"column": [
            {"name": "pid", "path": "id", "type": "string"},
            {"name": "gender_label", "path": "tgt.label", "type": "string"},
        ]}],
        "joins": [{
            "name": "tgt", "view": view_ref, "type": "left",
            "on": [{"path": "gender"}, {"path": "tgt.code"}],
        }],
    }


def _library() -> dict:
    # Declaration order: the join target first (CREATE VIEW binds its body
    # immediately, so the target must exist before its consumer is created).
    return sqlquery_dict(
        url="https://example.org/SQL/JoinByName",
        sql="SELECT pid, gender_label FROM base ORDER BY pid",
        related=[
            {"type": "depends-on", "label": "genders",
             "resource": "https://example.org/vd/genders"},
            {"type": "depends-on", "label": "base",
             "resource": "https://example.org/vd/base"},
        ],
    )


def _deps(*, name: str | None, view_ref: str) -> dict:
    return {
        "https://example.org/vd/genders": _genders_view(name=name),
        "https://example.org/vd/base": _base_view(view_ref=view_ref),
    }


def test_join_resolves_the_view_definition_name_not_only_the_label():
    # label 'genders', ViewDefinition name 'genders_flat': pre-fix the plan
    # emitted `LEFT JOIN "omop"."genders_flat"` and could not execute.
    plan = plan_sqlquery(
        _library(), _deps(name="genders_flat", view_ref="genders_flat"),
        source_table="resources")
    base = next(v for v in plan["views"] if v["label"] == "base")
    assert 'LEFT JOIN "genders"' in base["sql"]
    assert '"omop"' not in base["sql"]


def test_join_by_name_executes_end_to_end(duckdb_con):
    for row in PATIENT_ROWS:
        duckdb_con.execute("INSERT INTO resources VALUES (?::JSON)", [json.dumps(row)])
    plan = plan_sqlquery(
        _library(), _deps(name="genders_flat", view_ref="genders_flat"),
        source_table="resources")
    for ddl in plan["ddl"]:
        duckdb_con.execute(ddl)
    assert duckdb_con.execute(plan["sql"]).fetchall() == [
        ("p1", "male"), ("p2", "female"),
    ]


def test_the_label_spelling_still_resolves():
    # A target ViewDefinition that declares no name can only be referenced by
    # the label the plan created.
    plan = plan_sqlquery(
        _library(), _deps(name=None, view_ref="genders"), source_table="resources")
    base = next(v for v in plan["views"] if v["label"] == "base")
    assert 'LEFT JOIN "genders"' in base["sql"]


def test_the_join_reference_is_folded_like_the_engine_folds_it():
    # `Join.view` in another case still denotes the one relation.
    plan = plan_sqlquery(
        _library(), _deps(name="genders_flat", view_ref="GENDERS_FLAT"),
        source_table="resources")
    base = next(v for v in plan["views"] if v["label"] == "base")
    assert 'LEFT JOIN "genders"' in base["sql"]


def test_an_ambiguous_view_name_is_refused_not_guessed():
    # Two siblings whose ViewDefinition names fold together: the plan cannot
    # know which relation a Join.view means, so it must say so rather than pick.
    library = sqlquery_dict(
        url="https://example.org/SQL/Ambiguous",
        sql='SELECT pid FROM "base"',
        related=[
            {"type": "depends-on", "label": "first",
             "resource": "https://example.org/vd/first"},
            {"type": "depends-on", "label": "second",
             "resource": "https://example.org/vd/second"},
            {"type": "depends-on", "label": "base",
             "resource": "https://example.org/vd/base"},
        ],
    )
    deps = {
        "https://example.org/vd/first": _genders_view(name="genders_flat"),
        "https://example.org/vd/second": _genders_view(name="Genders_Flat"),
        "https://example.org/vd/base": _base_view(view_ref="genders_flat"),
    }
    with pytest.raises(SQLQueryValidationError, match="name"):
        plan_sqlquery(library, deps, source_table="resources")


def test_parts_plan_against_the_same_relation_map_as_the_whole_plan(duckdb_con):
    """`plan_sqlquery_parts` must reproduce the whole plan for a by-NAME join.

    A part is generated from the plan-wide relation map, and that map is a
    property of the DOCUMENT: a sibling part's ViewDefinition name is a key in
    it, because the full plan teaches the map each name as it resolves the
    entry. Building the map from the requested labels alone sent the generator
    to its ``<view_schema>.<name>`` fallback, so the parts plan emitted
    ``LEFT JOIN "omop"."genders_flat"`` where the whole plan emitted
    ``LEFT JOIN "genders"`` and could not be applied at all (QA-10-001).
    """
    library, deps = _library(), _deps(name="genders_flat", view_ref="genders_flat")
    whole = plan_sqlquery(library, deps, source_table="resources")
    parts = plan_sqlquery_parts(library, deps, parts=[0, 1, "query"], source_table="resources")

    assert [v["create_sql"] for v in parts["views"]] == whole["ddl"]
    assert _stripped(parts["views"]) == _stripped(whole["views"])

    # ...and the plan the parts path returns is APPLICABLE on its own: replaying
    # its own DDL answers the same rows the whole plan does (the defect
    # surfaced as `CatalogException: schema "omop" does not exist` here).
    for row in PATIENT_ROWS:
        duckdb_con.execute("INSERT INTO resources VALUES (?::JSON)", [json.dumps(row)])
    for view in parts["views"]:
        duckdb_con.execute(view["create_sql"])
    assert duckdb_con.execute(parts["sql"]).fetchall() == [
        ("p1", "male"),
        ("p2", "female"),
    ]


def test_parts_plan_against_the_same_relation_map_one_part_at_a_time(duckdb_con):
    """The map carries a sibling's name even when only the reader is requested.

    The browser plans ONE stale block at a time (`parts=[index]`), so the
    consumer's own part has to resolve the target by name on its own.
    """
    library, deps = _library(), _deps(name="genders_flat", view_ref="genders_flat")
    whole = plan_sqlquery(library, deps, source_table="resources")
    base = plan_sqlquery_parts(library, deps, parts=[1], source_table="resources")

    assert [v["create_sql"] for v in base["views"]] == [
        v["create_sql"] for v in whole["views"] if v["label"] == "base"
    ]
    for row in PATIENT_ROWS:
        duckdb_con.execute("INSERT INTO resources VALUES (?::JSON)", [json.dumps(row)])
    # The sibling's relation is created by its own part, exactly as the cache
    # replays it; then the reader's part answers.
    genders = plan_sqlquery_parts(library, deps, parts=[0], source_table="resources")
    for view in [*genders["views"], *base["views"]]:
        duckdb_con.execute(view["create_sql"])
    assert duckdb_con.execute(whole["sql"]).fetchall() == [
        ("p1", "male"),
        ("p2", "female"),
    ]


def _stripped(views):
    """The planned views without the adapter-only fields, for equality."""
    return [{k: v[k] for k in ("label", "resource", "sql", "create_sql", "drop_sql", "columns_sql")} for v in views]
