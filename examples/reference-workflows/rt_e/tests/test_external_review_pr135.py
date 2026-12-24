"""The five findings of the external review of PR #135 (RT-E), each with a failing-then-passing test.

PR135-R01 typed row serialization · R02 SQL identity keeps literals · R03 content-level source
preservation · R04 parity CSV counts both sides and lists missing relations · R05 the model-failure
verdict gates on the surviving relations. Pure predicates are tested with planted faults; the two
tests that read a real warehouse use the public ``fhir4ds`` API on a temporary file.
"""

from __future__ import annotations

import copy
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from rt_e import common, parity, scenarios

FORMER_SENTINEL = "\x00null\x00"      # the NULL sentinel the review found collidable
COLUMNS = [["x", "VARCHAR"]]


def _fp(rows):
    return parity.fingerprint(COLUMNS, rows)


def _compare(left, right):
    return parity.compare(left, right, left_name="direct", right_name="dbt")


def _wrapped(body: str, header: str = "{{ fhir4ds_require_engine('omop', 'main', 'resources') }}\n-- depends_on: x\n") -> str:
    """The documented generated model file: header lines, then the SQL inside a raw block."""
    return f"{header}{{% raw %}}\n{body.rstrip()}\n{{% endraw %}}\n"


# -- PR135-R01 -----------------------------------------------------------------------------


def test_r01_null_the_empty_string_and_the_former_sentinel_are_three_different_values():
    null, empty, sentinel = _fp([[None]]), _fp([[""]]), _fp([[FORMER_SENTINEL]])
    assert not _compare(null, sentinel)["equal"]      # the review's reproducer: was equal
    assert not _compare(null, empty)["equal"] and not _compare(empty, sentinel)["equal"]
    assert parity.normalize_cell(None) is None and parity.normalize_cell(FORMER_SENTINEL) == {"s": FORMER_SENTINEL}


@pytest.mark.parametrize("left, right", [
    ([["1"]], [[1]]), ([[1]], [[1.0]]), ([[1.0]], [[Decimal("1.0")]]), ([[1]], [[True]]),
    ([[Decimal("1.50")]], [[Decimal("1.5")]]),                                  # exact Decimal text, no float rounding
    ([[b"\x00"]], [["\x00"]]), ([[b""]], [[""]]), ([[b"a\x00b"]], [["a", "b"]]),  # bytes as hex
    ([[datetime(2026, 1, 2, 3, 4, 5)]], [[date(2026, 1, 2)]]), ([[datetime(2026, 1, 2)]], [["2026-01-02"]]),
    ([[{"a": [1, None]}]], [[{"a": [1, "None"]}]]),                             # nested null
    ([[b"ab"]], [[b"ab", b""]]),                                               # shape
    ([[{"a": None}]], [[{"a": "null"}]]), ([[{"a": None}]], [[{"a": ""}]]),     # nested null
    ([["a"]], [[{"a": "a"}]]),
    ([[[]]], [[None]]), ([[[]]], [["[]"]]),
])
def test_r01_no_value_of_one_type_is_spelled_like_a_value_of_another(left, right):
    assert parity.digest_rows(left) != parity.digest_rows(right)


def test_r01_decimal_precision_and_bytes_survive_the_serialization():
    exact = Decimal("12345678901234567890.123456789012345678")
    cell = parity.normalize_cell([{"amount": exact, "raw": b"\x00\xff", "when": datetime(2026, 1, 2, 3, 4, 5)}])
    assert json.loads(json.dumps(cell)) == cell                       # one JSON document, no text fallback
    assert cell["a"][0]["o"] == {'{"s": "amount"}': {"d": str(exact)}, '{"s": "raw"}': {"x": "00ff"},
                                 '{"s": "when"}': {"t": ["datetime", "2026-01-02T03:04:05"]}}
    assert parity.normalize_cell({1: "a", "1": "b"}) == {"o": {'{"i": "1"}': {"s": "a"}, '{"s": "1"}': {"s": "b"}}}
    assert float(exact) != exact                                      # a float would have lost the tail


def test_r01_row_multiplicity_shape_and_order():
    assert parity.digest_rows([["a"], ["a"]]) != parity.digest_rows([["a"]])
    assert parity.digest_rows([["a", "b"]]) != parity.digest_rows([["a\x1fb"]])
    assert parity.digest_rows([["a"], ["b"]]) == parity.digest_rows([["b"], ["a"]])
    assert parity.digest_rows([["a\x1f"], ["b"]]) != parity.digest_rows([["a"], ["b\x1f"]])


