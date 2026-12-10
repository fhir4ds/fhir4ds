"""WP-50 (FHIR4-131) — an aggregate over an INLINE query argument answers like its define.

`Min(([Observation] O return O.valueQuantity.value))` stayed lexicographic on text after
FHIR4-126 fixed `define "V": [Observation] O return O.valueQuantity.value` / `Min("V")`: the
aggregate dispatcher could not learn the element type of an inline query, so it never took the
numeric path. The inline query now takes the type the library's own inference gives the same
query as a define (numeric element types only — see `_static_list_element_types`).

THE REFEREE: Min / Max / Sum / Avg answer the same through both spellings, for a numeric
element type, on both engines, with patients whose values differ. Text order and numeric order
disagree on these numbers, so a text-ordered aggregate is a wrong answer, not a shape.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from . import test_fhir4_126_numeric_element_rows_aggregates as base

_SYSTEM = "http://unitsofmeasure.org"

#: patient -> [(observation id, quantity value, integer)]. Text order ("1000" < "120" < "80" < "9")
#: and numeric order disagree for both patients.
_DATA = {
    "p1": [("o1", 120, 120), ("o2", 80, 80), ("o3", 1000, 1000)],
    "p2": [("o4", 9, 9), ("o5", 900, 900)],
}

_COLUMNS = {}
for _source, _label in (("O.valueQuantity.value", "Qty"), ("O.valueInteger", "Int")):
    for _agg in ("Min", "Max", "Sum", "Avg"):
        _COLUMNS[f"{_agg}{_label}Inline"] = f"{_agg}(([Observation] O return {_source}))"
        _COLUMNS[f"{_agg}{_label}Define"] = f'{_agg}("{_label}")'

LIBRARY = (
    "library WP50 version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
    'define "Qty": [Observation] O return O.valueQuantity.value\n'
    'define "Int": [Observation] O return O.valueInteger\n'
    + "".join(f'define "{name}": {expr}\n' for name, expr in _COLUMNS.items())
)

#: The CQL answers, per patient: (min, max, sum, avg).
_EXPECTED = {
    "p1": (80, 1000, 1200, 400),
    "p2": (9, 900, 909, Decimal("454.5")),
}


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
        "resource JSON, patient_ref VARCHAR)"
    )
    for pid, observations in _DATA.items():
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [pid, "Patient", json.dumps({"resourceType": "Patient", "id": pid}), pid],
        )
        for oid, quantity, integer in observations:
            con.execute(
                "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                [
                    oid,
                    "Observation",
                    json.dumps(
                        {
                            "resourceType": "Observation",
                            "id": oid,
                            "status": "final",
                            "subject": {"reference": f"Patient/{pid}"},
                            "valueQuantity": {
                                "value": quantity,
                                "unit": "mm[Hg]",
                                "code": "mm[Hg]",
                                "system": _SYSTEM,
                            },
                            "valueInteger": integer,
                        }
                    ),
                    pid,
                ],
            )


_ENGINES = {
    "python": base._python_connection,
    "c++": base.no_python_connection,
}


def _patient_rows(con) -> dict[str, dict[str, object]]:
    """patient_id -> {column: value}."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(LIBRARY)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={name: name for name in _COLUMNS}
    )
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    rows = {}
    for row in cursor.fetchall():
        record = dict(zip(names, row))
        rows[record.pop("patient_id")] = record
    return rows


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_inline_and_define_spellings_answer_alike(engine):
    with _ENGINES[engine]() as con:
        _load(con)
        rows = _patient_rows(con)
    assert sorted(rows) == ["p1", "p2"]
    problems = []
    for pid, row in rows.items():
        for source in ("Qty", "Int"):
            for agg in ("Min", "Max", "Sum", "Avg"):
                inline, define = row[f"{agg}{source}Inline"], row[f"{agg}{source}Define"]
                if base._as_decimal(inline) != base._as_decimal(define):
                    problems.append(f"{pid} {agg}({source}): inline={inline!r} define={define!r}")
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_the_answers_are_the_numeric_ones(engine):
    with _ENGINES[engine]() as con:
        _load(con)
        rows = _patient_rows(con)
    for pid, (minimum, maximum, total, average) in _EXPECTED.items():
        got = tuple(
            base._as_decimal(rows[pid][f"{agg}QtyInline"]) for agg in ("Min", "Max", "Sum", "Avg")
        )
        assert got == tuple(
            base._as_decimal(v) for v in (minimum, maximum, total, average)
        ), f"{pid}: {got}"


def test_a_non_numeric_inline_query_is_not_retyped():
    """The widening is numeric-only: a String element keeps its (text-ordered) route."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.expressions import ExpressionTranslator
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(
        "library S version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        'define "S": [Observation] O return O.valueString\n'
    )
    translator = CQLToSQLTranslator()
    translator.translate_library(library)
    query = library.statements[0].expression
    element_types = ExpressionTranslator(translator._context)._static_list_element_types(query)
    assert element_types is None or element_types == {"String"}
