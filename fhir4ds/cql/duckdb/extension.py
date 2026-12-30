"""
DuckDB CQL Extension Registration

Three-tier execution model:
- Tier 1: Native SQL macros (zero Python overhead)
- Tier 2: SQL expressions (minimal overhead)
- Tier 3: Vectorized Arrow UDFs (batch processing)

A compiled C++ extension (`cql.duckdb_extension`) may be bundled inside
this wheel at build time.  When present, it is loaded automatically and
replaces the Python UDF tiers for maximum performance.
"""

from __future__ import annotations

import inspect
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from fhir4ds import native_slots
from fhir4ds.duckdb_version import running_version

try:
    import duckdb
except ImportError:  # pragma: no cover - Pyodide / duckdb-free translation env
    duckdb = None  # type: ignore[assignment]

if TYPE_CHECKING:
    pass

_logger = logging.getLogger("duckdb_cql")

__all__ = ["register", "register_cql"]


_PYTHON_PREFERRED_CPP_CONFLICTS = {
    # The hot interval accessors, constructor, and containment predicates use
    # the native implementations. The remaining shadows cover gaps in the
    # native interval, conversion, and boundary surfaces.
    "intervalWidth",
    "intervalProperlyContains",
    "intervalOverlaps",
    "intervalBefore",
    "intervalAfter",
    "intervalMeets",
    "intervalIncludedIn",
    "intervalProperlyIncludes",
    "intervalProperlyIncludedIn",
    "intervalOverlapsBefore",
    "intervalOverlapsAfter",
    "intervalMeetsBefore",
    "intervalMeetsAfter",
    "intervalStartsSame",
    "intervalEndsSame",
    "intervalEquals",
    "intervalEquivalent",
    "intervalContainsPrecise",
    "intervalOverlapsPrecise",
    "intervalIncludesPrecise",
    "intervalIncludedInPrecise",
    "intervalBeforePrecise",
    "intervalAfterPrecise",
    "intervalOverlapsBeforePrecise",
    "intervalOverlapsAfterPrecise",
    "intervalIntersect",
    "intervalUnion",
    "intervalExcept",
    "intervalOnOrAfter",
    "intervalOnOrBefore",
    "pointFrom",
    "collapse_intervals",
    "collapse_intervals_per",
    "quantityToInterval",
    "dateAddQuantity",
    "dateSubtractQuantity",
    # These conversions still differ for typed or structured inputs.
    "ToRatio",
    "CanConvertQuantity",
    "ConvertsToDate",
    # QA-D03-003 / REV-009 (v0.0.30): native ConvertsToDecimal / ConvertsToRatio /
    # Comparable diverge from the Python authority and violate desktop
    # ConvertsToX == (ToX IS NOT NULL) / CanConvertQuantity twin invariants
    # (1e30/NaN/leading-zero strings, JSON invalid units & >8 frac digits,
    # compound/reciprocal units like mg/dL vs g/L and 1/uL vs 1/L).
    "ConvertsToDecimal",
    "ConvertsToQuantity",
    "ConvertsToRatio",
    "Comparable",
    # cqlDateTimeAdd delegates to the dateAddQuantity core; the C++ core
    # nulls sub-input-precision quantity units where the Python authority
    # truncates-and-returns, so Python stays the desktop conformance
    # authority for this name too (C++ remains the WASM fallback).
    "cqlDateTimeAdd",
    # ratioCompare equivalence routes through quantity_compare on divided
    # compound units (mg/mL vs g/mL); the C++ quantity layer cannot convert
    # metric prefixes inside compound units (CQL-03 HISTORIAN QA-004
    # deferred family), so Python stays the desktop authority.
    "ratioCompare",
    # FHIR4-79: the same C++ limitation makes quantityConvert answer NULL for
    # every compound/reciprocal unit code ('1/uL', '1 / microliter',
    # 'mg/dL' -> 'g/L'), while the pint-backed Python implementation converts
    # them correctly — a null VALUE in a measure, which is worse than an
    # error. The C++ implementation remains the WASM/no-Python surface until
    # a native compound-unit converter lands (CQL-03 HISTORIAN QA-004).
    "quantityConvert",
    "quantity_convert",
    "HighBoundary",
    "LowBoundary",
    "predecessorOf",
    "successorOf",
    "ToQuantity",
    # The native quantity rounding still loses digits at large Decimal magnitudes.
    "RoundQuantity",
    "RoundQuantityTo",
}