def test_r01_an_unsupported_cell_type_is_an_error_not_a_text_fallback():
    class Opaque:
        def __str__(self):
            return "looks fine"

    with pytest.raises(TypeError, match="Opaque"):
        parity.normalize_cell(Opaque())


def test_r01_fingerprints_of_different_digest_formats_are_never_compared():
    one, same = _fp([[1]]), _fp([[1]])
    assert one["format"] == parity.DIGEST_FORMAT and _compare(one, same)["equal"]
    older = {k: v for k, v in one.items() if k != "format"}           # a fingerprint of the former, unversioned format
    other = {**one, "format": "something-else"}
    for stale in (older, other):
        with pytest.raises(parity.FormatMismatch):
            _compare(one, stale)
        with pytest.raises(parity.FormatMismatch):
            _compare(stale, one)
    assert not _compare(one, _fp([[2]]))["equal"]
    report = _compare(_fp([[None]]), _fp([[None], [None]]))
    assert report["left_rows"] == 1 and report["right_rows"] == 2 and "rows" not in report


# -- PR135-R02 -----------------------------------------------------------------------------


@pytest.mark.parametrize("left, right", [
    ("SELECT 'a  b' AS x", "SELECT 'a b' AS x"),                      # the review's reproducer
    ("SELECT 'a\n\nb' AS x", "SELECT 'a\nb' AS x"),                    # a newline inside a literal
    ("SELECT 'line\n  two' AS x", "SELECT 'line\ntwo' AS x"),
    ("SELECT 'it''s  x' AS x", "SELECT 'it''s x' AS x"),              # escaped quotes
    ("SELECT 'a \\' b' AS x", "SELECT 'a \\'b' AS x"),
    ('SELECT "a  b" FROM t', 'SELECT "a b" FROM t'),                  # a quoted identifier
    ('SELECT t."Id" FROM t', 'SELECT t."id" FROM t'),
    ("SELECT 'x' -- two  words", "SELECT 'x' -- two words"),          # comment text is not rewritten either
    ("SELECT 'a  \nb' AS x", "SELECT 'a\nb' AS x"),                      # trailing whitespace INSIDE a literal
    ('SELECT "a  \n b" FROM t', 'SELECT "a\n b" FROM t'),              # and inside a quoted identifier
    ("SELECT 'a' AS x\n\nFROM t", "SELECT 'a' AS x\nFROM t"),         # a blank line is SQL structure, not the wrapper
])
def test_r02_a_change_inside_a_literal_or_quoted_identifier_fails_the_identity(left, right):
    for a, b in ((left, right), (left, _wrapped(right))):
        verdict = parity.model_identity(a, b)
        assert verdict["equal"] is False, (a, b)
        assert verdict["first_differing_line"] == next(i for i, (x, y) in enumerate(zip(left.splitlines(), right.splitlines(), strict=False)) if x != y)
        assert verdict["left_line"] is not None and verdict["right_line"] is not None


@pytest.mark.parametrize("same", [
    "SELECT 'a  b' AS x\nFROM \"t  u\"\nWHERE s = 'line\n  two' AND q = 'it''s'",
    "SELECT 'a\n\nb'", "SELECT 1", "  SELECT\t1", "SELECT 'x'\n\n\nFROM t",
])
def test_r02_only_the_wrapper_and_line_endings_are_ignored(same):
    assert parity.model_identity(same, _wrapped(same))["equal"] is True
    crlf = _wrapped(same).replace("\n", "\r\n")
    assert parity.model_identity(same, crlf)["equal"] is True
    assert parity.model_identity(same, crlf.replace("\r\n", "\r"))["equal"] is True
    trailing = "\n".join(line + "  \t" for line in _wrapped(same).splitlines()) + "\n"
    assert parity.model_identity(same, trailing)["equal"] is False           # trailing whitespace is content on every line
    header_only = _wrapped(same).replace("}}\n-- depends_on: x\n", "}} \n-- depends_on: x \t\n")
    assert parity.model_identity(same, header_only)["equal"] is True         # the header is not SQL
    other_header = _wrapped(same, header="{{ fhir4ds_require_engine('omop', '', '') }}\n-- depends_on: {{ ref('y') }}\n-- depends_on: {{ ref('z') }}\n")
    assert parity.model_identity(same, other_header)["equal"] is True
    assert parity.model_identity(same.rstrip() + "\n", _wrapped(same))["equal"] is True    # DbtModel.sql's final newline


