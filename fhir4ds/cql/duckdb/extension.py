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

import logging
import inspect
import os
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb

if TYPE_CHECKING:
    pass

_logger = logging.getLogger("duckdb_cql")

__all__ = ["register", "register_cql"]


_PYTHON_PREFERRED_CPP_CONFLICTS = {
    # These C++ functions are needed in WASM, but the Python UDFs remain the
    # native conformance authority until the C++ implementations close the full
    # CQL interval/time/boundary edge-case surface.
    "intervalStart",
    "intervalEnd",
    # FHIR4-41: peer-aware Start/End (the precision-qualified starts/ends
    # lowering). C++ mirrors live in extensions/cql/src/cql_extension.cpp for
    # the WASM/no-Python surface; the Python UDFs stay the desktop authority.
    "intervalStartWithPeer",
    "intervalEndWithPeer",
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
    "intervalEquals",
    "intervalEquivalent",
    "intervalContainsPrecise",
    "intervalOverlapsPrecise",
    "intervalIncludesPrecise",
    "intervalIncludedInPrecise",
    "intervalBeforePrecise",
    "intervalAfterPrecise",
    # Point temporal predicates. Both engines now treat an interval-shaped operand as
    # "not a point" (NULL): the Python implementations parse the operand as a temporal
    # literal and return NULL for a JSON document, which is the CQL 1.5 same-type
    # signature behaviour (a Period is not a point), and since WP-5 (2026-11-25) the C++
    # `CompareTemporal` passes the operand raw for these no-precision predicates
    # instead of substituting a Period's LOW bound (`ExtractTemporalOperand`, which the
    # precision-qualified helpers still use). Before that, a FHIR Period reaching
    # `before` (e.g. `AllergyIntolerance.onset` on a period-valued onset) compared as a
    # point and produced a definitive TRUE in every browser while desktop answered NULL
    # (CMS996 f6c7dbc1 allergy arm). The Python UDFs stay the desktop authority; a
    # bundle older than WP-5 still has the divergence
    # (regression: test_wasm_period_point_parity.py).
    "cqlBefore",
    "cqlAfter",
    "cqlSameOrBefore",
    "cqlSameOrAfter",
    "cqlDateTimeEqual",
    # FHIR4-34: list-element temporal comparisons combine Time
    # seconds+milliseconds (null ms read as ".0") per CQL §Time, the rule
    # AMUX-171 applied to interval bounds. The C++ mirrors
    # (CqlDateTimeEqualListElementFunc / CqlDateTimeEquivalentListElementFunc)
    # serve the WASM/no-Python surface; the Python UDFs stay the desktop
    # conformance authority so the §Time list-element rule reaches the
    # conformance gate without waiting for an extension rebuild.
    "cqlDateTimeEqualListElement",
    "cqlDateTimeEquivalentListElement",
    "intervalOverlapsBeforePrecise",
    "intervalOverlapsAfterPrecise",
    "intervalFromBounds",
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
    # S32 WASM parity: C++ mirrors exist for the browser runtime, but the
    # Python UDFs remain the desktop conformance authority.
    "ToLong",
    "ToRatio",
    "CanConvertQuantity",
    "ConvertsToBoolean",
    "ConvertsToDate",
    "ConvertsToDateTime",
    "ConvertsToDecimal",
    "ConvertsToInteger",
    "ConvertsToLong",
    "ConvertsToQuantity",
    "ConvertsToRatio",
    "ConvertsToString",
    "ConvertsToTime",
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
    # CQL 2.0 additions (CQL20-A): the C++ mirrors serve the WASM/no-Python
    # surface; the Python UDFs above stay the desktop conformance authority.
    "RoundQuantity",
    "RoundQuantityTo",
    "Comparable",
}


