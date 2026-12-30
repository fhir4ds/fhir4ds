"""The CQL current-time family and the ``ToString`` request offset.

The macro bodies carry NO rendered request: they read the evaluation request
from the engine at evaluation time, through the ``dateTimeNow`` /
``dateTimeToday`` / ``dateTimeTimeOfDay`` functions (native C++
``DateTimeNowFunc`` & co., the Python UDFs on a fallback connection - one
shared request state).  A caller-supplied request therefore reaches every
surface that has the functions - desktop and browser (WASM) alike - as soon
as it is set on the engine (``fhir4ds.set_evaluation_request``; in a browser
without Python, ``cql_set_evaluation_offset`` / ``cql_set_evaluation_timestamp``
on the WASM bundle).  Nothing here reads the session ``TimeZone`` or the host
clock (FHIR4-167).  The translator renders its own SQL from the request
(``fhir4ds/cql/translator/evaluation_sql.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import duckdb

__all__ = ["register_current_time_macros", "register_to_string_macro"]


def register_current_time_macros(con: duckdb.DuckDBPyConnection) -> None:
    """``Now()`` (VARCHAR), ``Today()`` (DATE), ``TimeOfDay()`` (VARCHAR ``THH:MM:SS``)."""
    con.execute("CREATE OR REPLACE MACRO Now() AS dateTimeNow()")
    con.execute("CREATE OR REPLACE MACRO Today() AS CAST(dateTimeToday() AS DATE)")
    con.execute("CREATE OR REPLACE MACRO TimeOfDay() AS dateTimeTimeOfDay()")


def register_to_string_macro(con: duckdb.DuckDBPyConnection) -> None:
    # String conversion. CQL Appendix B defines String conversions for scalar
    # primitive/temporal/Quantity/Ratio values, not structural List/Tuple values.
    structural_type_guard = (
        "ends_with(typeof(x), '[]') "
        "OR starts_with(typeof(x), 'STRUCT') "
        "OR starts_with(typeof(x), 'MAP') "
        "OR typeof(x) = 'JSON'"
    )
    # CQL #datetime-2 (cql-tests #88/#185): an offset-less DateTime assumes
    # the timezone offset of the evaluation request timestamp.  Now() ends
    # with that written offset (``+HH:MM``), so it is read from the engine's
    # request rather than rendered into the macro body.
    con.execute("""
        CREATE OR REPLACE MACRO ToString(x) AS
        CASE
            WHEN x IS NULL THEN NULL
            WHEN """ + structural_type_guard + """ THEN NULL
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
                    '^T[0-9]{2}(:[0-9]{2}(:[0-9]{2}(\\.[0-9]{1,3})?)?)?(Z|[+-][0-9]{2}:[0-9]{2})?$'
                )
                THEN substr(CAST(x AS VARCHAR), 2)
            WHEN typeof(x) = 'VARCHAR'
                AND regexp_full_match(CAST(x AS VARCHAR), '^[0-9]{4}(-[0-9]{2}){0,2}T$')
                THEN regexp_replace(CAST(x AS VARCHAR), 'T$', '')
            WHEN typeof(x) = 'VARCHAR'
                AND regexp_full_match(
                    CAST(x AS VARCHAR),
                    '^[0-9]{4}(-[0-9]{2}){0,2}T[0-9]{2}(:[0-9]{2}){0,2}(\\.[0-9]{1,3})?$'
                )
                THEN CAST(x AS VARCHAR) || substr(dateTimeNow(), -6)
            ELSE CAST(x AS VARCHAR)
        END
    """)

    # Structural List/Tuple values have no String conversion (CQL Appendix B).
    con.execute("""
        CREATE OR REPLACE MACRO ConvertsToString(x) AS
        CASE
            WHEN x IS NULL THEN NULL
            WHEN """ + structural_type_guard + """ THEN false
            ELSE true
        END
    """)
