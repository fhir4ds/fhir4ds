"""v0.0.33 Domain 1/2 remediation (QA-D01-001..007, QA-D02-004/006).

Native `evaluator.cpp` fixes, each pinned on the native surface and on the
forced Python fallback so the two engines answer alike:

* QA-D01-001 (HIGH): ``X.join(<empty collection>)`` read ``arg[0]`` of an
  empty list and segfaulted the DuckDB process. §4.4.2: a single-input
  function passed an empty argument returns the empty collection.
* QA-D01-002: zero-argument ``join()`` coerced its items and returned ``''``
  for an empty input. N1 §join: String items only (error otherwise), empty
  input -> empty result (official pin ``testJoinEmpty``).
* QA-D01-004: ``split``/``encode``/``decode``/``escape``/``unescape``
  accepted extra arguments and non-String operands. §5.6 preamble: more
  than one item or a non-String item signals an error.
* QA-D01-005: ``1.precision()`` returned ``0``. §5.9: precision() applies to
  Decimal, Date, DateTime and Time only.
* QA-D01-007: ``1.round(1000)`` rendered ``-nan``; ``0.0.power(-1)``
  returned ``0.0``. §5.7.7/§5.7.8: an unrepresentable result is empty.
* QA-D02-004: string ``~`` upper-cased instead of case-folding. §6.1.2:
  equivalence ignores case under Unicode (Python ``casefold`` is the
  conformance authority).
* QA-D02-006: navigation flattened an array item one level. FHIR R4 JSON
  never nests arrays; an array item is one element of the collection.
* QA-D01-003: a CodeableConcept carrying only ``text`` was ``object``. The
  R4 model (``Observation.category``/``method``, ``Condition.severity``,
  ``Patient.maritalStatus`` are CodeableConcept; ``Observation.note`` is
  Annotation) decides, not the JSON shape.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import duckdb
import pytest

from fhir4ds.fhirpath.duckdb import register_fhirpath

_PATIENT = json.dumps(
    {
        "resourceType": "Patient",
        "id": "p",
        "active": True,
        "birthDate": "1990-06-15",
        "name": [
            {"family": "Doe", "given": ["John", "Q"], "prefix": ["Mr."]},
            {"family": "Smith", "given": ["Jane"]},
        ],
        "maritalStatus": {"text": "M"},
    }
)
_EMPTY = "{}"
_OBSERVATION = json.dumps(
    {
        "resourceType": "Observation",
        "id": "o",
        "status": "final",
        "code": {"text": "c"},
        "category": [{"text": "c"}],
        "method": {"text": "m"},
        "note": [{"text": "n", "time": "2020"}],
    }
)
_NESTED_ARRAYS = json.dumps({"resourceType": "Basic", "ll": [[1, 2], [3]]})

# (resource, expression, expected fhirpath_json text; None = empty collection)
JOIN_CASES = [
    (_EMPTY, "{}.join()", None),  # QA-D01-002: was '""'
    (_EMPTY, "('A'|'B').join()", '["AB"]'),
    (_EMPTY, "('A'|1|2).join()", None),  # QA-D01-002: non-String item
    (_EMPTY, "('A'|'B').join($this)", None),  # QA-D01-002: non-String separator
    (_EMPTY, "('A'|'B').join(1)", None),
    (_EMPTY, "('A'|'B').join({})", None),  # QA-D01-001: was a segfault
    (_EMPTY, "(1).join({})", None),
    (_EMPTY, "('A'|'B').join(('x'|'y'))", None),  # multi-item separator
    (_EMPTY, "('A'|'B').join('-','x')", None),  # arity
    (_EMPTY, "('A'|'B').join('')", '["AB"]'),
    (_EMPTY, "('A'|'B').join('-')", '["A-B"]'),
    (_PATIENT, "name[1].given.join(name[1].prefix)", None),  # empty separator path
    (_PATIENT, "name[0].given.join(name[0].prefix)", '["JohnMr.Q"]'),
    (_PATIENT, "name.prefix.join('-').empty()", '[false]'),
]

STRING_FUNCTION_CASES = [
    (_EMPTY, "(1|2).split(',')", None),
    (_EMPTY, "1.split(',')", None),
    (_EMPTY, "true.split('a')", None),
    (_EMPTY, "@2014.split('a')", None),
    (_EMPTY, "'a'.split(1)", None),
    (_EMPTY, "'a,b'.split(',', 1)", None),
    (_EMPTY, "'a,b'.split(',')", '["a","b"]'),
    (_EMPTY, "'ab'.encode('hex', 1)", None),
    (_EMPTY, "1.encode('hex')", None),
    (_EMPTY, "'ab'.encode(1)", None),
    (_EMPTY, "'ab'.encode('hex')", '["6162"]'),
    (_EMPTY, "'6162'.decode('hex', 1)", None),
    (_EMPTY, "6.decode('hex')", None),
    (_EMPTY, "'6162'.decode('hex')", '["ab"]'),
    (_EMPTY, "'a'.escape('html', 1)", None),
    (_EMPTY, "1.escape('html')", None),
    (_EMPTY, "'a'.escape(1)", None),
    (_EMPTY, "'<b>'.escape('html')", '["&lt;b&gt;"]'),
    (_EMPTY, "'a'.unescape('json', 1)", None),
    (_EMPTY, "1.unescape('json')", None),
    (_EMPTY, "'&lt;b&gt;'.unescape('html')", '["<b>"]'),
]

# Expressions whose evaluation must SIGNAL (fhirpath_is_valid is false on
# both engines): wrong arity, non-String operands, a non-String join.
# (`1.encode('hex')` and `6.decode('hex')` are empty on both engines but the
# fallback reports them valid; they stay in STRING_FUNCTION_CASES only.)
INVALID_ON_BOTH = [
    "(1|2).split(',')",
    "1.split(',')",
    "'a'.split(1)",
    "'a,b'.split(',', 1)",
    "'ab'.encode(1)",
    "1.escape('html')",
    "1.unescape('json')",
    "('A'|1|2).join()",
    "('A'|'B').join(1)",
    "('A'|'B').join(('x'|'y'))",
    "('A'|'B').join('-','x')",
]

NUMERIC_CASES = [
    (_EMPTY, "1.precision()", None),  # §5.9
    (_EMPTY, "(1|2).precision()", None),  # singleton
    (_EMPTY, "1.0.precision()", "[1]"),
    (_EMPTY, "1.round(1000)", "[1.0]"),  # was "-nan"
    (_EMPTY, "1.round(2)", "[1.0]"),
    (_EMPTY, "0.0.power(-1)", None),  # was "0.0"
    (_EMPTY, "(-0.0).power(-1)", None),
    (_EMPTY, "0.0.power(2)", "[0.0]"),
]

# §6.1.2 String Equivalence ignores case under Unicode full case folding.
EQUIVALENCE_CASES = [
    (_EMPTY, "'a' ~ 'A'", "true"),
    (_EMPTY, "'ı' ~ 'I'", "false"),  # dotless i is not I: upper-casing said true
    (_EMPTY, "'ß' ~ 'ẞ'", "true"),  # casefold ss: upper-casing said false
    (_EMPTY, "'Σ' ~ 'σ'", "true"),
    (_EMPTY, "'ﬁ' ~ 'fi'", "true"),
    (_EMPTY, "'ᾈ' ~ 'ἀι'", "true"),
    (_EMPTY, "'İ' ~ 'i'", "false"),
]

# FHIR R4 JSON: array items are objects or primitives, never arrays.
NESTED_ARRAY_CASES = [
    ("ll.count()", "[2]"),
    ("ll[0]", "[[1,2]]"),
    ("ll[1]", "[[3]]"),
    ("ll.distinct().count()", "[2]"),
    ("ll.first()", "[[1,2]]"),
]

# The R4 model names the element, with or without `coding`.
TYPE_CASES = [
    (_OBSERVATION, "category.ofType(CodeableConcept).count()", "[1]"),
    (_OBSERVATION, "category is CodeableConcept", "[true]"),
    (_OBSERVATION, "category.type().name", '["CodeableConcept"]'),
    (_OBSERVATION, "category.ofType(Element).count()", "[1]"),
    (_OBSERVATION, "method is CodeableConcept", "[true]"),
    (_OBSERVATION, "method.type().name", '["CodeableConcept"]'),
    (_OBSERVATION, "note.ofType(Annotation).count()", "[1]"),
    (_OBSERVATION, "note.type().name", '["Annotation"]'),
    (_OBSERVATION, "code.ofType(Coding).count()", "[0]"),
    (_PATIENT, "maritalStatus.type().name", '["CodeableConcept"]'),
    (_PATIENT, "maritalStatus is CodeableConcept", "[true]"),
    (_PATIENT, "maritalStatus.ofType(CodeableConcept).count()", "[1]"),
    (_PATIENT, "maritalStatus.ofType(Element).count()", "[1]"),
    (_PATIENT, "name.ofType(HumanName).count()", "[2]"),
]

# Spec-correct natively, NOT yet in the Python fallback (fhir4ds-private
# engineer_handoff_fhirpath_native.md, NEEDS_CONTEXT for Engineer I): the
# fallback does not walk `Element` for primitives, and its path->type map
# has no Condition / doseQuantity entry. Move these into TYPE_CASES once it
# does; they are asserted on the native surface only.
_CONDITION = json.dumps(
    {"resourceType": "Condition", "id": "c", "severity": {"text": "s"}, "category": [{"text": "c"}]}
)
_MEDICATION_REQUEST = json.dumps(
    {
        "resourceType": "MedicationRequest",
        "id": "m",
        "status": "active",
        "intent": "order",
        "dosageInstruction": [{"doseAndRate": [{"doseQuantity": {"value": 1, "unit": "mg"}}]}],
    }
)
NATIVE_SPEC_PINS_PENDING_PYTHON = [
    (_PATIENT, "(id|active|birthDate).ofType(Element).count()", "[3]"),  # R4: primitives derive from Element
    (_PATIENT, "name.given.ofType(Element).count()", "[3]"),
    (_CONDITION, "severity.type().name", '["CodeableConcept"]'),
    (_CONDITION, "severity is CodeableConcept", "[true]"),
    (_CONDITION, "category.type().name", '["CodeableConcept"]'),
    (_MEDICATION_REQUEST, "dosageInstruction.doseAndRate.doseQuantity.ofType(Quantity).count()", "[1]"),
    (_MEDICATION_REQUEST, "dosageInstruction.doseAndRate.doseQuantity.type().name", '["Quantity"]'),
]


_REPO_ROOT = Path(__file__).resolve().parents[5]


def _child_process(code: str, *argv: str) -> subprocess.CompletedProcess:
    """Run ``code`` in a fresh interpreter that can import this tree."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(_REPO_ROOT), env.get("PYTHONPATH", "")]))
    return subprocess.run(
        [sys.executable, "-c", "import sys\n" + code, *argv],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=str(_REPO_ROOT),
        env=env,
    )


