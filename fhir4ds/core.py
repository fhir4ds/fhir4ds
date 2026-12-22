"""
Core registration: registers all DuckDB UDFs (FHIRPath + CQL).

Delegates to duckdb_fhirpath_py and duckdb_cql_py, which each try to load
a bundled C++ extension first and fall back to Python UDFs automatically.

Python fallbacks also provide ValueSet expansion functionality not available
in the C++ extensions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    import duckdb

    from fhir4ds.cql.duckdb.evaluation import EvaluationRequest as EvaluationRequest  # noqa: F401 - re-exported for the annotation


def _register_in_valueset_cache(con: "duckdb.DuckDBPyConnection", valueset_cache: dict) -> None:
    """Register cache-backed ``in_valueset`` / ``fhirpath_in_valueset`` macros."""
    from fhir4ds.cql.duckdb.udf.valueset import createValuesetMembershipUdf

    udf_func = createValuesetMembershipUdf(valueset_cache)

    # Use an internal function name and public macros. This lets a caller-provided
    # cache override the placeholder Python UDF or native C++ function without
    # relying on DuckDB's remove_function behavior.
    try:
        con.remove_function("_fhir4ds_in_valueset_cache")
    except Exception:
        pass

    con.create_function(
        "_fhir4ds_in_valueset_cache",
        udf_func,
        null_handling="special",
    )
    con.execute(
        "CREATE OR REPLACE MACRO in_valueset(res, path, vs_url) AS "
        "_fhir4ds_in_valueset_cache(res, path, vs_url)"
    )
    con.execute(
        "CREATE OR REPLACE MACRO fhirpath_in_valueset(res, path, vs_url) AS "
        "_fhir4ds_in_valueset_cache(res, path, vs_url)"
    )


def _register_equivalent_valueset_cache(
    con: "duckdb.DuckDBPyConnection", valueset_cache: dict
) -> None:
    """Register cache-backed ``cql_equivalent_in_valueset`` macros."""
    from fhir4ds.cql.duckdb.udf.valueset import createEquivalentValuesetMembershipUdf

    equiv_udf_func = createEquivalentValuesetMembershipUdf(valueset_cache)

    try:
        con.remove_function("_fhir4ds_equivalent_in_valueset_cache")
    except Exception:
        pass

    con.create_function(
        "_fhir4ds_equivalent_in_valueset_cache",
        equiv_udf_func,
        null_handling="special",
    )
    con.execute(
        "CREATE OR REPLACE MACRO cql_equivalent_in_valueset(res, path, vs_url) AS "
        "_fhir4ds_equivalent_in_valueset_cache(res, path, vs_url)"
    )
    con.execute(
        "CREATE OR REPLACE MACRO fhirpath_equivalent_in_valueset(res, path, vs_url) AS "
        "_fhir4ds_equivalent_in_valueset_cache(res, path, vs_url)"
    )


def _register_valueset_cache(con: "duckdb.DuckDBPyConnection", valueset_cache: dict) -> None:
    """Register cache-backed ValueSet membership functions for standalone use."""
    _register_in_valueset_cache(con, valueset_cache)
    _register_equivalent_valueset_cache(con, valueset_cache)


def _ensure_valueset_membership_surface(con: "duckdb.DuckDBPyConnection") -> None:
    """Ensure generated CQL can call in_valueset and cql_equivalent_in_valueset."""
    import duckdb as _duckdb_mod

    has_in_vs = False
    has_equiv_vs = False
    try:
        con.execute("SELECT in_valueset(NULL, 'code', 'http://example.org/ValueSet/empty')").fetchone()
        has_in_vs = True
    except _duckdb_mod.CatalogException:
        pass
    try:
        con.execute(
            "SELECT cql_equivalent_in_valueset(NULL, 'code', 'http://example.org/ValueSet/empty')"
        ).fetchone()
        has_equiv_vs = True
    except _duckdb_mod.CatalogException:
        pass

    if has_in_vs and has_equiv_vs:
        return
    if not has_in_vs and not has_equiv_vs:
        _register_valueset_cache(con, {})
        return
    if not has_in_vs:
        _register_in_valueset_cache(con, {})
    if not has_equiv_vs:
        _register_equivalent_valueset_cache(con, {})


def register_fhirpath(con: "duckdb.DuckDBPyConnection") -> bool:
    """
    Register FHIRPath UDFs on the given DuckDB connection.

    Tries the bundled C++ extension first; falls back to Python UDFs.
    Returns True if the C++ extension was loaded, False if Python fallback is used.
    """
    import duckdb as _duckdb_mod
    if not isinstance(con, _duckdb_mod.DuckDBPyConnection):
        raise TypeError(
            f"Expected a DuckDB connection for 'con', got {type(con).__name__}"
        )
    from fhir4ds.fhirpath.duckdb.extension import register_fhirpath as _register
    return bool(_register(con))


def register_cql(
    con: "duckdb.DuckDBPyConnection",
    *,
    valueset_cache: dict | None = None,
) -> bool:
    """
    Register CQL UDFs (includes FHIRPath) on the given DuckDB connection.

    Always registers FHIRPath first (C++ or Python), then loads the CQL
    extension (C++ if available, otherwise Python UDFs).  ValueSet expansion
    always uses the Python implementation.

    Returns True if the CQL C++ extension was loaded.
    """
    import logging
    import duckdb as _duckdb_mod
    _logger = logging.getLogger("fhir4ds.core")

    if not isinstance(con, _duckdb_mod.DuckDBPyConnection):
        raise TypeError(
            f"Expected a DuckDB connection for 'con', got {type(con).__name__}"
        )

    from fhir4ds.fhirpath.duckdb.extension import register_fhirpath as _fhirpath_register

    # Step 1: register FHIRPath (C++ bundled extension or Python UDFs)
    _fhirpath_register(con)

    # Step 2: Try C++ CQL extension first for browser-required native functions.
    # Known conformance-sensitive interval/time/boundary conflicts are shadowed
    # back to Python below when running through the Python registration surface.
    from fhir4ds.cql.duckdb.extension import (
        _PYTHON_PREFERRED_CPP_CONFLICTS,
        _try_load_bundled_cpp_extension,
    )
    cql_cpp = _try_load_bundled_cpp_extension(con)

    if cql_cpp:
        _logger.info("CQL C++ extension loaded — registering Python-only supplements")
    else:
        _logger.info("CQL C++ extension not available — using Python UDFs")

    # Step 2a: Register Python UDFs.
    # When C++ is loaded, individual create_function calls that conflict with
    # C++ functions will fail. We wrap the connection in a proxy that silently
    # skips those, allowing Python-only functions within the same registration
    # group to still register. Known C++ functions that remain less complete
    # than Python are shadowed by temporary macros that call private Python UDFs.
    from fhir4ds.cql.duckdb.udf.age import registerAgeUdfs
    from fhir4ds.cql.duckdb.udf.aggregate import registerAggregateUdfs
    from fhir4ds.cql.duckdb.udf.clinical import registerClinicalUdfs
    from fhir4ds.cql.duckdb.udf.conversion import registerConversionCheckUdfs
    from fhir4ds.cql.duckdb.udf.datetime import registerDatetimeUdfs
    from fhir4ds.cql.duckdb.udf.interval import registerIntervalUdfs
    from fhir4ds.cql.duckdb.udf.valueset import registerValuesetUdfs
    from fhir4ds.cql.duckdb.udf.ratio import registerRatioUdfs
    from fhir4ds.cql.duckdb.udf.quantity import registerQuantityUdfs
    from fhir4ds.cql.duckdb.udf.list import registerListUdfs
    from fhir4ds.cql.duckdb.udf.variable import registerVariableUdfs
    from fhir4ds.cql.duckdb.udf.math import registerMathUdfs
    from fhir4ds.cql.duckdb.udf.string import registerStringUdfs
    from fhir4ds.cql.duckdb.udf.logical import registerLogicalUdfs

    class _SafeConnection:
        """Proxy that wraps create_function to skip conflicts and duplicates."""
        def __init__(self, real_con, logger):
            object.__setattr__(self, '_real', real_con)
            object.__setattr__(self, '_logger', logger)

        def _function_exists(self, name: str) -> bool:
            try:
                row = self._real.execute(
                    """
                    SELECT 1
                    FROM duckdb_functions()
                    WHERE lower(function_name) = lower(?)
                    LIMIT 1
                    """,
                    [name],
                ).fetchall()
                # DuckDB 2.0: parameterized query results stay open after
                # fetchone(), blocking create_function on the same
                # connection (ResourceInUseException). Fully DRAINING the
                # result (fetchall) closes it; on 1.5 this is equivalent.
                return bool(row)
            except _duckdb_mod.Error:
                return False

        def _parameter_count(self, fn, args, kwargs) -> int | None:
            import inspect
            parameters = kwargs.get("parameters")
            if parameters is None and len(args) >= 2:
                parameters = args[1]
            if isinstance(parameters, (list, tuple)):
                return len(parameters)
            try:
                signature = inspect.signature(fn)
            except (TypeError, ValueError):
                return None
            count = 0
            for param in signature.parameters.values():
                if param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD):
                    count += 1
                elif param.kind is param.VAR_POSITIONAL:
                    return None
            return count

        def _register_python_shadow(self, name, *args, **kwargs):
            if not args or not callable(args[0]):
                return None
            private_name = f"__fhir4ds_py_{name}"
            try:
                self._real.create_function(private_name, *args, **kwargs)
            except (
                _duckdb_mod.CatalogException,
                _duckdb_mod.InvalidInputException,
                _duckdb_mod.NotImplementedException,
            ):
                self._logger.debug("Skipping private Python UDF %s (already registered)", private_name)
            arity = self._parameter_count(args[0], args, kwargs)
            if arity is None:
                self._logger.debug("Cannot shadow %s with Python macro: unknown arity", name)
                return None
            params = ", ".join(f"arg{i}" for i in range(arity))
            call_args = ", ".join(f"arg{i}" for i in range(arity))
            quoted_name = name.replace('"', '""')
            quoted_private = private_name.replace('"', '""')
            try:
                self._real.execute(
                    f'CREATE OR REPLACE TEMP MACRO "{quoted_name}"({params}) '
                    f'AS "{quoted_private}"({call_args})'
                )
                self._logger.debug("Shadowing C++ UDF %s with Python fallback macro", name)
            except _duckdb_mod.Error as exc:
                self._logger.warning("Failed to shadow C++ UDF %s with Python fallback: %s", name, exc)
            return None

        def create_function(self, name, *args, **kwargs):
            if cql_cpp and self._function_exists(name):
                if name in _PYTHON_PREFERRED_CPP_CONFLICTS:
                    return self._register_python_shadow(name, *args, **kwargs)
                self._logger.debug("Skipping UDF %s (already registered by C++)", name)
                return None
            try:
                return self._real.create_function(name, *args, **kwargs)
            except (_duckdb_mod.CatalogException, _duckdb_mod.InvalidInputException,
                    _duckdb_mod.NotImplementedException) as e:
                self._logger.debug("Skipping UDF %s (already registered or conflict): %s", name, e)
        def __getattr__(self, name):
            return getattr(self._real, name)

    # Always use _SafeConnection for idempotent registration
    reg_con = _SafeConnection(con, _logger)

    for fn, label in [
        (registerAgeUdfs, "age"), (registerAggregateUdfs, "aggregate"),
        (registerClinicalUdfs, "clinical"), (registerConversionCheckUdfs, "conversion"),
        (registerDatetimeUdfs, "datetime"),
        (registerIntervalUdfs, "interval"), (registerValuesetUdfs, "valueset"),
        (registerRatioUdfs, "ratio"), (registerQuantityUdfs, "quantity"),
        (registerListUdfs, "list"), (registerVariableUdfs, "variable"),
        (registerMathUdfs, "math"), (registerStringUdfs, "string"),
        (registerLogicalUdfs, "logical"),
    ]:
        try:
            fn(reg_con)
        except (_duckdb_mod.CatalogException, _duckdb_mod.InvalidInputException,
                _duckdb_mod.NotImplementedException) as e:
            _logger.debug("UDF group %s registration: %s", label, e)

    # Step 2b: Always register SQL macros — they supplement both C++ and Python UDFs
    # with functions like Truncate, IsTrue, IsFalse, Skip, Take, Tail, etc.
    from fhir4ds.cql.duckdb.macros import register_all_macros
    try:
        register_all_macros(con)
    except (_duckdb_mod.CatalogException, _duckdb_mod.InvalidInputException,
            _duckdb_mod.NotImplementedException, _duckdb_mod.BinderException):
        pass  # macros may already exist; that's OK

    # Step 3: ValueSet expansion always uses Python
    if valueset_cache is not None:
        _register_valueset_cache(con, valueset_cache)
    else:
        _ensure_valueset_membership_surface(con)

    # Step 4: Engine 2.x tuning (planner + division semantics). Applied at
    # the register_cql tail so EVERY registration path (fhir4ds.register,
    # fhir4ds.cql.register_udfs, the conformance runners) gets it; idempotent
    # and version-guarded (see helper docstring).
    _apply_engine_2x_planner_tuning(con)

    return cql_cpp


def _apply_engine_2x_planner_tuning(con: "duckdb.DuckDBPyConnection") -> None:
    """Apply the DuckDB 2.x session tuning: one planner setting (validated by the scaling
    matrix) and two settings that restore the 1.5.x semantics translated CQL was written
    against (``error_on_division_by_zero``, ``lambda_syntax``; see below).

    ``SET delim_join_as_cte=false`` — on DuckDB 2.x the delimiter-to-CTE
    planner conversion is pure overhead for fhir4ds population SQL (our SQL
    already uses explicit MATERIALIZED CTEs). Left at the default, planning
    of the correlated lookup shapes is superlinear: CMS2 planning explodes
    from ~0.7s to ~35s+ (measured 2026-11-14, benchmarks/scaling results
    d20v2_* vs d20lever_*). Validated a strict win across all five scaling
    measures at rungs 100/1,000/5,000 (no regression, RSS unchanged).

    Guards: applied only on DuckDB >= 2.0 (the setting does not exist on
    1.5.x); if a future 2.x renames/removes the setting, warn once and
    continue rather than failing registration.
    """
    import duckdb as _duckdb_mod
    import re as _re

    m = _re.match(r"^(\d+)\.", _duckdb_mod.__version__ or "")
    if not m or int(m.group(1)) < 2:
        return
    # delim_join_as_cte: planning blowup (see docstring above).
    try:
        con.execute("SET delim_join_as_cte=false")
    except _duckdb_mod.Error as exc:
        _warn_tuning("delim_join_as_cte", exc)
    # error_on_division_by_zero: DuckDB 2.0 made division/modulo by zero
    # RAISE instead of returning NULL. CQL semantics are NULL on divide-by-
    # zero (official fixture Modulo0By0 expects null), and 1.5.x returned
    # NULL — restore that behavior so generated CQL SQL is engine-neutral.
    try:
        con.execute("SET error_on_division_by_zero=false")
    except _duckdb_mod.Error as exc:
        _warn_tuning("error_on_division_by_zero", exc)
    # lambda_syntax: DuckDB 2.0 rejects the `->` lambda ("Deprecated lambda arrow
    # detected"). 1.5.x accepted it, and every browser connection re-enables it
    # (web/*/src/lib/duckdb-wasm.ts), so desktop and browser accept the same SQL.
    try:
        con.execute("SET lambda_syntax='ENABLE_SINGLE_ARROW'")
    except _duckdb_mod.Error as exc:
        _warn_tuning("lambda_syntax", exc)


def _warn_tuning(name: str, exc: Exception) -> None:
    global _PLANNER_TUNING_WARNED
    if _PLANNER_TUNING_WARNED:
        return
    _PLANNER_TUNING_WARNED = True
    import logging

    logging.getLogger(__name__).warning(
        "%s could not be applied (%s); DuckDB 2.x may plan slowly or "
        "raise on division by zero where CQL expects NULL",
        name,
        exc,
    )


_PLANNER_TUNING_WARNED = False


def set_evaluation_request(
    connection: "duckdb.DuckDBPyConnection",
    timestamp: datetime | None = None,
    *,
    offset_minutes: int | None = None,
) -> EvaluationRequest:
    """Set the CQL evaluation request timestamp (and its timezone offset) for an evaluation.

    CQL 1.5.3 (2019May STU4) Appendix B defines every "current" date and time
    through the *evaluation request timestamp*: Now "returns the date and time
    in the evaluation request timestamp", Today and TimeOfDay likewise; and a
    DateTime without an offset "assume[s] the timezone offset of the
    evaluation request timestamp".  By fhir4ds EVALUATION POLICY the default
    request is UTC on the live clock, on every host; nothing reads the host's
    timezone.  This function makes the request explicit.

    It configures, for ONE evaluation:

    * the Python engine: ``offset_minutes`` is the offset offset-less
      DateTimes assume, and the Now/Today/TimeOfDay UDFs and macros;
    * the translator: every ``CQLToSQLTranslator`` / ``translate_cql`` /
      ``evaluate_measure`` built afterwards without its own
      ``evaluation_timestamp`` / ``evaluation_offset_minutes`` renders the
      current-time family from this request;
    * the native engines, when they provide ``cql_set_evaluation_offset``
      (minutes) and ``cql_set_evaluation_timestamp`` (epoch milliseconds; 0 is
      the live clock) - guarded on their presence.

    Args:
        connection: A DuckDB connection (its Now/Today/TimeOfDay/ToString
            macros are re-registered from the request).
        timestamp: An optional timezone-AWARE ``datetime``: the instant Now(),
            Today() and TimeOfDay() denote (the evaluation is then
            repeatable). Its own offset becomes the request offset. A naive
            timestamp is a ``ValueError``: the rule derives the offset from
            the request timestamp, so it must name one.
        offset_minutes: The request offset in MINUTES from UTC (330 = +05:30,
            585 = +09:45) when only the offset is configured. Must agree with
            ``timestamp`` when both are given.

    Returns:
        The ``EvaluationRequest`` in force.

    Note:
        The Python UDFs are registered per connection but carry no connection
        state, so the Python engine reads ONE process-wide request; set it
        once per process for a given evaluation.
    """
    import logging

    import duckdb as _duckdb_mod

    from fhir4ds.cql.duckdb.evaluation import (
        EvaluationRequest,
        evaluation_request_from,
        set_evaluation_request as _set_process_request,
    )

    _logger = logging.getLogger("fhir4ds.core")
    if not isinstance(connection, _duckdb_mod.DuckDBPyConnection):
        raise TypeError(
            f"Expected a DuckDB connection for 'connection', got {type(connection).__name__}"
        )
    request = evaluation_request_from(timestamp, offset_minutes=offset_minutes)
    _set_process_request(request)

    # The SQL macros of the current-time family embed the request.
    from fhir4ds.cql.duckdb.macros.evaluation import (
        register_current_time_macros,
        register_to_string_macro,
    )

    try:
        register_current_time_macros(connection, request)
        register_to_string_macro(connection, request)
    except _duckdb_mod.Error as exc:
        raise RuntimeError(
            f"could not register the current-time macros for evaluation request {request}: {exc}"
        ) from exc

    # The native engines read ONE process-wide request state
    # (extensions/common/evaluation_request.hpp); both bundled extensions
    # register these setters over it.  Guarded on their presence.
    has_native = connection.execute(
        """
        SELECT
            max(lower(function_name) = 'cql_set_evaluation_offset'),
            max(lower(function_name) = 'cql_set_evaluation_timestamp')
        FROM duckdb_functions()
        """
    ).fetchone()
    if not has_native[0]:
        _logger.debug(
            "cql_set_evaluation_offset is not provided by the loaded extensions; "
            "native evaluation offset not set"
        )
    else:
        connection.execute("SELECT cql_set_evaluation_offset(?)", [request.offset_minutes])
    if has_native[1]:
        fixed_ms = (
            int(request.timestamp.timestamp() * 1000) if request.timestamp is not None else 0
        )
        connection.execute("SELECT cql_set_evaluation_timestamp(?)", [fixed_ms])
    return request
    return request


def register(
    con: "duckdb.DuckDBPyConnection",
    *,
    valueset_cache: dict | None = None,
) -> dict:
    """
    Register all FHIR4DS UDFs (FHIRPath + CQL) on the given DuckDB connection.

    This is the primary entry point. Calling ``register_cql`` subsumes
    FHIRPath registration, so ``register_fhirpath`` is only needed when
    you want FHIRPath alone without the full CQL UDF set.

    This function is idempotent — calling it multiple times on the same
    connection is safe and will skip already-registered UDFs.

    Parameters
    ----------
    con : duckdb.DuckDBPyConnection
    valueset_cache : dict, optional
        Mapping of valueset URLs → sets of codes for ``in_valueset``.

    Returns
    -------
    dict  ``{"fhirpath_cpp": bool, "cql_cpp": bool}``

    Raises
    ------
    TypeError
        If *con* is not a DuckDB connection.
    duckdb.ConnectionException
        If the connection is closed (mirrors the ``evaluate_measure``
        wrap pattern so callers get an actionable, fhir4ds-typed
        message instead of the raw DuckDB string).
    """
    if con is None:
        raise TypeError(
            "Expected a DuckDB connection for 'con', got None"
        )
    import duckdb as _duckdb_mod
    if not isinstance(con, _duckdb_mod.DuckDBPyConnection):
        raise TypeError(
            f"Expected a DuckDB connection for 'con', got {type(con).__name__}"
        )
    try:
        con.execute("SELECT 1").fetchone()
    except _duckdb_mod.ConnectionException:
        raise _duckdb_mod.ConnectionException(
            "Cannot register fhir4ds UDFs: DuckDB connection is closed"
        ) from None
    except _duckdb_mod.Error:
        pass  # connection is alive, other DuckDB errors are expected
    cql_cpp = register_cql(con, valueset_cache=valueset_cache)
    from fhir4ds.fhirpath.duckdb.extension import _is_cpp_extension_loaded
    fhirpath_cpp = _is_cpp_extension_loaded(con)
    # Engine 2.x tuning (planner + division semantics) is applied inside
    # register_cql so every registration path gets it; a user may restore
    # the DuckDB defaults with SET after register() if needed.
    return {"fhirpath_cpp": fhirpath_cpp, "cql_cpp": cql_cpp}
