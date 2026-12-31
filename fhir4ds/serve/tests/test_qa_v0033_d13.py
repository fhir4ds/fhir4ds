"""v0.0.33 QA, Domain 13 — the serve HTTP surface against FHIR R4 `http.html` / `search.html`.

QA-D13-001 comma list in ONE search parameter is OR (repeating it is AND)
QA-D13-002 content negotiation on resource reads/search/history (406 otherwise)
QA-D13-003 a transaction with overlapping identities fails and applies nothing
QA-D13-004 HEAD on a bulk-publish type file answers like GET
QA-D13-005 every 405 carries Allow
QA-D13-006 vread carries Last-Modified
QA-D13-007 _count/_offset follow the FHIR `integer` lexical space
QA-D13-008 duplicate JSON object keys in a write body are a 400
QA-D13-009 every 401 carries WWW-Authenticate
"""

from __future__ import annotations

import pytest

from .test_writes_local import FHIR_JSON, app_connection, client, publish_dir  # noqa: F401 - fixtures

MRN = "urn:mrn"


def _identified(resource_id: str, *values: str) -> dict:
    return {
        "resourceType": "Patient",
        "id": resource_id,
        "identifier": [{"system": MRN, "value": v} for v in values],
    }


def _seed_identified(client) -> None:
    for resource in (_identified("a", "Ap1"), _identified("b", "Ap2")):
        assert client.post("/Patient", json=resource, headers=FHIR_JSON).status_code == 201


