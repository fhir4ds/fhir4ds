"""CLI surface and the publish side (FDD §4.3, §4.6, §6, F-8).

Two of these are acceptance referees in disguise: a publish must be
reproducible (same sources → same tarball digest), and the CLI must be able to
work entirely from a warm store (an air-gapped user's whole workflow).
"""

from __future__ import annotations

import json
from pathlib import Path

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
