"""Configurable matching strategies (WP-69): pure tests on a fake strategy engine.

The real-engine tests live in ``test_enrichment_engine.py``.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from fhir4ds.enrichment.apply import enrich_resources
from fhir4ds.enrichment.contract import EnrichedCoding
from fhir4ds.enrichment.findings import neutral_findings, to_claims_findings
from fhir4ds.enrichment.normalize import (
    PolicyError,
    strategies_of,
    validate_policy,
)
from fhir4ds.enrichment.records import EnrichmentEntry, EnrichmentRun
from fhir4ds.enrichment.strategies import (
    INDEX_COVERAGE,
    StrategySpec,
    run_strategies,
    specs_by_source,
    strategy_counters,
)

from .test_enrichment_contract import DIGEST, RELEASE

ICD = "http://hl7.org/fhir/sid/icd-10-cm"
SNOMED = "http://snomed.info/sct"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"


@dataclass
class Hit:
    code: str
    source: str
    display: str
    score: float
    match_grade: str
    index_version: str = ""


@dataclass
class Relation:
    source: SimpleNamespace
    target: SimpleNamespace
    relationship: str
    depth: int
    target_display: str | None = None


class FakeEngine:
    """A strategy engine with scripted answers, recording every call."""

    def __init__(self, hits=None, ancestors=None, descendants=None, coverage=None, fail=None):
        self.hits = hits or {}
        self._ancestors = ancestors or {}
        self._descendants = descendants or {}
        self.coverage = {"SNOMEDCT_US": True, "ICD10CM": True, "RXNORM": False, "CPT": False} | (
            coverage or {}
        )
        self.fail = set(fail or ())
        self.calls: list[tuple] = []

    def resolve_system(self, system_uri):
        return {ICD: "ICD10CM", SNOMED: "SNOMEDCT_US", RXNORM: "RXNORM"}.get(system_uri)

    def system_uri(self, source):
        return {"ICD10CM": ICD, "SNOMEDCT_US": SNOMED, "RXNORM": RXNORM}.get(source)

    def covered(self, mode, source):
        return self.coverage.get(source)

    def search(self, query, *, mode, sources, count):
        self.calls.append(("search", query, mode, tuple(sources), count))
        if query in self.fail:
            raise RuntimeError("embedding model unavailable")
        return [h for h in self.hits.get(query, []) if h.source in sources][:count]

    def ancestors(self, source, code, *, max_depth):
        self.calls.append(("ancestors", source, code, max_depth))
        return self._ancestors.get((source, code), [])

    def descendants(self, source, code, *, max_depth):
        self.calls.append(("descendants", source, code, max_depth))
        return self._descendants.get((source, code), [])


def entry(code, outcome, display=None, *targets, system=ICD):
    return EnrichmentEntry(
        resource_ref=f"Condition/{code}",
        path="code.coding[0]",
        system=system,
        code=code,
        version=None,
        outcome=outcome,
        canonical_display=display,
        targets=tuple(targets),
        engine_findings=(),
        applied_codes=(),
    )


def run(entries):
    return EnrichmentRun(
        entries=tuple(entries),
        terminology_release=RELEASE,
        policy_digest=DIGEST,
        contract_version="1.0.0",
    )


SEARCH = {"kind": "search", "mode": "semantic", "min_match_grade": "certain", "max_candidates": 3}
HIERARCHY = {"kind": "umls_hierarchy", "directions": ["ancestors"], "max_depth": 1}


def groups(policy):
    return specs_by_source(policy)


# -- policy parsing -----------------------------------------------------------


def test_strategy_specs_are_validated_and_defaulted():
    policy = {
        "catalogue": [
            {
                "source": "ICD10CM",
                "target": "SNOMEDCT_US",
                "strategies": [
                    {"kind": "search"},
                    {"kind": "umls_hierarchy", "when": "always", "directions": ["ancestors"]},
                ],
            },
            {"source": "NDC", "target": "RXNORM", "strategies": [{"kind": "search"}]},
        ]
    }
    validate_policy(policy)
    (first, second) = strategies_of(policy["catalogue"][0])
    assert first == {
        "kind": "search",
        "when": "unresolved",
        "mode": "semantic",
        "min_match_grade": "certain",
        "max_candidates": 3,
    }
    assert second == {
        "kind": "umls_hierarchy",
        "when": "always",
        "directions": ("ancestors",),
        "max_depth": 1,
    }
    grouped = groups(policy)
    assert [s.name for s in grouped["ICD10CM"]] == [
        "search->SNOMEDCT_US",
        "umls_hierarchy->SNOMEDCT_US",
    ]
    assert grouped["NDC"][0].target == "RXNORM"


@pytest.mark.parametrize(
    ("strategies", "message"),
    [
        ([{"kind": "fuzzy"}], "kind must be one of"),
        ([{"kind": "equivalent"}], "kind must be one of"),
        ([{"kind": "search", "mod": "lexical"}], "unknown fields \\['mod'\\]"),
        ([{"kind": "search", "mode": "vector"}], "mode must be one of"),
        ([{"kind": "search", "min_match_grade": "exact"}], "min_match_grade"),
        ([{"kind": "search", "max_candidates": 0}], "max_candidates"),
        ([{"kind": "search", "when": "sometimes"}], "when must be one of"),
        ([{"kind": "umls_hierarchy", "max_depth": 9}], "max_depth"),
        ([{"kind": "umls_hierarchy", "directions": []}], "directions"),
        ([{"kind": "search", "apply": "automatic"}], "not available in this version"),
        ([{"kind": "search", "apply": "now"}], "apply must be one of"),
        ([], "non-empty list"),
        ("search", "non-empty list of objects"),
    ],
    ids=[
        "kind",
        "identifier-step",
        "field",
        "mode",
        "grade",
        "cap",
        "when",
        "depth",
        "directions",
        "automatic",
        "apply",
        "empty",
        "not-a-list",
    ],
)
def test_malformed_strategies_are_refused_by_field(strategies, message):
    policy = {
        "catalogue": [{"source": "ICD10CM", "target": "SNOMEDCT_US", "strategies": strategies}]
    }
    with pytest.raises(PolicyError, match=message):
        validate_policy(policy)


def test_a_search_needs_a_target_and_hierarchy_works_with_or_without_one():
    with pytest.raises(PolicyError, match="needs a target"):
        validate_policy({"catalogue": [{"source": "ICD10CM", "strategies": [SEARCH]}]})
    validate_policy({"catalogue": [{"source": "SNOMEDCT_US", "strategies": [HIERARCHY]}]})
    validate_policy(
        {"catalogue": [{"source": "ICD10CM", "target": "SNOMEDCT_US", "strategies": [HIERARCHY]}]}
    )


def test_unresolved_strategies_run_before_always_ones():
    policy = {
        "catalogue": [
            {"source": "ICD10CM", "target": "SNOMEDCT_US", "strategies": [HIERARCHY, SEARCH]}
        ]
    }
    with pytest.raises(PolicyError, match="before 'always' ones"):
        validate_policy(policy)


def test_the_policy_built_for_medterm4ds_does_not_carry_the_strategy_field():
    """Runs in a subprocess: importing medterm4ds here would pull the ML stack into this one."""
    import subprocess
    import sys

    code = (
        "import json, sys\n"
        "try:\n"
        "    from medterm4ds.services.enrichment import CatalogueEntry\n"
        "    from fhir4ds.enrichment.normalize import policy_from_dict\n"
        "except ImportError as exc:\n"
        "    print(json.dumps({'skipped': str(exc)})); sys.exit(0)\n"
        "p = policy_from_dict({'catalogue': [{'source': 'ICD10CM', 'target': 'SNOMEDCT_US', "
        "'mode': 'candidates_only', 'strategies': [{'kind': 'search'}]}]})\n"
        "(only,) = p.catalogue\n"
        "print(json.dumps({'is_entry': isinstance(only, CatalogueEntry), 'mode': only.mode}))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    import json

    answer = json.loads(done.stdout.strip().splitlines()[-1])
    if "skipped" in answer:
        pytest.skip(f"medterm4ds is not installed: {answer['skipped']}")
    assert answer == {"is_entry": True, "mode": "candidates_only"}


# -- running strategies -------------------------------------------------------


def test_a_resolved_code_is_searched_never_and_walked_always():
    entries = [
        entry("E11.9", "validated", "Type 2 diabetes"),
        entry("Z99.999", "unresolved", "Unknown diabetes"),
    ]
    engine = FakeEngine(
        hits={
            "Unknown diabetes": [
                Hit("44054006", "SNOMEDCT_US", "Diabetes mellitus type 2", 0.9, "certain", "idx-1")
            ]
        },
        ancestors={
            ("ICD10CM", "E11.9"): [
                Relation(
                    SimpleNamespace(code="E11.9"),
                    SimpleNamespace(code="E11", source="ICD10CM"),
                    "broader",
                    1,
                    "Type 2 diabetes mellitus",
                )
            ]
        },
    )
    groups_ = {
        "ICD10CM": [
            StrategySpec("search", "unresolved", "SNOMEDCT_US"),
            StrategySpec("umls_hierarchy", "always", None),
        ]
    }
    out = run_strategies(run(entries), groups=groups_, engine=engine)
    resolved, unresolved = out.entries
    assert resolved.strategy_outcomes == {"umls_hierarchy": "found"}
    assert (
        resolved.candidates[0]["code"] == "E11"
        and resolved.candidates[0]["relationship"] == "source-is-narrower-than-target"
    )
    # an 'always' strategy is skipped once an earlier one found something to review
    assert unresolved.strategy_outcomes == {"search->SNOMEDCT_US": "found"}
    (candidate,) = unresolved.candidates
    assert (
        candidate["strategy"],
        candidate["code"],
        candidate["match_grade"],
        candidate["index_version"],
    ) == ("search", "44054006", "certain", "idx-1")
    assert candidate["system_uri"] == SNOMED and candidate["rank"] == 1
    assert ("search", "Unknown diabetes", "semantic", ("SNOMEDCT_US",), 3) in engine.calls
    assert not any(c[0] == "search" and c[1] == "Type 2 diabetes" for c in engine.calls)
    assert [e.outcome for e in out.entries] == [
        "validated",
        "unresolved",
    ], "the contract outcome is untouched"
    assert out.counters()["by_strategy"] == {
        "search->SNOMEDCT_US": {
            "found": 1,
            "not_found": 0,
            "not_indexed": 0,
            "unavailable": 0,
            "no_display": 0,
            "error": 0,
        },
        "umls_hierarchy": {
            "found": 1,
            "not_found": 0,
            "not_indexed": 0,
            "unavailable": 0,
            "no_display": 0,
            "error": 0,
        },
    }


def test_hits_below_the_grade_floor_are_dropped_and_nothing_kept_is_not_found():
    engine = FakeEngine(
        hits={
            "X": [
                Hit("1", "SNOMEDCT_US", "a", 0.5, "possible"),
                Hit("2", "SNOMEDCT_US", "b", 0.4, "probable"),
            ]
        }
    )
    out = run_strategies(
        run([entry("Q", "unresolved", "X")]),
        groups={"ICD10CM": [StrategySpec("search", "unresolved", "SNOMEDCT_US")]},
        engine=engine,
    )
    assert (
        out.entries[0].strategy_outcomes == {"search->SNOMEDCT_US": "not_found"}
        and out.entries[0].candidates == ()
    )
    lowered = run_strategies(
        run([entry("Q", "unresolved", "X")]),
        groups={
            "ICD10CM": [
                StrategySpec("search", "unresolved", "SNOMEDCT_US", min_match_grade="probable")
            ]
        },
        engine=engine,
    )
    assert [c["code"] for c in lowered.entries[0].candidates] == ["2"]


def test_not_indexed_no_display_and_errors_are_told_apart_and_never_stop_the_run():
    entries = [
        entry("A", "unresolved", "some drug"),
        entry("B", "unresolved", None),
        entry("C", "unresolved", "failing query"),
        entry("D", "unresolved", "found one"),
    ]
    engine = FakeEngine(
        hits={"found one": [Hit("9", "SNOMEDCT_US", "Nine", 0.9, "certain")]},
        fail={"failing query"},
    )
    groups_ = {
        "ICD10CM": [
            StrategySpec("search", "unresolved", "RXNORM"),
            StrategySpec("search", "unresolved", "SNOMEDCT_US"),
        ],
    }
    out = run_strategies(run(entries), groups=groups_, engine=engine)
    a, b, c, d = out.entries
    assert a.strategy_outcomes["search->RXNORM"] == "not_indexed"
    assert "search" not in [call[0] for call in engine.calls if call[1] == "some drug"] or all(
        call[2] != "RXNORM" for call in engine.calls if call[0] == "search"
    )
    assert b.strategy_outcomes["search->SNOMEDCT_US"] == "no_display"
    assert c.strategy_outcomes["search->SNOMEDCT_US"].startswith(
        "error: RuntimeError: embedding model unavailable"
    )
    assert d.strategy_outcomes == {"search->RXNORM": "not_indexed", "search->SNOMEDCT_US": "found"}
    assert strategy_counters(out)["search->SNOMEDCT_US"] == {
        "found": 1,
        "not_found": 1,
        "not_indexed": 0,
        "unavailable": 0,
        "no_display": 1,
        "error": 1,
    }


def test_the_static_coverage_table_is_the_fallback_when_the_engine_cannot_say():
    class NoCoverage(FakeEngine):
        def covered(self, mode, source):
            return None

    out = run_strategies(
        run([entry("A", "unresolved", "x")]),
        groups={"ICD10CM": [StrategySpec("search", "unresolved", "CPT")]},
        engine=NoCoverage(),
    )
    assert out.entries[0].strategy_outcomes == {"search->CPT": "not_indexed"}
    assert set(INDEX_COVERAGE) == {"SNOMEDCT_US", "ICD10CM", "RXNORM", "LNC"}


def test_work_is_done_once_per_distinct_code_and_replicated():
    entries = [entry("A", "unresolved", "same", system=ICD), entry("A", "unresolved", "same")]
    engine = FakeEngine(
        ancestors={
            ("ICD10CM", "A"): [
                Relation(None, SimpleNamespace(code="P", source="ICD10CM"), "broader", 1)
            ]
        }
    )
    out = run_strategies(
        run(entries),
        groups={
            "ICD10CM": [StrategySpec("umls_hierarchy", "always", None, directions=("ancestors",))]
        },
        engine=engine,
    )
    assert len([c for c in engine.calls if c[0] == "ancestors"]) == 1
    assert out.entries[0].candidates == out.entries[1].candidates


def test_without_specs_the_run_is_returned_unchanged():
    entries = [entry("A", "unresolved", "x")]
    original = run(entries)
    assert run_strategies(original, groups={}, engine=FakeEngine()) is original
    assert original.to_dict() == run(entries).to_dict()
    assert (
        "candidates" not in original.entries[0].to_dict()
        and "strategy_outcomes" not in original.entries[0].to_dict()
    )
    assert "by_strategy" not in original.counters()


def test_the_record_round_trips_with_strategy_material():
    engine = FakeEngine(hits={"x": [Hit("1", "SNOMEDCT_US", "One", 0.9, "certain")]})
    out = run_strategies(
        run([entry("A", "unresolved", "x")]),
        groups={"ICD10CM": [StrategySpec("search", "unresolved", "SNOMEDCT_US")]},
        engine=engine,
    )
    assert EnrichmentRun.from_dict(json.loads(json.dumps(out.to_dict()))) == out
    assert (
        "candidates" in out.entries[0].to_dict() and "strategy_outcomes" in out.entries[0].to_dict()
    )


def test_findings_name_strategy_candidates_and_errors():
    engine = FakeEngine(
        hits={"x": [Hit("1", "SNOMEDCT_US", "One", 0.9, "certain")], "boom": []},
        fail={"boom"},
        ancestors={
            ("ICD10CM", "V"): [
                Relation(None, SimpleNamespace(code="P", source="ICD10CM"), "broader", 1)
            ]
        },
    )
    out = run_strategies(
        run(
            [
                entry("A", "unresolved", "x"),
                entry("B", "unresolved", "boom"),
                entry("V", "validated", "v"),
            ]
        ),
        groups={
            "ICD10CM": [
                StrategySpec("search", "unresolved", "SNOMEDCT_US"),
                StrategySpec("umls_hierarchy", "always", None, directions=("ancestors",)),
            ]
        },
        engine=engine,
    )
    findings = neutral_findings(out)
    assert [(f["rule"], f["code"]) for f in findings] == [
        ("terminology.unresolved", "A"),
        ("terminology.candidate", "A"),
        ("terminology.unresolved", "B"),
        ("terminology.search-error", "B"),
        ("terminology.candidate", "V"),
    ]
    assert "SNOMEDCT_US 1 [search certain]" in findings[1]["evidence"]
    assert (
        "search->SNOMEDCT_US: RuntimeError: embedding model unavailable" in findings[3]["evidence"]
    )
    assert "ICD10CM P [umls_hierarchy depth 1]" in findings[4]["evidence"]
    assert {f.severity for f in to_claims_findings(out, "feed")} <= {"MEDIUM", "LOW"}


def test_an_identifier_candidate_keeps_one_finding_with_both_kinds_of_evidence():
    target = {
        "source": "SNOMEDCT_US",
        "code": "7",
        "relationship": "related-to",
        "system_uri": SNOMED,
    }
    out = run_strategies(
        run([entry("A", "candidate", "x", target)]),
        groups={
            "ICD10CM": [StrategySpec("umls_hierarchy", "always", None, directions=("ancestors",))]
        },
        engine=FakeEngine(
            ancestors={
                ("ICD10CM", "A"): [
                    Relation(None, SimpleNamespace(code="P", source="ICD10CM"), "broader", 1)
                ]
            }
        ),
    )
    (finding,) = neutral_findings(out)
    assert finding["rule"] == "terminology.candidate"
    assert (
        "SNOMEDCT_US 7 (related-to)" in finding["evidence"]
        and "strategy candidates: ICD10CM P" in finding["evidence"]
    )


# -- through enrich_resources -------------------------------------------------


def answer(code, outcome, display):
    return EnrichedCoding(
        system=ICD,
        code=code,
        declared_version=None,
        outcome=outcome,
        canonical_display=display,
        targets=(),
        terminology_release=RELEASE,
        contract_version="1.0.0",
        findings=("no_mapping_targets",) if outcome == "unresolved" else (),
        policy_digest=DIGEST,
    )


class Enricher:
    def __init__(self, answers):
        self.answers = answers

    def enrich(self, inputs):
        return [answer(*self.answers[i["code"]]).to_dict() for i in inputs]


def resources():
    return [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {"coding": [{"system": ICD, "code": "E11.9", "display": "Type 2 diabetes"}]},
        },
        {
            "resourceType": "Condition",
            "id": "c2",
            "code": {"coding": [{"system": ICD, "code": "Z99.999", "display": "Unknown diabetes"}]},
        },
    ]


POLICY = {
    "catalogue": [
        {"source": "ICD10CM", "target": "SNOMEDCT_US", "strategies": [SEARCH]},
        {"source": "ICD10CM", "strategies": [HIERARCHY]},
    ]
}


def test_enrich_resources_runs_strategies_after_the_identifier_step_without_touching_resources():
    source = resources()
    snapshot = copy.deepcopy(source)
    engine = FakeEngine(
        hits={"Unknown diabetes": [Hit("44054006", "SNOMEDCT_US", "DM2", 0.9, "certain")]}
    )
    enricher = Enricher(
        {
            "E11.9": ("E11.9", "validated", "Type 2 diabetes"),
            "Z99.999": ("Z99.999", "unresolved", None),
        }
    )
    out = enrich_resources(source, enricher, policy_data=POLICY, strategy_engine=engine)
    assert source == snapshot, "a strategy never adds a coding"
    assert (
        out.entries[0].display == "Type 2 diabetes" and out.entries[1].display == "Unknown diabetes"
    )
    assert [c["code"] for c in out.entries[1].candidates] == ["44054006"]
    assert out.entries[0].strategy_outcomes == {"umls_hierarchy": "not_found"}
    plain = enrich_resources(
        resources(),
        Enricher(
            {
                "E11.9": ("E11.9", "validated", "Type 2 diabetes"),
                "Z99.999": ("Z99.999", "unresolved", None),
            }
        ),
    )
    assert plain.entries[1].candidates == () and "by_strategy" not in plain.counters()


def test_a_policy_with_strategies_but_no_engine_is_an_error_not_a_silent_skip():
    enricher = Enricher(
        {"E11.9": ("E11.9", "validated", "d"), "Z99.999": ("Z99.999", "unresolved", None)}
    )
    with pytest.raises(ValueError, match="no strategy engine"):
        enrich_resources(resources(), enricher, policy_data=POLICY)


def test_hierarchy_on_a_pair_starts_from_the_equivalent_in_the_target_vocabulary():
    bridge = {
        "source": "SNOMEDCT_US",
        "code": "44054006",
        "relationship": "equivalent",
        "system_uri": SNOMED,
    }
    engine = FakeEngine()
    engine._ancestors = {
        ("SNOMEDCT_US", "44054006"): [
            Relation(
                None,
                SimpleNamespace(code="73211009", source="SNOMEDCT_US"),
                "broader",
                1,
                "Diabetes mellitus",
            )
        ]
    }
    spec = StrategySpec("umls_hierarchy", "always", "SNOMEDCT_US", directions=("ancestors",))
    with_bridge = run_strategies(
        run([entry("E11.9", "auto_enriched", "d", bridge)]),
        groups={"ICD10CM": [spec]},
        engine=engine,
    )
    (candidate,) = with_bridge.entries[0].candidates
    assert (candidate["source"], candidate["code"], candidate["relationship"]) == (
        "SNOMEDCT_US",
        "73211009",
        "source-is-narrower-than-target",
    )
    without = run_strategies(
        run([entry("Z99.999", "unresolved", "d")]), groups={"ICD10CM": [spec]}, engine=engine
    )
    assert without.entries[0].strategy_outcomes == {"umls_hierarchy->SNOMEDCT_US": "not_found"}
    assert len([c for c in engine.calls if c[0] == "ancestors"]) == 1, "no walk without a bridge"
