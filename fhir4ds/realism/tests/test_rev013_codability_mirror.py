"""REV-013 — the FHIR4-54 tripwire's codability mirror must read the LEG's gates.

``count_codable_resources`` decides whether a zero-coding auto-coding leg is a harness
failure (raise :class:`AutocodingCoverageError`) or a legitimate uncodable slice. It read
the AutoCoder's gates from the module constants — ``DEFAULT_PATHS`` as the path table and
no ``category_overrides`` — so it mirrored a DEFAULT-configured AutoCoder only. The leg
that ran, however, is built from an ``AutoCoderConfig``:

    # the leg                                    # the mirror (before)
    AutoCoderConfig(codeable_paths=...)           DEFAULT_PATHS
    AutoCoderConfig(category_overrides=...)       resolve_category(type, None)

A corpus codable only through a custom path (or a type unlocked by a category override)
therefore counted ZERO codable resources, the tripwire answered "nothing was due", and the
false CLEAN it exists to prevent went unreported. Both now read ONE config,
``_autocoder_config`` — the same object the leg constructs.
"""

from __future__ import annotations

import pytest

from fhir4ds.cql.loader.auto_coder import DEFAULT_PATHS, AutoCoderConfig
from fhir4ds.realism import piqi_autocoding as pa
from fhir4ds.realism.piqi_autocoding import (
    AutocodingCoverageError,
    assert_autocoding_coded_something,
    count_codable_resources,
)

#: A NON-standard system on purpose: the AutoCoder skips a CodeableConcept whose only
#: codings are already standard-coded (no search is due), so a standard system here would
#: make every fixture uncodable for a reason unrelated to this finding.
_LOCAL = "http://example.org/emr"


def _concept(display: str = "Hypertension") -> dict:
    return {"coding": [{"code": "38341003", "system": _LOCAL, "display": display}]}


def _condition(cid: str, pid: str = "p1", *, at: str = "code") -> dict:
    """A Condition whose ONLY CodeableConcept sits on ``code`` (default) or ``severity``.

    Both are single (dict) CodeableConcepts: the path walk — in the AutoCoder and in the
    mirror — follows OBJECT members only, so it matches ``DEFAULT_PATHS``' own shape.
    """
    resource = {"resourceType": "Condition", "id": cid,
                "subject": {"reference": f"Patient/{pid}"}}
    resource["code" if at == "code" else "severity"] = _concept()
    return resource


def _coded(resource: dict) -> dict:
    """Mark a resource as autocoded (an autocoding extension on one coding)."""
    from fhir4ds.cql.loader.autocoding_extension import AUTOCODING_EXTENSION_URL

    concept = resource.get("code") or resource.get("severity") or resource["maritalStatus"]
    concept["coding"][0]["extension"] = [{"url": AUTOCODING_EXTENSION_URL}]
    return resource


def _stats() -> dict:
    return {"endpoint_errors": 0, "first_endpoint_error": None}


class _NoCodingEndpoint:
    """A terminology stub whose every search comes back empty."""

    def search_text(self, text, category, mode="hybrid"):
        return []

    def search_batch(self, pairs, mode="hybrid"):
        return [[] for _ in pairs]

    def degradation_report(self) -> dict:
        return {"endpoint_errors": 0, "first_endpoint_error": None}


