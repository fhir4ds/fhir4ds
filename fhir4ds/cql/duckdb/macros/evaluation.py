"""The CQL current-time family and the macros that embed the evaluation-request offset.

The bodies are rendered from the explicit ``EvaluationRequest`` (default UTC;
FHIR4-167) so they never follow the session ``TimeZone`` or the host clock.
``fhir4ds.set_evaluation_request`` re-registers them for a connection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fhir4ds.cql.duckdb.evaluation import EvaluationRequest
from fhir4ds.cql.translator.evaluation_sql import (
    now_sql,
    timeofday_sql,
    today_date_sql,
)

if TYPE_CHECKING:
    import duckdb

__all__ = ["register_current_time_macros", "register_to_string_macro"]


def register_current_time_macros(con: duckdb.DuckDBPyConnection, request: EvaluationRequest) -> None:
    """``Now()`` (VARCHAR), ``Today()`` (DATE), ``TimeOfDay()`` (VARCHAR ``THH:MM:SS``)."""
    con.execute(f"CREATE OR REPLACE MACRO Now() AS {now_sql(request)}")
    con.execute(f"CREATE OR REPLACE MACRO Today() AS {today_date_sql(request)}")
    con.execute(f"CREATE OR REPLACE MACRO TimeOfDay() AS {timeofday_sql(request)}")


def register_to_string_macro(con: duckdb.DuckDBPyConnection, request: EvaluationRequest) -> None:
    # String conversion. CQL Appendix B defines String conversions for scalar
    # primitive/temporal/Quantity/Ratio values, not structural List/Tuple values.
    structural_type_guard = (
        "ends_with(typeof(x), '[]') "
        "OR starts_with(typeof(x), 'STRUCT') "
        "OR starts_with(typeof(x), 'MAP') "
        "OR typeof(x) = 'JSON'"
    )
    # CQL §ToString Table 9-G defines the Decimal string representation
    # format as (-)?#0.0# — at least one digit before AND after the decimal
    # point, with optional trailing digits. §ToString also states: "The
    # result of any ToString must be round-trippable back to the source
    # value." DuckDB's CAST(decimal AS VARCHAR) emits all declared scale
    # digits (e.g., DECIMAL(38,8) renders 0.1 as '0.10000000'), violating
    # both rules. Normalize DECIMAL inputs by trimming trailing zeros
    # while preserving at least one fractional digit (so 5.0 stays '5.0',
    # not '5'). Mirrors the trailing-zero trim already performed by
    # QuantityToString below.
    con.execute(f"""
        CREATE OR REPLACE MACRO ToString(x) AS
        CASE
            WHEN x IS NULL THEN NULL
            WHEN {structural_type_guard} THEN NULL
            WHEN starts_with(typeof(x), 'DECIMAL') THEN
                CASE
                    WHEN ends_with(
                        regexp_replace(CAST(x AS VARCHAR), '0+$', ''),
                        '.'
                    )
                    THEN regexp_replace(CAST(x AS VARCHAR), '0+$', '') || '0'
                    ELSE regexp_replace(CAST(x AS VARCHAR), '0+$', '')
                END
            WHEN typeof(x) = 'VARCHAR'
                AND regexp_full_match(
                    CAST(x AS VARCHAR),
                    '^T[0-9]{{2}}(:[0-9]{{2}}(:[0-9]{{2}}(\\.[0-9]{{1,3}})?)?)?(Z|[+-][0-9]{{2}}:[0-9]{{2}})?$'
                )
                THEN substr(CAST(x AS VARCHAR), 2)
            WHEN typeof(x) = 'VARCHAR'
                AND regexp_full_match(CAST(x AS VARCHAR), '^[0-9]{{4}}(-[0-9]{{2}}){{0,2}}T$')
                THEN regexp_replace(CAST(x AS VARCHAR), 'T$', '')
            -- CQL #datetime-2 (cql-tests #88/#185): an offset-less DateTime
            -- assumes the timezone offset of the evaluation request timestamp
            -- (explicit EvaluationRequest, default UTC; FHIR4-167), and the
            -- DateTime ISO form always carries the offset.
            WHEN typeof(x) = 'VARCHAR'
                AND regexp_full_match(
                    CAST(x AS VARCHAR),
                    '^[0-9]{{4}}(-[0-9]{{2}}){{0,2}}T[0-9]{{2}}(:[0-9]{{2}}){{0,2}}(\\.[0-9]{{1,3}})?$'
                )
                                THEN CAST(x AS VARCHAR) || '{request.offset_suffix()}'
            ELSE CAST(x AS VARCHAR)
        END
    """)

    # Structural List/Tuple values have no String conversion (CQL Appendix B).
    con.execute(f"""
        CREATE OR REPLACE MACRO ConvertsToString(x) AS
        CASE
            WHEN x IS NULL THEN NULL
            WHEN {structural_type_guard} THEN false
            ELSE true
        END
    """)
