"""PR136-R01: the tier is bound to the identity its manifest entry declares before any stage runs.

Every case here is the reproduction of a hole the review found on the PR head (evidence/before.md):
a tampered count or hash, another patient set behind the same count, another tier's gold, an
altered library, a source that changes under the run, and a manifest that declares nothing.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
SCRIPT = ROOT / "run_reference_workflows.py"
MANIFEST = ROOT / "datasets" / "manifest.json"
GOLD = ROOT / "expected" / "gold" / "tutorial.json"

pytestmark = pytest.mark.integration


def _load():
    spec = importlib.util.spec_from_file_location("run_reference_workflows", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner():
    return _load()


def _manifest(tmp_path, **fields):
    """A copy of the committed manifest with tutorial fields replaced (a callable receives the tier)."""
    document = json.loads(MANIFEST.read_text())
    for name, value in fields.items():
        document["tiers"]["tutorial"][name] = value(document["tiers"]["tutorial"]) if callable(value) else value
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(document))
    return path


def _run(runner, tmp_path, name, stages, manifest, *extra):
    out = tmp_path / f"out-{name}"
    code = runner.main(["--tier", "tutorial", "--out", str(out), "--stages", stages, "--manifest", str(manifest), "--data-root", str(tmp_path / "dr"), *extra])
    return code, json.loads((out / "run_manifest.json").read_text())


def _refused(run_manifest, stage, *check_names):
    """The identity failed on ``check_names`` and no stage touched the tier."""
    assert run_manifest["identity"]["status"] == "mismatch"
    assert set(check_names) <= set(run_manifest["identity"]["failing"])
    record = next(s for s in run_manifest["stages"] if s["name"] == stage)
    assert record["status"] == "unavailable" and record["reason"].startswith("blocked: the tier's identity is mismatch")
    assert record["checks"] == [] and record["counts"] == {}


def test_a_tampered_patient_count_and_zeroed_digest_are_refused_before_any_stage(runner, tmp_path):
    code, run_manifest = _run(runner, tmp_path, "a", "quality", _manifest(tmp_path, patient_count=lambda t: 999))
    assert code == 1 and run_manifest["ok"] is False
    _refused(run_manifest, "quality", "patient count")
    code, run_manifest = _run(runner, tmp_path, "b", "quality", _manifest(tmp_path, digests=lambda t: {**t["digests"], "clean": "0" * 64}))
    assert code == 1
    _refused(run_manifest, "quality", "clean content digest")


def test_another_patient_set_behind_the_same_count_is_refused(runner, tmp_path):
    """Same count, different patients: only the id set tells them apart."""
    source = tmp_path / "dr" / "tutorial" / "source"
    shutil.copytree(FIXTURE, source)
    patients = sorted(source.glob("fhir/*.json"))
    for path in patients:
        document = json.loads(path.read_text())
        if document.get("entry") and document["entry"][0]["resource"].get("resourceType") == "Patient":
            document["entry"][0]["resource"]["id"] = "00000000-0000-0000-0000-000000000000"
        path.write_text(json.dumps(document))
    manifest = _manifest(tmp_path, location=lambda t: "data_root")
    code, run_manifest = _run(runner, tmp_path, "set", "measures", manifest)
    assert code == 1
    assert run_manifest["identity"]["observed"]["patient_count"] == 3
    _refused(run_manifest, "measures", "patient id set digest", "csv and FHIR name the same patients")


def test_a_source_that_does_not_match_its_declared_digest_is_refused(runner, tmp_path):
    source = tmp_path / "dr" / "tutorial" / "source"
    shutil.copytree(FIXTURE, source)
    lines = (source / "csv" / "patients.csv").read_text().splitlines()
    (source / "csv" / "patients.csv").write_text("\n".join(lines[:-1]) + "\n")
    code, run_manifest = _run(runner, tmp_path, "src", "measures", _manifest(tmp_path, location=lambda t: "data_root"))
    assert code == 1
    _refused(run_manifest, "measures", "csv source content digest", "csv source row count", "csv and FHIR name the same patients")


def test_the_gold_of_another_tier_is_refused_whether_declared_or_passed(runner, tmp_path):
    from rt_a import digest

    other = digest.digest_of(json.loads((ROOT / "expected" / "gold" / "smoke100.json").read_text()))
    # a local source presented with the committed gold of another cohort: the manifest says whose gold it is
    code, run_manifest = _run(runner, tmp_path, "decl", "quality", _manifest(tmp_path, gold_digest=lambda t: other))
    assert code == 1
    _refused(run_manifest, "quality", "gold digest")
    # ... and an explicitly passed file is bound by the same rule
    code, run_manifest = _run(runner, tmp_path, "passed", "measures", MANIFEST, "--gold", str(ROOT / "expected" / "gold" / "smoke100.json"))
    assert code == 1
    _refused(run_manifest, "measures", "gold digest")


def test_an_altered_measure_library_is_a_mismatch(runner, tmp_path):
    """The library the measures stage evaluates is the one the manifest hashed."""
    from rt_a import binding

    fake_repo = tmp_path / "repo"
    manifest = json.loads(MANIFEST.read_text())
    for measure in manifest["measures"]:
        target = fake_repo / measure["library"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT.parents[1] / measure["library"], target)
        if measure["id"] == "CMS125":
            target.write_text(target.read_text() + "\n// altered\n")
    report = binding.bind_tier(manifest, "tutorial", FIXTURE, GOLD, fake_repo).record()
    assert report["status"] == "mismatch" and "CMS125 library sha256" in report["failing"] and "CMS50 library sha256" not in report["failing"]
    # a declared library that is not in the checkout is a mismatch too, never a silent skip
    (fake_repo / manifest["measures"][0]["library"]).unlink()
    report = binding.bind_tier(manifest, "tutorial", FIXTURE, GOLD, fake_repo).record()
    assert "CMS125 library file is present" in binding.bind_tier(manifest, "tutorial", FIXTURE, GOLD, fake_repo).record()["failing"]


def test_a_value_set_expansion_other_than_the_declared_one_is_a_mismatch(runner, tmp_path):
    document = json.loads(MANIFEST.read_text())
    identity = next(m for m in document["measures"] if m["id"] == "CMS50")["valueset_expansion_identity"]
    oid = next(o for o, e in identity.items() if e["expansion_sha256"] is not None)
    identity[oid]["expansion_sha256"] = "f" * 64
    manifest = tmp_path / "manifest-vs.json"
    manifest.write_text(json.dumps(document))

    code, run_manifest = _run(runner, tmp_path, "vs", "measures", manifest)
    assert code == 1
    assert [name for name in run_manifest["identity"]["failing"] if "value set" in name] and run_manifest["identity"]["status"] == "mismatch"


def test_a_source_that_changes_after_the_run_began_fails_the_run(runner, tmp_path, monkeypatch):
    source = tmp_path / "dr" / "tutorial" / "source"
    shutil.copytree(FIXTURE, source)
    real = runner.run_quality

    def quality_then_edit(root, *args, **kwargs):
        derived = real(root, *args, **kwargs)
        (root / "csv" / "patients.csv").write_text((root / "csv" / "patients.csv").read_text() + "x,y\n")
        return derived

    monkeypatch.setattr(runner, "run_quality", quality_then_edit)
    code, run_manifest = _run(runner, tmp_path, "changed", "quality", _manifest(tmp_path, location=lambda t: "data_root"))
    assert code == 1 and run_manifest["ok"] is False
    assert run_manifest["identity"]["status"] == "verified" and run_manifest["identity"]["sources_unchanged_after_the_stages"] is False
    assert next(s for s in run_manifest["stages"] if s["name"] == "quality")["status"] == "ran"


def test_a_manifest_that_declares_nothing_leaves_the_tier_unverified_never_verified(runner, tmp_path):
    code, run_manifest = _run(runner, tmp_path, "null", "quality", _manifest(tmp_path, gold_digest=None, gold_digest_reason="not prepared in this checkout"))
    assert run_manifest["identity"]["status"] == "unverified" and code == 2 and run_manifest["identity"]["failing"] == ["gold digest"]
    # the crosswalk is as available: unverified when nothing regenerated it, and it never decides the status
    assert run_manifest["identity"]["as_available"] == {"crosswalk digest": "unverified"}
    record = next(s for s in run_manifest["stages"] if s["name"] == "quality")
    assert record["status"] == "unavailable" and "identity is unverified" in record["reason"]


def test_the_crosswalk_is_bound_when_the_run_regenerates_it(runner, tmp_path):
    out = tmp_path / "out"
    code = runner.main(["--tier", "tutorial", "--out", str(out), "--stages", "ingest", "--data-root", str(tmp_path / "dr")])
    identity = json.loads((out / "run_manifest.json").read_text())["identity"]
    assert code == 0 and identity["status"] == "verified" and identity["as_available"] == {"crosswalk digest": "verified"}
    assert identity["observed"]["crosswalk"] == {"linked": 3, "unmatched": 0}


def test_an_unverified_tier_runs_only_in_a_labelled_exploratory_mode(runner, tmp_path):
    manifest = _manifest(tmp_path, patient_count=lambda t: 999)
    code, run_manifest = _run(runner, tmp_path, "expl", "quality", manifest, "--allow-unverified-identity")
    quality = next(s for s in run_manifest["stages"] if s["name"] == "quality")
    assert quality["status"] == "ran"  # the stages execute...
    assert code == 1 and run_manifest["verdict"]["verdict"] == "failed" and run_manifest["verdict"]["mode"] == "exploratory"  # ...but a mismatch is a failed identity even so (PR136-R05)
    assert run_manifest["identity"]["status"] == "mismatch" and run_manifest["identity"]["exploratory"] is True and run_manifest["identity"]["mode"] == "exploratory"
    # review N14: summary.json carries the same flag, so the two records cannot disagree
    summary = json.loads((tmp_path / "out-expl" / "summary.json").read_text())
    assert summary["exploratory"] is True and summary["verdict"] == "failed"
    code, refused = _run(runner, tmp_path, "plain", "quality", manifest)  # the same tier without the flag: refused, not exploratory
    assert code == 1 and refused["identity"]["exploratory"] is False
    assert json.loads((tmp_path / "out-plain" / "summary.json").read_text())["exploratory"] is False


def test_the_binding_never_runs_a_stage_on_an_unbound_tier_even_when_asked_for_all(runner, tmp_path):
    code, run_manifest = _run(runner, tmp_path, "all", "ingest,identity,quality,measures,workload,enrichment", _manifest(tmp_path, patient_count=lambda t: 999))
    assert code == 1
    assert {s["name"]: s["status"] for s in run_manifest["stages"]} == dict.fromkeys(runner.ALL_STAGES, "unavailable")
    assert not (tmp_path / "out-all" / "ingest").exists() and not (tmp_path / "out-all" / "measures").exists()


def test_a_version_1_manifest_is_refused_by_the_schema():
    from rt_a import schema

    document = json.loads(MANIFEST.read_text())
    document["format_version"] = 1
    with pytest.raises(schema.SchemaError, match="reads 2"):
        schema.validate_manifest(document)
