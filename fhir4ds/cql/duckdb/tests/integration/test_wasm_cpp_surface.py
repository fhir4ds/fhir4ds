"""C++-only function-surface checks for browser/WASM-required DuckDB UDFs."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from .wasm_runtime_helpers import FHIR4_41_NO_PYTHON_STALE

FHIRPATH_REQUIRED = {
    "fhirpath",
    "fhirpath_text",
    "fhirpath_number",
    "fhirpath_date",
    "fhirpath_bool",
    "fhirpath_json",
    "fhirpath_timestamp",
    "fhirpath_quantity",
    "fhirpath_is_valid",
    "fhirpath_predicate",
    "fhirpath_repeat",
}

CQL_REQUIRED = {
    "intervalStart",
    "intervalEnd",
    "intervalWidth",
    "intervalContains",
    "intervalProperlyContains",
    "intervalOverlaps",
    "intervalBefore",
    "intervalAfter",
    "intervalMeets",
    "intervalIncludes",
    "intervalIncludedIn",
    "intervalProperlyIncludes",
    "intervalProperlyIncludedIn",
    "intervalOverlapsBefore",
    "intervalOverlapsAfter",
    "intervalMeetsBefore",
    "intervalMeetsAfter",
    "intervalStartsSame",
    "intervalEndsSame",
    "intervalFromBounds",
    "collapse_intervals",
    "quantityToInterval",
    "dateComponent",
    "dateAddQuantity",
    "dateSubtractQuantity",
    "cqlDifferenceBetween",
    "cqlDurationBetween",
    "HighBoundary",
    "LowBoundary",
    "predecessorOf",
    "successorOf",
    "intervalIntersect",
    "intervalUnion",
    "intervalExcept",
    "intervalOnOrAfter",
    "intervalOnOrBefore",
    # FHIR4-41 peer-aware Start/End. REBUILD REQUIRED: the C++ mirrors are in
    # extensions/cql/src/cql_extension.cpp but not in the shipped bundles yet,
    # so `test_browser_required_functions_exist_without_python_fallback`
    # subtracts `FHIR4_41_PENDING_CQL` while the flag is set.
    "intervalStartWithPeer",
    "intervalEndWithPeer",
    "cqlSameAsP",
    "cqlSameOrAfterP",
    "cqlSameOrBeforeP",
    "dateTimeSameAs",
    "cql_valueset_cache_clear",
    "cql_valueset_cache_add",
    "cql_valueset_cache_size",
    "in_valueset",
}


def _repo_root() -> Path:
    path = Path(__file__).resolve()
    for parent in path.parents:
        if (parent / "extensions").exists() and (parent / "fhir4ds").exists():
            return parent
    raise RuntimeError("Could not locate repository root")


@pytest.fixture
def cpp_only_con():
    # Prefer the ABI-matched PACKAGED bundle (same selector the no-Python harness
    # uses): the build tree keeps whatever variant was configured there last, so
    # a build-tree path silently exercises a stale binary.
    from .wasm_runtime_helpers import extension_paths as _bundle_paths
    from .wasm_runtime_helpers import staged_extension_path

    try:
        extension_paths = _bundle_paths()
    except FileNotFoundError:
        pytest.skip("C++ extension bundles are not built")

    # FHIR4-121: LOAD one staged path per process. Copying the bundle to a fresh
    # temp directory per test makes DuckDB dlopen a new shared object and retain
    # its mappings, which grows the process by ~18 MB of address space per test.
    con = duckdb.connect(":memory:", config={"allow_unsigned_extensions": "true"})
    for src in extension_paths:
        con.execute(f"LOAD '{staged_extension_path(src)}'")
    try:
        yield con
    finally:
        con.close()


def _catalog_names(con: duckdb.DuckDBPyConnection) -> set[str]:
    return {
        row[0]
        for row in con.execute(
            "SELECT function_name FROM duckdb_functions()"
        ).fetchall()
    }


#: REBUILD REQUIRED (FHIR4-41): mirrored in the C++ source but not in the
#: shipped bundles yet — see wasm_runtime_helpers.FHIR4_41_NO_PYTHON_STALE.
# Bundles rebuilt with the FHIR4-41 peer-aware helpers, so nothing is pending.
FHIR4_41_PENDING_CQL: set[str] = set()


def test_browser_required_functions_exist_without_python_fallback(cpp_only_con) -> None:
    names = {name.lower() for name in _catalog_names(cpp_only_con)}
    required = FHIRPATH_REQUIRED | CQL_REQUIRED
    if FHIR4_41_NO_PYTHON_STALE:
        required = required - FHIR4_41_PENDING_CQL
    missing = {name for name in required if name.lower() not in names}
    assert missing == set()


def test_fhirpath_repeat_runs_without_python_fallback(cpp_only_con) -> None:
    resource = {
        "resourceType": "Questionnaire",
        "item": [
            {"linkId": "a", "item": [{"linkId": "a.1"}]},
            {"linkId": "b"},
        ],
    }
    rows = cpp_only_con.execute(
        "SELECT fhirpath_repeat(?, ?)",
        [json.dumps(resource), json.dumps(["item"])],
    ).fetchone()[0]
    assert [json.loads(row)["linkId"] for row in rows] == ["a", "a.1", "b"]


def test_cql_browser_interval_and_boundary_udfs_run_without_python_fallback(cpp_only_con) -> None:
    interval = cpp_only_con.execute(
        "SELECT intervalFromBounds('2024-01-01', '2024-01-31', true, true)"
    ).fetchone()[0]
    assert cpp_only_con.execute("SELECT intervalStart(?)", [interval]).fetchone()[0] == "2024-01-01"
    assert cpp_only_con.execute("SELECT intervalEnd(?)", [interval]).fetchone()[0] == "2024-01-31"
    assert cpp_only_con.execute("SELECT intervalContains(?, '2024-01-15')", [interval]).fetchone()[0] is True
    assert (
        cpp_only_con.execute(
            "SELECT intervalStart('{\"low\":1,\"high\":5,\"lowClosed\":false,\"highClosed\":true}')"
        ).fetchone()[0]
        == "2"
    )
    assert (
        cpp_only_con.execute(
            "SELECT intervalEnd('{\"low\":\"2024-01-01\",\"high\":\"2024-01-31\","
            "\"lowClosed\":true,\"highClosed\":false}')"
        ).fetchone()[0]
        == "2024-01-30"
    )
    assert (
        cpp_only_con.execute(
            "SELECT intervalStart('{\"low\":\"2024-01-01T\",\"high\":\"2024-01-31T\","
            "\"lowClosed\":false,\"highClosed\":true}')"
        ).fetchone()[0]
        == "2024-01-02T"
    )
    assert (
        cpp_only_con.execute(
            "SELECT intervalEnd('{\"low\":\"2024-01-01T\",\"high\":\"2024-01-31T\","
            "\"lowClosed\":true,\"highClosed\":false}')"
        ).fetchone()[0]
        == "2024-01-30T"
    )
    assert cpp_only_con.execute("SELECT HighBoundary('1.587', 8)").fetchone()[0] == "1.58799999"
    assert cpp_only_con.execute("SELECT LowBoundary('1.587', 8)").fetchone()[0] == "1.58700000"
    assert cpp_only_con.execute("SELECT HighBoundary('1.587')").fetchone()[0] == "1.58799999"
    assert cpp_only_con.execute("SELECT LowBoundary('1.587')").fetchone()[0] == "1.58700000"
    assert cpp_only_con.execute("SELECT HighBoundary('2024')").fetchone()[0] == "2024"
    assert cpp_only_con.execute("SELECT LowBoundary('2024')").fetchone()[0] == "2024"
    assert (
        cpp_only_con.execute("SELECT HighBoundary('2024-01-01T08')").fetchone()[0]
        == "2024-01-01T08:59:59.999"
    )
    assert (
        cpp_only_con.execute("SELECT LowBoundary('2024-01-01T08')").fetchone()[0]
        == "2024-01-01T08:00:00.000"
    )
    assert cpp_only_con.execute("SELECT HighBoundary('T10:30')").fetchone()[0] == "T10:30:59.999"
    assert cpp_only_con.execute("SELECT LowBoundary('T10:30')").fetchone()[0] == "T10:30:00.000"
    assert cpp_only_con.execute("SELECT HighBoundary('1e2', 3)").fetchone()[0] == "100.999"
    assert cpp_only_con.execute("SELECT LowBoundary('1e2', 3)").fetchone()[0] == "100.000"
    assert cpp_only_con.execute("SELECT HighBoundary('1e2', 0)").fetchone()[0] == "100"
    assert cpp_only_con.execute("SELECT LowBoundary('1e2', 0)").fetchone()[0] == "100"
    assert cpp_only_con.execute("SELECT HighBoundary('2024-01', 8)").fetchone()[0] == "2024-01-31"
    assert cpp_only_con.execute("SELECT LowBoundary('2024-01', 8)").fetchone()[0] == "2024-01-01"
    assert cpp_only_con.execute("SELECT HighBoundary('T10:30Z', 9)").fetchone()[0] == "T10:30:59.999Z"
    assert cpp_only_con.execute("SELECT LowBoundary('T10:30-05:00', 9)").fetchone()[0] == "T10:30:00.000-05:00"
    assert (
        cpp_only_con.execute("SELECT HighBoundary('2024-01-01T10:30+05:00', 17)").fetchone()[0]
        == "2024-01-01T10:30:59.999+05:00"
    )
    assert (
        cpp_only_con.execute("SELECT LowBoundary('2024-01-01T10:30+05:00', 17)").fetchone()[0]
        == "2024-01-01T10:30:00.000+05:00"
    )
    assert (
        cpp_only_con.execute(
            "SELECT cqlSameAsP('2024-01-01T00:30:00+01:00',"
            "'2024-01-01T00:30:00Z','day')"
        ).fetchone()[0]
        is True
    )
    assert (
        cpp_only_con.execute(
            "SELECT cqlSameAsP('2024-01-01T00:30:00+01:00',"
            "'2023-12-31T23:30:00Z','second')"
        ).fetchone()[0]
        is True
    )
    assert cpp_only_con.execute("SELECT cqlSameAsP('T00:30:00+01:00','T00:30:00Z','hour')").fetchone()[0] is True
    assert cpp_only_con.execute("SELECT cqlSameAsP('T00:30:00+01:00','T23:30:00Z','second')").fetchone()[0] is False
    assert (
        cpp_only_con.execute(
            "SELECT dateTimeSameAs('2024-01-01T00:30:00+01:00',"
            "'2024-01-01T00:30:00Z','day')"
        ).fetchone()[0]
        is True
    )
    assert cpp_only_con.execute("SELECT HighBoundary('2024-13', 8)").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT HighBoundary('2024-01foo', 8)").fetchone()[0] is None
    assert (
        cpp_only_con.execute("SELECT HighBoundary('2024-01-01T10abc+05:00', 17)").fetchone()[0]
        is None
    )
    assert cpp_only_con.execute("SELECT LowBoundary('2024-02-30', 8)").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT HighBoundary('T25:00', 9)").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT LowBoundary('T10:99', 9)").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT HighBoundary('T10:30+99:99', 9)").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT LowBoundary('T10:30+0500', 9)").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT HighBoundary('nan', 3)").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT LowBoundary('1e999', 3)").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT cqlTimezoneOffset('2024-01-01T10:00:00+05:30')").fetchone()[0] == 5.5
    assert cpp_only_con.execute("SELECT cqlTimezoneOffset('2024-01-01T10:00:00+99:99')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT cqlTimezoneOffset('2024-01-01T10:00:00+aa:bb')").fetchone()[0] is None
    assert (
        cpp_only_con.execute(
            "SELECT dateAddQuantity('2024-01-01T00:00:00', '{\"value\":0.5,\"unit\":\"day\"}')"
        ).fetchone()[0]
        == "2024-01-01T00:00:00"
    )  # CQL §Add: 0.5 day truncates to 0 days (above-seconds decimals ignored)
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('2024-02-31', '{\"value\":1,\"unit\":\"day\"}')").fetchone()[0]
        is None
    )
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('2024-01-01', '{\"value\":null,\"unit\":\"day\"}')").fetchone()[0]
        is None
    )
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('2024-01-01', '{\"value\":1e20,\"unit\":\"day\"}')").fetchone()[0]
        is None
    )
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('2024-01-01T10+09', '{\"value\":1,\"unit\":\"day\"}')").fetchone()[0]
        is None
    )
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('2024', '{\"value\":1,\"unit\":\"year\"}')").fetchone()[0]
        == "2025"
    )
    assert cpp_only_con.execute("SELECT cqlDurationBetween('2024', '2025', 'bogus')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT cqlDifferenceBetween('2024', '2025', 'bogus')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT quantityToInterval('not json')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT quantityToInterval('{}')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT quantityToInterval('{\"value\":null,\"unit\":\"day\"}')").fetchone()[0] is None
    assert json.loads(cpp_only_con.execute("SELECT ToQuantity(5)").fetchone()[0])["value"] == 5.0
    assert json.loads(cpp_only_con.execute("SELECT ToQuantity(0.1)").fetchone()[0])["value"] == 0.1
    assert cpp_only_con.execute("SELECT mathRound('-0.5', '0')").fetchone()[0] == "-1"
    assert cpp_only_con.execute("SELECT mathRound('-2.5', '0')").fetchone()[0] == "-3"
    assert cpp_only_con.execute("SELECT mathRound('-2.55', '1')").fetchone()[0] == "-2.6"
    assert cpp_only_con.execute("SELECT mathRound('3.1', NULL)").fetchone()[0] == "3"
    assert cpp_only_con.execute("SELECT mathPower('-2', '0.5')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT predecessorOf('2024-01-15T')").fetchone()[0] == "2024-01-14T"
    assert cpp_only_con.execute("SELECT successorOf('2024-01-15T')").fetchone()[0] == "2024-01-16T"
    assert cpp_only_con.execute("SELECT predecessorOf('0001-01-01')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT successorOf('9999-12-31')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT predecessorOf('T00:00:00.000')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT successorOf('T23:59:59.999')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT predecessorOf(CAST('-9223372036854775808' AS BIGINT))").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT successorOf(CAST('9223372036854775807' AS BIGINT))").fetchone()[0] is None
    q_mod_mg = json.loads(
        cpp_only_con.execute(
            "SELECT quantityModulo('{\"value\":10,\"code\":\"mg\"}', '{\"value\":3,\"code\":\"g\"}')"
        ).fetchone()[0]
    )
    # CQL §Modulo on Quantity (FHIR-59659): the operands are converted to the DIVISOR's
    # unit, so 10 mg mod 3 g is 0.01 g mod 3 g = 0.01 'g' (it was pinned to the left unit).
    assert q_mod_mg["value"] == 0.01
    assert q_mod_mg["code"] == "g"
    q_div_mg = json.loads(
        cpp_only_con.execute(
            "SELECT quantityTruncatedDivide('{\"value\":10,\"code\":\"mg\"}', '{\"value\":3,\"code\":\"g\"}')"
        ).fetchone()[0]
    )
    # Corpus-pinned (TruncatedDivide10By5DQuantity): quantity div cancels
    # units -> dimensionless '1' on BOTH engines. mod keeps a unit: the
    # DIVISOR's (CQL §Modulo on Quantity, FHIR-59659), so the two mod pins
    # below are in mg and g respectively, not in the left operand's unit.
    assert q_div_mg["value"] == 0.0
    assert q_div_mg["code"] == "1"
    q_mod_g = json.loads(
        cpp_only_con.execute(
            "SELECT quantityModulo('{\"value\":10,\"code\":\"g\"}', '{\"value\":3000,\"code\":\"mg\"}')"
        ).fetchone()[0]
    )
    assert q_mod_g["value"] == 1000.0
    assert q_mod_g["code"] == "mg"
    q_div_g = json.loads(
        cpp_only_con.execute(
            "SELECT quantityTruncatedDivide('{\"value\":10,\"code\":\"g\"}', '{\"value\":3000,\"code\":\"mg\"}')"
        ).fetchone()[0]
    )
    assert q_div_g["value"] == 3.0
    assert q_div_g["code"] == "1"
    assert cpp_only_con.execute(
        "SELECT dateAddQuantity('2026-01-01T', '{\"value\":6,\"unit\":\"month\"}')"
    ).fetchone()[0] == "2026-07-01T"
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('2005-05-10T05', '{\"value\":5,\"unit\":\"hour\"}')").fetchone()[0]
        == "2005-05-10T10"
    )
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('2005-05-10T05:05', '{\"value\":5,\"unit\":\"minute\"}')").fetchone()[0]
        == "2005-05-10T05:10"
    )
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('2014T', '{\"value\":24,\"unit\":\"month\"}')").fetchone()[0]
        == "2016T"
    )
    assert cpp_only_con.execute("SELECT dateComponent('T23:20:15.555', 'hour')").fetchone()[0] == 23
    assert cpp_only_con.execute("SELECT dateComponent('2014', 'month')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT dateComponent('2024-13', 'month')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT cqlBeforeP('2024-13', '2025-01', 'month')").fetchone()[0] is None
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('T12', '{\"value\":61,\"unit\":\"minute\"}')").fetchone()[0]
        == "T13"
    )
    assert (
        cpp_only_con.execute("SELECT dateAddQuantity('T12:30', '{\"value\":45,\"unit\":\"second\"}')").fetchone()[0]
        == "T12:30"
    )
    assert (
        cpp_only_con.execute("SELECT dateSubtractQuantity('T00', '{\"value\":1,\"unit\":\"hour\"}')").fetchone()[0]
        == "T23"
    )
    assert cpp_only_con.execute("SELECT SUBSTR(dateTimeTimeOfDay(), 1, 1)").fetchone()[0] == "T"
    assert cpp_only_con.execute("SELECT LENGTH(dateTimeTimeOfDay())").fetchone()[0] == 9
    assert (
        cpp_only_con.execute(
            "SELECT dateTimeSameAs('2024-01-01T00:30:00+01:00', '2023-12-31T23:30:00Z', 'second')"
        ).fetchone()[0]
        is True
    )
    assert cpp_only_con.execute("SELECT dateTimeSameAs('2024-01', '2024-01-15', 'day')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT cqlSameAsP('2024-01-01', '2024-01-01', 'bogus')").fetchone()[0] is None
    assert (
        cpp_only_con.execute("SELECT dateSubtractQuantity('2024-01-01', '{\"value\":0.5,\"unit\":\"day\"}')").fetchone()[0]
        == "2024-01-01"
    )  # CQL §Subtract: 0.5 day truncates to 0 days (above-seconds decimals ignored)
    assert (
        cpp_only_con.execute("SELECT dateSubtractQuantity('2024-01-15', '{\"value\":1.5,\"unit\":\"week\"}')").fetchone()[0]
        == "2024-01-08"
    )
    assert (
        cpp_only_con.execute("SELECT cqlDurationBetween('2005T', '2010T', 'year')").fetchone()[0]
        == '{"start":4,"end":5,"lowClosed":true,"highClosed":true}'
    )
    assert (
        cpp_only_con.execute("SELECT cqlDurationBetween('2012-01-02', '2012', 'month')").fetchone()[0]
        == '{"start":0,"end":10,"lowClosed":true,"highClosed":true}'
    )
    assert (
        cpp_only_con.execute("SELECT cqlDifferenceBetween('2012-01-02', '2012', 'month')").fetchone()[0]
        == '{"start":0,"end":11,"lowClosed":true,"highClosed":true}'
    )
    assert (
        cpp_only_con.execute(
            "SELECT dateAddQuantity('2024-01-01T10:00:00+14:30', '{\"value\":1,\"unit\":\"hour\"}')"
        ).fetchone()[0]
        is None
    )
    assert cpp_only_con.execute("SELECT dateComponent('2024-01-01T10:00:00+14:30', 'hour')").fetchone()[0] is None
    assert (
        cpp_only_con.execute(
            "SELECT cqlDurationBetween('2024-01-01T10:00:00+14:30','2024-01-01T11:00:00+14:30','hour')"
        ).fetchone()[0]
        is None
    )

    dt_interval = cpp_only_con.execute(
        "SELECT intervalFromBounds('2024-01-01T', '2024-01-15T', true, true)"
    ).fetchone()[0]
    assert cpp_only_con.execute("SELECT intervalContains(?, '2024-01-10T')", [dt_interval]).fetchone()[0] is True
    first_half_2026 = cpp_only_con.execute(
        "SELECT intervalFromBounds('2026-01-01T00:00:00.000', '2026-07-01T00:00:00', true, false)"
    ).fetchone()[0]
    june_30_noon = cpp_only_con.execute(
        "SELECT intervalFromBounds('2026-06-30T23:59:59.000+00:00', '2026-06-30T23:59:59.000+00:00', true, true)"
    ).fetchone()[0]
    # AMUX-287: True.  End of the open upper bound is the predecessor of
    # @2026-07-01T00:00:00, i.e. @2026-06-30T23:59:59 at SECOND precision
    # (CQL 1.5 §9.5 End, §6.14 Predecessor), and the overlap asks whether
    # @2026-06-30T23:59:59.000 is same-or-before it.  Seconds and
    # milliseconds are ONE combined decimal precision from CQL 1.4, so the
    # comparison is determined: cql-tests CqlIntervalOperatorsTest
    # ``DateTimeIncludedInNoMillisecondsTrue`` (v1.4) supersedes the pre-1.4
    # ``DateTimeIncludedInNull`` null pin.  (The instant/offset handling this
    # assertion was written for is still exercised: the bounds carry +00:00
    # and are compared as instants; the evaluation-request default is UTC.)
    assert cpp_only_con.execute(
        "SELECT intervalOverlaps(?, ?)",
        [june_30_noon, first_half_2026],
    ).fetchone()[0] is True
    collapsed = cpp_only_con.execute(
        """
        SELECT collapse_intervals(to_json([
            intervalFromBounds('2024-01-01T', '2024-01-15T', true, true),
            intervalFromBounds('2024-01-16T', '2024-01-31T', true, true)
        ]))
        """
    ).fetchone()[0]
    assert "2024-01-01T" in collapsed
    assert "2024-01-31T" in collapsed


def test_cql_browser_logical_and_list_udfs_run_without_python_fallback(cpp_only_con) -> None:
    assert cpp_only_con.execute("SELECT logicalAllTrue([true, true])").fetchone()[0] is True
    assert cpp_only_con.execute("SELECT logicalAnyFalse([true, false])").fetchone()[0] is True
    assert cpp_only_con.execute("SELECT logicalImplies(true, false)").fetchone()[0] is False
    assert cpp_only_con.execute("SELECT logicalImplies('yes', 'false')").fetchone()[0] is None
    assert cpp_only_con.execute("SELECT jsonConcat(['a'], ['b'])").fetchone()[0] == ["a", "b"]
    assert cpp_only_con.execute("SELECT SingletonFrom([1])").fetchone()[0] == "1"
    assert cpp_only_con.execute("SELECT SingletonFrom([true])").fetchone()[0] == "true"
    assert cpp_only_con.execute("SELECT ElementAt([1, 2, 3], 1)").fetchone()[0] == "2"
    assert cpp_only_con.execute("SELECT ElementAt([true, false], 1)").fetchone()[0] == "false"
    assert cpp_only_con.execute("SELECT jsonConcat([1], [2])").fetchone()[0] == ["1", "2"]
    assert cpp_only_con.execute("SELECT jsonConcat([true], [false])").fetchone()[0] == ["true", "false"]


def test_cql_valueset_cache_runs_without_python_fallback(cpp_only_con) -> None:
    valueset_url = "http://example.org/fhir/ValueSet/demo"
    resource = json.dumps({
        "resourceType": "Observation",
        "code": {"coding": [{"system": "http://loinc.org", "code": "1234-5"}]},
    })
    assert cpp_only_con.execute("SELECT cql_valueset_cache_clear()").fetchone()[0] is True
    assert cpp_only_con.execute(
        "SELECT cql_valueset_cache_add(?, ?, ?)",
        [valueset_url, "http://loinc.org", "1234-5"],
    ).fetchone()[0] is True
    assert cpp_only_con.execute("SELECT cql_valueset_cache_size()").fetchone()[0] == 1
    assert cpp_only_con.execute(
        "SELECT in_valueset(?, 'code', ?)",
        [resource, valueset_url],
    ).fetchone()[0] is True


def test_cql_valueset_cache_loaded_empty_marker_amux152(cpp_only_con) -> None:
    """AMUX-152 finding #11: a NULL code with a valid url is the
    loaded-but-empty marker — membership must answer False (loaded,
    definitively not a member), while a url absent from the cache answers
    NULL (unknown / not loaded)."""
    empty_url = "http://example.org/fhir/ValueSet/empty"
    unloaded_url = "http://example.org/fhir/ValueSet/unloaded"
    resource = json.dumps({
        "resourceType": "Observation",
        "code": {"coding": [{"system": "http://loinc.org", "code": "1234-5"}]},
    })
    assert cpp_only_con.execute("SELECT cql_valueset_cache_clear()").fetchone()[0] is True
    assert cpp_only_con.execute(
        "SELECT cql_valueset_cache_add(?, NULL, NULL)",
        [empty_url],
    ).fetchone()[0] is True
    # Marker contributes zero entries to the size but registers the url.
    assert cpp_only_con.execute("SELECT cql_valueset_cache_size()").fetchone()[0] == 0
    assert cpp_only_con.execute(
        "SELECT in_valueset(?, 'code', ?)", [resource, empty_url],
    ).fetchone()[0] is False
    assert cpp_only_con.execute(
        "SELECT cql_equivalent_in_valueset(?, 'code', ?)", [resource, empty_url],
    ).fetchone()[0] is False
    assert cpp_only_con.execute(
        "SELECT in_valueset(?, 'code', ?)", [resource, unloaded_url],
    ).fetchone()[0] is None
    assert cpp_only_con.execute(
        "SELECT cql_equivalent_in_valueset(?, 'code', ?)", [resource, unloaded_url],
    ).fetchone()[0] is None


def test_cql_round_quantity_null_precision_defaults_zero_amux152(cpp_only_con) -> None:
    """AMUX-152 finding #4 (WASM surface): native RoundQuantityTo treats a
    NULL precision as precision 0 (CQL-11 doctrine), matching the Python
    authority, and rounds exact decimal midpoint ties exactly."""
    q = json.dumps({
        "value": 2.675, "unit": "mg", "code": "mg",
        "system": "http://unitsofmeasure.org",
    })
    null_prec = cpp_only_con.execute(
        "SELECT RoundQuantityTo(?, NULL)", [q]
    ).fetchone()[0]
    zero_prec = cpp_only_con.execute(
        "SELECT RoundQuantityTo(?, 0)", [q]
    ).fetchone()[0]
    assert null_prec is not None
    assert json.loads(null_prec)["value"] == json.loads(zero_prec)["value"] == 3.0
    tie = cpp_only_con.execute(
        "SELECT RoundQuantityTo(?, 2)", [q]
    ).fetchone()[0]
    assert json.loads(tie)["value"] == 2.68
