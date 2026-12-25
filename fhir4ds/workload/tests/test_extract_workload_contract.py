"""Extractor + contract tests (FEATURE_WORKLOAD_AWARE_QUALITY_REPORTING §5.1-5.3, §7, §8).

Table-driven over small CQL snippets: one test per requirement kind and per gap
reason; includes; non-fluent receiver binding; depth cap; choice expansion;
`.value` stripping; conservation; determinism.
"""

from __future__ import annotations

import ast
import json
import re
import typing as _t
from pathlib import Path

import pytest

import fhir4ds.workload.extract as extract_module
from fhir4ds.workload import extract_workload
from fhir4ds.workload.contract import (
    SCHEMA_VERSION,
    PredicateInfo,
    PredicateValue,
    RequirementStatus,
    Scalar,
    predicate_is_evaluable,
)
from fhir4ds.workload.extract import ConservationError

REPO_ROOT = Path(__file__).resolve().parents[3]
PKG_DIR = REPO_ROOT / "fhir4ds" / "workload"

HEADER = """library Main version '1.0.0'
using QICore version '6.0.0'
include Common version '2.0.0' called Common
codesystem "CPT": 'http://www.ama-assn.org/go/cpt'
valueset "Office Visit": 'http://x/vs-office'
valueset "Versioned": 'http://x/vs-versioned' version '2020'
code "C96112": '96112' from "CPT" display 'developmental test'
parameter "Measurement Period" Interval<DateTime>
context Patient
"""

COMMON = """library Common version '2.0.0'
using QICore version '6.0.0'
context Patient
define function GetIds(list List<Task>): list.basedOn
define function FirstId(task Task): task.basedOn Task return Task.reference
define fluent function toInterval(period Period): Interval[start of period, end of period]
define function Loop(task Task): Loop(task)
define function Two(a Task, b Task): a.basedOn
define "Shared Encounter": [Encounter: type in "Office Visit"] E
"""


def extract(
    body: str, includes: dict[str, str] | None = None, declare: tuple[str, ...] = (), **kw: _t.Any,
) -> _t.Any:
    """``includes`` maps an alias to its source (``None`` = declared but unloadable).

    Every alias in ``declare`` gets an include line (version ``1.0.0``)."""
    sources = dict(includes or {})

    def loader(alias: str, version: str | None = None) -> str | None:
        return sources.get(alias)

    header = HEADER + "".join(
        f"include {alias} version '1.0.0' called {alias}\n" for alias in declare
    )
    defaults: dict[str, _t.Any] = {
        "workload_id": "org.example:test",
        "workload_version": "1",
        "kind": "library",
    }
    defaults.update(kw)
    return extract_workload(header + body, loader, **defaults)


def by_kind(contract: _t.Any, kind: str) -> list[_t.Any]:
    return [r for r in contract.requirements if r.kind.value == kind]


def paths_of(contract: _t.Any, kind: str, resource_type: str) -> list[str]:
    return sorted(r.element_path for r in by_kind(contract, kind) if r.resource_type == resource_type)


def gaps(contract: _t.Any, reason: str) -> list[_t.Any]:
    return [g for g in contract.gaps if g.reason.value == reason]


# ---------------------------------------------------------------------------
# Requirement kinds
# ---------------------------------------------------------------------------
def test_resource_requirement_from_plain_retrieve():
    c = extract('define "A": [Encounter] E')
    (r,) = by_kind(c, "resource")
    assert r.resource_type == "Encounter"
    assert r.profile is None and r.terminology is None
    assert r.element_path is None and r.predicate is None
    assert r.status.value == "supported"
    assert r.source.library == "Main" and r.source.statement == "A"
    assert r.source.path  # structural path into the AST
    assert re.fullmatch(r"[0-9a-f]{40}", r.id)


def test_profile_requirement_for_named_profile_with_registry_metadata():
    c = extract('define "A": [ConditionEncounterDiagnosis] C')
    (p,) = by_kind(c, "profile")
    assert p.resource_type == "Condition"
    assert p.profile is not None
    assert p.profile.name == "ConditionEncounterDiagnosis"
    assert p.profile.url == (
        "http://hl7.org/fhir/us/qicore/StructureDefinition/"
        "qicore-condition-encounter-diagnosis"
    )
    assert p.profile.base_type == "Condition"
    assert p.profile.model == "QICore"
    assert isinstance(p.profile.meta_profile_filter, bool)
    assert [r.resource_type for r in by_kind(c, "resource")] == ["Condition"]


def test_profile_requirement_for_model_qualified_retrieve_uses_that_model():
    c = extract('define "A": [USCore.Procedure] P')
    (p,) = by_kind(c, "profile")
    assert p.profile is not None
    assert p.profile.model == "USCore"
    assert p.profile.url == "http://hl7.org/fhir/us/core/StructureDefinition/us-core-procedure"


def test_unknown_profile_is_a_gap_and_base_type_in_a_profile_model_is_not():
    c = extract('define "A": [NotARealProfile] X\n define "B": [QICore.Procedure] Y')
    unknown = gaps(c, "unknown_profile")
    assert len(unknown) == 1 and "NotARealProfile" in unknown[0].expression_kind
    assert unknown[0].definition == "A"
    # QICore does not name a Procedure profile: the base type is still a resource requirement.
    assert {r.resource_type for r in by_kind(c, "resource")} == {"Procedure"}
    assert by_kind(c, "profile") == []


