"""PR119-R04: a predicate on a named value set or code keeps its operator.

A predicate is evaluated only for the (operator, value type) pairs the
assessment implements (``EVALUABLE_PREDICATE_OPERATORS``, read by the extractor
for the status and by the assessment for ``predicate_not_evaluable``). For
those pairs the count is the CQL answer: a negative equivalence is true when
the positive one is not, and never null; equality ``!=`` is null when ``=`` is.
The engine's own ``coding_matches`` (``~``) and ``coding_matches_exact`` (``=``)
are the referee wherever both sides carry a system.
"""

from __future__ import annotations

import typing as _t

import pytest

from fhir4ds.cql.duckdb.udf.valueset import codingMatches, codingMatchesExact
from fhir4ds.workload import (
    PredicateInfo,
    PredicateValue,
    RequirementKind,
    RequirementStatus,
    Scalar,
    TerminologyInfo,
    TerminologyKind,
    assess_workload,
    extract_workload,
)
from fhir4ds.workload.assess import AssessmentStatus, InputReason
from fhir4ds.workload.contract import EVALUABLE_PREDICATE_OPERATORS, predicate_is_evaluable

from .test_assess_workload import connect, contract, requirement

S, T = "http://s", "http://t"


def obs(rid: str, coding: list[dict] | None, patient: str = "p") -> tuple[str, str, dict, str]:
    resource: dict[str, _t.Any] = {"resourceType": "Observation", "id": rid}
    if coding is not None:
        resource["code"] = {"coding": coding}
    return rid, "Observation", resource, patient


def named_code(code: str = "C", system: str | None = S, display: str | None = None):
    return TerminologyInfo(TerminologyKind.CODE, code, None, None, code, system, display)


def named(code: str, system: str | None = S):
    """The CQL ``code "C": 'C' from "S"`` declaration and a predicate naming it."""
    term = requirement(RequirementKind.TERMINOLOGY, "Observation", element_path="code",
                       terminology=named_code(code, system))
    return term, lambda operator: requirement(
        RequirementKind.PREDICATE, "Observation", element_path="code",
        predicate=PredicateInfo("category", operator, PredicateValue("code", code, (Scalar("symbol", code),))))


def assess_named(rows, operator: str, code: str = "C", system: str | None = S, display=None):
    term, predicate = named(code, system)
    if display is not None:
        term = requirement(RequirementKind.TERMINOLOGY, "Observation", element_path="code",
                           terminology=named_code(code, system, display))
    out = assess_workload(contract(term, predicate(operator)), connect(rows))
    row = out.assessment(predicate(operator).id)
    return row.status, row.matching_records, row.matching_patients


#: a coding of the record's ``code`` element -> (engine ``~``, engine ``=``)
MATCH, OTHER_CODE, OTHER_SYSTEM = ({"system": S, "code": "C"}, {"system": S, "code": "D"},
                                   {"system": T, "code": "C"})
CASES = {
    "match": ([MATCH], (True, True)),
    "other code": ([OTHER_CODE], (False, False)),
    "same code, other system": ([OTHER_SYSTEM], (False, False)),
    "several codings, one matches": ([OTHER_CODE, MATCH], (True, True)),
    "several codings, none matches": ([OTHER_CODE, OTHER_SYSTEM], (False, False)),
    "coding with a display": ([{"system": S, "code": "C", "display": "see"}], (True, False)),
}
OPERATORS = ("=", "!=", "~", "!~", "in", "~in")


@pytest.mark.parametrize("operator", OPERATORS)
@pytest.mark.parametrize("name", sorted(CASES))
def test_named_code_operator_matrix_against_the_engine(name: str, operator: str):
    """``=`` / ``in`` follow ``coding_matches_exact``; ``~`` / ``~in`` follow
    ``coding_matches``; ``!=`` negates ``=`` in three values; ``!~`` negates
    ``~`` and is never null."""
    coding, (equivalent, equal) = CASES[name]
    rows = [obs("o1", coding)]
    resource = rows[0][2]
    assert codingMatches(_json(resource), "code", S, "C") is equivalent, "engine ~ referee"
    assert codingMatchesExact(_json(resource), "code", S, "C", None, None) is equal, "engine = referee"
    expected = {"=": equal, "in": equal, "~": equivalent, "~in": equivalent,
                "!=": not equal, "!~": not equivalent}[operator]
    status, matching, _ = assess_named(rows, operator)
    assert status is AssessmentStatus.ASSESSED
    assert matching == (1 if expected else 0), (name, operator)


