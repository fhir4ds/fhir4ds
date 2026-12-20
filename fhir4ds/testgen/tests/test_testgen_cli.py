"""CLI tests for ``fhir4ds testgen``: wiring, loaders, exit codes, round trip."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fhir4ds.cli.main import main
from fhir4ds.testgen.cli import (
    load_fixtures,
    load_valuesets,
    narrow_valuesets,
    referenced_valueset_urls,
)

from .conftest import CQL, FHIRHELPERS, PARAMETERS, POPULATIONS, VALUESET, fixtures, observation


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture()
def workspace(tmp_path):
    """Library, include, value set and two seed patients in MADiE layout."""
    (tmp_path / "inc").mkdir()
    (tmp_path / "library.cql").write_text(CQL, encoding="utf-8")
    (tmp_path / "inc" / "FHIRHelpers.cql").write_text(
        FHIRHELPERS.read_text(encoding="utf-8"), encoding="utf-8"
    )
    _write(tmp_path / "valuesets.json", VALUESET)
    for patient_id, fixture in fixtures().items():
        for rid, resource in fixture.items():
            _write(
                tmp_path / "data" / patient_id / f"{resource['resourceType']}-{rid}.json", resource
            )
    return tmp_path


def _common(ws: Path, populations=POPULATIONS, *, parameters=True):
    args = [
        "--library",
        str(ws / "library.cql"),
        "--include-dir",
        str(ws / "inc"),
        "--data",
        str(ws / "data"),
        "--valueset",
        str(ws / "valuesets.json"),
    ]
    if parameters:
        args += ["--parameters", json.dumps(PARAMETERS)]
    return args + ["--populations", json.dumps(populations)]


# -- loaders ----------------------------------------------------------------


def test_load_fixtures_directory_per_patient_and_expects_a_patient(tmp_path):
    fixture = fixtures()["p1"]
    bundle_case = {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [{"resource": r, "request": {"method": "PUT"}} for r in fixture.values()]
        + [
            {
                "resource": {
                    "resourceType": "MeasureReport",
                    "id": "mr1",
                    "status": "complete",
                    "type": "summary",
                    "measure": "http://example.org/m",
                }
            }
        ],
    }
    _write(tmp_path / "cases" / "case-a" / "case.json", bundle_case)
    _write(
        tmp_path / "cases" / "case-b" / "Patient-p2.json", {"resourceType": "Patient", "id": "p2"}
    )
    _write(tmp_path / "cases" / "case-b" / "stray.json", {"resourceType": "Observation", "id": "x"})
    loaded, skipped = load_fixtures([str(tmp_path / "cases")])
    assert set(loaded) == {"p1", "p2"}
    assert "mr1" not in loaded["p1"], "authored MeasureReports are expectations, not data"
    assert loaded["p1"]["o1"]["resourceType"] == "Observation"


def test_load_fixtures_splits_multi_patient_ndjson_by_subject(tmp_path):
    lines = [
        {"resourceType": "Patient", "id": "a"},
        observation("oa", "a"),
        {"resourceType": "Patient", "id": "b"},
        observation("ob", "b"),
        {"resourceType": "Observation", "id": "orphan"},
    ]
    (tmp_path / "all.ndjson").write_text("\n".join(json.dumps(r) for r in lines), encoding="utf-8")
    loaded, skipped = load_fixtures([str(tmp_path / "all.ndjson")])
    assert set(loaded) == {"a", "b"}
    assert set(loaded["a"]) == {"a", "oa"} and set(loaded["b"]) == {"b", "ob"}
    assert skipped and "orphan" in skipped[0]


def test_load_fixtures_follows_symlinked_directories(tmp_path, workspace):
    link = tmp_path / "linked"
    link.symlink_to(workspace / "data", target_is_directory=True)
    loaded, _ = load_fixtures([str(link)])
    assert set(loaded) == {"p1", "p2"}


def test_valuesets_are_narrowed_to_what_the_libraries_declare(tmp_path):
    other = {**VALUESET, "id": "other", "url": "http://example.org/vs/other"}
    (tmp_path / "vs.ndjson").write_text(
        "\n".join(json.dumps(v) for v in (VALUESET, other)), encoding="utf-8"
    )
    assert load_valuesets([str(tmp_path / "vs.ndjson")]) == [VALUESET, other]
    urls = referenced_valueset_urls({"TestGenDemo": CQL})
    assert urls == {VALUESET["url"]}
    assert narrow_valuesets([VALUESET, other], urls) == [VALUESET]


# -- wiring and exit codes ----------------------------------------------------


def test_testgen_is_registered_with_three_verbs(capsys):
    with pytest.raises(SystemExit):
        main(["testgen", "--help"])
    text = capsys.readouterr().out
    for verb in ("coverage", "generate", "replay"):
        assert verb in text


def test_invalid_input_exits_2(workspace, capsys):
    assert (
        main(
            [
                "testgen",
                "coverage",
                *_common(workspace),
                "--library",
                str(workspace / "missing.cql"),
            ]
        )
        == 2
    )
    assert main(["testgen", "coverage", *_common(workspace), "--parameters", "not-json"]) == 2
    assert "ERROR" in capsys.readouterr().err


def test_unknown_population_is_invalid_input_and_exits_2(workspace, capsys):
    """A population naming a define the library lacks is a misconfiguration:
    invalid input (exit 2) with a precise diagnostic — never a silent empty run."""
    bad = {"Denominator": "No Such Define"}
    code = main(
        ["testgen", "coverage", *_common(workspace, bad), "--out", str(workspace / "cov.json")]
    )
    assert code == 2
    assert "does not define: ['No Such Define']" in capsys.readouterr().err


def test_evaluation_failures_exit_1_with_the_diagnostic(workspace, capsys):
    """Regression: evaluation failures used to be reported as 'not exercised'
    with exit 0. Omitting a required CQL parameter fails every evaluation."""
    without_parameters = _common(workspace, parameters=False)
    report_path = workspace / "cov.json"
    assert main(["testgen", "coverage", *without_parameters, "--out", str(report_path)]) == 1
    assert "2 of 2 patients failed to evaluate" in capsys.readouterr().err
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert len(report["errors"]) == 2
    assert "has no supplied value" in report["errors"][0]["diagnostics"][0]
    assert report["header"]["exercised"] == 0


def test_coverage_generate_replay_round_trip(workspace, capsys):
    out = workspace / "out"
    common = _common(workspace)
    period = ["--period-start", "2025-01-01", "--period-end", "2025-12-31"]

    assert main(["testgen", "coverage", *common, "--out", str(workspace / "cov.json")]) == 0
    report = json.loads((workspace / "cov.json").read_text(encoding="utf-8"))
    assert report["schema"] == 1 and report["errors"] == []
    assert report["fixtures"]["used"] == 2 and report["fixtures"]["valuesets"] == 1
    assert {dp["population"] for dp in report["decision_points"] if dp["population"]} == set(
        POPULATIONS
    )

    assert main(["testgen", "generate", *common, *period, "--out", str(out)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["stats"]["applied"] > 0 and summary["errors"] == []
    assert summary["verify_cases"] == 0, "v0 labels no expectations"
    assert (out / "candidates.json").exists() and (out / "tests.json").exists()
    written = sorted(p.name for p in (out / "fixtures").glob("*.ndjson"))
    candidates = json.loads((out / "candidates.json").read_text())["candidates"]
    assert written == sorted(
        f"{c['patient_id']}.ndjson" for c in candidates if c["status"] == "needs_review"
    )
    assert json.loads((out / "tests.json").read_text(encoding="utf-8")) == {
        "schema": 1,
        "cases": [],
    }

    # replay from the same seeds reproduces every recorded result exactly
    assert (
        main(
            [
                "testgen",
                "replay",
                *common,
                "--candidates",
                str(out / "candidates.json"),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    replay = json.loads(capsys.readouterr().out)
    assert replay == {
        "schema": 1,
        "ok": True,
        "replayed": summary["stats"]["applied"],
        "mismatches": 0,
    }


def test_generate_output_is_byte_identical_across_runs(workspace):
    outs = []
    for name in ("run-a", "run-b"):
        out = workspace / name
        assert (
            main(
                [
                    "testgen",
                    "generate",
                    *_common(workspace),
                    "--period-start",
                    "2025-01-01",
                    "--period-end",
                    "2025-12-31",
                    "--out",
                    str(out),
                ]
            )
            == 0
        )
        outs.append(out)
    for relative in (
        "candidates.json",
        "coverage_before.json",
        "coverage_after.json",
        "tests.json",
    ):
        assert (outs[0] / relative).read_bytes() == (outs[1] / relative).read_bytes(), relative
    for fixture in sorted((outs[0] / "fixtures").glob("*.ndjson")):
        assert fixture.read_bytes() == (outs[1] / "fixtures" / fixture.name).read_bytes()
