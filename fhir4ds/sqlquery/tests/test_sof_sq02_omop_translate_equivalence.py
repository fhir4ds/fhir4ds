"""QA-13-001 — the desktop concept-map helper reads `match.equivalence` like the app does.

`tests/omop_translate.py` stands in for `web/shared/compose/conceptMap.ts` in the desktop OMOP
gate, so the R4 4.10.15.1 rules are pinned on both sides of the language boundary here — no
network, no server.
"""

from __future__ import annotations

import pytest




class TestDesktopTranslateHelperReadsEquivalence:
    """``omop_translate._concept_id_of`` is the reference the OMOP gate stands on.

    It mirrors ``conceptIdOf`` in ``web/shared/compose/conceptMap.ts``, so the same
    R4 4.10.15.1 rules are pinned on both sides of the language boundary without a network.
    """

    TARGET = "urn:athena:concept-id"

    def _entry(self, parameters, status="200"):
        return {
            "response": {"status": status},
            "resource": {"resourceType": "Parameters", "parameter": parameters},
        }

    def _match(self, equivalence, code):
        parts = [{"name": "concept", "valueCoding": {"system": self.TARGET, "code": code}}]
        if equivalence is not None:
            parts.insert(0, {"name": "equivalence", "valueCode": equivalence})
        return {"name": "match", "part": parts}

    def test_unmatched_and_disjoint_are_not_concept_ids(self):
        from .omop_translate import _concept_id_of

        for equivalence in ("unmatched", "disjoint"):
            entry = self._entry([
                {"name": "result", "valueBoolean": True},
                self._match(equivalence, "777777"),
            ])
            assert _concept_id_of(entry, self.TARGET) is None

    def test_a_real_match_after_an_unmatched_one_wins(self):
        from .omop_translate import _concept_id_of

        entry = self._entry([
            {"name": "result", "valueBoolean": True},
            self._match("unmatched", "111111"),
            self._match("equivalent", "222222"),
        ])
        assert _concept_id_of(entry, self.TARGET) == "222222"

    def test_result_false_is_no_correspondence(self):
        from .omop_translate import _concept_id_of

        entry = self._entry([
            {"name": "result", "valueBoolean": False},
            self._match("equivalent", "333333"),
        ])
        assert _concept_id_of(entry, self.TARGET) is None

    def test_genuine_equivalences_still_map(self):
        from .omop_translate import _concept_id_of

        for equivalence in ("equivalent", "wider", "narrower", "subsumes", "specializes", "inexact"):
            entry = self._entry([{"name": "result", "valueBoolean": True}, self._match(equivalence, "7")])
            assert _concept_id_of(entry, self.TARGET) == "7"

    def test_an_absent_equivalence_part_still_maps(self):
        from .omop_translate import _concept_id_of

        entry = self._entry([{"name": "result", "valueBoolean": True}, self._match(None, "4062333")])
        assert _concept_id_of(entry, self.TARGET) == "4062333"

    def test_a_processing_labelled_refusal_maps_nothing(self):
        """The pinned server's shape for "a source SYSTEM no vocabulary covers" (measured 2026-12-06)."""

        from .omop_translate import _concept_id_of

        entry = {
            "response": {
                "status": "400",
                "outcome": {
                    "resourceType": "OperationOutcome",
                    "issue": [
                        {
                            "severity": "error",
                            "code": "processing",
                            "diagnostics": "Source system 'http://hl7.org/fhir/administrative-gender' has no Athena vocabulary correspondence.",
                        }
                    ],
                },
            },
            "resource": {"resourceType": "OperationOutcome", "issue": []},
        }
        assert _concept_id_of(entry, self.TARGET) is None


