"""IPS ViewDefinitions and SQLQueries: the acceptance criteria of the design.

The corpus is the official HL7 IPS 2.0.1 example bundles plus one synthesised
document (see ``resources/ips/demo/README.md``). These tests pin what would
otherwise rot silently: that all sixteen section codes are recognised, that the
three reference forms real documents use all resolve, that "absent", "empty",
"emptyReason" and "no known X" stay four different outcomes, and that no view
grows a vocabulary constant.
"""

from __future__ import annotations

import json

import pytest

import fhir4ds
from fhir4ds.viewdef import parse_view_definition
from fhir4ds.viewdef.generator import SQLGenerator
from fhir4ds.viewdef.ips_runner import IPS_DIR, create_ips_views

VIEW_FILES = sorted(IPS_DIR.glob("*-view.json"))
DEMO = IPS_DIR / "demo"

#: The sixteen section codes of the IPS 2.0.1 Composition, taken from the
#: profile's own ``section:code`` patterns (three required, thirteen optional).
SECTION_CODES = {
    "11450-4": "Problems",
    "48765-2": "Allergies",
    "10160-0": "Medications",
    "11369-6": "Immunizations",
    "30954-2": "Results",
    "47519-4": "Procedures",
    "46264-8": "Medical Devices",
    "42348-3": "Advance Directives",
    "104605-1": "Alerts",
    "47420-5": "Functional Status",
    "11348-0": "Past Problems",
    "10162-6": "Pregnancy",
    "81338-6": "Patient Story",
    "18776-5": "Plan of Care",
    "29762-2": "Social History",
    "8716-3": "Vital Signs",
}
REQUIRED = ("11450-4", "48765-2", "10160-0")


def _load_corpus(con) -> int:
    """Load the corpus with the loader's identity rule: (resourceType, id), last wins.

    A ``urn:uuid`` fullUrl is unique only WITHIN a document, and two of the
    official example bundles are variants that share uuids - loading them raw is
    precisely the case that double-counts.
    """
    con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
    documents: dict[tuple, str] = {}
    for path in sorted(DEMO.glob("resources*.ndjson")):
        for line in path.read_text().splitlines():
            if line.strip():
                bundle = json.loads(line)
                documents[(bundle["resourceType"], bundle.get("id"))] = line
    for (_, resource_id), line in documents.items():
        bundle = json.loads(line)
        con.execute(
            "INSERT INTO resources VALUES (?, ?, ?)",
            [resource_id, bundle["resourceType"], line],
        )
    return len(documents)


@pytest.fixture(scope="module")
def con():
    connection = fhir4ds.create_connection()
    expected = json.loads((DEMO / "expected-rows.json").read_text())
    assert _load_corpus(connection) == expected["corpus_documents"]
    create_ips_views(connection)
    return connection


def test_every_view_is_a_valid_viewdefinition():
    """Each file parses and generates SQL-on-FHIR v2 SQL (the VD conformance path)."""
    assert len(VIEW_FILES) == 22, f"expected 22 views, found {len(VIEW_FILES)}"
    for path in VIEW_FILES:
        view = json.loads(path.read_text())
        generated = SQLGenerator(source_table="resources").generate(
            parse_view_definition(view)
        )
        assert "SELECT" in generated.upper(), path.name


def test_every_view_reads_the_document_bundle():
    """An IPS document IS a Bundle; a view over any other resource sees no sections."""
    for path in VIEW_FILES:
        assert json.loads(path.read_text())["resource"] == "Bundle", path.name


def test_all_sixteen_section_codes_are_recognised(con):
    """The prior plan assumed six sections; the profile declares sixteen."""
    found = {
        row[0]
        for row in con.execute("SELECT DISTINCT section_code FROM ips.section").fetchall()
    }
    assert set(SECTION_CODES) <= found, (
        f"not recognised: {set(SECTION_CODES) - found}"
    )
    # every section in the corpus carries one of the sixteen codes
    assert found - set(SECTION_CODES) == set(), f"unexpected codes: {sorted(found - set(SECTION_CODES))}"


