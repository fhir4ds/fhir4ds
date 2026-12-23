"""PR124-R01 (PART 2) through the real CLI: ``compare`` is bound to ``identity.input_identity``.

Before this, two successful captures of UNEQUAL inputs (another ``--source-table``, another
expansion under the same ValueSet URL) compared equal with a cost table, because only the
attested workload envelope was checked. Now a difference in any input identity field refuses
(exit 2, nothing written), a field nobody could take is a warning and "inputs unverified", and
the same input presented differently compares as equal. Every test runs in ``tmp_path`` and
keeps its inputs and outputs there (the suite fixtures under ``tests/data`` are tracked files:
the fixture case copies one measure's test directory into ``tmp_path`` and edits the copy).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import duckdb
import pytest

import fhir4ds.cli.main as cli_main
from fhir4ds.profile.schema import MEASURED, Profile

from .test_profile_cli_r01 import (
    FIXTURE,
    MAIN_WITH_INCLUDE,
    PATIENT,
    _library,
    _run,
    _snapshot,
    _value_set,
)

MEASURE = "CMS50FHIRCRLReceiptofSpecialistReport"


def _compare(tmp_path: Path, before: Path, after: Path) -> int:
    return cli_main.main(["profile", "compare", str(before), str(after), "--out", str(tmp_path / "cmp")])


def _written(tmp_path: Path) -> list[str]:
    out = tmp_path / "cmp"
    return sorted(p.name for p in out.iterdir()) if out.exists() else []


def _refusal(capsys, *fields: str) -> str:
    """The refusal text names every field and no result statement; returns the text."""
    err = capsys.readouterr().err
    out = capsys.readouterr().out
    assert "REFUSED" in err
    for field in fields:
        assert f"input_identity.{field}" in err, err
    assert "results" not in err and "equivalent" not in err and "cost" not in err, err
    assert "results" not in out and "written to" not in out, out
    return err


# (a), (b), (c), (d): unequal inputs refuse ----------------------------------------------------


def test_a_another_source_table_refuses_naming_the_relation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Reproduction A: same file, ``resources`` vs ``--source-table alternate``; the results match."""
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb", alternate=True), _library(tmp_path)
    _run(snapshot, library, tmp_path / "a.json")
    _run(snapshot, library, tmp_path / "b.json", "--source-table", "alternate")
    assert _compare(tmp_path, tmp_path / "a.json", tmp_path / "b.json") == 2
    text = _refusal(capsys, "source_relation")
    assert "resources" in text and "alternate" in text and "2 row" in text, text
    assert _written(tmp_path) == []  # nothing written: no compare.json, no cost table


def test_a2_a_colliding_source_table_of_the_same_row_count_refuses_naming_the_relation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """PR124-R2-001: two tables that differ ONLY in content the fingerprint covers (same row
    count: one duplicated row replaced by another). ``bit_xor`` gave both the same digest and
    compare printed a cost table for "identical" inputs; the digest is multiplicity-sensitive."""
    monkeypatch.chdir(tmp_path)
    snapshot = _snapshot(tmp_path / "snap.duckdb")
    patient = json.dumps(PATIENT)
    observation = json.dumps({"resourceType": "Observation", "id": "o1"})
    with duckdb.connect(str(snapshot)) as db:
        db.execute("CREATE TABLE a AS SELECT * FROM resources")
        db.execute("INSERT INTO a VALUES ('p1', 'Patient', ?, 'p1'), ('o1', 'Observation', ?, 'p1'), ('o1', 'Observation', ?, 'p1')", [patient, observation, observation])
        db.execute("CREATE TABLE b AS SELECT * FROM resources")
        db.execute("INSERT INTO b VALUES ('p1', 'Patient', ?, 'p1'), ('p1', 'Patient', ?, 'p1'), ('p1', 'Patient', ?, 'p1')", [patient, patient, patient])
    library = _library(tmp_path)
    first, second = (_run(snapshot, library, tmp_path / f"{name}.json", "--source-table", name) for name in ("a", "b"))
    blocks = [profile.identity.input_identity.source_relation for profile in (first, second)]
    assert blocks[0].row_count.value == blocks[1].row_count.value == 4  # only the content differs
    assert first.results == second.results  # the results match
    assert blocks[0].content_sha256.value != blocks[1].content_sha256.value
    assert _compare(tmp_path, tmp_path / "a.json", tmp_path / "b.json") == 2
    _refusal(capsys, "source_relation")
    assert _written(tmp_path) == []