class TestQAD13001CommaListIsOr:
    def test_search_ors_a_comma_list(self, client):
        _seed_identified(client)
        bundle = client.get("/Patient", params={"identifier": f"{MRN}|Ap1,{MRN}|Ap2"}).json()
        assert bundle["total"] == 2
        assert {e["resource"]["id"] for e in bundle["entry"]} == {"a", "b"}

    def test_repeated_parameter_is_still_anded(self, client):
        """R4 search.html §3.1.1.1: repeating the parameter ANDs the criteria."""
        _seed_identified(client)
        bundle = client.get(
            "/Patient", params=[("identifier", f"{MRN}|Ap1"), ("identifier", f"{MRN}|Ap2")]
        ).json()
        assert bundle["total"] == 0

    def test_comma_list_and_repeated_parameter_combine(self, client):
        client.post("/Patient", json=_identified("a", "Ap1", "Z"), headers=FHIR_JSON)
        client.post("/Patient", json=_identified("b", "Ap1"), headers=FHIR_JSON)
        bundle = client.get(
            "/Patient",
            params=[("identifier", f"{MRN}|Ap1,{MRN}|Ap2"), ("identifier", f"{MRN}|Z")],
        ).json()
        assert [e["resource"]["id"] for e in bundle["entry"]] == ["a"]

    def test_if_none_exist_with_a_comma_list_does_not_duplicate(self, client):
        """The duplicate-creation case: the list matched 0 and created a second patient."""
        _seed_identified(client)
        response = client.post(
            "/Patient",
            json={"resourceType": "Patient", "identifier": [{"system": MRN, "value": "Ap1"}]},
            headers={
                **FHIR_JSON,
                "If-None-Exist": f"identifier={MRN}|Ap1,{MRN}|Nope",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["id"] == "a"
        assert client.get("/Patient").json()["total"] == 2

    def test_conditional_put_with_a_comma_list_updates_the_match(self, client):
        _seed_identified(client)
        response = client.put(
            "/Patient",
            params={"identifier": f"{MRN}|Ap1,{MRN}|Nope"},
            json={"resourceType": "Patient", "gender": "female"},
            headers=FHIR_JSON,
        )
        assert response.status_code == 200, response.text
        assert response.json()["id"] == "a"
        assert client.get("/Patient").json()["total"] == 2
        assert client.get("/Patient/a").json()["gender"] == "female"

    def test_comma_list_matching_many_is_412(self, client):
        client.post("/Patient", json=_identified("a", "Ap1", "Ap2"), headers=FHIR_JSON)
        client.post("/Patient", json=_identified("b", "Ap1", "Ap2"), headers=FHIR_JSON)
        response = client.post(
            "/Patient",
            json={"resourceType": "Patient"},
            headers={**FHIR_JSON, "If-None-Exist": f"identifier={MRN}|Ap1,{MRN}|Ap2"},
        )
        assert response.status_code == 412


def _seed_one(client) -> str:
    response = client.post("/Patient", json={"resourceType": "Patient"}, headers=FHIR_JSON)
    assert response.status_code == 201
    return response.json()["id"]


_READ_PATHS = ["/Patient", "/Patient/{id}", "/Patient/{id}/_history", "/Patient/{id}/_history/1"]


class TestQAD13002ContentNegotiation:
    @pytest.mark.parametrize("path", _READ_PATHS)
    @pytest.mark.parametrize(
        "accept, content_type",
        [
            ("application/fhir+json", "application/fhir+json"),
            ("application/json", "application/json"),
            ("*/*", "application/fhir+json"),
            ("application/*", "application/fhir+json"),
            ("application/fhir+xml;q=0.5, application/fhir+json;q=0.8", "application/fhir+json"),
        ],
    )
    def test_json_representations_are_negotiated(self, client, path, accept, content_type):
        pid = _seed_one(client)
        response = client.get(path.format(id=pid), headers={"Accept": accept})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith(content_type)

    @pytest.mark.parametrize("path", _READ_PATHS)
    @pytest.mark.parametrize(
        "accept",
        ["application/fhir+xml", "application/xml", "text/xml", "application/pdf", "text/html"],
    )
    def test_non_json_accept_is_406(self, client, path, accept):
        pid = _seed_one(client)
        response = client.get(path.format(id=pid), headers={"Accept": accept})
        assert response.status_code == 406, response.text
        assert response.json()["resourceType"] == "OperationOutcome"
        assert response.json()["issue"][0]["code"] == "not-supported"

    def test_explicitly_refused_json_is_406(self, client):
        pid = _seed_one(client)
        response = client.get(
            f"/Patient/{pid}", headers={"Accept": "application/fhir+json;q=0, application/xml"}
        )
        assert response.status_code == 406

    @pytest.mark.parametrize("path", _READ_PATHS)
    @pytest.mark.parametrize("requested", ["json", "application/fhir+json", "application/json"])
    def test_format_selects_json(self, client, path, requested):
        pid = _seed_one(client)
        response = client.get(path.format(id=pid), params={"_format": requested})
        assert response.status_code == 200, response.text
        expected = "application/json" if requested == "application/json" else "application/fhir+json"
        assert response.headers["content-type"].startswith(expected)

    @pytest.mark.parametrize("path", _READ_PATHS)
    @pytest.mark.parametrize(
        "requested", ["xml", "application/fhir+xml", "application/xml", "xlsx", "text/csv"]
    )
    def test_format_xml_or_unknown_is_406(self, client, path, requested):
        pid = _seed_one(client)
        response = client.get(path.format(id=pid), params={"_format": requested})
        assert response.status_code == 406, response.text

    def test_format_wins_over_accept(self, client):
        pid = _seed_one(client)
        response = client.get(
            f"/Patient/{pid}", params={"_format": "json"}, headers={"Accept": "application/xml"}
        )
        assert response.status_code == 200

    def test_search_self_link_carries_format(self, client):
        pid = _seed_one(client)
        links = client.get("/Patient", params={"_format": "json"}).json()["link"]
        assert "_format=json" in links[0]["url"]


class TestQAD1303OverlappingTransaction:
    def _bundle(self, bundle_type: str) -> dict:
        return {
            "resourceType": "Bundle",
            "type": bundle_type,
            "entry": [
                {
                    "request": {"method": "PUT", "url": "Patient/bo"},
                    "resource": {"resourceType": "Patient", "gender": "male"},
                },
                {
                    "request": {"method": "PUT", "url": "Patient/bo"},
                    "resource": {"resourceType": "Patient", "gender": "female"},
                },
            ],
        }

    def test_transaction_with_two_puts_on_one_id_fails_and_applies_nothing(self, client):
        response = client.post("/Bundle", json=self._bundle("transaction"), headers=FHIR_JSON)
        assert response.status_code == 400, response.text
        assert "overlap" in response.json()["issue"][0]["diagnostics"]
        assert client.get("/Patient/bo").status_code == 404

    def test_batch_keeps_ordered_semantics(self, client):
        response = client.post("/Bundle", json=self._bundle("batch"), headers=FHIR_JSON)
        assert response.status_code == 200, response.text
        assert client.get("/Patient/bo").json()["gender"] == "female"

    def test_put_then_delete_same_id_fails(self, client):
        bundle = self._bundle("transaction")
        bundle["entry"][1]["request"] = {"method": "DELETE", "url": "Patient/bo"}
        del bundle["entry"][1]["resource"]
        assert client.post("/Bundle", json=bundle, headers=FHIR_JSON).status_code == 400

    def test_post_with_the_same_id_twice_fails(self, client):
        bundle = self._bundle("transaction")
        for entry in bundle["entry"]:
            entry["request"] = {"method": "POST", "url": "Patient"}
            entry["resource"]["id"] = "same"
        response = client.post("/Bundle", json=bundle, headers=FHIR_JSON)
        assert response.status_code == 400, response.text
        assert "overlap" in response.json()["issue"][0]["diagnostics"]


class TestQAD1304HeadOnFeedFile:
    def test_head_answers_the_get_status(self, client):
        client.post("/Patient", json={"resourceType": "Patient"}, headers=FHIR_JSON)
        assert client.post("/admin/flush").status_code == 200
        get = client.get("/bulk-publish/Patient.ndjson")
        head = client.head("/bulk-publish/Patient.ndjson")
        assert get.status_code == head.status_code == 200
        assert head.content == b""
        for name in ("content-type", "cache-control", "vary"):
            assert head.headers[name] == get.headers[name]

    def test_head_of_an_absent_type_is_404(self, client):
        client.post("/Patient", json={"resourceType": "Patient"}, headers=FHIR_JSON)
        client.post("/admin/flush")
        assert client.head("/bulk-publish/Observation.ndjson").status_code == 404


class TestQAD1305AllowOn405:
    @pytest.mark.parametrize(
        "method, path, allowed",
        [
            ("PATCH", "/Patient/p0", {"GET", "HEAD", "PUT", "DELETE"}),
            ("PUT", "/Patient/p0/_history", {"GET"}),
        ],
    )
    def test_405_lists_the_supported_methods(self, client, method, path, allowed):
        """RFC 9110 §15.4.6: the Allow field names the methods the router supports."""
        response = client.request(method, path)
        assert response.status_code == 405, response.text
        assert response.json()["resourceType"] == "OperationOutcome"
        assert {m.strip() for m in response.headers["allow"].split(",")} & allowed
        assert response.headers["allow"]


class TestQAD1306VreadLastModified:
    def test_vread_carries_last_modified(self, client):
        created = client.post("/Patient", json={"resourceType": "Patient"}, headers=FHIR_JSON)
        pid = created.json()["id"]
        read = client.get(f"/Patient/{pid}")
        vread = client.get(f"/Patient/{pid}/_history/1")
        assert vread.status_code == 200
        assert vread.headers["etag"] == 'W/"1"'
        assert vread.headers["last-modified"] == read.headers["last-modified"]


class TestQAD1307StrictInteger:
    @pytest.mark.parametrize("raw", ["1_0", "１", "%205%20", "1.0", "1e1", "０", "0x1", "-1"])
    def test_non_fhir_integer_count_is_400(self, client, raw):
        response = client.get("/Patient", params={"_count": raw})
        assert response.status_code == 400, response.text
        assert response.json()["issue"][0]["code"] == "invalid"

    @pytest.mark.parametrize("raw", ["0", "10", "+5"])
    def test_fhir_integer_count_is_served(self, client, raw):
        assert client.get("/Patient", params={"_count": raw}).status_code == 200

    def test_offset_rejects_underscores(self, client):
        assert client.get("/Patient", params={"_offset": "1_0"}).status_code == 400


class TestQAD1308DuplicateJsonKeys:
    def test_duplicate_key_in_a_resource_is_400(self, client):
        body = (
            '{"resourceType":"Patient","id":"dk","id":"dk2","gender":"male","gender":"female"}'
        )
        response = client.post(
            "/Patient", content=body.encode(), headers=FHIR_JSON
        )
        assert response.status_code == 400, response.text
        issue = response.json()["issue"][0]
        assert issue["code"] == "structure"
        assert "id" in issue["diagnostics"]
        assert client.get("/Patient/dk").status_code == 404
        assert client.get("/Patient/dk2").status_code == 404

    def test_nested_duplicate_key_is_400(self, client):
        body = '{"resourceType":"Patient","id":"dn","name":[{"family":"a","family":"b"}]}'
        response = client.post("/Patient", content=body.encode(), headers=FHIR_JSON)
        assert response.status_code == 400
        assert "family" in response.json()["issue"][0]["diagnostics"]

    def test_same_key_in_two_objects_is_fine(self, client):
        response = client.post(
            "/Patient",
            content=b'{"resourceType":"Patient","id":"ok","name":[{"family":"a"},{"family":"b"}]}',
            headers=FHIR_JSON,
        )
        assert response.status_code == 201, response.text


class TestQAD1309WwwAuthenticate:
    """RFC 9110 §11.6.1: a 401 MUST carry a WWW-Authenticate challenge."""

    def test_anonymous_write_gets_a_challenge(self, client):
        from fastapi.testclient import TestClient

        anonymous = TestClient(client.app)
        response = anonymous.post("/Patient", json={"resourceType": "Patient"}, headers=FHIR_JSON)
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Bearer")

    def test_wrong_tier_gets_a_challenge(self, client):
        """The fixture client carries both keys; a write key alone is not admin."""
        from fastapi.testclient import TestClient

        from ._helpers import TEST_WRITE_KEY

        write_only = TestClient(client.app)
        write_only.headers.update({"X-Write-Key": TEST_WRITE_KEY})
        response = write_only.post(
            "/admin/key", json={"action": "add", "label": "x", "key": "k" * 40},
            headers=FHIR_JSON,
        )
        assert response.status_code == 401
        assert "www-authenticate" in response.headers
