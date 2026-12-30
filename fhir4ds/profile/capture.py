"""The capture session (plan 5.2): the ONLY module of the profiler that imports
DuckDB and the translator.

``capture_profile`` evaluates one CQL library on one connection the way the
conformance harness does (``CQLToSQLTranslator`` +
``prepare_population_metadata`` + ``translate_library_to_population_sql``),
times each stage around exactly one call, runs the statement unchanged except
for two prefixes, and returns a :class:`~fhir4ds.profile.schema.Profile`.

The capture is passive (INV-2): the statement is executed as the translator
wrote it; ``PREPARE <a name the capture allocates> AS `` goes in front of the plan stage and
``EXPLAIN ANALYZE `` in front of the profile run. Two settings are changed and
restored in ``finally`` blocks, and each change is recorded in the artifact:
``enable_profiling='json'`` around the ``EXPLAIN ANALYZE``, and
``temp_directory`` when the database is in memory and the setting is empty.

Two engine profiles are two processes: a ``LOAD`` ed extension is permanent,
so ``engine="fallback"`` (the documented version spoof, applied around
``fhir4ds.register``) only takes effect on a connection that has not
registered yet. The artifact reports what ``register`` returned, never what
was asked for.

A statement that fails does not raise: the failure is recorded
(``Profile.error``), every stage from the failing one on is ``unavailable``
with the reason, and no missing figure becomes 0 (INV-3). Bad ARGUMENTS do
raise (``CaptureInputError``) before anything is executed.

``repeats=0`` is a documented capture mode that stops after the plan stage:
its execution stages, its operator section, the engine's rows-scanned and
query-memory figures all carry ``unavailable`` with that reason.

A failure AFTER the first timed sample keeps the completed samples and the first
result for diagnosis, labelled as such (PR124-R03): ``stages.execute_ms.completion``
is ``incomplete`` with ``samples_requested`` / ``samples_completed``, the median, min
and max over the partial set carry ``incomplete: N of M samples`` in their reason, and
``results.stable_across_samples`` says whether every execution that returned rows
(warm-up and timed samples) answered the same.

``plan=False`` (with ``repeats=0``) is the translate-only mode: the statement
is neither planned nor executed. It exists for a statement whose PLAN stage
is itself the problem: the PERF-01 "before" translation of CMS0334 (2 MB, the
function ``lastEstimatedGestationalAge`` not promoted) was still inside
``PREPARE`` after 8.5 minutes on this host on 2026-12-21, where the current
statement plans in about 0.1 to 1.4 s. The CTE sizes that name the bottleneck
come from the statement text, so the translate-only artifact carries them;
``plan_ms`` says why it is unavailable.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import platform
import shutil
import statistics
import tempfile
import time
import typing as _t
from dataclasses import dataclass
from datetime import date, datetime, timezone
from datetime import time as _time
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import duckdb

from fhir4ds.sources.base import quote_identifier, quote_sql_literal
from fhir4ds.workload.identity import LibraryLoader, WorkloadIdentity, population_definitions
from fhir4ds.workload.replay import parse_libraries

from . import _sqlscan
from . import backends as _backends
from . import ctemap as _ctemap
from . import operators as _operators
from .schema import (
    COMPLETE,
    INCOMPLETE,
    INPUT_IDENTITY_METHOD,
    INPUT_IDENTITY_VERSION,
    LIMITATIONS,
    MEASURED,
    MODE_EXECUTE,
    MODE_PLAN_ONLY,
    MODE_TRANSLATE_ONLY,
    NOT_A_SUITE_FIXTURE,
    NOT_RUN,
    PROFILE_SCHEMA_VERSION,
    PROFILE_VERSION,
    STAGE_OVERLAP_NOTE,
    TIMING_NOTE,
    BundleInfo,
    EngineFacts,
    ExecuteStage,
    FailureInfo,
    FunctionBackend,
    FunctionCatalogs,
    Identity,
    InputIdentity,
    Inputs,
    LibraryIdentity,
    Memory,
    MemorySnapshot,
    MemoryTag,
    Metric,
    NativeFlags,
    OperatorSection,
    PatientScopedSize,
    Profile,
    QueryMemory,
    RelationIdentity,
    Results,
    RunInfo,
    SettingChange,
    Settings,
    SqlIdentity,
    Stages,
    TableSize,
    TerminologyIdentity,
    Tool,
    measured,
    unavailable,
)

__all__ = [
    "PLAN_PREFIX",
    "PROFILE_PREFIX",
    "PLAN_NAME",
    "ENGINE_AS_IS",
    "ENGINE_FALLBACK",
    "ENGINE_MODES",
    "MODE_NATIVE",
    "MODE_FALLBACK",
    "PROFILING_SETTING",
    "TEMP_DIRECTORY_SETTING",
    "RECORDED_SETTINGS",
    "NOISE_BAND_MS",
    "NOISE_BAND_STATUS",
    "NOISE_BAND_SOURCE",
    "CaptureInputError",
    "verify_identity_arguments",
    "IDENTITY_VERIFICATION",
    "capture_profile",
    "InputSources",
    "RELATION_FINGERPRINT_EXPRESSION",
    "RELATION_FINGERPRINT_RECIPE",
    "RELATION_FINGERPRINT_VERSION",
    "fingerprint_relation",
    "fingerprint_terminology",
    "python_preferred_functions",
    "DefinitionMetaView",
    "TranslatorView",
    "definition_infos",
]

import fhir4ds  # noqa: E402  (the one engine import of the package)
from fhir4ds import duckdb_version, native_slots  # noqa: E402
from fhir4ds.cql import CQLToSQLTranslator, parse_cql  # noqa: E402
from fhir4ds.dqm.tests.conformance.content_digest import measure_content  # noqa: E402

#: Prefixes of the two prefixed executions (INV-2): the statement itself is sent as the
#: translator wrote it, behind one of these. ``PLAN_PREFIX`` is the plan prefix on a connection
#: where ``PLAN_NAME`` is free; the capture allocates its own name when the caller already has
#: a statement of that name (``_allocate_plan_name``), and ``RunInfo.execution_prefixes``
#: records the prefix that actually ran. The capture's OWN statements are reading settings
#: (``duckdb_settings()``, before and after), the two settings of plan 5.2 step 4, and - after
#: the timings - the table counts of plan 5.2 step 1 (``_inputs``); none touches the statement.
PLAN_PREFIX = "PREPARE _fhir4ds_profile AS "
PROFILE_PREFIX = "EXPLAIN ANALYZE "
PLAN_NAME = "_fhir4ds_profile"
EXECUTION_PREFIXES = {"plan": PLAN_PREFIX, "profile": PROFILE_PREFIX}
#: How many candidate names (``PLAN_NAME``, ``PLAN_NAME_2``, ...) one capture tries before it
#: refuses to plan rather than touch a statement the caller has.
PLAN_NAME_ATTEMPTS = 1000

ENGINE_AS_IS = "as-is"
ENGINE_FALLBACK = "fallback"
ENGINE_MODES = (ENGINE_AS_IS, ENGINE_FALLBACK)
MODE_NATIVE = "native"
MODE_FALLBACK = "fallback"

PROFILING_SETTING = "enable_profiling"
TEMP_DIRECTORY_SETTING = "temp_directory"
RECORDED_SETTINGS = (
    "threads",
    "memory_limit",
    TEMP_DIRECTORY_SETTING,
    "scalar_subquery_error_on_multiple_rows",
    # PR124-R2-008: changes how CURRENT_TIMESTAMP renders; on duckdb_settings() in 1.5.6 and 2.0.1.
    "TimeZone",
)

#: Source text of ``execute_ms.first_run_ms``: the warm-up run before the timed samples.
#: It is timed (that time is the figure); it is simply not one of the samples.
_WARM_UP_SOURCE = "time.perf_counter around the warm-up execution (timed; not among the samples)"
#: Sources of ``execute_prepared_ms`` (PR124-R08).
PREPARED_SAMPLE_SOURCE = (
    "time.perf_counter around one EXECUTE of the capture's prepared statement, fetchall included"
)
PREPARED_WARM_UP_SOURCE = (
    "time.perf_counter around the warm-up EXECUTE of the capture's prepared statement "
    "(timed; not among the samples)"
)

#: Stage noise band (plan 5.4), from the M0 repeated captures. Rule: the larger of 20 ms and
#: the largest spread (max - min over five captures) of any stage median on the light measures
#: CMS50 and CMS125. Measured on a shared 32-core host with a 1-minute load of about 1.1 per
#: core; a quieter host should give a smaller band. See ``NOISE_BAND_SOURCE``.
NOISE_BAND_MS = 703.9
NOISE_BAND_STATUS = MEASURED
NOISE_BAND_SOURCE = (
    "M0 of FEATURE_WORKLOAD_PROFILER v2 (2026-12-21, DuckDB 1.5.6, QI-Core 2025 fixture database, "
    "shared host under a load of about 1.1 per core): the larger of 20 ms and the largest spread "
    "of a stage median over five captures of CMS50 and CMS125 (CMS125 translate_ms, 1590 to "
    "2294 ms); evidence/m0_measurements.md in the loop directory"
)

BUNDLE_EXTENSIONS = ("cql", "fhirpath")
_STAGE_SOURCE = "time.perf_counter around one call"
_SETTINGS_SOURCE = "duckdb_settings() on the profiled connection"
_PROFILE_SOURCE = "EXPLAIN ANALYZE JSON"
_ELIGIBLE_REASON = (
    "not counted in this version: rows that pass a retrieve's filters would restate the "
    "translator's predicates; the rows a consumer read from a retrieve's CTE (its "
    "CTE_SCAN cardinality) is the closest engine figure"
)
_NATIVE_NAMES_CACHE: dict[str, set[str]] = {}

#: Source of ``results.stable_across_samples`` (PR124-R03).
_STABILITY_SOURCE = (
    "content_digest.measure_content of the rows of every execution that returned rows (the "
    "warm-up run and each completed timed sample); rows are stored once, from the first timed sample"
)
_STABILITY_NEEDS_TWO = "stability needs two executions that returned rows"


class CaptureInputError(ValueError):
    """The capture was called with arguments it cannot profile."""


def _parameters_as_sent(parameters: _t.Mapping[str, object] | None) -> dict[str, object] | None:
    """The ``parameters`` the capture hands the translator: a copy, or ``None`` when there
    are none (an empty mapping and ``None`` are the same capture)."""
    return dict(parameters) if parameters else None


def _canonical_parameters(parameters: _t.Mapping[str, object] | None) -> str | None:
    return None if not parameters else json.dumps(dict(parameters), sort_keys=True, default=str)


def verify_identity_arguments(
    identity: WorkloadIdentity, populations: _t.Mapping[str, str], parameters: _t.Mapping[str, object] | None
) -> None:
    """PR124-R02: the identity must say what the capture is about to evaluate, checked
    BEFORE the engine registers and the library translates.

    ``populations``: every label the capture evaluates is in the identity with exactly ONE
    definition name, the one evaluated (the workload replay rule: one Boolean definition per
    label), and the identity names no label the capture does not evaluate. The identity's
    mapping is read through the workload identity's own normalisation
    (``population_definitions``: a name or a list of names per label).
    ``parameters``: the identity's set and the argument's set are equal as JSON (an empty
    set and ``None`` are equal; key order and JSON spelling are not part of a parameter).
    ``snapshot``, ``terminology`` and ``contract_hash`` cannot be checked here: they describe
    the connection and the workload contract, which the capture does not rebuild, so they stay
    what the caller attests (``RunInfo.identity_verification`` says so in the artifact).
    A difference is a :class:`CaptureInputError` naming the label or parameter, the
    identity's value and the argument's value."""
    claimed = identity.populations
    if claimed is None:
        raise CaptureInputError(
            "the identity names no population (identity.populations is None) while the capture "
            f"evaluates {dict(sorted(populations.items()))!r}: the identity must describe what is evaluated"
        )
    normalized = population_definitions(claimed)
    for label, name in sorted(populations.items()):
        names = normalized.get(label)
        if names is None:
            raise CaptureInputError(
                f"the capture evaluates population {label!r} ({name!r}), which the identity does not name "
                f"(identity.populations is {dict(sorted(normalized.items()))!r})"
            )
        if len(names) != 1:
            raise CaptureInputError(
                f"population {label!r} has {len(names)} definitions in the identity ({', '.join(map(repr, names))}); "
                f"a profile evaluates one definition per label, as workload replay does (the argument is {name!r})"
            )
        if names[0] != name:
            raise CaptureInputError(
                f"population {label!r}: the identity says definition {names[0]!r}, the capture argument "
                f"populations says {name!r}; the artifact would claim a workload it did not profile"
            )
    for label in sorted(set(normalized) - set(populations)):
        raise CaptureInputError(
            f"the identity names population {label!r} ({', '.join(map(repr, normalized[label]))}), which the "
            "capture does not evaluate"
        )
    mine, theirs = _canonical_parameters(identity.parameters), _canonical_parameters(parameters)
    if mine != theirs:
        mine_map, theirs_map = identity.parameters or {}, dict(parameters or {})
        name = next(
            (key for key in sorted(set(mine_map) | set(theirs_map))
             if key not in mine_map or key not in theirs_map or mine_map[key] != theirs_map[key]),
            "parameters",
        )
        raise CaptureInputError(
            f"parameter {name!r}: the identity says "
            f"{json.dumps(mine_map.get(name), sort_keys=True, default=str)}, the capture was asked to evaluate "
            f"with {json.dumps(theirs_map.get(name), sort_keys=True, default=str)}; the artifact would claim a "
            "workload it did not profile"
        )


#: What the capture checked against its arguments, and what stays the caller's word.
IDENTITY_VERIFICATION = (
    "populations and parameters of identity.workload were checked against the execution arguments "
    "at capture entry (one definition per label, equal parameter sets); snapshot, terminology and "
    "contract_hash are attested by the caller and were not verified by the capture"
)


#: Source of ``patient_scope`` and of the main library's digest: taken from the capture's
#: arguments before anything runs.
_ENTRY_SOURCE = "the capture's arguments at entry"
_ABSENT_SOURCES = "no input sources were given to the capture (capture_profile(input_sources=None))"
_NOT_A_FIXTURE = NOT_A_SUITE_FIXTURE
_NO_PATIENTS = "no patient_ids were given"


@dataclass(frozen=True)
class InputSources:
    """What only the caller (the CLI) knows about the inputs (PR124-R01); the capture never
    re-derives any of it. ``source_relation`` is the physical relation the statement reads,
    as a dotted name (``catalog.schema.table``; a part is quoted one by one). ``terminology_table``
    is the relation the value-set loader filled; ``loaded_value_set_urls`` the URLs the loader
    reported loaded, empty expansions included (``None``: the URLs are the table's).
    ``fixture_files`` are the fixture files the capture read (a suite measure)."""

    source_relation: str | None
    terminology_table: str | None
    loaded_value_set_urls: _t.Sequence[str] | None
    fixture_files: _t.Sequence[Path] | None


#: PR124-R2-001: the row aggregates of ``source_relation.content_sha256``, computed in one
#: scan. ``bit_xor`` alone is multiset-blind (two equal rows annihilate), so two DIFFERENT
#: tables of one row count had one digest. ``sum`` keeps the multiplicity of every row and is
#: order-insensitive; ``count(DISTINCT)`` is a third independent shape of the same multiset.
#: Overflow: ``hash(t)`` is UBIGINT (below 2^64) and the sum is HUGEINT (below 2^127), so it
#: cannot overflow below 2^63 rows - more rows than any relation has - and DuckDB would raise
#: an "Out of Range" error (the relation is then ``unavailable``, never a wrong digest), not
#: wrap. NULL cells give a non-NULL row hash; an empty relation sums to COALESCE 0.
#: Runs unchanged on DuckDB 1.5.6 and 2.0.1.
RELATION_FINGERPRINT_EXPRESSION = (
    "SELECT count(*), COALESCE(sum(hash(t)::HUGEINT), 0), COALESCE(bit_xor(hash(t)), 0), "
    "count(DISTINCT hash(t)) FROM {relation} AS t"
)
#: Bumped with the recipe: an artifact of version 1 carries the xor-only digest.
RELATION_FINGERPRINT_VERSION = "2"
RELATION_FINGERPRINT_RECIPE = (
    "fingerprint v" + RELATION_FINGERPRINT_VERSION
    + ": row count, column names, order-insensitive sum(hash(row)::HUGEINT), "
    "bit_xor(hash(row)) and count(DISTINCT hash(row))"
)


def fingerprint_relation(connection: duckdb.DuckDBPyConnection, relation: str) -> tuple[Metric, Metric, Metric]:
    """``(relation, row_count, content_sha256)`` of one physical relation, computed in the
    engine: rows never reach Python, only the count, the column names and the aggregates of
    :data:`RELATION_FINGERPRINT_EXPRESSION` do. ``relation`` names the relation as resolved
    (``catalog.schema.name``, table or view). A relation that cannot be read gives three
    ``unavailable`` metrics with the engine's reason; nothing is raised."""
    where = "none: the capture was given no source relation"
    if not relation or not relation.strip():
        why = _ABSENT_SOURCES
        return (unavailable(why, where),) * 3
    parts = _split_relation(relation)
    quoted = ".".join(quote_identifier(part) for part in parts)
    source = f"duckdb_tables() / duckdb_views() for {quoted}"
    try:
        # The catalog is matched by its alias as duckdb_tables() reports it (``memory`` is the
        # in-memory database), so a same-named view in another catalog never answers for the table.
        found = [
            row
            for row in _execute(
                connection,
                "SELECT 'table', database_name, schema_name, table_name FROM duckdb_tables() WHERE "
                "lower(table_name) = lower(?) UNION ALL SELECT 'view', database_name, schema_name, "
                "view_name FROM duckdb_views() WHERE lower(view_name) = lower(?)",
                [parts[-1], parts[-1]],
            ).fetchall()
            if (len(parts) < 2 or str(row[2]).lower() == parts[-2].lower())
            and (len(parts) < 3 or str(row[1]).lower() == parts[-3].lower())
        ]
        columns = [str(row[0]) for row in _execute(connection, f"DESCRIBE {quoted}").fetchall()]
        rows, row_sum, row_xor, distinct_rows = _execute(
            connection, RELATION_FINGERPRINT_EXPRESSION.format(relation=quoted)
        ).fetchone()
    except duckdb.Error as exc:  # noqa: BLE001 - the reason IS the record (INV-3)
        why = f"fingerprint failed: {_error_text(exc)}"
        return (unavailable(why, source),) * 3
    if len(found) == 1 and str(found[0][1]) and str(found[0][2]):
        resolved = ".".join(quote_identifier(str(part)) for part in found[0][1:])
        label = f"{found[0][0]} {resolved} (asked for {quoted})"
    else:
        label = f"relation {quoted}"
    # int() first: the sum is a HUGEINT far beyond 2^63 and the text must not depend on how
    # the Python layer renders it.
    digest = hashlib.sha256(
        (
            f"{RELATION_FINGERPRINT_VERSION}\n{int(rows)}\n{','.join(columns)}\n"
            f"{int(row_sum)}\n{int(row_xor)}\n{int(distinct_rows)}"
        ).encode()
    ).hexdigest()
    return (
        measured(label, source),
        measured(int(rows), f"count(*) of {quoted}"),
        measured(digest, "sha256 of " + RELATION_FINGERPRINT_RECIPE + " of " + quoted),
    )


def fingerprint_terminology(
    connection: duckdb.DuckDBPyConnection, table: str | None, loaded_urls: _t.Sequence[str] | None
) -> tuple[Metric, Metric, Metric, Metric]:
    """``(table, value_set_count, member_count, content_sha256)`` of the terminology loaded in
    ``table``, computed in the engine: per value-set URL its DISTINCT members' count and their
    order-insensitive ``bit_xor(hash(system, code))``; Python hashes one line per URL, in sorted
    URL order. A URL in ``loaded_urls`` that has no member is a line of its own (a loaded-empty
    set). Uncomputable: four ``unavailable`` metrics with the reason; nothing is raised."""
    where = "none: the capture was given no terminology table"
    if table is None:
        return (unavailable(_ABSENT_SOURCES, where),) * 4
    quoted = ".".join(quote_identifier(part) for part in _split_relation(table))
    source = (
        "SELECT valueset_url, count(*), bit_xor(hash(system, code)) over DISTINCT (valueset_url, "
        f"system, code) of {quoted}, one line per URL, URLs sorted"
    )
    try:
        grouped = _execute(
            connection,
            "SELECT valueset_url, count(*), COALESCE(bit_xor(hash(COALESCE(system, ''), "
            "COALESCE(code, ''))), 0) FROM (SELECT DISTINCT valueset_url, system, code FROM "
            f"{quoted} WHERE valueset_url IS NOT NULL AND NOT (system IS NULL AND code IS NULL)) "
            "GROUP BY 1 ORDER BY 1",
        ).fetchall()
    except duckdb.Error as exc:  # noqa: BLE001 - the reason IS the record (INV-3)
        return (unavailable(f"fingerprint failed: {_error_text(exc)}", source),) * 4
    lines = {
        str(url): (int(count), int(row_hash))
        for url, count, row_hash in grouped
        if isinstance(url, str) and url
    }
    for url in sorted(set(loaded_urls or ())):
        lines.setdefault(str(url), (0, 0))
    members = sum(count for count, _ in lines.values())
    text = "".join(f"{url}\t{count}\t{row_hash}\n" for url, (count, row_hash) in sorted(lines.items()))
    return (
        measured(quoted, "the capture's input sources (the relation the value-set loader filled)"),
        measured(len(lines), "value-set URLs in the digest (one line each)"),
        measured(members, f"sum of the per-URL counts of {quoted}"),
        measured(hashlib.sha256(text.encode("utf-8")).hexdigest(), source),
    )


def _fingerprint_fixture(files: _t.Sequence[Path] | None) -> Metric:
    if not files:
        return unavailable(_NOT_A_FIXTURE, "none: the capture was given no fixture file")
    try:
        lines = sorted(f"{Path(file).name}\t{_sha256_file(Path(file))}" for file in files)
    except OSError as exc:
        return unavailable(f"fingerprint failed: {_error_text(exc)}", "sha256 of the fixture files")
    return measured(
        hashlib.sha256("".join(line + "\n" for line in lines).encode("utf-8")).hexdigest(),
        f"sha256 over name and sha256 of {len(lines)} fixture file(s), sorted",
    )


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _execute(
    connection: duckdb.DuckDBPyConnection, sql: str, parameters: list | None = None
) -> duckdb.DuckDBPyConnection:
    """Every statement the capture sends goes through here (one place to audit)."""
    if parameters is None:
        return connection.execute(sql)
    return connection.execute(sql, parameters)


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 3)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {str(exc).strip()[:300]}"


