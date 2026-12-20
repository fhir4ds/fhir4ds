"""PR119-R02: a terminology reference resolves in the library that owns the expression.

A value set, code or code system name is resolved in the lexical declaring library
(the walk's current library), or in the one an explicit ``Alias."name"`` names.
It is never looked up by name in another library: two same-named declarations are
two terminologies, and the contract's identity says which library declared which.
"""

from __future__ import annotations

import typing as _t

import pytest

from fhir4ds.workload import RequirementStatus, extract_workload, render_listing
from fhir4ds.workload.contract import SCHEMA_VERSION, contract_from_dict

MAIN = """library Main version '1.0.0'
using FHIR version '4.0.1'
include Other version '1.0.0' called O
include Third version '1.0.0'
valueset "V": 'http://main'
codesystem "SNOMED": 'http://snomed.info/sct'
code "C": 'main-c' from "SNOMED"
context Patient
"""
OTHER = """library Other version '1.0.0'
using FHIR version '4.0.1'
include Third version '1.0.0'
valueset "V": 'http://other'
codesystem "SNOMED": 'http://other/system'
code "C": 'other-c' from "SNOMED"
context Patient
"""
THIRD = """library Third version '1.0.0'
using FHIR version '4.0.1'
valueset "V": 'http://third'
context Patient
"""


def extract(body: str, other_body: str = "", *, other: str | None = OTHER, third: str | None = THIRD,
            main: str = MAIN) -> _t.Any:
    sources = {"Other": other.replace("context Patient\n", "context Patient\n" + other_body)
               if other is not None else None, "Third": third}

    def loader(alias: str, version: str | None = None) -> str | None:
        return sources.get(alias)

    return extract_workload(main + body, loader, workload_id="w", workload_version="1",
                            kind="library", populations={"ip": "Initial Population"})


def terms(contract: _t.Any) -> dict[tuple[str | None, str], _t.Any]:
    return {(r.terminology.library, r.terminology.id): r for r in contract.requirements
            if r.terminology is not None}


def test_an_included_librarys_value_set_resolves_to_its_own_declaration():
    c = extract('define "Initial Population": exists O."Visit"',
                'define "Visit": [Encounter: type in "V"]\n')
    (r,) = [r for r in c.requirements if r.terminology is not None]
    assert (r.terminology.id, r.terminology.url, r.terminology.library, r.source.library) == (
        "V", "http://other", "Other", "Other")
    assert r.status is RequirementStatus.SUPPORTED
    assert c.coverage.fully_supported == c.coverage.definitions_total == 2  # Main's and Other's


def test_same_named_declarations_in_separate_libraries_are_two_requirements():
    c = extract(
        'define "A": [Encounter: type in "V"]\n'
        'define "B": O."Visit"\n'
        'define "C": [Encounter: type in Third."V"]\n',
        'define "Visit": [Encounter: type in "V"]\n',
    )
    by_library = {lib: r.terminology.url for (lib, _name), r in terms(c).items()}
    assert by_library == {"Main": "http://main", "Other": "http://other", "Third": "http://third"}
    ids = [r.id for r in c.requirements if r.terminology is not None]
    assert len(set(ids)) == 3, "identity includes the declaring library"
    assert {d.library for d in terms(c)[("Other", "V")].dependency} == {"Other"}


def test_an_explicit_qualified_reference_resolves_in_the_named_library_only():
    c = extract('define "A": [Encounter: type in Third."V"]\n')
    (r,) = [r for r in c.requirements if r.terminology is not None]
    assert (r.terminology.id, r.terminology.url, r.terminology.library) == ("V", "http://third", "Third")
    (p,) = [r for r in c.requirements if r.predicate is not None]
    assert p.predicate.value.type == "valueset" and p.predicate.value.library == "Third"
    assert p.status is RequirementStatus.SUPPORTED


def test_same_named_codes_and_code_systems_keep_their_own_library():
    c = extract(
        'define "A": [Encounter: class = "C"]\n define "D": O."B"\n',
        'define "B": [Encounter: class = "C"]\n',
    )
    codes = {lib: (r.terminology.code, r.terminology.system) for (lib, name), r in terms(c).items()
             if name == "C"}
    assert codes == {"Main": ("main-c", "http://snomed.info/sct"), "Other": ("other-c", "http://other/system")}
    assert all(r.terminology.library == lib for (lib, _name), r in terms(c).items())
    predicates = {(p.predicate.value.library, p.predicate.value.items[0].value): p.id
                  for p in c.requirements if p.predicate is not None}
    assert set(predicates) == {("Main", "C"), ("Other", "C")} and len(set(predicates.values())) == 2