def test_terminology_requirement_valueset_code_and_additional_filter():
    c = extract(
        'define "A": ["Encounter": type in "Office Visit", class in "Versioned"] E\n'
        'define "B": [Procedure: "C96112"] P'
    )
    terms = by_kind(c, "terminology")
    office = [t for t in terms if t.terminology is not None and t.terminology.id == "Office Visit"]
    assert len(office) == 1
    t = office[0]
    assert t.terminology.kind == "valueset"
    assert t.terminology.url == "http://x/vs-office"
    assert t.terminology.version is None
    assert t.element_path == "type" and t.resource_type == "Encounter"
    assert t.status.value == "supported"
    versioned = [t for t in terms if t.terminology is not None and t.terminology.id == "Versioned"][0]
    assert versioned.terminology.version == "2020" and versioned.element_path == "class"
    code = [t for t in terms if t.terminology is not None and t.terminology.kind == "code"][0]
    assert code.terminology.code == "96112"
    assert code.terminology.system == "http://www.ama-assn.org/go/cpt"
    assert code.terminology.display == "developmental test"
    assert code.element_path == "code"  # the translator's default code path for Procedure
    # a retrieve filter is also an element read and a predicate on that element
    filters = {(p.element_path, p.predicate.operator, p.predicate.value.text) for p in by_kind(c, "predicate")}
    assert ("type", "in", '"Office Visit"') in filters
    assert ("class", "in", '"Versioned"') in filters
    assert [p for p in by_kind(c, "predicate") if p.resource_type == "Procedure"] == []  # implicit form
    assert paths_of(c, "element", "Encounter") == ["class", "type"]


def test_undeclared_terminology_identifier_is_partial_with_null_url():
    c = extract('define "A": [Encounter: "Never Declared"] E')
    (t,) = by_kind(c, "terminology")
    assert t.terminology is not None
    assert t.terminology.id == "Never Declared" and t.terminology.url is None
    assert t.status.value == "partial"


def test_element_requirement_from_property_chain_on_retrieve_alias():
    c = extract('define "A": [Encounter] E where E.status = \'finished\'')
    assert paths_of(c, "element", "Encounter") == ["status"]
    (e,) = by_kind(c, "element")
    assert e.status.value == "supported"


def test_choice_path_expands_to_one_concrete_path_per_choice_type():
    c = extract('define "A": [Observation] O where O.value is not null')
    paths = paths_of(c, "element", "Observation")
    assert "valueQuantity" in paths and "valueCodeableConcept" in paths
    assert "value" not in paths
    assert all(p.startswith("value") for p in paths)


def test_concrete_choice_spelling_and_cast_narrow_the_choice():
    c = extract(
        'define "A": [Observation] O where O.valueQuantity.value > 5\n'
        'define "B": [Procedure] P where P.performed as FHIR.dateTime is not null'
    )
    obs = [r for r in by_kind(c, "element") if r.source.statement == "A"]
    assert [r.element_path for r in obs] == ["valueQuantity.value"]
    proc = [r for r in by_kind(c, "element") if r.source.statement == "B"]
    assert [r.element_path for r in proc] == ["performedDateTime"]


def test_trailing_value_on_a_primitive_is_stripped_but_kept_on_a_complex_type():
    c = extract(
        'define "A": Patient.birthDate.value >= @2020-01-01\n'
        'define "B": Patient.active.value = true\n'
        'define "C": [Observation] O where O.valueQuantity.value > 5'
    )
    patient = paths_of(c, "element", "Patient")
    assert patient == ["active", "birthDate"]
    assert "valueQuantity.value" in paths_of(c, "element", "Observation")


def test_unknown_element_is_a_gap():
    c = extract('define "A": [Encounter] E where E.notAnElement = 1')
    (g,) = gaps(c, "unknown_element")
    assert "Encounter.notAnElement" in g.expression_kind
    assert g.definition == "A"


def test_predicate_kinds_follow_the_element_and_the_operator():
    c = extract(
        'define "A": [ServiceRequest] R where R.status in {\'active\', \'completed\'}\n'
        ' and R.intent = \'order\' and R.priority = \'routine\'\n'
        '        and R.authoredOn during day of "Measurement Period"'
    )
    preds = {p.predicate.operator: p.predicate for p in by_kind(c, "predicate")}
    status = [p for p in by_kind(c, "predicate") if p.element_path == "status"][0].predicate
    intent = [p for p in by_kind(c, "predicate") if p.element_path == "intent"][0].predicate
    priority = [p for p in by_kind(c, "predicate") if p.element_path == "priority"][0].predicate
    authored = [p for p in by_kind(c, "predicate") if p.element_path == "authoredOn"][0].predicate
    assert status.kind == "status" and status.operator == "in"
    assert (status.value.type, status.value.text) == ("list", "{'active', 'completed'}")
    assert intent.kind == "intent" and (intent.value.type, intent.value.text) == ("string", "'order'")
    assert priority.kind == "comparison"
    assert authored.kind == "temporal" and authored.operator == "during day of"
    assert (authored.value.type, authored.value.text) == ("parameter", 'day of "Measurement Period"')
    assert set(preds) == {"in", "=", "during day of"}


def test_predicate_on_a_code_path_against_a_value_set_also_requires_the_terminology():
    c = extract('define "A": [Encounter] E where E.type in "Office Visit"')
    (p,) = by_kind(c, "predicate")
    assert p.predicate.kind == "category"
    assert (p.predicate.value.type, p.predicate.value.text) == ("valueset", '"Office Visit"')
    assert [t.terminology.id for t in by_kind(c, "terminology")] == ["Office Visit"]


def test_reference_requirements_from_resolve_references_reference_and_with():
    c = extract(
        'define "A": [Condition] C where exists (C.evidence E where E.detail.resolve() = Patient)\n'
        'define "B": [Encounter] X without [Condition] C such that C.subject = X.subject\n'
        '        and X.subject.references(Patient) is not null'
    )
    refs = by_kind(c, "reference")
    got = sorted((r.resource_type, r.element_path) for r in refs)
    assert ("Condition", "evidence.detail") in got      # resolve()
    assert ("Encounter", "subject") in got              # references() and the with clause
    assert all(r.predicate is None for r in refs)