def _bundled_extension_filename() -> str | None:
    """The bundled binary for the RUNNING DuckDB, or None when none matches.

    DuckDB rejects an extension built for any other release, so the wheel
    carries one binary per supported DuckDB version and this returns its
    filename only on an exact match (``fhir4ds.native_slots.SUPPORTED_SLOTS``).
    """
    suffix = native_slots.suffix_for(duckdb.__version__ or "")
    return None if suffix is None else "cql" + suffix


def _file_digest(path: "Path") -> str:
    """Content digest of *path*, memoised on (path, size, mtime).

    Used to verify a staged extension copy still matches its bundle without
    re-hashing megabytes on every ``register()`` call — only the first call
    per (bundle, staged) pair per process pays the hash cost.
    """
    import hashlib

    stat = path.stat()
    cache_key = (str(path), stat.st_size, stat.st_mtime_ns)
    digest = _STAGED_DIGEST_CACHE.get(cache_key)
    if digest is None:
        h = hashlib.sha1()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
        _STAGED_DIGEST_CACHE[cache_key] = digest
    return digest


# Memoised content digests for the staging validity check (see _file_digest).
_STAGED_DIGEST_CACHE: dict = {}


def _staged_load_path(ext_path: "Path") -> "Path":
    """DuckDB 2.x enforces the `.duckdb_extension` suffix at LOAD.

    Version-suffixed bundles (e.g. `<name>.duckdb201_extension`)
    (distinct suffix so a 1.5-only environment can never LOAD the 2.0
    binary by accident, per D2). DuckDB rejects loading files with any
    other suffix, so stage the bundle into a content-addressed cache
    under the loadable name before LOAD. The cache key is the bundle's
    size+mtime, so a wheel upgrade re-stages automatically.

    The staged copy is validated by CONTENT (digest), not just size, and
    published atomically (write-temp + ``os.replace``) — mirrors the
    fhirpath loader (D10-EXPLORER, v0.0.26).
    """
    import hashlib
    import re
    import tempfile
    from pathlib import Path

    stat = ext_path.stat()
    key = hashlib.sha1(f"{ext_path.name}:{stat.st_size}:{int(stat.st_mtime)}".encode()).hexdigest()[:16]
    # Per-bundle cache DIRECTORY (content-keyed) with the plain loadable
    # filename inside: DuckDB derives the extension entrypoint from the
    # file name, so it must stay `<name>.duckdb_extension`, while the
    # per-bundle directory ensures distinct bundles (unit-test fakes,
    # wheel upgrades) never share a mutable slot — the single-slot design
    # let a later stage overwrite the binary mid-use and segfault the loader.
    cache_dir = Path(tempfile.gettempdir()) / "fhir4ds-ext-cache" / key
    cache_dir.mkdir(parents=True, exist_ok=True)
    staged = cache_dir / re.sub(r"\.duckdb[0-9]*_extension$", ".duckdb_extension", ext_path.name)
    if (
        not staged.exists()
        or staged.stat().st_size != stat.st_size
        or _file_digest(staged) != _file_digest(ext_path)
    ):
        tmp = cache_dir / f".{staged.name}.{os.getpid()}.{stat.st_mtime_ns}.tmp"
        tmp.write_bytes(ext_path.read_bytes())
        os.replace(tmp, staged)
    return staged


