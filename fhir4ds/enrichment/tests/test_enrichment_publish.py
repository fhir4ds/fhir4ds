"""Publication, private output and input parsing of ``fhir4ds enrich`` (F123-R03/R04/R07).

Pure: no medterm4ds needed. ``enrich run`` itself is exercised in ``test_enrichment_engine.py``.
"""

from __future__ import annotations

import json
import os
import stat

import pytest

from fhir4ds.cli.main import main
from fhir4ds.enrichment import publish
from fhir4ds.enrichment.cli import _read_resources
from fhir4ds.enrichment.publish import RUN_FILES

from .test_enrichment_cli import _record, _write


def mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def condition(identifier: str) -> dict:
    return {"resourceType": "Condition", "id": identifier, "code": {"coding": [{"code": "x"}]}}


# -- input formats (F123-R07) ------------------------------------------------------


@pytest.mark.parametrize("indent", [None, 2, " " * 4], ids=["minified", "indent-2", "indent-4"])
def test_a_bundle_is_read_pretty_printed_or_minified(tmp_path, indent):
    path = tmp_path / "bundle.json"
    path.write_text(
        json.dumps(
            {
                "resourceType": "Bundle",
                "type": "collection",
                "entry": [{"resource": condition("a")}],
            },
            indent=indent,
        ),
        encoding="utf-8",
    )
    assert [r["id"] for r in _read_resources(str(path))] == ["a"]