def test_only_reference_methods_turn_their_receiver_path_into_a_reference():
    c = extract(
        'define "A": [Procedure] P where P.code.zzz() is not null\n'
        'define "B": [Procedure] Q where Q.basedOn.references(Patient) is not null'
    )
    refs = [(r.element_path, r.source.statement) for r in by_kind(c, "reference")]
    assert refs == [("basedOn", "B")]
    assert [r.element_path for r in by_kind(c, "element") if r.source.statement == "A"] == ["code"]


def test_context_requirement_is_emitted_once():
    c = extract('define "A": [Encounter] E\n define "B": Patient.active')
    ctx = by_kind(c, "context")
    assert len(ctx) == 1
    assert ctx[0].resource_type == "Patient"
    assert {d.definition for d in ctx[0].dependency} == {"A", "B"}


# ---------------------------------------------------------------------------
# Gap reasons
# ---------------------------------------------------------------------------
def test_unsupported_expression_gap_for_tuple_and_case():
    c = extract(
        'define "A": First([Encounter] E return { id: E.id })\n'
        'define "B": Case when Patient.active then 1 else 2 end\n'
        'define "C": [Encounter] E return E.period'
    )
    kinds = sorted(g.expression_kind for g in gaps(c, "unsupported_expression"))
    assert "TupleExpression" in kinds and "CaseExpression" in kinds


@pytest.mark.parametrize("operator", ["union", "|", "intersect", "except"])
def test_combining_operators_pass_through_to_their_operands(operator: str):
    c = extract(
        # the symbolic form parses only without aliases on the operands
        f'define "A": ([Observation] {operator} [Procedure]) X\n'
        f"        where X.status = 'final'\n"
        'define "B": ' + "{1, 2, 3} " + operator + " {3, 4}"
    )
    assert {r.resource_type for r in by_kind(c, "resource")} == {"Observation", "Procedure"}
    assert "status" in paths_of(c, "element", "Observation")
    assert "status" in paths_of(c, "element", "Procedure")
    assert [g.expression_kind for g in c.gaps if g.expression_kind == operator] == []


def test_function_unresolved_gap_for_unknown_callee_and_unknown_method():
    c = extract('define "A": NoSuchFunction([Encounter] E)\n define "B": Patient.zzz()')
    unresolved = gaps(c, "function_unresolved")
    assert len(unresolved) == 2
    assert {g.definition for g in unresolved} == {"A", "B"}
    assert {g.expression_kind for g in unresolved} == {"NoSuchFunction", "zzz"}


def test_argument_unbound_gap_when_a_parameter_is_used_as_a_path_root_on_a_plain_argument():
    c = extract(
        'define "A": FirstId(\'not a task\')',
        {"Common": 'library Common version \'2.0.0\'\ncontext Patient\n'
                  "define function FirstId(task): task.identifier"},
    )
    (g,) = gaps(c, "argument_unbound")
    assert "'task'" in g.expression_kind


def test_depth_exceeded_gap_on_recursive_function():
    c = extract('define "A": Loop([Task] T)', {"Common": COMMON})
    (g,) = gaps(c, "depth_exceeded")
    assert g.expression_kind == "Loop"


def test_valueset_unresolved_gap_for_a_non_reference_terminology_operand():
    c = extract(
        'define "A": [Encounter: type in ToConcept(Patient)] E\n'
        'define "B": [Procedure: "Undeclared Selector"] P',
    )
    # A code selector whose code system is not declared cannot be resolved either.
    (g,) = gaps(c, "valueset_unresolved")
    assert g.definition == "A"


def test_include_missing_gap_on_every_definition_that_names_the_missing_include():
    c = extract(
        'define "A": Missing."Helper"(Patient)\n define "B": [Encounter] E\n define "C": Missing."Value"',
        {"Common": COMMON, "Missing": None}, declare=("Missing",),
    )
    missing = gaps(c, "include_missing")
    assert {g.definition for g in missing} == {"A", "C"}
    assert [lib.alias for lib in c.libraries] == [None, "Common"]


# ---------------------------------------------------------------------------
# Includes and calls
# ---------------------------------------------------------------------------
def test_include_is_loaded_and_listed_after_the_main_library():
    c = extract('define "A": Common.GetIds([Task] T)', {"Common": COMMON})
    assert [(lib.name, lib.version, lib.alias) for lib in c.libraries] == [
        ("Main", "1.0.0", None), ("Common", "2.0.0", "Common"),
    ]


def test_non_fluent_receiver_is_bound_as_the_first_positional_argument():
    # GetIds declares ONE parameter; the receiver is the only argument.
    c = extract('define "A": [Task] T return Common.GetIds(T)', {"Common": COMMON})
    assert paths_of(c, "element", "Task") == ["basedOn"]
    (e,) = by_kind(c, "element")
    via = {d.via for d in e.dependency}
    assert ("GetIds",) in via


def test_fluent_function_receiver_binds_to_its_first_parameter():
    c = extract('define "A": [Encounter] E return E.toInterval()', {"Common": COMMON})
    assert gaps(c, "function_unresolved") == [] and gaps(c, "argument_unbound") == []
    # the body only applies ``start of`` / ``end of`` to the bound parameter: no element, no gap
    assert by_kind(c, "element") == []


def test_function_body_definitions_are_walked_under_the_call_sites_via():
    c = extract('define "A": FirstId([Task] T)', {"Common": COMMON})
    assert "basedOn" in {r.element_path for r in by_kind(c, "element")}
    (r,) = [r for r in by_kind(c, "reference") if r.element_path == "basedOn.reference"]
    assert [d.via for d in r.dependency] == [("FirstId",)]
    assert r.source.library == "Common" and r.source.statement == "FirstId"


