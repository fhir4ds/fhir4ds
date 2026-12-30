"""The strict enrichment policy parser (F123-R06; no medterm4ds needed)."""

from __future__ import annotations

import json
import re

import pytest

from fhir4ds.enrichment.normalize import PolicyError, validate_policy

NDC = {"source": "NDC", "target": "RXNORM", "mode": "automatic"}
ICD = {"source": "ICD10CM", "target": "SNOMEDCT_US", "mode": "candidates_only"}


@pytest.mark.parametrize(
    ("policy", "field"),
    [
        ({"automatic_max_target": 0}, "unknown policy fields"),
        ({"automatic_max_targets": 0}, "automatic_max_targets"),
        ({"automatic_max_targets": True}, "automatic_max_targets"),
        ({"automatic_max_targets": "1"}, "automatic_max_targets"),
        ({"resolve_mode": "historic"}, "resolve_mode"),
        ([NDC], "JSON object"),
        ("policy", "JSON object"),
        ({"catalogue": {}}, "catalogue"),
        ({"catalogue": []}, "catalogue"),
        ({"catalogue": [NDC, "ICD10CM"]}, "policy.catalogue[1] must be an object"),
        ({"catalogue": [dict(NDC, modes="automatic")]}, "unknown catalogue entry fields"),
        ({"catalogue": [{"target": "RXNORM", "mode": "automatic"}]}, "policy.catalogue[0].source"),
        ({"catalogue": [dict(NDC, mode="auto")]}, "policy.catalogue[0].mode must be one of"),
        ({"catalogue": [dict(NDC, automatic_relationships=[])]}, "automatic_relationships"),
        ({"catalogue": [dict(NDC, automatic_relationships=["same"])]}, "unknown relationship"),
        ({"catalogue": [NDC, dict(NDC, mode="candidates_only")]}, "repeats the (source, target)"),
    ],
    ids=[
        "misspelled-cap",
        "cap-zero",
        "cap-bool",
        "cap-string",
        "resolve-mode",
        "list",
        "string",
        "catalogue-object",
        "catalogue-empty",
        "row-not-object",
        "row-unknown-key",
        "row-no-source",
        "row-mode",
        "relationships-empty",
        "relationship-unknown",
        "duplicate-pair",
    ],
)
def test_a_malformed_policy_is_refused_naming_the_field(policy, field):
    with pytest.raises(PolicyError, match=re.escape(field)):
        validate_policy(policy)


def test_an_omitted_field_takes_the_documented_default():
    validate_policy({})
    validate_policy({"catalogue": [NDC, ICD, {"source": "CPT", "target": None}]})


def test_a_non_object_policy_file_is_an_error_before_any_evaluation(tmp_path):
    from fhir4ds.cli.main import main

    bad = tmp_path / "policy.json"
    bad.write_text(json.dumps([NDC]), encoding="utf-8")
    out = tmp_path / "out"
    assert (
        main(
            [
                "enrich",
                "run",
                "--input",
                "x",
                "--terminology-db",
                "x.duckdb",
                "--out",
                str(out),
                "--policy",
                str(bad),
            ]
        )
        == 2
    )
    assert not out.exists()
