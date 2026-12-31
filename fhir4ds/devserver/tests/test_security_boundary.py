"""Trust-boundary regression tests for the dev server (release v0.0.33 QA, Domain 20).

QA-D20-001/003/015 path containment, QA-D20-004 Host/Origin, QA-D20-005
concurrent valueset edits. Raw sockets: no client-side path normalisation,
and full control over ``Host``/``Origin``.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest

from fhir4ds.devserver.api import create_server
from fhir4ds.devserver.config import load_config
from fhir4ds.devserver.discovery import scan_workspace
from fhir4ds.devserver.kernel import KernelManager
from fhir4ds.devserver.watcher import EventBus, Watcher

CQL = "library Boundary\ndefine A: 1\n"
VS_URL = "http://example.com/vs-boundary"


def _valueset(codes: list[str]) -> dict:
    return {
        "resourceType": "ValueSet",
        "id": "vs-boundary",
        "url": VS_URL,
        "compose": {
            "include": [
                {
                    "system": "http://loinc.org",
                    "concept": [{"code": c, "display": c.upper()} for c in codes],
                }
            ]
        },
    }


class RawResponse:
    def __init__(self, raw: bytes) -> None:
        head, _, self.body = raw.partition(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        self.status = int(lines[0].split()[1])
        self.headers = dict(
            (k.strip().lower(), v.strip())
            for k, v in (line.split(":", 1) for line in lines[1:])
        )

    def json(self) -> dict:
        return json.loads(self.body)


def raw_request(port: int, request: str, timeout: float = 30.0) -> RawResponse:
    """Send one pre-built request line set verbatim and read the whole reply."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(request.encode())
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            head = b"".join(chunks)
            if b"\r\n\r\n" in head:
                head_part, _, body = head.partition(b"\r\n\r\n")
                resp = RawResponse(head)
                if "content-length" in resp.headers:
                    if len(body) >= int(resp.headers["content-length"]):
                        break
                elif not chunk:
                    break
        return RawResponse(b"".join(chunks))


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    ws = tmp_path_factory.mktemp("ws-boundary")
    (ws / "cql").mkdir()
    (ws / "cql" / "Boundary.cql").write_text(CQL)
    (ws / "valuesets").mkdir()
    (ws / "valuesets" / "vs.json").write_text(json.dumps(_valueset(["8480-6"])))
    cfg = load_config(ws)
    srv = create_server(KernelManager(scan_workspace(cfg)), Watcher(cfg, EventBus()), port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.2)
    yield srv, ws
    srv.shutdown()


def _port(server) -> int:
    return server[0].server_address[1]


def _host(port: int) -> str:
    return f"127.0.0.1:{port}"


def _get(port: int, target: str, host: str | None = None, origin: str | None = None) -> RawResponse:
    host = host or _host(port)
    extra = f"Origin: {origin}\r\n" if origin is not None else ""
    return raw_request(
        port, f"GET {target} HTTP/1.1\r\nHost: {host}\r\n{extra}Connection: close\r\n\r\n"
    )


def _post(
    port: int,
    target: str,
    body: str,
    host: str | None = None,
    origin: str | None = None,
    content_type: str = "application/json",
) -> RawResponse:
    host = host or _host(port)
    extra = f"Origin: {origin}\r\n" if origin is not None else ""
    return raw_request(
        port,
        f"POST {target} HTTP/1.1\r\nHost: {host}\r\n{extra}"
        f"Content-Type: {content_type}\r\nContent-Length: {len(body.encode())}\r\n"
        "Connection: close\r\n\r\n" + body,
    )


# --- QA-D20-001: static root containment ------------------------------------


def test_cleanroom_absolute_path_is_not_served(server):
    """/cleanroom//<absolute> must be 404, never the file's bytes."""
    port = _port(server)
    for target in ("/cleanroom//etc/hostname", "/cleanroom///etc/hostname", "/cleanroom//proc/self/environ"):
        resp = _get(port, target)
        assert resp.status == 404, (target, resp.status)
        assert b"127.0.0.1" not in resp.body  # /etc/hostname content
        assert b"PATH=" not in resp.body  # /proc/self/environ content
        assert resp.json()["ok"] is False


def test_cleanroom_file_outside_the_static_root_is_404(server, tmp_path):
    port = _port(server)
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE-STATIC-ROOT")
    resp = _get(port, f"/cleanroom//{outside}")
    assert resp.status == 404 and b"OUTSIDE-STATIC-ROOT" not in resp.body