def test_argument_bound_by_arity_when_two_parameters():
    c = extract('define "A": Two([Task] T, [Task] U)', {"Common": COMMON})
    assert paths_of(c, "element", "Task") == ["basedOn"]
    assert gaps(c, "argument_unbound") == []


def test_depth_cap_is_configurable():
    body = 'define "A": Loop([Task] T)'
    assert gaps(extract(body, {"Common": COMMON}, max_call_depth=2), "depth_exceeded")
    assert len(gaps(extract(body, {"Common": COMMON}, max_call_depth=4), "depth_exceeded")) == 1


# ---------------------------------------------------------------------------
# Dependency paths
# ---------------------------------------------------------------------------
def test_dependency_paths_run_population_definition_callees():
    body = (
        'define "Pop": "Has E" and "Has T"\n'
        'define "Has E": [Encounter: type in "Office Visit"] E where E.status = \'finished\'\n'
        'define "Has T": FirstId([Task] T)'
    )
    c = extract(body, {"Common": COMMON}, kind="measure",
                populations={"Initial Population": "Pop"})
    enc = [r for r in by_kind(c, "predicate") if r.element_path == "status"][0]
    assert [(d.library, d.definition, d.population, d.via) for d in enc.dependency] == [
        ("Main", "Has E", "Initial Population", ()),
    ]
    task = [r for r in by_kind(c, "reference") if r.element_path == "basedOn.reference"][0]
    assert [(d.library, d.definition, d.population, d.via) for d in task.dependency] == [
        ("Main", "Has T", "Initial Population", ("FirstId",)),
    ]
    resource = by_kind(c, "resource")[0]
    assert resource.dependency[0].population == "Initial Population"


def test_same_requirement_reached_twice_has_one_id_and_two_dependency_paths():
    body = (
        'define "A": [Encounter: type in "Office Visit"] X\n'
        'define "B": exists([Encounter: type in "Office Visit"] Y)'
    )
    c = extract(body)
    resources = by_kind(c, "resource")
    assert len(resources) == 1
    assert sorted(d.definition for d in resources[0].dependency) == ["A", "B"]


# ---------------------------------------------------------------------------
# Conservation and determinism
# ---------------------------------------------------------------------------
def test_conservation_check_raises_when_a_node_is_not_accounted(monkeypatch: pytest.MonkeyPatch):
    from fhir4ds.workload import extract as ex

    def visit_retrieve(self: _t.Any, node: _t.Any, path: str, env: _t.Any, ctx: _t.Any) -> list[str]:
        return []  # pretends to handle the Retrieve but records nothing

    monkeypatch.setattr(ex._Extractor, "_visit_Retrieve", visit_retrieve)
    with pytest.raises(ConservationError, match="Retrieve"):
        extract('define "A": [Encounter] E')


def test_contract_is_sorted_by_id_and_deterministic():
    body = (
        'define "A": [Encounter: type in "Office Visit"] E where E.status = \'finished\'\n'
        '        and E.period during day of "Measurement Period"\n'
        'define "B": FirstId([Task] T)\n'
        'define "C": Patient.birthDate.value >= @2020-01-01'
    )
    first = extract(body, {"Common": COMMON})
    second = extract(body, {"Common": COMMON})
    assert first.to_json() == second.to_json()
    ids = [r.id for r in first.requirements]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    gids = [g.id for g in first.gaps]
    assert gids == sorted(gids)


def test_shuffled_include_order_gives_the_same_contract():
    other = "library Other version '3.0.0'\ncontext Patient\ndefine \"N\": [Coverage] C\n"
    body = 'define "A": Common.GetIds([Task] T) and Other."N" is not null'
    sources = {"Common": COMMON, "Other": other}

    def loader(alias: str, version: str | None = None) -> str | None:
        return sources.get(alias)

    inc_common = "include Common version '2.0.0' called Common\n"
    inc_other = "include Other version '3.0.0' called Other\n"
    base = HEADER.replace(inc_common, "")
    src_a = base.replace('codesystem "CPT"', inc_common + inc_other + 'codesystem "CPT"', 1) + body
    src_b = base.replace('codesystem "CPT"', inc_other + inc_common + 'codesystem "CPT"', 1) + body
    assert src_a != src_b
    kw = {"workload_id": "w", "kind": "library"}
    ca = extract_workload(src_a, loader, **kw)
    cb = extract_workload(src_b, loader, **kw)
    assert ca.to_json() == cb.to_json()
    assert [lib.alias for lib in ca.libraries] == [None, "Common", "Other"]
    assert [lib.name for lib in ca.libraries] == ["Main", "Common", "Other"]
    assert any(r.resource_type == "Coverage" for r in ca.requirements)


def test_coverage_summary_counts():
    c = extract(
        'define "A": [Encounter: type in "Office Visit"] E where E.status = \'finished\'\n'
        'define "B": First({ id: 1 })\n'
        'define "C": [Encounter] E where E.period.start is not null',
        {"Common": COMMON},
    )
    cov = c.coverage
    assert cov.definitions_total == 3
    assert cov.retrieves_total == 2
    assert (cov.fully_supported, cov.partial, cov.unsupported) == (1, 1, 1)
    assert cov.expressions_unsupported == 1


def test_contract_serialises_with_schema_version_and_plain_types():
    c = extract('define "A": [Encounter] E')
    d = c.to_dict()
    assert d["schema_version"] == SCHEMA_VERSION == "3"
    assert d["workload"] == {
        "id": "org.example:test", "version": "1", "canonical": None,
        "kind": "library", "library_name": "Main",
    }
    assert json.loads(c.to_json()) == d
    dumped = c.to_json()
    for forbidden in ("patient_id", "SELECT ", "resources "):
        assert forbidden not in dumped


