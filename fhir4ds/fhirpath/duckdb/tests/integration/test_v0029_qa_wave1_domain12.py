"""v0.0.29 QA wave 1, domains 1-2 — native/Python parity on the FHIRPath surface.

Each class pins one finding from the release-sweep QA reports
(``qa_issues_d01.json`` / ``qa_issues_d02.json``). The referee is PARITY plus an
explicit expected value: a divergence that both engines share is still a defect,
so every case states what the answer is, not only that the two agree.

* :class:`TestJsonNullArrayElementText` — QA-D01-001 (MEDIUM): native
  ``fhirpath_text`` answered the string ``'null'`` for a JSON-null array element.
* :class:`TestChoiceOfTypeRescueGate` — QA-D01-002 (MEDIUM): the ``ofType``
  choice rescue re-typed ordinary fields in the System namespace.
* :class:`TestSameUnitQuantityEquivalence` — QA-D02-001 (MEDIUM): same-unit
  Quantity ``~`` was decided by binary64 storage instead of §6.1.2 rounding.
* :class:`TestSingleObjectExtension` — QA-D02-002 (MEDIUM): a repeating element
  encoded as a single object was skipped by ``fn_extension``.
* :class:`TestTypedOperandErrorMessage` — QA-D02-003 (LOW): the parameter checks
  raised a raw ``TypeError`` instead of ``FHIRPathError``.
* :class:`TestIsValidQuantityArguments` — QA-D02-004 (LOW): ``fhirpath_is_valid``
  disagreed on a Quantity passed to a String/Integer parameter.
"""

from __future__ import annotations

import json

import duckdb
import pytest

from fhir4ds.fhirpath.duckdb import register_fhirpath


def _cpp_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is True
    return con


def _python_fallback_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> duckdb.DuckDBPyConnection:
    monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is False
    return con


def _both(monkeypatch: pytest.MonkeyPatch):
    yield from ((_cpp_connection(), "native"), (_python_fallback_connection(monkeypatch), "python"))


def _query(con, function: str, resource: str, expression: str):
    return con.execute(f"SELECT {function}(?::JSON, ?)", [resource, expression]).fetchone()[0]


# ---------------------------------------------------------------------------
# QA-D01-001 — a JSON-null array element has no text
# ---------------------------------------------------------------------------

_NULL_ELEMENT_CASES = [
    # (resource, expression, fhirpath_text, fhirpath_json)
    (
        {"resourceType": "Patient", "name": [{"given": [None, "b"]}]},
        "name.given",
        "b",
        '["b"]',
    ),
    (
        {"resourceType": "Patient", "name": [{"given": [None]}]},
        "name.given",
        None,
        None,
    ),
    (
        {
            "resourceType": "Observation",
            "code": {"coding": [None, {"code": "x"}]},
        },
        "code.coding",
        '{"code":"x"}',
        '[{"code":"x"}]',
    ),
    (
        {"resourceType": "Patient", "name": [None, {"family": "B"}]},
        "name",
        '{"family":"B"}',
        '[{"family":"B"}]',
    ),
]


class TestJsonNullArrayElementText:
    """QA-D01-001: a JSON-null array element is EMPTY, not the text ``'null'``.

    ``FastPathLookup``'s ARRAY branch serialized ``yyjson_arr_get_first()``
    without the ``yyjson_is_null`` guard its scalar branch has, so native
    ``fhirpath_text`` answered the four-character string ``null`` for
    ``{name:[{given:[null,"b"]}]}`` while ``fhirpath()``/``fhirpath_json()`` on
    the SAME expression answered ``["b"]`` — the native engine contradicting
    itself — and fabricated a non-null ``'null'`` where the collection is EMPTY
    (all-null array), indistinguishable downstream from a real code ``"null"``.
    The evaluator already drops null elements (``AddFlattenedJsonValue``); the
    fast path now skips them too.
    """

    @pytest.mark.parametrize("case", _NULL_ELEMENT_CASES)
    def test_text_of_a_null_element_array(self, case, monkeypatch: pytest.MonkeyPatch):
        resource, expression, expected_text, expected_json = case
        payload = json.dumps(resource)
        for con, label in _both(monkeypatch):
            try:
                actual_text = _query(con, "fhirpath_text", payload, expression)
                actual_json = _query(con, "fhirpath_json", payload, expression)
            finally:
                con.close()
            assert actual_text == expected_text, (
                f"{label}: fhirpath_text({expression}) = {actual_text!r}, "
                f"expected {expected_text!r}"
            )
            if expected_json is None:
                assert actual_json is None, f"{label}: fhirpath_json -> {actual_json!r}"
            else:
                assert json.loads(actual_json) == json.loads(expected_json), (
                    f"{label}: fhirpath_json = {actual_json!r}"
                )


