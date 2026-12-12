"""``POST /Patient/{id}/$summary``: the HTTP edge of the IPS composer.

The route is thin, so these tests are about the edge: the operation is advertised, it is a
read in the eyes of the auth guard, its parameters reach the library, its errors are
``OperationOutcome`` responses, and what it returns is an IPS document that the IPS views
accept with no finding.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from fhir4ds.viewdef.ips_runner import create_ips_views

SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"
CATEGORY = "http://terminology.hl7.org/CodeSystem/observation-category"


def _coding(system, code, display=None):
    coding = {"system": system, "code": code}
    return {"coding": [coding | ({"display": display} if display else {})]}


_COUNTER = iter(range(10_000))


def _resources(patient_id: str) -> list[dict]:
    """A small patient: a current problem, an allergy, a weight, and two immunizations."""
    patient = {"resourceType": "Patient", "id": patient_id, "gender": "male", "birthDate": "1975-04-02"}
    condition = {
        "resourceType": "Condition", "id": f"{patient_id}-c1", "subject": {"reference": f"Patient/{patient_id}"},
        "clinicalStatus": _coding("http://terminology.hl7.org/CodeSystem/condition-clinical", "active"),
        "code": _coding(SNOMED, "38341003", "Hypertension"),
    }
    allergy = {
        "resourceType": "AllergyIntolerance", "id": f"{patient_id}-a1",
        "patient": {"reference": f"Patient/{patient_id}"},
        "code": _coding(SNOMED, "764146007", "Penicillin"),
    }
    immunizations = [
        {"resourceType": "Immunization", "id": f"{patient_id}-imm{i}", "status": "completed",
         "patient": {"reference": f"Patient/{patient_id}"}, "vaccineCode": _coding(SNOMED, str(code)),
         "occurrenceDateTime": when}
        for i, (code, when) in enumerate([("141", "2024-03-01"), ("208", "2004-03-01")])
    ]
    weight = {
        "resourceType": "Observation", "id": f"{patient_id}-v1", "status": "final",
        "subject": {"reference": f"Patient/{patient_id}"}, "code": _coding(LOINC, "29463-7", "Weight"),
        "category": [_coding(CATEGORY, "vital-signs")], "effectiveDateTime": "2024-06-01",
    }
    return [patient, condition, allergy, weight, *immunizations]


@pytest.fixture
def populated(client):
    """A client whose server holds one small patient, for the duration of one test.

    Yields (client, patient_id). The server's connection is shared by every test in the
    session, so each test gets its own patient and removes it again afterwards.
    """
    patient_id = f"ips-{next(_COUNTER)}"
    resources = _resources(patient_id)
    for resource in resources:
        response = client.post(f"/{resource['resourceType']}", json=resource)
        assert response.status_code == 201, response.text
    yield client, patient_id
    # The store is shared by every test in the session and several of them count
    # patients, so a patient created here has to be gone before the next test runs.
    # Deleted first: the resources that refer to it, then the patient itself.
    for resource in reversed(resources):
        removed = client.delete(f"/{resource['resourceType']}/{resource['id']}")
        assert removed.status_code in (200, 204, 410), removed.text


def _summary(populated, body=None, query=""):
    client, patient_id = populated
    return client.post(f"/Patient/{patient_id}/$summary{query}", json=body)


def _entries(bundle):
    """section code -> the resource types it cites."""
    keys = {e["fullUrl"]: e["resource"]["resourceType"] for e in bundle["entry"]}
    return {
        s["code"]["coding"][0]["code"]: sorted(keys[e["reference"]] for e in s.get("entry") or [])
        for s in bundle["entry"][0]["resource"]["section"]
    }


# ------------------------------------------------------------------------- the happy path


def test_summary_returns_an_ips_document_bundle(populated):
    response = _summary(populated)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/fhir+json")
    bundle = response.json()
    assert bundle["resourceType"] == "Bundle" and bundle["type"] == "document"
    assert bundle["entry"][0]["resource"]["resourceType"] == "Composition"
    assert bundle["entry"][0]["resource"]["type"]["coding"][0]["code"] == "60591-5"


def test_the_summary_carries_the_patients_resources_in_their_sections(populated):
    sections = _entries(_summary(populated).json())
    assert sections["11450-4"] == ["Condition"]
    assert sections["48765-2"] == ["AllergyIntolerance"]
    assert sections["8716-3"] == ["Observation"]
    assert sections["11369-6"] == ["Immunization", "Immunization"]
    assert "11348-0" not in sections, "an optional section with nothing in it is omitted"


def test_the_returned_document_has_no_structural_finding(populated):
    """Read back through the IPS views: the route returns what the library promises."""
    import fhir4ds

    bundle = _summary(populated).json()
    check = fhir4ds.create_connection()
    check.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
    check.execute("INSERT INTO resources VALUES (?, 'Bundle', ?)", [bundle["id"], json.dumps(bundle)])
    create_ips_views(check)
    assert check.execute("SELECT finding FROM ips.ips_conformance").fetchall() == []
    assert check.execute(
        "SELECT count(*) FROM ips.ips_section_content WHERE resource_key IS NULL"
    ).fetchone()[0] == 0


def test_the_summary_is_not_persisted(populated):
    """The IG: the operation "would not necessarily create a persisted IPS instance"."""
    client, patient_id = populated
    before = client.get("/Bundle").json().get("total", 0)
    assert _summary(populated).status_code == 200
    assert client.get("/Bundle").json().get("total", 0) == before, \
        "composing a summary must not write a Bundle to the server"


# ---------------------------------------------------------------------------- the edge


def test_the_operation_is_advertised_on_patient(client):
    statement = client.get("/metadata").json()
    patient = next(r for r in statement["rest"][0]["resource"] if r["type"] == "Patient")
    operations = {o["name"]: o for o in patient.get("operation", [])}
    assert "summary" in operations
    assert operations["summary"]["definition"] == "http://hl7.org/fhir/uv/ips/OperationDefinition/summary"


def test_summary_is_a_read_for_the_auth_guard(populated, app):
    """It is a POST, but it writes nothing: it must not need the write key."""
    with TestClient(app) as anonymous:
        client, patient_id = populated
        assert anonymous.post(f"/Patient/{patient_id}/$summary").status_code == 200


def test_an_unknown_patient_is_404_with_an_outcome(client):
    response = client.post("/Patient/nobody/$summary")
    assert response.status_code == 404
    outcome = response.json()
    assert outcome["resourceType"] == "OperationOutcome"
    assert outcome["issue"][0]["severity"] == "error"


def test_a_period_reaches_the_library(populated):
    """The period is this project's extension of the IG's operation."""
    body = {"resourceType": "Parameters", "parameter": [
        {"name": "periodStart", "valueDate": "2020-01-01"}]}
    sections = _entries(_summary(populated, body=body).json())
    assert sections["11369-6"] == ["Immunization"], "the 2004 immunization is outside the window"
    assert sections["11450-4"] == ["Condition"], "a current problem is not an event"


def test_period_parameters_in_the_query_string_too(populated):
    client, _ = populated
    response = client.post(f"/Patient/{_}/$summary?periodStart=2020-01-01")
    assert response.status_code == 200
    assert _entries(response.json())["11369-6"] == ["Immunization"]


def test_an_undated_parameter_is_rejected(client):
    bad = {"resourceType": "Parameters", "parameter": [
        {"name": "periodStart", "valueString": "not a date"}]}
    response = client.post("/Patient/nobody/$summary", json=bad)
    assert response.status_code == 400
    assert response.json()["resourceType"] == "OperationOutcome"


def test_language_and_title_reach_the_composition(populated):
    body = {"resourceType": "Parameters", "parameter": [
        {"name": "language", "valueString": "de-DE"}, {"name": "title", "valueString": "Patientenzusammenfassung"}]}
    composition = _summary(populated, body=body).json()["entry"][0]["resource"]
    assert composition["language"] == "de-DE"
    assert composition["title"] == "Patientenzusammenfassung"


@pytest.mark.parametrize("query", [
    "?periodStart=2024-99",
    "?periodEnd=2024-00",
    "?periodStart=2024-13",
    "?periodStart=0000",
    "?periodStart=\u0662\u0660\u0662\u0664-\u0660\u0661",
])
def test_invalid_partial_dates_in_query_string_return_400(populated, query):
    response = _summary(populated, query=query)
    assert response.status_code == 400
    assert response.json()["resourceType"] == "OperationOutcome"


def test_invalid_partial_date_in_body_returns_400(client):
    body = {"resourceType": "Parameters", "parameter": [
        {"name": "periodStart", "valueDate": "2024-13"}]}
    response = client.post("/Patient/nobody/$summary", json=body)
    assert response.status_code == 400
    assert response.json()["resourceType"] == "OperationOutcome"


def test_partial_year_and_month_period_bounds_include_day_events(populated):
    year_resp = _summary(populated, query="?periodStart=2024&periodEnd=2024")
    assert year_resp.status_code == 200, year_resp.text
    year_sections = _entries(year_resp.json())
    assert year_sections["11369-6"] == ["Immunization"]
    assert year_sections["8716-3"] == ["Observation"]

    month_resp = _summary(populated, query="?periodStart=2024-06&periodEnd=2024-06")
    assert month_resp.status_code == 200, month_resp.text
    month_sections = _entries(month_resp.json())
    assert month_sections["8716-3"] == ["Observation"]
    assert "11369-6" not in month_sections


def test_repeated_summary_calls_do_not_grow_valueset_codes(populated, app):
    assert _summary(populated).status_code == 200
    con = app.state.serve.connection
    after_first = con.execute("SELECT count(*) FROM valueset_codes").fetchone()[0]
    assert after_first > 0
    for _ in range(3):
        assert _summary(populated).status_code == 200
    after_four = con.execute("SELECT count(*) FROM valueset_codes").fetchone()[0]
    assert after_four == after_first


def test_legacy_patient_with_null_patient_ref_composes_200(tmp_path):
    import fhir4ds
    from fhir4ds.serve.app import create_app
    from fhir4ds.serve.config import ServeConfig

    con = fhir4ds.create_connection(":memory:")
    try:
        con.execute(
            "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
        )
        con.execute(
            "INSERT INTO resources VALUES ('legacy-p1', 'Patient', ?, NULL)",
            [json.dumps({"resourceType": "Patient", "id": "legacy-p1"})],
        )
        app = create_app(
            ServeConfig(publish_dir=str(tmp_path), flush_autostart=False),
            connection=con,
        )
        with TestClient(app) as client:
            resp = client.post("/Patient/legacy-p1/$summary")
            assert resp.status_code == 200, resp.text
            bundle = resp.json()
            assert bundle["resourceType"] == "Bundle" and bundle["type"] == "document"
            patients = [e for e in bundle["entry"] if e["resource"]["resourceType"] == "Patient"]
            assert len(patients) == 1
    finally:
        con.close()


def test_non_post_and_non_instance_summary_routes_require_auth(populated, app):
    _, patient_id = populated
    with TestClient(app) as anonymous:
        assert anonymous.put("/Patient/$summary").status_code == 401
        assert anonymous.delete("/Patient/$summary").status_code == 401
        assert anonymous.post("/$summary").status_code == 401
        assert anonymous.post("/Patient/$summary").status_code == 401
        assert anonymous.put(f"/Patient/{patient_id}/$summary").status_code == 401
        assert anonymous.delete(f"/Patient/{patient_id}/$summary").status_code == 401
