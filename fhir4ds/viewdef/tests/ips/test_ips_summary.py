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
import xml.etree.ElementTree as ET

import pytest

import fhir4ds
from fhir4ds.viewdef import ips_summary
from fhir4ds.viewdef.ips_runner import IPS_DIR, create_ips_views
from fhir4ds.viewdef.ips_summary import IPSSummaryError, compose, ips_valueset_cache

# `viewdef` may not import `fhir4ds.cql` by its absolute name (the one-way import
# contract), so the loader is reached through the module's own single lazy site.
FHIRDataLoader = ips_summary.fhir_data_loader()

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
            # an empty required section omits "entry" rather than carrying null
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
    ("bundle-ips-all-sections", 32, 34),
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


def test_the_two_differences_from_the_official_document_are_the_known_ones():
    """The remaining disagreements are terminology, and they are named.

    * a Condition the official summary files under Functional Status rather than Problems:
      the section permits any Condition-uv-ips and states no rule for which one, and the
      official example's carries no category to decide it by;
    * the same DNR Consent is also listed under Patient Story, which is narrative-only here.

    The pregnancy Observation (LOINC 82810-3) used to be the third. It is not a gap:
    82810-3 is the code Observation-pregnancy-status-uv-ips constrains by pattern, and those
    observations carry no category, which is why a category rule never found it. See
    test_pregnancy_is_decided_by_the_profiles_code_families.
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
        "47420-5": (["Condition/4f3d8f79-2f96-48c5-b346-d47f0c66c981"], []),
        "81338-6": (["Consent/080d85fa-c807-42d1-a3af-b3ee70858a54"], []),
    }
    # and the pregnancy entry is now placed where the official summary places it
    assert "Observation/f241ac65-5eab-49a0-8b92-7fb263274110" in mine["10162-6"]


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


def _null_paths(node, path: str = "$") -> list[str]:
    found: list[str] = []
    if node is None:
        found.append(path)
    elif isinstance(node, dict):
        for key, value in node.items():
            found.extend(_null_paths(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            found.extend(_null_paths(item, f"{path}[{idx}]"))
    return found


@pytest.mark.parametrize("name, required_supporting", [
    ("bundle-ips-all-sections", {
        "Device/eumfh-70-275-2",
        "DocumentReference/advance-directive-123",
        "Organization/7a17027f-acc0-4d77-bf84-c0dad8f7c881",
        "Organization/8f8635dc-694e-408f-8ffe-1610d50f9823",
        "Practitioner/816cf057-b736-4e08-baed-cc21e081b784",
        "PractitionerRole/75ed6f24-9a7e-4568-9c05-91b6d4786743",
        "PractitionerRole/94d12c8d-a3df-47a7-a0bb-0f29d64bafe2",
    }),
    ("IPS-examples-Bundle-01", {
        "Medication/8adc0999-9468-4ac9-9557-680fa133d626",
        "Medication/976d0804-cae0-45ae-afe3-a19f3ceba6bc",
        "Organization/45a5c5b1-4ec1-4d60-b4b2-ff5a84a41fd7",
    }),
    ("bundle-minimal", {"Medication/95db7c92-566a-4ded-896b-2220ab244a9e"}),
    ("bundle-no-info-required-sections", {"Organization/70a756e3-20b3-4637-8601-a222983e295a"}),
])
def test_every_reference_resolves_inside_the_bundle_including_supporting_resources(
    name, required_supporting
):
    """Every urn:uuid and relative reference resolves to an entry; supporting resources travel."""
    summary = _compose(_resources(OFFICIAL[name]))[0]
    entries = summary.bundle["entry"]
    full_urls = [e["fullUrl"] for e in entries]
    assert len(full_urls) == len(set(full_urls)), "fullUrls are unique"
    patient_entries = [e for e in entries if e["resource"]["resourceType"] == "Patient"]
    assert len(patient_entries) == 1, "exactly one Patient entry per document"
    assert _null_paths(summary.bundle) == [], "FHIR JSON forbids null-valued properties"

    full_url_set = set(full_urls)
    keys = {_key(e["resource"]) for e in entries}
    assert required_supporting <= keys, f"missing supporting resources: {required_supporting - keys}"

    references = [
        ref for entry in entries
        for ref in _all_references(entry["resource"])
        if not ref.startswith("#")
    ]
    assert references
    unresolved = [ref for ref in references if ref not in full_url_set and ref not in keys]
    assert unresolved == [], f"{name}: unresolved references: {unresolved}"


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
    with pytest.raises(IPSSummaryError, match="comment"):
        module._bind("SELECT 1, $a -- uses $b\n", a="1", b="2")
    with pytest.raises(IPSSummaryError, match="comment"):
        module._bind("SELECT $a /* uses $b */", a="1", b="2")


def test_bind_leaves_string_literals_and_quoted_identifiers_untouched():
    from fhir4ds.viewdef import ips_summary as module

    sql, vals = module._bind(
        """SELECT '$a', 'it''s $b', "col$c", $real_param -- plain comment\n""",
        real_param="ok",
    )
    assert sql == """SELECT '$a', 'it''s $b', "col$c", ? -- plain comment\n"""
    assert vals == ["ok"]
    with pytest.raises(IPSSummaryError, match="does not use"):
        module._bind("SELECT '$a', $b", a="1", b="2")


# ------------------------------------------------------------ review regressions & edge cases


@pytest.fixture(scope="module")
def shared_connection():
    con = fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
    yield con
    con.close()


def _compose_on(con, resources: list[dict], **kwargs):
    con.execute("DROP TABLE IF EXISTS resources")
    FHIRDataLoader(con).load_resources(resources)
    return compose(con, timestamp=TIMESTAMP, **kwargs)


def test_empty_and_populated_sections_omit_null_fhir_properties(shared_connection):
    patient = {"resourceType": "Patient", "id": "null-prop-p"}
    problem = {
        "resourceType": "Condition", "id": "null-prop-c",
        "subject": {"reference": "Patient/null-prop-p"},
        "clinicalStatus": {"coding": [{"code": "active"}]},
        "code": {"text": "Asthma"},
    }
    summary = _compose_on(shared_connection, [patient, problem])[0]
    assert _null_paths(summary.bundle) == []
    problems = summary.section("11450-4")
    allergies = summary.section("48765-2")
    assert "entry" in problems and "emptyReason" not in problems
    assert "emptyReason" in allergies and "entry" not in allergies


def test_multi_coding_and_multi_category_grouping_rules(shared_connection):
    """Non-first codings/categories match; entered-in-error DiagnosticReports are excluded."""
    p = {"resourceType": "Patient", "id": "mc-p"}
    resources = [
        p,
        # Condition with 'active' at coding index 1 -> Problems
        {"resourceType": "Condition", "id": "c-active", "subject": {"reference": "Patient/mc-p"},
         "clinicalStatus": {"coding": [{"code": "local"}, {"code": "active"}]},
         "code": {"text": "Active condition"}},
        # Condition with 'resolved' at coding index 1 -> Past Problems
        {"resourceType": "Condition", "id": "c-resolved", "subject": {"reference": "Patient/mc-p"},
         "clinicalStatus": {"coding": [{"code": "local"}, {"code": "resolved"}]},
         "code": {"text": "Past condition"}},
        # Allergy with 'refuted' at coding index 1 -> EXCLUDED from Allergies
        {"resourceType": "AllergyIntolerance", "id": "a-refuted", "patient": {"reference": "Patient/mc-p"},
         "verificationStatus": {"coding": [{"code": "local"}, {"code": "refuted"}]}},
        # Allergy with no verificationStatus -> INCLUDED
        {"resourceType": "AllergyIntolerance", "id": "a-kept", "patient": {"reference": "Patient/mc-p"}},
        # Vital sign at category index 1 -> Vital Signs
        {"resourceType": "Observation", "id": "o-vital", "status": "final",
         "subject": {"reference": "Patient/mc-p"},
         "category": [{"coding": [{"code": "exam"}]}, {"coding": [{"code": "vital-signs"}]}]},
        # Imaging at coding index 1 -> Results
        {"resourceType": "Observation", "id": "o-img", "status": "final",
         "subject": {"reference": "Patient/mc-p"},
         "category": [{"coding": [{"code": "other"}, {"code": "imaging"}]}]},
        # Social history at category index 1 -> Social History
        {"resourceType": "Observation", "id": "o-soc", "status": "final",
         "subject": {"reference": "Patient/mc-p"},
         "category": [{"coding": [{"code": "other"}]}, {"coding": [{"code": "social-history"}]}]},
        # Pregnancy EDD (11779-6) at coding index 1 -> Pregnancy
        {"resourceType": "Observation", "id": "o-preg", "status": "final",
         "subject": {"reference": "Patient/mc-p"},
         "code": {"coding": [{"code": "other"}, {"code": "11779-6"}]}},
        # Consent with 'dnr' at category index 1 -> Advance Directives
        {"resourceType": "Consent", "id": "con-dnr", "status": "active",
         "patient": {"reference": "Patient/mc-p"},
         "scope": {"coding": [{"code": "treatment"}]},
         "category": [{"coding": [{"code": "other"}]}, {"coding": [{"code": "dnr"}]}]},
        # Entered-in-error DiagnosticReport citing an uncategorized Observation -> NEITHER in Results
        {"resourceType": "Observation", "id": "o-err-child", "status": "final",
         "subject": {"reference": "Patient/mc-p"}},
        {"resourceType": "DiagnosticReport", "id": "dr-err", "status": "entered-in-error",
         "subject": {"reference": "Patient/mc-p"},
         "result": [{"reference": "Observation/o-err-child"}]},
    ]
    sections = _sections(_compose_on(shared_connection, resources)[0])
    assert sections["11450-4"] == {"Condition/c-active"}
    assert sections["11348-0"] == {"Condition/c-resolved"}
    assert sections["48765-2"] == {"AllergyIntolerance/a-kept"}
    assert sections["8716-3"] == {"Observation/o-vital"}
    assert sections["30954-2"] == {"Observation/o-img"}
    assert sections["29762-2"] == {"Observation/o-soc"}
    assert sections["10162-6"] == {"Observation/o-preg"}
    assert sections["42348-3"] == {"Consent/con-dnr"}


def test_partial_fhir_dates_in_period_and_resources(shared_connection):
    resources = [
        {"resourceType": "Patient", "id": "pd-p"},
        {"resourceType": "Immunization", "id": "imm-day", "status": "completed",
         "patient": {"reference": "Patient/pd-p"}, "occurrenceDateTime": "2024-06-15"},
        {"resourceType": "Immunization", "id": "imm-year", "status": "completed",
         "patient": {"reference": "Patient/pd-p"}, "occurrenceDateTime": "2024"},
        {"resourceType": "Immunization", "id": "imm-old", "status": "completed",
         "patient": {"reference": "Patient/pd-p"}, "occurrenceDateTime": "2023-12-31"},
    ]
    by_year = _sections(_compose_on(shared_connection, resources, period_start="2024", period_end="2024")[0])
    assert by_year["11369-6"] == {"Immunization/imm-day", "Immunization/imm-year"}

    by_month = _sections(_compose_on(shared_connection, resources, period_start="2024-06", period_end="2024-06")[0])
    assert by_month["11369-6"] == {"Immunization/imm-day", "Immunization/imm-year"}

    by_days = _sections(_compose_on(shared_connection, resources, period_start="2024-01-01", period_end="2024-12-31")[0])
    assert by_days["11369-6"] == {"Immunization/imm-day", "Immunization/imm-year"}

    for bad in ("2024-99", "2024-00", "2023-02-29", "0000", "", "\u0662\u0660\u0662\u0664-\u0660\u0661"):
        with pytest.raises(IPSSummaryError):
            compose(shared_connection, period_start=bad, period_end="2024-12-31", timestamp=TIMESTAMP)
    with pytest.raises(IPSSummaryError):
        compose(shared_connection, period_start="", period_end=None, timestamp=TIMESTAMP)
    with pytest.raises(IPSSummaryError):
        compose(shared_connection, period_start=None, period_end="", timestamp=TIMESTAMP)


def test_cross_patient_isolation_colliding_ids_and_cross_references(shared_connection):
    """Colliding (resourceType, id) and cross-patient references never leak PHI across Bundles."""
    shared_connection.execute("DROP TABLE IF EXISTS resources")
    shared_connection.execute(
        "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    rows = [
        ("p1", "Patient", {"resourceType": "Patient", "id": "p1"}, "p1"),
        ("p2", "Patient", {"resourceType": "Patient", "id": "p2"}, "p2"),
        ("c1", "Condition", {
            "resourceType": "Condition", "id": "c1",
            "subject": {"reference": "Patient/p1"},
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "code": {"coding": [{"display": "P1-ONLY-DIAGNOSIS"}]},
            "evidence": [{"detail": [
                {"reference": "Observation/p2-secret"},
                {"reference": "Patient/p2"},
            ]}],
        }, "p1"),
        ("c1", "Condition", {
            "resourceType": "Condition", "id": "c1",
            "subject": {"reference": "Patient/p2"},
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "code": {"coding": [{"display": "P2-SECRET-DIAGNOSIS"}]},
        }, "p2"),
        ("p2-secret", "Observation", {
            "resourceType": "Observation", "id": "p2-secret", "status": "final",
            "subject": {"reference": "Patient/p2"},
            "code": {"text": "P2-SECRET-OBS"},
        }, "p2"),
    ]
    for rid, rtype, body, pref in rows:
        shared_connection.execute(
            "INSERT INTO resources VALUES (?, ?, ?, ?)", [rid, rtype, json.dumps(body), pref]
        )

    summaries = {s.patient_id: s for s in compose(shared_connection, timestamp=TIMESTAMP)}
    p1_json = json.dumps(summaries["p1"].bundle)
    p2_json = json.dumps(summaries["p2"].bundle)
    assert "P2-SECRET" not in p1_json
    assert "P1-ONLY" not in p2_json
    assert summaries["p1"].section("11450-4")["text"]["div"].count("<li>") == 1
    assert summaries["p2"].section("11450-4")["text"]["div"].count("<li>") == 1
    assert sum(1 for e in summaries["p1"].bundle["entry"] if e["resource"]["resourceType"] == "Patient") == 1


def test_urn_uuid_references_match_case_insensitively(shared_connection):
    lower_id, upper_id = "6f1c4a2e-9b3d-4c5e-8f70-1234567890ab", "A1B2C3D4-E5F6-4A7B-8C9D-0123456789EF"
    resources = [
        {"resourceType": "Patient", "id": "uuid-p"},
        {"resourceType": "Medication", "id": lower_id},
        {"resourceType": "Medication", "id": upper_id},
        {"resourceType": "MedicationRequest", "id": "mr-uuid", "status": "active",
         "patient": {"reference": "Patient/uuid-p"}, "intent": "order",
         "medicationReference": {"reference": f"URN:UUID:{lower_id.upper()}"}},
        {"resourceType": "MedicationStatement", "id": "ms-uuid", "status": "active",
         "subject": {"reference": "Patient/uuid-p"},
         "medicationReference": {"reference": f"urn:uuid:{upper_id.lower()}"}},
    ]
    summary = _compose_on(shared_connection, resources)[0]
    keys = {_key(e["resource"]) for e in summary.bundle["entry"]}
    assert {f"Medication/{lower_id}", f"Medication/{upper_id}"} <= keys
    urls = {e["fullUrl"] for e in summary.bundle["entry"]}
    assert urls >= {f"urn:uuid:{lower_id}", f"urn:uuid:{upper_id.lower()}"}


def test_actor_id_collision_with_referenced_device_and_organization(shared_connection):
    resources = [
        {"resourceType": "Patient", "id": "ac-p"},
        {"resourceType": "Device", "id": "fhir4ds", "status": "active"},
        {"resourceType": "Organization", "id": "fhir4ds", "active": True, "name": "Clinic"},
        {"resourceType": "DeviceUseStatement", "id": "dus1", "status": "active",
         "subject": {"reference": "Patient/ac-p"},
         "device": {"reference": "Device/fhir4ds"}},
        {"resourceType": "Immunization", "id": "imm1", "status": "completed",
         "patient": {"reference": "Patient/ac-p"},
         "performer": [{"actor": {"reference": "Organization/fhir4ds"}}]},
    ]
    summary = _compose_on(shared_connection, resources)[0]
    full_urls = [e["fullUrl"] for e in summary.bundle["entry"]]
    assert len(full_urls) == len(set(full_urls))
    keys = [_key(e["resource"]) for e in summary.bundle["entry"]]
    assert keys.count("Device/fhir4ds") == 1
    assert keys.count("Organization/fhir4ds") == 1


def test_duplicate_patient_rows_patient_ref_mismatch_and_null_patient_ref(shared_connection):
    shared_connection.execute("DROP TABLE IF EXISTS resources")
    shared_connection.execute(
        "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    rows = [
        ("dup-p", "Patient", {"resourceType": "Patient", "id": "dup-p"}, "dup-p"),
        ("dup-p", "Patient", {"resourceType": "Patient", "id": "dup-p"}, "dup-p"),
        ("p-id", "Patient", {"resourceType": "Patient", "id": "p-id"}, "p-ref"),
        ("p-null", "Patient", {"resourceType": "Patient", "id": "p-null"}, None),
    ]
    for rid, rtype, body, pref in rows:
        shared_connection.execute(
            "INSERT INTO resources VALUES (?, ?, ?, ?)", [rid, rtype, json.dumps(body), pref]
        )
    summaries = {s.patient_id: s for s in compose(shared_connection, timestamp=TIMESTAMP)}
    assert set(summaries) == {"dup-p", "p-ref", "p-null"}
    for pid, summary in summaries.items():
        patient_entries = [e for e in summary.bundle["entry"] if e["resource"]["resourceType"] == "Patient"]
        assert len(patient_entries) == 1, pid
        assert summary.composition["subject"]["reference"] == patient_entries[0]["fullUrl"]


def test_multi_patient_compose_order_is_deterministic(shared_connection):
    patients = [{"resourceType": "Patient", "id": f"ord-p-{i:02d}"} for i in range(25)]
    shared_connection.execute("DROP TABLE IF EXISTS resources")
    FHIRDataLoader(shared_connection).load_resources(patients)
    expected = [f"ord-p-{i:02d}" for i in range(25)]
    for _ in range(5):
        got = [s.patient_id for s in compose(shared_connection, timestamp=TIMESTAMP)]
        assert got == expected


def test_narrative_escapes_xhtml_entities_and_blocks_html_injection(shared_connection):
    resources = [
        {"resourceType": "Patient", "id": "xss-p"},
        {"resourceType": "Condition", "id": "xss-c", "subject": {"reference": "Patient/xss-p"},
         "clinicalStatus": {"coding": [{"code": "active"}]},
         "code": {"coding": [{"display": "A1c < 7% & fasting"}]}},
        {"resourceType": "AllergyIntolerance", "id": "xss-a", "patient": {"reference": "Patient/xss-p"},
         "code": {"text": "<img src=x onerror=alert(1)>"}},
    ]
    summary = _compose_on(shared_connection, resources)[0]
    prob_div = summary.section("11450-4")["text"]["div"]
    allergy_div = summary.section("48765-2")["text"]["div"]
    assert "A1c &lt; 7% &amp; fasting" in prob_div
    assert "<img" not in allergy_div
    assert "&lt;img src=x onerror=alert(1)&gt;" in allergy_div
    # Both narratives parse cleanly as valid XML/XHTML.
    assert ET.fromstring(prob_div)[0][0].text == "A1c < 7% & fasting"
    assert ET.fromstring(allergy_div)[0][0].text == "<img src=x onerror=alert(1)>"


def test_raw_resources_special_characters_in_ids_produce_valid_json(shared_connection):
    shared_connection.execute("DROP TABLE IF EXISTS resources")
    shared_connection.execute(
        "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    shared_connection.execute(
        "INSERT INTO resources VALUES (?, 'Patient', ?, ?)",
        ['p"1', json.dumps({"resourceType": "Patient", "id": 'p"1'}), 'p"1'],
    )
    shared_connection.execute(
        "INSERT INTO resources VALUES (?, 'Condition', ?, ?)",
        [
            "c\x011",
            json.dumps({
                "resourceType": "Condition", "id": "c\x011",
                "subject": {"reference": 'Patient/p"1'},
                "clinicalStatus": {"coding": [{"code": "active"}]},
                "code": {"text": "Control char id"},
            }),
            'p"1',
        ],
    )
    summary = compose(shared_connection, timestamp=TIMESTAMP)[0]
    assert summary.bundle["id"] == 'ips-p"1'
    assert _sections(summary)["11450-4"] == {"Condition/c\x011"}


# ------------------------------------------- the profiles' own rules (IG 2.0.1 pages)


def _observation(oid: str, code: str, **extra) -> dict:
    observation = {
        "resourceType": "Observation", "id": oid, "status": "final",
        "subject": {"reference": "Patient/p"},
        "code": {"coding": [{"system": "http://loinc.org", "code": code}]},
    }
    observation.update(extra)
    return observation


@pytest.mark.parametrize("code, why", [
    ("82810-3", "Observation-pregnancy-status-uv-ips constrains code by patternCodeableConcept"),
    ("11778-8", "Observation-pregnancy-edd-uv-ips: code in edd-method-uv-ips (required)"),
    ("11779-6", "edd-method-uv-ips"),
    ("11780-4", "edd-method-uv-ips"),
    ("11640-0", "Observation-pregnancy-outcome-uv-ips: code in pregnancies-summary-uv-ips"),
    ("11612-9", "pregnancies-summary-uv-ips"),
])
def test_pregnancy_is_decided_by_the_profiles_code_families(shared_connection, code, why):
    """Composition-uv-ips `sectionPregnancyHx.entry` names two profiles, and each
    constrains its LOINC code by pattern or required binding to a set the IG enumerates.

    None of these observations carries `Observation.category`, which is why the earlier
    category/11779-6 rule missed the official example's status observation (82810-3).
    The shipped expansions are the IG's own, so no terminology service is needed.
    """
    resources = [
        {"resourceType": "Patient", "id": "p"},
        _observation("preg", code, **{"valueCodeableConcept": {"text": "x"}}),
    ]
    sections = _sections(_compose_on(shared_connection, resources)[0])
    assert sections.get("10162-6") == {"Observation/preg"}, (code, why)


def test_an_ordinary_observation_is_not_pregnancy(shared_connection):
    """The rule is the profiles' codes, not "any Observation with no category"."""
    resources = [
        {"resourceType": "Patient", "id": "p"},
        _observation("obs", "8480-6", **{"valueQuantity": {"value": 120, "unit": "mmHg"}}),
    ]
    sections = _sections(_compose_on(shared_connection, resources)[0])
    assert "10162-6" not in sections


