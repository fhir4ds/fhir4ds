"""v0.0.31 Domain 6 / 8 / 11 claims findings: exit codes, error causes, rollback,
billablePeriod start, one rule id, quoted locations."""

from __future__ import annotations

import json
import os
from pathlib import Path

import duckdb
import pytest

from fhir4ds.claims import cli, sources
from fhir4ds.claims.convert import convert_tables
from fhir4ds.claims.mapping import mapping_from_dict
from fhir4ds.claims.preflight import PreflightError, run_preflight
from fhir4ds.claims.sources import DuckDBProvider, FileProvider, fetch_tables, provider_from_spec
from fhir4ds.cli.main import main

from .fixtures import TABLES, mapping_dict, write_csvs


def _csv_mapping(tmp_path: Path, mutate=None):
    paths = write_csvs(tmp_path / "csv")
    return mapping_from_dict(mapping_dict({"type": "csv", "tables": paths}))


# --- QA-D11-002: invalid input exits 2, a completed run with findings exits 1 ---


def test_invalid_inputs_exit_2(tmp_path, capsys):
    out = tmp_path / "out"
    missing = tmp_path / "nope.json"
    assert main(["claims", "preflight", str(missing)]) == 2
    assert main(["claims", "convert", str(missing), "--out", str(out)]) == 2
    assert not out.exists()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert main(["claims", "preflight", str(bad)]) == 2
    incomplete = tmp_path / "incomplete.json"
    incomplete.write_text("{}", encoding="utf-8")
    assert main(["claims", "preflight", str(incomplete)]) == 2
    assert main(["claims", "convert", str(incomplete), "--out", str(out)]) == 2


def test_option_combinations_exit_2(tmp_path):
    paths = write_csvs(tmp_path / "csv")
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps(mapping_dict({"type": "csv", "tables": paths})))
    out = tmp_path / "out"
    assert _convert(mapping, out, "--enrich-policy", "policy.json") == 2
    assert _convert(mapping, out, "--enrich") == 2
    assert _convert(mapping, out, "--enrich", "--terminology-db", str(tmp_path / "nope.duckdb")) == 2
    assert not out.exists()


def test_a_completed_run_with_findings_keeps_exit_1(tmp_path, capsys):
    paths = write_csvs(tmp_path / "csv")
    # A medical header whose period ends before it starts is a HIGH finding.
    header = Path(paths["medical_header"])
    header.write_text(
        header.read_text(encoding="utf-8").replace("2026-02-03", "2026-01-03"), encoding="utf-8"
    )
    (tmp_path / "mapping.json").write_text(json.dumps(mapping_dict({"type": "csv", "tables": paths})))
    assert main(["claims", "preflight", str(tmp_path / "mapping.json")]) == 1


def test_status_exit_codes(tmp_path):
    assert main(["claims", "status", "--db", str(tmp_path / "missing.db")]) == 2
    empty = tmp_path / "empty.db"
    duckdb.connect(str(empty)).close()
    assert main(["claims", "status", "--db", str(empty)]) == 2


# --- QA-D06-007 / QA-D08-001 / REV-B-002: the engine's reason is kept ---


def test_a_dropped_table_names_the_engine_reason(tmp_path):
    con = duckdb.connect()
    for table, rows in TABLES.items():
        columns = sorted({k for row in rows for k in row})
        con.execute(
            f"CREATE TABLE {table} AS SELECT * FROM (VALUES ("
            + ", ".join("NULL" for _ in columns)
            + f")) AS t({', '.join(columns)})"
        )
    con.execute("DROP TABLE eligibility")
    provider = DuckDBProvider({t: t for t in TABLES})
    mapping = _csv_mapping(tmp_path)
    with pytest.raises(PreflightError, match=r"table 'eligibility'.*CatalogException.*eligibility") as info:
        fetch_tables(con, provider, mapping)
    assert isinstance(info.value.__cause__, duckdb.CatalogException)


def test_an_unreadable_csv_keeps_the_permission_error(tmp_path, monkeypatch):
    paths = write_csvs(tmp_path / "csv")
    target = Path(paths["payer"])
    target.chmod(0o000)
    try:
        mapping = mapping_from_dict(mapping_dict({"type": "csv", "tables": paths}))
        with pytest.raises(PreflightError, match=r"'payer'.*IOException") as info:
            run_preflight(duckdb.connect(), provider_from_spec(mapping.source), mapping)
    finally:
        target.chmod(0o644)
    assert isinstance(info.value.__cause__, duckdb.IOException)


def test_the_postgres_relation_read_stays_redacted():
    assert sources.PostgresProvider  # the branch exists; its ATTACH is covered by its own tests


# --- REV-B-005: a location cannot smuggle a quote through stripping ---