def test_b_a_changed_expansion_under_the_same_url_refuses_naming_terminology(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """Reproduction B: the CQL does not use the set, so the results match; the inputs do not."""
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    one = _value_set(tmp_path / "vs-one.json", ["A"])
    three = _value_set(tmp_path / "vs-three.json", ["A", "B", "C"])
    _run(snapshot, library, tmp_path / "p-one.json", "--valuesets", str(one))
    _run(snapshot, library, tmp_path / "p-three.json", "--valuesets", str(three))
    assert _compare(tmp_path, tmp_path / "p-one.json", tmp_path / "p-three.json") == 2
    text = _refusal(capsys, "terminology")
    assert "1 member" in text and "3 members" in text and "digest" in text, text
    assert _written(tmp_path) == []


def test_c_another_patient_scope_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Two snapshot FILES: the workload envelope's snapshot hash already refuses that one, so the
    scope is changed where the envelope cannot see it - the same file, another ``--source-table``
    holding another patient's row, which also moves ``patient_scope``."""
    monkeypatch.chdir(tmp_path)
    snapshot = _snapshot(tmp_path / "snap.duckdb", extra=[
        ("p2", {"resourceType": "Patient", "id": "p2", "gender": "male"}, "p2"),
    ])
    db_path = snapshot
    import duckdb

    with duckdb.connect(str(db_path)) as db:
        db.execute("CREATE TABLE one_patient AS SELECT * FROM resources WHERE id = 'p1'")
    library = _library(tmp_path)
    _run(snapshot, library, tmp_path / "one.json", "--source-table", "one_patient")
    _run(snapshot, library, tmp_path / "two.json")
    first, second = (Profile.from_dict(json.loads((tmp_path / n).read_text())) for n in ("one.json", "two.json"))
    assert first.identity.workload == second.identity.workload  # the envelope is blind to it
    assert first.identity.input_identity.patient_scope.value != second.identity.input_identity.patient_scope.value
    assert _compare(tmp_path, tmp_path / "one.json", tmp_path / "two.json") == 2
    _refusal(capsys, "patient_scope")
    assert _written(tmp_path) == []


def test_d_a_changed_included_library_refuses_naming_the_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    monkeypatch.chdir(tmp_path)
    snapshot = _snapshot(tmp_path / "snap.duckdb")
    main = tmp_path / "Main.cql"
    main.write_text(MAIN_WITH_INCLUDE)
    includes = tmp_path / "includes"
    includes.mkdir()
    (includes / "Other.cql").write_text("library Other version '1'\nusing FHIR\ncontext Patient\ndefine \"Active\": true\n")
    _run(snapshot, main, tmp_path / "true.json", "--include-dir", str(includes))
    (includes / "Other.cql").write_text("library Other version '1'\nusing FHIR\ncontext Patient\ndefine \"Active\": true // a comment\n")
    _run(snapshot, main, tmp_path / "comment.json", "--include-dir", str(includes))
    assert _compare(tmp_path, tmp_path / "true.json", tmp_path / "comment.json") == 2
    assert "Other" in _refusal(capsys, "libraries")
    assert _written(tmp_path) == []


@pytest.mark.skipif(not FIXTURE.is_dir(), reason="tests/data/ecqm-content-qicore-2025 is absent")
def test_e_changed_suite_fixture_data_refuses_naming_the_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """(e) A ``--suite`` capture of the real measure, then the same measure on a PRIVATE copy of
    its test directory (under ``tmp_path``) in which one fixture resource was changed. The
    tracked fixture files are not touched: everything but that directory is a symlink."""
    from fhir4ds.dqm.tests.conformance import config as suite_config

    monkeypatch.chdir(tmp_path)
    real = FIXTURE
    private = tmp_path / "suite"
    (private / "input").mkdir(parents=True)
    for part in ("cql", "vocabulary"):
        os.symlink(real / "input" / part, private / "input" / part)
    os.symlink(real / "bundles", private / "bundles")
    tests = private / "input" / "tests" / "measure"
    tests.mkdir(parents=True)
    measure_dir = tests / MEASURE
    shutil.copytree(real / "input" / "tests" / "measure" / MEASURE, measure_dir)
    assert cli_main.main([
        "profile", "run", "--suite", "qi-core-2025", "--measure", "CMS50", "--repeats", "1",
        "--output", str(tmp_path / "fixture.json"),
    ]) == 0
    monkeypatch.setattr(suite_config, "SUITE_2025_DIR", private)
    assert cli_main.main([
        "profile", "run", "--suite", "qi-core-2025", "--measure", "CMS50", "--repeats", "1",
        "--output", str(tmp_path / "same.json"),
    ]) == 0
    first = Profile.from_dict(json.loads((tmp_path / "fixture.json").read_text()))
    same = Profile.from_dict(json.loads((tmp_path / "same.json").read_text()))
    assert first.identity.input_identity.fixture.status == MEASURED
    assert first.identity.input_identity.fixture.value == same.identity.input_identity.fixture.value
    assert _compare(tmp_path, tmp_path / "fixture.json", tmp_path / "same.json") == 0
    patient = next(measure_dir.rglob("Patient-*.json"))
    resource = json.loads(patient.read_text())
    resource["gender"] = "male" if resource.get("gender") == "female" else "female"
    patient.write_text(json.dumps(resource))
    shutil.rmtree(tmp_path / "cmp")  # the comparison that passed wrote here; the refusal must not
    assert cli_main.main([
        "profile", "run", "--suite", "qi-core-2025", "--measure", "CMS50", "--repeats", "1",
        "--output", str(tmp_path / "changed.json"),
    ]) == 0
    assert _compare(tmp_path, tmp_path / "fixture.json", tmp_path / "changed.json") == 2
    _refusal(capsys, "fixture")
    assert _written(tmp_path) == []


# (f), (g), (h), (i): equal or unverified inputs compare ---------------------------------------


def _document(tmp_path: Path) -> tuple[dict[str, object], str]:
    document = json.loads((tmp_path / "cmp" / "compare.json").read_text())
    return document, (tmp_path / "cmp" / "compare.md").read_text()


def test_f_value_set_files_in_another_order_compare_without_an_input_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    one = _value_set(tmp_path / "vs" / "a.json", ["A"], "http://test/a")
    two = _value_set(tmp_path / "vs" / "b.json", ["X", "Y"], "http://test/b")
    empty = _value_set(tmp_path / "vs" / "empty.json", [], "http://test/empty")
    _run(snapshot, library, tmp_path / "f.json", "--valuesets", str(one), "--valuesets", str(two), "--valuesets", str(empty))
    _run(snapshot, library, tmp_path / "b.json", "--valuesets", str(empty), "--valuesets", str(two), "--valuesets", str(one))
    assert _compare(tmp_path, tmp_path / "f.json", tmp_path / "b.json") == 0
    document, markdown = _document(tmp_path)
    assert document["inputs_unverified"] is False and document["input_warnings"] == []
    assert "unverified" not in markdown and "WARNING, inputs" not in markdown
    assert "inputs: identical on both sides" in markdown, markdown
    assert "unverified" not in capsys.readouterr().out
    assert document["costs"] is not None


def test_f_the_same_table_through_a_view_and_directly_compare_as_equal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``source_relation`` is the relation the CLI named: its resolved name says ``table`` or
    ``view``; the comparison is on the content digest (rows, column names), so a view that
    projects the same columns is the same input."""
    import duckdb

    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    with duckdb.connect(str(snapshot)) as db:
        db.execute("CREATE VIEW resources_view AS SELECT * FROM resources")
        db.execute("CREATE VIEW other_columns AS SELECT id, resourceType, resource, patient_ref AS patient_id FROM resources")
    _run(snapshot, library, tmp_path / "table.json")
    view = _run(snapshot, library, tmp_path / "view.json", "--source-table", "resources_view")
    relation = view.identity.input_identity.source_relation.relation
    assert relation.value is not None and relation.value.startswith('view "profile_snapshot"."main"."resources_view"')
    assert _compare(tmp_path, tmp_path / "table.json", tmp_path / "view.json") == 0
    assert _document(tmp_path)[0]["inputs_unverified"] is False
    _run(snapshot, library, tmp_path / "columns.json", "--source-table", "other_columns")
    assert _compare(tmp_path, tmp_path / "table.json", tmp_path / "columns.json") == 2


def test_g_native_against_fallback_on_identical_inputs_compares_with_the_engine_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    native = _run(snapshot, library, tmp_path / "native.json")
    fallback = _run(snapshot, library, tmp_path / "fallback.json", "--engine", "fallback")
    assert native.identity.engine.mode != fallback.identity.engine.mode
    assert native.identity.input_identity == fallback.identity.input_identity
    assert _compare(tmp_path, tmp_path / "native.json", tmp_path / "fallback.json") == 0
    document, markdown = _document(tmp_path)
    # PR124-R07 / R2-012: five engine warnings. Two native flags (the fallback loads no
    # bundled engine), then one ``extensions_loaded`` PER name that is loaded on one side only
    # (``cql``, ``fhirpath``: absent from ``duckdb_extensions()`` on the fallback connection),
    # then ``mode``. All five are cost comparability: they all say what runs each function.
    engine = [d for d in document["warnings"] if d["area"] == "engine"]
    assert [d["field"] for d in engine] == [
        "native.fhirpath_cpp", "native.cql_cpp", "extensions_loaded", "extensions_loaded", "mode",
    ]
    assert "'cql' is loaded on one side only" in engine[2]["effect"] and "'fhirpath' is loaded on one side only" in engine[3]["effect"]
    assert {d["kind"] for d in engine} == {"cost_comparability"}
    assert "WARNING, engine [cost_comparability]: mode differs" in markdown, markdown
    assert document["inputs_unverified"] is False and document["input_warnings"] == []
    assert document["costs"] is not None


def test_h_a_field_unavailable_on_one_side_warns_and_compares_unverified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """The after profile is the before profile's artifact with ``patient_scope`` not taken."""
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    _run(snapshot, library, tmp_path / "a.json")
    document = json.loads((tmp_path / "a.json").read_text())
    block = document["identity"]["input_identity"]
    block["patient_scope"] = {"value": None, "status": "unavailable", "source": "sha256 of the sorted patient ids", "reason": "no patient_ids were given"}
    (tmp_path / "b.json").write_text(json.dumps(document))
    assert _compare(tmp_path, tmp_path / "a.json", tmp_path / "b.json") == 0
    result, markdown = _document(tmp_path)
    assert result["inputs_unverified"] is True
    assert [(w["area"], w["field"]) for w in result["input_warnings"]] == [("inputs", "input_identity.patient_scope")]
    assert "inputs unverified" in markdown and "input_identity.patient_scope" in markdown, markdown
    captured = capsys.readouterr()
    assert "WARNING, inputs" in captured.err
    assert "inputs unverified" in captured.out
    assert result["costs"] is not None and result["equivalence"]["comparable"] is True
    # and the other way round: the side that lacks the field is named on its own
    assert _compare(tmp_path, tmp_path / "b.json", tmp_path / "a.json") == 0


def test_h_an_artifact_without_the_block_is_unverified_not_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    _run(snapshot, library, tmp_path / "a.json")
    document = json.loads((tmp_path / "a.json").read_text())
    del document["identity"]["input_identity"]
    (tmp_path / "legacy.json").write_text(json.dumps(document))
    assert _compare(tmp_path, tmp_path / "a.json", tmp_path / "legacy.json") == 0
    result, markdown = _document(tmp_path)
    assert result["inputs_unverified"] is True
    fields = [w["field"] for w in result["input_warnings"]]
    assert fields == [f"input_identity.{name}" for name in ("source_relation", "terminology", "patient_scope", "libraries", "fixture")]
    assert "inputs unverified" in markdown
    assert result["costs"] is not None


def test_i_identical_inputs_compare_with_no_input_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    _run(snapshot, library, tmp_path / "a.json")
    _run(snapshot, library, tmp_path / "b.json")
    assert _compare(tmp_path, tmp_path / "a.json", tmp_path / "b.json") == 0
    document, markdown = _document(tmp_path)
    assert document["input_warnings"] == [] and document["inputs_unverified"] is False
    assert document["warnings"] == []
    assert "unverified" not in markdown and "WARNING" not in markdown, markdown
    out = capsys.readouterr().out
    assert "unverified" not in out and "results equivalent" in out


def test_j_a_refusal_names_every_differing_field_and_nothing_about_the_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    """Two inputs differ at once (the table and the expansion): one line per field, still no
    equivalence statement; the refusal does not depend on the results, which here also differ."""
    monkeypatch.chdir(tmp_path)
    snapshot = _snapshot(tmp_path / "snap.duckdb")
    library = tmp_path / "T.cql"
    library.write_text("library T version '1'\nusing FHIR\ncontext Patient\ndefine \"IP\": exists([Observation])\n")
    import duckdb

    with duckdb.connect(str(snapshot)) as db:
        db.execute("CREATE VIEW with_obs AS SELECT * FROM resources UNION ALL VALUES ('o1', 'Observation', '{\"id\":\"o1\",\"resourceType\":\"Observation\"}', 'p1')")
    three = _value_set(tmp_path / "vs-three.json", ["A", "B", "C"])
    one = _value_set(tmp_path / "vs-one.json", ["A"])
    first = _run(snapshot, library, tmp_path / "p-one.json", "--valuesets", str(one))
    second = _run(snapshot, library, tmp_path / "p-two.json", "--source-table", "with_obs", "--valuesets", str(three))
    assert first.results.rows != second.results.rows  # the results differ too
    assert _compare(tmp_path, tmp_path / "p-one.json", tmp_path / "p-two.json") == 2
    text = _refusal(capsys, "source_relation", "terminology")
    assert text.count("REFUSED") == 2, text
    assert "results" not in text and "differ" not in text.replace("inputs that ran differ", ""), text
    assert _written(tmp_path) == []