def test_the_pregnancy_status_code_counts_only_when_it_is_loinc(shared_connection):
    """Observation-pregnancy-status-uv-ips requires system AND code on the same coding
    (patternCodeableConcept).

    '82810-3' from a local code system is a different concept that happens to share a
    spelling; a second LOINC coding with another code must not combine across codings;
    a second coding that IS LOINC 82810-3 must still match. (Found by review.)
    """
    local = _observation("local", "82810-3", valueString="some local meaning")
    local["code"]["coding"][0]["system"] = "http://example.org/local"
    split_codings = {
        "resourceType": "Observation", "id": "split", "status": "final",
        "subject": {"reference": "Patient/p"},
        "code": {"coding": [
            {"system": "http://example.org/local", "code": "82810-3"},
            {"system": "http://loinc.org", "code": "8480-6"},
        ]},
        "valueString": "wrong system paired with another loinc code",
    }
    second_coding = {
        "resourceType": "Observation", "id": "second", "status": "final",
        "subject": {"reference": "Patient/p"},
        "code": {"coding": [
            {"system": "http://example.org/local", "code": "PREG"},
            {"system": "http://loinc.org", "code": "82810-3"},
        ]},
        "valueString": "not pregnant",
    }
    resources = [
        {"resourceType": "Patient", "id": "p"},
        local,
        split_codings,
        second_coding,
        _observation("loinc", "82810-3", valueString="not pregnant"),
    ]
    sections = _sections(_compose_on(shared_connection, resources)[0])
    assert sections["10162-6"] == {"Observation/loinc", "Observation/second"}


