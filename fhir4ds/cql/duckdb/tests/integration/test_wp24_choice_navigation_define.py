"""WP-24, first half — a single-valued CHOICE navigation define is the scalar it holds.

`define "D": Patient.deceased`: `deceased` is 0..1 in the FHIR R4 schema and its type is a
choice (Boolean or DateTime). The define was filed `List<Any>` (a stored list), so every
scalar consumer read a one-element list — and answered SILENTLY WRONG, not a binder error:
`"D" is Boolean` was False for a patient whose `deceasedBoolean` is true, `exists {"D"}`
was True for a patient with no deceased value, `Count({"D"})` was 1 for everyone. Eleven of
thirteen operand positions were wrong.

Two changes close it:

* the define is typed `Choice<Boolean, DateTime>` and keeps its scalar extraction
  (`inference.py::_navigation_scalar_cql_type`, the WP-49 rule extended to a choice);
* a reference to it is the navigation it names at `is` / `as` and the other operand
  positions (`_operators.py::_navigation_holds_one_element`, FHIR4-105 extended to a
  single-valued choice).

THE REFEREE: the define spelling and the inline spelling answer the SAME thing — value and
SQL type — at every operand position, per patient, on both engines, with patients whose
values differ by choice arm (Boolean true, Boolean false, DateTime, absent).

The SECOND half of the card — a chain whose root is not a FHIR type name
(`First([Patient]).name.family`) — is typed as ONE element of the retrieve it selects from, so
it is the same element as `Patient.name.family` (`List<String>`).

One defect found while measuring it is NOT this card and is a strict xfail here so it is seen:
a list selector around a stored-list define reference builds a nested list.
"""

from __future__ import annotations

from contextlib import contextmanager

import duckdb
import pytest

from .wasm_runtime_helpers import no_python_connection

_HEADER = "library WP24 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"

_PATIENTS = [
    ("p1", ""),  # absent
    ("p2", '"deceasedBoolean": [true]'),
    ("p3", '"deceasedDateTime": ["2020-05-01T10:00:00Z"]'),
    ("p4", '"deceasedBoolean": [false]'),
]

#: operand positions valid for a choice value; ``{d}`` is the source
_POSITIONS = [
    ("plain", "{d}"),
    ("is-bool", "{d} is Boolean"),
    ("as-bool", "({d} as Boolean) = true"),
    ("as-date-time", "year from ({d} as FHIR.dateTime)"),
    ("is-not-null", "{d} is not null"),
    ("is-null", "{d} is null"),
    ("exists", "exists {{ {d} }}"),
    ("coalesce", "Coalesce({d} as Boolean, false)"),
    ("if", "if ({d} as Boolean) then 'dead' else 'alive'"),
    ("tuple", "Tuple {{ v: {d} as Boolean }}"),
    ("count", "Count({{ {d} }})"),
    ("not", "not ({d} as Boolean)"),
]


def _library(source: str) -> str:
    defines = ['define "D": ' + source]
    for label, template in _POSITIONS:
        defines.append(f'define "D {label}": ' + template.format(d='"D"'))
        defines.append(f'define "I {label}": ' + template.format(d=source))
    return _HEADER + "\n".join(defines) + "\n"


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(resourceType VARCHAR, id VARCHAR, "
        "patient_ref VARCHAR, resource VARCHAR)"
    )
    for pid, extra in _PATIENTS:
        body = '"resourceType":"Patient","id":"%s"' % pid + ("," + extra if extra else "")
        con.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", ["Patient", pid, pid, "{" + body + "}"])


@contextmanager
def _engine(engine: str):
    """A loaded Patient table on the Python-supplement engine or the C++-only engine."""
    if engine == "python":
        import fhir4ds

        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        try:
            fhir4ds.register(con)
            _load(con)
            yield con
        finally:
            con.close()
    else:
        with no_python_connection() as con:
            _load(con)
            yield con


def _run(con, cql: str, names: list[str]):
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(cql)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={n: n for n in names}, parameters={}, patient_ids=None
    )
    rows = con.execute(sql).df().sort_values("patient_id").reset_index(drop=True)
    types = {
        n: con.execute(f'SELECT DISTINCT typeof("{n}") FROM ({sql}) s').fetchall()
        for n in names
    }
    return translator, rows, types


