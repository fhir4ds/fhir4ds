"""PR119 CR-001..CR-003: every cell of ``EVALUABLE_PREDICATE_OPERATORS`` is
executed, numbers compare exactly, and scalar string equivalence follows CQL
1.5 §6 / §9.6 / §9.7 (the null policy of the named-code path).
"""

from __future__ import annotations

import typing as _t
from decimal import Decimal

import duckdb
import pytest

from fhir4ds.workload import (
    PredicateInfo,
    PredicateValue,
    RequirementKind,
    RequirementStatus,
    Scalar,
    TerminologyInfo,
    TerminologyKind,
)
from fhir4ds.workload.assess import _CQL_WHITESPACE as _WHITESPACE
from fhir4ds.workload.assess import AssessmentStatus, InputReason
from fhir4ds.workload.contract import (
    EVALUABLE_PREDICATE_OPERATORS,
    decimal_is_carried,
    predicate_is_evaluable,
)

from .test_assess_workload import assess_workload, connect, contract, requirement

SYSTEM, CODE_URL, VS_URL = "http://S", "http://c", "http://vs/v"
CODING = {"coding": [{"system": SYSTEM, "code": "C"}]}

#: per value type: (element, the element's value in the record, the typed operand,
#: the terminology the operand names)
CELLS: dict[str, tuple[str, _t.Any, Scalar, TerminologyInfo | None]] = {
    "string": ("status", "x", Scalar("string", "x"), None),
    "boolean": ("valueBoolean", True, Scalar("boolean", True), None),
    "integer": ("valueInteger", 1, Scalar("integer", 1), None),
    "decimal": ("valueDecimal", 0.5, Scalar("decimal", "0.5"), None),
    "datetime": ("effectiveDateTime", "2020-01-01", Scalar("datetime", "2020-01-01"), None),
    "time": ("t", "T12:00", Scalar("time", "T12:00"), None),
    "list": ("status", "x", Scalar("string", "x"), None),
    "valueset": ("code", CODING, Scalar("symbol", "V"),
                 TerminologyInfo(TerminologyKind.VALUESET, "V", VS_URL)),
    "code": ("code", CODING, Scalar("symbol", "C"),
             TerminologyInfo(TerminologyKind.CODE, "C", None, None, "C", SYSTEM)),
}


def cell_requirements(value_type: str, operator: str):
    element, _, item, term = CELLS[value_type]
    extra = ()
    if value_type == "valueset" or value_type == "code":
        extra = (requirement(RequirementKind.TERMINOLOGY, "Observation", element_path=element,
                             terminology=term),)
    items = (item,) if value_type != "list" else (item, Scalar("string", "y"))
    predicate = requirement(
        RequirementKind.PREDICATE, "Observation", element_path=element,
        predicate=PredicateInfo("comparison", operator, PredicateValue(value_type, "x", items)))
    return extra + (predicate,), predicate


@pytest.mark.parametrize("operator", sorted({op for ops in EVALUABLE_PREDICATE_OPERATORS.values() for op in ops}))
def test_no_operator_outside_the_table(operator: str):
    assert operator in {"=", "!=", "~", "!~", "in", "~in", "<", "<=", ">", ">="}


def test_boolean_equivalence_is_not_declared_evaluable():
    """CQL 1.5 §9.6 defines String, Code, Concept, Quantity and temporal
    equivalence; there is no Boolean equivalence to evaluate."""
    assert EVALUABLE_PREDICATE_OPERATORS["boolean"] == frozenset({"=", "!="})


#: every (value type, operator) the table declares, as its own case: no skip
CELL_CASES = sorted((value_type, operator) for value_type, operators in EVALUABLE_PREDICATE_OPERATORS.items()
                    for operator in operators)


