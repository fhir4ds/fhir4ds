"""WP-56 — an unresolvable canonical URL in the retrieve terminology position must fail loudly.

CQL 1.5.3 (May 2019 STU4) & CQL 2.0.0-R2 STU 1:
- Appendix A (`retrieve`): ``'[' (contextIdentifier '->')? namedTypeSpecifier
  (':' (codePath codeComparator)? terminology)? ']'``
- Author's Guide §Retrieves: the ``: terminology`` slot filters by declared terminology
  (valuesets, code systems, or codes).
- Language Semantics §Retrieves: FHIR profiles / ``templateId`` come from the data model's
  ``namedTypeSpecifier`` via ``using``, never from the terminology slot.

Expected-behaviour matrix (pinned by this file):
  (a) A canonical URL that is a KNOWN FHIR profile canonical (QI-Core, US Core,
      USQualityCore, generic or named, including ``|version`` suffixes) placed in the
      terminology position without a matching valueset/code declaration -> typed
      ``TranslationError`` naming the canonical, noting it is a FHIR profile canonical,
      and suggesting the profiled retrieve type.
  (b) A canonical URL that is an UNKNOWN URL (``http://``, ``https://``, ``urn:``,
      double-quoted ``Identifier`` or single-quoted ``Literal``, direct or with a
      comparator / multi-filter / promoted function) -> typed ``TranslationError``
      naming the unresolvable canonical.
  (c) A quoted identifier that names a DECLARED valueset (including one whose quoted
      name happens to be a URL), code, or codesystem -> control, unchanged, verified per
      patient on both engines (desktop Python-authority registration and no-Python C++).
"""

from __future__ import annotations

import pathlib

import duckdb
import pytest

from .wasm_runtime_helpers import no_python_connection
import fhir4ds
from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator


_HEADER_FHIR = """library TestWP56 version '1.0.0'
using FHIR version '4.0.1'
"""

_HEADER_USCORE = """library TestWP56 version '1.0.0'
using USCore version '6.1.0'
"""

_VS_GLUCOSE_URL = "http://example.org/ValueSet/glucose-lab"
_VS_CAT_URL = "http://example.org/ValueSet/obs-category-lab"

_FIXTURES = [
    {"resourceType": "Patient", "id": "p1"},
    {"resourceType": "Patient", "id": "p2"},
    {"resourceType": "Patient", "id": "p3"},
    # p1: two glucose observations (one lab category, one vital-signs) + one heart-rate obs
    {
        "resourceType": "Observation",
        "id": "obs-p1-g1",
        "status": "final",
        "subject": {"reference": "Patient/p1"},
        "category": [
            {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "laboratory"}]}
        ],
        "code": {"coding": [{"system": "http://loinc.org", "code": "2345-7"}]},
    },
    {
        "resourceType": "Observation",
        "id": "obs-p1-g2",
        "status": "final",
        "subject": {"reference": "Patient/p1"},
        "category": [
            {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "vital-signs"}]}
        ],
        "code": {"coding": [{"system": "http://loinc.org", "code": "2339-0"}]},
    },
    {
        "resourceType": "Observation",
        "id": "obs-p1-hr",
        "status": "final",
        "subject": {"reference": "Patient/p1"},
        "code": {"coding": [{"system": "http://loinc.org", "code": "8867-4"}]},
    },
    # p2: only one non-glucose (heart-rate) observation
    {
        "resourceType": "Observation",
        "id": "obs-p2-hr",
        "status": "final",
        "subject": {"reference": "Patient/p2"},
        "code": {"coding": [{"system": "http://loinc.org", "code": "8867-4"}]},
    },
    # p3: no observations at all
]

