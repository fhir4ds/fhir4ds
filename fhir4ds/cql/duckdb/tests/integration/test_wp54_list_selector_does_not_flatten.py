"""WP-54 — a list selector does not flatten; the inline spelling nests like the define spelling.

A list selector is a list of its ELEMENTS. An element that is itself a list stays one element:

* the official fixture ``CqlListOperatorsTest::FlattenList12And34``,
  ``Flatten({{1,2}, {3,4}})``, answers four elements, which is only coherent if the selector
  nested its two list elements;
* CQL 1.5.3 (May 2019 STU4) Developer Guide 4.5.1: a selector's elements "are required to be
  of the inferred type of the first element", so list-valued elements give ``List<List<T>>``.

Through a DEFINE the selector already behaved that way (``First({"G"})`` is the whole list,
``exists({"G"})`` is True even when ``G`` is empty, ``Count({"G"})`` is 1). The INLINE spelling
``{Patient.name.given}`` did not: its element was translated as the first VALUE, so ``First``,
``Last`` and ``[0]`` answered the first given name, ``exists`` was False for a patient with no
names, and ``Count`` was 0. The element is now promoted to the list it is.

THE REFEREE: the inline spelling and the define spelling answer the SAME thing, and that thing
is the spec's, per patient with two patients whose values differ and one with none, on both
engines. Controls: a SINGLE-valued navigation element stays a scalar element; ``Length`` and
``Flatten`` (which were already right) are unchanged; the spec's own fixture.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import duckdb
import pytest

from .wasm_runtime_helpers import no_python_connection

_HEADER = "library WP54 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"

#: patient -> given names (None: no name at all); every patient has a gender
_PATIENTS = [
    ("p1", ["Joel", "Jim"], "male"),
    ("p2", None, "female"),
    ("p3", ["Ann"], "female"),
]

#: label -> (template; ``{s}`` is the source). Both spellings are generated from one template.
_POSITIONS = [
    ("first", "First({{ {s} }})"),
    ("last", "Last({{ {s} }})"),
    ("index0", "({{ {s} }})[0]"),
    ("exists", "exists({{ {s} }})"),
    ("count", "Count({{ {s} }})"),
    ("length", "Length({{ {s} }})"),
    ("flatten", "Flatten({{ {s} }})"),
    ("flatten-length", "Length(Flatten({{ {s} }}))"),
    ("singleton-count", "Count({{ singleton from {{ {s} }} }})"),
]

_INLINE = "Patient.name.given"


def _library() -> str:
    defines = ['define "G": ' + _INLINE]
    for label, template in _POSITIONS:
        defines.append(f'define "I {label}": ' + template.format(s=_INLINE))
        defines.append(f'define "D {label}": ' + template.format(s='"G"'))
    # controls
    defines += [
        'define "I single": First({Patient.gender})',
        'define "D single": First({"Gender"})',
        'define "Gender": Patient.gender',
        'define "Literal": Count({"W"})',
        "define \"W\": {'a', 'b'}",
        'define "LiteralFirst": First({"W"})',
        'define "SpecFlatten": Flatten({{1, 2}, {3, 4}})',
        'define "FlatUnion": ({1, 2}) union {2, 3}',
        'define "FlatDistinct": distinct {1, 2, 1}',
    ]
    return _HEADER + "\n".join(defines) + "\n"


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(resourceType VARCHAR, id VARCHAR, patient_ref VARCHAR, "
        "resource VARCHAR)"
    )
    for pid, given, gender in _PATIENTS:
        body = {"resourceType": "Patient", "id": pid, "gender": gender}
        if given is not None:
            body["name"] = [{"given": given}]
        con.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", [
            "Patient", pid, pid, json.dumps(body)])


@contextmanager
def _engine(engine: str):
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
    return con.execute(sql).df().sort_values("patient_id").reset_index(drop=True)


_NAMES = [f"{p} {label}" for label, _ in _POSITIONS for p in ("I", "D")]


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_the_inline_and_the_define_spellings_answer_alike(engine):
    with _engine(engine) as con:
        rows = _run(con, _library(), _NAMES)
    problems = []
    for label, _ in _POSITIONS:
        d, i = f"D {label}", f"I {label}"
        for pid, a, b in zip(rows["patient_id"], rows[d], rows[i]):
            if str(a) != str(b):
                problems.append(f"{label} {pid}: define={a!r} inline={b!r}")
    assert not problems, "\n".join(problems)


#: label -> per-patient answer for p1 (Joel, Jim), p2 (none), p3 (Ann). The selector is a
#: one-element list holding the navigation's list, so for p2 that one element is the empty list.
_SPEC = {
    "count": [1, 1, 1],
    "length": [1, 1, 1],
    "exists": [True, True, True],
}


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize("label", sorted(_SPEC))
def test_the_answer_is_the_specs(engine, label):
    with _engine(engine) as con:
        rows = _run(con, _library(), [f"I {label}"])
    got = rows[f"I {label}"].tolist()
    if label == "exists":
        got = [bool(v) for v in got]
    else:
        got = [int(v) for v in got]
    assert got == _SPEC[label]


def _text(value) -> str:
    """A cell as text. A list cell arrives as a numpy array whose repr has no commas."""
    if hasattr(value, "tolist"):
        value = value.tolist()
    return str(value).lower() if value is not None else "none"


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_first_is_the_navigation_list_not_its_first_value(engine):
    with _engine(engine) as con:
        rows = _run(con, _library(), ["I first", "I last", "I index0", "I flatten"])
    # one element: the whole given-name list
    assert [_text(v) for v in rows["I first"]] == ["['joel', 'jim']", "[]", "['ann']"]
    assert [_text(v) for v in rows["I last"]] == [_text(v) for v in rows["I first"]]
    assert [_text(v) for v in rows["I index0"]] == [_text(v) for v in rows["I first"]]
    # Flatten removes that one level
    assert [_text(v) for v in rows["I flatten"]] == ["['joel', 'jim']", "[]", "['ann']"]


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_the_controls(engine):
    with _engine(engine) as con:
        rows = _run(
            con, _library(),
            ["I single", "D single", "Literal", "LiteralFirst", "SpecFlatten", "FlatUnion",
             "FlatDistinct"],
        )
    # a SINGLE-valued navigation element stays a scalar element
    assert [_text(v) for v in rows["I single"]] == ["male", "female", "female"]
    assert [_text(v) for v in rows["D single"]] == ["male", "female", "female"]
    # (the string cells are checked as text; both spellings agree)
    # a list-literal define is one element too
    assert [int(v) for v in rows["Literal"]] == [1, 1, 1]
    assert [_text(v) for v in rows["LiteralFirst"]] == ["['a', 'b']"] * 3
    # the spec's own fixture: the selector nested, Flatten removes one level
    assert [_text(v) for v in rows["SpecFlatten"]] == ["[1, 2, 3, 4]"] * 3
    # list literals without nesting are untouched
    assert [_text(v) for v in rows["FlatUnion"]] == ["[1, 2, 3]"] * 3
    assert [_text(v) for v in rows["FlatDistinct"]] == ["[1, 2]"] * 3