def test_r02_the_identity_names_the_first_differing_line_and_column():
    body = "SELECT 'a  b' AS x\nFROM t"
    verdict = parity.model_identity(body, _wrapped(body).replace("'a  b'", "'a b'"))
    assert verdict["first_differing_line"] == 0 and verdict["first_differing_column"] == 10
    assert verdict["left_line"] == "SELECT 'a  b' AS x" and verdict["right_line"] == "SELECT 'a b' AS x"
    shorter = parity.model_identity(body + "\nWHERE 1", _wrapped(body))
    assert shorter["equal"] is False and shorter["first_differing_line"] == 2 and shorter["right_line"] is None


def test_r02_a_literal_endraw_tag_in_the_sql_is_part_of_the_wrapper_not_a_difference():
    body = "SELECT '{% endraw %}' AS x\nFROM t"
    seam = _wrapped(body).replace("{% raw %}\nSELECT '{% endraw %}'", "{% raw %}\nSELECT '{% endraw %}{{ '{% endraw %}' }}{% raw %}'")
    assert seam != _wrapped(body)
    assert parity.model_identity(body, seam)["equal"] is True
    assert parity.model_identity(body, seam.replace("}}{% raw %}'", "}}{% raw %} '"))["equal"] is False
    assert parity.unwrap_model_file(body) == body                          # a file without the wrapper is taken as is


# -- PR135-R03 -----------------------------------------------------------------------------


def _warehouse_state(source_rows, relations=None, candidates=()):
    relations = {"omop.person": _fp([[1]])} if relations is None else relations
    return {"source": parity.fingerprint([["id", "VARCHAR"], ["resourceType", "VARCHAR"], ["resource", "JSON"]], source_rows),
            "relations": relations, "candidate_tables": list(candidates)}


PATIENT = ["p1", "Patient", '{"resourceType":"Patient","id":"p1","gender":"female","name":[{"family":"Chalmers"}]}']


def test_r03_a_changed_source_row_that_keeps_its_id_fails_the_gate():
    before = _warehouse_state([PATIENT])
    changed = _warehouse_state([["p1", "Patient", PATIENT[2].replace("Chalmers", "Zimmerman")]])
    assert changed["source"]["rows"] == before["source"]["rows"] == 1   # same ids, same count: invisible to an id-only check
    verdict = scenarios.preservation_ok(before, changed, changed, staged_files_restored=True, restoration_run_ok=True)
    assert verdict["ok"] is False
    assert [k for k, v in verdict["checks"].items() if not v] == ["source_equal_after_refusal", "source_equal_after_restoration"]
    unchanged = _warehouse_state([list(PATIENT)])
    assert scenarios.preservation_ok(before, unchanged, unchanged, staged_files_restored=True, restoration_run_ok=True)["ok"]


@pytest.mark.parametrize("fault, failing", [
    (lambda s: _warehouse_state([PATIENT, PATIENT], s["relations"]), ["source_equal_after_refusal", "source_equal_after_restoration"]),  # extra resource
    (lambda s: _warehouse_state([], s["relations"]), ["source_equal_after_refusal", "source_equal_after_restoration"]),                   # dropped
    (lambda s: _warehouse_state([PATIENT], {**s["relations"], "omop.visit_occurrence": _fp([[1]])}), ["relations_equal_after_refusal", "relations_equal_after_restoration"]),
    (lambda s: _warehouse_state([PATIENT], {"omop.person": _fp([[1], [1]])}), ["relations_equal_after_refusal", "relations_equal_after_restoration"]),
    (lambda s: _warehouse_state([PATIENT], {"omop.person": parity.fingerprint([["id", "BIGINT"]], [[1]])}), ["relations_equal_after_refusal", "relations_equal_after_restoration"]),
    (lambda s: {**_warehouse_state([PATIENT]), "candidate_tables": ["_fhir4ds_staging_1"]}, ["no_candidate_table"]),                     # leftover candidate
])
def test_r03_planted_faults_in_the_source_or_the_relations_fail_the_gate(fault, failing):
    before = _warehouse_state([PATIENT])
    after = fault(before)
    verdict = scenarios.preservation_ok(before, after, after, staged_files_restored=True, restoration_run_ok=True)
    assert verdict["ok"] is False and [k for k, v in verdict["checks"].items() if not v] == failing
    late = scenarios.preservation_ok(before, after, before, staged_files_restored=True, restoration_run_ok=True)
    assert not late["ok"]                                                  # a change after the refusal is not repaired later


