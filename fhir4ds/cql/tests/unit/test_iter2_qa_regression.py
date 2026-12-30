"""Regression tests for iteration-2 QA findings.

QA-002 — intervalIncludes precision mismatch (HIGH):
    Pins how ``_precision_aware_compare`` treats a precision mismatch.
    Seconds and milliseconds are ONE combined decimal precision from CQL
    1.4 (CqlIntervalOperatorsTest.xml ``DateTimeIncludedInNoMillisecondsTrue``,
    v1.4), so a second-precision bound reads as ``.000`` next to a
    millisecond one and the comparison is determined; every other mixed
    precision pair stays uncertain.  The pre-1.4 ``DateTimeIncludedInNull``
    null pin is superseded.

QA-004 — ``exists from [Resource].field C where ...`` (LOW):
    The unsupported retrieve-then-navigate query source form must raise
    a typed TranslationError early instead of emitting SQL that produces
    an opaque DuckDB Binder Error at execution time.
"""

import pytest

from ...errors import TranslationError
from ...parser import parse_cql
from ...translator import CQLToSQLTranslator


def _translate(cql: str) -> str:
    ast = parse_cql(cql)
    translator = CQLToSQLTranslator()
    return translator.translate_library_to_sql(ast)


class TestIntervalPrecisionAwareCompare:
    """QA-002: how the helper treats a precision mismatch.

    Seconds and milliseconds are combined as a single decimal precision
    (CQL 1.4; CqlIntervalOperatorsTest.xml
    ``DateTimeIncludedInNoMillisecondsTrue``), so that pair is determined.
    Any other precision mismatch (e.g. minute vs second) is still uncertain.
    """

    def test_precision_aware_compare_returns_zero_for_ms_vs_second(self):
        """A second-precision value reads as ``.000`` next to a millisecond one."""
        from ...duckdb.udf.interval import _precision_aware_compare

        assert _precision_aware_compare(
            "2026-01-01T00:00:00.000",
            "2026-01-01T00:00:00",
        ) == 0

    def test_precision_aware_compare_returns_none_for_second_vs_minute(self):
        """Every other precision mismatch stays uncertain (None)."""
        from ...duckdb.udf.interval import _precision_aware_compare

        assert _precision_aware_compare(
            "2026-01-01T00:00:30",
            "2026-01-01T00:00",
        ) is None

    def test_precision_aware_compare_returns_zero_for_same_precision(self):
        """Same precision comparisons remain certain."""
        from ...duckdb.udf.interval import _precision_aware_compare

        result = _precision_aware_compare(
            "2026-01-01T00:00:00",
            "2026-01-01T00:00:00",
        )
        assert result == 0

    def test_precision_aware_compare_returns_zero_for_same_ms_precision(self):
        """Millisecond-precision bounds compare certain-equal when identical."""
        from ...duckdb.udf.interval import _precision_aware_compare

        result = _precision_aware_compare(
            "2026-01-01T00:00:00.000",
            "2026-01-01T00:00:00.000",
        )
        assert result == 0


class TestRetrieveAsQuerySourceRaisesTranslationError:
    """QA-004: ``[Resource].field`` query source must fail with a typed error."""

    def test_exists_from_retrieve_field_raises_translation_error(self):
        """``exists from [Observation].code C where C.code = 'X'`` raises."""
        cql = """
        library Q4 version '1.0.0'
        using FHIR version '4.0.1'
        context Patient
        define "T6":
          exists from [Observation].code C where C.code = '12345-6'
        """
        with pytest.raises(TranslationError, match=r"\[Resource\]\.field"):
            _translate(cql)

    def test_retrieve_field_query_source_error_mentions_rewrite(self):
        """Error message guides the author toward the supported form."""
        cql = """
        library Q4 version '1.0.0'
        using FHIR version '4.0.1'
        context Patient
        define "T6":
          exists from [Condition].code C where C.code = '72166-2'
        """
        with pytest.raises(TranslationError) as exc_info:
            _translate(cql)
        # Must mention the resource type and the rewrite suggestion
        message = str(exc_info.value)
        assert "Condition" in message
        assert "rewrite" in message.lower() or "where" in message.lower()
