"""v0.0.31 Domain 13: the write surface answers the FHIR HTTP spec."""

from __future__ import annotations

from datetime import datetime
from email.utils import parsedate_to_datetime

import pytest

from fhir4ds.serve.versioning import BASE_TABLE

from ._helpers import TEST_ADMIN_KEY, TEST_WRITE_KEY, keyed_client
from .test_rehydrate import SLOT, boot, connection, restart  # noqa: F401 - fixtures
from .test_writes_local import FHIR_JSON, app_connection, client, patient, publish_dir  # noqa: F401


def _post_raw(client, text: str):
    return client.post(
        "/Patient", content=text.encode("utf-8"), headers=FHIR_JSON
    )


def test_conditional_update_with_another_id_in_the_body_is_400(client):
    """FHIR R4 http.html §3.1.0.4.3, One Match: the client id is the problem."""
    client.post("/Patient", json=patient("p2"), headers=FHIR_JSON)
    response = client.put(
        "/Patient?_id=p2", json=patient("someone-else"), headers=FHIR_JSON
    )
    assert response.status_code == 400, response.text
    assert response.json()["resourceType"] == "OperationOutcome"
    assert client.get("/Patient/someone-else").status_code == 404
    assert client.get("/Patient/p2").status_code == 200
    # A body whose id matches the match, or has none, still updates.
    matched = client.put("/Patient?_id=p2", json=patient("p2"), headers=FHIR_JSON)
    assert matched.status_code == 200, matched.text
    anonymous = client.put("/Patient?_id=p2", json=patient(), headers=FHIR_JSON)
    assert anonymous.status_code == 200, anonymous.text


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_nan_and_infinity_are_not_json(client, token):
    """RFC 8259 §6: the tokens are not permitted; FHIR JSON is RFC 8259 JSON."""
    body = '{"resourceType":"Patient","id":"nan","multipleBirthInteger":%s}' % token
    response = _post_raw(client, body)
    assert response.status_code == 400, response.text
    assert response.json()["issue"][0]["code"] == "structure"
    assert client.get("/Patient/nan").status_code == 404
    bundle = (
        '{"resourceType":"Bundle","type":"transaction","entry":[{"request":{"method":"POST",'
        '"url":"/Patient"},"resource":{"resourceType":"Patient","id":"b1",'
        '"multipleBirthInteger":%s}}]}' % token
    )
    assert _post_raw(client, bundle).status_code == 400
    assert client.get("/Patient/b1").status_code == 404
    # A float that is already non-finite (a decoded body) is refused as well.
    from fhir4ds.serve.parameters import decode_json_body
    from fhir4ds.serve.errors import ServeError

    with pytest.raises(ServeError) as info:
        decode_json_body({"resourceType": "Patient", "id": "f1", "x": float("nan")})
    assert info.value.status_code == 400


def test_a_huge_offset_is_a_client_error(client):
    response = client.get("/Patient?_offset=99999999999999999999")
    assert response.status_code == 400, response.text
    assert "_offset" in response.json()["issue"][0]["diagnostics"]
    assert client.get("/Patient?_offset=9223372036854775807").status_code == 200


@pytest.mark.parametrize("version", ["%C2%B2", "%EF%BC%92"])
def test_a_non_ascii_digit_version_id_is_400(client, version):
    client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    response = client.get(f"/Patient/p1/_history/{version}")
    assert response.status_code == 400, response.text
    assert "must be an integer" in response.json()["issue"][0]["diagnostics"]
    assert client.get("/Patient/p1/_history/1").status_code == 200


def test_deleting_an_already_deleted_resource_has_no_effect(client, app_connection):
    """FHIR R4 http.html §3.1.0.6.1: 200 with a payload or 204 without one."""
    client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    assert client.delete("/Patient/p1", headers=FHIR_JSON).status_code == 204
    again = client.delete("/Patient/p1", headers=FHIR_JSON)
    assert again.status_code == 204
    # no new version was appended
    assert len(client.get("/Patient/p1/_history").json()["entry"]) == 2
    assert client.delete("/Patient/never-there", headers=FHIR_JSON).status_code == 404