def test_r03_an_incomplete_restoration_fails_the_gate():
    before = _warehouse_state([PATIENT])
    ok = {"staged_files_restored": True, "restoration_run_ok": True}
    assert scenarios.preservation_ok(before, before, before, **ok)["ok"]
    assert scenarios.preservation_ok(before, before, before, staged_files_restored=False, restoration_run_ok=True)["checks"] == {
        **dict.fromkeys(scenarios.preservation_ok(before, before, before, **ok)["checks"], True), "staged_files_restored": False}
    assert not scenarios.preservation_ok(before, before, before, staged_files_restored=True, restoration_run_ok=False)["ok"]
    stale = _warehouse_state([PATIENT, PATIENT])                    # the restoration run rebuilt MORE than there was
    verdict = scenarios.preservation_ok(before, before, stale, **ok)
    assert [k for k, v in verdict["checks"].items() if not v] == ["source_equal_after_restoration"]


def test_r03_the_source_fingerprint_reads_the_full_resource_and_its_multiplicity_from_a_real_warehouse(tmp_path):
    import fhir4ds

    common.require_product(Path(__file__).parents[4])
    warehouse = tmp_path / "w.duckdb"
    con = fhir4ds.create_connection(database=str(warehouse))
    try:
        fhir4ds.FHIRDataLoader(con).load_resources([json.loads(PATIENT[2]), {"resourceType": "Patient", "id": "p2"}])
    finally:
        con.close()
    before = scenarios.warehouse_state(warehouse)
    assert before["source"]["rows"] == 2 and before["candidate_tables"] == [] and "main.resources" in before["relations"]

    def writer(statement):
        con = fhir4ds.create_connection(database=str(warehouse))     # a plain writer, not a route
        try:
            con.execute(statement)
        finally:
            con.close()

    writer("UPDATE main.resources SET resource = replace(resource::VARCHAR, 'Chalmers', 'Zimmerman')::JSON WHERE id = 'p1'")
    edited = scenarios.warehouse_state(warehouse)
    writer("INSERT INTO main.resources SELECT * FROM main.resources WHERE id = 'p2'")
    duplicated = scenarios.warehouse_state(warehouse)
    # both writes keep every (id, resourceType): only the resource text and its multiplicity change
    kept = scenarios.preservation_ok(before, edited, edited, staged_files_restored=True, restoration_run_ok=True)
    assert kept["ok"] is False and not kept["checks"]["source_equal_after_refusal"]
    assert scenarios.preservation_ok(before, duplicated, duplicated, staged_files_restored=True, restoration_run_ok=True)["ok"] is False
    assert before["source"] != edited["source"] != duplicated["source"]


# -- PR135-R04 -----------------------------------------------------------------------------


def _parity(direct, dbt, **kw):
    return parity.parity_table(direct, dbt, **kw)


def test_r04_the_csv_carries_each_sides_own_row_count():
    table = _parity({"t": _fp([[1]])}, {"t": _fp([[1], [2]])})
    row = next(r for r in parity_rows_of(table) if r[1] == "direct:t")
    assert row == ["demo", "direct:t", 1, 2, True, True, False, False, "different"]     # was [.., 1, 1, ..]


def parity_rows_of(table, cohort="demo"):
    from rt_e import run

    rows = run.parity_rows(cohort, table)
    assert all(len(r) == len(run.PARITY_HEADER) for r in rows)
    return rows


def test_r04_a_model_missing_on_the_dbt_side_is_a_row_with_an_absent_status():
    table = _parity({"t": _fp([[1], [2], [3]]), "gone": _fp([[7]])}, {"t": _fp([[1], [2], [3]])})
    rows = {r[1]: r for r in parity_rows_of(table)}
    assert rows["direct:gone"] == ["demo", "direct:gone", 1, "", "", "", "", "", "missing on dbt"]
    assert rows["direct:t"][-1] == "equal" and table["all_equal"] is False
    assert scenarios.parity_ok(table) is False