# ---------------------------------------------------------------------------
# Invariants (plan §7)
# ---------------------------------------------------------------------------
def test_inv1_extractor_source_has_no_duckdb_and_no_connection():
    src = (PKG_DIR / "extract.py").read_text()
    assert not re.search(r"\bimport duckdb\b|\bfrom duckdb\b|\.connect\(|\.execute\(", src)
    # and it imports nothing from the translator's SQL layer: the two registries and the
    # translator's retrieve default paths (read-only configuration)
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add("." * node.level + (node.module or ""))
    allowed = {
        "fhir4ds.cql.parser", "fhir4ds.cql.parser.ast_nodes",
        "fhir4ds.cql.translator.profile_registry", "fhir4ds.cql.translator.fhir_schema",
        "fhir4ds.cql.translator.retrieve_config",
        ".contract",
    }
    assert {m for m in imported if m.startswith("fhir4ds")} <= allowed


#: every module of the feature that is logic (INV-9) or names FHIR knowledge (INV-10)
LOGIC_FILES = (
    *sorted(PKG_DIR.glob("*.py")),
    REPO_ROOT / "fhir4ds" / "cli" / "workload.py",
    REPO_ROOT / "fhir4ds" / "piqi" / "view_metadata.py",
    REPO_ROOT / "fhir4ds" / "piqi" / "reporting.py",
)


def test_inv9_nothing_workload_specific_in_logic():
    for f in LOGIC_FILES:
        src = f.read_text()
        assert not re.search(r"CMS\d+|ConditionEncounterDiagnosis|ObservationScreeningAssessment", src), f
        assert "measure-x" not in src, f


def test_inv10_the_fhir_knowledge_in_logic_is_the_sanctioned_set():
    """Plan §4 names ``meta.profile``, ``Reference.reference`` and
    ``resourceType``; §5.3 names the predicate kinds' elements; CQL 1.5 §8.2
    names ``birthDate``. The test pins that set EXACTLY, so another FHIR
    element name in the logic fails here and has to be adjudicated."""
    extract_src = (PKG_DIR / "extract.py").read_text()
    assess_src = (PKG_DIR / "assess.py").read_text()
    for name in ("ConditionEncounterDiagnosis", "USCore.Procedure", "us-core-procedure",
                 "qicore-condition", "Office Visit", "Observation.status", "Patient.race"):
        assert name not in extract_src and name not in assess_src, name
    # the one FHIR element name the CQL standard itself names (age operators)
    assert extract_src.count('"birthDate"') == 1 and "_PATIENT_BIRTH_DATE" in extract_src
    # the elements a predicate kind is read from (plan §5.3: status / category / intent)
    assert set(extract_module._PREDICATE_KIND_BY_ELEMENT) == {
        "status", "verificationStatus", "clinicalStatus",
        "class", "type", "category", "dischargeDisposition", "intent",
    }
    assert set(extract_module._PREDICATE_KIND_BY_ELEMENT.values()) == {"status", "category", "intent"}
    # the FHIR JSON shape the assessment reads: meta.profile, CodeableConcept.coding
    # with Coding.system / Coding.code, and Reference.reference (as a JSON path)
    assert set(re.findall(r"'(\$\.[A-Za-z._\[\]*]+)'", assess_src)) == {
        "$.code", "$.coding", "$.meta.profile[*]", "$.system", "$.reference",
    }
    # the snapshot columns the report already reads (plan §2)
    assert set(re.findall(r"""quote_identifier\(['"](\w+)['"]\)""", assess_src)) == {
        "resource", "resourceType", "id", "patient",  # ``patient``: the CTE's alias of the patient column
    }
    # FHIR4-191 (ADR 0017): the missing-field feature names no new ELEMENT. What
    # it adds is a pinned set of FHIR TYPE codes and their JSON shapes, read by
    # (resource_type, element_path) from FHIRSchemaRegistry, and the columns of
    # the valueset_codes table (the table load_valuesets writes). The exact
    # table and the JSON keys are pinned in
    # test_evidence_categories.py::test_inv10_extension_the_new_modules_name_no_fhir_element_and_the_type_table_is_exact.
    for name in ("candidates", "field_values", "evidence", "replay"):
        src = (PKG_DIR / f"{name}.py").read_text()
        for forbidden in ("ConditionEncounterDiagnosis", "USCore.Procedure", "us-core-procedure",
                          "qicore-condition", "Office Visit", "Observation.status", "Patient.race",
                          '"birthDate"'):
            assert forbidden not in src, (name, forbidden)


# ---------------------------------------------------------------------------
# End-to-end smoke on the tracked QI-Core 2025 corpus
# ---------------------------------------------------------------------------
QICORE_CQL = REPO_ROOT / "tests" / "data" / "ecqm-content-qicore-2025" / "input" / "cql"


def _measure_contract(name: str) -> _t.Any:
    if not QICORE_CQL.is_dir():
        pytest.skip("QI-Core 2025 corpus not present")
    return extract_workload(
        (QICORE_CQL / f"{name}.cql").read_text(),
        lambda alias, version=None: (QICORE_CQL / f"{alias}.cql").read_text()
        if (QICORE_CQL / f"{alias}.cql").exists() else None,
        workload_id=f"http://example.org/measure/{name}", workload_version="0",
        kind="measure",
    )


@pytest.mark.parametrize("name", ["CMS125FHIRBreastCancerScreening", "CMS50FHIRCRLReceiptofSpecialistReport"])
def test_real_measure_extracts_conserves_and_is_deterministic(name: str):
    a = _measure_contract(name)
    b = _measure_contract(name)
    assert a.to_json() == b.to_json()
    assert a.requirements, "a real measure must yield requirements"
    assert a.coverage.retrieves_total > 0