@pytest.mark.parametrize(
    "target",
    [
        "/cleanroom/../../pyproject.toml",
        "/cleanroom/%2e%2e/%2e%2e/pyproject.toml",
        "/cleanroom/..%2f..%2fpyproject.toml",
        "/cleanroom/..\\..\\etc\\passwd",  # Windows separators stay one filename
        "/cleanroom/C:\\Windows\\win.ini",
        "/cleanroom//C:/Windows/win.ini",
        "/cleanroom/....//....//etc/passwd",
        "/cleanroom/%2fetc%2fpasswd",
        "/assets//etc/hostname",
        "/legacy/assets/..%5c..%5c..%5capi.py",
    ],
)
def test_static_traversal_forms_are_404(server, target):
    resp = _get(_port(server), target)
    assert resp.status == 404, target
    assert b"[project]" not in resp.body and b"root:x:" not in resp.body


def test_static_symlink_leaving_the_root_is_not_served(server, tmp_path, monkeypatch):
    from fhir4ds.devserver import api as api_module

    root = tmp_path / "ui"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<div id='root'>ui</div>")
    (root / "assets" / "ok.js").write_text("console.log('ok')")
    secret = tmp_path / "secret.js"
    secret.write_text("SECRET-VIA-SYMLINK")
    os.symlink(secret, root / "assets" / "link.js")
    monkeypatch.setenv("FHIR4DS_CLEANROOM_ROOT", str(root))
    try:
        port = _port(server)
        assert b"console.log" in _get(port, "/assets/ok.js").body
        assert b"<div id='root'>ui</div>" in _get(port, "/cleanroom/index.html").body
        resp = _get(port, "/assets/link.js")
        assert resp.status == 404 and b"SECRET-VIA-SYMLINK" not in resp.body
    finally:
        monkeypatch.delenv("FHIR4DS_CLEANROOM_ROOT")


# --- QA-D20-003: baseline/raw containment -----------------------------------


def test_baseline_raw_serves_only_the_workspace_expected_dir(server, tmp_path):
    port = _port(server)
    ws = server[1]
    expected = ws / "measures" / "expected"
    expected.mkdir(parents=True)
    (expected / "M.baseline.v1.json").write_text(json.dumps({"wrapper": "INSIDE"}))
    outside = tmp_path / "outside" / "expected"
    outside.mkdir(parents=True)
    (outside / "secret.json").write_text(json.dumps({"wrapper": "OUTSIDE-D20-TOKEN"}))

    ok = _get(port, f"/api/measure/baseline/raw?path={expected / 'M.baseline.v1.json'}")
    assert ok.status == 200 and ok.json()["ok"] is True
    assert ok.json()["wrapper"] == {"wrapper": "INSIDE"}

    leaked = _get(port, f"/api/measure/baseline/raw?path={outside / 'secret.json'}")
    assert leaked.status == 200 and leaked.json()["ok"] is False
    assert "OUTSIDE-D20-TOKEN" not in leaked.body.decode()
    # `..` back into the workspace from the expected dir is refused as well
    dotdot = _get(port, f"/api/measure/baseline/raw?path={expected / '..' / 'valuesets' / 'vs.json'}")
    assert dotdot.json()["ok"] is False

    # the delete route shares the guard: the outside file survives
    refused = _post(
        port, "/api/measure/baseline/delete", json.dumps({"path": str(outside / "secret.json")})
    )
    assert refused.json()["ok"] is False
    assert (outside / "secret.json").exists()
    deleted = _post(
        port, "/api/measure/baseline/delete", json.dumps({"path": str(expected / "M.baseline.v1.json")})
    )
    assert deleted.json()["ok"] is True and not (expected / "M.baseline.v1.json").exists()


# --- QA-D20-004: Host allow-list + same-Origin ------------------------------


def test_foreign_host_is_refused_on_reads(server):
    port = _port(server)
    for host in (f"attacker.example:{port}", "attacker.example", "127.0.0.1.evil.example"):
        resp = _get(port, "/api/fs/browse?path=/home", host=host)
        assert resp.status == 403, host
        assert resp.json()["diagnostics"][0]["code"] == "FORBIDDEN"
    missing = raw_request(port, "GET /health HTTP/1.1\r\nConnection: close\r\n\r\n")
    assert missing.status == 403


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_loopback_host_is_accepted(server, host):
    port = _port(server)
    resp = _get(port, "/health", host=f"{host}:{port}")
    assert resp.status == 200 and resp.json()["status"] == "ok"


def test_cross_site_origin_cannot_mutate(server):
    port = _port(server)
    before = _get(port, "/health").json()["kernel_id"]
    for origin in (
        "http://attacker.example",
        "https://attacker.example",
        f"http://attacker.example:{port}",
        "null",
    ):
        resp = _post(
            port, "/api/kernel/restart", '{"a":"=b"}',
            origin=origin, content_type="text/plain",
        )
        assert resp.status == 403, origin
        assert resp.json()["diagnostics"][0]["code"] == "FORBIDDEN"
    assert _get(port, "/health").json()["kernel_id"] == before  # nothing mutated


