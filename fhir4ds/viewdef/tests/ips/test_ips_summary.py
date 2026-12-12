"""IPS ``$summary``: compose a document from loose resources, and judge it.

Three referees, none of which is the composer's own idea of correctness:

* the official IPS example documents. Stripped to loose resources and composed again, the
  original Composition says which section each resource belongs in;
* ``ips.ips_conformance``, read back through the IPS views: a composed document must have no
  structural finding and no unresolved reference;
* determinism and cross-runtime agreement: the same input gives the same document, on
  desktop and on the simulated browser surface.
"""

from __future__ import annotations

import json

import pytest

import fhir4ds
from fhir4ds.cql import FHIRDataLoader
from fhir4ds.viewdef import ips_summary
from fhir4ds.viewdef.ips_runner import IPS_DIR, create_ips_views
from fhir4ds.viewdef.ips_summary import IPSSummaryError, compose, ips_valueset_cache

TIMESTAMP = "2026-12-11T00:00:00Z"
OFFICIAL = {
    json.loads(line)["id"]: json.loads(line)
    for line in (IPS_DIR / "demo" / "resources.ndjson").read_text().splitlines()
    if line.strip()
}


def _resources(document: dict) -> list[dict]:
    return [entry["resource"] for entry in document["entry"]]


def _compose(resources: list[dict], connection=None, **kwargs) -> list:
    connection = connection or fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
    FHIRDataLoader(connection).load_resources(resources)
    return compose(connection, timestamp=TIMESTAMP, **kwargs)


def _key(resource: dict) -> str:
    return f"{resource['resourceType']}/{resource['id']}"


def _sections(summary) -> dict[str, set[str]]:
    keys = {e["fullUrl"]: _key(e["resource"]) for e in summary.bundle["entry"]}
    return {
        section["code"]["coding"][0]["code"]: {
            # an empty section carries "entry": null, not an empty list
            keys[entry["reference"]] for entry in section.get("entry") or []
        }
        for section in summary.composition["section"]
    }


def _official_sections(document: dict) -> dict[str, set[str]]:
    keys = {e.get("fullUrl", ""): _key(e["resource"]) for e in document["entry"]}
    return {
        section["code"]["coding"][0]["code"]: {
            keys.get(entry["reference"], entry["reference"])
            for entry in section.get("entry", [])
        }
        for section in document["entry"][0]["resource"].get("section", [])
    }


# ----------------------------------------------------------------- the official documents


@pytest.mark.parametrize("name, expected_same, expected_official", [
    ("bundle-minimal", 3, 3),
    ("IPS-examples-Bundle-01", 9, 9),
    ("bundle-ips-all-sections", 31, 34),
])
def test_composed_sections_agree_with_the_official_document(name, expected_same, expected_official):
    """Every entry the official summary lists, in the section it lists it in.

    The count is the number of (resource, section) pairs the two agree on. It is a floor,
    pinned per document: a rule change that moves an entry out of its official section fails
    here, and so does one that drops it. What the composer adds beyond the official list is
    not held against it (the official summaries list a subset of the results they carry).
    """
    official = _official_sections(OFFICIAL[name])
    mine = _sections(_compose(_resources(OFFICIAL[name]))[0])
    same = sum(len(official[code] & mine.get(code, set())) for code in official)
    assert same == expected_same
    assert sum(len(v) for v in official.values()) == expected_official


def test_the_three_differences_from_the_official_document_are_the_known_ones():
    """The remaining disagreements are terminology, and they are named.

    * a prenatal screening Observation (LOINC 82810-3) that the official summary files under
      Pregnancy: deciding that needs a pregnancy value set the IG does not publish;
    * a Condition the official summary files under Functional Status rather than Problems:
      the same, for functional status;
    * the same DNR Consent is also listed under Patient Story, which is narrative-only here.
    """
    official = _official_sections(OFFICIAL["bundle-ips-all-sections"])
    mine = _sections(_compose(_resources(OFFICIAL["bundle-ips-all-sections"]))[0])
    disagreements = {
        code: (sorted(official.get(code, set()) - mine.get(code, set())),
               sorted(mine.get(code, set()) - official.get(code, set())))
        for code in set(official) | set(mine)
        if official.get(code, set()) != mine.get(code, set())
    }
    assert {code: (missing, extra) for code, (missing, extra) in disagreements.items() if missing} == {
        "10162-6": (["Observation/f241ac65-5eab-49a0-8b92-7fb263274110"], []),
        "47420-5": (["Condition/4f3d8f79-2f96-48c5-b346-d47f0c66c981"], []),
        "81338-6": (["Consent/080d85fa-c807-42d1-a3af-b3ee70858a54"], []),
    }


