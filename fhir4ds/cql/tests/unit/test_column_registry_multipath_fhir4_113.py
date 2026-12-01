"""FHIR4-113(ii): a precomputed column must be REACHABLE, and only for the path it IS.

`ColumnRegistry.lookup` compared ``ColumnInfo.fhirpath == fhirpath``, while the
writer stored ``fhirpath=", ".join(col_def.paths)``. No single path equals a
joined string, so any column built from more than one path could never be found
and every navigation fell back to an inline ``fhirpath_text``.

The fix has two halves:

1. ``ColumnInfo.paths`` + ``ColumnInfo.answers()``: a column answers a FHIRPath
   expression only when that expression is its WHOLE path set.
2. ``column_generation._sanctioned_paths_for_column``, which stops unrelated
   nested elements from JOINING a column's path set in the first place.

Half 2 is what actually buys the win, and the "obvious" version of half 1 is
WRONG. ``property_to_column_name`` reduces a path to its LAST segment, so
``gender`` and ``contact.gender`` both map to column ``gender`` and were
COALESCEd together; that column returns the CONTACT's gender, so serving
``gender`` from it (membership matching over ``paths``) hands back the wrong
VALUE. Same shape for the US-Core blood-pressure ``value_quantity`` column:
``COALESCE(where(8462-4), where(8480-6))`` answers a systolic request with the
diastolic value whenever both components are present, and made CMS22 a Binder
Error (``intervalContains(VARCHAR, DOUBLE)``) once read.

Once a collided column is reduced to its own path it becomes a truthful
single-path column — and because ``lookup`` can now reach it, the column is
actually USED instead of being computed and thrown away.
"""

from __future__ import annotations

import json

import duckdb
import pytest

from fhir4ds.cql.translator import translate_cql
from fhir4ds.cql.translator.column_generation import (
    build_column_definitions,
    property_to_column_name,
)
from fhir4ds.cql.translator.column_registry import ColumnInfo, ColumnRegistry
from fhir4ds.cql.translator.cte_builder import _build_column_value_expression
from fhir4ds.cql.translator.fhir_schema import FHIRSchemaRegistry


# ---------------------------------------------------------------------------
# lookup(): membership over paths, equity fallback for legacy constructions
# ---------------------------------------------------------------------------

def test_lookup_answers_only_the_columns_whole_path_set() -> None:
    """A multi-path column is a COALESCE; it answers NONE of its arms.

    The value belongs to whichever arm is non-null first, so serving any single
    arm from it would hand back the wrong element.
    """
    registry = ColumnRegistry()
    registry.register_cte(
        "Observation",
        {
            "both_arms": ColumnInfo(
                column_name="both_arms",
                fhirpath="armOne, armTwo",
                sql_type="VARCHAR",
                paths=("armOne", "armTwo"),
            ),
            "one_arm": ColumnInfo(
                column_name="one_arm",
                fhirpath="armThree",
                sql_type="VARCHAR",
                paths=("armThree",),
            ),
        },
    )

    assert registry.lookup("Observation", "armOne") is None
    assert registry.lookup("Observation", "armTwo") is None
    assert registry.lookup("Observation", "armThree") == "one_arm"
    assert registry.lookup("Observation", "armOne, armTwo") is None


def test_lookup_keeps_working_for_a_column_built_without_paths() -> None:
    """Older constructions (and tests) set only `fhirpath`; equality must hold."""
    registry = ColumnRegistry()
    registry.register_cte(
        "Observation",
        {"status": ColumnInfo("status", "status", "VARCHAR")},
    )

    assert registry.lookup("Observation", "status") == "status"
    assert registry.lookup("Observation", "effective") is None


# ---------------------------------------------------------------------------
# The writer: a name collision must not become a column's path set
# ---------------------------------------------------------------------------

def _patient_column_defs(paths: set[str]):
    schema = FHIRSchemaRegistry()
    schema.load_resource("Patient")
    kept = {
        p
        for p in paths
        if schema.is_valid_precomputed_column(
            "Patient",
            property_to_column_name(
                p,
                resource_type="Patient",
                fhir_schema=schema,
                column_mappings=schema.column_mappings,
            ),
        )
    }
    return schema, build_column_definitions(
        "Patient",
        kept,
        fhir_schema=schema,
        column_mappings=schema.column_mappings,
        choice_type_prefixes=schema.choice_type_prefixes,
    )