# ---------------------------------------------------------------------------
# QA-D02-002 — extension encoded as a single object
# ---------------------------------------------------------------------------

_EXT_URL = "http://hl7.org/fhir/StructureDefinition/patient-birthTime"


class TestSingleObjectExtension:
    """QA-D02-002: a repeating element encoded as ONE object is still an extension.

    ``Evaluator::fn_extension`` required ``yyjson_is_arr(extensions)`` at all
    three lookup sites, so ``{"extension":{"url":…}}`` was silently skipped —
    the shape the official fixture **testLessThan28** depends on
    (``_birthDate.extension`` as an object). Every other navigation tolerates a
    singleton object (``name``, ``given``, ``contained``), and the Python
    fallback already agreed with the fixture. The array encoding stays the
    control.
    """

    def test_single_object_extension_matches_the_array_encoding(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        single = json.dumps(
            {"resourceType": "Patient", "extension": {"url": _EXT_URL, "valueString": "x"}}
        )
        array = json.dumps(
            {"resourceType": "Patient", "extension": [{"url": _EXT_URL, "valueString": "x"}]}
        )
        expression = f"extension('{_EXT_URL}').valueString"
        for con, label in _both(monkeypatch):
            try:
                single_value = _query(con, "fhirpath_json", single, expression)
                array_value = _query(con, "fhirpath_json", array, expression)
                exists = _query(con, "fhirpath_bool", single, f"extension('{_EXT_URL}').exists()")
            finally:
                con.close()
            assert json.loads(single_value) == ["x"], (
                f"{label}: extension-as-object answered {single_value!r}"
            )
            assert json.loads(array_value) == ["x"], f"{label}: array control"
            assert exists is True, f"{label}: exists() over the object extension"

    def test_birth_date_primitive_extension_on_the_shadow_element(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """The fixture's own shape: ``_birthDate.extension`` as an object."""
        resource = json.dumps(
            {
                "resourceType": "Patient",
                "birthDate": "1974-12-25",
                "_birthDate": {
                    "extension": {
                        "url": _EXT_URL,
                        "valueDateTime": "1974-12-25T14:35:45-05:00",
                    }
                },
            }
        )
        expression = f"birthDate.extension('{_EXT_URL}').valueDateTime"
        for con, label in _both(monkeypatch):
            try:
                value = _query(con, "fhirpath_json", resource, expression)
            finally:
                con.close()
            assert json.loads(value) == ["1974-12-25T14:35:45-05:00"], (
                f"{label}: birthDate.extension answered {value!r}"
            )


# ---------------------------------------------------------------------------
# QA-D02-001 — same-unit Quantity equivalence
# ---------------------------------------------------------------------------

#: §6.1.2: "values must be equal, comparison is done on values rounded to the
#: precision of the least precise operand. Trailing zeroes after the decimal are
#: ignored in determining precision." A same-unit pair needs no conversion, so
#: this is the whole rule (the half-width tolerance is the CROSS-UNIT rule).
_SAME_UNIT_CASES = [
    ("1 'cm' ~ 1.5 'cm'", False),
    ("1 'g' ~ 1.5 'g'", False),
    ("0.5 'g' ~ 1 'g'", True),  # 0.5 rounds to 1 at precision 0
    ("2 'g' ~ 1.5 'g'", True),  # 1.5 rounds to 2
    ("0.05 'g' ~ 0.1 'g'", True),  # least precision is 1 → 0.1 vs 0.1
    ("1 'g' ~ 1.1 'g'", True),
    ("1 'g' ~ 1.4 'g'", True),
    ("1 'g' ~ 1.6 'g'", False),
    ("1 'mg' ~ 1.5 'mg'", False),
    ("1 'm' ~ 1.5 'm'", False),
    # `!~` is the exact inverse (§6.1.4)
    ("1 'cm' !~ 1.5 'cm'", True),
    ("0.5 'g' !~ 1 'g'", False),
    # cross-unit tolerance path: unchanged
    ("1 'cm' ~ 10 'mm'", True),
    ("1 'cm' ~ 1 's'", False),
    ("1 year ~ 1 'a'", True),
    ("1 month ~ 1 'mo'", True),
]


class TestSameUnitQuantityEquivalence:
    """QA-D02-001: same-unit ``~`` rounds, it does not absorb binary64 noise.

    Applying the cross-unit half-width tolerance to a pair that needs no
    conversion made the answer depend on the UNIT's storage rather than on the
    values: ``1 'cm' ~ 1.5 'cm'`` was TRUE natively (0.01 vs 0.015 metres,
    ``|0.004999…| < 0.005``) and FALSE in the Python fallback, while
    ``1 'g' ~ 1.5 'g'`` was FALSE on both because grams are the base unit and
    the subtraction is exact. Twelve of the 26-case matrix disagreed. The
    native same-unit path now rounds both sides exactly, like
    ``equality.py::is_equivalent`` and ``quantityValuesEqual`` already do.
    """

    @pytest.mark.parametrize("expression,expected", _SAME_UNIT_CASES)
    def test_same_unit_equivalence(
        self, expression: str, expected: bool, monkeypatch: pytest.MonkeyPatch
    ):
        resource = json.dumps({"resourceType": "Patient"})
        for con, label in _both(monkeypatch):
            try:
                value = con.execute(
                    "SELECT fhirpath_bool(?::JSON, ?)", [resource, expression]
                ).fetchone()[0]
            finally:
                con.close()
            assert value is expected, f"{label}: {expression} = {value!r}, expected {expected!r}"


# ---------------------------------------------------------------------------
# QA-D01-002 — the ofType choice rescue
# ---------------------------------------------------------------------------

_PATIENT = json.dumps(
    {
        "resourceType": "Patient",
        "id": "p1",
        "identifier": [{"system": "urn:s", "value": "12345"}],
        "telecom": [{"system": "phone", "value": "555"}],
    }
)

_OBSERVATION = json.dumps(
    {
        "resourceType": "Observation",
        "id": "o1",
        "status": "final",
        "valueQuantity": {
            "value": 1,
            "unit": "cm",
            "system": "http://unitsofmeasure.org",
            "code": "cm",
        },
        "component": [
            {"code": {"text": "c1"}, "valueQuantity": {"value": 10, "unit": "mm"}}
        ],
    }
)

#: (resource, expression, expected) — an ordinary field that merely shares
#: ANOTHER resource's choice base name must not be re-typed in the System
#: namespace: FHIR `string` is a different type to `System.String`.
_OFTYPE_CASES = [
    (_PATIENT, "identifier.value.ofType(String)", []),
    (_PATIENT, "identifier.value.ofType(System.String)", []),
    (_PATIENT, "identifier.first().value.ofType(String)", []),
    (_PATIENT, "telecom.value.ofType(String)", []),
    (_PATIENT, "identifier.value.is(String)", [False]),
    (_PATIENT, "identifier.value.ofType(String).count()", [0]),
    (_PATIENT, "identifier.value.ofType(String).exists()", [False]),
    # the FHIR spelling of the element's own type still matches
    (_PATIENT, "identifier.value.ofType(string)", ["12345"]),
    (_PATIENT, "identifier.value.ofType(FHIR.string)", ["12345"]),
    # a genuine choice source keeps resolving
    (_OBSERVATION, "value.ofType(Quantity).exists()", [True]),
    (_OBSERVATION, "component.value.ofType(Quantity).exists()", [True]),
]


class TestChoiceOfTypeRescueGate:
    """QA-D01-002: the ``ofType`` rescue needs a real choice source.

    ``_resolve_choice_oftype``'s trailing-regex rescue gated on
    ``source_last_segment in _get_choice_type_lookup()`` — a map that is FLAT
    across resource types — so ``identifier.value`` passed it (``value`` is some
    resource's choice base) and the rescue ran ``of_type_fn`` over RAW Python
    values, which ``TypeInfo.from_value`` types in the SYSTEM namespace. FHIR
    ``string`` data then matched unqualified ``String``: ``identifier.value
    .ofType(String)`` answered ``['12345']`` on the fallback and ``[]``
    natively. The rescue now requires the container at hand to populate one of
    the base's declared arms, so a plain field defers to the engine (FP-15
    "guard-on-empty": a rescue may only supply a value it actually resolved).
    """

    @pytest.mark.parametrize("resource,expression,expected", _OFTYPE_CASES)
    def test_oftype_over_a_plain_field(
        self, resource: str, expression: str, expected: list, monkeypatch: pytest.MonkeyPatch
    ):
        for con, label in _both(monkeypatch):
            try:
                raw = _query(con, "fhirpath_json", resource, expression)
            finally:
                con.close()
            actual = [] if raw is None else json.loads(raw)
            assert actual == expected, (
                f"{label}: {expression} = {actual!r}, expected {expected!r}"
            )


# ---------------------------------------------------------------------------
# QA-D02-003 — the parameter check raises its own error class
# ---------------------------------------------------------------------------


class TestTypedOperandErrorMessage:
    """QA-D02-003: ``check_*_param`` raise ``FHIRPathError``, never ``TypeError``.

    The raise message used ``json.dumps(operand)``, which raises ``TypeError``
    for anything not JSON-serializable (``FP_Quantity``, temporal nodes,
    ``ResourceNode``), so ``'abc'.indexOf(1 'cm')`` reported
    ``Object of type FP_Quantity is not JSON serializable`` instead of the
    intended ``Expected string, got: …`` and the error class no longer
    identified the function's contract.
    """

    def test_error_class_and_message_survive_a_non_json_operand(self):
        from fhir4ds.fhirpath.engine import check_boolean_param, check_string_param
        from fhir4ds.fhirpath.engine.errors import FHIRPathError
        from fhir4ds.fhirpath.engine.nodes import FP_Quantity

        quantity = FP_Quantity(1.0, "cm")
        with pytest.raises(FHIRPathError) as string_error:
            check_string_param(quantity)
        assert "Expected string, got:" in str(string_error.value)
        with pytest.raises(FHIRPathError) as boolean_error:
            check_boolean_param(quantity)
        assert "Expected boolean, got:" in str(boolean_error.value)

    def test_the_fallback_engine_reports_the_contract_error(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        from fhir4ds.fhirpath import evaluate
        from fhir4ds.fhirpath.engine.errors import FHIRPathError

        with pytest.raises(FHIRPathError) as error:
            evaluate({"resourceType": "Patient"}, "'abc'.indexOf(1 'cm')")
        assert "Expected string, got:" in str(error.value)


# ---------------------------------------------------------------------------
# QA-D02-004 — is_valid parity for Quantity arguments
# ---------------------------------------------------------------------------

#: A Quantity where a String/Integer parameter is declared is a statically
#: known wrong-typed argument, so the expression is VALID (an execution type
#: error) — native classifies it invalid, and the fallback must agree.
_IS_VALID_CASES = [
    "'abc'.substring(1 'cm')",
    "'abc'.substring(1, 1 'cm')",
    "'abc'.substring(1.5)",
    "'abc'.substring(true)",
    "'abc'.indexOf(1)",
    "'abc'.indexOf(true)",
    "(1|2).skip(1 'cm')",
    "(1|2).take(true)",
    "(1|2)[1 'cm']",
]


class TestIsValidQuantityArguments:
    """QA-D02-004: ``fhirpath_is_valid`` agrees on Quantity arguments.

    The fallback's static §5.6 argument precheck classified Decimal, Boolean and
    String literals but not a QUANTITY literal, so ``'abc'.substring(1 'cm')``
    fell through to the runtime error its classifier accepts (True) while native
    reported False. Both engines answer NULL for the VALUE either way, which is
    why value-only parity tests never saw it.
    """

    def test_quantity_argument_validity_matches_native(self, monkeypatch: pytest.MonkeyPatch):
        cpp = _cpp_connection()
        py = _python_fallback_connection(monkeypatch)
        try:
            for expression in _IS_VALID_CASES:
                native = cpp.execute("SELECT fhirpath_is_valid(?)", [expression]).fetchone()[0]
                fallback = py.execute("SELECT fhirpath_is_valid(?)", [expression]).fetchone()[0]
                assert native == fallback, (
                    f"{expression}: native {native!r} != fallback {fallback!r}"
                )
        finally:
            cpp.close()
            py.close()

    def test_a_quantity_argument_is_a_static_argument_error(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        con = _python_fallback_connection(monkeypatch)
        try:
            for expression in ("'abc'.substring(1 'cm')", "'abc'.substring(1, 1 'cm')"):
                assert (
                    con.execute("SELECT fhirpath_is_valid(?)", [expression]).fetchone()[0]
                    is False
                ), expression
        finally:
            con.close()
