"""PR124-R01 (PART 1) through the CLI: ``identity.input_identity`` binds to the actual inputs.

Reproduction A (another ``--source-table`` on one snapshot file) and B (another ValueSet
expansion under the same URL) compared equal before the block existed; the block now carries
the difference. Every test runs in ``tmp_path`` and keeps its inputs and outputs there.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

import fhir4ds.cli.main as cli_main
from fhir4ds.profile.schema import MEASURED, UNAVAILABLE, Profile

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "tests" / "data" / "ecqm-content-qicore-2025"

LIBRARY = """library T version '1'
using FHIR
context Patient
define "IP": Patient.gender = 'female'
"""
PATIENT = {"resourceType": "Patient", "id": "p1", "gender": "female"}
MAIN_WITH_INCLUDE = """library Main version '1'
using FHIR
include Other version '1' called O
context Patient
define "IP": O."Active"
"""
OTHER_TRUE = "library Other version '1'\nusing FHIR\ncontext Patient\ndefine \"Active\": true\n"
OTHER_FALSE = "library Other version '1'\nusing FHIR\ncontext Patient\ndefine \"Active\": false\n"


def _snapshot(
    path: Path, extra: list[tuple[str, dict, str]] | None = None, alternate: bool = False
) -> Path:
    """``resources`` with one female Patient/p1, then each ``(id, resource, patient_ref)`` of
    ``extra``; with ``alternate``: a copy of the table plus one Observation of p1."""
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)")
        db.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", ["p1", "Patient", json.dumps(PATIENT), "p1"])
        for resource_id, resource, patient_ref in extra or []:
            db.execute("INSERT INTO resources VALUES (?, ?, ?, ?)",
                       [resource_id, resource["resourceType"], json.dumps(resource), patient_ref])
        if alternate:
            db.execute("CREATE TABLE alternate AS SELECT * FROM resources")
            db.execute("INSERT INTO alternate VALUES (?, ?, ?, ?)",
                       ["o1", "Observation", json.dumps({"id": "o1", "resourceType": "Observation"}), "p1"])
    return path


def _library(tmp_path: Path, text: str = LIBRARY) -> Path:
    path = tmp_path / "T.cql"
    path.write_text(text)
    return path


def _value_set(path: Path, codes: list[str], url: str = "http://test/vs") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "resourceType": "ValueSet", "url": url, "status": "active",
        "expansion": {"contains": [{"system": "http://s", "code": code} for code in codes]},
    }))
    return path


def _run(snapshot: Path, library: Path, output: Path, *extra: str) -> Profile:
    assert cli_main.main([
        "profile", "run", "--snapshot", str(snapshot), str(library), "--workload-id", "tiny",
        "--population", "IP=IP", "--repeats", "1", *extra, "--output", str(output),
    ]) == 0
    return Profile.from_dict(json.loads(output.read_text()))


def _block(profile: Profile) -> dict[str, object]:
    return profile.identity.input_identity.to_dict()


def test_two_captures_of_unchanged_inputs_have_equal_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    first = _block(_run(snapshot, library, tmp_path / "a.json"))
    second = _block(_run(snapshot, library, tmp_path / "b.json"))
    assert first == second
    assert first["source_relation"]["relation"]["value"].startswith(  # type: ignore[index,union-attr]
        'table "profile_snapshot"."main"."resources"')
    assert first["fixture"]["status"] == UNAVAILABLE  # type: ignore[index]
    assert first["fixture"]["reason"].startswith("not a suite fixture")  # type: ignore[index]


def test_another_source_table_on_the_same_file_gives_another_relation_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduction A: the file hash is the same, the selected relation is not."""
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb", alternate=True), _library(tmp_path)
    resources = _block(_run(snapshot, library, tmp_path / "resources.json"))
    alternate = _block(_run(snapshot, library, tmp_path / "alternate.json", "--source-table", "alternate"))
    assert resources["source_relation"]["row_count"]["value"] == 1  # type: ignore[index]
    assert alternate["source_relation"]["row_count"]["value"] == 2  # type: ignore[index]
    assert alternate["source_relation"]["content_sha256"]["value"] \
        != resources["source_relation"]["content_sha256"]["value"]  # type: ignore[index]
    assert 'alternate"' in alternate["source_relation"]["relation"]["value"]  # type: ignore[index]


