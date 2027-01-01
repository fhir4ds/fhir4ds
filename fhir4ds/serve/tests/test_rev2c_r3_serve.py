"""Code review 2C, round 3 — the serve JSON body guard and Accept weights.

REV2C-003 a JSON write body is decoded per the JSON encoding detection
(UTF-8 / UTF-16 / UTF-32, RFC 8259 §8.1) at ONE parse whose document the
routes consume; a repeated key (§7) or a non-finite token (§6) is a 400
``structure`` whatever the encoding.
REV2C-012 the guard joins the chunks once and parses once.
REV2C-013 a ``q`` that is not a qvalue (RFC 9110 §12.4.2) weighs 0.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from fhir4ds.serve.config import ServeConfig
from fhir4ds.serve.tests._helpers import TEST_ADMIN_KEY, TEST_WRITE_KEY

from .test_writes_local import (  # noqa: F401 - fixtures
    FHIR_JSON,
    app_connection,
    client,
    publish_dir,
)

DUPLICATED = '{"resourceType":"Patient","id":"k1","id":"k2","gender":"male"}'
PLAIN = '{"resourceType":"Patient","id":"enc","gender":"female","name":[{"family":"Ünïcødé"}]}'
ENCODINGS = [
    "utf-8",
    "utf-8-sig",
    "utf-16",
    "utf-16-le",
    "utf-16-be",
    "utf-32",
    "utf-32-le",
    "utf-32-be",
]


def _encoded(text: str, encoding: str) -> bytes:
    return text.encode(encoding)


class TestRev2c003EncodingDetection:
    @pytest.mark.parametrize("encoding", ENCODINGS)
    def test_a_repeated_key_is_refused_in_every_json_encoding(self, client, encoding):
        response = client.post("/Patient", content=_encoded(DUPLICATED, encoding), headers=FHIR_JSON)
        assert response.status_code == 400, (encoding, response.text)
        issue = response.json()["issue"][0]
        assert issue["code"] == "structure" and "'id'" in issue["diagnostics"]
        assert client.get("/Patient/k1").status_code == 404
        assert client.get("/Patient/k2").status_code == 404

    @pytest.mark.parametrize("encoding", ENCODINGS)
    def test_a_valid_body_is_stored_from_every_json_encoding(self, client, encoding):
        response = client.post("/Patient", content=_encoded(PLAIN, encoding), headers=FHIR_JSON)
        assert response.status_code == 201, (encoding, response.text)
        stored = client.get("/Patient/enc").json()
        assert stored["gender"] == "female"
        assert stored["name"][0]["family"] == "Ünïcødé"

    @pytest.mark.parametrize("encoding", ["utf-16", "utf-32-le"])
    def test_a_non_finite_token_is_refused_in_every_json_encoding(self, client, encoding):
        body = '{"resourceType":"Patient","id":"n1","multipleBirthInteger":NaN}'
        response = client.post("/Patient", content=_encoded(body, encoding), headers=FHIR_JSON)
        assert response.status_code == 400, response.text
        assert response.json()["issue"][0]["code"] == "structure"
        assert client.get("/Patient/n1").status_code == 404

    def test_invalid_utf8_is_a_400_structure(self, client):
        body = b'{"resourceType":"Patient","id":"u1","name":[{"family":"\xff\xfe"}]}'
        response = client.post("/Patient", content=body, headers=FHIR_JSON)
        assert response.status_code == 400, response.text
        issue = response.json()["issue"][0]
        assert issue["code"] == "structure" and "not valid" in issue["diagnostics"]
        assert client.get("/Patient/u1").status_code == 404

    def test_malformed_json_in_utf16_is_a_400_structure(self, client):
        response = client.post("/Patient", content='{"resourceType":'.encode("utf-16"), headers=FHIR_JSON)
        assert response.status_code == 400, response.text
        assert response.json()["issue"][0]["code"] == "structure"

    def test_a_bundle_in_utf16_with_a_repeated_key_applies_nothing(self, client):
        bundle = (
            '{"resourceType":"Bundle","type":"transaction","entry":[{"request":{"method":"POST",'
            '"url":"/Patient"},"resource":{"resourceType":"Patient","id":"b16","id":"b16b"}}]}'
        )
        response = client.post("/Bundle", content=bundle.encode("utf-16"), headers=FHIR_JSON)
        assert response.status_code == 400, response.text
        assert client.get("/Patient/b16").status_code == 404
        assert client.get("/Patient/b16b").status_code == 404


class TestRev2c003RoutesConsumeTheValidatedParse:
    """Without a JSON content type the guard does not read the body; the
    route's own dependency parses it with the same hooks."""

    def test_registry_route_refuses_a_repeated_key_under_text_plain(self, client):
        client.headers.update({"X-Admin-Key": TEST_ADMIN_KEY})
        library = (
            '{"resourceType":"Library","id":"lib-dup","id":"lib-dup2","status":"active",'
            '"type":{"coding":[{"system":"http://terminology.hl7.org/CodeSystem/library-type","code":"logic-library"}]}}'
        )
        response = client.post("/Library", content=library, headers={"Content-Type": "text/plain"})
        assert response.status_code == 400, response.text
        assert "'id'" in response.json()["issue"][0]["diagnostics"]

    def test_generic_write_still_answers_415_before_reading_a_non_json_body(self, client):
        response = client.post("/Patient", content=b"<Patient/>", headers={"Content-Type": "application/xml"})
        assert response.status_code == 415
        assert response.json()["resourceType"] == "OperationOutcome"