_VALUESETS = [
    {
        "resourceType": "ValueSet",
        "id": "glucose-lab",
        "url": _VS_GLUCOSE_URL,
        "status": "active",
        "expansion": {
            "contains": [
                {"system": "http://loinc.org", "code": "2345-7"},
                {"system": "http://loinc.org", "code": "2339-0"},
            ]
        },
    },
    {
        "resourceType": "ValueSet",
        "id": "obs-category-lab",
        "url": _VS_CAT_URL,
        "status": "active",
        "expansion": {
            "contains": [
                {
                    "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                    "code": "laboratory",
                }
            ]
        },
    },
]


def _make_engine_connection(engine: str):
    """Return a DuckDB connection + cleanup handle for desktop Python-authority or no-Python C++."""
    if engine == "python":
        con = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
        fhir4ds.register(con)
        return con, None
    if engine == "no_python":
        ctx = no_python_connection()
        con = ctx.__enter__()
        return con, ctx
    raise ValueError(f"Unknown engine: {engine}")


def _load_fixture_data(con: duckdb.DuckDBPyConnection) -> None:
    loader = FHIRDataLoader(con)
    loader.load_resources(_FIXTURES)
    loader.load_valuesets(_VALUESETS)


def _translate(cql: str, library_loader=None) -> str:
    translator = CQLToSQLTranslator(library_loader=library_loader)
    return translator.translate_library_to_population_sql(parse_cql(cql))


def _run_per_patient(engine: str, cql: str, library_loader=None) -> dict:
    con, ctx = _make_engine_connection(engine)
    try:
        _load_fixture_data(con)
        sql = _translate(cql, library_loader=library_loader)
        rows = con.execute(sql).fetchall()
        cols = [d[0] for d in con.description]
        pid_idx = cols.index("patient_id")
        val_idx = cols.index("Result")
        return {row[pid_idx]: row[val_idx] for row in rows}
    finally:
        if ctx is not None:
            ctx.__exit__(None, None, None)
        else:
            con.close()


# --- (a) Known FHIR profile canonical in the terminology position ---------------------------


@pytest.mark.parametrize(
    ("header", "retrieve", "canonical", "expected_hint"),
    [
        (
            _HEADER_FHIR,
            '[Observation: "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure",
            "BloodPressureProfile",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure|6.1.0"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure|6.1.0",
            "BloodPressureProfile",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure#Observation.component"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure#Observation.component",
            "BloodPressureProfile",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure|6.1.0#Observation.component"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure|6.1.0#Observation.component",
            "BloodPressureProfile",
        ),
        (
            _HEADER_USCORE,
            '[Observation: "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure",
            "USCore.BloodPressureProfile",
        ),
        (
            _HEADER_FHIR,
            '[Condition: "http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-condition-problems-health-concerns"]',
            "http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-condition-problems-health-concerns",
            "ConditionProblemsHealthConcerns",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-observation"]',
            "http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-observation",
            "Observation",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "http://hl7.org/fhir/us/core/StructureDefinition/us-core-observation-lab"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-observation-lab",
            "LaboratoryResultObservationProfile",
        ),
        (
            _HEADER_FHIR,
            '[MedicationRequest: "http://fhir.org/guides/astp/us-quality-core/StructureDefinition/us-quality-core-medicationrequest"]',
            "http://fhir.org/guides/astp/us-quality-core/StructureDefinition/us-quality-core-medicationrequest",
            "USQualityCoreMedicationRequest",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "http://fhir.org/guides/astp/us-quality-core/StructureDefinition/us-quality-core-observation-lab"]',
            "http://fhir.org/guides/astp/us-quality-core/StructureDefinition/us-quality-core-observation-lab",
            "LaboratoryResultObservation",
        ),
        (
            _HEADER_FHIR,
            "[Observation: 'http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure']",
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure",
            "BloodPressureProfile",
        ),
        (
            _HEADER_FHIR,
            '[Observation: code in "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure",
            "BloodPressureProfile",
        ),
        (
            _HEADER_FHIR,
            '[Observation: category contains "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure",
            "BloodPressureProfile",
        ),
        (
            _HEADER_FHIR,
            '[Observation: category ~contains "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure"]',
            "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure",
            "BloodPressureProfile",
        ),
    ],
    ids=[
        "us-core-blood-pressure quoted",
        "us-core-blood-pressure versioned",
        "us-core-blood-pressure fragment",
        "us-core-blood-pressure versioned+fragment",
        "us-core-blood-pressure prefers declared USCore model",
        "qicore-condition-problems-health-concerns",
        "qicore generic observation",
        "us-core-observation-lab",
        "us-quality-core-medicationrequest",
        "us-quality-core-observation-lab alternate",
        "us-core-blood-pressure single-quoted literal",
        "us-core-blood-pressure binary in",
        "us-core-blood-pressure binary contains",
        "us-core-blood-pressure binary ~contains",
    ],
)
def test_known_profile_canonical_in_terminology_position_raises_typed_error(
    header, retrieve, canonical, expected_hint
):
    """Case (a): a known FHIR profile canonical in the terminology slot is rejected loudly,
    naming the canonical, stating it is a FHIR profile, and suggesting the profiled type."""
    cql = f"{header}context Patient\ndefine Result: Count({retrieve})\n"
    with pytest.raises(TranslationError) as exc_info:
        _translate(cql)
    msg = str(exc_info.value)
    assert canonical in msg
    assert "profile" in msg.lower()
    assert expected_hint in msg