def test_an_edd_cited_by_its_status_observation_is_not_repeated_as_a_section_entry(shared_connection):
    """The section's own entries are status and outcome observations; an EDD reaches it as
    a MEMBER of the status observation (hasMember), and the composer already carries that
    member inside the Bundle. A standalone EDD that no valid status observation cites is
    still an entry, because otherwise it would vanish from the summary.
    """
    uuid_edd_id = "11111111-2222-3333-4444-555555555555"
    status = _observation("status", "82810-3", hasMember=[
        {"reference": "Observation/cited-edd"},
        {"reference": f"urn:uuid:{uuid_edd_id}"},
    ])
    erroneous_status = _observation(
        "err-status", "82810-3", status="entered-in-error",
        hasMember=[{"reference": "Observation/edd-under-erroneous-status"}],
    )
    resources = [
        {"resourceType": "Patient", "id": "p"},
        status,
        erroneous_status,
        _observation("cited-edd", "11779-6", valueDateTime="2027-01-01"),
        _observation(uuid_edd_id, "11780-4", valueDateTime="2027-01-15"),
        _observation("edd-under-erroneous-status", "11778-8", valueDateTime="2027-01-20"),
        _observation("standalone-edd", "11778-8", valueDateTime="2027-02-01"),
    ]
    summary = _compose_on(shared_connection, resources)[0]
    assert _sections(summary)["10162-6"] == {
        "Observation/status",
        "Observation/edd-under-erroneous-status",
        "Observation/standalone-edd",
    }
    # ... and the cited EDDs are still inside the document, so the status observation's
    # hasMember references resolve
    carried = {e["resource"]["id"] for e in summary.bundle["entry"]}
    assert {"cited-edd", uuid_edd_id} <= carried


