"""v0.0.31 Domain 8 / 11 enrichment findings."""

from __future__ import annotations

import json
import os
from pathlib import Path

import duckdb
import pytest

from fhir4ds.cli.main import main
from fhir4ds.enrichment import publish
from fhir4ds.enrichment.publish import RUN_FILES



def test_the_measure_export_stays_the_function_after_the_cli_is_imported():
    """QA-D11-001: importing a submodule named like an export binds the MODULE
    as the package attribute; the module is therefore not called ``measure``."""
    import fhir4ds.enrichment as enrichment
    import fhir4ds.enrichment.cli  # noqa: F401 — what ``fhir4ds enrich`` does
    import fhir4ds.enrichment.precision as measure_module

    assert enrichment.measure is measure_module.measure
    from fhir4ds.enrichment import compare_runs, measure

    assert measure is measure_module.measure
    assert callable(compare_runs) and callable(measure)


def test_a_rollback_that_cannot_restore_every_file_keeps_the_staging_directory(
    tmp_path, monkeypatch, capsys
):
    """REV-B-001 / QA-D08-005: the restore loop stopped at its first OSError and
    the auto-cleaned staging directory deleted the only copy of the previous set."""
    out = tmp_path / "out"
    publish.publish_files(out, dict.fromkeys(RUN_FILES, "previous"))
    replace = os.replace
    calls = {"publish": 0, "restore": 0}

    def inject(source, target):
        source, target = Path(source), Path(target)
        if source.parent.name.startswith(publish._STAGE_PREFIX) and source.parent.name != "previous" \
                and source.parent.parent == out and "previous" not in source.parts:
            calls["publish"] += 1
            if calls["publish"] == 3:
                raise OSError("injected publish failure")
        if "previous" in source.parts:
            calls["restore"] += 1
            if calls["restore"] == 2:
                raise OSError("injected restore failure")
        return replace(source, target)

    monkeypatch.setattr(publish.os, "replace", inject)
    with pytest.raises(OSError, match="injected publish failure"):
        publish.publish_files(out, dict.fromkeys(RUN_FILES, "new"))
    # All four restores were attempted although the second one was refused.
    assert calls == {"publish": 3, "restore": 4}
    captured = capsys.readouterr().err
    assert "rollback incomplete" in captured and "kept in" in captured
    # Every restore was attempted: three previous files are back, the one whose
    # restore was refused is still in the kept staging directory.
    restored = {p.name for p in out.iterdir() if p.is_file()}
    assert len(restored) == 3
    assert all((out / name).read_text() == "previous" for name in restored)
    staging = [p for p in out.iterdir() if p.is_dir() and p.name.startswith(publish._STAGE_PREFIX)]
    assert len(staging) == 1
    kept = {p.name: p.read_text() for p in (staging[0] / "previous").iterdir()}
    assert kept == {name: "previous" for name in set(RUN_FILES) - restored}


def test_an_ordinary_rollback_leaves_no_staging_directory(tmp_path, monkeypatch):
    out = tmp_path / "out"
    publish.publish_files(out, dict.fromkeys(RUN_FILES, "previous"))
    replace = os.replace

    def inject(source, target):
        if Path(source).parent.name.startswith(publish._STAGE_PREFIX) and "previous" not in Path(
            source
        ).parts:
            raise OSError("first publish step fails")
        return replace(source, target)

    monkeypatch.setattr(publish.os, "replace", inject)
    with pytest.raises(OSError, match="first publish step fails"):
        publish.publish_files(out, dict.fromkeys(RUN_FILES, "new"))
    assert {p.name: p.read_text() for p in out.iterdir()} == dict.fromkeys(RUN_FILES, "previous")


def test_a_strategy_without_a_target_is_a_value_error():
    """REV-B-011: an ``assert`` was the only guard before ``spec.target`` is used."""
    from fhir4ds.enrichment import strategies

    spec = strategies.StrategySpec(kind="search", when="unresolved", target=None)
    with pytest.raises(ValueError, match="no target system"):
        strategies._search(None, spec, None)


def test_a_missing_terminology_database_is_invalid_input_naming_the_path(tmp_path, capsys):
    """QA-D08-004: exit 1 with the diagnosis 'not a terminology database'."""
    source = tmp_path / "in.ndjson"
    source.write_text(
        json.dumps({"resourceType": "Condition", "id": "c1",
                    "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm",
                                         "code": "E11.9"}]}}) + "\n",
        encoding="utf-8",
    )
    missing = tmp_path / "missing.duckdb"
    out = tmp_path / "out"
    assert main(["enrich", "run", "--input", str(source), "--terminology-db", str(missing),
                 "--out", str(out)]) == 2
    assert f"terminology database not found: '{missing}'" in capsys.readouterr().err
    text = tmp_path / "db.txt"
    text.write_text("not duckdb", encoding="utf-8")
    assert main(["enrich", "run", "--input", str(source), "--terminology-db", str(text),
                 "--out", str(out)]) == 2
    error = capsys.readouterr().err
    assert "is not a DuckDB database" in error and str(text) in error
    empty = tmp_path / "empty.duckdb"
    duckdb.connect(str(empty)).close()
    assert main(["enrich", "run", "--input", str(source), "--terminology-db", str(empty),
                 "--out", str(out)]) == 2
    assert "is not a medterm4ds terminology database" in capsys.readouterr().err
    assert not out.exists()
