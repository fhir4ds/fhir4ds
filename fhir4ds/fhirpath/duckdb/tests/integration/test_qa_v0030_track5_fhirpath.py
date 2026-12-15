"""v0.0.30 Track 5 FHIRPath regression suite (Domains 1 & 2).

Covers all Track 5 FHIRPath fixes across both forced Python fallback and native
C++ DuckDB extension registrations:
- QA-D01-002 (HIGH): clean shortest-round-trip fixed-point decimal formatting on
  owned JSON reals (`fhirpath_json`, `fhirpath`, `fhirpath_text`)
- QA-D01-003 (MEDIUM): `fhirpath_timestamp` (`IsDateTimeText`) real calendar,
  clock, year != 0000, and timezone offset <= ±14:00 validation
- QA-D01-004 (MEDIUM): `fhirpath_date` rejects non-`T` trailing garbage, year
  `0000`, and invalid `T` tails (`2024-01-01Tbad`) on both engines
- QA-D01-005 (MEDIUM): shadow-only `_valueString` choice `is` assertion does not
  override core `[True]` with `[]` in Python fallback
- QA-D01-008 (LOW): `import fhir4ds.fhirpath.models` skips non-`.json` entries
  (such as `__pycache__`) without raising `IsADirectoryError`
- QA-D02-001 (HIGH): sourced `<expr>.iif($this ...)` evaluates criterion against
  `$this` (not `outer_input`) while keeping criterion `defineVariable` scope
- QA-D02-002 (HIGH): `jsonNumbersEquivalent` applies least-precision rounding at
  `cmp_prec == 0` while preserving exact 64-bit integer inequality above 2^53
- QA-D02-003 (HIGH): zero-valued cross-unit Quantity `~` uses unit conversion
  scale from magnitude 1, never `scale = 1` fallback
- QA-D02-004 (MEDIUM): one-sided timezone mismatch under `~` returns `false` on
  both engines (and `true` under `!~`)
- QA-D02-005 (MEDIUM): Python `_quantities_equivalent` uses month-space for
  year/month pairs (`1.01 years ~ 12.12 months`, `1.01 months ~ 1.01 'mo'`)
- QA-D02-006 (MEDIUM): `{"v": true} ~ {"v": 1}` and `{"v": false} ~ {"v": 0}`
  return `false` on both engines
- QA-D02-007 (MEDIUM): `trace({})` and `trace(missing)` handle empty labels
  without crashing (`fhirpath_is_valid` returns `True`, input preserved)
"""

from __future__ import annotations

import importlib
import json
import sys

import duckdb
import pytest


def _make_connection(backend: str, monkeypatch: pytest.MonkeyPatch) -> duckdb.DuckDBPyConnection:
    from fhir4ds.fhirpath.duckdb.extension import register_fhirpath

    if backend == "python":
        con = duckdb.connect()
        monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
        assert register_fhirpath(con) is False
        return con
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is True
    return con


@pytest.fixture(params=["python", "cpp"])
def conn(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    con = _make_connection(request.param, monkeypatch)
    yield con
    con.close()


# ---------------------------------------------------------------------------
# QA-D01-002: Clean decimal formatting on JSON reals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("doc", "expr", "expected_list", "expected_text", "expected_json"),
    [
        ('{"v":0.1}', "v", ["0.1"], "0.1", "[0.1]"),
        ('{"v":0.1}', "v.first()", ["0.1"], "0.1", "[0.1]"),
        ('{"v":0.3}', "v.first()", ["0.3"], "0.3", "[0.3]"),
        ('{"v":0.000001}', "v", ["0.000001"], "0.000001", "[0.000001]"),
        ('{"v":0.000001}', "v.first()", ["0.000001"], "0.000001", "[0.000001]"),
        ('{"v":1e-6}', "v.first()", ["0.000001"], "0.000001", "[0.000001]"),
        ('{"v":1e-10}', "v", ["0.0000000001"], "0.0000000001", "[0.0000000001]"),
        ('{"v":1e-10}', "v.first()", ["0.0000000001"], "0.0000000001", "[0.0000000001]"),
        (
            json.dumps(
                {
                    "resourceType": "Observation",
                    "component": [{"valueQuantity": {"value": 0.3, "unit": "mg"}}],
                }
            ),
            "Observation.component.value.ofType(Quantity).value",
            ["0.3"],
            "0.3",
            "[0.3]",
        ),
    ],
)
def test_qa_d01_002_json_real_clean_decimal_rendering(
    conn, doc, expr, expected_list, expected_text, expected_json
):
    assert conn.execute("SELECT fhirpath(?::JSON, ?)", [doc, expr]).fetchone()[0] == expected_list
    assert conn.execute("SELECT fhirpath_text(?::JSON, ?)", [doc, expr]).fetchone()[0] == expected_text
    assert conn.execute("SELECT fhirpath_json(?::JSON, ?)", [doc, expr]).fetchone()[0] == expected_json