def _http_date(value: str) -> datetime:
    return parsedate_to_datetime(value)


def test_every_resource_response_carries_last_modified(client):
    created = client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    assert created.status_code == 201
    last_modified = created.headers["Last-Modified"]
    updated = _http_date(last_modified)
    stored = created.json()["meta"]["lastUpdated"]
    assert abs((updated - datetime.fromisoformat(stored.replace("Z", "+00:00"))).total_seconds()) < 1
    read = client.get("/Patient/p1")
    assert read.headers["Last-Modified"] == last_modified
    updated_response = client.put("/Patient/p1", json=patient("p1", "Jones"), headers=FHIR_JSON)
    assert "Last-Modified" in updated_response.headers
    assert updated_response.headers["Last-Modified"] >= last_modified


def test_head_is_get_without_a_body(client):
    created = client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    head = client.head("/Patient/p1")
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["ETag"] == client.get("/Patient/p1").headers["ETag"]
    assert "Last-Modified" in head.headers
    assert client.head("/Patient/absent").status_code == 404
    health = client.head("/health")
    assert health.status_code == 200 and health.content == b""


def test_a_part_that_carries_one_row_twice_restores_it_once(connection, tmp_path):
    """QA-D13-010: the NOT EXISTS looked at the base table only."""
    import duckdb

    first = boot(connection, tmp_path)
    assert first.post("/Slot", json=SLOT).status_code == 201
    assert first.post("/admin/flush").status_code == 200
    part = sorted((tmp_path / "resources").rglob("part-*.parquet"))[0]
    doubled = part.parent / "part-doubled.parquet"
    scratch = duckdb.connect()
    scratch.execute(
        f"COPY (SELECT * FROM read_parquet('{part}') UNION ALL SELECT * FROM read_parquet('{part}')) "
        f"TO '{doubled}' (FORMAT PARQUET)"
    )
    part.unlink()
    scratch.close()

    second = restart(connection, tmp_path)

    dupes = connection.execute(
        f"SELECT _seq, count(*) c FROM {BASE_TABLE} GROUP BY _seq HAVING c > 1"
    ).fetchall()
    assert dupes == [], f"double-inserted versions: {dupes}"
    history = second.get("/Slot/slot-1/_history").json()["entry"]
    assert len(history) == 1


@pytest.mark.parametrize("meta", ['"x"', "1", "true", "[]", "null"])
def test_a_non_object_meta_is_a_client_error(client, meta):
    """FHIR R4 json.html §2.6: a complex element is a JSON object, never a
    scalar, an array or null (CR2-P-001: it used to answer 500)."""
    for method, path in (("post", "/Patient"), ("put", "/Patient/m1")):
        body = '{"resourceType":"Patient","id":"m1","meta":%s}' % meta
        response = getattr(client, method)(path, content=body.encode("utf-8"), headers=FHIR_JSON)
        assert response.status_code == 400, response.text
        outcome = response.json()
        assert outcome["resourceType"] == "OperationOutcome"
        assert outcome["issue"][0]["expression"] == ["meta"]
        assert outcome["issue"][0]["code"] == "value"
    assert client.get("/Patient/m1").status_code == 404


def test_an_object_meta_keeps_the_client_tags(client):
    body = '{"resourceType":"Patient","id":"m2","meta":{"tag":[{"system":"s","code":"t"}]}}'
    response = client.post(
        "/Patient", content=body.encode("utf-8"), headers=FHIR_JSON
    )
    assert response.status_code == 201, response.text
    stored = client.get("/Patient/m2").json()["meta"]
    assert stored["tag"] == [{"system": "s", "code": "t"}]
    assert stored["versionId"] == "1"