def test_the_three_required_sections_are_present_in_every_document(con):
    """IPS makes Problems, Allergies and Medications 1..1."""
    rows = con.execute(
        "SELECT document_id, section_code FROM ips.section WHERE section_code IN "
        "('11450-4','48765-2','10160-0')"
    ).fetchall()
    documents = {
        row[0] for row in con.execute("SELECT document_id FROM ips.document").fetchall()
    }
    for document in documents:
        present = {code for doc, code in rows if doc == document}
        assert present == set(REQUIRED), f"{document} is missing {set(REQUIRED) - present}"


def test_urn_uuid_relative_and_absolute_references_all_resolve(con):
    """The three forms real documents use; resolve() is inert, so this is the join.

    * ``bundle-minimal`` cites ``urn:uuid:`` fullUrls,
    * ``bundle-ips-all-sections`` cites relative ``Type/id`` against absolute fullUrls,
    * the synthesised document cites its own ``urn:uuid:`` values.
    """
    rows = con.execute(
        "SELECT document_id, count(*) AS total, count(resource_key) AS matched "
        "FROM ips.ips_section_content GROUP BY document_id"
    ).fetchall()
    assert rows
    for document, total, matched in rows:
        assert total > 0
        assert matched == total, (
            f"{document}: {total - matched} of {total} entries did not resolve"
        )


def test_absent_empty_empty_reason_and_no_known_are_four_different_things(con):
    """"No allergies" is not "no data", and "no data" is not "section absent"."""
    # emptyReason: the no-info bundle says why each required section is empty
    reason = con.execute(
        "SELECT section_code, empty_reason FROM ips.section "
        "WHERE document_id = 'bundle-no-info-required-sections'"
    ).fetchall()
    assert {code for code, why in reason if why} >= set(REQUIRED)

    # a populated section carries no emptyReason
    populated_with_reason = con.execute(
        "SELECT count(*) FROM ips.section WHERE entry_count > 0 AND empty_reason IS NOT NULL"
    ).fetchone()[0]
    assert populated_with_reason == 0

    # absent: the minimal document has NO Results section, so it has no row at all
    assert con.execute(
        "SELECT count(*) FROM ips.section "
        "WHERE document_id = 'bundle-minimal' AND section_code = '30954-2'"
    ).fetchone()[0] == 0
    # ... and its required sections are reported as present and populated
    assert con.execute(
        "SELECT status FROM ips.ips_missing_required "
        "WHERE document_id = 'bundle-minimal' AND section_code = '11450-4'"
    ).fetchone()[0] == "populated"

    # no known X is flagged, so a consumer can exclude it from a count
    flagged = con.execute(
        "SELECT code, is_no_known FROM ips.ips_section_content "
        "WHERE document_id = 'bundle-ips-synthetic-extended' AND section_code = '48765-2'"
    ).fetchall()
    assert [(code, flag) for code, flag in flagged] == [("716186003", True)]


def test_the_igs_no_information_code_is_flagged():
    """SNOMED 1287211007 "No information available" is a statement of absence, not a finding."""
    statement = {"resourceType": "AllergyIntolerance", "id": "a-none",
                 "code": {"coding": [{"system": "http://snomed.info/sct",
                                      "code": "1287211007",
                                      "display": "No information available"}]}}
    bundle = _document(
        "no-info-code",
        [_section("11450-4", []), _section("48765-2", ["urn:uuid:a-none"]),
         _section("10160-0", [], **{"emptyReason": {"coding": [{"code": "unavailable"}]}})],
        [{"fullUrl": "urn:uuid:a-none", "resource": statement}],
    )
    connection = _lone_connection(bundle)
    assert connection.execute(
        "SELECT code, is_no_known FROM ips.ips_section_content WHERE section_code = '48765-2'"
    ).fetchall() == [("1287211007", True)]
    # and a section that says why it is empty is conformant on that count
    assert connection.execute(
        "SELECT count(*) FROM ips.ips_conformance WHERE finding = 'REQUIRED_SECTION_EMPTY_WITHOUT_REASON'"
    ).fetchone()[0] == 1, "only the problem list is empty without a reason"