def test_chain_over_a_cast_narrows_the_choice_and_keeps_the_tail():
    c = extract(
        'define "A": [Observation] O where (O.value as FHIR.Quantity).value > 5\n'
        'define "B": [Procedure] P where (P.performed as FHIR.dateTime) during "Measurement Period"'
    )
    obs = [r.element_path for r in by_kind(c, "element") if r.resource_type == "Observation"]
    assert sorted(obs) == ["valueQuantity", "valueQuantity.value"]
    proc = sorted(r.element_path for r in by_kind(c, "element") if r.resource_type == "Procedure")
    assert proc == ["performedDateTime"]
    kinds = {(p.element_path, p.predicate.kind) for p in by_kind(c, "predicate")}
    assert ("valueQuantity.value", "comparison") in kinds
    assert ("performedDateTime", "temporal") in kinds


# ---------------------------------------------------------------------------
# Defects found by comparing with the independent expected requirements (M2)
# ---------------------------------------------------------------------------
STATUS_LIB = """library Status version '1.0.0'
using QICore
context Patient
define fluent function isPerformed(Proc List<Procedure>):
  Proc P where P.status in {'completed', 'in-progress'}
"""


def test_profiled_retrieve_carries_its_profile_on_every_requirement_it_reaches():
    c = extract(
        'define "A": [ConditionEncounterDiagnosis: "Office Visit"] C\n'
        '        where C.status = \'confirmed\' and C.bodySite ~ "C96112"'
    )
    kinds = {(r.kind.value, r.element_path): r.profile for r in c.requirements if r.kind.value != "context"}
    assert all(p is not None and p.name == "ConditionEncounterDiagnosis" for p in kinds.values())
    assert {k[0] for k in kinds} == {"resource", "profile", "terminology", "element", "predicate"}


def test_retrieve_filter_on_a_named_property_is_element_predicate_and_terminology():
    c = extract('define "A": [Encounter: type in "Office Visit"] E')
    assert paths_of(c, "element", "Encounter") == ["type"]
    (p,) = by_kind(c, "predicate")
    assert (p.element_path, p.predicate.kind, p.predicate.operator) == ("type", "category", "in")
    (t,) = by_kind(c, "terminology")
    assert t.element_path == "type" and t.terminology.id == "Office Visit"


def test_implicit_retrieve_filter_names_the_translator_default_code_path():
    c = extract('define "A": [MedicationRequest: "Office Visit"] M\ndefine "B": [Encounter: "Office Visit"] E')
    assert paths_of(c, "element", "MedicationRequest") == ["medicationCodeableConcept"]
    assert paths_of(c, "element", "Encounter") == ["type"]
    assert sorted(t.element_path for t in by_kind(c, "terminology")) == ["medicationCodeableConcept", "type"]
    # the implicit form names no operator; the encounter type is a category predicate
    assert [(p.element_path, p.predicate.operator) for p in by_kind(c, "predicate")] == [("type", "in")]
    custom = extract_workload(HEADER + 'define "A": [Encounter: "Office Visit"] E', None,
                              workload_id="w", code_paths={None: "class"})
    assert [r.element_path for r in custom.requirements if r.kind.value == "element"] == ["class"]


def test_temporal_operator_text_keeps_the_qualifier():
    c = extract(
        'define "A": [Task] T where T.executionPeriod ends during day of "Measurement Period"\n'
        '        and T.executionPeriod ends after T.authoredOn\n'
        'define "B": [Encounter] E where E.period.toInterval() during day of "Measurement Period"\n'
        '        and E.period starts on or before end of "Measurement Period"'
    )
    ops = sorted(p.predicate.operator for p in by_kind(c, "predicate"))
    assert ops == ["during day of", "ends after", "ends during day of", "starts on or before"]


def test_comparison_on_an_alias_bound_to_an_element_list_is_a_predicate_on_that_element():
    c = extract('define "A": exists ([Encounter] E where exists (E.type T where T ~ "C96112"))')
    assert paths_of(c, "element", "Encounter") == ["type"]
    (p,) = by_kind(c, "predicate")
    assert (p.element_path, p.predicate.operator, p.predicate.value.text) == ("type", "~", '"C96112"')
    assert [t.terminology.code for t in by_kind(c, "terminology")] == ["96112"]


def test_with_clause_names_the_reference_path_the_join_reads():
    c = extract(
        'define "A": exists ([Task] C with [ServiceRequest] R such that R.id in "FirstId"(C))',
        {"Common": COMMON},
    )
    refs = {(r.element_path, r.status.value, d.via) for r in by_kind(c, "reference") for d in r.dependency}
    assert ("basedOn.reference", "partial", ("FirstId",)) in refs
    assert all(path == "basedOn.reference" for path, _s, via in refs if via == ())
    assert gaps(c, "unsupported_expression") == []


def test_let_aliases_bound_to_element_paths_keep_the_path():
    c = extract(
        'define "A": [MedicationRequest] R\n'
        '        let d: singleton from R.dosageInstruction, t: d.timing,\n'
        '            f: Coalesce(t.repeat.frequencyMax, t.repeat.frequency), b: t.repeat.bounds\n'
        '        where f > 3 and b is not null and (convert R.dispenseRequest.expectedSupplyDuration'
        " to days).value > 10"
    )
    paths = paths_of(c, "element", "MedicationRequest")
    assert "dosageInstruction.timing.repeat.frequency" in paths
    assert "dosageInstruction.timing.repeat.frequencyMax" in paths
    assert "dosageInstruction.timing.repeat.bounds" in paths
    assert "dispenseRequest.expectedSupplyDuration.value" in paths
    assert paths_of(c, "predicate", "MedicationRequest") == [
        "dispenseRequest.expectedSupplyDuration.value",
        "dosageInstruction.timing.repeat.frequency", "dosageInstruction.timing.repeat.frequencyMax",
    ]
    assert gaps(c, "unsupported_expression") == []