class TestDesktopTranslateHelperRefusesFailedAnswers:
    """QA-17-001 — a failed entry is not "no correspondence" on the desktop side either.

    The app throws its typed ``ConceptTranslationError`` for these; this helper must not answer ``"0"`` for
    them, because the OMOP gate would then score rows built on a table of zeros.
    """

    TARGET = "urn:athena:concept-id"
    MAP = "urn:medterm4ds:athena-conceptmap"

    def _entry(self, parameters, status="200", issue=None):
        entry = {
            "response": {"status": status},
            "resource": {"resourceType": "Parameters", "parameter": parameters},
        }
        if issue is not None:
            entry["response"]["outcome"] = {"resourceType": "OperationOutcome", "issue": [issue]}
        return entry

    def _match(self, code):
        return {
            "name": "match",
            "part": [
                {"name": "equivalence", "valueCode": "equivalent"},
                {"name": "concept", "valueCoding": {"system": self.TARGET, "code": code}},
            ],
        }

    def test_a_5xx_entry_raises_naming_the_status_and_the_server_detail(self):
        from .omop_translate import _concept_id_of

        entry = self._entry([], status="503", issue={"code": "transient", "diagnostics": "upstream unavailable"})
        with pytest.raises(AssertionError, match="503 transient: upstream unavailable"):
            _concept_id_of(entry, self.TARGET, self.MAP)

    def test_a_429_entry_raises(self):
        from .omop_translate import _concept_id_of

        entry = self._entry([], status="429", issue={"code": "throttled", "diagnostics": "slow down"})
        with pytest.raises(AssertionError, match="429"):
            _concept_id_of(entry, self.TARGET, self.MAP)

    def test_a_request_refusal_raises_but_a_processing_refusal_answers(self):
        from .omop_translate import _concept_id_of

        invalid = self._entry([], status="400", issue={"code": "invalid", "diagnostics": "conceptMapVersion is not supported"})
        with pytest.raises(AssertionError, match="conceptMapVersion is not supported"):
            _concept_id_of(invalid, self.TARGET, self.MAP)
        # …and an unlabelled refusal is a failure too.
        with pytest.raises(AssertionError, match="400"):
            _concept_id_of(self._entry([], status="400"), self.TARGET, self.MAP)

    def test_a_2xx_that_states_nothing_raises(self):
        from .omop_translate import _concept_id_of

        with pytest.raises(AssertionError, match="neither a result nor a match"):
            _concept_id_of(self._entry([]), self.TARGET, self.MAP)
        with pytest.raises(AssertionError, match="no readable per-entry status"):
            _concept_id_of({"resource": {"parameter": []}}, self.TARGET, self.MAP)


class TestDesktopTranslateHelperChecksMatchSource:
    """QA-17-002 — a match the server attributes to ANOTHER concept map is not this map's concept id."""

    TARGET = "urn:athena:concept-id"
    MAP = "urn:medterm4ds:athena-conceptmap"

    def _entry(self, sources):
        parts = [{"name": "equivalence", "valueCode": "equivalent"}]
        parts.append({"name": "concept", "valueCoding": {"system": self.TARGET, "code": "3004249"}})
        return {
            "response": {"status": "200"},
            "resource": {
                "resourceType": "Parameters",
                "parameter": [
                    {"name": "result", "valueBoolean": True},
                    {"name": "match", "part": parts + ([{"name": "source", **sources}] if sources else [])},
                ],
            },
        }

    def test_a_foreign_source_is_skipped(self):
        from .omop_translate import _concept_id_of

        entry = self._entry({"valueUri": "urn:some:other:conceptmap"})
        assert _concept_id_of(entry, self.TARGET, self.MAP) is None

    def test_this_map_with_or_without_a_version_is_accepted(self):
        from .omop_translate import _concept_id_of

        for value in (self.MAP, f"{self.MAP}|2026.11.16.1"):
            entry = self._entry({"valueUri": value})
            assert _concept_id_of(entry, self.TARGET, self.MAP) == "3004249"

    def test_an_absent_or_coding_shaped_source_is_not_a_mismatch(self):
        from .omop_translate import _concept_id_of

        assert _concept_id_of(self._entry(None), self.TARGET, self.MAP) == "3004249"
        coding = self._entry({"valueCoding": {"system": "http://loinc.org", "code": "8480-6"}})
        assert _concept_id_of(coding, self.TARGET, self.MAP) == "3004249"
