"""CLI tests: preflight / convert / status end to end on local DuckDB."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from fhir4ds.cli.main import main

from .fixtures import mapping_dict, write_csvs


@pytest.fixture()
def csv_mapping_file(tmp_path: Path) -> Path:
    csv_paths = write_csvs(tmp_path / "csv")
    data = mapping_dict({"type": "csv", "tables": csv_paths})
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_preflight_command_reports_clean(csv_mapping_file, tmp_path, capsys):
    code = main(["claims", "preflight", str(csv_mapping_file)])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["findings"] == []


def test_convert_command_writes_ndjson_and_loads(csv_mapping_file, tmp_path, capsys):
    out = tmp_path / "out"
    db = tmp_path / "loaded.db"
    code = main(
        [
            "claims",
            "convert",
            str(csv_mapping_file),
            "--out",
            str(out),
            "--load",
            "--db",
            str(db),
        ]
    )
    assert code == 0, capsys.readouterr().err
    out_text = capsys.readouterr().out
    assert "loaded_resources" in out_text

    eob_file = out / "ExplanationOfBenefit.ndjson"
    assert eob_file.is_file()
    lines = eob_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    for rtype in ("Patient", "Coverage", "Organization", "Practitioner"):
        assert (out / f"{rtype}.ndjson").is_file()
    report = json.loads((out / "conversion_report.json").read_text())
    assert report["resources_by_type"]["ExplanationOfBenefit"] == 4

    import duckdb

    con = duckdb.connect(str(db), read_only=True)
    rows = con.execute(
        "SELECT resourceType, count(*) FROM resources GROUP BY 1 ORDER BY 1"
    ).fetchall()
    con.close()
    assert dict(rows)["ExplanationOfBenefit"] == 4


def test_convert_output_files_are_private(csv_mapping_file, tmp_path):
    out = tmp_path / "out"
    code = main(["claims", "convert", str(csv_mapping_file), "--out", str(out)])
    assert code == 0
    mode = stat.S_IMODE(out.stat().st_mode)
    assert mode == 0o700
    eob = out / "ExplanationOfBenefit.ndjson"
    assert stat.S_IMODE(eob.stat().st_mode) == 0o600


def test_determinism_two_runs_byte_identical(csv_mapping_file, tmp_path):
    outs = []
    for i in (1, 2):
        out = tmp_path / f"out{i}"
        assert main(["claims", "convert", str(csv_mapping_file), "--out", str(out)]) == 0
        outs.append(
            (out / "ExplanationOfBenefit.ndjson").read_bytes()
        )
    assert outs[0] == outs[1]


def test_reload_does_not_duplicate(csv_mapping_file, tmp_path):
    import duckdb

    out = tmp_path / "out"
    db = tmp_path / "loaded.db"
    for _ in range(2):
        assert (
            main(
                [
                    "claims",
                    "convert",
                    str(csv_mapping_file),
                    "--out",
                    str(out),
                    "--load",
                    "--db",
                    str(db),
                ]
            )
            == 0
        )
    con = duckdb.connect(str(db), read_only=True)
    total = con.execute(
        "SELECT count(*) FROM resources WHERE resourceType = 'ExplanationOfBenefit'"
    ).fetchone()[0]
    con.close()
    assert total == 4


def test_a_write_failure_during_load_is_a_run_failure_not_invalid_input(
    csv_mapping_file, tmp_path, capsys, monkeypatch
):
    """ARCH-003 (v0.0.31): exit 2 is for what the user typed. An I/O failure of
    the run itself (a full disk while loading) follows the package rule: exit 1."""
    import duckdb

    from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader

    def full_disk(self, path, strict=True):
        raise duckdb.IOException("IO Error: No space left on device")

    monkeypatch.setattr(FHIRDataLoader, "load_ndjson", full_disk)
    out = tmp_path / "out"
    code = main(
        ["claims", "convert", str(csv_mapping_file), "--out", str(out), "--load", "--db", str(tmp_path / "x.db")]
    )
    assert code == 1
    assert "No space left on device" in capsys.readouterr().err


def test_status_command(csv_mapping_file, tmp_path, capsys):
    out = tmp_path / "out"
    db = tmp_path / "loaded.db"
    assert (
        main(
            [
                "claims",
                "convert",
                str(csv_mapping_file),
                "--out",
                str(out),
                "--load",
                "--db",
                str(db),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["claims", "status", "--db", str(db)]) == 0
    payload = json.loads(capsys.readouterr().out)
    by_claim = {row[0]: row for row in payload}
    assert by_claim["C100"][1] == "2"  # active version is v2 (the adjustment)
    assert by_claim["C200"][2] == "cancelled"  # final_action=0 -> cancelled


def test_validation_failure_blocks_run(csv_mapping_file, tmp_path, capsys):
    # Corrupt the feed: one header row loses its beneficiary id. Preflight
    # must flag it (required-field nulls, HIGH) and block conversion.
    mapping_data = json.loads(csv_mapping_file.read_text())
    header_csv = Path(mapping_data["source"]["tables"]["medical_header"])
    lines = header_csv.read_text(encoding="utf-8").splitlines()
    header_csv.write_text(
        lines[0] + "\n" + lines[1].replace("B1", "") + "\n" + "\n".join(lines[2:]),
        encoding="utf-8",
    )
    code = main(
        ["claims", "convert", str(csv_mapping_file), "--out", str(tmp_path / "o")]
    )
    assert code == 1
    assert "claims.required-field-nulls" in capsys.readouterr().err
