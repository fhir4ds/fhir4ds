"""WP-55 — a list selector over a navigation off a retrieve, compared with a literal, translates.

`First({{ First([Patient]).name.family }}) = 'Montavon'` failed to translate with

    RuntimeError: Unresolved retrieve placeholder: Patient

in BOTH spellings (through a define of the navigation and inline), while each ingredient alone
was fine. The comparison path offers its operands to the list-operand hoist
(`_hoist_correlated_list_operands`, FHIR4-72), and the hoist registered a per-patient value
CTE for the operand. Registering needs the operand's SQL text as its reuse key, and the operand
still contained a RETRIEVE PLACEHOLDER — which cannot be rendered until the later placeholder
pass resolves it to a CTE. The hoist is an optimisation, so it now declines an operand that
contains a placeholder and leaves it in place to resolve with everything else.

THE REFEREE: the lines on the card translate, and well-typed lines built from the same
selector answer alike in both spellings, per patient (two patients with different family names
and one with no name), on both engines.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import duckdb
import pytest

from .cell_absence import cell_is_absent
from .wasm_runtime_helpers import no_python_connection

_HEADER = "library WP55 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"

_PATIENTS = [
    ("p1", [{"family": ["Montavon"]}]),
    ("p2", [{"family": ["Ray"]}]),
    ("p3", []),
]

_NAVIGATION = "First([Patient]).name.family"

#: The card's raw lines. After WP-54 the selector is a list OF the navigation's list, so
#: comparing it with a string is ill-typed CQL (it binder-fails at execution); what WP-55
#: guarantees for them is that they TRANSLATE — no "Unresolved retrieve placeholder".
_RAW_LINES = [
    "First({{ {s} }}) = 'Montavon'",
    "First({{ {s} }}) != 'Montavon'",
    "({{ {s} }})[0] = 'Montavon'",
    "First({{ {s} }}) ~ 'MONTOVON'",
    "First({{ {s} }}) intersect {{'Montavon'}}",
]

#: label -> (well-typed template over the source ``{s}``; per-patient answer for p1..p3).
#: ``Flatten({{ {s} }})`` is the navigation's list itself (the selector adds one level).
_CASES = {
    "flatten-first-eq": ("First(Flatten({{ {s} }})) = 'Montavon'", [True, False, False]),
    # null != 'Montavon' is null in CQL for the patient with no family name; a Boolean
    # define reports null as False at the population surface (the documented presence
    # encoding), which is what this harness reads.
    "flatten-first-ne": ("First(Flatten({{ {s} }})) != 'Montavon'", [False, True, False]),
    "flatten-length-eq": ("Length(Flatten({{ {s} }})) = 1", [True, True, False]),
    "in-flatten": ("'Montavon' in Flatten({{ {s} }})", [True, False, False]),
    "in-intersect": ("'Montavon' in (Flatten({{ {s} }}) intersect {{'Montavon', 'Ray'}})", [True, False, False]),
    "exists-eq-true": ("exists(Flatten({{ {s} }})) = true", [True, True, False]),
    "or-true": ("First(Flatten({{ {s} }})) != 'Montavon' or true", [True, True, True]),
    # the ingredients alone, as controls: these translated before the fix
    "first-alone": ("First(Flatten({{ {s} }}))", ["Montavon", "Ray", None]),
    "is-string": ("First(Flatten({{ {s} }})) is String", [True, True, False]),
}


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


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(resourceType VARCHAR, id VARCHAR, patient_ref VARCHAR, "
        "resource VARCHAR)"
    )
    for pid, name in _PATIENTS:
        body = {"resourceType": "Patient", "id": pid}
        if name:
            body["name"] = name
        con.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", [
            "Patient", pid, pid, json.dumps(body)])


def _library() -> str:
    defines = ['define "Fam": ' + _NAVIGATION]
    for label, (template, _) in _CASES.items():
        defines.append(f'define "I {label}": ' + template.format(s=_NAVIGATION))
        defines.append(f'define "D {label}": ' + template.format(s='"Fam"'))
    return _HEADER + "\n".join(defines) + "\n"


def _raw_library(line: str, source: str) -> str:
    return _HEADER + 'define "Fam": ' + _NAVIGATION + "\ndefine \"R\": " + line.format(s=source) + "\n"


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


_NAMES = [f"{p} {label}" for label in _CASES for p in ("I", "D")]


@pytest.mark.parametrize("line", _RAW_LINES)
def test_the_card_lines_translate(line):
    """The symptom was a TRANSLATION error; each raw line now translates (inline and define)."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    for source in (_NAVIGATION, '"Fam"'):
        CQLToSQLTranslator().translate_library(parse_cql(_raw_library(line, source)))


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_well_typed_lines_answer_alike_in_both_spellings(engine):
    with _engine(engine) as con:
        rows = _run(con, _library(), _NAMES)
    problems = []
    for label in _CASES:
        d, i = f"D {label}", f"I {label}"
        for pid, a, b in zip(rows["patient_id"], rows[d], rows[i]):
            if str(a) != str(b):
                problems.append(f"{label} {pid}: define={a!r} inline={b!r}")
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize("label", sorted(_CASES))
def test_the_answer_is_right(engine, label):
    expected = _CASES[label][1]
    with _engine(engine) as con:
        rows = _run(con, _library(), [f"I {label}"])
    got = rows[f"I {label}"].tolist()
    # The third patient has no family name, so that cell holds NO VALUE — `None` on
    # duckdb 1.5.x + pandas 2, `nan` on duckdb 2.0 + pandas 3 (see `cell_absence`).
    if isinstance(expected[0], bool) or expected[0] is None:
        got = [None if cell_is_absent(v) else bool(v) for v in got]
    else:
        got = [None if cell_is_absent(v) else str(v) for v in got]
    assert got == expected, f"{label}: {got}"