def _try_load_bundled_cpp_extension(con: "duckdb.DuckDBPyConnection") -> bool:
    """
    Try to load the compiled C++ CQL extension bundled inside this wheel.

    Returns True if loaded successfully, False otherwise.
    """
    # D2 dual-support: select the binary for the RUNNING DuckDB line
    # (extensions are ABI-locked to major.minor). Unsupported lines and
    # missing bundles fall back to Python UDFs; strict mode (env
    # FHIR4DS_REQUIRE_CPP=1) turns the missing-bundle case into a loud
    # error for wheel installs that need the native engine.
    _duckdb_version = duckdb.__version__
    filename = _bundled_extension_filename()
    if filename is None:
        return native_slots.resolve_no_matching_slot(_logger, _duckdb_version, "duckdb_cql_py")

    ext_path = Path(__file__).parent / "extensions" / filename
    if not ext_path.exists():
        msg = (
            "fhir4ds C++ extension bundle mismatch: SUPPORTED DUCKDB "
            f"{native_slots.required_versions_text()}, DETECTED DuckDB %s — this install does "
            "not bundle the %s binary for the detected version. The Python "
            "UDF fallback will be used. To get the native engine, install "
            "a fhir4ds build matching your DuckDB version, or set "
            "FHIR4DS_REQUIRE_CPP=1 to make this mismatch fatal."
        ) % (_duckdb_version, filename)
        if os.environ.get("FHIR4DS_REQUIRE_CPP") == "1":
            raise RuntimeError(msg)
        _logger.warning("duckdb_cql_py: %s", msg)
        return False

    # duckdb 2.x Python client requires pytz for TIMESTAMPTZ rendering.
    _running = running_version()
    if _running is not None and _running.major == 2:
        try:
            import pytz  # noqa: F401
        except ImportError:
            _logger.warning(
                "duckdb_cql_py: DuckDB %s detected but pytz is not installed — "
                "TIMESTAMPTZ rendering will fail on direct timestamp "
                "columns. Fix: pip install fhir4ds-v2[duckdb2] (or pytz).",
                _duckdb_version,
            )
    # Version-suffixed bundles (`.duckdb2_extension`, `.duckdb156_extension`)
    # are staged into the loadable `.duckdb_extension` name before LOAD.
    import re
    if re.search(r"\.duckdb[0-9]+_extension$", ext_path.name):
        try:
            ext_path = _staged_load_path(ext_path)
        except OSError as exc:
            # D10-EXPLORER (v0.0.26): strict mode must be honoured here too —
            # mirrors the fhirpath loader.
            if os.environ.get("FHIR4DS_REQUIRE_CPP") == "1":
                raise RuntimeError(
                    "fhir4ds CQL C++ extension: failed to stage the "
                    "version-suffixed bundle for load (%s). Fix the staging "
                    "cache directory permissions (see the fhir4ds-ext-cache "
                    "directory under your temp dir)." % exc
                ) from exc
            _logger.warning("duckdb_cql_py: failed to stage extension bundle for load: %s", exc)
            return False

    try:
        escaped_path = str(ext_path).replace("'", "''")
        con.execute(f"LOAD '{escaped_path}'")
        _logger.debug("duckdb_cql_py: loaded bundled C++ extension from %s", ext_path)
        return True
    except duckdb.Error as exc:
        msg = str(exc).lower()
        if "already loaded" in msg:
            _logger.debug("duckdb_cql_py: C++ extension already loaded")
            return True
        # D10-EXPLORER (v0.0.26): strict mode must be honoured on LOAD
        # failure — a present-but-corrupt bundle previously degraded to the
        # Python UDFs silently even with FHIR4DS_REQUIRE_CPP=1.
        if os.environ.get("FHIR4DS_REQUIRE_CPP") == "1":
            raise RuntimeError(
                "fhir4ds CQL C++ extension: failed to load bundled C++ "
                "extension: %s. The bundle may be corrupt — reinstall "
                "fhir4ds-v2, or unset FHIR4DS_REQUIRE_CPP to allow the "
                "Python UDF fallback." % msg
            ) from exc
        if "unsigned" in msg or "signature" in msg:
            # The setting cannot be flipped after the database is running
            # (DuckDB rejects `SET allow_unsigned_extensions` mid-session with
            # "Cannot change allow_unsigned_extensions setting while database
            # is running"), so there is no in-session retry: the connection
            # must be created with the config up front. Mirrors the FHIRPath
            # loader (SOF-VD-11 QA-001) — the downgrade is a WARNING at the
            # default logging level, never a silent Python fallback
            # (v0.0.29 QA-D10-002).
            _logger.warning(
                "duckdb_cql_py: bundled C++ extension is an unsigned dev "
                "build and cannot be loaded on this connection. Reconnect with "
                "duckdb.connect(config={'allow_unsigned_extensions': True}) "
                "(or fhir4ds.create_connection(), which sets it by default) to enable "
                "the native engine. Falling back to Python UDFs."
            )
        else:
            _logger.warning("duckdb_cql_py: failed to load bundled C++ extension: %s", exc)
        return False
    except OSError as exc:
        _logger.debug("duckdb_cql_py: OS error loading C++ extension: %s", exc)
        return False