_ALL = [name for label, _ in _POSITIONS for name in (f"D {label}", f"I {label}")]


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_the_define_and_the_inline_navigation_answer_alike(engine):
    with _engine(engine) as con:
        _, rows, types = _run(con, _library("Patient.deceased"), _ALL)
    problems = []
    for label, _ in _POSITIONS:
        d, i = f"D {label}", f"I {label}"
        for pid, a, b in zip(rows["patient_id"], rows[d], rows[i]):
            if str(a) != str(b):
                problems.append(f"{label} {pid}: define={a!r} inline={b!r}")
        if [t[0] for t in types[d]] != [t[0] for t in types[i]]:
            problems.append(f"{label}: types {types[d]} vs {types[i]}")
    assert not problems, "\n".join(problems)


def test_the_answers_are_the_patients_own():
    with _engine("python") as con:
        _, rows, _ = _run(
            con,
            _library("Patient.deceased"),
            ["D", "D is-bool", "D is-null", "D exists", "D count"],
        )
    # p1 absent, p2 Boolean true, p3 DateTime, p4 Boolean false. The plain value is text
    # on the Python engine and a Boolean on the C++-only one, so compare as text.
    assert [str(v).lower() for v in rows["D"]] == ["none", "true", "2020-05-01t10:00:00z", "false"]
    assert [bool(v) for v in rows["D is-bool"]] == [False, True, False, True]
    assert [bool(v) for v in rows["D is-null"]] == [True, False, False, False]
    assert [bool(v) for v in rows["D exists"]] == [False, True, True, True]
    assert [int(v) for v in rows["D count"]] == [0, 1, 1, 1]


def test_the_define_is_filed_as_a_scalar_choice():
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    translator = CQLToSQLTranslator()
    translator.translate_library(parse_cql(_HEADER + 'define "D": Patient.deceased\n'))
    meta = translator._context.definition_meta["D"]
    assert meta.cql_type == "Choice<Boolean, DateTime>"
    assert meta.stores_list_value is False
    assert meta.has_resource is False


def test_a_multi_valued_choice_is_still_a_list():
    """The change can only replace the untyped placeholder of a SINGLE-valued choice."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    translator = CQLToSQLTranslator()
    translator.translate_library(parse_cql(_HEADER + 'define "Ext": Patient.extension.value\n'))
    meta = translator._context.definition_meta["Ext"]
    assert meta.has_resource is False
    assert str(meta.cql_type).startswith("List<")


def test_a_choice_typed_define_is_not_filed_as_a_resource():
    """`Any` is read as a resource type; a choice scalar must not be."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    translator = CQLToSQLTranslator()
    translator.translate_library(parse_cql(
        _HEADER + 'define "D": Patient.deceased\ndefine "Alias": "D"\n'))
    meta = translator._context.definition_meta["Alias"]
    assert meta.has_resource is False
    assert meta.value_column == "value"


def test_a_navigation_off_a_single_element_root_is_typed_as_its_sibling():
    """The second half: `First([Patient]).name.family` is ONE Patient's family names, so it
    is the same element as `Patient.name.family` (`List<String>`), not an untyped list."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    translator = CQLToSQLTranslator()
    translator.translate_library(parse_cql(
        _HEADER
        + 'define "Fam": First([Patient]).name.family\n'
        + 'define "Giv": First([Patient]).name.given\n'
        + 'define "Idx": ([Patient])[0].name.family\n'
        + 'define "Sib": Patient.name.family\n'
        + 'define "OffList": First({1, 2}).name.family\n'
    ))
    meta = translator._context.definition_meta
    assert meta["Fam"].cql_type == "List<String>"
    assert meta["Giv"].cql_type == "List<String>"
    assert meta["Idx"].cql_type == "List<String>"
    assert meta["Sib"].cql_type == "List<String>"
    # a root that does not select from a retrieve is still untyped
    assert meta["OffList"].cql_type == "List<Any>"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Not WP-24: a list selector around a stored-list define reference builds a NESTED "
        "list (First({\"G\"}) is the whole list, exists({\"G\"}) True with no values) "
        "for every stored-list define, typed or not."
    ),
)
def test_a_list_selector_around_a_stored_list_define_is_flat():
    with _engine("python") as con:
        cql = _HEADER + (
            'define "G": Patient.name.given\n'
            'define "First": First({"G"})\n'
            'define "Exists": exists({"G"})\n'
        )
        con.execute("DELETE FROM resources")
        con.execute("INSERT INTO resources VALUES ('Patient', 'p1', 'p1', ?)", [
            '{"resourceType":"Patient","id":"p1","name":[{"given":["Joel","Jim"]}]}'])
        con.execute("INSERT INTO resources VALUES ('Patient', 'p2', 'p2', ?)", [
            '{"resourceType":"Patient","id":"p2"}'])
        _, rows, _ = _run(con, cql, ["First", "Exists"])
    assert [str(v) for v in rows["First"]] == ["Joel", "None"]
    assert [bool(v) for v in rows["Exists"]] == [True, False]