def _cell_json(value: object) -> str:
    """A result cell as JSON text (``null`` for SQL NULL)."""

    def default(item: object) -> object:
        if isinstance(item, (datetime, date, _time)):
            return item.isoformat()
        if isinstance(item, (Decimal, UUID)):
            return str(item)
        if isinstance(item, (bytes, bytearray)):
            return bytes(item).hex()
        return str(item)

    return json.dumps(value, default=default, ensure_ascii=False)


def _read_settings(connection: duckdb.DuckDBPyConnection, names: tuple[str, ...]) -> dict[str, str]:
    """Current values as text; an unset setting is ``""``."""
    rows = _execute(
        connection,
        "SELECT name, value FROM duckdb_settings() WHERE name IN ("
        + ", ".join(quote_sql_literal(n) for n in names)
        + ")",
    ).fetchall()
    return {str(name): "" if value is None else str(value) for name, value in rows}


def _database_is_in_memory(connection: duckdb.DuckDBPyConnection) -> bool:
    row = _execute(
        connection,
        "SELECT COALESCE(path, '') FROM duckdb_databases() WHERE database_name = current_database()",
    ).fetchone()
    return bool(row) and row[0] == ""


def _process_hwm_bytes() -> Metric:
    status = Path("/proc/self/status")
    if not status.is_file():
        return unavailable(
            "VmHWM is read from /proc/self/status, which exists on Linux only", "/proc/self/status"
        )
    for line in status.read_text().splitlines():
        if line.startswith("VmHWM:"):
            return measured(
                int(line.split()[1]) * 1024, "/proc/self/status VmHWM (kB x 1024)", unit="bytes"
            )
    return unavailable("/proc/self/status carries no VmHWM line", "/proc/self/status")