def test_is_types_a_choice_path_like_as_and_adds_no_predicate():
    c = extract('define "A": [Observation] O where O.effective is FHIR.dateTime')
    assert paths_of(c, "element", "Observation") == ["effectiveDateTime"]
    assert by_kind(c, "predicate") == []


def test_age_operators_read_the_patient_birth_date():
    c = extract('define "A": AgeInYearsAt(date from end of "Measurement Period") in Interval[42, 74]')
    assert paths_of(c, "element", "Patient") == ["birthDate"]
    (p,) = by_kind(c, "predicate")
    assert (p.element_path, p.predicate.kind, p.predicate.operator) == ("birthDate", "comparison", "in")
    assert gaps(c, "unsupported_expression") == []


def test_population_label_may_name_several_definitions():
    c = extract(
        'define "A": [Coverage] C\ndefine "B": [Task] T',
        kind="measure", populations={"sde": ["A", "B"], "numerator": "A"},
    )
    coverage = [r for r in by_kind(c, "resource") if r.resource_type == "Coverage"][0]
    assert sorted(d.population for d in coverage.dependency) == ["numerator", "sde"]
    task = [r for r in by_kind(c, "resource") if r.resource_type == "Task"][0]
    assert sorted(d.population for d in task.dependency) == ["sde"]


def test_a_method_on_a_source_keeps_the_sources_resource_binding():
    c = extract(
        'define "A": exists ( ([Procedure: "C96112"]).isPerformed() P where P.performed during day of "Measurement Period")',
        {"Status": STATUS_LIB},
    )
    assert "performedDateTime" in paths_of(c, "element", "Procedure")
    assert any(p.predicate.kind == "temporal" and p.predicate.operator == "during day of"
               for p in by_kind(c, "predicate"))


# -- walker coverage (plan §11 decision 6) ----------------------------------
#: child fields a handler consumes itself instead of through ``_visit``: the
#: comparison and boolean handlers read both operands, ``_chain`` walks a
#: property's source, ``_visit_Query`` visits the clauses' expressions (not
#: the clause wrappers), a retrieve's terminology goes through ``_terminology``,
#: and the right operand of ``precision of`` / ``as`` / ``is`` is a type
#: specifier or a precision literal (``SortClause.by`` is read by ``_visit_Query``;
#: the items' expressions are still required to be visited).
_CHILD_FIELDS_READ_BY_HANDLER = frozenset({
    ("BinaryExpression", "left"), ("BinaryExpression", "right"),
    ("MethodInvocation", "source"), ("Property", "source"),
    ("Query", "aggregate"), ("Query", "let_clauses"), ("Query", "relationships"),
    ("Query", "return_clause"), ("Query", "sort"), ("Query", "source"),
    ("Query", "where"), ("Query", "with_clauses"),
    ("Retrieve", "terminology"), ("SortClause", "by"), ("IntervalTypeSpecifier", "point_type"),
})

_COVERAGE_CQL = """
define "Q": (from [Encounter] E
  let d: days between E.period.start and E.period.end
  with [Task] T such that T.focus.reference = 'Encounter/' + E.id
  where E.status = 'finished' and E.period.start during "Measurement Period"
  return all { s: E.status, l: length(E.status) }
)
define "C": Case when E1.period.start is not null then 1 when true then 2 else 3 end
define "I": [Encounter][0]
define "S": ({ 1, 2, 3 }) X return X
define "E1": First([Encounter])
"""


@pytest.mark.parametrize("name", ["CMS125FHIRBreastCancerScreening", "CMS50FHIRCRLReceiptofSpecialistReport"])
def test_the_walker_reads_every_child_field_of_every_node_it_visits(name: str):
    """A handler that enumerates its node's children by hand can skip a field
    the parser adds later. Every child of every node the walker visits is
    either visited itself or sits in a field a handler is known to read."""
    import fhir4ds.workload.extract as extract_module

    visited: dict[int, tuple[str, object]] = {}
    original = extract_module._Extractor._visit

    def spy(self, node, path, env, ctx):  # type: ignore[no-untyped-def]
        visited.setdefault(id(node), (path, node))
        return original(self, node, path, env, ctx)

    extract_module._Extractor._visit = spy  # type: ignore[method-assign]
    try:
        _measure_contract(name)
        extract(_COVERAGE_CQL.strip(), declare=("Status",))
    finally:
        extract_module._Extractor._visit = original  # type: ignore[method-assign]
    assert len(visited) > 100
    # A child in a field a handler reads itself is not required to be visited,
    # but ITS children are checked in turn: skipping a wrapper must not skip
    # what the wrapper holds (a ``SortClause`` is read by ``_visit_Query``, its
    # sort expressions must still be visited).
    skipped: set[tuple[str, str]] = set()
    pending = list(visited.values())
    checked: set[int] = set()
    while pending:
        path, node = pending.pop()
        if id(node) in checked:
            continue
        checked.add(id(node))
        for child, child_path in extract_module.iter_children(node, path):  # type: ignore[arg-type]
            field = child_path[len(path):].lstrip(".").split("[")[0]
            if id(child) in visited:
                continue
            if (type(node).__name__, field) in _CHILD_FIELDS_READ_BY_HANDLER:
                pending.append((child_path, child))
            else:
                skipped.add((type(node).__name__, field))
    assert not skipped, f"child fields no handler visits: {sorted(skipped)}"