@pytest.mark.parametrize("value_type, operator", CELL_CASES)
def test_every_cell_of_the_operator_table_executes_on_a_row_that_has_the_element(value_type, operator):
    requirements, predicate = cell_requirements(value_type, operator)
    assert predicate_is_evaluable(predicate.predicate), (value_type, operator)
    assert predicate.status is RequirementStatus.SUPPORTED, (value_type, operator)
    element, value, _, _ = CELLS[value_type]
    row = {"resourceType": "Observation", "id": "o1", element: value}
    if value_type == "list":
        row[element] = "y"
    db = connect([("o1", "Observation", row, "p1")])
    db.execute("INSERT INTO valueset_codes VALUES (?, ?, ?, NULL)", [VS_URL, SYSTEM, "C"])
    assessment = assess_workload(contract(*requirements), db)
    assessed = assessment.assessment(predicate.id)
    # a declared cell binds in SQL and is measured on a row that has the element
    assert assessed.status is AssessmentStatus.ASSESSED, (value_type, operator, assessed)
    assert assessed.unavailable_inputs == (), (value_type, operator)
    expected = 0 if operator in ("!=", "!~", "<", ">") else 1
    assert assessed.matching_records == expected, (value_type, operator)


def test_boolean_equivalence_extracted_from_cql_is_partial_and_not_evaluated():
    from fhir4ds.workload import extract_workload

    cql = """library M version '1'
using FHIR version '4.0.1'
context Patient
define "D": [Observation] O where O.valueBoolean ~ true
"""
    c = extract_workload(cql, workload_id="w", workload_version="1")
    (predicate,) = [r for r in c.requirements if r.predicate is not None]
    assert predicate.status is RequirementStatus.PARTIAL
    row = assess_workload(c, connect([("o1", "Observation", {"resourceType": "Observation", "id": "o1",
                                                             "valueBoolean": True}, "p1")])).assessment(predicate.id)
    assert row.status is AssessmentStatus.UNAVAILABLE
    assert [item.reason for item in row.unavailable_inputs] == [InputReason.PREDICATE_NOT_EVALUABLE]


# --- CR-002: exact numbers --------------------------------------------------------
def scalar(path: str, kind: str, operator: str, text: str, value: _t.Any):
    return requirement(RequirementKind.PREDICATE, "Observation", element_path=path,
                       predicate=PredicateInfo("comparison", operator, PredicateValue(
                           kind, text, (Scalar(kind, value),))))


def count(rows, req):
    row = assess_workload(contract(req), connect(rows)).assessment(req.id)
    assert row.status is AssessmentStatus.ASSESSED
    return row.matching_records


#: two integers one apart at 2^53: one DOUBLE for both (9007199254740996.0)
BIG, NEIGHBOUR = 9007199254740995, 9007199254740996
LONG_DECIMAL = "1234567890123456789012345678.12345678"
#: two decimals one DOUBLE apart: ``0.10000000000000001`` is the DOUBLE ``0.1``
NEAR_TENTH = "0.10000000000000001"


def raw_row(element: str, number_text: str):
    """A row whose JSON number keeps its digits (``json.dumps`` of a float
    would round them): the element's value is written as ``number_text``."""
    db = duckdb.connect()
    db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
    db.execute("INSERT INTO resources VALUES ('o1', 'Observation', ?, 'p1')",
               ['{"resourceType":"Observation","id":"o1","' + element + '":' + number_text + '}'])
    db.execute("CREATE TABLE valueset_codes(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)")
    return db


@pytest.mark.parametrize("operator, expected", [("=", 1), ("!=", 0), (">=", 1), ("<=", 1), (">", 0), ("<", 0)])
def test_an_integer_beyond_two_pow_53_compares_exactly(operator: str, expected: int):
    rows = [("o1", "Observation", {"resourceType": "Observation", "id": "o1", "valueInteger": BIG}, "p1")]
    assert count(rows, scalar("valueInteger", "integer", operator, str(BIG), BIG)) == expected


def test_two_integers_one_double_apart_are_not_equal():
    """DOUBLE gives one value for 9007199254740995 and 9007199254740996: an
    exact comparison tells them apart in both directions."""
    req = scalar("valueInteger", "integer", "=", str(BIG), BIG)
    assert count([("o1", "Observation", {"resourceType": "Observation", "id": "o1", "valueInteger": NEIGHBOUR}, "p1")], req) == 0
    assert assess_workload(contract(req), raw_row("valueInteger", str(BIG))).assessment(req.id).matching_records == 1