def test_r04_an_unexpected_dbt_only_relation_is_listed_and_not_expected():
    table = _parity({"t": _fp([[1]])}, {"t": _fp([[1]]), "extra": _fp([[1], [2]])})
    rows = {r[1]: r for r in parity_rows_of(table)}
    assert rows["dbt:extra"] == ["demo", "dbt:extra", "", 2, "", "", "", "", "unexpected dbt-only relation"]
    assert table["all_equal"] is False and scenarios.parity_ok(table) is False
    table = _parity({"t": _fp([[1]])}, {"t": parity.fingerprint([["id", "INTEGER"]], [[1]])})
    assert table["all_equal"] is False           # types differ: not equal even with equal rows
    table = _parity({"t": _fp([[1]])}, {"t": _fp([[1]])}, named_steps=())
    assert parity_rows_of(table) == [["demo", "direct:t", 1, 1, True, True, True, True, "equal"]]


def test_r04_only_the_documented_named_steps_are_expected_dbt_only_relations():
    direct = {"t": _fp([[1]])}
    dbt = {"t": _fp([[1]]), "drug_exposure__immunization": _fp([[1], [2]]), "omop_conceptmap": _fp([])}
    table = _parity(direct, dbt)
    assert table["all_equal"] is True and table["unexpected_dbt"] == [] and table["dbt_rows"] == {"drug_exposure__immunization": 2, "omop_conceptmap": 0}
    rows = {r[1]: r for r in parity_rows_of(table)}
    assert rows["dbt:drug_exposure__immunization"] == ["demo", "dbt:drug_exposure__immunization", "", 2, "", "", "", "", "dbt-only named step"]
    assert rows["dbt:omop_conceptmap"][3] == 0 and rows["dbt:omop_conceptmap"][-1] == "dbt-only named step"
    assert _parity(direct, dbt, named_steps=())["all_equal"] is False            # the same project without the allowlist
    assert _parity(direct, dbt, named_steps=("omop_conceptmap",))["unexpected_dbt"] == ["drug_exposure__immunization"]
    # the table route's dbt-only counts come from the parity table handed to it, never from a view run
    view, table_mode = _parity(direct, dbt), _parity(direct, {**dbt, "omop_conceptmap": parity.fingerprint(COLUMNS, [[1], [2], [3]])})
    assert [r[3] for r in parity_rows_of(table_mode, "demo/table") if r[1] == "dbt:omop_conceptmap"] == [3]
    assert [r[3] for r in parity_rows_of(view) if r[1] == "dbt:omop_conceptmap"] == [0]


# -- PR135-R05 -----------------------------------------------------------------------------


def _results(statuses):
    return {"per_model": {n: {"status": s, "execution_time": 0.0} for n, s in statuses.items()}, "passed": 0, "failed": 0, "skipped": 0, "total": len(statuses)}


def _case(statuses=None, relations=None, direct=None, dependencies=None, victim="visit_occurrence"):
    dependencies = dependencies or {"person": [], "person_source": [], "visit_occurrence_source": ["person"],
                                    "visit_occurrence": ["visit_occurrence_source", "person"], "death": ["person"]}
    statuses = statuses or dict.fromkeys(dependencies, "success") | {victim: "error"}
    direct = direct or {n: _fp([[len(n)]]) for n in dependencies}
    relations = {n: copy.deepcopy(direct[n]) for n in dependencies if n != victim} if relations is None else relations
    return scenarios.model_failure_ok(2, _results(statuses), victim, relations, direct, dependencies)


def test_r05_the_verdict_holds_when_only_the_victim_failed_and_every_survivor_equals_the_direct_route():
    verdict = _case()
    assert verdict["ok"], verdict["checks"]
    assert set(verdict["checks"]) == {"dbt_failed", "only_victim_failed", "descendants_skipped", "survivors_succeeded",
                                      "only_expected_relations_missing", "survivors_equal_to_direct", "no_unexpected_relation"}


