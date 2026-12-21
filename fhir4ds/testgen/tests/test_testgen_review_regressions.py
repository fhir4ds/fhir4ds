"""Regressions for PR #118's independent review."""

from __future__ import annotations

import copy
import json
import random

import pytest

from fhir4ds.cli.main import main
from fhir4ds.operations.envelopes import LibraryText
from fhir4ds.testgen.cli import load_fixtures
from fhir4ds.testgen.coverage import (
    EVALUATED,
    EXERCISED_FALSE,
    EXERCISED_TRUE,
    NOT_EVALUATED,
    CoverageObservation,
    observe_patient,
)
from fhir4ds.testgen.decisionpoints import extract_decision_points
from fhir4ds.testgen.generate import GenerateOptions, RunEvaluator, _generate, reidentify
from fhir4ds.testgen.mutations import Edit, MutationContext, apply_edits, apply_mutation
from fhir4ds.testgen.records import GenerateStats

from .conftest import observation

SOURCE = """library ReviewDemo version '1.0.0'
using FHIR version '4.0.1'
context Patient
define A: exists [Observation]
define B: exists ([Observation] O where O.status = 'preliminary')
define C: First([Observation]).status = 'final'
define D: First([Observation]).status = 'preliminary'
"""


def _patient(pid):
    return {"resourceType": "Patient", "id": pid}


def test_evidence_and_population_aliases_use_the_authored_definition():
    points = extract_decision_points(SOURCE, library_name="ReviewDemo")
    fixture = {"p": _patient("p"), "o": observation("o", "p")}
    aliases = {"ipp": "A", "denominator": "B", "c": "C", "d": "D"}
    with RunEvaluator(
        points, LibraryText(name="ReviewDemo", text=SOURCE), [], populations=aliases
    ) as evaluator:
        observed, coverage, errors = evaluator.observe("p", fixture)
    assert not errors
    assert observed == {"ipp": True, "denominator": False, "c": True, "d": False}
    for dp in points.points:
        if dp.path == "e":
            assert coverage.statuses[dp.id] == (
                EXERCISED_TRUE if dp.definition in {"A", "C"} else EXERCISED_FALSE
            )
        elif dp.definition == "B":
            assert coverage.statuses[dp.id] == EVALUATED
    assert len(coverage.matched_leaves) <= coverage.leaf_count


def test_arm_coverage_does_not_follow_unrelated_operand():
    source = (
        SOURCE
        + "define E: (First([Observation]).status = 'final') or (First([Observation]).status = 'preliminary')\n"
    )
    points = extract_decision_points(source, library_name="ReviewDemo")
    evidence = [
        {
            "column": "E",
            "result": True,
            "evidence": [
                {
                    "operator": "=",
                    "attribute": "status",
                    "value": "final",
                    "threshold": "final",
                    "target": "Observation/o",
                }
            ],
        }
    ]
    covered = observe_patient("p", points, evidence)
    arms = {
        dp.arm_role: covered.statuses[dp.id]
        for dp in points.points
        if dp.definition == "E" and dp.kind == "connective_arm"
    }
    assert arms == {"left": "exercised", "right": EVALUATED}


def test_split_ndjson_retains_same_id_across_types_and_rewrites_only_references(tmp_path):
    obs = observation("p", "p")
    obs["code"]["coding"][0]["system"] = "http://example.org/p"
    (tmp_path / "patients.ndjson").write_text(json.dumps(_patient("p")) + "\n")
    (tmp_path / "observations.ndjson").write_text(json.dumps(obs) + "\n")
    fixtures, skipped = load_fixtures([str(tmp_path)])
    assert not skipped
    assert set(fixtures["p"]) == {"Patient/p", "Observation/p"}
    reidentify(fixtures["p"], "p", "p-tg1")
    out = fixtures["p"]["Observation/p-tg1"]
    assert out["subject"]["reference"] == "Patient/p-tg1"
    assert out["code"]["coding"][0]["system"] == "http://example.org/p"


def test_patient_snapshots_are_isolated_even_with_same_resource_id():
    points = extract_decision_points(SOURCE, library_name="ReviewDemo")
    seeds = {
        "p1": {"p1": _patient("p1"), "o": observation("o", "p1")},
        "p2": {"p2": _patient("p2"), "o": observation("o", "p2", "preliminary")},
    }
    with RunEvaluator(
        points, LibraryText(name="ReviewDemo", text=SOURCE), [], populations={"C": "C"}
    ) as evaluator:
        evaluator.load(seeds)
        first, _, error1 = evaluator.observe("p1")
        second, _, error2 = evaluator.observe("p2")
        repeated, _, error3 = evaluator.observe("p1")
    assert not (error1 or error2 or error3)
    assert first == repeated == {"C": True}
    assert second == {"C": False}