# --- (b) Unknown canonical URL in the terminology position ----------------------------------


@pytest.mark.parametrize(
    ("header", "retrieve", "canonical"),
    [
        (
            _HEADER_FHIR,
            '[Observation: "http://example.org/StructureDefinition/nope"]',
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            "[Observation: 'http://example.org/StructureDefinition/nope']",
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "https://example.org/ValueSet/missing"]',
            "https://example.org/ValueSet/missing",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "urn:oid:2.16.840.1.113883.3.9999.1"]',
            "urn:oid:2.16.840.1.113883.3.9999.1",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "HTTP://example.org/StructureDefinition/UPPER"]',
            "HTTP://example.org/StructureDefinition/UPPER",
        ),
        (
            _HEADER_FHIR,
            '[Observation: code in "http://example.org/StructureDefinition/nope"]',
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: code ~in "http://example.org/StructureDefinition/nope"]',
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            "[Observation: code in 'http://example.org/StructureDefinition/nope']",
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: code = "http://example.org/StructureDefinition/nope"]',
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: code ~ "http://example.org/StructureDefinition/nope"]',
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: category contains "http://example.org/StructureDefinition/nope"]',
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: Code \'8867-4\' from "http://example.org/CodeSystem/nope"]',
            "http://example.org/CodeSystem/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: code = Code \'8867-4\' from "http://example.org/CodeSystem/nope"]',
            "http://example.org/CodeSystem/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: {"http://example.org/StructureDefinition/nope"}]',
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_FHIR,
            '[Observation: "urn:cql:code:http://loinc.org|8867-4"]',
            "urn:cql:code:http://loinc.org|8867-4",
        ),
        (
            _HEADER_FHIR,
            '[FHIR.Observation: "http://example.org/StructureDefinition/nope"]',
            "http://example.org/StructureDefinition/nope",
        ),
        (
            _HEADER_USCORE,
            '[USCore.BloodPressureProfile: "http://example.org/StructureDefinition/nope"]',
            "http://example.org/StructureDefinition/nope",
        ),
    ],
    ids=[
        "http unknown StructureDefinition (card symptom)",
        "single-quoted literal http URL",
        "https unknown ValueSet",
        "urn:oid unknown",
        "uppercase HTTP scheme",
        "binary code in unknown URL",
        "binary code ~in unknown URL",
        "binary code in single-quoted URL",
        "binary code = unknown URL",
        "binary code ~ unknown URL",
        "binary category contains unknown URL",
        "CodeSelector undeclared canonical system",
        "binary code = CodeSelector undeclared canonical system",
        "ListExpression unknown canonical element",
        "raw internal urn:cql:code spoof",
        "FHIR-qualified type with unknown URL",
        "USCore-qualified profile with unknown URL",
    ],
)
def test_unknown_canonical_url_in_terminology_position_raises_typed_error(
    header, retrieve, canonical
):
    """Case (b): an undeclared canonical URL in the terminology slot raises TranslationError
    naming the unresolvable reference instead of silently emitting 0 rows."""
    cql = f"{header}context Patient\ndefine Result: Count({retrieve})\n"
    with pytest.raises(TranslationError) as exc_info:
        _translate(cql)
    msg = str(exc_info.value)
    assert canonical in msg
    assert "valueset" in msg.lower()