def test_the_corpus_has_no_nested_sections(con):
    """IPS 2.0.1 closes section.section (0..0 in all sixteen slices).

    An earlier fixture carried a nested Results -> Laboratory subsection and a
    test pinned its row as correct. That fixture was not a conformant IPS
    document; it has been flattened.
    """
    assert con.execute(
        "SELECT count(*) FROM ips.structure WHERE all_section_count <> section_count"
    ).fetchone()[0] == 0


def test_a_nested_section_is_still_extracted_and_reported(con):
    """A document that breaks the rule must not lose data - and must not pass either."""
    inner = _section("11450-4", ["urn:uuid:c1"])
    inner["title"] = "Laboratory"
    bundle = _document(
        "nested",
        [_section("30954-2", [], **{"section": [inner]}),
         _section("48765-2", []), _section("10160-0", [])],
        [{"fullUrl": "urn:uuid:c1", "resource": {
            "resourceType": "Condition", "id": "c1",
            "code": {"coding": [{"system": "http://snomed.info/sct", "code": "38341003"}]}}}],
    )
    connection = _lone_connection(bundle)
    # extracted: the nested section and its entry are rows
    assert connection.execute(
        "SELECT section_code FROM ips.section WHERE section_code = '11450-4'"
    ).fetchall() == [("11450-4",)]
    assert connection.execute(
        "SELECT count(*) FROM ips.ips_section_content WHERE resource_key = 'Condition/c1'"
    ).fetchone()[0] == 1
    # reported
    findings = connection.execute(
        "SELECT finding, detail FROM ips.ips_conformance ORDER BY finding"
    ).fetchall()
    assert ("NESTED_SECTION", "IPS does not permit nested sections; found 1") in findings, findings


def test_structural_defects_are_each_reported():
    """Every rule the IPS profiles state about the document's shape has a finding."""
    good_condition = {"resourceType": "Condition", "id": "c1",
                      "code": {"coding": [{"system": "http://snomed.info/sct", "code": "38341003"}]}}
    allergy = {"resourceType": "AllergyIntolerance", "id": "a1",
               "code": {"coding": [{"system": "http://snomed.info/sct", "code": "764146007"}]}}
    untitled = _section("10160-0", [])
    del untitled["title"]
    bundle = _document(
        "broken",
        [
            # an AllergyIntolerance where only Conditions are permitted
            _section("11450-4", ["urn:uuid:a1"]),
            _section("48765-2", []),
            untitled,
        ],
        [
            {"fullUrl": "urn:uuid:a1", "resource": allergy},
            # no fullUrl on this entry
            {"resource": good_condition},
        ],
    )
    bundle["entry"][0]["resource"]["type"] = _loinc("12345-6")        # not the IPS document type
    bundle["entry"].append(dict(bundle["entry"][0]))                  # a second Composition
    connection = _lone_connection(bundle)
    findings = {
        row[0]: row[1] for row in connection.execute(
            "SELECT finding, detail FROM ips.ips_conformance"
        ).fetchall()
    }
    assert findings == {
        "COMPOSITION_COUNT": "IPS requires exactly one Composition entry; found 2",
        "COMPOSITION_TYPE": "Composition.type must be LOINC 60591-5; found 12345-6",
        "ENTRY_WITHOUT_FULL_URL": "entries with no fullUrl: 1",
        "SECTION_WITHOUT_TITLE": "sections with no title: 1",
        "ENTRY_TYPE_NOT_PERMITTED": "AllergyIntolerance is not among the types IPS defines for this "
                                "section (conformant: entry slicing is open)",
        # ips-comp-1: a required section with no entries SHALL say why (an error, not a warning)
        "REQUIRED_SECTION_EMPTY_WITHOUT_REASON": (
            "present and empty, with no emptyReason: the sender did not say "
            "whether there is none or none recorded"),
    }, findings


def test_the_shipped_corpus_has_no_structural_findings(con):
    """The official examples, and our own synthesised document, are structurally conformant."""
    assert con.execute("SELECT count(*) FROM ips.ips_conformance").fetchone()[0] == 0


