"""D14 (Patient Matching) regression tests — v0.0.33 evolution, engineer D.

Red-first coverage for the QA-D14 findings (``qa_handoff_d14.md``):

- QA-D14-001 (HIGH): the embedding rules E1-E3 bridge variants of ONE name;
  two household twins whose given names merely land in a band are a
  CONTRADICTION, never a link. ``tests/fixtures/twin_negatives.json``
  (``fhir4ds/matching/scripts/gen_twin_negatives.py``) labels them and the
  corpus-mode precision gate runs the default table on them.
- QA-D14-002: placeholder given names (Babyboy/Babygirl) cannot pass the
  rule-30 sibling guard vacuously and carry no positive evidence.
- QA-D14-003: a scalar / malformed ``given`` or ``line`` degrades at the
  FHIR list<string> boundary; an ingest batch is validated before the
  first write (no half-linked batch).
- QA-D14-004: a veto applies transitively — vetoing a surfaced
  contradiction that is not a linkage edge splits the component.
- QA-D14-005: rule 01's declared fuzzy ``street_line`` has a comparator.
- QA-D14-008: a single-letter given token is an initial ("V."), not a
  generation suffix.
- QA-D14-010: the ingest docstring states the match-before-index order.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from fhir4ds.matching import (
    build_membership,
    excluded_linkage_edges,
    find_contradictions,
    match_corpus,
    match_on_ingest,
    match_patient,
)
from fhir4ds.matching import ingest as m_ingest
from fhir4ds.matching import normalizers as m_norm
from fhir4ds.matching.engine import _field_match
from fhir4ds.matching.evaluation import evaluate_golden, load_golden_corpus
from fhir4ds.matching.fuzzy import name_fuzzy_match, name_variant_band
from fhir4ds.matching.name_embedding import latin_signal, name_distance_band
from fhir4ds.matching.rules import EMBED, FUZZY
from fhir4ds.matching.store import create_matching_tables, index_patient

PHONE = "555-123-4567"
ADDRESS = {"line": ["12 Oak St"], "city": "Springfield", "state": "IL", "postalCode": "62704"}
TWINS = json.loads(
    (Path(__file__).parent / "fixtures" / "twin_negatives.json").read_text(encoding="utf-8")
)


def _patient(pid: str, given, *, last="Smith", dob="2024-03-10", phone=PHONE,
             address=ADDRESS, gender=None) -> dict:
    resource: dict = {
        "resourceType": "Patient",
        "id": pid,
        "name": [{"use": "official", "family": last, "given": given}],
        "birthDate": dob,
    }
    if phone is not None:
        resource["telecom"] = [{"system": "phone", "value": phone}]
    if address is not None:
        resource["address"] = [address]
    if gender is not None:
        resource["gender"] = gender
    return resource


def _conn() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect()
    create_matching_tables(conn)
    return conn


def _rows(conn: duckdb.DuckDBPyConnection, table: str) -> int:
    """Row count of ``table``; 0 when the table was never created."""
    exists = conn.execute(
        "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name = ?", [table]).fetchone()[0]
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) if exists else 0


def _decide(a: dict, b: dict) -> tuple:
    """Index ``b``, match ``a`` against it (self excluded) with the default
    table and with Category-1 alone."""
    conn = _conn()
    index_patient(conn, b)
    default = match_patient(conn, a, exclude=frozenset({a["id"]}))
    cat1 = match_patient(conn, a, exclude=frozenset({a["id"]}), use_embedding=False)
    return default, cat1


# ---------------------------------------------------------------------------
# QA-D14-001: twin / sibling negatives through the default match_patient
# ---------------------------------------------------------------------------

#: same-DOB, same-household twin given-name pairs the raw model BANDS
#: (so the E-rules, not Category-1, are what must refuse them).
BANDED_TWIN_PAIRS = [
    (["A."], ["E."]),          # distinct initials
    (["J"], ["M"]),
    (["X"], ["Z"]),
    (["Jo"], ["Ja"]),          # distinct short names
    (["Bo"], ["Be"]),
    (["Amy"], ["Ann"]),
    (["Alex"], ["Аlex"]),      # mixed-script look-alike (Cyrillic A)
    (["Jonathan"], ["Kathryn"]),  # different anchors
    (["Rick"], ["Nick"]),
    (["Becky"], ["Abbey"]),
    (["Jessica"], ["Rebecca"]),
]


class TestVariantRule:
    @pytest.mark.parametrize("a,b", BANDED_TWIN_PAIRS, ids=lambda g: g[0])
    def test_twins_are_a_contradiction_not_a_band(self, a, b):
        for address in (ADDRESS, None):
            default, cat1 = _decide(_patient("twin-a", a, address=address),
                                    _patient("twin-b", b, address=address))
            assert cat1.outcome == "no_match", "Category-1 must refuse the pair"
            assert name_distance_band(a[0], b[0]) is not None, "fixture must band"
            assert default.outcome == "no_match", (
                f"false merge: {a} vs {b} -> {default.outcome} via "
                f"{default.rule_id} {default.evidence}"
            )

    def test_distinct_initials_never_band_and_consistent_ones_do(self):
        assert name_distance_band("a", "e") == "tight"  # the raw model bands them
        assert name_variant_band("first", "a", "e") is None
        assert name_variant_band("first", "a", "a") == "tight"  # equal: exact agreement
        assert name_variant_band("first", "b", "amy") is None  # inconsistent initial
        assert name_variant_band("first", "a", "amy") is not None  # ABBREV_INITIALS
        assert name_variant_band("first", "a", None) is None

    def test_short_names_need_a_documented_variant_relation(self):
        assert name_variant_band("first", "jo", "ja") is None
        assert name_variant_band("first", "leo", "leu") is None  # 3-char side, no relation
        assert name_variant_band("first", "jo", "joan") is not None  # nickname table
        assert name_variant_band("last", "ng", "nu") is None

    def test_mixed_script_lookalike_is_not_a_variant(self):
        # the runtime DROPS non-Latin letters instead of transliterating:
        # "Аlex" -> "lex" (and "Lex" -> "lex"): a band would compare a
        # truncated name, so equality of the truncated strings proves nothing
        assert latin_signal("Аlex") is None
        assert latin_signal("Alex") == "alex"
        assert latin_signal("李娜") is None  # every letter is dropped
        assert latin_signal("Straße") is None
        assert name_distance_band("alex", "аlex") is not None  # the raw model bands it
        assert name_variant_band("first", "alex", "аlex") is None

    def test_variants_of_one_name_keep_their_band(self):
        assert name_variant_band("first", "mohammed", "muhummad") == "tight"
        assert name_variant_band("first", "justin", "justus") == "mid"
        assert name_variant_band("first", "roberta", "robbie") == "loose"
        # punctuation-only normalization loss is not signal loss
        assert name_variant_band("first", "o’brien", "obrien") == "tight"
        # the anchor is a GIVEN-name rule (no nickname exceptions for surnames)
        assert name_variant_band("last", "abramowicz", "ramowicz") == "tight"


class TestNicknameRelationIsTheAuthority:
    """REV2C-008: the QA-D14-001 veto refused every NON-PREFIX diminutive
    (Leo/Leon, Eve/Evelyn, Mat/Martha) and every nickname pair with another
    first letter (Bob/Rob), although the corpus labels them one name. A
    documented nickname relation links; a shared prefix or first letter
    with no relation still refuses."""

    # the ONC corpus generator (icanbwell/cms-hte-patient-matching-test-set
    # 0.0.6, evaluation/mutations.py) substitutes nicknames from the PyPI
    # ``nicknames`` package (names.csv, ``name,has_nickname,nickname``).
    SOURCED_DIMINUTIVES = [
        ("leo", "leon"),        # names.csv: leo,has_nickname,leon
        ("evelyn", "eve"),      # evelyn,has_nickname,eve
        ("martha", "mat"),      # martha,has_nickname,mat
        ("karla", "carly"),     # karla,has_nickname,carly
        ("hannah", "nanny"),    # hannah,has_nickname,nanny
        ("philadelphia", "delphia"),  # philadelphia,has_nickname,delphia
        ("bob", "rob"),         # already in the robert group; first letters differ
    ]

    @pytest.mark.parametrize("a,b", SOURCED_DIMINUTIVES)
    def test_nickname_table_holds_the_sourced_diminutives(self, a, b):
        assert name_fuzzy_match(a, b), f"{a}/{b} is a sourced nickname pair"
        assert name_fuzzy_match(b, a)

    @pytest.mark.parametrize("a,b", SOURCED_DIMINUTIVES)
    def test_a_known_nickname_of_the_long_name_gets_its_band(self, a, b):
        assert name_distance_band(a, b) is not None, "fixture must band"
        assert name_variant_band("first", a, b) == name_distance_band(a, b)
        assert name_variant_band("first", b, a) == name_distance_band(a, b)

    @pytest.mark.parametrize("a,b", [
        ("mar", "martha"),  # 3-char prefix, no table relation
        ("jo", "john"),     # 2-char prefix; jo belongs to the joan family
        ("leo", "leu"), ("mat", "mel"), ("eve", "eva"), ("jo", "ja"),
    ])
    def test_short_names_without_a_relation_stay_refused(self, a, b):
        assert not name_fuzzy_match(a, b)
        if name_distance_band(a, b) is not None:
            assert name_variant_band("first", a, b) is None

    def test_first_letter_alone_is_no_relation(self):
        # Rob/Robert is a table entry; Rob/Rodney share an R and nothing else
        assert name_fuzzy_match("rob", "robert")
        assert not name_fuzzy_match("rob", "rod")
        assert name_variant_band("first", "rob", "rod") is None
        assert name_variant_band("first", "rod", "ron") is None  # both table names, different families
        # distinct initials and mixed-script look-alikes are unchanged
        assert name_variant_band("first", "a", "e") is None
        assert name_variant_band("first", "alex", "аlex") is None


class TestTwinPrecisionGate:
    """The corpus-mode precision gate runs the DEFAULT rule table (E1-E3
    included) on the twin negatives: precision 1.0, stop-and-investigate."""

    def test_twin_negatives_score_precision_one(self):
        metrics = evaluate_golden(_conn(), TWINS)
        assert metrics.non_duplicate_pairs >= 30
        assert metrics.false_positive_count == 0, (
            "false merge on household twins — stop and investigate: "
            f"{json.dumps(metrics.false_positives, indent=2)}"
        )
        assert metrics.precision == 1.0

    def test_variant_positives_still_link_through_the_e_rules(self):
        metrics = evaluate_golden(_conn(), TWINS)
        assert metrics.duplicate_pairs >= 9
        assert metrics.false_negative_count == 0, json.dumps(metrics.misses, indent=2)
        assert metrics.recall == 1.0

    def test_golden_gate_runs_the_embedding_rules(self):
        metrics = evaluate_golden(_conn(), load_golden_corpus())
        assert metrics.precision == 1.0 and metrics.recall == 1.0
        assert metrics.true_positives == 60


# ---------------------------------------------------------------------------
# QA-D14-002: placeholder newborn names
# ---------------------------------------------------------------------------


class TestPlaceholderNewborns:
    def test_placeholder_twins_do_not_match(self):
        results = _decide(_patient("nb-a", ["Babyboy"], gender="male"),
                          _patient("nb-b", ["Babygirl"], gender="female"))
        for result in results:
            assert result.outcome == "no_match"

    def test_placeholder_vs_named_twin_does_not_match(self):
        for result in _decide(_patient("nb-a", ["Babyboy"]), _patient("nb-b", ["Jane"])):
            assert result.outcome == "no_match"

    def test_placeholder_is_indexed_for_the_guard_but_is_no_evidence(self):
        fields = m_norm.extract_patient_fields(_patient("nb-a", ["Babyboy"]))
        assert fields["first"] == ["babyboy"]
        for mode in ("exact", FUZZY, EMBED):
            assert _field_match("first", ["babyboy"], ["babyboy"], mode)[0] is False
            assert _field_match("first", ["babyboy"], ["babygirl"], mode)[0] is False
        assert m_norm.is_placeholder_name("Baby Boy") is True
        assert m_norm.is_placeholder_name("Bobby") is False

    def test_equal_placeholders_link_as_before(self):
        # two records with the SAME placeholder link on the remaining fields
        # exactly as before the fix (rule 30: unchanged upstream behaviour)
        default, cat1 = _decide(_patient("nb-a", ["Babyboy"]), _patient("nb-b", ["Babyboy"]))
        assert cat1.outcome == "match" and cat1.rule_id == "30"
        assert default.outcome == "match" and default.rule_id == "30"

    def test_placeholder_twins_in_corpus_mode(self):
        conn = _conn()
        for pid, given in (("nb-a", ["Babyboy"]), ("nb-b", ["Babygirl"])):
            index_patient(conn, _patient(pid, given))
        match_corpus(conn, "run")
        assert conn.execute("SELECT COUNT(*) FROM linkage").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# QA-D14-003: FHIR list<string> boundary + atomic ingest batch
# ---------------------------------------------------------------------------


class TestListStringBoundary:
    @pytest.mark.parametrize(
        "bad, expected",
        [(42, None), (True, None), (None, None), ({"a": "John"}, None),
         (["John", 7, None], ["john"]), ("John", ["john"])],
    )
    def test_given_shapes_degrade(self, bad, expected):
        fields = m_norm.extract_patient_fields(
            {"name": [{"family": "Smith", "given": bad}], "birthDate": "1990-01-01"})
        assert fields.get("first") == expected
        assert fields["last"] == ["smith"]

    @pytest.mark.parametrize(
        "bad, expected",
        [(123, None), (True, None), (None, None), ({"n": 12}, None),
         (["12 Oak St", 9], ["12 oak st"]), ("12 Oak St", ["12 oak st"])],
    )
    def test_line_shapes_degrade(self, bad, expected):
        fields = m_norm.extract_patient_fields({"address": [{"line": bad}]})
        assert fields.get("street_line") == expected

    def test_string_values_contract(self):
        assert m_norm.string_values("John") == ["John"]
        assert m_norm.string_values(["John", 5, None, "Jane"]) == ["John", "Jane"]
        assert m_norm.string_values(42) == []
        assert m_norm.string_values({"a": "John"}) == []
        assert m_norm.string_values(None) == []


class TestIngestBatchIsAtomic:
    def test_malformed_fields_degrade_and_the_batch_completes(self):
        conn = _conn()
        report = match_on_ingest(conn, [
            _patient("ok-1", ["Jane"], phone=None, address=None),
            _patient("ok-2", ["Jane"], phone=None, address=None),
            _patient("bad-1", 42, phone=None, address=None),
        ], "run")
        assert report.indexed == 3
        assert conn.execute(
            "SELECT COUNT(*) FROM field_values WHERE patient_id = 'bad-1'").fetchone()[0] == 2

    def test_invalid_id_aborts_before_any_write(self):
        conn = _conn()
        with pytest.raises(ValueError, match="FHIR id pattern"):
            match_on_ingest(conn, [_patient("ok-1", ["Jane"]), _patient("bad|id", ["Jane"])],
                            "run")
        for table in ("field_values", "linkage", "match_audit"):
            assert _rows(conn, table) == 0, f"{table} written by an aborted batch"

    def test_extraction_error_aborts_before_any_write(self, monkeypatch):
        conn = _conn()
        real = m_ingest.extract_patient_fields

        def exploding(resource: dict) -> dict:
            if resource.get("id") == "bad-1":
                raise RuntimeError("malformed beyond degradation")
            return real(resource)

        monkeypatch.setattr(m_ingest, "extract_patient_fields", exploding)
        with pytest.raises(RuntimeError, match="malformed beyond degradation"):
            match_on_ingest(conn, [_patient("ok-1", ["Jane"]), _patient("bad-1", ["Jane"])],
                            "run")
        for table in ("field_values", "linkage", "match_audit"):
            assert _rows(conn, table) == 0, f"{table} written by an aborted batch"


# ---------------------------------------------------------------------------
# QA-D14-004: transitive veto
# ---------------------------------------------------------------------------


class TestTransitiveVeto:
    def _chain(self, conn) -> list[tuple[str, str]]:
        for pid, dob in (("pA", "1980-01-01"), ("pB", "1980-01-02"), ("pC", "1980-01-03")):
            index_patient(conn, _patient(pid, ["John"], dob=dob, address=None))
        match_corpus(conn, "run")
        assert conn.execute("SELECT COUNT(*) FROM linkage").fetchone()[0] == 2
        surfaced = [tuple(c["members"]) for entry in find_contradictions(conn)
                    for c in entry["contradictions"]]
        assert surfaced == [("pA", "pC")]  # NOT a linkage edge (edges: pA|pB, pB|pC)
        return surfaced

    def test_vetoing_a_surfaced_non_edge_pair_splits_the_component(self):
        conn = _conn()
        self._chain(conn)
        assert build_membership(conn) == 1  # one transitive component
        assert build_membership(conn, veto_pairs=[("pA", "pC")]) == 2
        rows = dict(conn.execute(
            "SELECT member_patient_id, individual_id FROM patient_membership").fetchall())
        assert rows["pA"] != rows["pC"], "the vetoed pair still shares a component"

    def test_the_applied_veto_clears_the_contradiction(self):
        conn = _conn()
        vetoed = self._chain(conn)
        assert find_contradictions(conn, veto_pairs=vetoed) == []

    def test_veto_cost_is_reported_not_silent(self):
        conn = _conn()
        self._chain(conn)
        assert excluded_linkage_edges(conn, [("pA", "pC")]) == [("pB", "pC")]
        assert excluded_linkage_edges(conn, [("Patient/pC", "Patient/pA")]) == [("pB", "pC")]
        assert excluded_linkage_edges(conn, [("pA", "pB")]) == [("pA", "pB")]
        assert excluded_linkage_edges(conn) == []

    def test_veto_of_unindexed_patient_is_an_error(self):
        conn = _conn()
        self._chain(conn)
        with pytest.raises(ValueError, match=r"unindexed patients: \['ghost'\]"):
            build_membership(conn, veto_pairs=[("pA", "ghost")])
        with pytest.raises(ValueError, match="unindexed patients"):
            find_contradictions(conn, veto_pairs=[("pA", "ghost")])


# ---------------------------------------------------------------------------
# QA-D14-005: rule 01 street_line comparator
# ---------------------------------------------------------------------------


class TestStreetLineFuzzy:
    def test_declared_fuzzy_street_has_a_comparator(self):
        assert _field_match(
            "street_line", ["12 elm street"], ["12 elm streer"], FUZZY)[:3] == (
            True, True, "12 elm street~12 elm streer")
        assert _field_match("street_line", ["12 oak st"], ["12 elm st"], FUZZY)[:2] == (
            False, False)  # short lines never edit-distance match (CMS E.3 floor)
        assert _field_match("street_line", ["12 elm street"], ["12 elm streer"], "exact")[0] is False

    def test_rule_01_links_a_transposed_street_line(self):
        conn = _conn()
        index_patient(conn, _patient("r1-a", ["Robert"], dob="1955-05-05", phone=None,
                                     address={"line": ["123 Main St."]}))
        result = match_patient(conn, _patient("r1-b", ["Robert"], dob="1955-05-04", phone=None,
                                              address={"line": ["123 Main Srt."]}),
                               exclude=frozenset({"r1-b"}), use_embedding=False)
        assert result.outcome == "match" and result.rule_id == "01"
        assert result.match_type == "fuzzy"


# ---------------------------------------------------------------------------
# QA-D14-008: a single-letter given token is an initial
# ---------------------------------------------------------------------------


class TestSingleLetterGivenIsInitial:
    def test_initial_vs_generation_suffix(self):
        assert m_norm.norm_name_parts("V") == (["v"], [])
        assert m_norm.norm_name_parts("V.") == (["v"], [])
        assert m_norm.norm_name_parts("J.") == (["j"], [])
        # an UNdotted single letter CLOSING a display name is the generation
        # suffix (FHIR R4 HumanName: a generation suffix lives in `suffix`)
        assert m_norm.norm_name_parts("John Smith V") == (["john", "smith"], ["v"])
        assert m_norm.norm_name_parts("Smith Jr") == (["smith"], ["jr"])
        assert m_norm.norm_name_parts("Smith V.") == (["smith", "v"], [])

    def test_initial_is_indexed_as_first_name(self):
        fields = m_norm.extract_patient_fields(_patient("v1", ["V."], address=None))
        assert fields["first"] == ["v"] and "suffix" not in fields
        fields = m_norm.extract_patient_fields(_patient("v2", ["John", "V"], address=None))
        assert fields["first"] == ["john", "v"] and "suffix" not in fields

    def test_initial_matches_its_formal_name(self):
        conn = _conn()
        index_patient(conn, _patient("v-a", ["Victor"], address=None))
        result = match_patient(conn, _patient("v-b", ["V."], address=None),
                               exclude=frozenset({"v-b"}), use_embedding=False)
        assert result.outcome == "match" and result.rule_id == "30"


# ---------------------------------------------------------------------------
# QA-D14-010: ingest docstring order
# ---------------------------------------------------------------------------


def test_ingest_docstring_states_match_before_index():
    doc = m_ingest.__doc__
    assert doc is not None
    assert "match it against the corpus indexed so far" in doc
    assert "index it, match it" not in doc