def _bundled_extension_filename() -> str | None:
    """D2 dual-support: pick the bundled binary for the RUNNING DuckDB.

    Extensions are ABI-locked to the DuckDB ``major.minor`` they were
    built against (a 1.5 binary will not load in 2.0 and vice versa), so
    the wheel ships one binary per supported line and this selector maps
    the running version to the right file. Any UNSUPPORTED line (1.4,
    1.6, 2.1, dev builds of unreleased lines) returns None → the caller
    falls back to Python UDFs rather than attempting an ABI-mismatched
    LOAD (FEATURE_DUCKDB2_DUAL_SUPPORT §3.2).

    The 1.5 line is ABI-locked at PATCH level as of 1.5.6 (the v1.5.5
    binary refuses to load in a 1.5.6 client), so the wheel bundles both:
    ``.duckdb_extension`` (v1.5.5 ABI) and ``.duckdb156_extension``
    (v1.5.6 ABI). Unsupported 1.5.x patches (1.5.0-1.5.4, 1.5.7+) keep
    the legacy v1.5.5 selection and fall back on load failure.
    """
    import re

    m = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", duckdb.__version__ or "")
    if not m:
        return None
    key = (int(m.group(1)), int(m.group(2)))
    patch = int(m.group(3)) if m.group(3) else None
    if key == (1, 5) and patch == 6:
        return "cql.duckdb156_extension"
    # The 2.0 line is patch-locked the same way: a v2.0.0 binary is
    # refused by a 2.0.1 client.
    if key == (2, 0) and patch == 1:
        return "cql.duckdb201_extension"
    return {
        (1, 5): "cql.duckdb_extension",
        (2, 0): "cql.duckdb2_extension",
    }.get(key)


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

    The wheel bundles the 2.0 binary as `<name>.duckdb2_extension`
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
        msg = (
            "fhir4ds C++ extension unavailable for DuckDB %s: this build "
            "bundles binaries for the 1.5.x and 2.0.x lines only, so the "
            "Python UDF fallback will be used. Install a fhir4ds build "
            "matching your DuckDB line (extras: fhir4ds-v2[duckdb1] for "
            "1.5.x, fhir4ds-v2[duckdb2] for 2.0.x on Python >= 3.11) or run "
            "a supported DuckDB version."
        ) % _duckdb_version
        # Strict mode covers BOTH failure shapes: an unsupported DuckDB line
        # and a missing/mismatched bundle file. Previously only the mismatch
        # path honoured it, so `FHIR4DS_REQUIRE_CPP=1` silently degraded to
        # the Python fallback on an unsupported line.
        if os.environ.get("FHIR4DS_REQUIRE_CPP") == "1":
            raise RuntimeError(msg)
        # WARNING, not INFO: an unsupported DuckDB line is a Python-UDF
        # downgrade and must be visible at the default logging level
        # (v0.0.29 QA-D10-002 — the twin defect fixed in the FHIRPath loader).
        _logger.warning("duckdb_cql_py: %s", msg)
        return False

    ext_path = Path(__file__).parent / "extensions" / filename
    if not ext_path.exists():
        msg = (
            "fhir4ds C++ extension bundle mismatch: SUPPORTED RANGE "
            "DuckDB 1.5.x / 2.0.x, DETECTED DuckDB %s — this install does "
            "not bundle the %s binary for the detected version. The Python "
            "UDF fallback will be used. To get the native engine, install "
            "a fhir4ds build matching your DuckDB version (extras: "
            "fhir4ds-v2[duckdb1] for the 1.5.x line, fhir4ds-v2[duckdb2] "
            "for the 2.0.x line on Python >= 3.11), or set "
            "FHIR4DS_REQUIRE_CPP=1 to make this mismatch fatal."
        ) % (_duckdb_version, filename)
        if os.environ.get("FHIR4DS_REQUIRE_CPP") == "1":
            raise RuntimeError(msg)
        _logger.warning("duckdb_cql_py: %s", msg)
        return False

    # duckdb 2.x Python client requires pytz for TIMESTAMPTZ rendering.
    if _duckdb_version.startswith("2."):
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
                # DuckDB 2.0: parameterized results stay open after
                # fetchone(), blocking create_function (ResourceInUse).
                # Fully DRAINING the result closes it (1.5-equivalent).
                return bool(row)
            except duckdb.Error:
                return False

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
            except (duckdb.CatalogException, duckdb.InvalidInputException):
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
                return self._real.create_function(name, *args, **kwargs)
            except (duckdb.CatalogException, duckdb.InvalidInputException):
                _logger.debug("Skipping Python UDF %s (C++ conflict)", name)
        def __getattr__(self, name):
            return getattr(self._real, name)

    reg_con = _SafeConnection(con) if cpp_loaded else con

    # Regex-backed string macros depend on these helper UDFs. Register them
    # before macro creation for Python fallback connections; native C++ builds
    # provide the same functions and the safe wrapper skips duplicate names.
    from .udf.string import registerRegexStringUdfs
    try:
        registerRegexStringUdfs(reg_con)
    except Exception as e:
        _logger.warning("Regex string UDF registration failed: %s", e)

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
    from .udf.valueset import registerValuesetUdfs
    from .udf.ratio import registerRatioUdfs
    from .udf.quantity import registerQuantityUdfs
    from .udf.list import registerListUdfs
    from .udf.variable import registerVariableUdfs
    from .udf.math import registerMathUdfs
    from .udf.string import registerStringUdfs
    from .udf.logical import registerLogicalUdfs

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


def register(con: "duckdb.DuckDBPyConnection", include_fhirpath: bool = True) -> dict:
    """
    Register all CQL functions with a DuckDB connection.

    Attempts to load a bundled compiled C++ extension for maximum performance.
    Falls back to the three-tier Python UDF implementation when the C++ binary
    is not present.

    After calling this, all CQL functions are available in SQL:
        SELECT Abs(value), AgeInYears(resource) FROM table

    Like ``fhir4ds.register``, this applies the DuckDB 2.x session tuning: on 2.x,
    division and modulo by zero RAISE, while CQL defines ``x / 0`` and ``x mod 0``
    as null (official fixture Modulo0By0). No-op on 1.5.x, idempotent.

    Args:
        con: A DuckDB connection object.
        include_fhirpath: If True (default), also register FHIRPath UDFs.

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
    _register(con, include_fhirpath)
    # Same tail as fhir4ds.core.register_cql, so this path behaves like fhir4ds.register.
    from fhir4ds.core import _apply_engine_2x_planner_tuning

    _apply_engine_2x_planner_tuning(con)


def _register(con: "duckdb.DuckDBPyConnection", include_fhirpath: bool = True) -> None:
    """Registration without the engine tuning (see :func:`register`)."""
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

        fhirpath_cpp = bool(register_fhirpath(con))

    # Try the bundled C++ extension first (bundled at wheel-build time when available)
    cpp_loaded = _try_load_bundled_cpp_extension(con)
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