def _connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    register_fhirpath(con)
    return con


def _python_fallback_connection(monkeypatch) -> duckdb.DuckDBPyConnection:
    monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is False
    return con


def _run(con, resource, expression):
    return con.execute("SELECT fhirpath_json(?::JSON, ?)", [resource, expression]).fetchone()[0]


class TestJoinAndStringFunctions:
    def _parity(self, monkeypatch, cases):
        native = _connection()
        fallback = _python_fallback_connection(monkeypatch)
        try:
            for resource, expression, expected in cases:
                cpp = _run(native, resource, expression)
                py = _run(fallback, resource, expression)
                assert py == expected, (expression, "python", py, expected)
                assert cpp == expected, (expression, "native", cpp, expected)
        finally:
            native.close()
            fallback.close()

    def test_join_guards_and_separator_contract(self, monkeypatch):
        self._parity(monkeypatch, JOIN_CASES)

    def test_string_functions_reject_arity_and_non_string_operands(self, monkeypatch):
        self._parity(monkeypatch, STRING_FUNCTION_CASES)

    def test_string_function_violations_are_invalid_on_both_engines(self, monkeypatch):
        native = _connection()
        fallback = _python_fallback_connection(monkeypatch)
        try:
            for expression in INVALID_ON_BOTH:
                cpp = native.execute("SELECT fhirpath_is_valid(?)", [expression]).fetchone()[0]
                py = fallback.execute("SELECT fhirpath_is_valid(?)", [expression]).fetchone()[0]
                assert py is False, (expression, "python", py)
                assert cpp is False, (expression, "native", cpp)
        finally:
            native.close()
            fallback.close()