def test_equivalence_folds_case_and_whitespace_and_equality_does_not():
    """CQL 1.5 §9.6: Code equivalence compares code and system with String
    equivalence (case-insensitive, whitespace-normalized); ``=`` is exact."""
    rows = [obs("o1", [{"system": "HTTP://S", "code": " c "}], "p1")]
    assert assess_named(rows, "~")[1] == 1 and assess_named(rows, "!~")[1] == 0
    assert assess_named(rows, "=")[1] == 0 and assess_named(rows, "!=")[1] == 1


def _json(resource: dict) -> str:
    import json

    return json.dumps(resource)


#: null corners the engine's dynamic UDF answers FALSE; CQL 1.5 §9.1 answers null
@pytest.mark.parametrize("coding", [[], [{"code": "C"}], [{"system": S}], [{"system": S, "code": None}], None])
@pytest.mark.parametrize("operator, expected", [
    ("=", None), ("!=", None), ("~", None), ("~in", None), ("in", None),
    ("!~", 1),  # never null: no coding is equivalent
])
def test_a_null_code_or_a_system_on_one_side_alone_is_uncertain(coding, operator, expected):
    status, matching, patients = assess_named([obs("o1", coding)], operator)
    assert status is AssessmentStatus.ASSESSED, "measured: the uncertainty is the answer"
    if expected is None:
        assert (matching, patients) == (0, ()), "not counted as satisfying"
    else:
        assert matching == expected


def test_the_reviewers_repro_a_negated_named_code_counts_the_non_equivalent_record():
    rows = [obs("o1", [{"system": S, "code": "C"}], "p1"), obs("o2", [{"system": S, "code": "D"}], "p2")]
    status, matching, patients = assess_named(rows, "!~")
    assert (status, matching, patients) == (AssessmentStatus.ASSESSED, 1, ("p2",))


def test_a_declaration_without_a_system_compares_the_code_alone():
    rows = [obs("o1", [{"code": "C"}], "p1"), obs("o2", [{"system": S, "code": "C"}], "p2"),
            obs("o3", [{"code": "D"}], "p3")]
    assert assess_named(rows, "~", system=None)[1:] == (1, ("p1",))
    assert assess_named(rows, "=", system=None)[1:] == (1, ("p1",))
    assert assess_named(rows, "!~", system=None)[1:] == (2, ("p2", "p3"))


def test_a_system_spelled_as_an_oid_or_a_snomed_module_is_the_same_system():
    snomed = "http://snomed.info/sct"
    rows = [obs("o1", [{"system": "urn:oid:2.16.840.1.113883.6.96", "code": "C"}], "p1"),
            obs("o2", [{"system": snomed + "/731000124108", "code": "C"}], "p2"),
            obs("o3", [{"system": "http://loinc.org", "code": "C"}], "p3")]
    for operator in ("=", "~", "!~"):
        expected = (2, ("p1", "p2")) if operator != "!~" else (1, ("p3",))
        assert assess_named(rows, operator, system=snomed)[1:] == expected, operator


def test_a_display_on_the_declaration_is_compared_by_equality_and_ignored_by_equivalence():
    rows = [obs("o1", [{"system": S, "code": "C", "display": "see"}], "p1"),
            obs("o2", [{"system": S, "code": "C"}], "p2")]
    assert assess_named(rows, "=", display="see")[1:] == (1, ("p1",))
    assert assess_named(rows, "~", display="see")[1:] == (2, ("p1", "p2"))


# --- value sets -----------------------------------------------------------------
VS = {"http://vs/ov": ("http://sn", "ov")}


def vs_predicate(operator: str, name: str = "OV", url: str | None = "http://vs/ov") -> _t.Any:
    term = requirement(RequirementKind.TERMINOLOGY, "Observation", element_path="code",
                       terminology=TerminologyInfo(TerminologyKind.VALUESET, name, url))
    predicate = requirement(RequirementKind.PREDICATE, "Observation", element_path="code",
                            predicate=PredicateInfo("category", operator, PredicateValue(
                                "valueset", name, (Scalar("symbol", name),))))
    return term, predicate


def assess_vs(rows, operator: str):
    term, predicate = vs_predicate(operator)
    return assess_workload(contract(term, predicate), connect(rows)).assessment(predicate.id)


def test_value_set_in_is_equality_and_in_is_equivalence():
    rows = [obs("o1", [{"system": "http://sn", "code": "ov"}], "p1"),
            obs("o2", [{"system": "HTTP://SN", "code": " OV "}], "p2"),
            obs("o3", [{"system": "http://sn", "code": "zz"}], "p3")]
    assert (assess_vs(rows, "in").matching_patients, assess_vs(rows, "~in").matching_patients) == (
        ("p1",), ("p1", "p2"))