def test_unknown_canonical_url_in_multifilter_additional_filter_raises_typed_error():
    """CQL 2.0 multi-filter additional filters validate canonical URLs identically."""
    bad_url = "http://example.org/StructureDefinition/nope-extra"
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "Glucose Lab": \'{_VS_GLUCOSE_URL}\'\n'
        f'context Patient\n'
        f'define Result: Count([Observation: code in "Glucose Lab", category in "{bad_url}"])\n'
    )
    with pytest.raises(TranslationError) as exc_info:
        _translate(cql)
    assert bad_url in str(exc_info.value)


def test_unknown_canonical_url_inside_promoted_function_raises_typed_error():
    """Function-promotion pre-scan (`_retrieve_promotion_source`) enforces the same rule."""
    bad_url = "http://example.org/StructureDefinition/nope-promoted"
    cql = (
        f'{_HEADER_FHIR}'
        f'context Patient\n'
        f'define function Tag(o Observation): o.status\n'
        f'define Result: ([Observation: "{bad_url}"] O return Tag(O))\n'
    )
    with pytest.raises(TranslationError) as exc_info:
        _translate(cql)
    assert bad_url in str(exc_info.value)


def test_undeclared_url_matching_declared_valueset_url_raises_and_suggests_declared_name():
    """Passing a declared valueset's URL instead of its CQL identifier still fails loudly,
    and suggests the declared identifier name."""
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "Glucose Lab": \'{_VS_GLUCOSE_URL}\'\n'
        f'context Patient\n'
        f'define Result: Count([Observation: "{_VS_GLUCOSE_URL}"])\n'
    )
    with pytest.raises(TranslationError) as exc_info:
        _translate(cql)
    msg = str(exc_info.value)
    assert _VS_GLUCOSE_URL in msg
    assert "Glucose Lab" in msg


def test_single_quoted_literal_url_never_resolves_even_if_valueset_has_url_as_name():
    """In CQL, single quotes are a String literal, never a valueset identifier reference."""
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "{_VS_GLUCOSE_URL}": \'{_VS_GLUCOSE_URL}\'\n'
        f'context Patient\n'
        f"define Result: Count([Observation: '{_VS_GLUCOSE_URL}'])\n"
    )
    with pytest.raises(TranslationError) as exc_info:
        _translate(cql)
    assert _VS_GLUCOSE_URL in str(exc_info.value)


def test_undeclared_url_matching_versioned_declared_valueset_suggests_declared_name():
    """A versioned declared valueset URL is still suggested when the caller passes the bare URL."""
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "Glucose Lab": \'{_VS_GLUCOSE_URL}|1.0.0\'\n'
        f'context Patient\n'
        f'define Result: Count([Observation: "{_VS_GLUCOSE_URL}"])\n'
    )
    with pytest.raises(TranslationError) as exc_info:
        _translate(cql)
    msg = str(exc_info.value)
    assert _VS_GLUCOSE_URL in msg
    assert "Glucose Lab" in msg


