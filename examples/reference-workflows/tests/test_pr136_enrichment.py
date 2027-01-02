"""PR136-R04: the enrichment stage runs the public command and proves the three policies on the OUTPUT.

On the PR head the stage invoked ``python -m fhir4ds.enrichment.cli run``, a module with no entry
point (exit 0, nothing written), ran the ``off`` baseline WITH the product's default policy, and checked
only the ``(resourceType, id)`` set (evidence/before.md). The service itself (medterm4ds 0.0.18+) is not
not depended on here, so the checks are proven with a stub
standing behind the SAME seams the stage uses: ``_medterm_available``, ``_enrichment_service`` and
``_run_enrich`` (the command runner). Nothing is skipped.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"

pytestmark = pytest.mark.integration


def _load():
    spec = importlib.util.spec_from_file_location("run_reference_workflows", ROOT / "run_reference_workflows.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner():
    return _load()


def test_the_stage_invokes_the_public_command_and_that_command_answers_help():
    """``fhir4ds.enrichment.cli`` only defines the sub-command; ``fhir4ds.cli`` dispatches it."""
    runner = _load()
    assert runner.ENRICH_COMMAND == ("-m", "fhir4ds.cli", "enrich", "run")
    environment = {**os.environ, "PYTHONPATH": str(ROOT.parents[1])}
    proc = subprocess.run([sys.executable, *runner.ENRICH_COMMAND, "--help"], capture_output=True, text=True, check=False, env=environment)
    assert proc.returncode == 0 and "enrichment" in proc.stdout and "--policy" in proc.stdout, proc.stdout + proc.stderr


def test_a_module_without_an_entry_point_cannot_stand_in_for_the_command(runner, tmp_path, monkeypatch):
    """The exact hole of the review: a command that exits 0 and writes nothing is a failed stage, never a pass."""
    _service(runner, monkeypatch, lambda argv, environment: subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(runner, "ENRICH_COMMAND", ("-m", "fhir4ds.enrichment.cli", "run"))
    stage = runner.Stage("enrichment", "test")
    runner.run_enrichment(FIXTURE, tmp_path, stage, Path("/tmp/opencode/pr136-no-such-terminology.duckdb"))
    failed = [c["name"] for c in stage.checks if not c["ok"]]
    assert stage.status == "failed" and len(failed) == 2 and all("wrote every artifact" in name for name in failed)
    assert {c["detail"][0] for c in stage.checks if not c["ok"]} == {"enriched.ndjson was not written"}


def _service(runner, monkeypatch, command):
    monkeypatch.setattr(runner, "_medterm_available", lambda: None)
    monkeypatch.setattr(runner, "_enrichment_service", lambda: {"medterm4ds_version": "0.0.18-test", "medterm4ds_file": "/stub/medterm4ds/__init__.py", "enrichment_service_file": "/stub/medterm4ds/services/enrichment.py"})
    monkeypatch.setattr(runner, "_run_enrich", command)


def _option(argv: str, flag: str) -> Path:
    return Path(argv[argv.index(flag) + 1])


def _first_coding_source(resources):
    """The first resource with a SNOMED coding: (resource index, the CodeableConcept holding it)."""
    for index, resource in enumerate(resources):
        for name, value in resource.items():
            if name == "code" and isinstance(value, dict) and any(c.get("system") == "http://snomed.info/sct" for c in value.get("coding") or []):
                return index, value
    raise AssertionError("the tutorial tier has a SNOMED-coded code")


def _provenance(source_code: str, **override) -> dict:
    fields = {"outcome": "auto_enriched", "terminology-release": "v-test", "policy-digest": "digest-test", "relationship": "equivalent", "source-system": "http://snomed.info/sct", "source-code": source_code, **override}
    return {"url": "https://fhir4ds.com/fhir/StructureDefinition/terminology-enrichment", "extension": [{"url": key, "valueString": value} for key, value in fields.items()]}


def _writer(runner, *, candidates_add: bool = False, on_mode: str = "faithful"):
    """A command runner that reads the policy the stage passes and writes the artifacts of one run."""

    def command(argv: str, environment: dict) -> subprocess.CompletedProcess:
        time.sleep(1.1)  # the freshness check compares whole seconds
        target = _option(argv, "--out")
        target.mkdir(parents=True)
        policy = json.loads(_option(argv, "--policy").read_text())
        automatic = any(entry.get("mode") == "automatic" for entry in policy["catalogue"])
        clean = [json.loads(line) for line in _option(argv, "--input").read_text().splitlines() if line.strip()]
        enriched = copy.deepcopy(clean)
        index, concept = _first_coding_source(clean)
        source_code = concept["coding"][0]["code"]
        applied: list[list[str]] = [[] for _ in clean]
        if automatic or candidates_add:
            coding = {"system": "http://hl7.org/fhir/sid/icd-10-cm", "code": "Z00.00", "userSelected": False, "extension": [_provenance(source_code)]}
            if on_mode == "no-provenance":
                coding = {"system": "http://hl7.org/fhir/sid/icd-10-cm", "code": "Z00.00"}
            elif on_mode == "related":
                coding["extension"] = [_provenance(source_code, relationship="related-to")]
            elif on_mode == "other-release":
                coding["extension"] = [_provenance(source_code, **{"terminology-release": "v-other"})]
            if on_mode == "removes-coding":
                enriched[index]["code"]["coding"] = [coding]
            else:
                enriched[index]["code"]["coding"].append(coding)
        if automatic:
            applied[index] = ["Z00.00"]
        entries = [{"resource_ref": f"{r['resourceType']}/{r['id']}", "path": "code", "system": "http://snomed.info/sct", "code": r.get("code", {}).get("coding", [{}])[0].get("code") if isinstance(r.get("code"), dict) else None, "outcome": "auto_enriched" if applied[i] else "unresolved", "applied_codes": applied[i]} for i, r in enumerate(clean)]
        (target / "enriched.ndjson").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in enriched))
        (target / "enrichment_run.json").write_text(json.dumps({"schema_version": 1, "terminology_release": "v-test", "policy_digest": "digest-test", "entries": entries}))
        (target / "conceptmap.json").write_text("{}\n")
        (target / "findings.json").write_text(json.dumps({"schema_version": 1, "findings": []}))
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    return command


def _stage(runner, tmp_path, **stub) -> object:
    stage = runner.Stage("enrichment", "test")
    runner.run_enrichment(FIXTURE, tmp_path / "out", stage, Path("/tmp/opencode/pr136-terminology.duckdb"))
    stage.finish()
    return stage


def test_a_faithful_run_passes_the_three_policies_and_the_off_baseline_invokes_nothing(runner, tmp_path, monkeypatch):
    calls = []
    inner = _writer(runner)

    def command(argv, environment):
        calls.append(argv)
        return inner(argv, environment)

    _service(runner, monkeypatch, command)
    stage = _stage(runner, tmp_path)
    assert stage.status == "ran", [(c["name"], c["detail"]) for c in stage.checks if not c["ok"]]
    names = [c["name"] for c in stage.checks]
    assert "enrichment_off: the unchanged source is the baseline (no invocation, nothing added)" in names
    assert sorted(Path(_option(argv, "--out")).name for argv in calls) == ["enrichment_candidate_only", "enrichment_on"]  # off runs nothing
    assert stage.counts["enrichment_on_applied"] == 1 and stage.counts["enrichment_candidate_only_applied"] == 0 and stage.counts["enrichment_off_resources"] == 777
    assert stage.counts["service"]["medterm4ds_version"] == "0.0.18-test"


def test_candidate_only_may_not_add_a_coding(runner, tmp_path, monkeypatch):
    _service(runner, monkeypatch, _writer(runner, candidates_add=True))
    stage = _stage(runner, tmp_path)
    failed = [c["name"] for c in stage.checks if not c["ok"]]
    assert stage.status == "failed" and failed == ["enrichment_candidate_only: nothing is added (no catalogue entry is automatic)"]


def test_unchanged_ids_with_a_source_coding_replaced_fail(runner, tmp_path, monkeypatch):
    _service(runner, monkeypatch, _writer(runner, on_mode="removes-coding"))
    stage = _stage(runner, tmp_path)
    failed = [c["name"] for c in stage.checks if not c["ok"]]
    # ... and the run record claims one applied coding that the output does not hold
    assert stage.status == "failed" and failed == ["enrichment_on: every original field and coding is preserved; only codings may be appended", "enrichment_on: no source coding receives more than automatic_max_targets (1)"]
    assert stage.counts["enrichment_on_resources"] == 777  # the (type, id) inventory alone would have passed


def test_an_added_coding_without_provenance_fails(runner, tmp_path, monkeypatch):
    _service(runner, monkeypatch, _writer(runner, on_mode="no-provenance"))
    stage = _stage(runner, tmp_path)
    assert [c["name"] for c in stage.checks if not c["ok"]] == [
        "enrichment_on: every added coding carries the enrichment provenance (auto_enriched, terminology release, policy digest, source coding)",
        "enrichment_on: each added coding's relationship is one the catalogue admits as automatic for its vocabulary pair",
        "enrichment_on: the provenance on every added coding names the run's own terminology release and policy digest",
    ]


def test_an_added_coding_outside_the_automatic_relationships_fails(runner, tmp_path, monkeypatch):
    _service(runner, monkeypatch, _writer(runner, on_mode="related"))
    stage = _stage(runner, tmp_path)
    assert [c["name"] for c in stage.checks if not c["ok"]] == ["enrichment_on: each added coding's relationship is one the catalogue admits as automatic for its vocabulary pair"]


def test_provenance_naming_another_release_than_the_run_record_fails(runner, tmp_path, monkeypatch):
    _service(runner, monkeypatch, _writer(runner, on_mode="other-release"))
    stage = _stage(runner, tmp_path)
    assert [c["name"] for c in stage.checks if not c["ok"]] == ["enrichment_on: the provenance on every added coding names the run's own terminology release and policy digest"]


def test_a_stale_artifact_directory_is_refused_not_read(runner, tmp_path, monkeypatch):
    """Artifacts of an earlier run already in the output path: the stage refuses the path before any command."""
    stale = tmp_path / "out" / "enrichment" / "enrichment_on"
    stale.mkdir(parents=True)
    (stale / "enriched.ndjson").write_text('{"resourceType": "Patient", "id": "stale"}\n')
    os.utime(stale / "enriched.ndjson", (time.time() - 3600, time.time() - 3600))
    _service(runner, monkeypatch, _writer(runner))
    stage = _stage(runner, tmp_path)
    failed = [c for c in stage.checks if not c["ok"]]
    assert stage.status == "failed" and [c["name"] for c in failed] == ["enrichment_on: the output path is fresh (no earlier run's artifacts can be read)"]
    assert json.loads((stale / "enriched.ndjson").read_text())["id"] == "stale"  # untouched, and never counted


def test_artifacts_older_than_the_call_fail_even_when_the_command_exits_zero(runner, tmp_path, monkeypatch):
    def command(argv: str, environment: dict) -> subprocess.CompletedProcess:
        target = _option(argv, "--out")
        target.mkdir(parents=True)
        for name in ("enriched.ndjson", "enrichment_run.json", "conceptmap.json", "findings.json"):
            (target / name).write_text("{}\n")
            os.utime(target / name, (time.time() - 3600, time.time() - 3600))
        return subprocess.CompletedProcess(argv, 0, "", "")

    _service(runner, monkeypatch, command)
    stage = _stage(runner, tmp_path)
    failed = [c["name"] for c in stage.checks if not c["ok"]]
    assert stage.status == "failed" and len(failed) == 2 and all("wrote every artifact" in name for name in failed)


def test_the_stage_environment_keeps_the_callers_pythonpath_after_this_checkout(runner, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/authorized/terminology/output")
    environment = runner._stage_environment()
    assert environment["PYTHONPATH"].split(os.pathsep) == [str(ROOT.parents[1]), "/authorized/terminology/output"]
    monkeypatch.setenv("PYTHONPATH", "")
    assert runner._stage_environment()["PYTHONPATH"] == str(ROOT.parents[1])


def test_with_the_service_absent_the_requested_stage_is_unavailable_with_the_reason(runner, tmp_path, monkeypatch):
    # The absence is a machine fact, not a path bug (QA-D11-001): stand behind the real
    # derivation with ``find_spec`` answering "not installed", whatever this machine has.
    monkeypatch.setattr(runner.importlib.util, "find_spec", lambda name: None)
    stage = runner.Stage("enrichment", "test")
    runner.run_enrichment(FIXTURE, tmp_path, stage, Path("/tmp/opencode/pr136-terminology.duckdb"))
    stage.finish()
    assert stage.status == "unavailable" and stage.reason and stage.checks == []
    assert "medterm4ds is not installed" in stage.reason


def test_with_the_service_present_the_stage_proceeds_past_the_availability_check(runner, tmp_path, monkeypatch):
    """QA-D11-001: the installed 0.0.18 layout makes the stage available; it stops at the next real
    precondition (no ``--terminology-db``), not at a wrong path."""
    spec = importlib.util.find_spec("medterm4ds")
    if spec is None or not (Path(spec.origin).parent / "services" / "enrichment.py").is_file():
        pytest.xfail("medterm4ds 0.0.18+ is not installed on this interpreter")
    stage = runner.Stage("enrichment", "test")
    runner.run_enrichment(FIXTURE, tmp_path, stage, None)
    stage.finish()
    assert stage.status == "unavailable" and "terminology-db" in stage.reason


def test_the_output_checks_are_pure_functions_of_resources_and_run_record():
    from rt_a import enrichment

    clean = [{"resourceType": "Condition", "id": "c1", "code": {"coding": [{"system": "http://snomed.info/sct", "code": "1"}]}, "subject": {"reference": "Patient/p"}}]
    record = {"terminology_release": "v", "policy_digest": "d", "entries": [{"applied_codes": []}]}
    assert [c["ok"] for c in enrichment.check_output(None, clean, copy.deepcopy(clean), record)]
    changed = copy.deepcopy(clean)
    changed[0]["subject"]["reference"] = "Patient/q"
    failed = [c["name"] for c in enrichment.check_output(None, clean, changed, record) if not c["ok"]]
    assert failed == ["every original field and coding is preserved; only codings may be appended"]
    assert enrichment.preservation_violations({"a": [1, 2]}, {"a": [1, 2, 3]}, "$") == ["$.a: 1 element(s) appended outside a coding list"]
    assert enrichment.preservation_violations({"coding": [1]}, {"coding": [1, 2]}, "$.code") == [] and enrichment.appended_codings({"coding": [1]}, {"coding": [1, 2]}, "$.code") == [{"where": "$.code.coding", "coding": 2}]


class TestServiceDetection:
    """QA-D11-001: the path is derived against the INSTALLED layout, never a development checkout."""

    @staticmethod
    def _spec_at(package_dir: Path):
        class _Spec:
            origin = str(package_dir / "__init__.py")

        return _Spec()

    def test_the_installed_package_makes_the_service_available(self, runner, monkeypatch):
        spec = importlib.util.find_spec("medterm4ds")
        assert spec is not None and spec.origin is not None, "medterm4ds 0.0.18 is installed on both interpreters"
        installed = Path(spec.origin).parent
        if not (installed / "services" / "enrichment.py").is_file():
            pytest.xfail("the installed medterm4ds predates 0.0.18: no services/enrichment.py")
        assert runner._medterm_available() is None

    @pytest.mark.parametrize("present", [True, False], ids=["with-service", "without-service"])
    def test_the_path_is_joined_to_the_package_directory(self, runner, monkeypatch, tmp_path, present):
        package_dir = tmp_path / "site-packages" / "medterm4ds"
        (package_dir / "services").mkdir(parents=True)
        (package_dir / "__init__.py").write_text("")
        if present:
            (package_dir / "services" / "enrichment.py").write_text("")
        # A development checkout under ~/src must never be consulted.
        monkeypatch.setattr(runner.importlib.util, "find_spec", lambda name: self._spec_at(package_dir))
        reason = runner._medterm_available()
        assert reason == (None if present else "services/enrichment.py is absent in the installed medterm4ds (needs 0.0.18 or later)")

    def test_no_spec_is_reported_as_not_installed(self, runner, monkeypatch):
        monkeypatch.setattr(runner.importlib.util, "find_spec", lambda name: None)
        assert runner._medterm_available() == "medterm4ds is not installed (optional dependency)"
