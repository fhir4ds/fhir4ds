"""FHIR4-116 — a model-qualified retrieve resolves against THAT model, or fails loudly.

CQL 1.5.3 (May 2019 STU4), Developer's Guide 3.2 "Multiple Data Models":

    If the class name has a qualifier, then the qualifier specifies the model to be searched, and
    only that model is used to attempt a resolution. If the qualifier specifies the name of a
    model that cannot be found in the current library, an error is thrown that the referenced
    model cannot be found. If an exact match is found in the referenced model, that class is
    used. If no exact match is found, an error is thrown that the qualified class name cannot be
    resolved.

and 3 "Data Models": "To reference the data types in a data model, an appropriate local using
declaration must be specified."

WHAT WAS WRONG (reproduced on dev 624c1969e06): the qualifier was decoration. When the
namespace-aware lookup missed, `_translate_retrieve` fell back to a NAMESPACE-BLIND name lookup
and then to the bare base type:

* `[BogusModel.Observation]` in a library that declares only `using FHIR` returned every
  Observation — a typo silently WIDENS the measure's input;
* `[USQualityCore.ConditionProblemsHealthConcerns]` filtered on a QI-Core URL, because the
  profile map is keyed by name and the QI-Core entry of that name had won.

THE REFEREE: the three cases the card names, per patient, on both engines, plus the namespace
case. The data is built so that each wrong lowering gives a different count:

* p1 holds one Observation carrying the US Quality Core simple-observation profile and one
  Observation with no profile at all — a dropped filter answers 2 where 1 is right;
* p1 holds one Condition tagged with the US Quality Core problems-profile and one tagged with
  the QI-Core profile of the same name — filtering on the wrong namespace answers 2 where 1 is
  right.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.errors import TranslationError
from .wasm_runtime_helpers import no_python_connection

_USQC = "http://fhir.org/guides/astp/us-quality-core/StructureDefinition/"
_QICORE = "http://hl7.org/fhir/us/qicore/StructureDefinition/"

_HEADER = "library F116 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"
#: the library declares a second model, as the CMS 2025 US Core measures do
_HEADER_USQC = (
    "library F116 version '1.0.0'\nusing FHIR version '4.0.1'\n"
    "using USQualityCore version '6.0.0'\ncontext Patient\n\n"
)

_RESOURCES = [
    ("p1", "Patient", None),
    ("p2", "Patient", None),
    # p1: one profiled + one unprofiled Observation; p2: one unprofiled
    ("o1", "Observation", {"profile": [_USQC + "us-quality-core-simple-observation"]}),
    ("o2", "Observation", None),
    ("o3", "Observation", None, "p2"),
    # p1: one Condition in each model's namespace, same profile NAME
    ("c1", "Condition", {"profile": [_USQC + "us-quality-core-condition-problems-health-concerns"]}),
    ("c2", "Condition", {"profile": [_QICORE + "qicore-condition-problems-health-concerns"]}),
]


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(resourceType VARCHAR, id VARCHAR, patient_ref VARCHAR, "
        "resource VARCHAR)"
    )
    for entry in _RESOURCES:
        rid, rtype, meta = entry[0], entry[1], entry[2]
        pid = entry[3] if len(entry) > 3 else "p1"
        body = {"resourceType": rtype, "id": rid}
        if rtype == "Observation":
            body["status"] = "final"
        if meta:
            body["meta"] = meta
        con.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", [
            rtype, rid, None if rtype == "Patient" else pid, json.dumps(body)])


def _translate(con, header: str, expression: str):
    """Translate `expression` as one definition; return its population SQL."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(header + 'define "R": ' + expression + "\n")
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library, output_columns={"R": "R"}, parameters={}, patient_ids=None
    )


def _sql_text(con, header: str, expression: str) -> str:
    return " ".join(_translate(con, header, expression).split())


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


def _counts(con, sql: str) -> list:
    rows = con.execute(sql).df().sort_values("patient_id")
    return [int(v) for v in rows["R"]]


# --- (a) a model the library does not declare ----------------------------------------------

@pytest.mark.parametrize(
    ("header", "retrieve"),
    [
        (_HEADER, "[BogusModel.Observation]"),
        # known to the profile REGISTRY, but not declared in THIS library: the spec's test is
        # the library's own `using` declarations
        (_HEADER, "[USQualityCore.MedicationRequest]"),
        (_HEADER, "[QICore.Condition]"),
    ],
)
def test_a_model_the_library_does_not_declare_is_an_error(header, retrieve):
    con = duckdb.connect()
    with pytest.raises(TranslationError, match="(?i)model.*cannot be found"):
        _translate(con, header, f"Count({retrieve})")
    con.close()


# --- (b) a class that is not in the declared model -----------------------------------------

@pytest.mark.parametrize(
    ("retrieve", "message"),
    [
        ("[USQualityCore.NoSuchProfile]", "cannot be resolved"),
        # the FHIR-qualified spelling keeps the existing typed unknown-type error
        ("[FHIR.NoSuchType]", "Unknown FHIR resource type 'NoSuchType'"),
    ],
)
def test_a_class_missing_from_the_declared_model_is_an_error(retrieve, message):
    con = duckdb.connect()
    with pytest.raises(TranslationError, match=message):
        _translate(con, _HEADER_USQC, f"Count({retrieve})")
    con.close()


# --- the namespace: a qualified retrieve is ITS model's class -------------------------------

#: names defined by more than one model; the flat name map keeps only one entry for each
_SHARED_NAMES = [
    "CommunicationNotDone", "ConditionEncounterDiagnosis", "ConditionProblemsHealthConcerns",
    "LaboratoryResultObservation", "MedicationAdministrationNotDone", "MedicationNotRequested",
    "ObservationCancelled", "ObservationClinicalResult", "ObservationScreeningAssessment",
    "ProcedureNotDone", "ServiceNotRequested", "SimpleObservation", "TaskRejected",
]