def test_an_undeclared_name_never_falls_back_to_another_library():
    c = extract('define "A": [Encounter: type in "V"]\n define "R": O."B"\n define "Q": O."S"\n',
                'define "B": [Encounter: class = "C"]\n define "S": [Encounter: type in "V"]\n',
                other=OTHER.replace('valueset "V"', 'valueset "W"').replace('code "C"', 'code "K"'))
    info = terms(c)[("Other", "V")].terminology
    assert (info.url, info.library) == (None, "Other")
    code = terms(c)[("Other", "C")].terminology
    assert (code.code, code.system, code.library) == (None, None, "Other")
    predicates = [r for r in c.requirements if r.predicate is not None and r.source.library == "Other"]
    assert predicates and all(r.status is RequirementStatus.PARTIAL for r in predicates)
    assert all(not r.terminology.url for r in c.requirements
               if r.terminology is not None and r.source.library == "Other")


def test_a_nested_include_is_resolved_through_the_alias_its_own_library_declares():
    c = extract('define "A": O."Visit"\n', 'define "Visit": [Encounter: type in Third."V"]\n')
    (r,) = [r for r in c.requirements if r.terminology is not None]
    assert (r.terminology.url, r.terminology.library, r.source.library) == ("http://third", "Third", "Other")
    assert [lib.name for lib in c.libraries] == ["Main", "Other", "Third"]


def test_a_function_body_resolves_terminology_in_its_own_library():
    c = extract('define "A": O."Has Visit"([Encounter]) E\n',
                'define function "Has Visit"(e List<Encounter>): exists (e E where E.type in "V")\n')
    (r,) = [r for r in c.requirements if r.terminology is not None]
    assert (r.terminology.url, r.terminology.library) == ("http://other", "Other")
    (p,) = [r for r in c.requirements if r.predicate is not None]
    assert p.predicate.value.library == "Other" and p.status is RequirementStatus.SUPPORTED


def test_a_qualified_name_in_an_unloaded_include_is_an_include_gap_not_another_librarys_name():
    c = extract('define "A": [Encounter: type in Third."V"]\n', third=None)
    assert not [r for r in c.requirements if r.terminology is not None]
    assert {g.reason.value for g in c.gaps} == {"include_missing"}
    assert {g.definition for g in c.gaps} == {"A"}


def test_an_include_whose_text_declares_another_version_is_walked_and_says_so():
    """The engine evaluates the loaded text and warns (``include_handler``); the
    contract walks it too and records what the include declared."""
    c = extract('define "A": O."Visit"\n', 'define "Visit": [Encounter: type in "V"]\n',
                other=OTHER.replace("version '1.0.0'", "version '2.0.0'"))
    (r,) = [r for r in c.requirements if r.terminology is not None]
    assert (r.terminology.url, r.terminology.library) == ("http://other", "Other")
    other = next(lib for lib in c.libraries if lib.name == "Other")
    assert (other.version, other.declared_version) == ("2.0.0", "1.0.0")
    assert next(lib for lib in c.libraries if lib.name == "Third").declared_version is None
    assert "include declared version 1.0.0" in render_listing(c)


def test_a_loader_that_answers_with_another_library_is_an_error():
    with pytest.raises(ValueError, match="resolved to a library named 'Other'"):
        extract('define "A": O."Visit"\n', 'define "Visit": [Encounter] E\n', third=OTHER)


def test_the_library_is_serialised_and_is_part_of_the_schema(contract_round_trip=extract('define "A": O."Visit"', 'define "Visit": [Encounter: type in "V"]\n')):
    data = contract_round_trip.to_dict()
    assert data["schema_version"] == SCHEMA_VERSION == "3"
    (term,) = [r["terminology"] for r in data["requirements"] if r["terminology"]]
    assert term["library"] == "Other"
    back = contract_from_dict(data)
    assert back == contract_round_trip


def test_a_schema_2_file_is_refused_with_its_version_named():
    data = extract('define "A": [Encounter: type in "V"]\n').to_dict()
    data["schema_version"] = "2"
    with pytest.raises(ValueError, match="schema_version '2'"):
        contract_from_dict(data)
