"""Write-route containment regression tests (code review 2C, round 3).

REV2C-001 a NUL byte in a request path is a typed escape, never a raw
``ValueError`` out of ``Path.resolve``.
REV2C-002 EVERY write route resolves its target through ``sandbox`` before
writing (absolute, ``..``, symlink and NUL forms) and lands atomically.
REV2C-011 the ``Host`` allow-list follows the bound address.
REV2C-015 an atomic rewrite keeps the file's mode.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fhir4ds.devserver.api import _Handler, create_server
from fhir4ds.devserver.config import load_config
from fhir4ds.devserver.discovery import scan_workspace
from fhir4ds.devserver.kernel import KernelManager
from fhir4ds.devserver.sandbox import (
    PathEscapeError,
    atomic_write_text,
    resolve_inside,
    resolve_write_target,
)
from fhir4ds.devserver.tests.test_api_measures import CQL, VS, call
from fhir4ds.devserver.tests.test_security_boundary import RawResponse, raw_request
from fhir4ds.devserver.watcher import EventBus, Watcher

MEASURE = {
    "resourceType": "Measure",
    "id": "M",
    "name": "M",
    "status": "draft",
    "scoring": {
        "coding": [{"system": "http://terminology.hl7.org/CodeSystem/measure-scoring", "code": "proportion"}]
    },
    "library": ["http://example.com/Demo"],
    "group": [{"population": [{"code": "initial-population", "criteria": "InIp"}]}],
}
PATIENT = {"resourceType": "Patient", "id": "p1", "gender": "male"}
OBSERVATION = {
    "resourceType": "Observation",
    "id": "o1",
    "status": "final",
    "code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
    "subject": {"reference": "Patient/p1"},
}
NDJSON = json.dumps(PATIENT) + "\n" + json.dumps(OBSERVATION) + "\n"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    ws = tmp_path_factory.mktemp("ws-writes")
    for d in ("cql", "valuesets", "data", "Measure", "out"):
        (ws / d).mkdir()
    (ws / "cql" / "Demo.cql").write_text(CQL)
    (ws / "valuesets" / "bp.json").write_text(json.dumps(VS))
    (ws / "Measure" / "M.json").write_text(json.dumps(MEASURE))
    (ws / "data" / "patients.ndjson").write_text(NDJSON)
    cfg = load_config(str(ws))
    srv = create_server(KernelManager(scan_workspace(cfg)), Watcher(cfg, EventBus()), port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.2)
    yield srv, ws
    srv.shutdown()


def _port(server) -> int:
    return server[0].server_address[1]


def _get(port: int, target: str) -> RawResponse:
    return raw_request(port, f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n")


def _post(port: int, target: str, body: str) -> RawResponse:
    return raw_request(
        port,
        f"POST {target} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body.encode())}\r\n"
        "Connection: close\r\n\r\n" + body,
    )


def _no_temp_files(directory: Path) -> bool:
    return not any(directory.rglob(".*.tmp"))


# --- REV2C-001: a NUL byte is a typed escape ----------------------------------


def test_resolve_inside_refuses_a_nul_byte_and_non_text(tmp_path):
    root = tmp_path.resolve()
    (root / "ok.txt").write_text("x")
    for bad in (root / "ok.txt\x00", root / "a\x00b"):
        with pytest.raises(PathEscapeError) as info:
            resolve_inside([root], bad)
        assert info.value.__cause__ is None  # refused before Path.resolve: no raw ValueError
        assert info.value.candidate == bad
    assert resolve_inside([root], root / "ok.txt") == root / "ok.txt"


def test_baseline_raw_and_delete_answer_an_envelope_for_a_nul_path(server):
    port = _port(server)
    raw = _get(port, "/api/measure/baseline/raw?path=%00")
    assert raw.status == 200 and raw.json()["ok"] is False  # an envelope, not an empty reply
    delete = _post(port, "/api/measure/baseline/delete", json.dumps({"path": "a\u0000b"}))
    assert delete.status == 200 and delete.json()["ok"] is False


# --- REV2C-002: one write route, one containment check ------------------------


def test_package_save_keeps_the_zip_in_the_chosen_folder(server, tmp_path):
    srv, ws = server
    outside = tmp_path / "outside-pkg"
    outside.mkdir()
    forms = ("../escape.zip", str(outside / "abs.zip"), "sub/../../escape.zip", "nul\x00.zip")
    for filename in forms:
        d = call(srv, "/api/package/save", {"measure": "M", "folder": str(ws / "out"), "filename": filename})
        assert d["ok"] is False, (filename, d)
        assert "write failed" in d["diagnostics"][0]["message"]
    assert not (ws / "escape.zip").exists() and not (outside / "abs.zip").exists()
    assert not list((ws / "out").glob("*.zip"))
    ok = call(srv, "/api/package/save", {"measure": "M", "folder": str(ws / "out")})
    assert ok["ok"] is True, ok
    written = Path(ok["path"])
    assert written.parent == (ws / "out").resolve() and written.name == "M-package.zip"
    assert written.read_bytes()[:2] == b"PK"


def test_patient_save_refuses_an_id_that_is_not_a_fhir_id(server, tmp_path):
    srv, ws = server
    outside = tmp_path / "Patient-outside"
    for pid in ("..", "../../Patient-outside", str(outside), "a/b", "p\x001"):
        d = call(srv, "/api/patient/save", {"resource": {**PATIENT, "id": pid}})
        assert d["ok"] is False, (pid, d)
        assert "FHIR id pattern" in d["diagnostics"][0]["message"]
    assert not outside.exists() and not (ws / "outside").exists()
    assert (ws / "data" / "patients.ndjson").read_text() == NDJSON  # nothing rewritten


def test_patient_save_does_not_follow_a_symlink_out_of_the_workspace(server, tmp_path):
    srv, ws = server
    secret = tmp_path / "secret-patient.json"
    secret.write_text(json.dumps(PATIENT))
    folder = ws / "Patient" / "p1"
    folder.mkdir(parents=True)
    os.symlink(secret, folder / "p1.json")
    try:
        d = call(srv, "/api/patient/save", {"resource": {**PATIENT, "gender": "female"}})
        assert d["ok"] is False and "escapes" in d["diagnostics"][0]["message"]
        assert json.loads(secret.read_text())["gender"] == "male"
    finally:
        (folder / "p1.json").unlink()
        folder.rmdir()
        (ws / "Patient").rmdir()


def _escape_forms(ws: Path, tmp_path: Path) -> list[tuple[str, Path]]:
    """(dataset_path form, the file that must survive untouched): an absolute
    path outside, ``..`` out of the data dir, a symlink to an outside file,
    and a NUL byte."""
    outside = tmp_path / "outside.ndjson"
    outside.write_text(json.dumps(PATIENT) + "\n")
    (ws / "data" / "link.ndjson").symlink_to(outside)
    return [
        (str(outside), outside),
        (str(ws / "data" / ".." / "valuesets" / "bp.json"), ws / "valuesets" / "bp.json"),
        (str(ws / "data" / "link.ndjson"), outside),
        (str(ws / "data" / "nul\x00.ndjson"), outside),
    ]


def test_resource_save_append_is_contained(server, tmp_path):
    srv, ws = server
    for dataset_path, survivor in _escape_forms(ws, tmp_path):
        before = survivor.read_bytes()
        d = call(srv, "/api/resource/save", {"resource": PATIENT, "dataset_path": dataset_path})
        assert d["ok"] is False, (dataset_path, d)
        assert "inside a workspace data dir" in d["diagnostics"][0]["message"]
        assert survivor.read_bytes() == before
    (ws / "data" / "link.ndjson").unlink()
    ok = call(srv, "/api/resource/save", {"resource": PATIENT, "dataset_path": str(ws / "data" / "new.ndjson")})
    assert ok["ok"] is True and ok["appended"] is True, ok
    assert [json.loads(line)["id"] for line in (ws / "data" / "new.ndjson").read_text().splitlines()] == ["p1"]
    assert _no_temp_files(ws / "data")
    (ws / "data" / "new.ndjson").unlink()


def test_resource_save_replace_is_contained(server):
    srv, ws = server
    for rid in ("..", "../evil", "/etc/passwd", "p\x001"):
        d = call(srv, "/api/resource/save", {"resource": {**PATIENT, "id": rid}, "replace": True})
        assert d["ok"] is False, (rid, d)
        assert "FHIR id pattern" in d["diagnostics"][0]["message"]
    # the subject reference names a folder too
    d = call(
        srv,
        "/api/resource/save",
        {"resource": {**OBSERVATION, "subject": {"reference": "Patient/../outside"}}, "replace": True},
    )
    assert d["ok"] is False and "FHIR id pattern" in d["diagnostics"][0]["message"]
    # the ndjson monolith rewrite stays inside, under the file lock, atomically
    ok = call(srv, "/api/resource/save", {"resource": {**PATIENT, "gender": "female"}, "replace": True})
    assert ok["ok"] is True and ok["replaced"] is True, ok
    lines = [json.loads(line) for line in (ws / "data" / "patients.ndjson").read_text().splitlines()]
    assert lines[0]["gender"] == "female" and lines[1]["id"] == "o1"
    assert _no_temp_files(ws / "data")


class _FakeEndpoint:
    def expand(self, url):
        return [SimpleNamespace(system="http://loinc.org", code="8480-6", display="BP")]


def test_terminology_import_writes_inside_through_the_atomic_helper(server, monkeypatch):
    srv, ws = server
    monkeypatch.setattr(_Handler, "_terminology_endpoint", lambda self: _FakeEndpoint())
    ok = call(srv, "/api/terminology/import", {"url": "http://example.com/vs/Imported", "name": "Imported"})
    assert ok["ok"] is True, ok
    written = Path(ok["path"])
    assert written.parent == (ws / "valuesets").resolve()
    assert json.loads(written.read_text())["_origin"]["code_count"] == 1
    assert stat.S_IMODE(written.stat().st_mode) != 0o600  # not mkstemp's private mode
    assert _no_temp_files(ws / "valuesets")


def test_baseline_save_is_contained_and_atomic(server):
    srv, _ = server
    m = call(
        srv,
        "/api/measure/scaffold",
        {
            "library": "Demo",
            "mapping": [{"define": "InIp", "code": "initial-population"}],
            "scoring": "proportion",
            "measure_name": "Contained",
        },
    )
    assert m["ok"] is True, m
    probe = call(srv, "/api/measure/baseline/save", {"library": "Demo", "measure": m["measure"], "name": "ProbeR3"})
    assert probe["ok"] is True and probe["name"] == "ProbeR3.baseline.v1.json", probe
    expected = Path(probe["path"]).parent
    landed = Path(probe["path"])
    assert stat.S_IMODE(landed.stat().st_mode) != 0o600 and _no_temp_files(expected)
    # a dangling symlink under the next free name is refused: the write
    # would otherwise create the file at the symlink's target
    dangling = expected / "DanglingR3.baseline.v1.json"
    dangling.symlink_to("/nonexistent-r3/escape.json")
    try:
        d = call(
            srv, "/api/measure/baseline/save", {"library": "Demo", "measure": m["measure"], "name": "DanglingR3"}
        )
        assert d["ok"] is False and "write failed" in d["diagnostics"][0]["message"], d
        assert not Path("/nonexistent-r3/escape.json").exists()
        assert dangling.is_symlink()
    finally:
        dangling.unlink()


# --- REV2C-011: the Host allow-list follows the bind ---------------------------


def test_host_allow_list_follows_the_bound_address():
    handler = _Handler.__new__(_Handler)
    handler.server = SimpleNamespace(server_address=("192.168.1.20", 8765))
    trusted = handler._host_is_trusted
    for name in ("192.168.1.20", "127.0.0.1", "localhost", "::1"):
        assert trusted(name), name
    for name in ("0.0.0.0", "attacker.example", "192.168.1.21", "localhost.evil"):
        assert not trusted(name), name
    handler.server = SimpleNamespace(server_address=("0.0.0.0", 8765))
    assert trusted("10.0.0.9") and trusted("::1")
    assert not trusted("attacker.example")


def test_a_non_loopback_bind_accepts_its_own_host(tmp_path):
    ws = tmp_path / "ws"
    (ws / "cql").mkdir(parents=True)
    (ws / "cql" / "A.cql").write_text("library A\ndefine X: 1\n")
    cfg = load_config(str(ws))
    srv = create_server(KernelManager(scan_workspace(cfg)), Watcher(cfg, EventBus()), host="127.0.0.2", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        time.sleep(0.2)
        port = srv.server_address[1]

        def get(host: str) -> RawResponse:
            with socket.create_connection(("127.0.0.2", port), timeout=10) as sock:
                sock.sendall(f"GET /health HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                chunks = []
                while chunk := sock.recv(65536):
                    chunks.append(chunk)
                return RawResponse(b"".join(chunks))

        assert get(f"127.0.0.2:{port}").status == 200  # the bound address
        assert get(f"127.0.0.1:{port}").status == 200  # still a loopback name
        assert get(f"attacker.example:{port}").status == 403
        assert get(f"127.0.0.1:{port}").json()["ok"] is True
    finally:
        srv.shutdown()


# --- REV2C-015: mode + directory fsync ------------------------------------------


def test_atomic_write_keeps_the_mode_of_an_existing_file(tmp_path):
    target = tmp_path / "valueset.json"
    target.write_text("{}")
    os.chmod(target, 0o644)
    atomic_write_text(target, '{"a": 1}\n')
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert target.read_text() == '{"a": 1}\n'
    os.chmod(target, 0o600)
    atomic_write_text(target, "{}\n")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == [target.name]


def test_atomic_write_gives_a_new_file_the_open_mode(tmp_path):
    umask = os.umask(0)
    os.umask(umask)
    target = tmp_path / "fresh.json"
    atomic_write_text(target, "{}\n")
    assert stat.S_IMODE(target.stat().st_mode) == 0o666 & ~umask


def test_resolve_write_target_shapes(tmp_path):
    root = tmp_path.resolve()
    (root / "sub").mkdir()
    (root / "sub" / "existing.txt").write_text("x")
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir(exist_ok=True)
    assert resolve_write_target([root], root / "sub" / "new.txt") == root / "sub" / "new.txt"
    assert resolve_write_target([root], root / "sub" / "existing.txt") == root / "sub" / "existing.txt"
    for bad in (
        root / ".." / outside.name / "x.txt",
        outside / "x.txt",
        root / "sub" / ".." / ".." / outside.name / "x.txt",
        root / "sub" / "missing-dir" / "x.txt",
        root / "a\x00b",
        root / "sub" / "..",
    ):
        with pytest.raises((PathEscapeError, OSError)):
            resolve_write_target([root], bad)
    (root / "dangling.txt").symlink_to(outside / "nope.txt")
    with pytest.raises(FileNotFoundError):  # an append must not create the symlink's target
        resolve_write_target([root], root / "dangling.txt")
    assert [p.name for p in outside.iterdir()] == []