def test_a_refuted_condition_is_neither_a_current_nor_a_past_problem(shared_connection):
    """Condition-uv-ips: verificationStatus is a modifier because "refuted" and
    "entered-in-error" mark the condition as not valid. General Principles names ignoring
    it a patient-safety case, so a refuted condition is left out of the Problem List.

    Past Problems (11348-0) targets the SAME Condition-uv-ips profile, so the filter
    belongs there too: a condition the patient never validly had is not history either.
    (Found by review: the first version filtered only Problems.)
    """
    def condition(cid: str, clinical: str, verification: str | None = None) -> dict:
        resource = {
            "resourceType": "Condition", "id": cid, "subject": {"reference": "Patient/p"},
            "clinicalStatus": {"coding": [{"code": clinical}]},
            "code": {"text": cid},
        }
        if verification is not None:
            resource["verificationStatus"] = {"coding": [{"code": verification}]}
        return resource
    resources = [
        {"resourceType": "Patient", "id": "p"},
        condition("confirmed", "active", "confirmed"),
        condition("refuted", "active", "refuted"),
        condition("erroneous", "active", "entered-in-error"),
        condition("resolved", "resolved", "confirmed"),
        condition("refuted-past", "resolved", "refuted"),
        condition("erroneous-past", "inactive", "entered-in-error"),
        # no verificationStatus at all: the common case, and not evidence of anything
        condition("unverified", "resolved"),
    ]
    sections = _sections(_compose_on(shared_connection, resources)[0])
    assert sections["11450-4"] == {"Condition/confirmed"}
    assert sections["11348-0"] == {"Condition/resolved", "Condition/unverified"}