def _register_python_supplements(
    con: "duckdb.DuckDBPyConnection",
    *,
    cpp_loaded: bool = False,
    include_fhirpath: bool = True,
) -> None:
    """Register Python UDFs and SQL macros, skipping or shadowing C++ conflicts."""
    if include_fhirpath:
        from fhir4ds.fhirpath.duckdb.extension import register_fhirpath
        register_fhirpath(con)

    # When C++ is loaded, wrap the connection so create_function can skip
    # C++-owned names or shadow known conformance-sensitive conflicts.
    class _SafeConnection:
        """Proxy that wraps create_function to handle C++ conflicts."""
        def __init__(self, real_con):
            object.__setattr__(self, '_real', real_con)
            object.__setattr__(self, '_known_names', None)

        def _catalog_names(self) -> set:
            """Lower-cased names of every function on the connection, read ONCE.

            Registration asks whether each of ~950 names exists. One query over
            ``duckdb_functions()`` costs about 10 ms, so asking per name cost about
            10 s per registration. The set is taken at first use and kept current by
            ``create_function`` and ``remove_function`` below, which are the only ways
            the catalog changes during a registration.
            """
            names = object.__getattribute__(self, "_known_names")
            if names is None:
                rows = self._real.execute(
                    "SELECT lower(function_name) FROM duckdb_functions()"
                ).fetchall()
                names = {row[0] for row in rows}
                object.__setattr__(self, "_known_names", names)
            return names

        def _function_exists(self, name: str) -> bool:
            return name.lower() in self._catalog_names()

        def _parameter_count(self, fn, args, kwargs) -> int | None:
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
                duckdb.CatalogException,
                duckdb.InvalidInputException,
                duckdb.NotImplementedException,
            ):
                _logger.debug("Skipping private Python UDF %s (already registered)", private_name)
            arity = self._parameter_count(args[0], args, kwargs)
            if arity is None:
                _logger.debug("Cannot shadow %s with Python macro: unknown arity", name)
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
                _logger.debug("Shadowing C++ UDF %s with Python fallback macro", name)
            except duckdb.Error as exc:
                _logger.warning("Failed to shadow C++ UDF %s with Python fallback: %s", name, exc)
            return None

        def create_function(self, name, *args, **kwargs):
            if self._function_exists(name):
                if name in _PYTHON_PREFERRED_CPP_CONFLICTS:
                    return self._register_python_shadow(name, *args, **kwargs)
                _logger.debug("Skipping Python UDF %s (C++ function already registered)", name)
                return None
            try:
                result = self._real.create_function(name, *args, **kwargs)
            except (
                duckdb.CatalogException,
                duckdb.InvalidInputException,
                duckdb.NotImplementedException,
            ):
                _logger.debug("Skipping Python UDF %s (C++ conflict)", name)
                return None
            self._catalog_names().add(name.lower())
            return result

        def remove_function(self, name, *args, **kwargs):
            result = self._real.remove_function(name, *args, **kwargs)
            names = object.__getattribute__(self, "_known_names")
            if names is not None:
                names.discard(name.lower())
            return result
        def __getattr__(self, name):
            return getattr(self._real, name)

    # Always through the safe wrapper: it skips a name that is already
    # registered (the dateTimeNow family is created before the macros below).
    reg_con = _SafeConnection(con)

    # Regex-backed string macros depend on these helper UDFs. Register them
    # before macro creation for Python fallback connections; native C++ builds
    # provide the same functions and the safe wrapper skips duplicate names.
    from .udf.string import registerRegexStringUdfs
    try:
        registerRegexStringUdfs(reg_con)
    except Exception as e:
        _logger.warning("Regex string UDF registration failed: %s", e)

    # The Now/Today/TimeOfDay/ToString SQL macros call the dateTimeNow family,
    # which reads the evaluation request from the engine (FHIR4-167 stage 2b).
    # DuckDB resolves a macro body's functions at CREATE MACRO, so on a
    # Python-only connection that family is registered before the macros (the
    # C++ extension registers it itself).
    if not cpp_loaded:
        from .udf.datetime import dateTimeNow, dateTimeTimeOfDay, dateTimeToday

        for name, function in (
            ("dateTimeNow", dateTimeNow),
            ("dateTimeToday", dateTimeToday),
            ("dateTimeTimeOfDay", dateTimeTimeOfDay),
        ):
            reg_con.create_function(name, function, null_handling="special")

    # SQL macros always register — they supplement both C++ and Python UDFs.
    from .macros import register_all_macros
    try:
        register_all_macros(con)
    except (
        duckdb.CatalogException,
        duckdb.InvalidInputException,
        duckdb.NotImplementedException,
        duckdb.BinderException,
    ):
        pass  # some macros may conflict with C++ functions; that's OK

    from .udf.age import registerAgeUdfs
    from .udf.aggregate import registerAggregateUdfs
    from .udf.clinical import registerClinicalUdfs
    from .udf.conversion import registerConversionCheckUdfs
    from .udf.datetime import registerDatetimeUdfs
    from .udf.interval import registerIntervalUdfs
    from .udf.list import registerListUdfs
    from .udf.logical import registerLogicalUdfs
    from .udf.math import registerMathUdfs
    from .udf.quantity import registerQuantityUdfs
    from .udf.ratio import registerRatioUdfs
    from .udf.string import registerStringUdfs
    from .udf.valueset import registerValuesetUdfs
    from .udf.variable import registerVariableUdfs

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
        except Exception as e:
            _logger.warning("UDF group '%s' registration failed: %s", label, e)

    if not cpp_loaded:
        # Register a placeholder in_valueset UDF for the no-valueset-data case.
        # CQL-02 HISTORIAN QA-003: the native C++ in_valueset returns SQL NULL
        # when the valueset_codes table has no data for the URL (membership
        # unknown). The Python fallback previously RAISED InvalidInputException
        # through DuckDB, breaking parity and row-level resilience. Return NULL
        # with a warn-once log so standalone usage still surfaces guidance
        # without aborting the query.
        _warned: list[bool] = []

        def _in_valueset_placeholder(resource: str | None, path: str, valueset_url: str) -> bool | None:
            if not _warned:
                _warned.append(True)
                _logger.warning(
                    "in_valueset('%s', '%s') has no value set data loaded on this "
                    "connection; returning NULL (membership unknown). When using "
                    "the DQM evaluator (MeasureEvaluator), value sets are loaded "
                    "automatically. For standalone CQL queries, call "
                    "fhir4ds.cql.duckdb.valueset.register_valueset_udfs(conn, cache) "
                    "with a populated ValueSetCache before executing queries that "
                    "use value set membership tests.",
                    path,
                    valueset_url,
                )
            return None
        con.create_function("in_valueset", _in_valueset_placeholder, null_handling="special")

        # CQL 2.0 EquivalentIn/EquivalentContains (ValueSet) placeholder —
        # same no-data contract as in_valueset (NULL = membership unknown).
        def _equivalent_in_valueset_placeholder(resource: str | None, path: str, valueset_url: str) -> bool | None:
            return None
        con.create_function(
            "cql_equivalent_in_valueset",
            _equivalent_in_valueset_placeholder,
            null_handling="special",
        )