def _split_relation(name: str) -> list[str]:
    """``schema.table`` (as written, dots inside a quoted name are not supported
    by the scanner) -> the parts to quote one by one."""
    return name.split(".")


def python_preferred_functions() -> tuple[str, ...]:
    """The names desktop registration prefers the Python engine for (sorted).
    Read-only, from a private constant of ``fhir4ds/cql`` (the guard test turns
    its removal into a visible failure)."""
    module = __import__(_backends.PREFERRED_MODULE, fromlist=["__name__"])
    names = getattr(module, _backends.PREFERRED_ATTRIBUTE, None)
    if not isinstance(names, (set, frozenset)) or not all(isinstance(n, str) and n for n in names):
        raise ImportError(
            f"{_backends.PREFERRED_MODULE}.{_backends.PREFERRED_ATTRIBUTE} is missing or not a set "
            "of names; the profiler reads it to classify a function as python_preferred"
        )
    return tuple(sorted(names))


def _bundle_path(name: str, suffix: str) -> Path:
    module = fhir4ds.cql.duckdb if name == "cql" else fhir4ds.fhirpath.duckdb
    return Path(module.__file__).parent / "extensions" / (name + suffix)


def _function_names(connection: duckdb.DuckDBPyConnection) -> set[str]:
    return {
        str(row[0])
        for row in _execute(connection, "SELECT DISTINCT lower(function_name) FROM duckdb_functions()").fetchall()
    }


def _native_catalogs(suffix: str | None) -> tuple[dict[str, set[str]], str | None]:
    """The function names each bundled extension ADDS (PR124-R06), in load order:
    ``{"cql": names once the cql bundle is loaded, "fhirpath": what loading the fhirpath
    bundle adds on top}`` - the second set is the difference, so a name belongs to the
    bundles whose set holds it and to no other. Cached per process (a ``LOAD`` is permanent,
    so the sets cannot change); both reads happen in ONE connection, because on a second
    connection both bundles are already loaded and nothing could be attributed to the first.
    ``({}, reason)`` when no bundles-only connection can be built."""
    if suffix is None:
        return {}, f"no bundled extension exists for DuckDB {duckdb_version.version_text()}"
    cached = _NATIVE_NAMES_CACHE.get(suffix)
    if cached is not None:
        return cached, None
    from fhir4ds.cql.duckdb.tests.extension_staging import staged_extension_path

    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    names: dict[str, set[str]] = {}
    seen: set[str] = set()
    try:
        for name in BUNDLE_EXTENSIONS:
            path = _bundle_path(name, suffix)
            if not path.is_file():
                return {}, f"the bundled {name} extension {path} is missing"
            # Each bundle is staged ONCE per process (a LOAD of a fresh copy is a leak).
            _execute(
                connection,
                "LOAD " + quote_sql_literal(str(staged_extension_path(path))),
            )
            current = _function_names(connection)
            names[name] = current - seen  # what this bundle adds; the built-ins were there before
            seen = current
    except (duckdb.Error, OSError) as exc:
        return {}, f"the bundles-only connection could not load the bundles ({_error_text(exc)})"
    finally:
        connection.close()
    _NATIVE_NAMES_CACHE[suffix] = names
    return names, None


def _native_catalog(suffix: str | None) -> tuple[set[str], str | None]:
    """Every name of the bundles-only connection (both bundles and the built-ins)."""
    names, why = _native_catalogs(suffix)
    return set().union(*names.values()) if names else set(), why