@pytest.mark.parametrize(
    "retrieve",
    [
        '[Observation: ""]',
        "[Observation: '']",
        '[Observation: "   "]',
        '[Observation: code in "Glucose Lab", category in ""]',
        "[Observation: code in \"Glucose Lab\", category in '']",
    ],
    ids=[
        "empty quoted identifier",
        "empty single-quoted literal",
        "whitespace-only quoted identifier",
        "multi-filter empty quoted identifier",
        "multi-filter empty single-quoted literal",
    ],
)
def test_empty_terminology_reference_raises_typed_error(retrieve):
    """Empty/whitespace terminology must not silently drop the filter (over-inclusion)."""
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "Glucose Lab": \'{_VS_GLUCOSE_URL}\'\n'
        f'context Patient\n'
        f'define Result: Count({retrieve})\n'
    )
    with pytest.raises(TranslationError, match="(?i)empty terminology"):
        _translate(cql)


def test_multifilter_codeselector_with_undeclared_canonical_system_raises():
    """Multi-filter CodeSelector with an undeclared canonical system raises TranslationError."""
    bad_cs = "http://example.org/CodeSystem/nope-mf"
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "Glucose Lab": \'{_VS_GLUCOSE_URL}\'\n'
        f'context Patient\n'
        f'define Result: Count([Observation: code in "Glucose Lab", '
        f'category = Code \'laboratory\' from "{bad_cs}"])\n'
    )
    with pytest.raises(TranslationError) as exc_info:
        _translate(cql)
    assert bad_cs in str(exc_info.value)


# --- (c) Controls: declared terminology resolves and answers per patient on both engines ----


@pytest.mark.parametrize("engine", ["python", "no_python"])
def test_declared_valueset_control_answers_per_patient_on_both_engines(engine):
    """Case (c): a quoted identifier naming a declared valueset is unchanged and
    preserves per-patient isolation (no cross-patient leakage)."""
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "Glucose Lab": \'{_VS_GLUCOSE_URL}\'\n'
        f'context Patient\n'
        f'define Result: [Observation: "Glucose Lab"] O return O.id\n'
    )
    got = _run_per_patient(engine, cql)
    assert set(got["p1"] or []) == {"obs-p1-g1", "obs-p1-g2"}
    assert list(got["p2"] or []) == []
    assert list(got["p3"] or []) == []
    # Foreign-patient ids never leak
    assert "obs-p1-g1" not in (got["p2"] or [])
    assert "obs-p1-g1" not in (got["p3"] or [])
    assert "obs-p2-hr" not in (got["p1"] or [])


@pytest.mark.parametrize("engine", ["python", "no_python"])
def test_declared_valueset_whose_quoted_identifier_is_a_url_still_resolves(engine):
    """Case (c) edge: when a library explicitly declares a valueset whose quoted identifier
    happens to be a URL, declared lookup wins and filters per patient identically."""
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "{_VS_GLUCOSE_URL}": \'{_VS_GLUCOSE_URL}\'\n'
        f'context Patient\n'
        f'define Result: Count([Observation: "{_VS_GLUCOSE_URL}"])\n'
    )
    assert _run_per_patient(engine, cql) == {"p1": 2, "p2": 0, "p3": 0}


@pytest.mark.parametrize("engine", ["python", "no_python"])
def test_declared_code_and_codesystem_controls_answer_per_patient_on_both_engines(engine):
    """Declared `code`, `codesystem`, and binary `CodeSelector` retrieves are unaffected."""
    cql_code = (
        f'{_HEADER_FHIR}'
        f'codesystem "LOINC": \'http://loinc.org\'\n'
        f'code "Heart Rate": \'8867-4\' from "LOINC"\n'
        f'context Patient\n'
        f'define Result: Count([Observation: "Heart Rate"])\n'
    )
    assert _run_per_patient(engine, cql_code) == {"p1": 1, "p2": 1, "p3": 0}

    cql_cs = (
        f'{_HEADER_FHIR}'
        f'codesystem "LOINC": \'http://loinc.org\'\n'
        f'context Patient\n'
        f'define Result: Count([Observation: "8867-4" in "LOINC"])\n'
    )
    assert _run_per_patient(engine, cql_cs) == {"p1": 1, "p2": 1, "p3": 0}

    cql_selector = (
        f'{_HEADER_FHIR}'
        f'codesystem "LOINC": \'http://loinc.org\'\n'
        f'context Patient\n'
        f'define Result: Count([Observation: code = Code \'8867-4\' from "LOINC"])\n'
    )
    assert _run_per_patient(engine, cql_selector) == {"p1": 1, "p2": 1, "p3": 0}