def register(
    con: "duckdb.DuckDBPyConnection",
    include_fhirpath: bool = True,
    *,
    use_cpp: bool = True,
) -> dict:
    """
    Register all CQL functions with a DuckDB connection.

    Attempts to load a bundled compiled C++ extension for maximum performance.
    Falls back to the three-tier Python UDF implementation when the C++ binary
    is not present, or when ``use_cpp`` is False.

    After calling this, all CQL functions are available in SQL:
        SELECT Abs(value), AgeInYears(resource) FROM table

    Like ``fhir4ds.register``, this applies the DuckDB 2.x session tuning: on 2.x,
    division and modulo by zero RAISE, while CQL defines ``x / 0`` and ``x mod 0``
    as null (official fixture Modulo0By0). No-op on 1.5.x, idempotent.

    Args:
        con: A DuckDB connection object.
        include_fhirpath: If True (default), also register FHIRPath UDFs.
        use_cpp: When True (default) load the bundled C++ extensions; when
            False register the Python UDFs (CQL and FHIRPath) and do not
            attempt any ``LOAD``. An extension already active on the
            connection is not unloaded.

    Returns:
        The same engine-status mapping :func:`fhir4ds.register` answers, so a
        caller can tell the native path from the Python fallback:
        ``{'fhirpath_cpp': bool | None, 'cql_cpp': bool}``. ``fhirpath_cpp`` is
        ``None`` when ``include_fhirpath=False`` (that half was not requested,
        so it says nothing about which engine FHIRPath uses). The downgrade is
        also logged at WARNING (v0.0.29 QA-D10-002), naming the remedy.

    Raises:
        TypeError: If *con* is not a DuckDB connection.
        duckdb.ConnectionException: If the connection is closed (wrapped with
            an actionable message, mirroring ``fhir4ds.register``).
    """
    result = _register(con, include_fhirpath, use_cpp)
    # Same tail as fhir4ds.core.register_cql, so this path behaves like fhir4ds.register.
    from fhir4ds.core import _apply_engine_2x_planner_tuning

    _apply_engine_2x_planner_tuning(con)
    return result