def test_same_origin_and_originless_posts_still_work(server):
    port = _port(server)
    same = _post(port, "/api/parse", json.dumps({"text": CQL}), origin=f"http://127.0.0.1:{port}")
    assert same.status == 200 and b"Boundary" in same.body
    by_name = _post(
        port, "/api/parse", json.dumps({"text": CQL}),
        host=f"localhost:{port}", origin=f"http://localhost:{port}",
    )
    assert by_name.status == 200
    # same Host allow-list, but a DIFFERENT loopback name is still cross-origin
    mixed = _post(port, "/api/parse", json.dumps({"text": CQL}), origin=f"http://localhost:{port}")
    assert mixed.status == 403
    plain = _post(port, "/api/parse", json.dumps({"text": CQL}))
    assert plain.status == 200


# --- QA-D20-005: concurrent valueset edits ----------------------------------


def test_concurrent_valueset_edits_all_land(server):
    """12 threads add one distinct concept each; before the fix 2 ok:true
    writes were lost and 5 reads hit a truncated file."""
    port = _port(server)
    ws = server[1]
    vs_path = ws / "valuesets" / "vs.json"
    vs_path.write_text(json.dumps(_valueset(["8480-6"])))
    server[0].watcher.snapshot = scan_workspace(server[0].watcher._cfg)

    def edit(code: str, results: list[tuple[str, bool, str]]) -> None:
        body = json.dumps(
            {"path": str(vs_path), "edit": {"action": "add", "system": "http://loinc.org", "code": code}}
        )
        try:
            resp = _post(port, "/api/valueset/edit", body)
            payload = resp.json()
            results.append((code, bool(payload.get("ok")), json.dumps(payload.get("diagnostics"))))
        except Exception as exc:  # surfaced through the assertion below
            results.append((code, False, repr(exc)))

    while _get(port, f"/api/valueset?path={vs_path}").json()["ok"] is not True:
        time.sleep(0.05)  # the watcher has re-discovered the rewritten file
    results: list[tuple[str, bool, str]] = []
    threads = [threading.Thread(target=edit, args=(f"c{i}", results)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert [r[1] for r in results] == [True] * 12, results
    on_disk = json.loads(vs_path.read_text())
    codes = {c["code"] for c in on_disk["compose"]["include"][0]["concept"]}
    assert {f"c{i}" for i in range(12)} <= codes
    assert not [p.name for p in vs_path.parent.iterdir() if p.name.endswith(".tmp")]


def test_concurrent_reads_never_see_a_truncated_file(server):
    port = _port(server)
    ws = server[1]
    vs_path = ws / "valuesets" / "vs.json"
    server[0].watcher.snapshot = scan_workspace(server[0].watcher._cfg)
    failures: list[str] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            payload = _get(port, f"/api/valueset?path={vs_path}").json()
            if not payload.get("ok"):
                failures.append(json.dumps(payload.get("diagnostics")))

    readers = [threading.Thread(target=reader) for _ in range(4)]
    for t in readers:
        t.start()
    try:
        for i in range(20):
            body = json.dumps(
                {"path": str(vs_path), "edit": {"action": "add", "system": "http://loinc.org", "code": f"r{i}"}}
            )
            assert _post(port, "/api/valueset/edit", body).json()["ok"] is True
    finally:
        stop.set()
        for t in readers:
            t.join(timeout=60)
    assert failures == []


# --- QA-D20-015: workspace symlinks ------------------------------------------


def test_workspace_symlinks_leaving_the_root_are_not_content(server, tmp_path):
    port = _port(server)
    ws = server[1]
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "outside.json").write_text(json.dumps(_valueset(["out-1"])))
    (ws / "Library").mkdir(exist_ok=True)
    os.symlink(Path("/etc/passwd"), ws / "Library" / "EscapeLib.cql")
    os.symlink(outside_dir / "outside.json", ws / "valuesets" / "Link.json")
    server[0].watcher.snapshot = scan_workspace(server[0].watcher._cfg)
    snap = server[0].watcher.snapshot
    assert "EscapeLib" not in [lib.name for lib in snap.libraries]
    assert str(ws / "valuesets" / "Link.json") not in [str(p) for p in snap.valuesets]

    lib = _get(port, "/api/libraries/EscapeLib").json()
    assert lib["ok"] is False and "root:x:" not in json.dumps(lib)

    # A symlink present in a snapshot (planted after discovery) is refused by
    # the file-serving routes themselves.
    forced = scan_workspace(server[0].watcher._cfg)
    forced.valuesets.append(ws / "valuesets" / "Link.json")
    server[0].watcher.snapshot = forced
    read = _get(port, f"/api/valueset?path={ws / 'valuesets' / 'Link.json'}").json()
    assert read["ok"] is False
    body = json.dumps(
        {"path": str(ws / "valuesets" / "Link.json"),
         "edit": {"action": "add", "system": "http://loinc.org", "code": "through-link"}}
    )
    assert _post(port, "/api/valueset/edit", body).json()["ok"] is False
    assert "through-link" not in (outside_dir / "outside.json").read_text()
    server[0].watcher.snapshot = scan_workspace(server[0].watcher._cfg)
