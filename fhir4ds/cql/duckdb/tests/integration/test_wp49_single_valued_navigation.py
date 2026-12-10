"""WP-49 (FHIR4-130) — a single-valued navigation define answers like the inline spelling.

``define "Gen": Patient.gender`` holds a String in CQL: ``Patient.gender`` is 0..1 in the
FHIR R4 schema. The definition was filed as a stored list (``List<Any>``,
``stores_list_value``), so a reference projected ``[male]`` (``VARCHAR[]``) where the inline
``Patient.gender`` projects ``male``, and a define built on it (``if Patient.active then
"Gen" else 'none'``) inferred ``Any`` — which the definition materialisation reads as a
RESOURCE type (``has_resource`` True, value column ``resource``).

The definition now keeps its scalar extraction and is typed with the element's CQL type.

The referee (from the card): the define spelling and the inline spelling answer the SAME
thing at every operand position — value and SQL type — and ``has_resource`` is False for a
define that holds no resource. Every comparison runs per patient against THREE patients
whose values differ, one of them missing the element: both earlier sightings were typing
defects a one-patient fixture cannot see.
"""

from __future__ import annotations

import duckdb
import pytest

from ....parser import parse_cql
from ....translator.translator import CQLToSQLTranslator
from .cell_absence import cell_is_absent

_PATIENTS = [
    # id, extra fields
    ("p1", '"gender":["male"],"active":[true],"birthDate":["1990-01-01"]'),
    ("p2", '"gender":["female"],"active":[false],"birthDate":["1980-02-02"]'),
    ("p3", ""),  # element absent on every path below
]

#: operand positions valid for every type used below
_UNIVERSAL = [
    ("Eq", "{n} = {same}"),
    ("Ne", "{n} != {other}"),
    ("If", "if Patient.active then {n} else 'none'"),
    ("Tuple", "Tuple {{ v: {n} }}"),
    ("Coalesce", "Coalesce({n}, {same})"),
]
#: operand positions that need a String
_STRING_ONLY = [
    ("Concat", "{n} & 'x'"),
    ("Upper", "Upper({n})"),
    ("In", "{n} in {{{same}, {other}}}"),
]


def _positions(path: str, same: str) -> list:
    return _UNIVERSAL + (_STRING_ONLY if same not in ("true", "false") else [])


def _library(path: str, same: str, other: str) -> str:
    is_string = same not in ("true", "false")
    positions = _UNIVERSAL + (_STRING_ONLY if is_string else [])
    defines = ['define "D": Patient.' + path]
    for label, template in positions:
        defines.append(f'define "D {label}": ' + template.format(n='"D"', same=same, other=other))
        defines.append(
            f'define "I {label}": ' + template.format(n="Patient." + path, same=same, other=other)
        )
    # one more hop: a define built on a define built on the navigation
    defines.append('define "D2": if Patient.active then "D If" else \'none\'')
    defines.append('define "I2": if Patient.active then "I If" else \'none\'')
    return "library WP49 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n" + "\n".join(defines) + "\n"


def _connection():
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    import fhir4ds

    fhir4ds.register(con)
    con.execute(
        "CREATE TABLE resources(resourceType VARCHAR, id VARCHAR, patient_ref VARCHAR, resource VARCHAR)"
    )
    for pid, extra in _PATIENTS:
        body = '"resourceType":"Patient","id":"%s"' % pid + ("," + extra if extra else "")
        con.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", ["Patient", pid, pid, f"{{{body}}}"])
    return con


def _run(con, cql: str):
    translator = CQLToSQLTranslator()
    library = parse_cql(cql)
    translator.translate_library(library)
    names = [stmt.name for stmt in library.statements if hasattr(stmt, "expression")]
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={n: n for n in names}, parameters={}, patient_ids=None
    )
    rows = con.execute(sql).df().sort_values("patient_id").reset_index(drop=True)
    types = {
        n: con.execute(f'SELECT DISTINCT typeof("{n}") FROM ({sql}) s').fetchall()
        for n in names
    }
    return translator, rows, types


@pytest.mark.parametrize(
    "path,same,other",
    [("gender", "'male'", "'female'"), ("active", "true", "false"), ("birthDate", "'1990-01-01'", "'1980-02-02'")],
)
def test_define_and_inline_answer_alike_at_every_position(path, same, other):
    con = _connection()
    translator, rows, types = _run(con, _library(path, same, other))

    problems = []

    for label, _ in _positions(path, same):
        d, i = f"D {label}", f"I {label}"
        for pid, a, b in zip(rows["patient_id"], rows[d], rows[i]):
            if str(a) != str(b):
                problems.append(f"{label} {pid}: define={a!r} inline={b!r}")
        if [t[0] for t in types[d]] != [t[0] for t in types[i]]:
            problems.append(f"{label}: types {types[d]} vs {types[i]}")
    assert not problems, "\n".join(problems)
    # the extra hop through a define built on a define
    assert [str(v) for v in rows["D2"]] == [str(v) for v in rows["I2"]]