#: the most a JSON number gives back: the shortest text of its DOUBLE
SEVENTEEN_DIGITS = "12345678901234567"


def test_a_decimal_keeps_every_digit_the_json_store_holds():
    req = scalar("valueDecimal", "decimal", "=", SEVENTEEN_DIGITS, SEVENTEEN_DIGITS)
    assert assess_workload(contract(req), raw_row("valueDecimal", SEVENTEEN_DIGITS)).assessment(req.id).matching_records == 1
    off_by_one = str(int(SEVENTEEN_DIGITS) + 1)
    other = scalar("valueDecimal", "decimal", "=", off_by_one, off_by_one)
    assert assess_workload(contract(other), raw_row("valueDecimal", SEVENTEEN_DIGITS)).assessment(other.id).matching_records == 0


def assessed_as(req, db) -> AssessmentStatus:
    row = assess_workload(contract(req), db).assessment(req.id)
    assert row.status is AssessmentStatus.ASSESSED
    return row.matching_records


def test_a_decimal_the_json_store_does_not_carry_is_not_evaluated_never_zero():
    """CR-010: DuckDB reads a JSON number as DOUBLE and gives back only that
    DOUBLE's shortest text (``0.10000000000000001`` -> ``0.1``), so the record
    that holds the number cannot be told from one that holds ``0.1``. A count
    of 0 would be a false zero; the predicate is ``partial`` at extraction
    (the one evaluability rule) and ``predicate_not_evaluable`` at assessment."""
    for text in (NEAR_TENTH, LONG_DECIMAL):
        req = scalar("valueDecimal", "decimal", "=", text, text)
        assert predicate_is_evaluable(req.predicate) is False, text
        db = raw_row("valueDecimal", text)
        (stored,) = db.execute("SELECT json_extract_string(resource, '$.valueDecimal') FROM resources").fetchone()
        assert stored != text, "the JSON store, not the comparison, rounds here"
        row = assess_workload(contract(req), db).assessment(req.id)
        assert row.status is AssessmentStatus.UNAVAILABLE
        assert [item.reason for item in row.unavailable_inputs] == [InputReason.PREDICATE_NOT_EVALUABLE]
        assert row.matching_records is None, text


def test_decimal_is_carried_follows_the_json_store():
    assert decimal_is_carried("0.1") and decimal_is_carried("0.30000000000000004")
    assert decimal_is_carried("1.2300") and decimal_is_carried("9007199254740993")  # an exact JSON integer
    assert not decimal_is_carried(NEAR_TENTH) and not decimal_is_carried(LONG_DECIMAL)
    assert not decimal_is_carried("123456789012345678901")  # beyond the 64-bit JSON integer
    assert not decimal_is_carried("1" + "0" * 400)


def test_a_cql_decimal_literal_is_authored_at_the_implementation_scale_so_it_is_carried():
    """From CQL the literal reaches the contract at the implementation's scale
    (the engine's own DECIMAL(38,8) reading of it), which a DOUBLE carries."""
    from fhir4ds.workload import extract_workload

    cql = """library M version '1'
using FHIR version '4.0.1'
context Patient
define "D": [Observation] O where O.valueDecimal > 0.10000000000000001
"""
    c = extract_workload(cql, workload_id="w", workload_version="1")
    (predicate,) = [r for r in c.requirements if r.predicate is not None]
    (item,) = predicate.predicate.value.items
    assert Decimal(item.value) == Decimal("0.1")
    assert predicate.status is RequirementStatus.SUPPORTED
    assert predicate_is_evaluable(predicate.predicate)