def _register(
    con: "duckdb.DuckDBPyConnection",
    include_fhirpath: bool = True,
    use_cpp: bool = True,
) -> dict:
    """Registration without the engine tuning (see :func:`register`)."""
    if duckdb is None:
        raise ImportError(
            "duckdb is not available in this environment. "
            "Install fhir4ds-v2 in a standard Python environment to use "
            "connection-dependent features."
        )
    if con is None:
        raise TypeError("Expected a DuckDB connection for 'con', got None")
    if not isinstance(con, duckdb.DuckDBPyConnection):
        raise TypeError(
            f"Expected a DuckDB connection for 'con', got {type(con).__name__}"
        )
    try:
        con.execute("SELECT 1").fetchone()
    except duckdb.ConnectionException:
        raise duckdb.ConnectionException(
            "Cannot register fhir4ds UDFs: DuckDB connection is closed"
        ) from None
    except duckdb.Error:
        pass  # connection is alive, other DuckDB errors are expected

    # FHIRPath first (mirrors fhir4ds.register / core.register_cql), so the
    # answer carries both engine verdicts.
    fhirpath_cpp: bool | None = None
    if include_fhirpath:
        from fhir4ds.fhirpath.duckdb.extension import register_fhirpath

        fhirpath_cpp = bool(register_fhirpath(con, use_cpp=use_cpp))

    # Try the bundled C++ extension first (bundled at wheel-build time when
    # available), unless the caller asked for the Python UDFs.
    cpp_loaded = use_cpp and _try_load_bundled_cpp_extension(con)
    if cpp_loaded:
        # C++ extension loaded — still register Python-only UDFs that the C++
        # extension doesn't provide (interval algebra, extended datetime, etc.)
        # and SQL macros that supplement both backends.
        _register_python_supplements(con, cpp_loaded=True, include_fhirpath=False)
        return {"fhirpath_cpp": fhirpath_cpp, "cql_cpp": True}

    # Idempotency guard: if CQL UDFs already exist, skip registration
    try:
        con.execute("SELECT AgeInYears(NULL)").fetchone()
        # If we get here, CQL UDFs are already registered; nothing more to do
        # (FHIRPath was handled above).
        return {"fhirpath_cpp": fhirpath_cpp, "cql_cpp": False}
    except duckdb.Error:
        pass  # not yet registered, proceed

    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=False)
    return {"fhirpath_cpp": fhirpath_cpp, "cql_cpp": False}


def register_cql(
    con: "duckdb.DuckDBPyConnection", include_fhirpath: bool = True
) -> dict:
    """Alias for register() for backward compatibility."""
    return register(con, include_fhirpath=include_fhirpath)