def test_r05_a_survivor_that_differs_from_the_direct_route_fails_the_verdict():
    base = {"person": _fp([[6]]), "person_source": _fp([[13]]), "visit_occurrence_source": _fp([[22]]), "visit_occurrence": _fp([[16]]), "death": _fp([[4]])}
    for name in ("person", "visit_occurrence_source", "death"):
        relations = {n: copy.deepcopy(fp) for n, fp in base.items() if n != "visit_occurrence"}
        verdict = _case(relations=relations, direct=base)
        assert verdict["ok"], verdict["checks"]                      # the unplanted case passes
        relations[name]["digest"] = "0" * 64                         # a differing digest
        assert _case(relations=relations, direct=base)["checks"]["survivors_equal_to_direct"] is False
        relations[name] = parity.fingerprint([["x", "BIGINT"]], [[len(name)]])   # same rows, another type
        assert _case(relations=relations, direct=base)["checks"]["survivors_equal_to_direct"] is False
        relations[name]["rows"] = 99
        assert _case(relations=relations, direct=base)["checks"]["survivors_equal_to_direct"] is False
        del relations[name]                                           # a survivor that is not there
        verdict = _case(relations=relations, direct=base)
        assert verdict["checks"]["survivors_equal_to_direct"] is False and verdict["checks"]["only_expected_relations_missing"] is False


def test_r05_an_extra_failed_or_skipped_model_fails_the_verdict():
    assert _case()["ok"]
    statuses = {"person": "success", "person_source": "error", "visit_occurrence_source": "skipped", "visit_occurrence": "error", "death": "success"}
    verdict = _case(statuses)
    assert verdict["ok"] is False
    assert [k for k, v in verdict["checks"].items() if not v] == ["only_victim_failed", "survivors_succeeded"]
    statuses = dict(statuses, person_source="success", visit_occurrence_source="success", death="skipped")   # an unrelated skip
    assert [k for k, v in _case(statuses)["checks"].items() if not v] == ["survivors_succeeded"]
    statuses["death"] = "fail"
    assert [k for k, v in _case(statuses)["checks"].items() if not v] == ["only_victim_failed", "survivors_succeeded"]
    del statuses["death"]                                             # a model dbt did not report at all
    assert [k for k, v in _case(statuses)["checks"].items() if not v] == ["survivors_succeeded"]


def test_r05_an_unexpected_surviving_relation_fails_the_verdict():
    base = {"person": _fp([[6]]), "person_source": _fp([[13]]), "visit_occurrence_source": _fp([[22]]), "visit_occurrence": _fp([[16]]), "death": _fp([[4]])}
    relations = {n: copy.deepcopy(fp) for n, fp in base.items() if n != "visit_occurrence"}
    assert _case(relations=relations, direct=base)["ok"]
    relations["stray"] = _fp([[1]])
    assert _case(relations=relations, direct=base)["checks"]["no_unexpected_relation"] is False


def test_r05_a_victim_with_dependents_expects_them_skipped_and_absent():
    dependencies = {"person": [], "visit_occurrence_source": ["person"], "visit_occurrence": ["visit_occurrence_source"],
                    "visit_detail": ["visit_occurrence"], "measurement": ["visit_occurrence"], "death": ["person"]}
    direct = {n: _fp([[len(n)]]) for n in dependencies}
    statuses = dict.fromkeys(dependencies, "success") | {"visit_occurrence": "runtime error", "visit_detail": "skipped", "measurement": "skipped"}
    relations = {n: copy.deepcopy(direct[n]) for n in ("person", "visit_occurrence_source", "death")}
    verdict = _case(statuses, relations, direct, dependencies)
    assert verdict["ok"], verdict["checks"]
    assert scenarios.descendants("visit_occurrence", dependencies) == ["measurement", "visit_detail"]
    present = {**relations, "visit_detail": copy.deepcopy(direct["visit_detail"])}       # a dependent was built
    assert [k for k, v in _case({**statuses, "visit_detail": "success"}, present, direct, dependencies)["checks"].items() if not v] == [
        "descendants_skipped", "only_expected_relations_missing"]
    assert _case(statuses, present, direct, dependencies)["checks"]["only_expected_relations_missing"] is False
    assert _case({**statuses, "visit_detail": "error"}, relations, direct, dependencies)["checks"]["only_victim_failed"] is False
    gone = {k: v for k, v in relations.items() if k != "death"}                          # an unrelated relation is missing
    assert _case(statuses, gone, direct, dependencies)["checks"]["only_expected_relations_missing"] is False