@pytest.mark.parametrize("text", ["0.5", "0.1", "0.30000000000000004", "100.000000001", "1.2300", "0.0000000000000000000000000001", "-2.5"])
def test_a_decimal_the_double_carries_keeps_its_exact_comparison(text: str):
    """A literal whose value IS its DOUBLE (the usual authored decimal) is
    compared exactly, trailing zeros notwithstanding."""
    req = scalar("valueDecimal", "decimal", "=", text, text)
    assert predicate_is_evaluable(req.predicate) is True, text
    assert assessed_as(req, raw_row("valueDecimal", text)) == 1


def test_a_decimal_list_member_the_double_does_not_carry_is_not_evaluated():
    predicate = requirement(RequirementKind.PREDICATE, "Observation", element_path="valueDecimal",
                            predicate=PredicateInfo("comparison", "in", PredicateValue(
                                "list", "x", (Scalar("decimal", "0.5"), Scalar("decimal", NEAR_TENTH)))))
    assert predicate_is_evaluable(predicate.predicate) is False


def test_a_non_number_never_satisfies_a_numeric_predicate():
    """The number's text is read without ``json_extract_string``, so a string
    that looks like a number must not become one."""
    for text in ['"5"', 'true', '"abc"']:
        assert assess_workload(contract(scalar("valueInteger", "integer", "=", "5", 5)),
                               raw_row("valueInteger", text)).requirements[0].matching_records == 0


@pytest.mark.parametrize("value, operator, expected", [
    (0.1, "=", 1), (0.2, "=", 0),
    # the implementation's decimal scale is 8: an over-precision value is
    # rounded to it (the engine's DECIMAL(38,8) doctrine), so it equals 0.3
    (0.30000000000000004, "!=", 0),
    (0.3, "!=", 0),
])
def test_a_decimal_literal_keeps_its_authored_digits(value: float, operator: str, expected: int):
    rows = [("o1", "Observation", {"resourceType": "Observation", "id": "o1", "valueDecimal": value}, "p1")]
    assert count(rows, scalar("valueDecimal", "decimal", operator, "0.3" if operator == "!=" else "0.1",
                              "0.3" if operator == "!=" else "0.1")) == expected


# --- CR-003: scalar string equivalence and its null policy -------------------------
def string_req(path: str, operator: str, text: str):
    return requirement(RequirementKind.PREDICATE, "Encounter", element_path=path,
                       predicate=PredicateInfo("comparison", operator, PredicateValue(
                           "string", text, (Scalar("string", text),))))


ABSENT, NULL, OTHER = (
    ("e1", "Encounter", {"resourceType": "Encounter", "id": "e1"}, "p1"),
    ("e2", "Encounter", {"resourceType": "Encounter", "id": "e2", "status": None}, "p2"),
    ("e3", "Encounter", {"resourceType": "Encounter", "id": "e3", "status": "finished"}, "p3"),
)


@pytest.mark.parametrize("operator, expected", [
    ("!~", ["p1", "p2", "p3"]),  # CQL 1.5 §9.7: null !~ x is true, never null
    ("~", []),                   # §9.6: null ~ x is null; a null predicate keeps nothing out
    ("=", []),                   # §9.2: null = x is null
    ("!=", ["p3"]),              # §9.2: null != x is null too (a null predicate keeps nothing out)
])
def test_scalar_string_null_policy_is_the_named_code_null_policy(operator: str, expected: list[str]):
    row = assess_workload(contract(string_req("status", operator, "final")), connect([ABSENT, NULL, OTHER])).requirements[0]
    assert row.status is AssessmentStatus.ASSESSED
    assert list(row.matching_patients) == expected, operator


@pytest.mark.parametrize("operator", ["~", "!~"])
def test_scalar_string_equivalence_folds_case_and_whitespace(operator: str):
    rows = [("e1", "Encounter", {"resourceType": "Encounter", "id": "e1", "status": "A  b"}, "p1"),
            ("e2", "Encounter", {"resourceType": "Encounter", "id": "e2", "status": "a c"}, "p2")]
    (row,) = assess_workload(contract(string_req("status", operator, "a b")), connect(rows)).requirements
    assert list(row.matching_patients) == (["p1"] if operator == "~" else ["p2"])