# ---------------------------------------------------------------------------
# QA-D01-003: fhirpath_timestamp calendar/clock/offset validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "invalid_dt",
    [
        "2024-99-01T10:00:00Z",
        "2024-00-01T10:00:00Z",
        "2024-02-30T10:00:00Z",
        "2023-02-29T10:00:00Z",
        "2024-01-01T25:00:00Z",
        "2024-01-01T24:00:00Z",
        "2024-01-01T10:60:00Z",
        "2024-01-01T10:00:60Z",
        "2024-01-01T10:00:00+14:01",
        "2024-01-01T10:00:00-14:01",
        "2024-01-01T10:00:00+99:99",
        "0000-01-01T00:00:00Z",
        "0000T",
    ],
)
def test_qa_d01_003_fhirpath_timestamp_rejects_invalid_datetimes(conn, invalid_dt):
    doc = json.dumps({"dt": invalid_dt})
    assert conn.execute("SELECT fhirpath_timestamp(?::JSON, 'dt')", [doc]).fetchone()[0] is None


@pytest.mark.parametrize(
    "valid_dt",
    [
        "2024-02-29T23:59:59.999+14:00",
        "2024-02-29T00:00:00-14:00",
        "2024-01-01T12:30:00Z",
        "2024-01-01T",
        "2024-01T",
        "2024T",
    ],
)
def test_qa_d01_003_fhirpath_timestamp_accepts_valid_datetimes(conn, valid_dt):
    doc = json.dumps({"dt": valid_dt})
    assert conn.execute("SELECT fhirpath_timestamp(?::JSON, 'dt')", [doc]).fetchone()[0] == valid_dt


# ---------------------------------------------------------------------------
# QA-D01-004: fhirpath_date rejects garbage suffixes, year 0000, invalid T tail
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "invalid_date",
    [
        "2024-01-01garbage",
        "2024-01-01 12:00:00",
        "2024-01-01-99",
        "2024-01-01Tbad",
        "2024-01-01T25:00:00Z",
        "2024-01-01T12:00:00+14:01",
        "0000",
        "0000-01",
        "0000-01-01",
        "0000-01-01T10:00:00Z",
        "2023-02-29",
        "2024-13-01",
    ],
)
def test_qa_d01_004_fhirpath_date_rejects_invalid_dates(conn, invalid_date):
    doc = json.dumps({"d": invalid_date})
    assert conn.execute("SELECT fhirpath_date(?::JSON, 'd')", [doc]).fetchone()[0] is None


@pytest.mark.parametrize(
    ("raw_date", "expected"),
    [
        ("2024", "2024"),
        ("2024-02", "2024-02"),
        ("2024-02-29", "2024-02-29"),
        ("2024-01-01T", "2024-01-01"),
        ("2024-01-01T12:30:00Z", "2024-01-01"),
        ("2024-01-01T12:30:00+14:00", "2024-01-01"),
    ],
)
def test_qa_d01_004_fhirpath_date_accepts_valid_dates(conn, raw_date, expected):
    doc = json.dumps({"d": raw_date})
    assert conn.execute("SELECT fhirpath_date(?::JSON, 'd')", [doc]).fetchone()[0] == expected


# ---------------------------------------------------------------------------
# QA-D01-005 & QA-D01-008: Shadow-only choice `is` and models import safety
# ---------------------------------------------------------------------------