@pytest.mark.parametrize("operator", ["=", "!=", "~", "!~"])
def test_an_equality_or_equivalence_operator_on_a_value_set_is_not_evaluable(operator: str):
    assert operator not in EVALUABLE_PREDICATE_OPERATORS["valueset"]
    term, predicate = vs_predicate(operator)
    row = assess_workload(contract(term, predicate), connect([obs("o1", [MATCH])])).assessment(predicate.id)
    assert row.status is AssessmentStatus.UNAVAILABLE
    assert [item.reason for item in row.unavailable_inputs] == [InputReason.PREDICATE_NOT_EVALUABLE]
    assert row.matching_records is None


# --- the one rule: extractor status and assessment evaluability ----------------
CQL = """library M version '1'
using FHIR version '4.0.1'
codesystem "S": 'http://s'
valueset "V": 'http://v'
code "C": 'C' from "S"
context Patient
%s
"""
FORMS = {
    "code_equiv": 'define "D": [Encounter] E where E.type ~ "C"',
    "code_not_equiv": 'define "D": [Encounter] E where E.type !~ "C"',
    "code_equal": 'define "D": [Encounter] E where E.type = "C"',
    "code_not_equal": 'define "D": [Encounter] E where E.type != "C"',
    "valueset_equiv_in": 'define "D": [Encounter] E where E.type ~in "V"',
    "valueset_equal": 'define "D": [Encounter] E where E.type = "V"',
    "valueset_not_equiv": 'define "D": [Encounter] E where E.type !~ "V"',
    "code_ordered": 'define "D": [Encounter] E where E.type > "C"',
    "not_valueset_in": 'define "D": [Encounter] E where not (E.type in "V")',
    "not_code_equiv": 'define "D": [Encounter] E where not (E.type ~ "C")',
    "not_not_valueset_in": 'define "D": [Encounter] E where not not (E.type in "V")',
    "string_ordered": "define \"D\": [Encounter] E where E.status > 'x'",
    "string_not": "define \"D\": [Encounter] E where not (E.status = 'finished')",
}
EVALUABLE = {"code_equiv", "code_not_equiv", "code_equal", "code_not_equal", "valueset_equiv_in",
             "not_not_valueset_in"}


@pytest.mark.parametrize("name", sorted(FORMS))
def test_extractor_status_and_assessment_evaluability_read_one_rule(name: str):
    c = extract_workload(CQL % FORMS[name], workload_id="w", workload_version="1")
    (predicate,) = [r for r in c.requirements if r.predicate is not None]
    assert predicate_is_evaluable(predicate.predicate) is (name in EVALUABLE), name
    assert predicate.status is (RequirementStatus.SUPPORTED if name in EVALUABLE
                                else RequirementStatus.PARTIAL), name
    rows = [("e1", "Encounter", {"resourceType": "Encounter", "id": "e1", "status": "finished",
                                 "type": [{"coding": [{"system": S, "code": "C"}]}]}, "p1")]
    row = assess_workload(c, connect(rows)).assessment(predicate.id)
    if name in EVALUABLE and "valueset" not in name:
        assert row.status is AssessmentStatus.ASSESSED, name
    elif name in EVALUABLE:
        # evaluable; its value set ``http://v`` is simply not loaded on this connection
        assert [i.reason for i in row.unavailable_inputs] == [InputReason.VALUESET_NOT_LOADED], name
    else:
        assert row.status is AssessmentStatus.UNAVAILABLE and row.matching_records is None, name
        assert [i.reason for i in row.unavailable_inputs] == [InputReason.PREDICATE_NOT_EVALUABLE]

def test_the_operator_table_covers_every_type_it_names():
    """The declarations; that every cell binds in SQL and is measured is
    ``test_pr119_r04_operator_table.py`` (CR-001)."""
    for value_type, operators in EVALUABLE_PREDICATE_OPERATORS.items():
        for operator in sorted(operators):
            item = {"string": Scalar("string", "x"), "boolean": Scalar("boolean", True),
                    "integer": Scalar("integer", 1), "decimal": Scalar("decimal", "1.0"),
                    "datetime": Scalar("datetime", "2020-01-01"), "time": Scalar("time", "T12:00"),
                    "list": Scalar("string", "x"), "valueset": Scalar("symbol", "V"),
                    "code": Scalar("symbol", "C")}[value_type]
            assert predicate_is_evaluable(PredicateInfo("comparison", operator, PredicateValue(value_type, "x", (item,))))
            assert not predicate_is_evaluable(PredicateInfo(
                "comparison", operator + "?", PredicateValue(value_type, "x", (item,)))), value_type