def test_an_empty_bundle_and_entries_without_a_resource_are_defined(tmp_path):
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"resourceType": "Bundle"}), encoding="utf-8")
    with pytest.raises(ValueError, match="no FHIR resources"):
        _read_resources(str(empty))
    mixed = tmp_path / "mixed.json"
    mixed.write_text(
        json.dumps(
            {
                "resourceType": "Bundle",
                "entry": [{"fullUrl": "urn:uuid:1"}, {"resource": condition("a")}, {}],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    assert [r["id"] for r in _read_resources(str(mixed))] == ["a"]


@pytest.mark.parametrize(
    "text",
    [
        '{"resourceType": "Bundle", "entry": {}}',
        '{"resourceType": "Bundle", "entry": ["x"]}',
        '{"resourceType": "Condition",\n "id": "a",}',
        '{"resourceType": "Condition"}\ntrailing',
    ],
    ids=["entry-not-list", "entry-not-object", "broken-pretty", "trailing"],
)
def test_a_malformed_document_is_refused_whole(tmp_path, text):
    path = tmp_path / "in.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        _read_resources(str(path))


def test_ndjson_is_one_resource_per_non_blank_line_and_a_late_bad_line_refuses_the_file(tmp_path):
    good = tmp_path / "good.ndjson"
    good.write_text(
        "\n".join(["", json.dumps(condition("a")), "  ", json.dumps(condition("b")), ""]) + "\n",
        encoding="utf-8",
    )
    assert [r["id"] for r in _read_resources(str(good))] == ["a", "b"]
    late = tmp_path / "late.ndjson"
    late.write_text(
        "\n".join(json.dumps(condition(f"c{i}")) for i in range(50)) + "\n{not json\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="line 51"):
        _read_resources(str(late))


def test_entries_that_are_not_resources_are_refused(tmp_path):
    path = tmp_path / "in.ndjson"
    path.write_text(json.dumps({"id": "no-type"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="resourceType"):
        _read_resources(str(path))


# -- publication (F123-R03) --------------------------------------------------------


def test_publication_replaces_the_whole_set_keeps_unrelated_files_and_is_private(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "enrichment_run.json").write_text("old run", encoding="utf-8")
    (out / "enrichment_run.json").chmod(0o644)
    (out / "notes.txt").write_text("user file", encoding="utf-8")
    (out / "notes.txt").chmod(0o644)
    publish.publish_files(out, {name: f"new {name}" for name in RUN_FILES})
    assert (out / "enrichment_run.json").read_text() == "new enrichment_run.json"
    assert sorted(p.name for p in out.iterdir()) == sorted([*RUN_FILES, "notes.txt"])
    assert (out / "notes.txt").read_text() == "user file" and mode(out / "notes.txt") == 0o644
    assert mode(out) == 0o700
    assert {mode(out / name) for name in RUN_FILES} == {0o600}


def test_a_failure_during_publication_restores_the_previous_complete_set(tmp_path, monkeypatch):
    out = tmp_path / "out"
    publish.publish_files(out, dict.fromkeys(RUN_FILES, "previous"))
    replace = os.replace
    failed = False

    def inject(source, target):
        nonlocal failed
        if not failed and str(target).endswith("conceptmap.json"):
            failed = True
            raise OSError("injected failure")
        return replace(source, target)

    monkeypatch.setattr(publish.os, "replace", inject)
    with pytest.raises(OSError, match="injected"):
        publish.publish_files(out, dict.fromkeys(RUN_FILES, "new"))
    assert failed
    assert {p.name: p.read_bytes() for p in out.iterdir()} == dict.fromkeys(RUN_FILES, b"previous")
    assert all(mode(out / n) == 0o600 for n in RUN_FILES)


def test_a_managed_destination_that_is_a_directory_or_symlink_is_refused(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "conceptmap.json").mkdir()
    with pytest.raises(ValueError, match="not a regular file"):
        publish.publish_files(out, dict.fromkeys(RUN_FILES, "x"))
    (out / "conceptmap.json").rmdir()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text("user", encoding="utf-8")
    (out / "conceptmap.json").symlink_to(elsewhere)
    with pytest.raises(ValueError, match="not a regular file"):
        publish.publish_files(out, dict.fromkeys(RUN_FILES, "x"))
    assert elsewhere.read_text() == "user"


def test_the_output_directory_may_never_be_an_input(tmp_path):
    source = tmp_path / "in.ndjson"
    source.write_text(json.dumps(condition("a")), encoding="utf-8")
    with pytest.raises(ValueError, match="aliases an input"):
        publish.refuse_aliases(source, [source])
    with pytest.raises(ValueError, match="managed output name"):
        publish.refuse_aliases(tmp_path, [tmp_path / "enriched.ndjson"])


# -- private output under a permissive umask (F123-R04) ----------------------------


def test_compare_and_measure_outputs_are_private_under_a_permissive_umask(tmp_path):
    previous = os.umask(0o022)
    try:
        run, other, report = tmp_path / "run.json", tmp_path / "b.json", tmp_path / "r.json"
        _write(run, _record("auto_enriched", [], []))
        _write(other, _record("validated", [], []))
        expectations = tmp_path / "e.json"
        _write(expectations, {"ICD10CM|A": {"outcome": "validated"}})
        assert main(["enrich", "compare", str(other), str(run), "--out", str(report)]) == 0
        assert mode(report) == 0o600
        assert main(["enrich", "measure", str(run), str(expectations), "--out", str(report)]) == 0
        assert mode(report) == 0o600  # a pre-existing broad file is tightened
        assert os.umask(0o022) == 0o022, "the caller's umask is restored"
    finally:
        os.umask(previous)


def test_compare_and_measure_refuse_to_overwrite_an_input_or_a_symlink(tmp_path, capsys):
    run, other = tmp_path / "run.json", tmp_path / "b.json"
    _write(run, _record("validated", [], []))
    _write(other, _record("validated", [], []))
    link = tmp_path / "link.json"
    link.symlink_to(other)
    assert main(["enrich", "compare", str(other), str(run), "--out", str(other)]) == 2
    assert "aliases an input" in capsys.readouterr().err
    assert main(["enrich", "compare", str(other), str(run), "--out", str(link)]) == 2
    assert "symlink" in capsys.readouterr().err
    assert json.loads(other.read_text())["schema_version"] == 1