def test_a_shared_name_resolves_inside_its_own_namespace():
    """Before: the namespace-aware lookup returned None for every US Quality Core name that
    QI-Core also defines, and for every QICore name; the translator then chose by NAME."""
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    registry = CQLToSQLTranslator()._context.profile_registry
    problems = []
    for name in _SHARED_NAMES:
        resolved = registry.resolve_qualified_profile("USQualityCore", name)
        if resolved is None or "us-quality-core-" not in (resolved[1] or ""):
            problems.append(f"[USQualityCore.{name}]: -> {resolved}")
        # QI-Core's own entry for the name. Its canonical is the QI-Core profile or, for
        # profiles QI-Core adopts unchanged (e.g. the US Core lab observation), the adopted
        # one — never the US Quality Core profile of the same name.
        resolved = registry.resolve_qualified_profile("QICore", name)
        if resolved is None or "us-quality-core-" in (resolved[1] or ""):
            problems.append(f"[QICore.{name}]: -> {resolved}")
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("retrieve", "cte_name", "expected"),
    [
        ("[USQualityCore.ConditionProblemsHealthConcerns]",
         "Condition (us-quality-core-condition-problems-health-concerns)", [2, 0]),
        # no filter (see the scope note): every Observation of the patient, p2's included
        ("[USQualityCore.SimpleObservation]", "Observation", [2, 1]),
    ],
)
def test_the_retrieve_is_its_models_profile_not_another_models(engine, retrieve, cte_name, expected):
    """The retrieve lowers to ITS model's profile: the CTE is named for the US Quality Core
    profile, where it used to be named for the QI-Core profile of the same name.

    SCOPE NOTE (not asserted here): which URLs the meta.profile filter OR-chains, and whether
    it is on, is unchanged by this fix. `[USQualityCore.ConditionProblemsHealthConcerns]` still
    also matches the QI-Core sibling (p1's two Conditions, one per model: count 2) and
    `[USQualityCore.SimpleObservation]` still carries no filter, because the curated flag is
    kept per NAME. Narrowing that to the model's own entry moved ten gated measures' answers
    in a first attempt and is carded separately."""
    with _engine(engine) as con:
        sql = _sql_text(con, _HEADER_USQC, f"Count({retrieve})")
        assert f'"{cte_name}" AS MATERIALIZED' in sql
        assert _counts(con, sql) == expected


# --- (c) a base type in the declared model is the base retrieve -----------------------------

#: (retrieve, per-patient count) — a model-qualified BASE type is the base retrieve: no profile
#: filter, every Observation of the patient (p1 two, p2 one). The fixture holds no Encounter.
_BASE_TYPES = [
    ("[FHIR.Observation]", [2, 1]),
    ("[USQualityCore.Observation]", [2, 1]),
    ("[USQualityCore.Encounter]", [0, 0]),
    ("[Observation]", [2, 1]),  # control: unqualified is unchanged
]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(("retrieve", "expected"), _BASE_TYPES)
def test_a_base_type_in_the_declared_model_is_the_base_retrieve(engine, retrieve, expected):
    with _engine(engine) as con:
        sql = _sql_text(con, _HEADER_USQC, f"Count({retrieve})")
        assert "meta.profile" not in sql, "a model-qualified BASE type must not grow a profile filter"
        assert _counts(con, sql) == expected


# --- the corpus guard: every model-qualified retrieve in the gated suites keeps resolving ----

def _corpus_retrieves():
    """(model, type) of every Retrieve with a model qualifier in the two gated DQM suites."""
    import pathlib

    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.parser import ast_nodes as ast

    root = pathlib.Path(__file__).resolve().parents[4] / "tests" / "data"
    found = {}

    def walk(node, usings):
        if isinstance(node, ast.Retrieve) and getattr(node, "model", None):
            found[(tuple(sorted(usings)), node.model, node.type)] = found.get(
                (tuple(sorted(usings)), node.model, node.type), 0) + 1
        if isinstance(node, (list, tuple)):
            for child in node:
                walk(child, usings)
        elif hasattr(node, "__dict__") and not isinstance(node, (str, bytes)):
            for value in vars(node).values():
                walk(value, usings)

    for path in sorted(root.rglob("*.cql")):
        if "qicore-2026" in str(path):  # not a gated suite
            continue
        try:
            library = parse_cql(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # a helper file that is not a library on its own
            continue
        usings = {(u.alias or u.model.rsplit(".", 1)[-1]) for u in library.using}
        walk(library.statements, usings)
    return found


def test_every_model_qualified_retrieve_in_the_gated_corpus_resolves_under_the_spec_rule():
    """The fix raises on a model the library does not declare. No gated measure may hit that."""
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    from fhir4ds.cql.translator.expressions._query import _spec_resource_types

    registry = CQLToSQLTranslator()._context.profile_registry
    base_types = _spec_resource_types()
    problems = []
    for (usings, model, rtype), sites in sorted(_corpus_retrieves().items()):
        if model in ("FHIR", "System"):
            continue
        if model not in usings:
            problems.append(f"[{model}.{rtype}] x{sites}: model not declared (using {sorted(usings)})")
        # a model-qualified class is either the model's profiled class or the base FHIR type
        elif (registry.resolve_qualified_profile(model, rtype) is None
              and rtype not in base_types):
            problems.append(f"[{model}.{rtype}] x{sites}: no class in model {model}")
    assert not problems, "\n".join(problems)