def _metadata(translator, path: str, else_literal: str):
    translator.translate_library(parse_cql(
        "library M version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        'define "D": Patient.' + path
        + '\ndefine "IfDef": if Patient.active then "D" else ' + else_literal + "\n"
    ))
    return translator._context.definition_meta


@pytest.mark.parametrize(
    "path,cql_type,else_literal",
    [
        ("gender", "String", "'none'"),
        ("active", "Boolean", "false"),
        ("birthDate", "Date", "@2000-01-01"),
        ("multipleBirthBoolean", "Boolean", "false"),
    ],
)
def test_a_single_valued_navigation_define_is_typed_by_its_element(path, cql_type, else_literal):
    meta = _metadata(CQLToSQLTranslator(), path, else_literal)
    assert meta["D"].cql_type == cql_type
    assert meta["D"].stores_list_value is False
    assert meta["D"].has_resource is False
    # the define built on it is no longer `Any`, so it is not read as a resource
    assert meta["IfDef"].has_resource is False
    assert meta["IfDef"].value_column == "value"


@pytest.mark.parametrize(
    "path",
    [
        "maritalStatus",  # single-valued but a complex type: no established spelling
        "contact",  # backbone, unresolvable by argument typing here
        "name",  # multi-valued
        "name.given",  # multi-valued
    ],
)
def test_everything_else_keeps_its_filing(path):
    """The change can only replace the untyped placeholder of a single-valued primitive."""
    meta = _metadata(CQLToSQLTranslator(), path, "'none'")
    d = meta["D"]
    assert d.has_resource is False
    assert d.stores_list_value is True
    if path == "name.given":
        assert d.cql_type == "List<String>"
    elif path == "name":
        assert d.cql_type == "List<HumanName>"
    else:
        assert d.cql_type == "List<Any>"


def test_a_single_valued_choice_is_a_scalar_choice():
    """WP-24 first half supersedes this file's original `deceased` control: a single-valued
    CHOICE is the scalar it holds, typed as the choice (see
    ``test_wp24_choice_navigation_define.py``)."""
    meta = _metadata(CQLToSQLTranslator(), "deceased", "false")
    assert meta["D"].cql_type == "Choice<Boolean, DateTime>"
    assert meta["D"].stores_list_value is False
    assert meta["D"].has_resource is False


def test_a_missing_element_is_null_for_both_spellings():
    con = _connection()
    _, rows, _ = _run(con, _library("gender", "'male'", "'female'"))
    p3 = rows[rows["patient_id"] == "p3"].iloc[0]
    for label, _ in _positions("gender", "'male'"):
        assert str(p3[f"D {label}"]) == str(p3[f"I {label}"]), label


def test_values_differ_per_patient_so_the_fixture_can_see_a_projection_defect():
    con = _connection()
    _, rows, _ = _run(con, _library("gender", "'male'", "'female'"))
    # p3 has no gender element: that cell holds NO VALUE, which is `None` on duckdb
    # 1.5.x + pandas 2 and `nan` on duckdb 2.0 + pandas 3 (see `cell_absence`).
    assert [None if cell_is_absent(v) else str(v) for v in rows["D"]] == ["male", "female", None]
    assert [str(v) for v in rows["I If"]] == ["male", "none", "none"]


def test_list_operators_still_see_a_multi_valued_navigation_as_a_list():
    con = _connection()
    con.execute(
        "INSERT INTO resources VALUES ('Patient', 'p4', 'p4', "
        "'{\"resourceType\":\"Patient\",\"id\":\"p4\",\"name\":[{\"given\":[\"Ann\",\"May\"]}]}')"
    )
    translator, rows, _ = _run(
        con,
        "library WP49b version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        'define "Given": Patient.name.given\n'
        'define "Count": Count("Given")\n'
        'define "InlineCount": Count(Patient.name.given)\n'
        'define "First": First("Given")\n'
        'define "InlineFirst": First(Patient.name.given)\n',
    )
    assert [str(v) for v in rows["Count"]] == [str(v) for v in rows["InlineCount"]]
    assert [str(v) for v in rows["First"]] == [str(v) for v in rows["InlineFirst"]]
    assert str(rows[rows["patient_id"] == "p4"]["First"].iloc[0]) == "Ann"