def test_last_segment_collision_does_not_join_a_column() -> None:
    """`contact.gender` maps to column `gender`; it must not JOIN that column.

    Left in the group it produced
    ``COALESCE(fhirpath_text(r,'contact.gender'), fhirpath_text(r,'gender'))``
    — a column named `gender` holding a contact's gender.
    """
    _, defs = _patient_column_defs({"gender", "contact.gender"})

    assert defs["gender"].paths == ["gender"], (
        "the gender column answers `gender` only; `contact.gender` is a "
        f"different element that merely collided on the name: {defs['gender'].paths!r}"
    )


def test_colliding_column_serves_the_patients_own_gender_not_a_contacts() -> None:
    """The value the column serves after the fix — the assertion that fails if
    foreign paths are readmitted to the group."""
    patient = {
        "resourceType": "Patient",
        "id": "p1",
        "gender": "female",
        "contact": [{"gender": "male", "name": [{"family": "Kin"}]}],
    }
    _, defs = _patient_column_defs({"gender", "contact.gender"})

    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        from fhir4ds.cql.duckdb import register

        register(con, include_fhirpath=True)
        con.execute("CREATE TABLE resources (patient_id VARCHAR, resource JSON)")
        con.execute("INSERT INTO resources VALUES ('p1', ?)", [json.dumps(patient)])

        column_sql = _build_column_value_expression(defs["gender"]).to_sql()
        served = con.execute(f"SELECT {column_sql} FROM resources AS r").fetchone()[0]
        own = con.execute("SELECT fhirpath_text(resource,'gender') FROM resources").fetchone()[0]
        contact = con.execute("SELECT fhirpath_text(resource,'contact.gender') FROM resources").fetchone()[0]
    finally:
        con.close()

    assert own == "female" and contact == "male"
    assert served == own, (
        f"column served {served!r}; it must serve the patient's own gender "
        f"({own!r}), never a contact's ({contact!r})"
    )


# ---------------------------------------------------------------------------
# End to end: the emitted SQL READS the column
# ---------------------------------------------------------------------------

def test_translated_sql_reads_the_precomputed_column() -> None:
    """Before the fix this define emitted `fhirpath_text(P.resource, 'gender')`.

    The library must reference BOTH colliding paths: only then does the writer
    build a multi-path `gender` column, which is exactly the case that was
    unreachable. (With `P.gender` alone the group is already single-path and
    the column was always readable.)
    """
    cql = """
library ColumnReachability version '1.0'
using FHIR version '4.0.1'
context Patient
define "PatientGender": [Patient] P where P.contact.gender is not null return P.gender
"""
    sql = translate_cql(cql)["PatientGender"].to_sql()

    assert "P.gender" in sql, f"the precomputed column must be READ, got: {sql}"
    assert "fhirpath_text(P.resource, 'gender')" not in sql, (
        f"navigation fell back to FHIRPath despite a usable column: {sql}"
    )


def test_a_multi_path_column_is_registered_with_all_its_paths() -> None:
    """The writer half: ColumnInfo.paths is populated from col_def.paths."""
    from fhir4ds.cql.translator import column_registry as cr

    seen: dict = {}
    original = cr.ColumnRegistry.register_cte

    def capture(self, cte_name, columns):
        seen[cte_name] = columns
        return original(self, cte_name, columns)

    cr.ColumnRegistry.register_cte = capture
    try:
        translate_cql(
            """
library Paths version '1.0'
using FHIR version '4.0.1'
context Patient
define "Q": [Observation] O return O.code.coding.code
"""
        )
    finally:
        cr.ColumnRegistry.register_cte = original

    observation = next(
        (cols for cte_name, cols in seen.items() if cte_name.startswith("Observation")),
        None,
    )
    assert observation, f"no Observation CTE registered: {list(seen)}"
    for name, info in observation.items():
        if not info.fhirpath:
            continue
        if "code" in name:
            assert info.paths, f"column {name} carries no paths: {info!r}"
            assert info.fhirpath.replace(", ", "") == "".join(info.paths), (
                f"fhirpath rendering and paths disagree for {name}: "
                f"{info.fhirpath!r} vs {info.paths!r}"
            )