class TestRev2c003ParseJsonBody:
    def test_detects_the_encoding_from_the_bytes(self):
        from fhir4ds.serve.parameters import parse_json_body

        for encoding in ENCODINGS:
            assert parse_json_body(_encoded(PLAIN, encoding))["id"] == "enc", encoding

    def test_blank_is_none_and_errors_are_typed(self):
        from fhir4ds.serve.errors import ServeError
        from fhir4ds.serve.parameters import parse_json_body

        assert parse_json_body(b"") is None and parse_json_body("  \n".encode("utf-16")) is None
        with pytest.raises(ServeError) as dup:
            parse_json_body(b'{"a":1,"a":2}')
        assert dup.value.status_code == 400 and dup.value.issues[0].code == "structure"
        with pytest.raises(ServeError) as const:
            parse_json_body(b'{"a":Infinity}')
        assert const.value.issues[0].code == "structure"
        with pytest.raises(ServeError) as deep:
            parse_json_body(b"[" * 2000 + b"]" * 2000)
        assert deep.value.status_code == 400


class TestRev2c012GuardJoinsOnceAndParsesOnce:
    def test_chunked_body_is_joined_before_the_parse_and_published(self):
        import asyncio

        from fhir4ds.serve.guard import GuardMiddleware
        from fhir4ds.serve.parameters import JSON_BODY_SCOPE_KEY

        chunks = [
            b'{"resourceType":"Patient","id":"sp',  # the key is split across chunks
            b'lit","id":"split2"}',
            b"",
        ]
        headers = [(b"content-type", b"application/fhir+json"), (b"x-write-key", b"k")]
        sent: list[dict] = []

        class Keys:
            def authenticate(self, key):
                return "write"

        async def run(parts: list[bytes]):
            messages = [{"type": "http.request", "body": c, "more_body": i < len(parts) - 1} for i, c in enumerate(parts)]
            parse_calls = []
            import fhir4ds.serve.guard as guard_module

            original = guard_module.parse_json_body

            def counting(raw):
                parse_calls.append(raw)
                return original(raw)

            guard_module.parse_json_body = counting
            scope = {"type": "http", "method": "POST", "path": "/Patient", "headers": headers, "state": {}}

            async def receive():
                return messages.pop(0) if messages else {"type": "http.disconnect"}

            async def send(message):
                sent.append(message)

            async def app(scope, receive, send):
                while (await receive())["type"] == "http.request":
                    pass  # the route reads the body through the guard's capped_receive
                scope["seen"] = scope["state"].get(JSON_BODY_SCOPE_KEY)
                await send({"type": "http.response.start", "status": 201, "headers": []})
                await send({"type": "http.response.body", "body": b""})

            try:
                await GuardMiddleware(app, registry=Keys(), max_request_bytes=10_000)(scope, receive, send)
            finally:
                guard_module.parse_json_body = original
            return scope, parse_calls

        loop = asyncio.new_event_loop()
        try:
            scope, calls = loop.run_until_complete(run(chunks))
        finally:
            loop.close()
        assert len(calls) == 1 and calls[0] == b"".join(chunks)  # one parse of the joined bytes
        assert sent[0]["status"] == 400  # the 400 is the guard's; nothing of the app's got through
        assert b"'id'" in sent[1]["body"]
        assert scope["seen"] is None  # nothing published for the route to consume

class TestRev2c013QValueGrammar:
    """RFC 9110 §12.4.2: ``qvalue = "0"["."0*3DIGIT] / "1"["."0*3("0")]`` —
    ``nan``/``inf``/``2`` are not weights; the range weighs 0 ("not acceptable")."""

    @pytest.mark.parametrize("bad", ["nan", "inf", "-inf", "2", "1.5", "x"])
    def test_an_invalid_q_on_the_only_json_range_is_406(self, client, bad):
        client.post("/Patient", json={"resourceType": "Patient", "id": "q1"}, headers=FHIR_JSON)
        response = client.get("/Patient/q1", headers={"Accept": f"application/fhir+json;q={bad}"})
        assert response.status_code == 406, (bad, response.text)

    @pytest.mark.parametrize("bad", ["nan", "inf"])
    def test_an_invalid_q_does_not_outrank_a_valid_range(self, client, bad):
        from fhir4ds.serve.writes import _negotiated_media_type

        assert _negotiated_media_type(f"application/json;q=0.1, application/fhir+json;q={bad}") == "application/json"
        assert _negotiated_media_type(f"*/*;q={bad}, application/fhir+json") == "application/fhir+json"

    def test_valid_weights_still_win(self, client):
        client.post("/Patient", json={"resourceType": "Patient", "id": "q2"}, headers=FHIR_JSON)
        ok = client.get("/Patient/q2", headers={"Accept": "application/fhir+json;q=0.3, application/json;q=0.9"})
        assert ok.status_code == 200 and ok.headers["content-type"].startswith("application/json")


def test_openapi_does_not_advertise_a_framework_decoded_body(tmp_path):
    """The body routes take ``Depends(parsed_json_body)``: the OpenAPI document
    no longer lists the framework's untyped ``Body`` for them (they never
    described a schema, only ``anyOf: [{}, null]``)."""
    from fhir4ds.serve.app import create_app

    app = create_app(
        ServeConfig(admin_key=TEST_ADMIN_KEY, write_key=TEST_WRITE_KEY, publish_dir=str(tmp_path / "publish"), flush_autostart=False)
    )
    TestClient(app)
    document = app.openapi()
    assert document["paths"]["/{resource_type}"]["post"] is not None
    assert "requestBody" not in document["paths"]["/{resource_type}"]["post"]
    assert json.dumps(document)  # still a serialisable document
