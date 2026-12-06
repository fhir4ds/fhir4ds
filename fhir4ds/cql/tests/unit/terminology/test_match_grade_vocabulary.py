"""The published `match-grade` vocabulary must be the emitted one (QA-19-001).

Iteration 19 filed a documentation defect: the released docs and the
``SearchResult.match_grade`` docstring listed
``certain / probable / ambiguous / no-match`` while the engine emits
``certain / exact / probable / possible / broader``. A consumer filtering
auto-coded Codings by the documented list therefore dropped ``exact``
(the STRONGEST grade, rank 0), ``possible`` and ``broader``.

The authority is medterm4ds's own grade order
(``services/extraction.py::_GRADE_ORDER``), mirrored once in
``fhir4ds.cql.terminology.types``. These tests pin:

* the rank map (emitted grades AND the two legacy read aliases),
* that the AutoCoder's threshold table is derived from it, not a copy,
* that the user-facing docs list every emitted grade.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import fhir4ds
from fhir4ds.cql.loader.auto_coder import (
    _MATCH_GRADE_ORDER,
    _VALID_MATCH_GRADES,
    AutoCoderConfig,
)
from fhir4ds.cql.terminology.types import (
    MATCH_GRADE_ALIASES,
    MATCH_GRADE_RANK,
    MATCH_GRADES,
    UNRANKED_MATCH_GRADE,
    SearchResult,
    match_grade_rank,
)

#: medterm4ds ``services/extraction.py::_GRADE_ORDER`` — the upstream
#: authority. Transcribed here deliberately: this dict must only change when
#: the engine's vocabulary changes.
MEDTERM4DS_GRADE_ORDER = {
    "certain": 0,
    "exact": 0,
    "probable": 1,
    "possible": 2,
    "broader": 3,
}

AUTOCODING_DOC = (
    Path(fhir4ds.__file__).resolve().parents[1]
    / "web/website/docs/user-guide/terminology/autocoding.md"
)


class TestVocabularyConstants:
    def test_emitted_grades_match_the_engine_order(self) -> None:
        assert MATCH_GRADE_RANK == MEDTERM4DS_GRADE_ORDER
        assert set(MATCH_GRADES) == set(MEDTERM4DS_GRADE_ORDER)
        # Declared strongest-first (certain/exact tie at rank 0).
        assert [MATCH_GRADE_RANK[g] for g in MATCH_GRADES] == sorted(
            MATCH_GRADE_RANK.values()
        )

    def test_legacy_aliases_map_onto_emitted_grades(self) -> None:
        assert MATCH_GRADE_ALIASES == {"ambiguous": "possible", "no-match": "broader"}
        for alias, canonical in MATCH_GRADE_ALIASES.items():
            assert alias not in MATCH_GRADE_RANK
            assert canonical in MATCH_GRADE_RANK
            assert match_grade_rank(alias) == MATCH_GRADE_RANK[canonical]

    def test_unranked_sentinel_is_not_an_emitted_grade(self) -> None:
        assert UNRANKED_MATCH_GRADE not in MATCH_GRADES
        assert SearchResult(system="s", code="c").match_grade == UNRANKED_MATCH_GRADE

    @pytest.mark.parametrize("grade", sorted(MEDTERM4DS_GRADE_ORDER))
    def test_every_emitted_grade_ranks(self, grade: str) -> None:
        assert match_grade_rank(grade) == MEDTERM4DS_GRADE_ORDER[grade]

    def test_unknown_and_missing_grades_rank_weakest(self) -> None:
        assert match_grade_rank(None) == 3
        assert match_grade_rank("") == 3
        assert match_grade_rank("bogus") == 3


class TestAutoCoderThresholdTable:
    def test_table_is_derived_from_the_public_rank_map(self) -> None:
        expected = dict(MEDTERM4DS_GRADE_ORDER)
        expected.update(
            {alias: MEDTERM4DS_GRADE_ORDER[c] for alias, c in MATCH_GRADE_ALIASES.items()}
        )
        assert _MATCH_GRADE_ORDER == expected
        assert _VALID_MATCH_GRADES == frozenset(expected)

    @pytest.mark.parametrize("grade", sorted(MEDTERM4DS_GRADE_ORDER))
    def test_config_accepts_every_emitted_grade(self, grade: str) -> None:
        assert AutoCoderConfig(min_match_grade=grade).min_match_grade == grade

    @pytest.mark.parametrize("grade", sorted(MATCH_GRADE_ALIASES))
    def test_config_still_accepts_legacy_aliases(self, grade: str) -> None:
        # Pre-0.0.9 cache rows / old configs keep parsing (NOT A BUG #7 of the
        # iteration-19 registry).
        assert AutoCoderConfig(min_match_grade=grade).min_match_grade == grade

    def test_config_rejects_a_grade_outside_the_vocabulary(self) -> None:
        with pytest.raises(ValueError) as exc_info:
            AutoCoderConfig(min_match_grade="Certain")
        assert "min_match_grade" in str(exc_info.value)


class TestDocumentedVocabulary:
    """A consumer reading the docs must not lose a match."""

    def test_docs_list_every_emitted_grade(self) -> None:
        text = AUTOCODING_DOC.read_text(encoding="utf-8")
        for grade in MATCH_GRADES:
            assert f"`{grade}`" in text or f'"{grade}"' in text, (
                f"match grade {grade!r} is emitted but absent from "
                f"{AUTOCODING_DOC}"
            )

    def test_docs_do_not_present_legacy_spellings_as_emitted_grades(self) -> None:
        text = AUTOCODING_DOC.read_text(encoding="utf-8")
        # The alias names may appear ONLY as accepted-on-read legacy aliases.
        assert "legacy aliases" in text
        for alias in MATCH_GRADE_ALIASES:
            assert f'"{alias}" /' not in text  # the stale config-comment form
            assert f"`{alias}` /" not in text  # the stale emitted-grade list form

    def test_docstring_lists_the_emitted_grades(self) -> None:
        docstring = SearchResult.__doc__ or ""
        for grade in MATCH_GRADES:
            assert grade in docstring, f"{grade!r} missing from SearchResult docstring"