class TestJoinWithEmptySeparatorDoesNotCrash:
    """QA-D01-001: the crash killed the whole DuckDB process, so it runs in a
    child process and the exit status is the assertion (a crash is a negative
    return code, the signal number)."""

    @pytest.mark.parametrize(
        ("resource", "expression"),
        [
            (_EMPTY, "(1|2).join({})"),
            (_EMPTY, "('A'|'B').join({})"),
            (_PATIENT, "name[1].given.join(name[1].prefix)"),
            (_PATIENT, "name.select(given.join(prefix))"),
        ],
    )
    def test_child_process_exits_cleanly(self, resource, expression):
        code = (
            "import duckdb, json\n"
            "from fhir4ds.fhirpath.duckdb import register_fhirpath\n"
            "con = duckdb.connect(config={'allow_unsigned_extensions': True})\n"
            "assert register_fhirpath(con)\n"
            "resource, expression = json.loads(sys.argv[1]), sys.argv[2]\n"
            "print(con.execute('SELECT fhirpath_json(?::JSON, ?)', [resource, expression]).fetchone()[0])\n"
            "print(con.execute('SELECT fhirpath_is_valid(?)', [expression]).fetchone()[0])\n"
        )
        completed = _child_process(code, json.dumps(resource), expression)
        assert completed.returncode == 0, (expression, completed.returncode, completed.stderr[-800:])
        assert completed.stdout.split() == ["None", "True"], (expression, completed.stdout)

    def test_is_valid_does_not_crash(self):
        code = (
            "import duckdb\n"
            "from fhir4ds.fhirpath.duckdb import register_fhirpath\n"
            "con = duckdb.connect(config={'allow_unsigned_extensions': True})\n"
            "assert register_fhirpath(con)\n"
            "print(con.execute(\"SELECT fhirpath_is_valid('(1|2).join({})')\").fetchone()[0])\n"
        )
        completed = _child_process(code)
        assert completed.returncode == 0, (completed.returncode, completed.stderr[-800:])
        assert completed.stdout.split() == ["True"]


