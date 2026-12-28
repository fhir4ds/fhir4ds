"""The enrichment artifacts are owned destinations of the claims publication (F123-R03).

No medterm4ds needed: ``_enrich`` is replaced by a stub that returns an empty run, so these
tests exercise the publication protocol alone. The real engine is covered by
``fhir4ds/enrichment/tests/test_enrichment_engine.py``.
"""

from __future__ import annotations

import json

from fhir4ds.claims.tests.test_cli_incremental_deliveries import _delivery
from fhir4ds.cli.main import main
from fhir4ds.enrichment.records import EnrichmentRun

ENRICHED = ("enrichment_run.json", "conceptmap.json")


def _fake_enrich(monkeypatch, release: str = "r1") -> None:
    from fhir4ds.claims import cli

    def stub(resources, args, policy, policy_data):
        assert args.enrich and args.terminology_db
        return EnrichmentRun(
            entries=(), terminology_release=release, policy_digest="d", contract_version="1.0.0"
        )

    monkeypatch.setattr(cli, "_enrich", stub)


def _convert(mapping, out, *extra) -> int:
    return main(["claims", "convert", str(mapping), "--out", str(out), *extra])


def test_a_plain_rerun_removes_the_previous_enriched_artifacts(tmp_path, monkeypatch):
    _fake_enrich(monkeypatch)
    mapping = _delivery(tmp_path / "feed", "d1", ["C1,B1,professional,1,0,P,50"])
    out = tmp_path / "out"
    assert _convert(mapping, out, "--enrich", "--terminology-db", "unused.duckdb") == 0
    assert all((out / name).is_file() for name in ENRICHED)
    assert _convert(mapping, out) == 0
    assert (out / "conversion_report.json").is_file()
    assert not any((out / name).exists() for name in ENRICHED)


def test_a_failed_publication_restores_the_previous_resources_report_and_enrichment(
    tmp_path, monkeypatch
):
    from fhir4ds.claims import cli

    _fake_enrich(monkeypatch)
    mapping = _delivery(tmp_path / "feed", "d1", ["C1,B1,professional,1,0,P,50"])
    out = tmp_path / "out"
    assert _convert(mapping, out, "--enrich", "--terminology-db", "unused.duckdb") == 0
    prior = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    assert set(ENRICHED) <= set(prior)
    (out / "enrichment_run.json").write_text("{} of an older run", encoding="utf-8")
    replace = cli.os.replace
    failed = False

    def inject(source, target):
        nonlocal failed
        if not failed and str(target).endswith("conversion_report.json"):
            failed = True
            raise OSError("injected failure")
        return replace(source, target)

    monkeypatch.setattr(cli.os, "replace", inject)
    assert _convert(mapping, out, "--enrich", "--terminology-db", "unused.duckdb") == 1
    assert failed
    after = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    # the directory holds one complete publication again: the one found before the attempt
    assert after["enrichment_run.json"] == b"{} of an older run"
    assert {n: b for n, b in after.items() if n != "enrichment_run.json"} == {
        n: b for n, b in prior.items() if n != "enrichment_run.json"
    }


def test_a_directory_where_an_enrichment_artifact_belongs_is_refused_before_any_write(
    tmp_path, monkeypatch
):
    _fake_enrich(monkeypatch)
    mapping = _delivery(tmp_path / "feed", "d1", ["C1,B1,professional,1,0,P,50"])
    out = tmp_path / "out"
    (out / "conceptmap.json").mkdir(parents=True)
    # Invalid command-line/config input exits 2 (the documented exit-code table).
    assert _convert(mapping, out, "--enrich", "--terminology-db", "unused.duckdb") == 2
    assert [p.name for p in out.iterdir()] == ["conceptmap.json"]


def test_the_output_may_not_alias_the_terminology_database_or_the_policy(tmp_path, monkeypatch):
    _fake_enrich(monkeypatch)
    mapping = _delivery(tmp_path / "feed", "d1", ["C1,B1,professional,1,0,P,50"])
    out = tmp_path / "out"
    out.mkdir()
    terminology, policy = out / "conceptmap.json", out / "enrichment_run.json"
    terminology.write_text("database", encoding="utf-8")
    policy.write_text("{}", encoding="utf-8")
    assert _convert(mapping, out, "--enrich", "--terminology-db", str(terminology)) == 2
    assert (
        _convert(
            mapping, out, "--enrich", "--terminology-db", "x.duckdb", "--enrich-policy", str(policy)
        )
        == 2  # an output aliasing an input is invalid input
    )
    assert terminology.read_text() == "database" and policy.read_text() == "{}"
    assert sorted(p.name for p in out.iterdir()) == ["conceptmap.json", "enrichment_run.json"]


def test_an_invalid_policy_is_refused_before_the_feed_is_read(tmp_path, monkeypatch, capsys):
    _fake_enrich(monkeypatch)
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"automatic_max_target": 1}), encoding="utf-8")
    mapping = _delivery(tmp_path / "feed", "d1", ["C1,B1,professional,1,0,P,50"])
    out = tmp_path / "out"
    assert (
        _convert(
            mapping, out, "--enrich", "--terminology-db", "x.duckdb", "--enrich-policy", str(policy)
        )
        == 2  # invalid policy is invalid input (exit-code table)
    )
    error = capsys.readouterr().err
    assert "invalid enrichment policy" in error and "automatic_max_target" in error
    assert not out.exists()