@pytest.mark.parametrize("engine", ["python", "no_python"])
def test_included_library_code_with_equivalent_contains_resolves_per_patient(engine):
    """`~contains` resolves a library-qualified declared code (`Helper.\"Heart Rate\"`)."""
    helper_cql = (
        "library HelperCodeWP56 version '1.0.0'\n"
        "using FHIR version '4.0.1'\n"
        "codesystem \"LOINC\": 'http://loinc.org'\n"
        "code \"Heart Rate\": '8867-4' from \"LOINC\"\n"
        "context Patient\n"
    )
    parent_cql = (
        f"{_HEADER_FHIR}"
        "include HelperCodeWP56 version '1.0.0' called Helper\n"
        "context Patient\n"
        'define Result: Count([Observation: code ~contains Helper."Heart Rate"])\n'
    )

    def _loader(name: str, version: str | None = None):
        if name == "HelperCodeWP56":
            return parse_cql(helper_cql)
        return None

    assert _run_per_patient(engine, parent_cql, library_loader=_loader) == {
        "p1": 1,
        "p2": 1,
        "p3": 0,
    }


@pytest.mark.parametrize("engine", ["python", "no_python"])
def test_multifilter_with_declared_valuesets_answers_per_patient_on_both_engines(engine):
    """CQL 2.0 multi-filter retrieves with declared valuesets stay green on both engines."""
    cql = (
        f'{_HEADER_FHIR}'
        f'valueset "Glucose Lab": \'{_VS_GLUCOSE_URL}\'\n'
        f'valueset "Lab Category": \'{_VS_CAT_URL}\'\n'
        f'context Patient\n'
        f'define Result: Count([Observation: code in "Glucose Lab", category in "Lab Category"])\n'
    )
    assert _run_per_patient(engine, cql) == {"p1": 1, "p2": 0, "p3": 0}


@pytest.mark.parametrize("engine", ["python", "no_python"])
def test_included_library_declared_valueset_control_answers_per_patient(engine):
    """A valueset declared in an included library resolves via qualified reference."""
    helper_cql = (
        "library HelperWP56 version '1.0.0'\n"
        "using FHIR version '4.0.1'\n"
        f'valueset "Glucose Lab": \'{_VS_GLUCOSE_URL}\'\n'
        "context Patient\n"
    )
    parent_cql = (
        f"{_HEADER_FHIR}"
        "include HelperWP56 version '1.0.0' called Helper\n"
        "context Patient\n"
        'define Result: Count([Observation: Helper."Glucose Lab"])\n'
    )

    def _loader(name: str, version: str | None = None):
        if name == "HelperWP56":
            return parse_cql(helper_cql)
        return None

    assert _run_per_patient(engine, parent_cql, library_loader=_loader) == {
        "p1": 2,
        "p2": 0,
        "p3": 0,
    }


def test_unresolvable_canonical_inside_included_library_raises_typed_error():
    """An unresolvable canonical URL inside an included library retrieve fails loudly too."""
    bad_url = "http://example.org/StructureDefinition/nope-included"
    helper_cql = (
        "library HelperBadWP56 version '1.0.0'\n"
        "using FHIR version '4.0.1'\n"
        "context Patient\n"
        f'define BadObs: [Observation: "{bad_url}"]\n'
    )
    parent_cql = (
        f"{_HEADER_FHIR}"
        "include HelperBadWP56 version '1.0.0' called Helper\n"
        "context Patient\n"
        "define Result: Count(Helper.BadObs)\n"
    )

    def _loader(name: str, version: str | None = None):
        if name == "HelperBadWP56":
            return parse_cql(helper_cql)
        return None

    with pytest.raises(TranslationError) as exc_info:
        _translate(parent_cql, library_loader=_loader)
    assert bad_url in str(exc_info.value)