def test_qa_d01_005_shadow_only_choice_is_assertion(conn):
    obs = json.dumps(
        {
            "resourceType": "Observation",
            "_valueString": {
                "id": "vs-1",
                "extension": [{"url": "http://ex", "valueString": "x"}],
            },
        }
    )
    assert conn.execute("SELECT fhirpath(?::JSON, 'value is string')", [obs]).fetchone()[0] == ["true"]
    assert conn.execute("SELECT fhirpath(?::JSON, 'value is integer')", [obs]).fetchone()[0] == ["false"]
    # Control: truly absent choice value still propagates empty per §6.3.1
    empty_obs = json.dumps({"resourceType": "Observation", "id": "o1"})
    assert conn.execute("SELECT fhirpath(?::JSON, 'value is string')", [empty_obs]).fetchone()[0] == []


def test_qa_d01_008_import_fhirpath_models_ignores_non_json():
    # Reloading fhir4ds.fhirpath.models must succeed even when __pycache__ exists.
    sys.modules.pop("fhir4ds.fhirpath.models", None)
    mod = importlib.import_module("fhir4ds.fhirpath.models")
    assert "r4" in mod.models
    assert "choiceTypePaths" in mod.models["r4"]


# ---------------------------------------------------------------------------
# QA-D02-001: Sourced <expr>.iif($this ...) and criterion defineVariable scope
# ---------------------------------------------------------------------------


def test_qa_d02_001_sourced_iif_evaluates_criterion_against_this(conn):
    patient = json.dumps({"resourceType": "Patient", "age": 5, "family": "Smith"})
    assert (
        conn.execute(
            "SELECT fhirpath(?::JSON, ?)",
            [patient, "age.iif($this > 0, 'pos', 'neg')"],
        ).fetchone()[0]
        == ["pos"]
    )
    assert (
        conn.execute(
            "SELECT fhirpath(?::JSON, ?)",
            [patient, "family.iif($this.length() > 3, 'long', 'short')"],
        ).fetchone()[0]
        == ["long"]
    )
    assert (
        conn.execute(
            "SELECT fhirpath(?::JSON, ?)",
            [patient, "'hello'.iif($this.length() > 3, 'long', 'short')"],
        ).fetchone()[0]
        == ["long"]
    )
    assert (
        conn.execute(
            "SELECT fhirpath_is_valid(?)",
            ["'hello'.iif($this.length() > 3, 'long', 'short')"],
        ).fetchone()[0]
        is True
    )
    # Criterion-defined variables still persist per FP-06 EXPLORER while branch
    # variables stay isolated.
    assert (
        conn.execute(
            "SELECT fhirpath(?::JSON, ?)",
            [patient, "iif(defineVariable('dc', 1).select(true), %dc, 0)"],
        ).fetchone()[0]
        == ["1"]
    )
    assert (
        conn.execute(
            "SELECT fhirpath(?::JSON, ?)",
            [patient, "iif(defineVariable('dc', 1).select(true), %dc, 0).select(%dc)"],
        ).fetchone()[0]
        == ["1"]
    )
    assert (
        conn.execute(
            "SELECT fhirpath(?::JSON, ?)",
            [patient, "iif(true, defineVariable('dv', 9).select(1), 2).select(%dv)"],
        ).fetchone()[0]
        == []
    )


# ---------------------------------------------------------------------------
# QA-D02-002: JSON numeric equivalence at cmp_prec == 0 & int64 > 2^53 exactness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("doc", "expr", "expected"),
    [
        ('{"resourceType":"Patient","a":1,"b":1.4}', "a ~ b", ["true"]),
        ('{"resourceType":"Patient","a":1.0,"b":1.4}', "a ~ b", ["true"]),
        ('{"resourceType":"Patient","a":-0.4,"b":0}', "a ~ b", ["true"]),
        ('{"resourceType":"Patient","a":0.5,"b":0}', "a ~ b", ["false"]),
        ('{"resourceType":"Patient","a":-0.5,"b":-1}', "a ~ b", ["true"]),
        (
            '{"resourceType":"Patient","o1":{"x":1.0},"o2":{"x":1.4}}',
            "o1 ~ o2",
            ["true"],
        ),
        (
            '{"resourceType":"Patient","big1":9007199254740992,"big2":9007199254740993}',
            "big1 ~ big2",
            ["false"],
        ),
    ],
)
def test_qa_d02_002_json_numbers_equivalent_zero_precision_and_int64(conn, doc, expr, expected):
    assert conn.execute("SELECT fhirpath(?::JSON, ?)", [doc, expr]).fetchone()[0] == expected