def test_union_and_convert_over_definition_references_keep_the_dependency():
    """A combining operator over two definition references is not "no data
    dependency": the conservation accounting maps it to what its operands
    read, and the population behind it reaches their requirements."""
    import fhir4ds.workload.extract as extract_module

    captured = []
    original = extract_module._Extractor.run

    def run(self):  # type: ignore[no-untyped-def]
        contract = original(self)
        captured.append((self, contract))
        return contract

    extract_module._Extractor.run = run  # type: ignore[method-assign]
    try:
        contract = extract(
            'define "A": [Task] T return T.id\n'
            'define "B": [Task] T return T.status\n'
            'define "U": "A" union "B"\n'
            'define "C": convert "A" to List<String>\n',
            kind="measure", populations={"u": "U", "c": "C"},
        )
    finally:
        extract_module._Extractor.run = original  # type: ignore[method-assign]
        extractor = captured[0][0]
    accounted = extractor._accounted  # type: ignore[attr-defined]
    assert "Main|U|expression" in accounted and "Main|C|expression" in accounted
    assert extract_module.NO_DATA_DEPENDENCY not in accounted["Main|U|expression"]
    assert extract_module.NO_DATA_DEPENDENCY not in accounted["Main|C|expression"]
    populations = {r.element_path: {d.population for d in r.dependency} for r in contract.requirements}
    assert populations["id"] == {"u", "c"} and populations["status"] == {"u"}


# ---------------------------------------------------------------------------
# CR-019: a predicate the assessment cannot evaluate is a ``partial`` requirement
# ---------------------------------------------------------------------------

#: CQL whose population predicate has the value form named by the key. The
#: second element is whether the assessment can evaluate that value form.
PREDICATE_VALUE_FORMS: dict[str, tuple[str, bool]] = {
    "string": ("E.status = 'finished'", True),
    "string_equivalent": ("E.status ~ 'finished'", True),
    "string_not_equal": ("E.status != 'finished'", True),
    "list_of_strings": ("E.status in {'a', 'b'}", True),
    "integer": ("P.multipleBirthInteger >= 1", True),
    "boolean": ("P.active = true", True),
    "valueset": ("E.type in \"Office Visit\"", True),
    "code": ("E.type in \"C96112\"", True),
    "definition": ("E.status = A", False),
    "call": ("E.status = F('x')", False),
    "quantity": ("O.valueQuantity.value > 5 'mg'", False),
    "list_of_codes": ("E.type in {\"C96112\"}", False),
    "code_system": ("E.type in \"CPT\"", False),
    "null": ("E.status = null", False),
    "empty_list": ("E.status in {}", False),
    "string_ordered": ("E.status > 'x'", False),
    "temporal": ("E.period.start during \"Measurement Period\"", False),
    # PR119-R04: the operator/type pairs of EVALUABLE_PREDICATE_OPERATORS
    "valueset_equivalent_in": ("E.type ~in \"Office Visit\"", True),
    "valueset_equal": ("E.type = \"Office Visit\"", False),
    "valueset_not_equivalent": ("E.type !~ \"Office Visit\"", False),
    "code_equivalent": ("E.type ~ \"C96112\"", True),
    "code_not_equivalent": ("E.type !~ \"C96112\"", True),
    "code_equal": ("E.type = \"C96112\"", True),
    "code_not_equal": ("E.type != \"C96112\"", True),
    "code_ordered": ("E.type > \"C96112\"", False),
}


def _predicate_form_contract(name: str) -> _t.Any:
    body, _evaluable = PREDICATE_VALUE_FORMS[name]
    resource = "Patient" if body.startswith("P.") else "Observation" if body.startswith("O.") else "Encounter"
    prefix = (
        "define A: 'x'\ndefine function F(s String): s\n"
        if name in ("definition", "call") else ""
    )
    return extract(prefix + f"define \"P\": [{resource}] {body[0]} where {body}\n",
                  kind="measure", populations={"p": "P"})


def _predicate_form_predicates(name: str) -> list[_t.Any]:
    contract = _predicate_form_contract(name)
    predicates = by_kind(contract, "predicate")
    assert predicates, f"{name}: the snippet must produce a predicate requirement"
    return predicates


@pytest.mark.parametrize("name", sorted(PREDICATE_VALUE_FORMS))
def test_a_predicate_value_the_assessment_cannot_evaluate_is_a_partial_requirement(name: str):
    """CR-019: ``supported`` claims the assessment can answer the predicate."""
    _, evaluable = PREDICATE_VALUE_FORMS[name]
    statuses = {r.status for r in _predicate_form_predicates(name)}
    assert statuses == {RequirementStatus.PARTIAL if not evaluable else RequirementStatus.SUPPORTED}, (
        f"{name}: value form is {'evaluable' if evaluable else 'not evaluable'} but got {statuses}")


@pytest.mark.parametrize("name", sorted(n for n, (_b, ok) in PREDICATE_VALUE_FORMS.items() if not ok))
def test_a_definition_with_an_unevaluable_predicate_is_never_fully_supported(name: str):
    contract = _predicate_form_contract(name)
    assert contract.coverage.partial >= 1
    assert contract.coverage.fully_supported + contract.coverage.partial + contract.coverage.unsupported \
        == contract.coverage.definitions_total
    supported = [
        r for r in contract.requirements
        if r.predicate is not None and r.status is RequirementStatus.SUPPORTED
    ]
    assert all(predicate_is_evaluable(r.predicate) for r in supported)


def test_predicate_is_evaluable_is_the_named_rule_for_every_value_form():
    """The rule answers on the predicate alone: kind, operator and typed items."""
    assert predicate_is_evaluable(PredicateInfo("comparison", "in", PredicateValue(
        "list", "{'a'}", (Scalar("string", "a"),))))
    assert not predicate_is_evaluable(PredicateInfo("comparison", "=", PredicateValue(
        "string", "'a'", (Scalar("integer", 1),)))), "item kind must be the value type"
    assert not predicate_is_evaluable(PredicateInfo("comparison", "in", PredicateValue(
        "list", "{A}", (Scalar("symbol", "A"),)))), "a list of codes is not evaluated"
    assert not predicate_is_evaluable(PredicateInfo("temporal", "=", PredicateValue(
        "string", "'a'", (Scalar("string", "a"),)))), "temporal kinds are not evaluated"