def test_required_element_removal_is_blocked_and_replay_checks_before():
    fixture = {"p": _patient("p"), "o": observation("o", "p")}
    before = copy.deepcopy(fixture)
    result = apply_mutation(
        "remove_optional_value",
        fixture,
        MutationContext(random.Random(1), resource_type="Observation", element="/status"),
    )
    assert result.blocked_reason and fixture == before
    with pytest.raises(ValueError, match="original value changed"):
        apply_edits(fixture, (Edit("o", "/status", "preliminary", "amended"),))
    assert fixture == before


def test_partial_generation_error_and_missing_replay_seed_fail(tmp_path, capsys):
    library = tmp_path / "Demo.cql"
    library.write_text(SOURCE)
    data = tmp_path / "data.ndjson"
    rows = [_patient("p1"), observation("o1", "p1"), _patient("p2"), observation("bad/id", "p2")]
    data.write_text("\n".join(json.dumps(r) for r in rows))
    common = ["--library", str(library), "--data", str(data), "--populations", '{"ipp":"A"}']
    assert (
        main(
            [
                "testgen",
                "generate",
                *common,
                "--out",
                str(tmp_path / "generated"),
                "--max-total",
                "1",
            ]
        )
        == 1
    )
    output = json.loads(capsys.readouterr().out)
    assert not output["ok"] and output["errors"][0]["patient_id"] == "p2"
    candidates = tmp_path / "candidates.json"
    candidates.write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "id": "missing",
                        "status": "needs_review",
                        "seed_patient_id": "absent",
                        "patient_id": "absent-tg1",
                        "edits": [],
                    }
                ]
            }
        )
    )
    assert (
        main(
            [
                "testgen",
                "replay",
                *common,
                "--candidates",
                str(candidates),
                "--out",
                str(tmp_path / "replay"),
            ]
        )
        == 1
    )
    replay = json.loads((tmp_path / "replay" / "replay.json").read_text())
    assert replay["mismatches"] == 1 and replay["outcomes"][0]["result"] == "error"


def test_same_edit_on_different_seeds_is_not_deduplicated(monkeypatch):
    points = extract_decision_points(SOURCE, library_name="ReviewDemo")
    dp = next(p for p in points.points if p.definition == "C")
    points = type(points)(
        points=(dp,), definition_types=points.definition_types, main_library=points.main_library
    )
    seeds = {
        pid: {pid: _patient(pid), "o": observation("o", pid, "preliminary")} for pid in ("p1", "p2")
    }

    class Evaluator:
        def load(self, fixtures):
            pass

        def observe(self, pid, fixture=None):
            return (
                {"C": fixture is not None},
                CoverageObservation(pid, {dp.id: NOT_EVALUATED}, {}, 0, frozenset()),
                [],
            )

    monkeypatch.setattr(
        "fhir4ds.testgen.generate.plan_mutations",
        lambda dp, fixture, options: [
            (
                "observation_status_to_final",
                MutationContext(random.Random(1), resource_type="Observation"),
            )
        ],
    )
    result = _generate(
        points, seeds, None, [], {"C": "C"}, GenerateOptions(), GenerateStats(), Evaluator()
    )
    assert {c.seed_patient_id for c in result.candidates} == {"p1", "p2"}
    assert result.stats.duplicates == 0


def test_authored_single_patient_case_preserves_task_and_external_patient_reference(tmp_path):
    bundle = {
        "resourceType": "Bundle",
        "entry": [
            {"resource": _patient("p")},
            {
                "resource": {
                    "resourceType": "Task",
                    "id": "task",
                    "for": {"reference": "Patient/other"},
                }
            },
        ],
    }
    (tmp_path / "case.json").write_text(json.dumps(bundle))
    fixtures, skipped = load_fixtures([str(tmp_path)])
    assert not skipped
    assert fixtures["p"]["task"]["for"]["reference"] == "Patient/other"


def test_new_template_rejects_missing_required_fields():
    fixture = {"p": _patient("p")}
    result = apply_mutation(
        "add_qualifying_event",
        fixture,
        MutationContext(
            random.Random(1),
            resource_type="Observation",
            template={
                "resourceType": "Observation",
                "id": "template",
                "subject": {"reference": "Patient/p"},
            },
        ),
    )
    assert (
        result.blocked_reason
        and "status" in result.blocked_reason
        and "code" in result.blocked_reason
    )
    assert list(fixture) == ["p"]