# ---------------------------------------------------------------------------
# QA-D02-003 & QA-D02-005: Quantity equivalence (zero scale & year/month space)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        # QA-D02-003: zero-valued cross-unit scale
        ("0 'mg' ~ 0.4 'g'", ["false"]),
        ("0 'ug' ~ 0.49 'g'", ["false"]),
        ("0 'cm' ~ 0.49 'm'", ["false"]),
        ("0 'cm' ~ 49 'cm'", ["false"]),
        ("0 'kg' ~ 400 'g'", ["true"]),
        ("1 'kg' ~ 1400 'g'", ["true"]),
        # QA-D02-005: month-space year/month equivalence
        ("1.01 years ~ 12.12 months", ["true"]),
        ("1.001 years ~ 12.012 months", ["true"]),
        ("1.01 months ~ 1.01 'mo'", ["true"]),
        ("1 year ~ 12 months", ["true"]),
    ],
)
def test_qa_d02_003_and_005_quantity_equivalence(conn, expr, expected):
    doc = '{"resourceType":"Patient"}'
    assert conn.execute("SELECT fhirpath(?::JSON, ?)", [doc, expr]).fetchone()[0] == expected


# ---------------------------------------------------------------------------
# QA-D02-004: One-sided timezone mismatch under ~ returns false
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("@2012-04-15T15:00:00Z ~ @2012-04-15T15:00:00", ["false"]),
        ("@2012-04-15T15:00:00Z !~ @2012-04-15T15:00:00", ["true"]),
        ("@2012-04-15T15:00:00+05:00 ~ @2012-04-15T15:00:00", ["false"]),
        (
            "(@2012-04-15T15:00:00Z | @2012-04-15T16:00:00Z) ~ (@2012-04-15T16:00:00 | @2012-04-15T15:00:00)",
            ["false"],
        ),
        # Control: matching instants with both offsets stay equivalent
        ("@2012-04-15T15:00:00Z ~ @2012-04-15T17:00:00+02:00", ["true"]),
    ],
)
def test_qa_d02_004_one_sided_timezone_equivalence_is_false(conn, expr, expected):
    doc = '{"resourceType":"Patient"}'
    assert conn.execute("SELECT fhirpath(?::JSON, ?)", [doc, expr]).fetchone()[0] == expected


# ---------------------------------------------------------------------------
# QA-D02-006: Nested complex equivalence bool vs int
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("doc", "expr", "expected"),
    [
        ('{"resourceType":"Patient","o1":{"v":true},"o2":{"v":1}}', "o1 ~ o2", ["false"]),
        ('{"resourceType":"Patient","o1":{"v":false},"o2":{"v":0}}', "o1 ~ o2", ["false"]),
        ('{"resourceType":"Patient","o1":{"v":true},"o2":{"v":true}}', "o1 ~ o2", ["true"]),
    ],
)
def test_qa_d02_006_complex_equivalence_bool_vs_int_is_false(conn, doc, expr, expected):
    assert conn.execute("SELECT fhirpath(?::JSON, ?)", [doc, expr]).fetchone()[0] == expected


# ---------------------------------------------------------------------------
# QA-D02-007: trace() with empty label does not crash
# ---------------------------------------------------------------------------


def test_qa_d02_007_trace_empty_label_does_not_crash(conn):
    doc = '{"resourceType":"Patient","id":"p1"}'
    assert conn.execute("SELECT fhirpath(?::JSON, '(1 | 2).trace({})')", [doc]).fetchone()[0] == [
        "1",
        "2",
    ]
    assert conn.execute("SELECT fhirpath(?::JSON, '(1 | 2).trace(missing)')", [doc]).fetchone()[
        0
    ] == ["1", "2"]
    assert conn.execute("SELECT fhirpath_is_valid('(1 | 2).trace({})')").fetchone()[0] is True
    assert conn.execute("SELECT fhirpath_is_valid('(1 | 2).trace(missing)')").fetchone()[0] is True
