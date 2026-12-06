"""QA-13-001 — the desktop concept-map helper reads `match.equivalence` like the app does.

`tests/omop_translate.py` stands in for `web/shared/compose/conceptMap.ts` in the desktop OMOP
gate, so the R4 4.10.15.1 rules are pinned on both sides of the language boundary here — no
network, no server.
"""

from __future__ import annotations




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

    def test_a_refused_entry_maps_nothing(self):
        from .omop_translate import _concept_id_of

        entry = self._entry([self._match("equivalent", "9")], status="400")
        assert _concept_id_of(entry, self.TARGET) is None