@pytest.mark.parametrize("left, right", [
    ("FINAL", "final"), ("fin al", "final"), (" Fin  Al ", "final"), ("other", "final"), ("a\tb", "a b"),
])
def test_scalar_string_equivalence_is_the_engines_string_equivalence_key(left: str, right: str):
    """Referee: the engine's own string-equivalence key (the one its Code ``~``
    compares with). The scalar answer is that key on a plain string."""
    from fhir4ds.cql.duckdb.udf.valueset import _equivalence_key

    expected = _equivalence_key(left) == _equivalence_key(right)
    rows = [("e1", "Encounter", {"resourceType": "Encounter", "id": "e1", "status": left}, "p1")]
    (row,) = assess_workload(contract(string_req("status", "~", right)), connect(rows)).requirements
    assert bool(row.matching_records) is expected, (left, right)
    (row,) = assess_workload(contract(string_req("status", "!~", right)), connect(rows)).requirements
    assert bool(row.matching_records) is not expected, (left, right)


@pytest.mark.parametrize("left, right", [
    ("a\u00a0b", "a\u00a0b"),   # identical: CR-011 read 0 matched
    ("a\u00a0b", "a b"), ("a\u00a0b", "ab"), ("a\u2003b", "a\u2003b"),
    ("a\rb", "a b"), ("a\nb", "a b"), ("a\tb", "ab"),
    ("\t Final \n", "final"), ("a\u2028b", "a b"),  # LINE SEPARATOR is a character too
])
def test_scalar_string_equivalence_folds_tab_lf_cr_space_only(left: str, right: str):
    """CQL 1.5 §9.6 / FHIRPath whitespace lexical category (FP-13 HISTORIAN):
    String equivalence normalizes tab, LF, CR and space; an NBSP is a
    character. An identical string always matches (CR-011: the Python key
    folded every Unicode whitespace and read ``'a\u00a0b' ~ 'a\u00a0b'`` as
    0), and an NBSP on one side alone is a difference."""
    rows = [("e1", "Encounter", {"resourceType": "Encounter", "id": "e1", "status": left}, "p1")]
    expected = _python_key(left) == _python_key(right)
    (row,) = assess_workload(contract(string_req("status", "~", right)), connect(rows)).requirements
    assert bool(row.matching_records) is expected, (left, right)
    (row,) = assess_workload(contract(string_req("status", "!~", right)), connect(rows)).requirements
    assert bool(row.matching_records) is not expected, (left, right)


def _python_key(text: str) -> str:
    """What the SQL key computes, in Python: tab/LF/CR/space runs collapsed
    and end runs removed (``trim``'s characters are the same four)."""
    return _WHITESPACE.sub(" ", text).strip(" \t\n\r").casefold()


# ---- FHIR4-198: a declared equivalence cell whose SQL cannot match -----------------

#: the official record's category coding:
#: tests/data/ecqm-content-qicore-2025/input/tests/measure/
#: CMS125FHIRBreastCancerScreening/6226b04f-5e2d-4977-9169-8e9451ffa939/
#: Observation-fd6d4034-71cf-4946-97b9-45292eeb05e1.json
OBSERVATION_CATEGORY_URL = "http://terminology.hl7.org/CodeSystem/observation-category"
MAMMOGRAM_CODING = {"system": OBSERVATION_CATEGORY_URL, "code": "imaging"}
#: the same system, spelled by the CQL 1.5 string-equivalence key (case-folded)
FOLDED_URL = OBSERVATION_CATEGORY_URL.lower()


def named_code(operator: str, system: str | None, code: str = "imaging"):
    term = TerminologyInfo(TerminologyKind.CODE, "Imaging", None, None, code, system)
    predicate = requirement(RequirementKind.PREDICATE, "Observation", element_path="code",
                            predicate=PredicateInfo("comparison", operator, PredicateValue(
                                "code", "x", (Scalar("symbol", "Imaging"),))))
    return contract(requirement(RequirementKind.TERMINOLOGY, "Observation", element_path="code",
                                terminology=term), predicate), predicate