class TestTheMirrorReadsTheLegsConfig:
    def test_a_custom_codeable_path_makes_a_resource_codable(self):
        corpus = [_condition("c1", at="severity")]
        assert count_codable_resources(corpus) == 0, (
            "the default path table does not reach Condition.severity"
        )
        custom = AutoCoderConfig(codeable_paths={"Condition": ["severity"]})
        assert count_codable_resources(corpus, custom) == 1

    def test_a_custom_path_is_honoured_beside_the_defaults(self):
        corpus = [_condition("c1"), _condition("c2", at="severity")]
        custom = AutoCoderConfig(
            codeable_paths={**DEFAULT_PATHS, "Condition": ["code", "severity"]}
        )
        assert count_codable_resources(corpus) == 1
        assert count_codable_resources(corpus, custom) == 2

    def test_a_category_override_and_a_custom_path_unlock_an_unknown_type(self):
        """A type outside ``RESOURCE_TYPE_TO_CATEGORY`` is skipped without the override."""
        corpus = [{"resourceType": "Patient", "id": "p1",
                   "maritalStatus": _concept()}]
        assert count_codable_resources(corpus) == 0
        custom = AutoCoderConfig(
            codeable_paths={**DEFAULT_PATHS, "Patient": ["maritalStatus"]},
            category_overrides={"Patient": "condition"},
        )
        assert count_codable_resources(corpus, custom) == 1

    def test_a_path_that_is_not_a_codeable_concept_is_not_codable(self):
        corpus = [{"resourceType": "Patient", "id": "p1", "name": [{"text": "x"}]}]
        custom = AutoCoderConfig(
            codeable_paths={**DEFAULT_PATHS, "Patient": ["name.text"]},
            category_overrides={"Patient": "condition"},
        )
        assert count_codable_resources(corpus, custom) == 0

    def test_a_disabled_leg_has_nothing_codable(self):
        corpus = [_condition("c1")]
        assert count_codable_resources(corpus, AutoCoderConfig(enabled=False)) == 0

    def test_the_default_mirror_is_the_legs_own_config(self):
        from fhir4ds.realism.piqi_autocoding import _autocoder_config

        corpus = [_condition("c1"), {"resourceType": "Patient", "id": "p1"}]
        assert count_codable_resources(corpus) == count_codable_resources(
            corpus, _autocoder_config("certain", "hybrid")
        )


class TestTheTripwireIsNotBlindToACustomPath:
    def test_a_corpus_codable_only_through_a_custom_path_still_raises(self):
        corpus = [_condition("c1", at="severity")]
        custom = AutoCoderConfig(codeable_paths={"Condition": ["severity"]})
        with pytest.raises(
            AutocodingCoverageError, match="despite 1 with usable search text"
        ):
            assert_autocoding_coded_something(corpus, _stats(), custom)

    def test_without_the_legs_config_the_same_corpus_looks_uncodable(self):
        """The pre-fix behaviour: the silent no-op this finding is about."""
        corpus = [_condition("c1", at="severity")]
        stats = _stats()
        assert assert_autocoding_coded_something(corpus, stats) == 0
        assert stats["codable_resources"] == 0

    def test_an_uncodable_corpus_still_writes_no_alarm(self):
        """QA-D12-002 keeps holding: a Patient-only corpus has nothing due."""
        stats = _stats()
        assert assert_autocoding_coded_something(
            [{"resourceType": "Patient", "id": "p1", "gender": "female"}], stats
        ) == 0
        assert stats["codable_resources"] == 0

    def test_a_leg_that_coded_something_returns_the_count_and_never_raises(self):
        corpus = [_coded(_condition("c1", at="severity"))]
        custom = AutoCoderConfig(codeable_paths={"Condition": ["severity"]})
        assert assert_autocoding_coded_something(corpus, _stats(), custom) == 1


class TestTheLegRunsWithThatConfig:
    def test_run_autocoder_constructs_the_shared_config(self, monkeypatch):
        """The leg and the tripwire must not drift: one factory, one config."""
        import duckdb

        captured: dict = {}

        class _FakeAutoCoder:
            CACHE_TABLE = "fake_cache"

            def __init__(self, endpoint, con, *, config):
                captured["config"] = config
                self._config = config
                self._engine_version = "test"

            def augment_resources(self, resources):
                return None

        class _CacheConn:
            def execute(self, sql):
                class _Result:
                    def fetchone(self_inner):
                        return (0,)

                return _Result()

            def close(self):
                return None

        monkeypatch.setattr(
            "fhir4ds.cql.loader.auto_coder.AutoCoder", _FakeAutoCoder
        )
        monkeypatch.setattr(duckdb, "connect", lambda **_kwargs: _CacheConn())

        pa.run_autocoder([], _NoCodingEndpoint(), min_match_grade="exact",
                         search_mode="lexical", threads=1)

        config = captured["config"]
        assert isinstance(config, AutoCoderConfig)
        assert config.min_match_grade == "exact"
        assert config.search_mode == "lexical"
        assert config.codeable_paths == DEFAULT_PATHS
        # and the tripwire's mirror is THIS config, not a second one
        assert count_codable_resources([_condition("c1")], config) == 1