# ------------------------------------------------------------------- the document's structure


@pytest.mark.parametrize("name", sorted(OFFICIAL))
def test_every_composed_document_has_no_structural_finding(name):
    """Read back through the IPS views: no finding, and no reference that fails to resolve."""
    summaries = _compose(_resources(OFFICIAL[name]))
    check = fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
    check.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
    for summary in summaries:
        check.execute("INSERT INTO resources VALUES (?, 'Bundle', ?)",
                      [summary.bundle["id"], json.dumps(summary.bundle)])
    create_ips_views(check)
    assert check.execute("SELECT finding, detail FROM ips.ips_conformance").fetchall() == []
    assert check.execute(
        "SELECT count(*) FROM ips.ips_section_content WHERE resource_key IS NULL"
    ).fetchone()[0] == 0


def test_a_composed_document_is_a_flat_ordered_ips_document():
    summary = _compose(_resources(OFFICIAL["bundle-ips-all-sections"]))[0]
    composition = summary.composition
    assert summary.bundle["type"] == "document"
    assert summary.bundle["entry"][0]["resource"] is composition
    assert composition["type"]["coding"][0]["code"] == "60591-5"
    # Composition.identifier is SHALL:populate-if-known for a Creator, and the composer
    # knows it: the document's own identity
    bundle = summary.bundle
    assert composition["identifier"]["system"] == "urn:ietf:rfc:3986"
    assert composition["identifier"]["value"] == bundle["identifier"]["value"]
    codes = [s["code"]["coding"][0]["code"] for s in composition["section"]]
    # in the IG's order, never repeated, never nested
    order = list(ips_summary.SECTION_DEFINES)
    assert codes == [c for c in order if c in codes]
    assert len(codes) == len(set(codes))
    assert not any("section" in s for s in composition["section"])
    for required in ("11450-4", "48765-2", "10160-0"):
        assert required in codes, "the three 1..1 sections are always present"
    assert all(s["text"]["status"] == "generated" for s in composition["section"])


def test_an_empty_required_section_says_why_and_an_empty_optional_one_is_omitted():
    """ips-comp-1, and the IG's licence to omit an optional section with nothing to say."""
    patient = {"resourceType": "Patient", "id": "only-patient", "gender": "female", "birthDate": "1990-01-01"}
    summary = _compose([patient])[0]
    sections = _sections(summary)
    assert set(sections) == {"11450-4", "48765-2", "10160-0"}
    for required in sections.values():
        assert required == set()
    for section in summary.composition["section"]:
        assert section["emptyReason"]["coding"][0]["code"] == "unavailable"
        assert "No information available" in section["text"]["div"]


def test_the_narrative_lists_the_entries():
    summary = _compose(_resources(OFFICIAL["bundle-ips-all-sections"]))[0]
    immunizations = summary.section("11369-6")
    assert immunizations["text"]["div"].count("<li>") == len(immunizations["entry"])


def test_every_reference_resolves_inside_the_bundle_including_supporting_resources():
    """An entry may cite its performer, device or organization: those are carried too."""
    summary = _compose(_resources(OFFICIAL["bundle-ips-all-sections"]))[0]
    full_urls = {e["fullUrl"] for e in summary.bundle["entry"]}
    assert len(full_urls) == len(summary.bundle["entry"]), "fullUrls are unique"
    types = {e["resource"]["resourceType"] for e in summary.bundle["entry"]}
    assert {"Composition", "Patient", "Device", "Organization", "Condition"} <= types
    assert "DeviceUseStatement" in types
    # every urn:uuid any carried resource cites is inside the Bundle, so the device a
    # DeviceUseStatement points at, or a practitioner a result cites, travels with it
    references = [ref for entry in summary.bundle["entry"]
                  for ref in _all_references(entry["resource"])]
    cited = [ref for ref in references if ref.startswith("urn:uuid:")]
    assert cited and all(ref in full_urls for ref in cited)