def mammogram_rows(*systems: str | None):
    return [("o1", "Observation", {"resourceType": "Observation", "id": "o1",
                                   "code": [{"coding": [{"system": system, "code": "imaging"}]}]}, "p1")
            for system in systems]


@pytest.mark.parametrize("operator, expected", [("~", 1), ("~in", 1), ("!~", 0)])
@pytest.mark.parametrize("record_system, literal_system", [
    # the fixture as it is: both sides carry the upper-case letters
    (OBSERVATION_CATEGORY_URL, OBSERVATION_CATEGORY_URL),
    # the key folds case on both sides (CQL 1.5 §5.3, §12.6)
    (OBSERVATION_CATEGORY_URL, FOLDED_URL),
    (FOLDED_URL, OBSERVATION_CATEGORY_URL),
    (OBSERVATION_CATEGORY_URL.upper(), OBSERVATION_CATEGORY_URL.lower()),
])
def test_named_code_equivalence_folds_the_system_on_both_sides_fhir4_198(
    record_system: str, literal_system: str, operator: str, expected: int,
):
    """CQL 1.5 §12.6: Code equivalence is "the code and system elements are
    equivalent"; §5.3: strings are equivalent "while ignoring case and locale,
    and normalizing whitespace". The rule is on the PAIR, so the declared
    system is folded like the record's."""
    workload, predicate = named_code(operator, literal_system)
    assessed = assess_workload(workload, connect(mammogram_rows(record_system))).assessment(predicate.id)
    assert assessed.status is AssessmentStatus.ASSESSED, assessed
    assert assessed.matching_records == expected, (record_system, literal_system, operator, assessed)


@pytest.mark.parametrize("record_system, literal_system", [
    (OBSERVATION_CATEGORY_URL, OBSERVATION_CATEGORY_URL), (FOLDED_URL, FOLDED_URL),
])
@pytest.mark.parametrize("operator, expected", [("=", 1), ("!=", 0), ("in", 1)])
def test_named_code_equality_stays_exact_on_the_system_fhir4_198(
    record_system: str, literal_system: str, operator: str, expected: int,
):
    """CQL 1.5 §5.2: equality is exact. Only the EQUIVALENT operators fold."""
    workload, predicate = named_code(operator, literal_system)
    assessed = assess_workload(workload, connect(mammogram_rows(record_system))).assessment(predicate.id)
    assert assessed.matching_records == expected, (record_system, literal_system, operator, assessed)


@pytest.mark.parametrize("record_system, literal_system, expected", [
    (OBSERVATION_CATEGORY_URL, FOLDED_URL, 0),
    (FOLDED_URL, OBSERVATION_CATEGORY_URL, 0),
    (OBSERVATION_CATEGORY_URL.upper(), OBSERVATION_CATEGORY_URL.lower(), 0),
])
def test_named_code_equality_does_not_match_a_system_of_another_case_fhir4_198(
    record_system: str, literal_system: str, expected: int,
):
    workload, predicate = named_code("=", literal_system)
    assessed = assess_workload(workload, connect(mammogram_rows(record_system))).assessment(predicate.id)
    assert assessed.matching_records == expected, (record_system, literal_system, assessed)


def test_snomed_module_record_system_is_folded_by_the_same_key_fhir4_198():
    """A SNOMED module URL in the record is read through the module pattern;
    for the equivalent operators the record's system goes through the same
    key as the literal's spellings (here: upper-case letters in the record)."""
    record = "http://SNOMED.info/sct/731000124108"
    workload, predicate = named_code("~", "http://snomed.info/sct", code="22298006")
    rows = [("o1", "Observation", {"resourceType": "Observation", "id": "o1",
                                   "code": [{"coding": [{"system": record, "code": "22298006"}]}]}, "p1")]
    assessed = assess_workload(workload, connect(rows)).assessment(predicate.id)
    assert assessed.matching_records == 1, assessed