def test_header_and_section_elements_the_profile_constrains_are_exposed(con):
    """title, text, author, attester and the care-provisioning event are must-support in IPS."""
    columns = {row[0] for row in con.execute("DESCRIBE ips.section").fetchall()}
    assert {"narrative", "author_count", "focus_reference", "mode", "ordered_by"} <= columns
    columns = {row[0] for row in con.execute("DESCRIBE ips.document").fetchall()}
    assert {"attester_modes", "confidentiality", "category", "event_period_start",
            "event_period_end", "event_codes", "encounter_reference"} <= columns
    assert con.execute(
        "SELECT count(*) FROM ips.section WHERE narrative IS NULL"
    ).fetchone()[0] == 0, "every section of the corpus carries narrative text"


def test_a_document_without_a_required_section_is_reported(con):
    """The report is per document and always covers the three required codes."""
    rows = con.execute(
        "SELECT document_id, count(*) FROM ips.ips_missing_required GROUP BY document_id"
    ).fetchall()
    documents = con.execute("SELECT count(*) FROM ips.document").fetchone()[0]
    assert len(rows) == documents
    assert {count for _, count in rows} == {3}


def test_the_summary_is_one_row_per_document(con):
    documents = con.execute("SELECT count(*) FROM ips.document").fetchone()[0]
    summaries = con.execute(
        "SELECT count(*) FROM ips.ips_document_summary"
    ).fetchone()[0]
    assert summaries == documents
    assert con.execute(
        "SELECT count(DISTINCT document_id) FROM ips.ips_document_summary"
    ).fetchone()[0] == documents


def test_expected_row_counts_hold(con):
    """Drift detector: these numbers ARE the documented behaviour of the corpus."""
    expected = json.loads((DEMO / "expected-rows.json").read_text())
    for stem, spec in expected["views"].items():
        short = stem[: -len("-view")].replace("-", "_")
        actual = con.execute(f'SELECT count(*) FROM ips."{short}"').fetchone()[0]
        assert actual == spec["rows"], f"{stem}: expected {spec['rows']}, got {actual}"
    for query, count in expected["queries"].items():
        actual = con.execute(f"SELECT count(*) FROM ips.{query}").fetchone()[0]
        assert actual == count, f"{query}: expected {count}, got {actual}"


def test_no_view_carries_a_vocabulary_or_clinical_constant():
    """The extraction doctrine: views reshape, the Queries decide.

    A code-system URL or a LOINC/SNOMED code in a view is how extraction quietly
    becomes a mapping with opinions baked in, so the IPS section codes live in the
    queries and this test keeps them there.
    """
    forbidden = ("loinc", "snomed", "terminology.hl7.org", "http://", "https://")
    for path in VIEW_FILES:
        view = json.loads(path.read_text())
        # Only the EXPRESSIONS can carry a mapping; a description may say "LOINC"
        # and that is just prose. Walk the select tree and check every path.
        expressions: list[str] = []

        def walk(node, out):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in ("path", "forEach", "where") and isinstance(value, str):
                        out.append(value)
                    elif key == "repeat" and isinstance(value, list):
                        out.extend(str(item) for item in value)
                    else:
                        walk(value, out)
            elif isinstance(node, list):
                for item in node:
                    walk(item, out)

        walk(view.get("select"), expressions)
        for expression in expressions:
            lowered = expression.lower()
            for needle in forbidden:
                assert needle not in lowered, (
                    f"{path.name} has a constant in an expression: {expression!r}"
                )


def test_no_view_uses_resolve():
    """resolve() is inert here; a view using it would silently return nothing."""
    for path in VIEW_FILES:
        assert "resolve(" not in path.read_text(), path.name