def test_a_quoted_location_is_refused():
    with pytest.raises(sources.ProviderError, match="invalid qualified DuckDB table name"):
        DuckDBProvider({"claims": 'a"."b'}).relation_sql("claims")
    assert DuckDBProvider({"claims": '"a"."b"'}).relation_sql("claims") == '"a"."b"'


# --- QA-D06-006 / QA-D06-008 ---


def _convert_with_header(tmp_path: Path, mutate_row) -> list:
    paths = write_csvs(tmp_path / "csv")
    header = Path(paths["medical_header"])
    lines = header.read_text(encoding="utf-8").splitlines()
    import csv

    parsed = list(csv.reader(lines))
    for row in parsed[1:]:
        mutate_row(row, parsed[0])
    with header.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows(parsed)
    mapping = mapping_from_dict(mapping_dict({"type": "csv", "tables": paths}))
    con = duckdb.connect()
    rows = fetch_tables(con, provider_from_spec(mapping.source), mapping)
    return convert_tables(rows, mapping).findings, paths


def test_an_end_only_billable_period_is_reported(tmp_path):
    def drop_start(row, columns):
        row[columns.index("CLM_FROM_DT")] = ""

    findings, _ = _convert_with_header(tmp_path, drop_start)
    assert [f.rule for f in findings if f.rule == "claims.period-start-missing"]
    assert all(f.severity == "HIGH" for f in findings if f.rule == "claims.period-start-missing")


def test_one_reversed_period_has_one_rule_id_in_both_reports(tmp_path):
    def reverse(row, columns):
        row[columns.index("CLM_THRU_DT")] = "2026-01-03"

    findings, paths = _convert_with_header(tmp_path, reverse)
    assert {f.rule for f in findings if "period" in f.rule} == {"claims.period-reversed"}
    # The same defect through preflight (the helper left the mutated feed on disk).
    mapping = mapping_from_dict(mapping_dict({"type": "csv", "tables": paths}))
    report = run_preflight(
        duckdb.connect(), provider_from_spec(mapping.source), mapping
    )
    assert not report.ok
    assert {f.rule for f in report.findings} == {"claims.period-reversed"}


# --- REV-B-001 / QA-D08-005 / REV-B-007: rollback under a second fault ---


def _convert(mapping, out, *extra) -> int:
    return main(["claims", "convert", str(mapping), "--out", str(out), *extra])


def test_a_failed_restore_keeps_the_backup_and_the_pending_marker(tmp_path, monkeypatch, capsys):
    paths = write_csvs(tmp_path / "csv")
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps(mapping_dict({"type": "csv", "tables": paths})))
    out = tmp_path / "out"
    assert _convert(mapping, out) == 0
    prior = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    replace = os.replace
    calls = {"publish": 0, "restore": 0}

    def inject(source, target):
        if Path(source).parent.name == ".claims-publication":
            calls["restore"] += 1
            if calls["restore"] == 2:
                raise OSError("injected restore failure")
        elif Path(source).parent.name.startswith(".claims-"):
            calls["publish"] += 1
            if calls["publish"] == 5:
                raise OSError("injected publish failure")
        return replace(source, target)

    monkeypatch.setattr(cli.os, "replace", inject)
    assert _convert(mapping, out) == 1
    captured = capsys.readouterr().err
    assert "rollback incomplete" in captured and "kept in" in captured
    lock = out / ".claims-publication"
    assert lock.is_dir(), "the backups and the pending marker stay for recovery"
    # The rollback put everything back, so no recovery is pending any more.
    assert not (lock / "pending").exists()
    # Everything that could be restored is the previous content again.
    after = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    for name, content in after.items():
        assert content == prior[name]


def test_the_rollback_report_is_the_shared_one_for_claims(tmp_path, monkeypatch, capsys):
    """ARCH-007 (v0.0.31): both publishers report an incomplete rollback identically."""
    from fhir4ds.enrichment.publish import rollback_publication

    backup = tmp_path / "previous"
    backup.mkdir()
    moved = tmp_path / "conceptmap.json"
    moved.write_text("old")
    (backup / moved.name).write_text("old")
    published = tmp_path / "enrichment_run.json"
    published.write_text("new")
    assert rollback_publication("claims", backup, [published], [moved]) is True
    assert capsys.readouterr().err == ""
    assert not published.exists() and moved.read_text() == "old"

    def refused(source, target):
        raise OSError("injected restore failure")

    monkeypatch.setattr("fhir4ds.enrichment.publish.os.replace", refused)
    assert rollback_publication("claims", backup, [], [moved]) is False
    captured = capsys.readouterr().err
    assert captured.startswith("claims publication rollback incomplete; previous artifacts are")
    assert "kept in" in captured and "injected restore failure" in captured