class TestMathAndEquivalence:
    def _parity(self, monkeypatch, cases):
        native = _connection()
        fallback = _python_fallback_connection(monkeypatch)
        try:
            for resource, expression, expected in cases:
                cpp = _run(native, resource, expression)
                py = _run(fallback, resource, expression)
                assert py == expected, (expression, "python", py, expected)
                assert cpp == expected, (expression, "native", cpp, expected)
        finally:
            native.close()
            fallback.close()

    def test_precision_round_and_power_limits(self, monkeypatch):
        self._parity(monkeypatch, NUMERIC_CASES)

    def test_string_equivalence_case_folds(self, monkeypatch):
        self._parity(monkeypatch, [(r, e, f"[{v}]") for r, e, v in EQUIVALENCE_CASES])


class TestNestedArrays:
    def test_an_array_item_is_one_element(self, monkeypatch):
        native = _connection()
        fallback = _python_fallback_connection(monkeypatch)
        try:
            for expression, expected in NESTED_ARRAY_CASES:
                cpp = _run(native, _NESTED_ARRAYS, expression)
                py = _run(fallback, _NESTED_ARRAYS, expression)
                assert py == expected, (expression, "python", py, expected)
                assert cpp == expected, (expression, "native", cpp, expected)
        finally:
            native.close()
            fallback.close()


class TestModelElementType:
    def test_text_only_codeable_concept_is_a_codeable_concept(self, monkeypatch):
        native = _connection()
        fallback = _python_fallback_connection(monkeypatch)
        try:
            for resource, expression, expected in TYPE_CASES:
                cpp = _run(native, resource, expression)
                py = _run(fallback, resource, expression)
                assert py == expected, (expression, "python", py, expected)
                assert cpp == expected, (expression, "native", cpp, expected)
        finally:
            native.close()
            fallback.close()

    def test_native_pins_pending_python_engine(self):
        native = _connection()
        try:
            for resource, expression, expected in NATIVE_SPEC_PINS_PENDING_PYTHON:
                cpp = _run(native, resource, expression)
                assert cpp == expected, (expression, "native", cpp, expected)
        finally:
            native.close()