def test_a_bundle_with_no_composition_is_visible_not_silent():
    """A Bundle that is not an IPS document must be reported as such.

    An inner join on the Composition dropped it entirely: the corpus then reads
    as if the document did not exist, which is the one outcome a report must
    never produce by accident.
    """
    connection = fhir4ds.create_connection()
    connection.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
    bundle = {
        "resourceType": "Bundle",
        "id": "not-a-summary",
        "type": "document",
        "identifier": {"value": "urn:uuid:not-a-summary"},
        "timestamp": "2024-01-01T00:00:00Z",
        "entry": [
            {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p"}},
        ],
    }
    connection.execute(
        "INSERT INTO resources VALUES ('not-a-summary', 'Bundle', ?)", [json.dumps(bundle)]
    )
    create_ips_views(connection)

    assert connection.execute("SELECT count(*) FROM ips.document").fetchone()[0] == 1
    assert connection.execute(
        "SELECT composition_id FROM ips.document"
    ).fetchone()[0] is None, "the header is absent, and that is what is reported"
    assert connection.execute("SELECT count(*) FROM ips.section").fetchone()[0] == 0
    # and the required sections are reported as absent rather than omitted
    assert connection.execute(
        "SELECT count(*) FROM ips.ips_missing_required WHERE status = 'absent'"
    ).fetchone()[0] == 3


# ---------------------------------------------------------------------------
# harness for the malformed shapes the official corpus does not contain
# ---------------------------------------------------------------------------


def _lone_connection(*bundles):
    connection = fhir4ds.create_connection()
    connection.execute(
        "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)"
    )
    for bundle in bundles:
        connection.execute(
            "INSERT INTO resources VALUES (?, 'Bundle', ?)",
            [bundle["id"], json.dumps(bundle)],
        )
    create_ips_views(connection)
    return connection


def _loinc(code):
    return {"coding": [{"system": "http://loinc.org", "code": code}]}


def _document(doc_id, sections, extra_entries=()):
    composition = {
        "resourceType": "Composition",
        "id": f"comp-{doc_id}",
        "status": "final",
        "type": _loinc("60591-5"),
        "subject": {"reference": "urn:uuid:p"},
        "date": "2024-01-01",
        "author": [{"reference": "urn:uuid:p"}],
        "title": "Synthetic",
        "section": sections,
    }
    entries = [
        {"fullUrl": f"urn:uuid:comp-{doc_id}", "resource": composition},
        {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p"}},
        *extra_entries,
    ]
    return {
        "resourceType": "Bundle",
        "id": doc_id,
        "identifier": {"value": f"urn:uuid:{doc_id}"},
        "type": "document",
        "timestamp": "2024-01-01T00:00:00Z",
        "entry": entries,
    }


def _section(code, references, **extra):
    section = {
        "title": code,
        "code": _loinc(code),
        "text": {"status": "generated", "div": "<div/>"},
        "entry": [{"reference": reference} for reference in references],
    }
    section.update(extra)
    return section


def test_a_duplicated_entry_does_not_double_the_content():
    """A document may carry the same entry twice; one entry is still one row.

    Without the de-duplication, one section entry matched two identical content
    rows and every count read from this query doubled.
    """
    condition = {"resourceType": "Condition", "id": "c1",
                 "code": {"coding": [{"system": "http://snomed.info/sct", "code": "38341003"}]}}
    bundle = _document(
        "duplicated",
        [_section("11450-4", ["urn:uuid:c1"]), _section("48765-2", []), _section("10160-0", [])],
        [
            {"fullUrl": "urn:uuid:c1", "resource": condition},
            {"fullUrl": "urn:uuid:c1", "resource": condition},  # the duplicate
        ],
    )
    connection = _lone_connection(bundle)
    assert connection.execute(
        "SELECT count(*) FROM ips.ips_section_content"
    ).fetchone()[0] == 1


def test_a_section_listing_unresolvable_entries_is_not_reported_as_populated():
    """Entries that resolve to nothing are not data.

    The section looks full and says nothing: reporting it as 'populated' is the
    plausible-but-wrong answer this report exists to prevent.
    """
    bundle = _document(
        "ghosts",
        [
            _section("11450-4", ["urn:uuid:ghost1", "urn:uuid:ghost2"]),
            _section("48765-2", []),
            _section("10160-0", []),
        ],
    )
    connection = _lone_connection(bundle)
    status, entry_count, resolved = connection.execute(
        "SELECT status, entry_count, resolved_entries FROM ips.ips_missing_required "
        "WHERE section_code = '11450-4'"
    ).fetchone()
    assert (status, entry_count, resolved) == ("unresolved", 2, 0)
    # and it is still visible rather than dropped
    assert connection.execute(
        "SELECT count(*) FROM ips.ips_section_content"
    ).fetchone()[0] == 2


def _section_without_code(title, references):
    section = _section("11450-4", references)   # any code: it is removed below
    section["title"] = title
    del section["code"]
    return section


def test_a_present_section_with_no_code_is_counted_and_flagged():
    """A section the sender did not code cannot be attributed to an IPS section.

    It used to be reported as if it were not there: the required report said
    'absent' and the summary counted two sections and no problems, for a document
    holding a populated one (found by an independent review of this library).

    It still cannot be called "the Problems section" - nothing says it is - so the
    status stays 'absent' for that code, but the document no longer reads as empty:
    the summary counts the section and its entries, and the required report says
    how many uncoded sections the document holds.

    It IS a profile violation (Composition-uv-ips: section.code 1..1), so the
    conformance report says so as an error; the report is where that belongs, not
    the required-section status.
    """
    condition = {"resourceType": "Condition", "id": "c1",
                 "code": {"coding": [{"system": "http://snomed.info/sct", "code": "38341003"}]}}
    bundle = _document(
        "uncoded",
        [
            _section_without_code("Problems", ["urn:uuid:c1"]),
            _section("48765-2", []),
            _section("10160-0", []),
        ],
        [{"fullUrl": "urn:uuid:c1", "resource": condition}],
    )
    connection = _lone_connection(bundle)

    assert connection.execute(
        "SELECT sections_present, sections_uncoded, entries_in_uncoded_sections, problems "
        "FROM ips.ips_document_summary"
    ).fetchone() == (3, 1, 1, 0)
    # the entries themselves stay visible, with the section code they do not have
    assert connection.execute(
        "SELECT section_code, resource_key FROM ips.ips_section_content"
    ).fetchall() == [(None, "Condition/c1")]
    # and no row of the required report can be read as "this document is empty"
    assert connection.execute(
        "SELECT count(*) FROM ips.ips_missing_required WHERE uncoded_sections <> 1"
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT severity FROM ips.ips_conformance WHERE finding = 'SECTION_WITHOUT_CODE'"
    ).fetchall() == [("error",)]


def test_what_open_slicing_makes_conformant_is_a_warning_not_an_error():
    """The IG slices sections OPEN on code and each section's entries OPEN too.

    So a section carrying a code IPS does not define, and an entry of an unlisted
    type, are conformant documents. They are reported, because a consumer may not
    handle them, but as warnings. An earlier version of this report called them errors.
    A section with NO code is the opposite case and moved the other way: it is an
    error (section.code 1..1), asserted at the end.
    """
    allergy = {"resourceType": "AllergyIntolerance", "id": "a1",
               "code": {"coding": [{"system": "http://snomed.info/sct", "code": "764146007"}]}}
    uncoded = _section("10160-0", [])          # any code: it is removed below
    del uncoded["code"]
    other = _section("99999-9", [])            # a code IPS does not define
    nested = _section("47420-5", [], **{"section": [_section("18776-5", [])]})
    untitled = _section("48765-2", [])
    del untitled["title"]
    bundle = _document(
        "open-slicing",
        [
            _section("11450-4", ["urn:uuid:a1"]),   # an allergy where IPS lists conditions
            other, nested, uncoded, untitled,
            _section("10160-0", []),                # the required medications section, present
        ],
        [{"fullUrl": "urn:uuid:a1", "resource": allergy}],
    )
    severity = {
        row[0]: row[1]
        for row in _lone_connection(bundle).execute(
            "SELECT finding, severity FROM ips.ips_conformance"
        ).fetchall()
    }
    assert severity["UNRECOGNISED_SECTION_CODE"] == "warning"
    assert severity["ENTRY_TYPE_NOT_PERMITTED"] == "warning"
    # what really does violate the profile stays an error
    assert severity["NESTED_SECTION"] == "error"
    assert severity["SECTION_WITHOUT_TITLE"] == "error"
    assert severity["REQUIRED_SECTION_EMPTY_WITHOUT_REASON"] == "error"
    # ... and so is a section with NO code. Composition-uv-ips sets section.code to
    # 1..1 on the base element (FHIR-51231, 2.0.0 final), outside any slice, so open
    # slicing does not reach it: it forgives a code IPS does not define, not none.
    # (An earlier version of this test pinned it as a conformant warning. That was wrong.)
    assert severity["SECTION_WITHOUT_CODE"] == "error"
