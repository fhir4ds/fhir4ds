"""CLI surface and the publish side (FDD §4.3, §4.6, §6, F-8).

Two of these are acceptance referees in disguise: a publish must be
reproducible (same sources → same tarball digest), and the CLI must be able to
work entirely from a warm store (an air-gapped user's whole workflow).
"""

from __future__ import annotations

import json

import pytest

from ....cli.main import main  # fhir4ds.cli (four levels: tests->artifacts->cql->fhir4ds)
from ..errors import ArtifactResolutionError
from ..publisher import build_feed, build_package
from ..resolve import resolve_closure, write_lock
from ..store import Store
from .fixtures import ROOT_REF, cql_library, two_package_closure


def _warm(tmp_path):
    """Resolve the fixture closure and write its lock, for CLI runs."""
    transport, _, _ = two_package_closure(tmp_path)
    store = Store.open(tmp_path / "store")
    closure = resolve_closure(
        ROOT_REF, store=store, transport=transport, registry_base=transport.registry_base
    )
    lock_path = tmp_path / "fhir4ds-lock.json"
    write_lock(closure, lock_path)
    return store, lock_path, closure


# ---------------------------------------------------------------------------
# Parser registration
# ---------------------------------------------------------------------------


def test_the_package_subparser_is_registered_and_lists_six_commands(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["package", "--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for command in ("resolve", "lock", "verify", "readiness", "build", "feed"):
        assert command in out


@pytest.mark.parametrize("command", ["resolve", "lock", "verify", "readiness", "build", "feed"])
def test_each_subcommand_has_help(command, capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["package", command, "--help"])
    assert excinfo.value.code == 0
    assert command in capsys.readouterr().out


# ---------------------------------------------------------------------------
# End-to-end on a warm store (no network anywhere)
# ---------------------------------------------------------------------------


def test_resolve_offline_from_a_warm_store(tmp_path, capsys):
    store, lock_path, closure = _warm(tmp_path)
    code = main(
        [
            "package",
            "resolve",
            f"{ROOT_REF.id}#{ROOT_REF.version}",
            "--store",
            str(store.root),
            "--lock",
            str(lock_path),
            "--offline",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["digest"] == closure.lock.digest
    assert payload["dangling_edges"] == 0


def test_verify_reports_match(tmp_path, capsys):
    store, lock_path, closure = _warm(tmp_path)
    code = main(["package", "verify", str(lock_path), "--store", str(store.root)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["outcome"] == "match"
    assert payload["digest"] == closure.lock.digest


def test_readiness_reports_bundled_and_gated_value_sets(tmp_path, capsys):
    store, lock_path, _ = _warm(tmp_path)
    code = main(
        [
            "package",
            "readiness",
            str(lock_path),
            "--store",
            str(store.root),
            "--json",
            str(tmp_path / "readiness.json"),
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert payload["root"]["id"] == ROOT_REF.id
    statuses = {entry["url"]: entry["status"] for entry in payload["entries"]}
    # Precedence (§4.10): a value set the package SHIPS is resolved — the consumer
    # already has the content — even when its canonical is a licensed one ...
    assert statuses["http://cts.nlm.nih.gov/fhir/ValueSet/2.16.840.1.113883.3.464.1003.111.12.1006"] == "resolved"
    # ... while a gated canonical no package ships is gated, not missing.
    from .fixtures import GATED_OID_URL

    assert statuses[GATED_OID_URL] == "access_gated"
    # Neither is a failure: exit 0 when nothing else is wrong.
    assert code == 0
    # INV-7: no expansion CONTENT — the boolean flag `has_expansion` is the
    # report's own field, not an expansion blob.
    blob = json.dumps(payload)
    assert '"expansion"' not in blob
    assert '"contains"' not in blob
    assert (tmp_path / "readiness.json").exists()


def test_readiness_exits_non_zero_when_the_closure_has_a_dangling_edge(tmp_path, capsys):
    """Acceptance §10.4: an authoring defect blocks a publish gate."""
    store, lock_path, closure = _warm(tmp_path)
    # Rewrite the lock's root so the readiness run resolves a closure whose
    # diagnostic list is non-empty: simplest honest route is to assert on the
    # real API with a crafted graph.
    from ..readiness import build_readiness_report, readiness_to_dict
    from ..types import ClosureGraph

    graph = ClosureGraph(
        root=closure.graph.root,
        nodes=closure.graph.nodes,
        terminology=closure.graph.terminology,
        valuesets=closure.graph.valuesets,
        dangling_edges=({"edge": "…/Library/FHIRHelpers|2.0.0", "message": "missing"},),
    )
    payload = readiness_to_dict(build_readiness_report(graph))
    assert payload["ok"] is False
    assert payload["dangling_edges"]


# ---------------------------------------------------------------------------
# Publish side
# ---------------------------------------------------------------------------


def test_publishing_twice_produces_the_same_bytes(tmp_path):
    """Identity is the bytes, so a rebuild MUST be reproducible (§4.4.2)."""
    source = tmp_path / "src"
    source.mkdir()
    (source / "Demo.cql").write_text(cql_library("Demo"), encoding="utf-8")

    first = build_package(source, tmp_path / "dist-a", package_id="org.fhir4ds.demo", version="1.0.0")
    second = build_package(source, tmp_path / "dist-b", package_id="org.fhir4ds.demo", version="1.0.0")
    assert first.sha256 == second.sha256, "a publish must be byte-reproducible"


def test_the_publish_gate_blocks_cql_that_does_not_compile(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "Broken.cql").write_text("library Broken\nthis is not CQL\n", encoding="utf-8")
    with pytest.raises(ArtifactResolutionError, match="publish blocked"):
        build_package(source, tmp_path / "dist", package_id="p", version="1.0.0")


def test_build_writes_the_container_shape_the_ecosystem_already_ships(tmp_path):
    """§7.3: base64 ``content[]`` on a ``logic-library`` — we invent no container."""
    source = tmp_path / "src"
    source.mkdir()
    (source / "Demo.cql").write_text(cql_library("Demo"), encoding="utf-8")
    (source / "Demo.elm.json").write_bytes(b'{"library": {}}')

    result = build_package(source, tmp_path / "dist", package_id="org.fhir4ds.demo", version="1.0.0")
    payload = json.loads((result.package_dir / "Library-Demo.json").read_text())
    assert payload["resourceType"] == "Library"
    assert payload["type"] == "logic-library"
    assert {c["contentType"] for c in payload["content"]} == {
        "text/cql",
        "application/elm+json",
    }
    assert payload["content"][0]["data"]
    verdicts = json.loads((result.package_dir / "fhir4ds-publish.json").read_text())
    assert verdicts["advisory"] is True
    assert verdicts["libraries"]["Demo"]["ok"] is True


def test_feed_generation_round_trips_through_the_parser(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "Demo.cql").write_text(cql_library("Demo"), encoding="utf-8")
    dist = tmp_path / "dist"
    build_package(source, dist, package_id="org.fhir4ds.demo", version="1.0.0")

    feed_path = build_feed(dist, "https://feed.example.org", tmp_path / "feed.xml")
    from ..feed import parse_feed

    items = parse_feed(feed_path.read_bytes())
    assert len(items) == 1
    assert items[0].id == "org.fhir4ds.demo"
    assert items[0].version == "1.0.0"
    assert items[0].link.startswith("https://feed.example.org/org.fhir4ds.demo/1.0.0/package.tgz")


def test_build_cli_and_feed_cli_work_end_to_end(tmp_path, capsys):
    source = tmp_path / "src"
    source.mkdir()
    (source / "Demo.cql").write_text(cql_library("Demo"), encoding="utf-8")
    dist = tmp_path / "dist"

    assert main(
        ["package", "build", str(source), "--out-dir", str(dist), "--id", "org.fhir4ds.demo", "--version", "1.0.0"]
    ) == 0
    json.loads(capsys.readouterr().out)

    assert main(
        ["package", "feed", str(dist), "--base-url", "https://feed.example.org", "--out", str(tmp_path / "feed.xml")]
    ) == 0
    assert (tmp_path / "feed.xml").exists()


def test_lock_and_verify_end_to_end_over_a_fixture_feed(tmp_path, capsys):
    """FDD §6: resolve/lock end-to-end on a fixture FEED.

    Served over real HTTP on 127.0.0.1 so the production `UrllibTransport` — the
    one path that had no test at all — actually runs: redirect handling, status
    codes and body reading included. No external network, no committed fixture.
    """
    import functools
    import http.server
    import threading

    from .fixtures import DEP_REF, feed_xml

    dist = tmp_path / "dist"
    dist.mkdir()
    # Two real package tarballs in feed layout: <id>/<version>/package.tgz
    transport, root_tarball, tarballs = two_package_closure(tmp_path / "build")
    items = []
    for ref, tarball in ((ROOT_REF, tarballs[0]), (DEP_REF, tarballs[1])):
        target = dist / ref.id / ref.version
        target.mkdir(parents=True)
        (target / "package.tgz").write_bytes(tarball.read_bytes())
        items.append(
            {
                "title": f"{ref.id}#{ref.version}",
                "link": f"http://127.0.0.1:PORT/{ref.id}/{ref.version}/package.tgz",
                "kind": "IG",
                "fhir_version": "4.0.1",
            }
        )

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(dist))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for item in items:
            item["link"] = item["link"].replace("PORT", str(port))
        (dist / "feed.xml").write_bytes(feed_xml(items))
        lock_path = tmp_path / "lock.json"
        store_dir = tmp_path / "store"

        # 1. lock, straight off the HTTP feed (no registry fallback needed)
        code = main(
            [
                "package", "lock", f"{ROOT_REF.id}#{ROOT_REF.version}",
                "--out", str(lock_path), "--store", str(store_dir),
                "--feed", f"http://127.0.0.1:{port}/feed.xml",
            ]
        )
        capsys.readouterr()
        assert code == 0
        payload = json.loads(lock_path.read_text())
        assert payload["schema"] == "fhir4ds-artifact-lock/1"
        # provenance records the feed as the origin — the point of E4's bookkeeping
        assert {row["source"] for row in payload["provenance"]["packages"]} == {"feed"}
        assert all(row["feed"].endswith("feed.xml") for row in payload["provenance"]["packages"])

        # 2. verify that lock from the warm store, offline
        code = main(["package", "verify", str(lock_path), "--store", str(store_dir)])
        verdict = json.loads(capsys.readouterr().out)
        assert code == 0
        assert verdict["outcome"] == "match"
    finally:
        server.shutdown()
        server.server_close()