def test_a_negated_medication_request_is_not_a_medication_entry(shared_connection):
    """MedicationRequest-uv-ips: doNotPerform carries patternBoolean false (0..1). A negated
    order says the patient should NOT take the medication - it must not read as a medication
    they do. Absent, false and null all mean "a real order"; only true is negated.
    """
    def request(mid: str, **extra) -> dict:
        request_ = {
            "resourceType": "MedicationRequest", "id": mid, "status": "active",
            "intent": "order", "subject": {"reference": "Patient/p"},
            "medicationCodeableConcept": {"text": mid},
        }
        request_.update(extra)
        return request_
    resources = [
        {"resourceType": "Patient", "id": "p"},
        request("ordered"),
        request("explicit-yes", doNotPerform=False),
        request("null", doNotPerform=None),
        request("negated", doNotPerform=True),
    ]
    sections = _sections(_compose_on(shared_connection, resources)[0])
    assert sections["10160-0"] == {
        "MedicationRequest/ordered", "MedicationRequest/explicit-yes", "MedicationRequest/null",
    }


def test_load_ips_valuesets_is_idempotent():
    con = fhir4ds.create_connection()
    first = ips_summary.load_ips_valuesets(con)
    assert first > 0
    count_after_first = con.execute("SELECT count(*) FROM valueset_codes").fetchone()[0]
    assert count_after_first == first
    for _ in range(3):
        assert ips_summary.load_ips_valuesets(con) == 0
    assert con.execute("SELECT count(*) FROM valueset_codes").fetchone()[0] == count_after_first