def _all_references(node) -> list[str]:
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "reference" and isinstance(value, str):
                found.append(value)
            else:
                found += _all_references(value)
    elif isinstance(node, list):
        for item in node:
            found += _all_references(item)
    return found


# ------------------------------------------------------------------------------------ behaviour


def test_composing_twice_gives_the_same_document():
    resources = _resources(OFFICIAL["bundle-ips-all-sections"])
    first = _compose(resources)[0].bundle
    second = _compose(resources)[0].bundle
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_a_patient_with_nothing_to_summarise_is_an_error_rather_than_an_empty_document():
    connection = fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
    FHIRDataLoader(connection).load_resources([{"resourceType": "Patient", "id": "p"}])
    with pytest.raises(IPSSummaryError, match="nothing to summarise"):
        compose(connection, patient_id="nobody", timestamp=TIMESTAMP)


def test_a_period_bounds_the_event_dated_sections_and_nothing_else():
    """A period is this project's extension (the IG's operation has none). It may bound an
    event; it may not hide something that is still true."""
    resources = _resources(OFFICIAL["bundle-ips-all-sections"])
    everything = _sections(_compose(resources)[0])
    narrow = _sections(_compose(resources, period_start="2024-01-01", period_end="2024-12-31")[0])
    assert narrow["11369-6"] < everything["11369-6"], "old immunizations fall out of the window"
    assert narrow["11450-4"] == everything["11450-4"], "current problems are not an event"
    assert narrow["48765-2"] == everything["48765-2"], "nor are allergies"
    assert narrow["10160-0"] == everything["10160-0"], "nor medications"


def test_an_undated_resource_is_never_removed_by_a_period():
    """A missing date is not evidence that something is out of range."""
    observation = {"resourceType": "Observation", "id": "undated", "status": "final",
                   "subject": {"reference": "Patient/p2"},
                   "code": {"coding": [{"system": "http://loinc.org", "code": "29463-7"}]},
                   "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                             "code": "vital-signs"}]}]}
    patient = {"resourceType": "Patient", "id": "p2"}
    sections = _sections(_compose([patient, observation], period_start="2026-01-01",
                                  period_end="2026-02-01")[0])
    assert sections["8716-3"] == {"Observation/undated"}


def test_the_shipped_valuesets_are_loaded_by_the_public_loader():
    connection = fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
    loaded = ips_summary.load_ips_valuesets(connection)
    assert loaded > 0
    assert ips_summary.ips_valueset_cache()[
        "http://hl7.org/fhir/uv/ips/ValueSet/pregnancy-status-uv-ips"] == {
        ("http://snomed.info/sct", "77386006"), ("http://snomed.info/sct", "60001007"),
        ("http://snomed.info/sct", "152231000119106"), ("http://snomed.info/sct", "146799005"),
    }


def test_a_parameter_named_in_a_comment_is_refused():
    """DuckDB counts a `$name` in a comment as a parameter and ignores a `?` in one."""
    from fhir4ds.viewdef import ips_summary as module

    with pytest.raises(IPSSummaryError, match="comment"):
        module._bind("-- uses $period_start\nSELECT 1 WHERE 1 = $period_start", period_start="x")


# -------------------------------------------------------------------------------- cross-runtime


def test_the_composer_gives_the_same_document_on_the_simulated_browser_surface():
    """No Python UDFs: the C++ bundles and the reference macros, as duckdb-wasm runs."""
    pytest.importorskip("fhir4ds.operations.tests.wasm_parity.surfaces")
    from fhir4ds.operations.tests.wasm_parity import reference_bundle, surfaces

    resources = _resources(OFFICIAL["bundle-ips-all-sections"])

    def run(connection):
        connection.execute(
            "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
        )
        for resource in resources:
            connection.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?)",
                [resource["id"], resource["resourceType"], json.dumps(resource),
                 "d174bd1a-b368-41e6-83a2-af77f2b3c60f"],
            )
        ips_summary.load_ips_valuesets(connection)
        return compose(connection, timestamp=TIMESTAMP)[0].bundle

    desktop = json.dumps(run(fhir4ds.create_connection()), sort_keys=True)
    browser = run(surfaces.browser_sim_connection(reference_bundle.load_reference_bundle()))
    assert json.dumps(browser, sort_keys=True) == desktop