def _bare_catalog() -> tuple[dict[str, str], float | None, str | None]:
    """The BARE DuckDB catalog (PR124-R06): ``duckdb_functions()`` of a fresh in-memory
    connection on which fhir4ds registered nothing - read once per capture (about 20 ms on
    DuckDB 1.5.6: connect, read, close), then closed.
    ``({name: function types}, wall ms of connect + read + close, reason)``; on failure
    ``({}, None, reason)``: the read has no cost figure then, never 0."""
    start = time.perf_counter()
    connection: duckdb.DuckDBPyConnection | None = None
    try:
        connection = duckdb.connect()
        names = _profiled_catalog(connection)
    except duckdb.Error as exc:
        return {}, None, f"the bare DuckDB catalog could not be read ({_error_text(exc)})"
    finally:
        if connection is not None:
            connection.close()
    return names, _ms(start), None


def _profiled_catalog(connection: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """``{lower-case name: function types, '|' joined}`` of the profiled connection."""
    catalog: dict[str, str] = {}
    for name, function_type in _execute(
        connection,
        "SELECT lower(function_name), function_type FROM duckdb_functions() ORDER BY 2, 1",
    ).fetchall():
        key = str(name)
        catalog[key] = "|".join(sorted({*catalog.get(key, "").split("|"), str(function_type)} - {""}))
    return catalog


def _catalog_facts(
    bare: dict[str, str], bare_ms: float | None, bare_why: str | None,
    bundles: dict[str, set[str]], bundles_why: str | None, profiled: dict[str, str],
) -> FunctionCatalogs:
    source = "duckdb_functions() of a fresh in-memory connection with no fhir4ds registration (connect, read, close)"
    bundle_source = "duckdb_functions() of a connection loading only the bundled extensions"
    return FunctionCatalogs(
        bare_read_ms=(
            measured(bare_ms, source, unit="ms") if bare_ms is not None
            else unavailable(bare_why or "not read", source, unit="ms")
        ),
        bare_names=(
            measured(len(bare), "duckdb_functions() of the bare connection", unit="names") if bare_why is None
            else unavailable(bare_why, "duckdb_functions() of the bare connection", unit="names")
        ),
        bundle_names=(
            measured(len(set().union(*bundles.values())), bundle_source, unit="names") if bundles_why is None
            else unavailable(bundles_why, bundle_source, unit="names")
        ),
        profiled_names=measured(len(profiled), "duckdb_functions() on the profiled connection", unit="names"),
    )


class DefinitionMetaView(_t.Protocol):
    """What :func:`definition_infos` reads of the translator's ``DefinitionMeta``:
    five public attributes, nothing else (INV-1). The profiler never imports the class."""

    shape: _HasName
    cql_type: str
    has_resource: bool
    source_resource_ctes: _t.Sequence[str]
    referenced_definitions: _t.Sequence[str]


class _HasName(_t.Protocol):
    name: str  # ``RowShape`` is an enum; its name is the text the artifact stores


class _ContextView(_t.Protocol):
    definition_meta: _t.Mapping[str, DefinitionMetaView]


class TranslatorView(_t.Protocol):
    """The one attribute of ``CQLToSQLTranslator`` the profiler reads: ``context``."""

    @property
    def context(self) -> _ContextView: ...


def definition_infos(translator: TranslatorView) -> list[_ctemap.DefinitionInfo]:
    """The public ``DefinitionMeta`` fields of every define the translator
    recorded, as plain values (the profiler reads ``context.definition_meta``
    and nothing else of the translator; INV-1, INV-7)."""
    meta = translator.context.definition_meta
    infos = []
    for name in sorted(meta):
        item = meta[name]
        infos.append(
            _ctemap.DefinitionInfo(
                name=str(name), shape=item.shape.name if item.shape is not None else None,
                cql_type=item.cql_type or None,
                has_resource=item.has_resource,
                source_resource_ctes=tuple(str(c) for c in item.source_resource_ctes),
                referenced_definitions=tuple(str(r) for r in item.referenced_definitions),
            )
        )
    return infos


# ---------------------------------------------------------------------------
# the session
# ---------------------------------------------------------------------------


class _Capture:
    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        *,
        identity: WorkloadIdentity,
        cql_text: str,
        library_loader: LibraryLoader | None,
        populations: _t.Mapping[str, str],
        parameters: _t.Mapping[str, object] | None,
        patient_ids: list[str] | None,
        repeats: int,
        plan: bool = True,
        engine: str,
        input_sources: InputSources | None = None,
    ) -> None:
        self.connection = connection
        self.identity = identity
        self.input_sources = input_sources
        #: ``(alias, version) -> sha256 of the FIRST text the loader returned``: the text that ran.
        self.included_texts: dict[tuple[str, str | None], Metric] = {}
        self.cql_text = cql_text
        self.library_loader = library_loader
        self.populations = {str(label): str(name) for label, name in populations.items()}
        self.parameters = _parameters_as_sent(parameters)
        self.patient_ids = patient_ids
        self.repeats = repeats
        self.plan = plan
        self.engine = engine
        self.started = time.perf_counter()
        self.captured_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.settings_changed: list[SettingChange] = []
        self.failure: FailureInfo | None = None
        self.native: dict[str, bool] = {}
        self.sql = ""
        self.stage_ms: dict[str, float | None] = {}
        self.samples: list[float] = []
        self.first_run_ms: float | None = None
        self.sample_digests: list[dict[str, object]] = []
        self.digest_errors: list[str] = []
        self.result_columns: list[str] = []
        self.result_rows: list[tuple] = []
        self.result_records: list[dict[str, object]] = []
        self.doc: dict[str, object] | None = None
        self.plan_name = ""
        self.plan_prefix = PLAN_PREFIX
        self.plan_cleanup = ""
        # PR124-R08: EXECUTE of the capture's own prepared statement.
        self.prepared_samples: list[float] = []
        self.prepared_first_run_ms: float | None = None
        self.prepared_error = ""
        self.prepared_prefix = ""
        self.deallocate_prefix = ""

    # -- failure bookkeeping -------------------------------------------------
    def fail(self, stage: str, exc: Exception) -> None:
        if self.failure is None:
            self.failure = FailureInfo(stage, type(exc).__name__, str(exc).strip()[:1000])

    def reason(self, stage: str) -> str:
        if not self.plan and stage in ("plan", "execute", "execute_prepared", "profile"):
            return f"translate-only capture (plan=False): the statement is not planned or executed, so the {stage} stage is not run"
        if self.repeats == 0 and stage in ("execute", "execute_prepared", "profile"):
            return f"repeats=0: the {stage} stage is not run in this mode"
        failure = self.failure
        if failure is None:
            return f"not measured: the {stage} stage did not run"
        return f"not measured: the statement failed at {failure.stage} ({_error_text_summary(failure)})"

    def _restore_setting(self, name: str, prior: str) -> str:
        """Put ``name`` back to ``prior`` (verbatim) and return what the connection then holds;
        a failed restore is reported as text, never as a value."""
        try:
            if prior == "":
                _execute(self.connection, f"RESET {name}")
                if name == TEMP_DIRECTORY_SETTING:
                    # RESET gives the default directory, not the empty value the connection had.
                    _execute(self.connection, f"SET {name} = {quote_sql_literal('')}")
            else:
                _execute(self.connection, f"SET {name} = {quote_sql_literal(prior)}")
            return _read_settings(self.connection, (name,)).get(name, "")
        except duckdb.Error as exc:  # noqa: BLE001 - reported in the artifact
            return f"restore failed: {_error_text(exc)}"

    def _timed(self, stage: str, call: _t.Callable[[], object]) -> float | None:
        """Seconds -> ms around exactly one call; a failing call is recorded, not raised."""
        start = time.perf_counter()
        try:
            call()
        except Exception as exc:  # noqa: BLE001 - the failure IS the measurement (INV-3)
            self.fail(stage, exc)
            return None
        return _ms(start)

    # -- stages --------------------------------------------------------------
    def run(self) -> Profile:
        self._register()
        # PR124-R01: the inputs as the statement is about to read them - after the engine
        # registered (the loader has filled the terminology table before the capture is called),
        # before the library is parsed. The included-library texts join during translation.
        self.input_identity = self._fingerprint_inputs()
        self.in_memory = _database_is_in_memory(self.connection)
        self.temp_dir: str | None = None
        before = _read_settings(self.connection, RECORDED_SETTINGS + (PROFILING_SETTING,))
        self.temp_prior = before.get(TEMP_DIRECTORY_SETTING, "")
        if self.in_memory and self.temp_prior == "":
            # An empty prior is the capture's one reason to set the setting (plan 5.2 step 4).
            self.temp_dir = tempfile.mkdtemp(prefix="fhir4ds-profile-")
            try:
                _execute(
                    self.connection, f"SET {TEMP_DIRECTORY_SETTING} = {quote_sql_literal(self.temp_dir)}"
                )
            except duckdb.Error:
                shutil.rmtree(self.temp_dir, ignore_errors=True)  # nothing was set: nothing to restore
                self.temp_dir = None
                raise
        self.settings_during = _read_settings(self.connection, RECORDED_SETTINGS)
        try:
            self._parse()
            self._translate()
            self._plan()
            self._execute_repeats()
            self._execute_prepared()
            self._profile()
            inputs = self._inputs()
            memory = self._memory()
            backends = self._function_backends()
        finally:
            # PR124-R2-009: the deallocation belongs to EVERY path out of the block between
            # PREPARE and here - an exception (a recorded duckdb error is handled above; an
            # unsupported EXPLAIN ANALYZE column or an interrupt is not) must not leave the
            # capture's statement on a caller's connection. Recorded as text, never raised.
            if self.plan_name and not self.plan_cleanup:
                self.deallocate_prefix = f"DEALLOCATE {quote_identifier(self.plan_name)}"
                self.plan_cleanup = self._deallocate_plan()
            if self.temp_dir is not None:
                # The EXACT prior value, an empty one included: a RESET would give the default.
                restored = self._restore_setting(TEMP_DIRECTORY_SETTING, self.temp_prior)
                self.settings_changed.insert(
                    0, SettingChange(TEMP_DIRECTORY_SETTING, self.temp_dir, restored, self.temp_prior)
                )
                shutil.rmtree(self.temp_dir, ignore_errors=True)
        return self._build(inputs, memory, backends)

    def _register(self) -> None:
        if self.engine == ENGINE_FALLBACK:
            # The one WRITE of the version string (FHIR4-184): no helper can own it, because
            # `register` reads the attribute itself; it is restored in the `finally`.
            saved = duckdb.__version__
            duckdb.__version__ = native_slots.FORCED_PYTHON_FALLBACK_VERSION
            try:
                self.native = dict(fhir4ds.register(self.connection))
            finally:
                duckdb.__version__ = saved
        else:
            self.native = dict(fhir4ds.register(self.connection))
        self.extension_rows = [
            str(row[0])
            for row in _execute(
                self.connection, "SELECT extension_name FROM duckdb_extensions() WHERE loaded ORDER BY 1"
            ).fetchall()
        ]

    def _parse(self) -> None:
        if self.failure is not None:
            return

        def call() -> None:
            self.library = parse_cql(self.cql_text)

        self.stage_ms["parse"] = self._timed("parse", call)

    def _translate(self) -> None:
        if self.failure is not None:
            return
        translator = CQLToSQLTranslator(
            connection=self.connection,
            library_loader=parse_libraries(self._recording_loader()),
            audit_mode=False,
            strict_profiles=True,
        )
        self.translator = translator

        def prepare() -> None:
            translator.prepare_population_metadata(self.library)

        self.stage_ms["prepare"] = self._timed("prepare", prepare)
        if self.failure is not None:
            return

        def generate() -> None:
            self.sql = translator.translate_library_to_population_sql(
                library=self.library,
                output_columns=dict(self.populations),
                parameters=self.parameters,
                patient_ids=self.patient_ids,
            )

        self.stage_ms["generate"] = self._timed("generate", generate)

    def _recording_loader(self) -> LibraryLoader | None:
        """The caller's text loader behind a recorder (PR124-R01): every text it returns is
        hashed as it is handed to translation; the FIRST text of an (alias, version) is the one
        that ran (``parse_libraries`` parses once per alias). A loader that answers ``None``
        records nothing: nothing of that alias ran."""
        loader = self.library_loader
        if loader is None:
            return None

        def recording(alias: str, version: str | None = None) -> str | None:
            text = loader(alias, version)
            if text is not None:
                self.included_texts.setdefault(
                    (alias, version),
                    measured(_sha256_text(text), "the text the library loader returned during translation"),
                )
            return text

        return recording

    def _fingerprint_inputs(self) -> InputIdentity:
        """``identity.input_identity`` (PR124-R01), one figure per input; a figure nobody could
        take is ``unavailable`` with the reason, never raised."""
        sources = self.input_sources
        why = _ABSENT_SOURCES
        absent = unavailable(why, "none: no input sources were given")
        relation = (
            fingerprint_relation(self.connection, sources.source_relation)
            if sources is not None
            else (absent, absent, absent)
        )
        terminology = (
            fingerprint_terminology(self.connection, sources.terminology_table, sources.loaded_value_set_urls)
            if sources is not None
            else (absent,) * 4
        )
        if self.patient_ids:
            scope: Metric = measured(
                hashlib.sha256(
                    "".join(f"{patient}\n" for patient in sorted(self.patient_ids)).encode("utf-8")
                ).hexdigest(),
                "sha256 of the sorted patient ids, newline-separated, " + _ENTRY_SOURCE,
            )
        else:
            scope = unavailable(_NO_PATIENTS, "sha256 of the sorted patient ids")
        return InputIdentity(
            version=INPUT_IDENTITY_VERSION,
            method=INPUT_IDENTITY_METHOD,
            source_relation=RelationIdentity(*relation),
            terminology=TerminologyIdentity(*terminology),
            patient_scope=scope,
            libraries=[],  # the library texts join when the artifact is built (_build)
            fixture=_fingerprint_fixture(sources.fixture_files if sources is not None else None),
        )

    def _allocate_plan_name(self) -> str:
        """A name no prepared statement of the connection holds (PR124-R05): ``PLAN_NAME`` when
        it is free, else ``PLAN_NAME_<n>``. "Free" ignores case, as DuckDB does (PR124-R2-002). Raises before anything is prepared when every
        candidate is taken, so a caller's statements are never replaced."""
        # PR124-R2-002: DuckDB resolves a prepared-statement name case-INSENSITIVELY while
        # ``duckdb_prepared_statements()`` reports it as written, so the comparison folds case.
        for index in range(PLAN_NAME_ATTEMPTS):
            name = PLAN_NAME if index == 0 else f"{PLAN_NAME}_{index + 1}"
            if name.lower() not in self._prepared_names():
                return name
        raise duckdb.Error(
            f"every candidate prepared-statement name {PLAN_NAME}[_n] is already in use on this "
            f"connection ({PLAN_NAME_ATTEMPTS} tried); the capture does not replace a caller's statement"
        )

    def _prepared_names(self) -> set[str]:
        """The connection's prepared-statement names, folded to lower case: DuckDB resolves
        them case-insensitively, so that is the set that says whether a name is taken."""
        return {
            str(row[0]).lower()
            for row in _execute(self.connection, "SELECT name FROM duckdb_prepared_statements()").fetchall()
        }

    def _deallocate_plan(self) -> str:
        """Remove the statement THIS capture prepared, if PREPARE left one; returns the outcome
        as text (a failing cleanup is recorded in the artifact, never raised or swallowed)."""
        quoted = quote_identifier(self.plan_name)
        try:
            if self.plan_name.lower() not in self._prepared_names():
                return "nothing to deallocate: PREPARE left no statement"
            _execute(self.connection, f"DEALLOCATE {quoted}")
        except duckdb.Error as exc:  # noqa: BLE001 - reported in the artifact
            return f"deallocate failed: {_error_text(exc)}"
        if self.plan_name.lower() in self._prepared_names():
            return f"deallocate failed: {quoted} is still prepared"
        return "deallocated"

    def _plan(self) -> None:
        if self.failure is not None or not self.plan:
            return

        def call() -> None:
            # The name is allocated on the connection itself, right before PREPARE: nothing
            # of the caller's is replaced, and a failure here precedes any mutation.
            self.plan_name = self._allocate_plan_name()
            self.plan_prefix = f"PREPARE {quote_identifier(self.plan_name)} AS "
            _execute(self.connection, self.plan_prefix + self.sql)

        self.stage_ms["plan"] = self._timed("plan", call)

    def _execute_repeats(self) -> None:
        if self.failure is not None:
            return
        if self.repeats == 0:
            return

        def warm_up() -> None:
            cursor = _execute(self.connection, self.sql)
            rows = cursor.fetchall()
            self._digest(cursor, rows)

        self.first_run_ms = self._timed("execute", warm_up)
        for _ in range(self.repeats):
            if self.failure is not None:
                break
            start = time.perf_counter()
            try:
                cursor = _execute(self.connection, self.sql)
                rows = cursor.fetchall()
            except Exception as exc:  # noqa: BLE001 - recorded, see _timed
                self.fail("execute", exc)
                break
            self.samples.append(_ms(start))  # timed BEFORE the digest: the digest is not the statement
            if len(self.samples) == 1:
                self.result_rows = rows
                self.result_columns = [column[0] for column in cursor.description]
                self.result_records = [dict(zip(self.result_columns, row, strict=True)) for row in rows]
            self._digest(cursor, rows)

    def _execute_prepared(self) -> None:
        """PR124-R08: ``EXECUTE <the capture's own prepared statement>`` for the warm-up and the
        same number of repeats, between the raw samples and the deallocation. Passive: the
        statement is the one the plan stage prepared, unchanged. A failing EXECUTE is recorded
        as the stage's reason (the raw execution stays the capture's answer), never raised."""
        if self.failure is not None or self.repeats == 0 or not self.plan_name:
            return
        try:
            if self.plan_name.lower() not in self._prepared_names():
                self.prepared_error = "the prepared statement is gone before EXECUTE"
                return
            self.prepared_prefix = "EXECUTE " + quote_identifier(self.plan_name)

            def run() -> None:
                # The rows are fetched as the raw samples fetch them (the same end-to-end figure).
                # They are not digested: `results.stable_across_samples` counts the raw executions.
                _execute(self.connection, self.prepared_prefix).fetchall()

            first = True
            for _ in range(1 + self.repeats):
                start = time.perf_counter()
                try:
                    run()
                except Exception as exc:  # noqa: BLE001 - recorded as the stage's reason
                    self.prepared_error = f"EXECUTE of the prepared statement failed ({_error_text(exc)})"
                    break
                elapsed = _ms(start)
                if first:
                    self.prepared_first_run_ms, first = elapsed, False
                else:
                    self.prepared_samples.append(elapsed)
        except duckdb.Error as exc:  # noqa: BLE001 - recorded as the stage's reason
            self.prepared_error = f"duckdb_prepared_statements() could not be read ({_error_text(exc)})"

    def _digest(self, cursor: duckdb.DuckDBPyConnection, rows: list[tuple]) -> None:
        """The content digest of one execution's rows (``results.stable_across_samples``).
        A failing digest is recorded, never raised: it is a measurement, not the statement."""
        columns = [column[0] for column in cursor.description]
        try:
            self.sample_digests.append(
                measure_content([dict(zip(columns, row, strict=True)) for row in rows])
            )
        except Exception as exc:  # noqa: BLE001 - recorded in the artifact (INV-3)
            self.digest_errors.append(_error_text(exc))

    def _profile(self) -> None:
        if self.failure is not None or self.repeats == 0:
            return
        prior = _read_settings(self.connection, (PROFILING_SETTING,)).get(PROFILING_SETTING, "")
        try:
            _execute(self.connection, f"SET {PROFILING_SETTING} = {quote_sql_literal('json')}")
        except duckdb.Error as exc:  # noqa: BLE001 - recorded
            self.fail("profile", exc)
            return
        try:

            def call() -> None:
                self._profile_rows = _execute(self.connection, PROFILE_PREFIX + self.sql).fetchall()

            self.stage_ms["profile"] = self._timed("profile", call)
        finally:
            restored: str
            try:
                if prior == "":
                    _execute(self.connection, f"RESET {PROFILING_SETTING}")
                else:
                    _execute(self.connection, f"SET {PROFILING_SETTING} = {quote_sql_literal(prior)}")
                restored = _read_settings(self.connection, (PROFILING_SETTING,)).get(
                    PROFILING_SETTING, ""
                )
            except duckdb.Error as exc:  # noqa: BLE001 - reported in the artifact
                restored = f"restore failed: {_error_text(exc)}"
            self.settings_changed.append(SettingChange(PROFILING_SETTING, "json", restored, prior))
        if self.failure is not None:
            return
        try:
            doc = json.loads(self._profile_rows[0][1])
        except (IndexError, TypeError, ValueError) as exc:
            raise _operators.UnsupportedProfileError(
                "EXPLAIN ANALYZE returned no JSON document in column 2 (got "
                f"{len(self._profile_rows)} row(s)); keys found: none"
            ) from exc
        self.doc = doc

    # -- measurements --------------------------------------------------------
    def _quote_relation(self, name: str) -> str:
        return ".".join(quote_identifier(part) for part in _split_relation(name))

    def _inputs(self) -> Inputs:
        tables: list[TableSize] = []
        scoped: list[PatientScopedSize] = []
        base = _sqlscan.base_tables(self.sql) if self.sql else []
        # Columns of every catalog, keyed by the three-part name: a table in an
        # attached catalog (a snapshot attached read-only) is found by its own
        # name, and a bare table is not matched across every schema of the
        # current database.
        columns = _execute(
            self.connection,
            "SELECT database_name, schema_name, table_name, column_name FROM duckdb_columns()",
        ).fetchall()
        have = {
            (str(db).lower(), str(schema).lower(), str(table).lower(), str(column).lower())
            for db, schema, table, column in columns
        }
        relations = {key[:3] for key in have}
        current_db, current_schema = _execute(
            self.connection, "SELECT current_database(), current_schema()"
        ).fetchone()
        patient_columns = ("patient_ref", "resourceType")
        for name in sorted(base, key=str.lower):
            quoted = self._quote_relation(name)
            parts = [part.lower() for part in name.split(".")]
            if len(parts) == 1:
                key = (str(current_db).lower(), str(current_schema).lower(), parts[0])
                # A bare name may be a temporary table: the catalog lists it
                # under database ``temp`` and the current schema.
                temp_key = ("temp", str(current_schema).lower(), parts[0])
                if key not in relations and temp_key in relations:
                    key = temp_key
            elif len(parts) == 2:
                key = (str(current_db).lower(), parts[0], parts[1])
            else:
                key = (parts[0], parts[1], parts[2])
            try:
                rows = _execute(self.connection, f"SELECT count(*) FROM {quoted}").fetchone()[0]
                tables.append(TableSize(name, measured(int(rows), f"SELECT count(*) FROM {quoted}")))
            except duckdb.Error as exc:  # noqa: BLE001 - recorded per table
                tables.append(
                    TableSize(name, unavailable(f"count failed: {_error_text(exc)}", f"count(*) of {quoted}"))
                )
            missing = [column for column in patient_columns if (*key, column.lower()) not in have]
            if not self.patient_ids or missing:
                # No silent gap (INV-3): the table is listed with figures that say why there are none.
                if key not in relations:
                    reason = (
                        f"no catalog holds a table named {'.'.join(key)} in the current database or in "
                        "temp (a name the scanner resolved differently), so its columns are unknown"
                    )
                elif missing:
                    reason = (
                        f"no patient column: the table has no {', '.join(missing)} column, so its "
                        "rows cannot be scoped to the profile's patients"
                    )
                else:
                    reason = "the profile names no patient, so no row can be scoped to one"
                scoped.append(PatientScopedSize(
                    name, "", unavailable(reason, "patient-scoped count(*)"),
                    unavailable(reason, "patient-scoped count(DISTINCT)"),
                ))
                continue
            patient_col, type_col = (quote_identifier(column) for column in patient_columns)
            placeholders = ", ".join("?" for _ in self.patient_ids)
            statement = (
                f"SELECT {type_col}, count(*), count(DISTINCT {patient_col}) FROM {quoted} "
                f"WHERE {patient_col} IN ({placeholders}) GROUP BY 1 ORDER BY 1"
            )
            try:
                grouped = _execute(self.connection, statement, list(self.patient_ids)).fetchall()
            except duckdb.Error as exc:  # noqa: BLE001 - recorded
                scoped.append(
                    PatientScopedSize(
                        name,
                        "",
                        unavailable(f"count failed: {_error_text(exc)}", "patient-scoped count(*)"),
                        unavailable(f"count failed: {_error_text(exc)}", "patient-scoped count(DISTINCT)"),
                    )
                )
                continue
            for resource_type, rows, patients in grouped:
                scoped.append(
                    PatientScopedSize(
                        name,
                        str(resource_type),
                        measured(int(rows), "count(*) of the statement's patients' rows"),
                        measured(int(patients), "count(DISTINCT patient key) over the statement's patients"),
                    )
                )
        if self.doc is None:
            rows_scanned = unavailable(self.reason("profile"), _PROFILE_SOURCE, unit="rows")
        else:
            total = _operators.read_query_totals(self.doc).rows_scanned
            rows_scanned = (
                measured(total, _PROFILE_SOURCE + " cumulative_rows_scanned", unit="rows")
                if total is not None
                else unavailable("the profile JSON carries no rows-scanned figure", _PROFILE_SOURCE, unit="rows")
            )
        return Inputs(tables, scoped, rows_scanned, unavailable(_ELIGIBLE_REASON, "none in this version"))

    def _memory(self) -> Memory:
        totals = _operators.read_query_totals(self.doc) if self.doc is not None else None
        reason = self.reason("profile") if totals is None else ""
        query = QueryMemory(
            peak_buffer_bytes=_memory_metric(totals.peak_buffer_bytes if totals else None, "system_peak_buffer_memory", reason),
            peak_temp_dir_bytes=_memory_metric(totals.peak_temp_dir_bytes if totals else None, "system_peak_temp_dir_size", reason),
            total_allocated_bytes=_memory_metric(totals.total_allocated_bytes if totals else None, "total_memory_allocated", reason),
            source=_PROFILE_SOURCE,
        )
        tags = [
            MemoryTag(
                str(tag),
                measured(int(usage), f"duckdb_memory() tag {tag} memory_usage_bytes, read after the run", unit="bytes"),
                measured(int(scratch), f"duckdb_memory() tag {tag} temporary_storage_bytes, read after the run", unit="bytes"),
            )
            for tag, usage, scratch in _execute(
                self.connection,
                "SELECT tag, memory_usage_bytes, temporary_storage_bytes FROM duckdb_memory() ORDER BY tag",
            ).fetchall()
        ]
        return Memory(query, MemorySnapshot(tags, measured(len(tags), "duckdb_memory() read after the run", unit="tags")), _process_hwm_bytes(), "process")

    def _function_backends(self) -> list[FunctionBackend]:
        """PR124-R06: three catalogs by name. The bare one is read here, once per capture
        (a fresh connection, closed again; its cost is ``catalogs.bare_read_ms``)."""
        catalog = _profiled_catalog(self.connection)
        bare, bare_ms, bare_why = _bare_catalog()
        bundles, why = _native_catalogs(native_slots.suffix_for(duckdb_version.version_text()))
        self.catalogs = _catalog_facts(bare, bare_ms, bare_why, bundles, why, catalog)
        return _backends.classify(
            self.sql,
            catalog=catalog,
            bare_catalog=bare if bare_why is None else None,
            bare_unavailable_reason=bare_why,
            native_names=set().union(*bundles.values()) if bundles else set(),
            native_providers=bundles or None,
            preferred=python_preferred_functions(),
            native_unavailable_reason=why,
            flags=dict(self.native),
        )

    # -- the artifact --------------------------------------------------------
    def _engine(self) -> EngineFacts:
        suffix = native_slots.suffix_for(duckdb_version.version_text())
        bundles: dict[str, BundleInfo] = {}
        for name in BUNDLE_EXTENSIONS:
            if suffix is None:
                slot = unavailable(
                    f"no bundled {name} extension exists for DuckDB {duckdb_version.version_text()}",
                    "fhir4ds/native_slots.py",
                )
                sha: Metric = unavailable("no bundled file to hash", "sha256 of the bundled file")
            else:
                path = _bundle_path(name, suffix)
                if not path.is_file():
                    slot = unavailable(f"the bundle {path} is missing", "fhir4ds/native_slots.py")
                    sha = unavailable("the bundled file is missing", "sha256 of the bundled file")
                else:
                    slot = measured(name + suffix, "fhir4ds/native_slots.py SUPPORTED_SLOTS")
                    sha = measured(_sha256_file(path), f"sha256 of {path}")
            bundles[name] = BundleInfo(slot, sha)
        native = NativeFlags(bool(self.native.get("fhirpath_cpp")), bool(self.native.get("cql_cpp")))
        mode = MODE_NATIVE if native.fhirpath_cpp and native.cql_cpp else MODE_FALLBACK
        return EngineFacts(
            duckdb_version=duckdb_version.version_text(),
            platform=platform.platform(),
            mode=mode,
            native=native,
            extensions_loaded=self.extension_rows,
            bundles=bundles,
            python_preferred_functions=list(python_preferred_functions()),
        )

    def _stage_metric(self, stage: str, label: str | None = None) -> Metric:
        value = self.stage_ms.get(stage)
        if value is None:
            return unavailable(self.reason(stage if stage != "prepare" else "translate"), _STAGE_SOURCE, unit="ms")
        return Metric(value, MEASURED, _STAGE_SOURCE, unit="ms")

    def _libraries(self) -> list[LibraryIdentity]:
        """The main text (hashed at entry; its alias and version are the parsed library's own)
        and every included text the loader handed to translation, by (alias, version)."""
        main = getattr(self, "library", None)  # absent when the parse stage failed
        version = str(main.version) if main is not None and main.version is not None else None
        return [
            LibraryIdentity(
                str(main.identifier) if main is not None else "<unparsed library>", version,
                measured(_sha256_text(self.cql_text), "sha256 of cql_text, " + _ENTRY_SOURCE),
            ),
            *(
                LibraryIdentity(alias, wanted, digest)
                for (alias, wanted), digest in sorted(self.included_texts.items())
            ),
        ]

    def _build(self, inputs: Inputs, memory: Memory, backends: list[FunctionBackend]) -> Profile:
        src = _STAGE_SOURCE
        self.input_identity = dataclasses.replace(self.input_identity, libraries=self._libraries())

        def stage(stage: str) -> Metric:
            return self._stage_metric(stage)

        prepare, generate, plan = stage("prepare"), stage("generate"), stage("plan")
        if prepare.status == MEASURED and generate.status == MEASURED:
            translate = measured(
                float(prepare.value) + float(generate.value), "prepare_metadata_ms + generate_sql_ms", unit="ms"
            )
        else:
            translate = unavailable(self.reason("translate"), "prepare_metadata_ms + generate_sql_ms", unit="ms")
        samples = [Metric(sample, MEASURED, src, unit="ms") for sample in self.samples]
        # PR124-R03: a failure after the first sample leaves the completed samples in the
        # artifact for diagnosis; they are labelled incomplete, never read as a measurement.
        completed, requested = len(samples), self.repeats
        if requested == 0:
            completion = NOT_RUN
        elif completed == requested:
            completion = COMPLETE
        else:
            completion = INCOMPLETE
        incomplete = (
            f"incomplete: {completed} of {requested} samples; "
            + (_why(self.reason("execute")) if self.failure is not None else "fewer samples than requested")
            if completion == INCOMPLETE
            else None
        )

        def of_samples(function: _t.Callable[[list[float]], float], source: str) -> Metric:
            metric = _of_samples(function, source, samples, self.reason("execute"))
            return Metric(metric.value, metric.status, metric.source, incomplete, unit="ms") if incomplete else metric

        execute = ExecuteStage(
            samples=samples,
            median=of_samples(statistics.median, "statistics.median of the samples"),
            min=of_samples(min, "min of the samples"),
            max=of_samples(max, "max of the samples"),
            first_run_ms=(
                measured(self.first_run_ms, _WARM_UP_SOURCE, unit="ms")
                if self.first_run_ms is not None
                else unavailable(self.reason("execute"), _WARM_UP_SOURCE, unit="ms")
            ),
            samples_requested=measured(requested, "identity.run.repeats (the timed executions asked for)"),
            samples_completed=measured(completed, "the timed executions that returned rows"),
            completion=completion,
        )
        # PR124-R08: the same structure over EXECUTE of the prepared statement.
        prepared_samples = [Metric(sample, MEASURED, PREPARED_SAMPLE_SOURCE, unit="ms") for sample in self.prepared_samples]
        p_completed, p_requested = len(prepared_samples), self.repeats
        prepared_reason = self.prepared_error or self.reason("execute_prepared")
        p_completion = NOT_RUN if p_requested == 0 or not self.prepared_prefix else COMPLETE if p_completed == p_requested else INCOMPLETE
        p_incomplete = (
            f"incomplete: {p_completed} of {p_requested} samples; {_why(prepared_reason)}"
            if p_completion == INCOMPLETE else None
        )

        def prepared_of(function: _t.Callable[[list[float]], float], source: str) -> Metric:
            metric = _of_samples(function, source, prepared_samples, prepared_reason)
            return Metric(metric.value, metric.status, metric.source, p_incomplete, unit="ms") if p_incomplete else metric

        execute_prepared = ExecuteStage(
            samples=prepared_samples,
            median=prepared_of(statistics.median, "statistics.median of the prepared samples"),
            min=prepared_of(min, "min of the prepared samples"),
            max=prepared_of(max, "max of the prepared samples"),
            first_run_ms=(
                measured(self.prepared_first_run_ms, PREPARED_WARM_UP_SOURCE, unit="ms")
                if self.prepared_first_run_ms is not None
                else unavailable(prepared_reason, PREPARED_WARM_UP_SOURCE, unit="ms")
            ),
            samples_requested=measured(p_requested, "identity.run.repeats (the timed executions asked for)"),
            samples_completed=measured(p_completed, "the timed prepared executions that returned rows"),
            completion=p_completion,
        )
        profile_run = stage("profile")
        totals = _operators.read_query_totals(self.doc) if self.doc is not None else None
        if totals is not None and totals.latency_s is not None:
            latency = measured(totals.latency_s * 1000.0, _PROFILE_SOURCE + " latency", unit="ms")
        else:
            latency = unavailable(self.reason("profile"), _PROFILE_SOURCE + " latency", unit="ms")
        operators = (
            _operators.analyze(self.doc)
            if totals is not None
            else OperatorSection(
                shape=None,
                families=[],
                top=[],
                repeated_filters=[],
                fanout=[],
                node_count=unavailable(self.reason("profile"), _PROFILE_SOURCE, unit="nodes"),
                timing_note=TIMING_NOTE,
            )
        )
        stages = Stages(
            parse_ms=stage("parse"),
            prepare_metadata_ms=prepare,
            generate_sql_ms=generate,
            translate_ms=translate,
            plan_ms=plan,
            execute_ms=execute,
            execute_prepared_ms=execute_prepared,
            profile_run_ms=profile_run,
            latency_ms=latency,
            noise_band_ms=Metric(NOISE_BAND_MS, NOISE_BAND_STATUS, NOISE_BAND_SOURCE, unit="ms"),
            overlap_note=STAGE_OVERLAP_NOTE,
        )
        if self.sql:
            sql_identity = SqlIdentity(
                raw_sha256=measured(_sha256_text(self.sql), "sha256 of the statement as executed"),
                normalized_sha256=measured(_sha256_text(" ".join(self.sql.split())), "sha256 of the statement, whitespace runs collapsed"),
                bytes=measured(len(self.sql.encode("utf-8")), "len of the statement (UTF-8)"),
                cte_count=measured(len(_sqlscan.cte_names(self.sql)), "the statement's top-level WITH list"),
            )
        else:
            why = self.reason("generate")
            sql_identity = SqlIdentity(
                raw_sha256=unavailable(why, "sha256 of the statement as executed"),
                normalized_sha256=unavailable(why, "sha256 of the statement, whitespace runs collapsed"),
                bytes=unavailable(why, "len of the statement (UTF-8)"),
                cte_count=unavailable(why, "the statement's top-level WITH list"),
            )
        settings = Settings(
            **{
                name: self._setting_metric(name)
                for name in RECORDED_SETTINGS
            },
            settings_changed_by_capture=list(self.settings_changed),
        )
        digests = self.sample_digests
        if self.digest_errors:
            stability: Metric = unavailable(
                f"the content digest of {len(self.digest_errors)} execution(s) failed: {self.digest_errors[0]}",
                _STABILITY_SOURCE,
            )
        elif len(digests) >= 2:
            differing = sum(1 for digest in digests if digest != digests[0])
            stability = Metric(
                differing == 0, MEASURED, _STABILITY_SOURCE,
                f"{differing} of {len(digests)} executions answered differently (their content digests differ)"
                if differing else None,
            )
        else:
            stability = unavailable(
                f"only {len(digests)} execution(s) returned rows ({self.reason('execute')}); {_STABILITY_NEEDS_TWO}",
                _STABILITY_SOURCE,
            )
        if self.result_columns:
            results = Results(
                columns=self.result_columns,
                rows=[[_cell_json(cell) for cell in row] for row in self.result_rows],
                content=measure_content(self.result_records),
                status=measured(len(self.result_rows), "the first timed execution (fetchall)", unit="rows"),
                stable_across_samples=stability,
            )
        else:
            results = Results(
                columns=[],
                rows=[],
                content=None,
                status=unavailable(self.reason("execute"), "the first timed execution (fetchall)", unit="rows"),
                stable_across_samples=stability,
            )
        mapping, mapping_status = self._mapping()
        return Profile(
            schema_version=PROFILE_SCHEMA_VERSION,
            captured_at=self.captured_at,
            capture_duration_ms=measured(
                _ms(self.started), "time.perf_counter around capture_profile", unit="ms"
            ),
            tool=Tool(fhir4ds.__version__, PROFILE_VERSION),
            identity=Identity(
                workload=self.identity.to_dict(),
                engine=self._engine(),
                settings=settings,
                sql=sql_identity,
                input_identity=self.input_identity,
                run=RunInfo(
                    repeats=self.repeats,
                    warmup=1 if self.repeats else 0,
                    identity_verification=IDENTITY_VERIFICATION,
                    patient_count=(
                        measured(len(self.patient_ids), "len(patient_ids)", unit="patients")
                        if self.patient_ids
                        else unavailable("no patient_ids were given", "len(patient_ids)", unit="patients")
                    ),
                    parameters=self.parameters,
                    populations=dict(sorted(self.populations.items())),
                    requested_engine=self.engine,
                    execution_prefixes={
                        key: value
                        for key, value in (
                            ("plan", self.plan_prefix), ("profile", PROFILE_PREFIX),
                            ("execute_prepared", self.prepared_prefix), ("deallocate", self.deallocate_prefix),
                        )
                        if value
                    },
                    mode=(
                        MODE_EXECUTE if self.repeats
                        else MODE_PLAN_ONLY if self.plan
                        else MODE_TRANSLATE_ONLY
                    ),
                    prepared_statement=self.plan_name,
                    prepared_statement_cleanup=self.plan_cleanup or (
                        "the plan stage did not run: translate-only capture"
                        if not self.plan
                        else "no statement was prepared"
                    ),
                ),
            ),
            stages=stages,
            inputs=inputs,
            memory=memory,
            operators=operators,
            function_backends=backends,
            catalogs=self.catalogs,
            definitions=mapping.definitions,
            ctes=mapping.ctes,
            mapping_status=mapping_status,
            unattributed_cpu_share=mapping.unattributed_cpu_share,
            sql=self.sql or None,
            results=results,
            limitations=list(LIMITATIONS),
            error=self.failure,
        )

    def _mapping(self) -> tuple[_ctemap.CteMapping, Metric]:
        """CTE rows, definition rows and the unattributed share (plan 5.5), from
        the statement, the plan's CTE nodes and the translator's public
        ``definition_meta``. Without a statement or a plan every figure is
        ``unavailable`` with the reason."""
        translator = getattr(self, "translator", None)
        if not self.sql or translator is None:
            reason = self.reason("generate") if not self.sql else self.reason("translate")
            empty = _ctemap.CteMapping(
                [], [],
                unavailable(reason, _PROFILE_SOURCE, unit="share"),
                unavailable(reason, _PROFILE_SOURCE, unit="ms"),
            )
            return empty, unavailable(reason, "the statement's WITH list and context.definition_meta")
        plan = _operators.plan_ctes(self.doc) if self.doc is not None else []
        total = _operators.total_own_time_ms(self.doc) if self.doc is not None else None
        mapping = _ctemap.map_ctes(
            self.sql, definitions=definition_infos(translator), plan=plan, total_cpu_ms=total,
            no_plan_reason=None if self.doc is not None else self.reason("profile"),
        )
        mapped = sum(1 for d in mapping.definitions if d.attribution_status != "unavailable")
        mapping_status = Metric(
            f"{mapped} of {len(mapping.definitions)} definitions attributed; "
            f"{len(mapping.ctes)} CTEs in the statement",
            MEASURED, "ctemap.map_ctes over the statement and context.definition_meta",
        )
        return mapping, mapping_status

    def _setting_metric(self, name: str) -> Metric:
        value = self.settings_during.get(name)
        if value is None:
            return unavailable(f"the engine reports no setting {name!r}", _SETTINGS_SOURCE)
        return measured(value, _SETTINGS_SOURCE)