def test_a_changed_expansion_under_the_same_url_gives_another_terminology_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduction B: same URL, same workload identity, more members."""
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    one = _value_set(tmp_path / "one.json", ["A"])
    three = _value_set(tmp_path / "three.json", ["A", "B", "C"])
    first = _run(snapshot, library, tmp_path / "one-profile.json", "--valuesets", str(one))
    second = _run(snapshot, library, tmp_path / "three-profile.json", "--valuesets", str(three))
    assert first.identity.workload["terminology"] == second.identity.workload["terminology"]
    first_block, second_block = _block(first), _block(second)
    assert second_block["terminology"]["member_count"]["value"] == 3  # type: ignore[index]
    assert second_block["terminology"]["content_sha256"]["value"] != first_block["terminology"]["content_sha256"]["value"]  # type: ignore[index]
    assert second_block["source_relation"] == first_block["source_relation"]


def test_value_set_files_in_another_order_give_the_same_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    snapshot, library = _snapshot(tmp_path / "snap.duckdb"), _library(tmp_path)
    first = _value_set(tmp_path / "vs" / "a.json", ["A"], "http://test/a")
    second = _value_set(tmp_path / "vs" / "b.json", ["X", "Y"], "http://test/b")
    empty = _value_set(tmp_path / "vs" / "empty.json", [], "http://test/empty")
    forward = _run(snapshot, library, tmp_path / "f.json", "--valuesets", str(first), "--valuesets", str(second), "--valuesets", str(empty))
    backward = _run(snapshot, library, tmp_path / "b.json", "--valuesets", str(empty), "--valuesets", str(second), "--valuesets", str(first))
    assert _block(forward)["terminology"] == _block(backward)["terminology"]
    assert _block(forward)["terminology"]["value_set_count"]["value"] == 3  # type: ignore[index]
    only_two = _run(snapshot, library, tmp_path / "t.json", "--valuesets", str(first), "--valuesets", str(second))
    assert _block(only_two)["terminology"]["content_sha256"]["value"] \
        != _block(forward)["terminology"]["content_sha256"]["value"]  # type: ignore[index]


def test_another_patient_scope_gives_another_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    library = _library(tmp_path)
    one = _snapshot(tmp_path / "one.duckdb")
    two = _snapshot(tmp_path / "two.duckdb", extra=[
        ("p2", {"resourceType": "Patient", "id": "p2", "gender": "male"}, "p2"),
    ])
    first = _block(_run(one, library, tmp_path / "one.json"))["patient_scope"]
    second = _block(_run(two, library, tmp_path / "two.json"))["patient_scope"]
    assert first["status"] == second["status"] == MEASURED and first["value"] != second["value"]  # type: ignore[index]


def test_a_changed_included_library_changes_its_libraries_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    snapshot = _snapshot(tmp_path / "snap.duckdb")
    main = tmp_path / "Main.cql"
    main.write_text(MAIN_WITH_INCLUDE)
    includes = tmp_path / "includes"
    includes.mkdir()
    (includes / "Other.cql").write_text(OTHER_TRUE)
    first = _run(snapshot, main, tmp_path / "true.json", "--include-dir", str(includes))
    again = _run(snapshot, main, tmp_path / "again.json", "--include-dir", str(includes))
    assert _block(first)["libraries"] == _block(again)["libraries"]
    aliases = [lib["alias"] for lib in _block(first)["libraries"]]  # type: ignore[index]
    assert aliases == ["Main", "Other"]
    (includes / "Other.cql").write_text(OTHER_FALSE)
    changed = _run(snapshot, main, tmp_path / "false.json", "--include-dir", str(includes))
    assert _block(changed)["libraries"][0] == _block(first)["libraries"][0]  # type: ignore[index]
    assert _block(changed)["libraries"][1]["sha256"]["value"] != _block(first)["libraries"][1]["sha256"]["value"]  # type: ignore[index]


@pytest.mark.skipif(not FIXTURE.is_dir(), reason="tests/data/ecqm-content-qicore-2025 is absent")
def test_two_captures_of_a_suite_measure_have_equal_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    profiles = []
    for name in ("first.json", "second.json"):
        assert cli_main.main([
            "profile", "run", "--suite", "qi-core-2025", "--measure", "CMS50", "--repeats", "1",
            "--output", str(tmp_path / name),
        ]) == 0
        profiles.append(Profile.from_dict(json.loads((tmp_path / name).read_text())))
    first, second = (_block(profile) for profile in profiles)
    assert first == second
    assert first["fixture"]["status"] == MEASURED and first["fixture"]["value"]  # type: ignore[index]
    relation = first["source_relation"]["relation"]["value"]  # type: ignore[index]
    assert "resources" in relation and relation.startswith(("table ", "view "))  # type: ignore[union-attr]
    assert first["terminology"]["value_set_count"]["value"] > 0  # type: ignore[index]
    libraries = first["libraries"]
    assert len(libraries) > 1  # type: ignore[arg-type]
    aliases = [lib["alias"] for lib in libraries]  # type: ignore[index,union-attr]
    assert aliases[1:] == sorted(aliases[1:]) and aliases[0] not in aliases[1:]  # type: ignore[index,union-attr]
    assert first["terminology"]["content_sha256"]["value"] != second["terminology"]["content_sha256"].get("x")  # type: ignore[index]