def test_load_ips_valuesets_warms_preexisting_urls_on_partially_populated_persisted_db(tmp_path):
    """Reopening a DB with only some shipped ValueSets must warm the pre-existing URLs too."""
    db_path = str(tmp_path / "partial_ips.duckdb")
    edd_url = "http://hl7.org/fhir/uv/ips/ValueSet/edd-method-uv-ips"
    shipped = ips_summary._shipped_valuesets()
    edd_vs = [vs for vs in shipped if vs.url == edd_url]
    assert len(edd_vs) == 1

    con1 = fhir4ds.create_connection(db_path)
    try:
        FHIRDataLoader(con1).load_valuesets(edd_vs)
        FHIRDataLoader(con1).load_resources([
            {"resourceType": "Patient", "id": "p-preg"},
            {
                "resourceType": "Observation",
                "id": "obs-preg",
                "status": "final",
                "subject": {"reference": "Patient/p-preg"},
                "code": {"coding": [{"system": "http://loinc.org", "code": "11778-8"}]},
            },
        ])
    finally:
        con1.close()

    con2 = fhir4ds.create_connection(db_path)
    try:
        # The native C++ membership cache is process-global, so con1 already warmed the
        # pre-existing URL there; clear it when present so this exercises a fresh process.
        has_cpp_clear = con2.execute(
            "SELECT count(*) FROM duckdb_functions() WHERE function_name = 'cql_valueset_cache_clear'"
        ).fetchone()[0]
        if has_cpp_clear:
            con2.execute("SELECT cql_valueset_cache_clear()").fetchone()
        newly_loaded = ips_summary.load_ips_valuesets(con2)
        expected_total = sum(len(vs.codes) for vs in shipped)
        assert newly_loaded == expected_total - len(edd_vs[0].codes)
        assert con2.execute("SELECT count(*) FROM valueset_codes").fetchone()[0] == expected_total
        # Pre-existing ValueSet URL must be warmed in membership cache on this fresh connection
        sections = _sections(compose(con2, timestamp=TIMESTAMP)[0])
        assert sections["10162-6"] == {"Observation/obs-preg"}
        # Second call stays idempotent and keeps membership working
        assert ips_summary.load_ips_valuesets(con2) == 0
        assert con2.execute("SELECT count(*) FROM valueset_codes").fetchone()[0] == expected_total
        assert _sections(compose(con2, timestamp=TIMESTAMP)[0])["10162-6"] == {"Observation/obs-preg"}
    finally:
        con2.close()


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
