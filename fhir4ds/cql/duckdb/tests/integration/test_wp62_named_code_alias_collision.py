"""WP-62 — a named code (or parameter) referenced inside an expanded fluent body is
captured by a caller query alias of the same name.

Defect (pre-existing at base ``ddaa512a879``, silent wrong answer on BOTH engines):
a CQL-defined fluent function whose body references a library-level named code
(``code "X": 'x' from "ST"``) is expanded through the query machinery, and the
caller's query has an alias with the same identifier (``exists([Observation] X
where ([Condition]).firstCodeHit())``). The bare ``"X"`` inside the body then
lowers as ALIAS NAVIGATION (``X.resource``) instead of the literal code, so the
equivalence silently compares against the aliased row's JSON.

Spec (CQL 1.5.3, Developer's Guide §Identifier Resolution, N1A
03-developersguide.html): "CQL supports identifier hiding in certain contexts such
as query clauses and function bodies where new identifiers may be introduced. In
general, identifier hiding follows the principle that newly introduced identifiers
hide existing identifiers. Specifically, query aliases, operand names, and let
aliases are allowed to be defined with the same name as an existing identifier,
effectively hiding the existing identifier." The spec's own example shows the
hiding is LEXICAL: the query alias hides the top-level expression "from the scope
of the query" and the operand hides it "from the body of the function". A function
body's identifiers resolve against the body's own operands/lets and the DECLARING
library's components — the CALLER's query alias is not in the function body's
lexical scope, so it must never capture the body's references. Additionally, a
DOUBLE-QUOTED identifier names a library-level declaration (REV-009 doctrine,
CQL 1.5.3 §Lexical: quoted identifiers are distinct spellings) — a query alias
shadows only the unquoted spelling of its own name.

Fixture (self-contained; every patient has an Observation so the collide case
cannot hide behind an empty row set):
- p1: Condition c1 code {system: ST, code: 'x'} (a hit), Observation o1
- p2: Condition c2 code {system: ST, code: 'y'} (a miss), Observation o2
- p3: no Condition, Observation o3

Correct answers everywhere: ['True', 'False', 'False'].
Base (broken): the collide cases return ['False', 'False', 'False'] on both the
Python authority and the no-Python C++ surface — a silently wrong comparison
(FALSE where TRUE is correct), with no error raised.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator

from .wasm_runtime_helpers import no_python_connection

_RESOURCES = [
    ("p1", "Patient", None, {}),
    ("p2", "Patient", None, {}),
    ("p3", "Patient", None, {}),
    (
        "c1",
        "Condition",
        "p1",
        {"code": {"coding": [{"system": "http://example.org/st", "code": "x"}]}},
    ),
    (
        "c2",
        "Condition",
        "p2",
        {"code": {"coding": [{"system": "http://example.org/st", "code": "y"}]}},
    ),
    ("o1", "Observation", "p1", {"status": "final"}),
    ("o2", "Observation", "p2", {"status": "final"}),
    ("o3", "Observation", "p3", {"status": "final"}),
]

_EXPECTED = ["True", "False", "False"]

_HEADER = (
    "library WP62 version '1.0.0'\n"
    "using FHIR version '4.0.1'\n"
    "context Patient\n\n"
    'codesystem "ST": \'http://example.org/st\'\n'
    'valueset "VS": \'http://example.org/fhir/ValueSet/vs\'\n'
    'code "X": \'x\' from "ST"\n'
    'parameter "PX" String default \'c1\'\n\n'
)

# The defect shape: fluent body references the QUOTED named code "X"; the caller
# query introduces the colliding alias X.
_QUOTED_FLUENT = (
    "define fluent function firstCodeHit(Conditions List<FHIR.Condition>):\n"
    '  First(Conditions C2 return C2.code) ~ "X"\n\n'
)

_UNQUOTED_HEADER = (
    "library WP62u version '1.0.0'\n"
    "using FHIR version '4.0.1'\n"
    "context Patient\n\n"
    "codesystem ST: 'http://example.org/st'\n"
    "code X: 'x' from ST\n\n"
)

_UNQUOTED_FLUENT = (
    "define fluent function firstCodeHit(Conditions List<FHIR.Condition>):\n"
    "  First(Conditions C2 return C2.code) ~ X\n\n"
)


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(resourceType VARCHAR, id VARCHAR, "
        "patient_ref VARCHAR, resource VARCHAR)"
    )
    for rid, rtype, pid, extra in _RESOURCES:
        body = {"resourceType": rtype, "id": rid, **extra}
        con.execute(
            "INSERT INTO resources VALUES (?, ?, ?, ?)",
            [rtype, rid, pid, json.dumps(body)],
        )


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


def _eval_r(con, cql: str) -> list[str]:
    library = parse_cql(cql)
    translator = CQLToSQLTranslator(
        connection=con, library_loader=lambda name, version=None: None
    )
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library,
        output_columns={"R": "R"},
        parameters={},
        patient_ids=None,
    )
    df = con.execute(sql).df().sort_values("patient_id")
    assert df["patient_id"].tolist() == ["p1", "p2", "p3"]
    return [str(v) for v in df["R"].tolist()]


def _sql_for(cql: str) -> str:
    conn = duckdb.connect()
    library = parse_cql(cql)
    translator = CQLToSQLTranslator(
        connection=conn, library_loader=lambda name, version=None: None
    )
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library, output_columns={"R": "R"}, parameters={}, patient_ids=None
    )


# ---------------------------------------------------------------------------
# The defect: quoted named code captured by a colliding caller query alias
# ---------------------------------------------------------------------------


class TestQuotedNamedCodeVersusAlias:
    @pytest.mark.parametrize("engine", ["python", "c++"])
    def test_quoted_code_in_fluent_body_survives_colliding_alias(self, engine):
        cql = (
            _HEADER
            + _QUOTED_FLUENT
            + 'define "R": exists([Observation] X where ([Condition]).firstCodeHit())\n'
        )
        with _engine(engine) as con:
            assert _eval_r(con, cql) == _EXPECTED

    @pytest.mark.parametrize("engine", ["python", "c++"])
    def test_quoted_code_control_no_colliding_alias(self, engine):
        cql = (
            _HEADER
            + _QUOTED_FLUENT
            + 'define "R": exists([Observation] Z where ([Condition]).firstCodeHit())\n'
        )
        with _engine(engine) as con:
            assert _eval_r(con, cql) == _EXPECTED

    def test_quoted_code_lowers_as_literal_not_alias_navigation(self):
        """SQL-level pin: the body's code reference must fold to a literal code
        comparison (the system URL appears) and must NOT lower as the caller
        alias (no ``= X.resource`` equivalence CASE arm)."""
        collide = (
            _HEADER
            + _QUOTED_FLUENT
            + 'define "R": exists([Observation] X where ([Condition]).firstCodeHit())\n'
        )
        sql = _sql_for(collide)
        assert "http://example.org/st" in sql, (
            "named code did not fold to a literal code comparison:\n" + sql
        )
        hijack = re.search(r"=\s*X\.resource\b", sql)
        assert hijack is None, (
            "named code lowered as caller-alias navigation (alias capture):\n" + sql
        )


# ---------------------------------------------------------------------------
# Same defect, unquoted spelling (code declared and referenced unquoted).
#
# PINNED xfail (WP-62): the spec-exact fix is a lexical barrier scope around
# expanded-body translation (caller aliases are not in the function body's
# lexical scope — same §Identifier Resolution quote), but a blanket barrier
# regressed FHIR4-56/FHIR4-60 method-form receiver binding and 12 DQM
# measures: substituted receiver/arg references ARE caller aliases resolved
# during body translation. The durable fix needs the inliner to distinguish
# body-authored identifiers from substituted receiver/arg references before
# any scope fence (see context.inlined_library's WP-62 NOTE). The QUOTED
# spelling — how real content references codes, incl. CMS146's own "C" — is
# fixed above.
# ---------------------------------------------------------------------------


class TestUnquotedNamedCodeVersusAlias:
    @pytest.mark.xfail(
        strict=True,
        reason="WP-62 pinned: unquoted declaration capture inside an expanded "
        "body needs inliner arg-vs-body discrimination before a lexical "
        "barrier (barrier alone regressed FHIR4-56/60 and 12 DQM measures)",
    )
    @pytest.mark.parametrize("engine", ["python", "c++"])
    def test_unquoted_code_in_fluent_body_survives_colliding_alias(self, engine):
        cql = (
            _UNQUOTED_HEADER
            + _UNQUOTED_FLUENT
            + 'define "R": exists([Observation] X where ([Condition]).firstCodeHit())\n'
        )
        with _engine(engine) as con:
            assert _eval_r(con, cql) == _EXPECTED

    @pytest.mark.parametrize("engine", ["python", "c++"])
    def test_unquoted_code_control_no_colliding_alias(self, engine):
        cql = (
            _UNQUOTED_HEADER
            + _UNQUOTED_FLUENT
            + 'define "R": exists([Observation] Z where ([Condition]).firstCodeHit())\n'
        )
        with _engine(engine) as con:
            assert _eval_r(con, cql) == _EXPECTED


# ---------------------------------------------------------------------------
# Same family: a quoted PARAMETER captured by a colliding caller query alias
# (identifier hiding is lexical; the body/where of the query still names the
# library parameter when the reference is the quoted spelling)
# ---------------------------------------------------------------------------


class TestQuotedParameterVersusAlias:
    @pytest.mark.parametrize("engine", ["python", "c++"])
    def test_quoted_parameter_survives_colliding_alias(self, engine):
        cql = _HEADER + (
            'define "R": Coalesce(exists([Condition] PX where PX.id = "PX"), false)\n'
        )
        with _engine(engine) as con:
            # p1's Condition id 'c1' equals the parameter default -> True
            assert _eval_r(con, cql) == _EXPECTED

    @pytest.mark.parametrize("engine", ["python", "c++"])
    def test_quoted_parameter_control_no_colliding_alias(self, engine):
        cql = _HEADER + (
            'define "R": Coalesce(exists([Condition] PZ where PZ.id = "PX"), false)\n'
        )
        with _engine(engine) as con:
            assert _eval_r(con, cql) == _EXPECTED


# ---------------------------------------------------------------------------
# Controls: shapes that must NOT change
# ---------------------------------------------------------------------------


class TestUnaffectedShapes:
    @pytest.mark.parametrize("engine", ["python", "c++"])
    def test_valueset_retrieve_terminology_with_colliding_alias(self, engine):
        """Retrieve terminology resolves at retrieve time (by declared name),
        not through ambient identifier binding — pin that a colliding alias on
        the retrieve's own query changes nothing (VS is empty: no rows match)."""
        cql = _HEADER + (
            'define "R": Coalesce(exists([Condition: "VS"] VS where VS.code is not null), false)\n'
        )
        with _engine(engine) as con:
            assert _eval_r(con, cql) == ["False", "False", "False"]

    @pytest.mark.parametrize("engine", ["python", "c++"])
    def test_unaliased_query_does_not_capture(self, engine):
        """No query alias at all: the code reference folds (control for the
        alias being the deciding factor)."""
        cql = _HEADER + _QUOTED_FLUENT + 'define "R": ([Condition]).firstCodeHit()\n'
        with _engine(engine) as con:
            # The fluent-over-retrieve lowering yields one Boolean PER SOURCE ROW
            # (orthogonal to this card); normalize to "any row said True".
            raw = _eval_r(con, cql)
            normalized = [r.replace(" ", "") in ("True", "[True]") for r in raw]
            assert normalized == [v == "True" for v in _EXPECTED], raw
