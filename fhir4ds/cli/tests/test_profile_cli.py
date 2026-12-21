"""``fhir4ds profile run|compare|report`` on a snapshot and on a suite fixture (AMUX-312 M4, M5)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import duckdb
import pytest

import fhir4ds.cli.main as cli_main
from fhir4ds.profile.schema import FailureInfo, Profile

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = REPO_ROOT / "tests" / "data" / "ecqm-content-qicore-2025"

TRIVIAL_CQL = """library T version '1'
using FHIR
context Patient
define "IP": Patient.gender = 'female'
"""
PATIENT = {"resourceType": "Patient", "id": "p1", "gender": "female"}


def _snapshot(path: Path) -> Path:
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)")
        db.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", ["p1", "Patient", json.dumps(PATIENT), "p1"])
    return path


def _library(tmp_path: Path) -> Path:
    path = tmp_path / "T.cql"
    path.write_text(TRIVIAL_CQL)
    return path


def _run_snapshot(tmp_path: Path, *extra: str) -> int:
    snapshot = _snapshot(tmp_path / "snap.duckdb")
    return cli_main.main([
        "profile", "run", "--snapshot", str(snapshot), str(_library(tmp_path)), "--workload-id", "tiny-1",
        "--population", "IP=IP", "--repeats", "1", "--output", str(tmp_path / "out" / "profile.json"), *extra,
    ])


def test_run_then_report_in_a_temporary_directory(tmp_path: Path, capsys) -> None:
    assert _run_snapshot(tmp_path) == 0
    artifact = tmp_path / "out" / "profile.json"
    profile = Profile.from_dict(json.loads(artifact.read_text()))
    assert profile.error is None
    assert profile.identity.workload["workload_id"] == "tiny-1"
    assert profile.identity.workload["snapshot"]["kind"] == "file"
    assert profile.identity.engine.mode == "native"
    assert profile.results.status.value == 1
    assert "on native engine" in capsys.readouterr().out
    assert cli_main.main(["profile", "report", str(artifact)]) == 0
    markdown = (tmp_path / "out" / "profile.md").read_text()
    html = (tmp_path / "out" / "index.html").read_text()
    assert markdown.startswith("Profile of 'tiny-1'")
    assert "<script" not in html and "<style" not in html
    # --output-dir writes the two files elsewhere
    assert cli_main.main(["profile", "report", str(artifact), "--output-dir", str(tmp_path / "elsewhere")]) == 0
    assert (tmp_path / "elsewhere" / "index.html").is_file()


def test_engine_fallback_is_stated_in_the_artifact(tmp_path: Path) -> None:
    assert _run_snapshot(tmp_path, "--engine", "fallback") == 0
    profile = Profile.from_dict(json.loads((tmp_path / "out" / "profile.json").read_text()))
    assert profile.identity.run.requested_engine == "fallback"
    assert profile.identity.engine.mode == "fallback"
    assert profile.identity.engine.native.fhirpath_cpp is False
    assert profile.error is None


def test_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = _snapshot(tmp_path / "snap.duckdb")
    library = _library(tmp_path)
    base = ["profile", "run", "--snapshot", str(snapshot), str(library), "--workload-id", "w"]
    out = str(tmp_path / "p.json")
    # 2: no population, no workload id, two datasets, a negative repeat count, an output that is the snapshot
    assert cli_main.main([*base, "--output", out]) == 2
    with pytest.raises(SystemExit) as raised:  # the parser refuses both datasets at once
        cli_main.main([*base, "--population", "IP=IP", "--output", out, "--suite", "qi-core-2025", "--measure", "CMS50"])
    assert raised.value.code == 2
    assert cli_main.main([*base, "--population", "IP=IP", "--output", out, "--repeats", "-1"]) == 2
    assert cli_main.main([*base, "--population", "IP=IP", "--output", str(snapshot)]) == 2
    assert cli_main.main(["profile", "run", "--suite", "qi-core-2025", "--output", out]) == 2
    assert cli_main.main(["profile", "report", str(tmp_path / "missing.json")]) == 2
    (tmp_path / "not-a-profile.json").write_text("{}")
    assert cli_main.main(["profile", "report", str(tmp_path / "not-a-profile.json")]) == 2
    assert not (tmp_path / "p.json").exists()
    # 1: the statement failed; the artifact is still written with the failure recorded
    from fhir4ds.profile import capture as capture_module
    from fhir4ds.profile.tests.test_capture import _TINY_IDENTITY, _tiny

    good, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    failed = dataclasses.replace(good, error=FailureInfo("execute", "BinderException", "nope"),
                                 sql=None, definitions=[], ctes=[])
    monkeypatch.setattr(capture_module, "capture_profile", lambda *a, **k: failed)
    assert cli_main.main([*base, "--population", "IP=IP", "--output", out]) == 1
    written = Profile.from_dict(json.loads((tmp_path / "p.json").read_text()))
    assert written.error is not None and written.error.stage == "execute"


@pytest.mark.skipif(not FIXTURE.is_dir(), reason="tests/data/ecqm-content-qicore-2025 is absent")
@pytest.mark.parametrize("engine", ["native", "fallback"])
def test_a_suite_fixture_measure(tmp_path: Path, engine: str) -> None:
    out = tmp_path / "cms50.json"
    assert cli_main.main([
        "profile", "run", "--suite", "qi-core-2025", "--measure", "CMS50", "--engine", engine,
        "--repeats", "1", "--output", str(out),
    ]) == 0
    profile = Profile.from_dict(json.loads(out.read_text()))
    assert profile.error is None, profile.error
    assert profile.identity.workload["workload_id"] == "CMS50"
    assert profile.identity.workload["snapshot"] == {"kind": "named", "name": "qi-core-2025 fixture"}
    assert profile.identity.engine.mode == engine
    assert len(profile.definitions) == 17 and profile.identity.run.patient_count.value == 33
    assert profile.identity.workload["terminology"]
    assert cli_main.main(["profile", "report", str(out)]) == 0
    first = (tmp_path / "profile.md").read_text().splitlines()[0]
    assert ("NATIVE engine" if engine == "native" else "FALLBACK engine") in first


def _two_profiles(tmp_path: Path) -> tuple[Path, Path]:
    assert _run_snapshot(tmp_path) == 0
    first = tmp_path / "out" / "profile.json"
    second = tmp_path / "second.json"
    second.write_text(first.read_text())
    return first, second


def _compare(tmp_path: Path, before: Path, after: Path) -> int:
    return cli_main.main(["profile", "compare", str(before), str(after), "--out", str(tmp_path / "cmp")])


def test_compare_run_report_compare_in_a_temporary_directory(tmp_path: Path, capsys) -> None:
    """Exit 0: the same profile twice, after run and report; no stage above the noise band."""
    before, after = _two_profiles(tmp_path)
    assert cli_main.main(["profile", "report", str(before)]) == 0
    assert _compare(tmp_path, before, after) == 0
    out = capsys.readouterr().out
    assert "results: results equivalent" in out
    document = json.loads((tmp_path / "cmp" / "compare.json").read_text())
    markdown = (tmp_path / "cmp" / "compare.md").read_text()
    assert document["exit_code"] == 0 and document["equivalence"]["cls"] == "same"
    assert document["warnings"] == [] and document["costs"] is not None
    assert all(stage["verdict"] == "within noise" for stage in document["costs"]["stages"]), document["costs"]["stages"]
    assert "within noise" in markdown and "WARNING" not in markdown
    assert (tmp_path / "out" / "index.html").is_file()


def test_compare_exit_2_refuses_without_a_cost_table(tmp_path: Path, capsys) -> None:
    before, after = _two_profiles(tmp_path)
    out = tmp_path / "cmp"
    # another workload identity: the snapshot
    doc = json.loads(after.read_text())
    doc["identity"]["workload"]["snapshot"] = {"kind": "named", "name": "other"}
    after.write_text(json.dumps(doc))
    assert _compare(tmp_path, before, after) == 2
    assert "REFUSED, snapshot" in capsys.readouterr().err
    assert not out.exists()  # no compare.md, no cost table
    # a profile of another schema major version is refused by the reader, its version named
    after.write_text(json.dumps({**json.loads(before.read_text()), "schema_version": "2.0"}))
    assert _compare(tmp_path, before, after) == 2
    assert "schema version '2.0'" in capsys.readouterr().err
    assert not out.exists()
    assert _compare(tmp_path, before, tmp_path / "missing.json") == 2
    assert not out.exists()


def test_compare_exit_1_when_the_results_differ(tmp_path: Path) -> None:
    before, after = _two_profiles(tmp_path)
    doc = json.loads(after.read_text())
    # another result for the same workload: a patient who is not in the initial population
    doc["results"]["rows"][0][doc["results"]["columns"].index("IP")] = "false"
    from fhir4ds.dqm.tests.conformance.content_digest import measure_content

    columns = doc["results"]["columns"]
    doc["results"]["content"] = measure_content(
        [dict(zip(columns, (json.loads(c) for c in row), strict=True)) for row in doc["results"]["rows"]]
    )
    after.write_text(json.dumps(doc))
    assert _compare(tmp_path, before, after) == 1
    document = json.loads((tmp_path / "cmp" / "compare.json").read_text())
    markdown = (tmp_path / "cmp" / "compare.md").read_text()
    assert document["exit_code"] == 1 and document["equivalence"]["cls"] == "content"
    assert document["costs"] is None and [c["name"] for c in document["equivalence"]["moved_columns"]] == ["IP"]
    assert "not comparable" in markdown and "## Stages" not in markdown


def test_compare_output_may_not_be_an_input(tmp_path: Path) -> None:
    before, after = _two_profiles(tmp_path)
    assert cli_main.main(["profile", "compare", str(before), str(after), "--out", str(tmp_path / "out")]) == 0
    snapshot = tmp_path / "snap.duckdb"
    assert cli_main.main(["profile", "compare", str(snapshot), str(after), "--out", str(tmp_path / "cmp")]) == 2


def _snapshot_with_columns(path: Path, columns: str, row: list[str]) -> Path:
    with duckdb.connect(str(path)) as db:
        db.execute(f"CREATE TABLE resources({columns})")
        db.execute(f"INSERT INTO resources VALUES ({', '.join('?' * len(row))})", row)
    return path


def test_a_snapshot_table_without_the_resource_column_is_refused_by_name(tmp_path: Path, capsys) -> None:
    """REV-B: a typed exit 2 naming the table and the missing columns, never a raw traceback."""
    snapshot = _snapshot_with_columns(tmp_path / "snap.duckdb", "id VARCHAR, resourceType VARCHAR, patient_ref VARCHAR", ["p1", "Patient", "p1"])
    out = tmp_path / "p.json"
    assert cli_main.main([
        "profile", "run", "--snapshot", str(snapshot), str(_library(tmp_path)), "--workload-id", "tiny-1",
        "--population", "IP=IP", "--output", str(out),
    ]) == 2
    err = capsys.readouterr().err
    assert err.startswith("fhir4ds profile: table 'resources' of the snapshot ")
    assert "lacks the column(s) resource;" in err and not out.exists()
    # a table with several columns missing names them all
    snapshot = _snapshot_with_columns(tmp_path / "snap2.duckdb", "patient_id VARCHAR", ["p1"])
    assert cli_main.main([
        "profile", "run", "--snapshot", str(snapshot), str(_library(tmp_path)), "--workload-id", "tiny-1",
        "--population", "IP=IP", "--output", str(out),
    ]) == 2
    err = capsys.readouterr().err
    assert "table 'resources' of the snapshot " in err and "id, resourceType, resource" in err


def test_translate_only_refuses_every_explicit_repeats_but_zero(tmp_path: Path, capsys) -> None:
    """The message says "pass no other --repeats": so `--repeats 5` is refused like `--repeats 3`;
    no `--repeats` and `--repeats 0` are accepted."""
    snapshot = _snapshot(tmp_path / "snap.duckdb")
    base = ["profile", "run", "--snapshot", str(snapshot), str(_library(tmp_path)), "--workload-id", "tiny-1",
            "--population", "IP=IP", "--translate-only", "--output", str(tmp_path / "p.json")]
    for refused in ("5", "3", "1"):
        assert cli_main.main([*base, "--repeats", refused]) == 2, refused
        assert "pass no other --repeats" in capsys.readouterr().err
        assert not (tmp_path / "p.json").exists()
    assert cli_main.main([*base, "--repeats", "0"]) == 0
    profile = Profile.from_dict(json.loads((tmp_path / "p.json").read_text()))
    assert profile.identity.run.repeats == 0 and profile.stages.plan_ms.status == "unavailable"
    (tmp_path / "p.json").unlink()
    assert cli_main.main(base) == 0
    assert Profile.from_dict(json.loads((tmp_path / "p.json").read_text())).identity.run.repeats == 0
    # without --translate-only the default is still 5
    assert cli_main.main([b for b in base if b != "--translate-only"]) == 0
    assert Profile.from_dict(json.loads((tmp_path / "p.json").read_text())).identity.run.repeats == 5


def test_source_table_help_says_the_name_is_unqualified(tmp_path: Path, capsys) -> None:
    """REV-009: ``main.resources`` is refused by the code (the whole argument is one table name),
    so the help must ask for an unqualified name."""
    with pytest.raises(SystemExit):
        cli_main.main(["profile", "run", "--help"])
    help_text = capsys.readouterr().out
    options = help_text[help_text.index("options:"):]
    start = options.index("--source-table TABLE")
    own_help = options[start:start + 300]
    assert "unqualified" in own_help and "main schema" in own_help
    # the refusal itself names the argument and the schema it looked in
    snapshot = _snapshot(tmp_path / "snap.duckdb")
    assert cli_main.main([
        "profile", "run", "--snapshot", str(snapshot), str(_library(tmp_path)), "--workload-id", "tiny-1",
        "--population", "IP=IP", "--source-table", "main.resources", "--output", str(tmp_path / "p.json"),
    ]) == 2
    assert "no table 'main.resources' in its main schema" in capsys.readouterr().err
