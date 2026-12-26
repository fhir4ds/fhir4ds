"""The measure API tests must not bind a fixed port (FHIR4-196, PR B).

The defect was environmental, not logical: under ``pytest -n auto`` two
workers both bound fixed port 18891 and the loser died at fixture setup with
``OSError: [Errno 98] Address already in use`` (CI sweep shard 6, four times
on 2026-12-25/26). A same-process rerun can never reproduce the race
deterministically, so the committed regression is the source-shape guard
below (red on the pre-fix module: it declared ``PORT = 18891`` and fed it to
``create_server``), plus a functional proof that the port-0 choice binds two
servers side by side. The live collision was demonstrated before the fix by
running the test module in two concurrent pytest processes: the loser failed
with exactly the CI signature.
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

from fhir4ds.devserver.api import create_server

MODULE = Path(__file__).resolve().parent / "test_api_measures.py"


def test_the_measure_api_tests_bind_a_free_port_not_a_fixed_one():
    source = MODULE.read_text(encoding="utf-8")
    assert "PORT = 0" in source, "the module must let the OS assign the port"
    assert "port=PORT" in source and "18891" not in source, (
        "no fixed port may reach create_server: two pytest -n auto workers "
        "collided on it in CI"
    )
    assert "srv.server_address[1]" in source, (
        "every call must read the port the server actually bound"
    )


def test_two_port_zero_servers_bind_side_by_side(tmp_path):
    """What the fixed port could not do: two instances bind simultaneously."""
    servers = []
    try:
        for _ in range(2):
            watcher = SimpleNamespace(_cfg=SimpleNamespace(root=tmp_path))
            srv = create_server(SimpleNamespace(), watcher, port=0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            servers.append(srv)
        ports = [srv.server_address[1] for srv in servers]
        assert all(ports) and len(set(ports)) == 2
    finally:
        for srv in servers:
            srv.shutdown()