def _error_text_summary(failure: FailureInfo) -> str:
    return f"{failure.exception_type}: {failure.message[:300]}"


def _why(reason: str) -> str:
    """The failure text of a stage's ``reason`` without its own "Not measured:" prefix: after the
    ``incomplete: N of M samples;`` prefix it would read as two reasons (PR124-R2-011)."""
    text = reason.strip()
    for prefix in ("Not measured: ", "not measured: "):
        if text.startswith(prefix):
            return text[len(prefix):].strip()
    return text


def _of_samples(
    function: _t.Callable[[list[float]], float], source: str, samples: list[Metric], reason: str
) -> Metric:
    values = [float(sample.value) for sample in samples]
    if not values:
        return unavailable(reason, source, unit="ms")
    return measured(function(values), source, unit="ms")


def _memory_metric(value: int | None, key: str, reason: str) -> Metric:
    if value is None:
        return unavailable(reason or f"the profile JSON carries no {key}", _PROFILE_SOURCE + " " + key, unit="bytes")
    return measured(value, _PROFILE_SOURCE + " " + key, unit="bytes")


def capture_profile(
    connection: duckdb.DuckDBPyConnection,
    *,
    identity: WorkloadIdentity,
    cql_text: str,
    library_loader: LibraryLoader | None = None,
    populations: _t.Mapping[str, str],
    parameters: _t.Mapping[str, object] | None = None,
    patient_ids: _t.Sequence[str] | None = None,
    repeats: int = 5,
    engine: str = ENGINE_AS_IS,
    plan: bool = True,
    input_sources: InputSources | None = None,
) -> Profile:
    """Capture one profile of ``cql_text`` evaluated on ``connection`` (plan 5.2).

    ``identity`` is embedded unchanged (``WorkloadIdentity.to_dict()``); there
    is no default for it (``fhir4ds.workload.identity``). Its ``populations`` and
    ``parameters`` must agree with ``populations`` and ``parameters`` here
    (:func:`verify_identity_arguments`, PR124-R02): a difference is a
    ``CaptureInputError`` before the engine registers. ``library_loader``
    is the workload package's TEXT loader (``(alias, version) -> CQL text or
    None``); includes are parsed inside translation and counted there.
    ``populations`` maps output column labels to definition names. The result
    rows of the first timed execution are kept for the harness's content digest.

    ``repeats=0`` stops after the plan stage; ``plan=False`` (with ``repeats=0``)
    stops after translation (both documented modes, module docstring).
    ``engine="fallback"`` must meet a connection that has not registered yet.

    ``input_sources`` (:class:`InputSources`, PR124-R01) names what only the caller knows: the
    physical relation the statement reads, the terminology table the loader filled, the
    value-set URLs it loaded and the fixture files. The capture computes ``identity.
    input_identity`` from them (``INPUT_IDENTITY_METHOD``); every figure it cannot take is
    ``unavailable`` with the reason. ``None`` leaves them all ``unavailable``.

    One capture at a time per connection (PR124-R05): the capture changes session
    settings, turns profiling on and off and allocates its prepared-statement name
    by a check, then ``PREPARE`` - none of it under a lock. Two captures interleaved on
    ONE connection would see each other's settings and could pick the same name. The
    caller serialises captures on a connection (``threading.Lock``); a connection per
    thread is the DuckDB recommendation anyway.
    """
    if not isinstance(identity, WorkloadIdentity):
        raise CaptureInputError("identity must be a WorkloadIdentity (fhir4ds.workload.identity)")
    if not isinstance(cql_text, str) or not cql_text.strip():
        raise CaptureInputError("cql_text must be a non-empty CQL library text")
    if library_loader is not None and not callable(library_loader):
        raise CaptureInputError("library_loader must be callable (alias, version) -> CQL text or None")
    if not isinstance(populations, _t.Mapping) or not populations:
        raise CaptureInputError("populations must be a non-empty mapping of column label -> definition name")
    bad = sorted(
        repr(label)
        for label, name in populations.items()
        if not isinstance(label, str) or not label or not isinstance(name, str) or not name
    )
    if bad:
        raise CaptureInputError(f"every population needs a label and a definition name (got {bad})")
    if parameters is not None and not isinstance(parameters, _t.Mapping):
        raise CaptureInputError("parameters must be a mapping or None")
    ids = list(patient_ids) if patient_ids else []
    if not all(isinstance(item, str) and item for item in ids):
        raise CaptureInputError("patient_ids must be strings")
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 0:
        raise CaptureInputError("repeats must be an integer >= 0 (0 plans the statement and stops)")
    if engine not in ENGINE_MODES:
        raise CaptureInputError(f"engine must be one of {ENGINE_MODES}; got {engine!r}")
    if not isinstance(plan, bool):
        raise CaptureInputError("plan must be True or False")
    if not plan and repeats != 0:
        raise CaptureInputError("plan=False is the translate-only mode: pass repeats=0 with it")
    verify_identity_arguments(identity, populations, parameters)
    return _Capture(
        connection,
        identity=identity,
        cql_text=cql_text,
        library_loader=library_loader,
        populations=populations,
        parameters=parameters,
        patient_ids=ids,
        repeats=repeats,
        plan=plan,
        engine=engine,
        input_sources=input_sources,
    ).run()