def test_non_url_undeclared_short_name_keeps_legacy_prefix_fallback():
    """Legacy unit tests omit `valueset` declarations for short names like `\"Diabetes\"`;
    only canonical URLs are rejected so those tests remain intact."""
    cql = f'{_HEADER_FHIR}context Patient\ndefine Result: Count([Condition: "Diabetes"])\n'
    sql = _translate(cql)
    assert "http://cts.nlm.nih.gov/fhir/ValueSet/Diabetes" in sql


# --- Non-vacuous corpus guard ---------------------------------------------------------------

_UNPARSEABLE_FIXTURES = frozenset({"testE15Passing.cql", "TestContext.cql", "TestContext2.cql"})


def test_gated_dqm_corpora_have_no_unresolvable_canonical_in_retrieve_terminology():
    """Verify neither gated DQM suite places an undeclared canonical URL in a retrieve's
    terminology slot (fails loudly if the scan finds nothing)."""
    from fhir4ds.cql.errors import LexerError, ParseError
    from fhir4ds.cql.parser import ast_nodes as ast
    from fhir4ds.cql.translator.expressions._query import (
        _is_canonical_url_reference,
    )

    root = pathlib.Path(__file__).resolve().parents[5] / "tests" / "data"
    if not root.is_dir():
        pytest.skip("conformance fixture directories are not checked out")

    scanned_files = 0
    scanned_retrieves = 0
    skipped = set()
    problems = []

    def walk(node, declared_terms, fname):
        nonlocal scanned_retrieves
        if isinstance(node, ast.Retrieve) and node.terminology is not None:
            scanned_retrieves += 1
            term = node.terminology
            candidates = []
            if isinstance(term, ast.Identifier):
                candidates.append(term.name)
            elif isinstance(term, ast.Literal) and isinstance(term.value, str):
                candidates.append(term.value)
            elif isinstance(term, ast.BinaryExpression):
                right = term.right
                if isinstance(right, ast.Identifier):
                    candidates.append(right.name)
                elif isinstance(right, ast.Literal) and isinstance(right.value, str):
                    candidates.append(right.value)
            for mf in getattr(node, "additional_filters", None) or []:
                op = mf.terminology
                if isinstance(op, ast.Identifier):
                    candidates.append(op.name)
                elif isinstance(op, ast.Literal) and isinstance(op.value, str):
                    candidates.append(op.value)
            for cand in candidates:
                if cand not in declared_terms and _is_canonical_url_reference(cand):
                    problems.append(f"{fname}: [{node.type}: {cand!r}]")
        if isinstance(node, (list, tuple)):
            for child in node:
                walk(child, declared_terms, fname)
        elif hasattr(node, "__dict__") and not isinstance(node, (str, bytes)):
            for value in vars(node).values():
                walk(value, declared_terms, fname)

    for path in sorted(root.rglob("*.cql")):
        if "qicore-2026" in str(path):
            continue
        try:
            library = parse_cql(path.read_text(encoding="utf-8", errors="replace"))
        except (LexerError, ParseError):
            skipped.add(path.name)
            continue
        scanned_files += 1
        declared = (
            {v.name for v in library.valuesets}
            | {c.name for c in library.codes}
            | {cs.name for cs in library.codesystems}
            | {con.name for con in library.concepts}
        )
        walk(library.statements, declared, path.name)

    assert skipped <= _UNPARSEABLE_FIXTURES, f"parser skipped: {sorted(skipped)}"
    assert scanned_files > 0, "corpus guard scanned 0 CQL files"
    assert scanned_retrieves > 0, "corpus guard found 0 retrieves with terminology"
    assert not problems, "\n".join(problems)
