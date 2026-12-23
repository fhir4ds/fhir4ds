"""The profile artifact of the workload profiler (schema 2).

A profile is a passive, versioned record of ONE evaluation of a CQL library on
one connection (plan FEATURE_WORKLOAD_PROFILER v2, section 5.3). Every number
that could be absent is a :class:`Metric`, which carries its ``status`` and its
``source``; a measurement that was not taken is ``unavailable`` with a reason
and ``None`` as its value, never 0 (INV-3). The constructor refuses the two
wrong combinations (an unavailable metric with a value, a measured one without).

``Profile.from_dict`` refuses a profile of another major schema version, naming
the version it found, and a profile whose ``identity.workload`` contradicts its
``identity.run`` (:func:`identity_contradiction`, PR124-R02). This module imports no DuckDB and no translator (INV-7).
"""

from __future__ import annotations

import json
import typing as _t
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date, datetime
from datetime import time as _time
from decimal import Decimal
from types import UnionType
from typing import get_args, get_origin, get_type_hints

#: A value of a JSON document (a plan document, a ``profile.json``). NOT written recursively
#: (no forward references): ``get_type_hints`` would resolve them into another object, and
#: ``_from_plain`` recognises a JSON-document field by identity with this alias on Python 3.10.
JsonValue = str | int | float | bool | None | list[object] | dict[str, object]
#: A JSON object.
JsonObject = dict[str, JsonValue]

__all__ = [
    "JsonValue",
    "JsonObject",
    "PROFILE_SCHEMA_VERSION",
    "PROFILE_VERSION",
    "MEASURED",
    "UNAVAILABLE",
    "COMPLETE",
    "INCOMPLETE",
    "NOT_RUN",
    "COMPLETIONS",
    "MODE_EXECUTE",
    "MODE_PLAN_ONLY",
    "MODE_TRANSLATE_ONLY",
    "CAPTURE_MODES",
    "ProfileSchemaError",
    "Metric",
    "Profile",
    "identity_contradiction",
    "completion_contradiction",
    "json_text",
    "Identity",
    "EngineFacts",
    "NativeFlags",
    "BundleInfo",
    "Settings",
    "SettingChange",
    "SqlIdentity",
    "RunInfo",
    "Stages",
    "ExecuteStage",
    "Inputs",
    "INPUT_IDENTITY_VERSION",
    "INPUT_IDENTITY_METHOD",
    "INPUT_IDENTITY_ABSENT",
    "INPUT_IDENTITY_NOT_APPLICABLE",
    "NOT_A_SUITE_FIXTURE",
    "InputIdentity",
    "FunctionCatalogs",
    "RelationIdentity",
    "TerminologyIdentity",
    "LibraryIdentity",
    "absent_input_identity",
    "TableSize",
    "PatientScopedSize",
    "Memory",
    "QueryMemory",
    "MemoryTag",
    "MemorySnapshot",
    "OperatorSection",
    "OperatorRow",
    "FamilyRow",
    "RepeatedFilter",
    "FanoutRow",
    "FunctionBackend",
    "ATTRIBUTION_STATUSES",
    "MEASURED_ATTRIBUTION",
    "SHARED_ATTRIBUTION",
    "ESTIMATED_ATTRIBUTION",
    "UNAVAILABLE_ATTRIBUTION",
    "DefinitionRow",
    "CteRow",
    "Results",
    "FailureInfo",
    "Tool",
    "STAGE_OVERLAP_NOTE",
    "TIMING_NOTE",
    "LIMITATIONS",
]

#: Major version of the artifact layout. ``Profile.from_dict`` refuses any other major.
#: 2 (PR124-R02/R03, no schema-1 artifact was released): ``run.identity_verification``,
#: ``run.mode``, the execute stage's completion and ``results.stable_across_samples``.
PROFILE_SCHEMA_VERSION = "2"

#: Version of the profiler that wrote the artifact (``tool.profile_version``).
PROFILE_VERSION = "1.0.0"

#: Attribution statuses of a definition (plan 5.5).
MEASURED_ATTRIBUTION = "measured"
SHARED_ATTRIBUTION = "shared"
ESTIMATED_ATTRIBUTION = "estimated"
UNAVAILABLE_ATTRIBUTION = "unavailable"
ATTRIBUTION_STATUSES = (MEASURED_ATTRIBUTION, SHARED_ATTRIBUTION, ESTIMATED_ATTRIBUTION, UNAVAILABLE_ATTRIBUTION)

#: Completion of the execution stage (PR124-R03): ``complete`` (every requested timed sample
#: returned rows), ``incomplete`` (fewer: the statement failed after the first one), ``not run``
#: (``repeats=0``, a translate-only capture, or a failure before the stage). An ``incomplete``
#: stage keeps its samples and, when there are any, its median/min/max as ``measured`` metrics
#: whose ``reason`` says ``incomplete: N of M samples``; they are not a complete measurement.
COMPLETE = "complete"
INCOMPLETE = "incomplete"
NOT_RUN = "not run"
COMPLETIONS = (COMPLETE, INCOMPLETE, NOT_RUN)

#: What the capture did (``RunInfo.mode``): executed the statement (``repeats`` timed samples
#: after a warm-up), stopped after ``PREPARE`` (``repeats=0``) or stopped after translation.
MODE_EXECUTE = "execute"
MODE_PLAN_ONLY = "plan-only"
MODE_TRANSLATE_ONLY = "translate-only"
CAPTURE_MODES = (MODE_EXECUTE, MODE_PLAN_ONLY, MODE_TRANSLATE_ONLY)

#: Metric statuses: a number is either ``measured`` on this capture or ``unavailable``.
MEASURED = "measured"
UNAVAILABLE = "unavailable"
STATUSES = (MEASURED, UNAVAILABLE)

Number = int | float
MetricValue = int | float | str | bool | None

#: Stored in every artifact and printed with every operator table (plan 5.4).
TIMING_NOTE = (
    "cpu_time and operator timing are summed across worker threads; only shares are comparable"
)

#: Stored beside ``TIMING_NOTE`` on the stage section and printed with the stage table
#: (PR124-R08): the stage figures OVERLAP and are never added, except the prepared split.
STAGE_OVERLAP_NOTE = (
    "plan_ms: a separate PREPARE probe (binding + planning). execute_ms: the statement text "
    "submitted as is, end to end: binding, planning, execution and fetch - so plan_ms and "
    "execute_ms overlap and must not be added. latency_ms / profile_run_ms: the engine's own "
    "figures from EXPLAIN ANALYZE. execute_prepared_ms: EXECUTE of the capture's own prepared "
    "statement (the statement unchanged), after its PREPARE; where it is complete, plan_ms + "
    "execute_prepared_ms is the non-overlapping split of one execution."
)

#: What no profile of this version can say (plan 5.3 / 5.4).
LIMITATIONS = (
    "Per-operator peak memory is not reported by EXPLAIN ANALYZE.",
    "Memory allocated by Python UDFs is not measured; the engine's figures cover DuckDB only.",
    "Rows that pass a retrieve's filters (eligible input) are not counted; the rows a consumer "
    "read from a retrieve's CTE (the cardinality of its CTE_SCAN nodes) is the closest engine figure.",
    "The process high-water mark covers the whole process, not this query.",
    "Optimizer-phase timings are not recorded: the DuckDB 1.5 profile JSON has no key for them, "
    "and the planner and optimizer totals of the 2.0 JSON are not recorded in this version.",
    "A node's inclusive cpu_time is reported by the DuckDB 1.5 JSON only; 2.0 reports own time.",
    "Per-definition wall time is not shown: operator figures are shares of thread-summed time.",
    "The cpu_time outside every 'measured' definition CTE is reported as one unattributed share; "
    "shared retrieve CTEs and helpers lie in it.",
    "On DuckDB 1.5 the plan puts the final projection (the main query) under the LAST CTE node, "
    "so that CTE's cpu figures include it (1.5 % of the statement on the recorded CMS50 plan, an "
    "unknown part of it the final ORDER BY): read them as an upper bound. The attribution status "
    "does not say so, and DuckDB 2.0 does not do this.",
    "A definition's figures are the thread-summed cpu_time of its CTE's plan subtree, a share of "
    "the whole statement's thread-summed time; they are not wall time and do not add up across "
    "definitions that share a CTE.",
    "A definition's figures cover its own CTE's body only: the retrieve CTEs it reads are "
    "separate plan subtrees, reported per CTE and never added to the definition.",
    "An 'estimated' definition (no CTE of its own in the plan) shows the sum over its source "
    "retrieve CTEs: an upper bound of its input cost, not its own cost.",
    "A retrieve CTE's terminology (value set, profile) is not named in this version: the mapping "
    "reads the statement and public definition metadata only.",
    "function_backends.backend is the plan's class by presence in a bundles-only connection: a "
    "native_or_builtin row is a C++ function OR a DuckDB builtin. What RUNS on the engine the profile "
    "ran on is each row's 'execution', decided from three catalogs by NAME (provided_by: a bare DuckDB "
    "connection, the bundles-only connection per bundle, duckdb_functions() on the profiled connection): "
    "DuckDB built-ins stay DuckDB on a fallback engine, and the functions fhir4ds provides run their "
    "Python implementation there. A name several providers share is not resolved by name and says so - except a DuckDB built-in with a registered macro of the same name, which runs the macro - and the "
    "comparison is by name: a Python UDF registered under a DuckDB built-in's name AND function type cannot be "
    "told from the built-in.",
    "A ValueSet that is loaded with no member is recorded as loaded only on the --snapshot path "
    "(the loader reports every URL it loaded); on the --suite path the loaded URLs are read from the "
    "valueset_codes table, so a loaded-empty set cannot be recorded there and is covered only by the "
    "suite fixture digest.",
    "Optimizer and ordering settings (enable_optimizer, which only DuckDB 2.0 reports, "
    "preserve_insertion_order, default_order, default_null_order, disabled_optimizers) and "
    "expression depth are not recorded; only TimeZone is, among the settings that change what a "
    "statement computes rather than how it is executed.",
    "Captures must run one at a time on a connection: two interleaved captures would read each "
    "other's session settings and could allocate the same prepared-statement name. The caller "
    "serialises them; nothing in the capture does.",
)


class ProfileSchemaError(ValueError):
    """A profile document is not a profile of the schema this package reads."""


@dataclass(frozen=True)
class Metric:
    """One number with its provenance.

    ``status`` is ``measured`` (taken from ``source`` on this capture) or
    ``unavailable`` (``value`` is None and ``reason`` says why). There is no
    third status: a number nobody measured is ``unavailable``. ``unit`` names the unit when the field name does not (``ms``, ``bytes``).
    """

    value: MetricValue
    status: str
    source: str
    reason: str | None = None
    unit: str | None = None

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ProfileSchemaError(f"metric status {self.status!r} is not one of {STATUSES}")
        if not self.source:
            raise ProfileSchemaError("a metric names its source")
        if self.status == UNAVAILABLE:
            if self.value is not None:
                raise ProfileSchemaError(
                    f"an unavailable metric carries no value (got {self.value!r}); a missing "
                    "measurement is never 0"
                )
            if not self.reason:
                raise ProfileSchemaError("an unavailable metric names the reason")
        elif self.value is None:
            raise ProfileSchemaError(f"a {self.status} metric has a value (source {self.source!r})")
        if self.value is not None and not isinstance(self.value, (int, float, str, bool)):
            raise ProfileSchemaError(f"metric value {self.value!r} is not a number, text or flag")


    def to_dict(self) -> JsonObject:
        return {"value": self.value, "status": self.status, "source": self.source, "reason": self.reason, "unit": self.unit}

    @classmethod
    def from_dict(cls, data: object, where: str = "metric") -> Metric:
        if not isinstance(data, dict):
            raise ProfileSchemaError(f"{where}: expected a metric object, got {type(data).__name__}")
        allowed = ("value", "status", "source", "reason", "unit")
        unknown = sorted(set(data) - set(allowed))
        if unknown:
            raise ProfileSchemaError(f"{where}: unknown metric field(s) {unknown}")
        missing = [name for name in ("value", "status", "source") if name not in data]
        if missing:
            raise ProfileSchemaError(f"{where}: metric field(s) {missing} missing")
        return cls(
            value=data["value"],
            status=data["status"],
            source=data["source"],
            reason=data.get("reason"),
            unit=data.get("unit"),
        )


def unavailable(reason: str, source: str, *, unit: str | None = None) -> Metric:
    return Metric(None, UNAVAILABLE, source, reason, unit)


def measured(value: Number | str | bool, source: str, *, unit: str | None = None) -> Metric:
    return Metric(value, MEASURED, source, None, unit)


class _Record:
    """Base of the frozen dataclasses of the artifact: ``to_dict`` / ``from_dict``."""

    __slots__ = ()

    def to_dict(self) -> JsonObject:
        return {f.name: _to_plain(getattr(self, f.name)) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: object, where: str | None = None) -> _t.Self:
        if where is None:
            where = cls.__name__
        if not isinstance(data, dict):
            raise ProfileSchemaError(f"{where}: expected an object, got {type(data).__name__}")
        hints = _hints(cls)
        names = [f.name for f in fields(cls)]
        unknown = sorted(set(data) - set(names))
        if unknown:
            raise ProfileSchemaError(f"{where}: unknown field(s) {unknown}")
        missing = [n for n in names if n not in data]
        if missing:
            raise ProfileSchemaError(f"{where}: missing field(s) {missing}")
        return cls(**{n: _from_plain(hints[n], data[n], f"{where}.{n}") for n in names})


def _to_plain(value: object) -> JsonValue:
    if isinstance(value, (Metric, _Record)):
        return value.to_dict()
    if isinstance(value, dict):
        return {str(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, (datetime, date, _time, Decimal)):
        raise ProfileSchemaError(f"a profile value is not JSON text: {value!r}")
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    return value


def _from_plain(hint: object, value: object, where: str) -> object:
    if hint is JsonValue:  # a JSON document field: read as it is
        return value
    origin = get_origin(hint)
    if origin in (_t.Union, UnionType):
        args = [a for a in get_args(hint) if a is not type(None)]
        if value is None:
            return None
        if len(args) != 1:
            raise ProfileSchemaError(f"{where}: cannot read a value for {hint}")
        return _from_plain(args[0], value, where)
    if origin in (list, tuple):
        if not isinstance(value, list):
            raise ProfileSchemaError(f"{where}: expected a list, got {type(value).__name__}")
        item: object = get_args(hint)[0] if get_args(hint) else JsonValue
        return [_from_plain(item, v, f"{where}[{i}]") for i, v in enumerate(value)]
    if origin is dict or hint is dict:
        if not isinstance(value, dict):
            raise ProfileSchemaError(f"{where}: expected an object, got {type(value).__name__}")
        args = get_args(hint)
        item = args[1] if len(args) == 2 else JsonValue
        return {str(key): _from_plain(item, inner, f"{where}.{key}") for key, inner in value.items()}
    if isinstance(hint, type) and issubclass(hint, (Metric, _Record)):
        return hint.from_dict(value, where)
    if hint is None:
        return value
    if hint is bool:
        ok = isinstance(value, bool)
    elif hint is int:
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif hint is float:
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif hint is str:
        ok = isinstance(value, str)
    else:
        raise ProfileSchemaError(f"{where}: unsupported annotation {hint!r}")
    if not ok:
        raise ProfileSchemaError(f"{where}: expected {hint.__name__}, got {type(value).__name__}")
    return float(value) if hint is float else value


_HINTS: dict[type, dict[str, object]] = {}


def _hints(cls: type) -> dict[str, object]:
    if cls not in _HINTS:
        _HINTS[cls] = get_type_hints(cls)
    return _HINTS[cls]


# ---------------------------------------------------------------------------
# Parts (plan 5.3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Tool(_Record):
    fhir4ds_version: str
    profile_version: str


@dataclass(frozen=True)
class FailureInfo(_Record):
    """The statement failed at ``stage``; every later stage is ``unavailable``."""

    stage: str
    exception_type: str
    message: str


@dataclass(frozen=True)
class NativeFlags(_Record):
    """What ``fhir4ds.register`` returned: which engines went native."""

    fhirpath_cpp: bool
    cql_cpp: bool


@dataclass(frozen=True)
class BundleInfo(_Record):
    """The bundled binary for the running DuckDB: ``slot`` is its filename
    (``cql.duckdb156_extension``), ``sha256`` of the file in the installed package."""

    slot: Metric
    sha256: Metric


@dataclass(frozen=True)
class EngineFacts(_Record):
    duckdb_version: str
    platform: str
    mode: str
    native: NativeFlags
    extensions_loaded: list[str]
    bundles: dict[str, BundleInfo]
    python_preferred_functions: list[str]


@dataclass(frozen=True)
class SettingChange(_Record):
    """A setting the capture changed (plan 5.2 step 3): ``prior_to`` is the value the
    connection held before, ``set_to`` what the capture gave it and ``restored_to`` what the
    connection holds again afterwards (the prior value, or why restoring it failed)."""

    name: str
    set_to: str
    restored_to: str
    prior_to: str


@dataclass(frozen=True)
class Settings(_Record):
    threads: Metric
    memory_limit: Metric
    temp_directory: Metric
    scalar_subquery_error_on_multiple_rows: Metric
    #: PR124-R2-008: the session ``TimeZone`` setting, as DuckDB spells it (it renders
    #: ``CURRENT_TIMESTAMP``); compared as a cost-comparability setting.
    TimeZone: Metric
    settings_changed_by_capture: list[SettingChange]


@dataclass(frozen=True)
class SqlIdentity(_Record):
    """``raw_sha256`` of the statement as executed; ``normalized_sha256`` of the
    same text with every run of whitespace collapsed to one space; ``bytes`` of
    the statement; ``cte_count`` of its top-level ``WITH`` list. All four are
    ``unavailable`` when no statement was produced."""

    raw_sha256: Metric
    normalized_sha256: Metric
    bytes: Metric
    cte_count: Metric


@dataclass(frozen=True)
class RunInfo(_Record):
    repeats: int
    warmup: int
    patient_count: Metric
    parameters: JsonObject | None
    populations: dict[str, str]
    requested_engine: str
    execution_prefixes: dict[str, str]
    #: What the capture did: ``execute``, ``plan-only`` or ``translate-only`` (:data:`CAPTURE_MODES`).
    mode: str
    #: What the capture verified against its arguments and what stays the caller's word
    #: (PR124-R02); ``capture.IDENTITY_VERIFICATION``.
    identity_verification: str
    #: Name of the prepared statement the plan stage created (empty when it did not
    #: plan); ``prepared_statement_cleanup`` says it was deallocated, or why not.
    prepared_statement: str
    prepared_statement_cleanup: str

    def __post_init__(self) -> None:
        if self.mode not in CAPTURE_MODES:
            raise ProfileSchemaError(f"run.mode {self.mode!r} is not one of {CAPTURE_MODES}")


#: Layout version of the ``identity.input_identity`` block (PR124-R01), independent of the
#: schema major: it changes when a field's meaning or digest recipe changes.
INPUT_IDENTITY_VERSION = "2"  # 2: the relation digest is multiplicity-sensitive (PR124-R2-001)

#: How every digest of ``identity.input_identity`` is built (stored in the artifact with it).
INPUT_IDENTITY_METHOD = (
    "Taken once per capture, after the engine registered and BEFORE the library was parsed, so "
    "each figure describes the inputs as the statement then read them. source_relation.content_sha256: "
    "sha256 (fingerprint v2) of the row count, the column names and three order-insensitive "
    "aggregates of the relation the CLI named - sum(hash(row)::HUGEINT), which keeps every row's "
    "multiplicity, bit_xor(hash(row)) and count(DISTINCT hash(row)) (DuckDB 1.5.6 and 2.0.1); a "
    "64-bit row hash per column is a fingerprint, not a cryptographic content hash. terminology.content_sha256: "
    "sha256 over the value-set URLs in sorted order, each with its member count and the "
    "order-insensitive bit_xor(hash(system, code)) of its DISTINCT members as loaded in the "
    "terminology table; a URL loaded with no member is a line of its own; the table stores no "
    "code version. patient_scope: sha256 of the sorted patient ids, newline-separated. libraries: "
    "the main text at capture entry (its alias and version are the parsed library's own) and each "
    "text the library loader returned during translation "
    "(the first text per alias is the one that ran). fixture: sha256 over name and sha256 of every "
    "fixture file the CLI handed the capture, sorted."
)

#: Reason of every field of an ``input_identity`` block an artifact does not carry: the
#: artifact was written before the block existed, so its inputs are UNVERIFIED (never equal).
INPUT_IDENTITY_ABSENT = (
    "not recorded: the artifact was written before identity.input_identity existed, so its "
    "inputs are unverified"
)


#: Why ``input_identity.fixture`` is ``unavailable`` for a capture that was given no fixture
#: file: a ``--snapshot`` capture reads a database file (its content is ``source_relation``).
#: This reason says the input does not EXIST for the capture, so two profiles ``unavailable``
#: for it are not unverified (``compare``, :data:`INPUT_IDENTITY_NOT_APPLICABLE`).
NOT_A_SUITE_FIXTURE = (
    "not a suite fixture: the capture was given no fixture file (a --snapshot capture reads a "
    "database file, whose content is source_relation)"
)
INPUT_IDENTITY_NOT_APPLICABLE = frozenset({NOT_A_SUITE_FIXTURE})


@dataclass(frozen=True)
class RelationIdentity(_Record):
    """The physical relation the statement read (PR124-R01). ``relation`` is its resolved
    ``catalog.schema.name`` and whether it is a table or a view; ``row_count`` its rows;
    ``content_sha256`` the digest of :data:`INPUT_IDENTITY_METHOD`. All three are ``unavailable``
    with the reason when none was given or the fingerprint could not be computed."""

    relation: Metric
    row_count: Metric
    content_sha256: Metric


@dataclass(frozen=True)
class TerminologyIdentity(_Record):
    """The terminology CONTENT loaded for the capture (PR124-R01): ``table`` the relation the
    loader filled, ``value_set_count`` the URLs in the digest (loaded-empty ones included),
    ``member_count`` the DISTINCT (URL, system, code) rows, ``content_sha256`` the digest."""

    table: Metric
    value_set_count: Metric
    member_count: Metric
    content_sha256: Metric


@dataclass(frozen=True)
class LibraryIdentity(_Record):
    """One library text: ``alias`` and ``version`` as the loader was asked for them (the main
    library: its own identifier and version), ``sha256`` of the text that was used."""

    alias: str
    version: str | None
    sha256: Metric


@dataclass(frozen=True)
class InputIdentity(_Record):
    """What ACTUALLY ran, beyond the caller-attested ``workload`` envelope (PR124-R01): the
    physical source relation, the loaded terminology content, the patient scope, the library
    texts and the fixture files. ``version`` is :data:`INPUT_IDENTITY_VERSION`; ``method`` the
    digest recipe. Every value is a ``Metric``."""

    version: str
    method: str
    source_relation: RelationIdentity
    terminology: TerminologyIdentity
    patient_scope: Metric
    libraries: list[LibraryIdentity]
    fixture: Metric


def absent_input_identity() -> InputIdentity:
    """The block of an artifact written before the block existed: every value ``unavailable``
    with :data:`INPUT_IDENTITY_ABSENT`."""
    why = INPUT_IDENTITY_ABSENT
    return InputIdentity(
        version=INPUT_IDENTITY_VERSION,
        method=INPUT_IDENTITY_METHOD,
        source_relation=RelationIdentity(
            unavailable(why, "none: the artifact predates the block"),
            unavailable(why, "none: the artifact predates the block"),
            unavailable(why, "none: the artifact predates the block"),
        ),
        terminology=TerminologyIdentity(
            unavailable(why, "none: the artifact predates the block"),
            unavailable(why, "none: the artifact predates the block"),
            unavailable(why, "none: the artifact predates the block"),
            unavailable(why, "none: the artifact predates the block"),
        ),
        patient_scope=unavailable(why, "none: the artifact predates the block"),
        libraries=[],
        fixture=unavailable(why, "none: the artifact predates the block"),
    )


@dataclass(frozen=True)
class Identity(_Record):
    workload: JsonObject
    engine: EngineFacts
    settings: Settings
    sql: SqlIdentity
    run: RunInfo
    #: What actually ran (PR124-R01, :class:`InputIdentity`). Absent in an artifact written
    #: before the block existed: :func:`from_dict` then fills :func:`absent_input_identity`.
    input_identity: InputIdentity = field(default_factory=absent_input_identity)

    @classmethod
    def from_dict(cls, data: object, where: str | None = None) -> _t.Self:
        if isinstance(data, dict) and "input_identity" not in data:
            data = {**data, "input_identity": absent_input_identity().to_dict()}
        return super().from_dict(data, where)


@dataclass(frozen=True)
class ExecuteStage(_Record):
    """The timed executions. ``samples_requested`` / ``samples_completed`` count them and
    ``completion`` (:data:`COMPLETIONS`) says whether the set is whole (PR124-R03): after a
    failure the completed samples stay, and ``median`` / ``min`` / ``max`` over them carry
    ``incomplete: N of M samples`` in their ``reason``."""

    samples: list[Metric]
    median: Metric
    min: Metric
    max: Metric
    first_run_ms: Metric
    samples_requested: Metric
    samples_completed: Metric
    completion: str

    def __post_init__(self) -> None:
        if self.completion not in COMPLETIONS:
            raise ProfileSchemaError(f"execute_ms.completion {self.completion!r} is not one of {COMPLETIONS}")


@dataclass(frozen=True)
class Stages(_Record):
    parse_ms: Metric
    prepare_metadata_ms: Metric
    generate_sql_ms: Metric
    translate_ms: Metric
    plan_ms: Metric
    execute_ms: ExecuteStage
    #: PR124-R08: the same sample structure over ``EXECUTE <the capture's prepared statement>``.
    execute_prepared_ms: ExecuteStage
    profile_run_ms: Metric
    latency_ms: Metric
    noise_band_ms: Metric
    #: :data:`STAGE_OVERLAP_NOTE`, printed with the stage table.
    overlap_note: str


@dataclass(frozen=True)
class TableSize(_Record):
    name: str
    rows: Metric


@dataclass(frozen=True)
class PatientScopedSize(_Record):
    table: str
    resource_type: str
    rows: Metric
    patients: Metric


@dataclass(frozen=True)
class Inputs(_Record):
    tables: list[TableSize]
    patient_scoped: list[PatientScopedSize]
    rows_scanned_engine: Metric
    eligible_rows: Metric


@dataclass(frozen=True)
class QueryMemory(_Record):
    peak_buffer_bytes: Metric
    peak_temp_dir_bytes: Metric
    total_allocated_bytes: Metric
    source: str


@dataclass(frozen=True)
class MemoryTag(_Record):
    """One ``duckdb_memory()`` tag read AFTER the run (a snapshot, not a peak)."""

    tag: str
    bytes: Metric
    temporary_storage_bytes: Metric


@dataclass(frozen=True)
class MemorySnapshot(_Record):
    """``duckdb_memory()`` read AFTER the run: a snapshot by tag, not a peak."""

    tags: list[MemoryTag]
    status: Metric


@dataclass(frozen=True)
class Memory(_Record):
    query: QueryMemory
    duckdb_memory_after: MemorySnapshot
    process_hwm_bytes: Metric
    process_hwm_scope: str


@dataclass(frozen=True)
class OperatorRow(_Record):
    """One plan node. ``cpu_ms`` is the node's thread-summed cpu INCLUDING its
    children (DuckDB 1.5 ``cpu_time``); ``exclusive_ms`` is the node's OWN
    thread time (``operator_timing`` / ``timing``), the figure shares are taken of."""

    name: str
    type: str
    family: str
    depth: int
    cardinality: Metric
    rows_scanned: Metric
    cpu_ms: Metric
    exclusive_ms: Metric
    extra_info: str


@dataclass(frozen=True)
class FamilyRow(_Record):
    family: str
    cpu_share: Metric
    timing_share: Metric
    thread_ms: Metric
    nodes: Metric


@dataclass(frozen=True)
class RepeatedFilter(_Record):
    expression: str
    count: Metric


@dataclass(frozen=True)
class FanoutRow(_Record):
    name: str
    type: str
    cardinality: Metric
    children_cardinality_sum: Metric
    ratio: Metric
    extra_info: str


@dataclass(frozen=True)
class OperatorSection(_Record):
    """``shape`` is ``duckdb-1.5``, ``duckdb-2.0`` or None when no profile was
    taken (``node_count`` then carries the reason)."""

    shape: str | None
    families: list[FamilyRow]
    top: list[OperatorRow]
    repeated_filters: list[RepeatedFilter]
    fanout: list[FanoutRow]
    node_count: Metric
    timing_note: str


@dataclass(frozen=True)
class FunctionBackend(_Record):
    """``backend`` is ``python_only``, ``python_preferred`` or ``native_or_builtin``
    (plan 5.5), by presence in a bundles-only connection. ``provided_by`` (PR124-R06) is the
    sorted set among ``duckdb_builtin``, ``native_extension``, ``registered_macro``,
    ``python_udf`` that provide the NAME (three catalogs compared by name); ``execution`` a
    ``Metric`` whose value is the labelled statement of what runs on the engine the profile
    ran on, or ``unavailable`` with the reason when a catalog needed for it could not be
    read. ``occurrences_in_plan`` counts textual occurrences in the statement: an estimate,
    not a call count."""

    name: str
    backend: str
    source: str
    function_type: str | None
    occurrences_in_plan: Metric
    provided_by: list[str]
    execution: Metric


@dataclass(frozen=True)
class FunctionCatalogs(_Record):
    """The catalogs ``function_backends`` was classified against (PR124-R06). ``bare_read_ms``
    is the wall time of the bare catalog read: one fresh in-memory ``duckdb.connect()`` per
    capture, read once and closed (``unavailable`` when it could not be read, with the
    reason). The name counts say how large each catalog was."""

    bare_read_ms: Metric
    bare_names: Metric
    bundle_names: Metric
    profiled_names: Metric


@dataclass(frozen=True)
class DefinitionRow(_Record):
    """One CQL define and how its cost can be attributed (plan 5.5).

    ``attribution_status`` is one of :data:`ATTRIBUTION_STATUSES`; ``reason``
    says how it was decided. ``cpu_ms`` / ``cpu_share`` are the thread-summed
    cpu_time of the definition's CTE subtree and its share of the statement's
    (never wall time, INV-4); ``rows`` what the ``CTE_SCAN`` nodes that read the
    CTE reported (rows a consumer read; the ``CTE`` node itself reports 0 on
    both engines); ``bytes`` the
    length of its CTE's text. An ``estimated`` row carries the SUM over its
    source retrieve CTEs (an upper bound of its input cost); an ``unavailable``
    row carries ``bytes`` and consumers only when its CTE is in the statement.
    """

    name: str
    shape: str | None
    cql_type: str | None
    has_resource: bool | None
    source_resource_ctes: list[str]
    referenced_definitions: list[str]
    ctes: list[str]
    consumers: list[str]
    attribution_status: str
    reason: str
    cpu_ms: Metric
    cpu_share: Metric
    rows: Metric
    bytes: Metric


@dataclass(frozen=True)
class CteRow(_Record):
    """One CTE of the statement's ``WITH`` list: ``sql[start:end]`` is its text,
    ``kind`` is ``definition``, ``retrieve`` or ``helper``; ``consumers`` the
    CTEs (or ``MAIN_QUERY``) whose text references it. ``plan_node`` is None
    when no plan was taken. The figures are the plan CTE node's subtree;
    ``rows`` the cardinality of the ``CTE_SCAN`` nodes that read it (the
    ``CTE`` node itself reports 0 on DuckDB 1.5.6 and 2.0.1)."""

    name: str
    kind: str
    start: int
    end: int
    bytes: Metric
    plan_node: bool | None
    consumers: list[str]
    cpu_ms: Metric
    cpu_share: Metric
    rows: Metric


@dataclass(frozen=True)
class Results(_Record):
    """The rows of the first timed execution. ``rows[i][j]`` is the JSON text of a
    cell (``null`` for SQL NULL); ``content`` is the harness's digest of them.
    ``stable_across_samples`` (PR124-R03) is ``measured`` true/false when at least two
    executions returned rows (the warm-up run and every completed timed sample): whether
    their content digests are all equal. Rows are stored once; every execution is digested."""

    columns: list[str]
    rows: list[list[str]]
    content: JsonObject | None
    status: Metric
    stable_across_samples: Metric


@dataclass(frozen=True)
class Profile(_Record):
    schema_version: str
    captured_at: str
    capture_duration_ms: Metric
    tool: Tool
    identity: Identity
    stages: Stages
    inputs: Inputs
    memory: Memory
    operators: OperatorSection
    function_backends: list[FunctionBackend]
    catalogs: FunctionCatalogs
    definitions: list[DefinitionRow]
    ctes: list[CteRow]
    mapping_status: Metric
    unattributed_cpu_share: Metric
    sql: str | None
    results: Results
    limitations: list[str]
    error: FailureInfo | None

    def __post_init__(self) -> None:
        major = self.schema_version.split(".")[0]
        if major != PROFILE_SCHEMA_VERSION:
            raise self._refused(self.schema_version)
        contradiction = identity_contradiction(self.identity.workload, self.identity.run)
        if contradiction is not None:
            raise ProfileSchemaError(f"the profile contradicts itself: {contradiction}")
        # PR124-R2-004: the completion labels are recomputed, not trusted (``_build`` derives
        # them from the same counts; a loaded artifact is only believed once they agree).
        for name, stage in (("execute_ms", self.stages.execute_ms), ("execute_prepared_ms", self.stages.execute_prepared_ms)):
            stage_contradiction = completion_contradiction(stage, self.error)
            if stage_contradiction is not None:
                raise ProfileSchemaError(f"the profile contradicts itself: {name}.completion {stage_contradiction}")

    @classmethod
    def from_dict(cls, data: object, where: str = "profile") -> _t.Self:
        if not isinstance(data, dict):
            raise ProfileSchemaError(f"{where}: expected an object, got {type(data).__name__}")
        version = data.get("schema_version")
        if not isinstance(version, str) or not version:
            raise ProfileSchemaError(
                f"{where}: 'schema_version' is missing or not a version string"
            )
        if version.split(".")[0] != PROFILE_SCHEMA_VERSION:
            raise cls._refused(version)
        return super().from_dict(data, where)

    @staticmethod
    def _refused(version: str) -> ProfileSchemaError:
        return ProfileSchemaError(
            f"the profile carries schema version {version!r}; this fhir4ds reads major version "
            f"{PROFILE_SCHEMA_VERSION!r} only — upgrade fhir4ds to read it"
        )

    def to_dict(self) -> JsonObject:
        out = super().to_dict()
        return dict(sorted(out.items()))

    def iter_metrics(self) -> _t.Iterator[tuple[str, Metric]]:
        """Every metric in the artifact with its path (``stages.execute_ms.samples[0]``)."""
        yield from _iter_metrics(self, "")


def _iter_metrics(node: object, path: str) -> _t.Iterator[tuple[str, Metric]]:
    if isinstance(node, Metric):
        yield path, node
    elif isinstance(node, _Record):
        for f in fields(node):
            name = f"{path}.{f.name}" if path else f.name
            yield from _iter_metrics(getattr(node, f.name), name)
    elif isinstance(node, dict):
        for key in node:
            yield from _iter_metrics(node[key], f"{path}.{key}")
    elif isinstance(node, (list, tuple)):
        for i, item in enumerate(node):
            yield from _iter_metrics(item, f"{path}[{i}]")


def completion_contradiction(stage: ExecuteStage, error: FailureInfo | None) -> str | None:
    """PR124-R2-004: why the ``completion`` label of a stage (``execute_ms`` or
    ``execute_prepared_ms``) contradicts the figures beside it; ``None`` when they agree.
    ``complete`` requires ``samples_completed == samples_requested``, as many ``samples`` as
    completed executions, both counts taken, and no capture ``error`` that would have stopped
    the stage. (A failure recorded at ``profile`` - ``EXPLAIN ANALYZE``, after both stages ran -
    stops neither; the capture is still refused as failed, by the ``error`` itself.)
    ``not_run`` and
    ``incomplete`` are not second-guessed: a label that claims less is never read as a
    measurement (:func:`fhir4ds.profile.compare.not_comparable_reason`)."""
    if stage.completion != COMPLETE:
        return None
    if error is not None and error.stage != "profile":
        return f"is {COMPLETE!r} while the capture records an error at {error.stage}"
    requested, completed = stage.samples_requested, stage.samples_completed
    if requested.status != MEASURED or completed.status != MEASURED:
        return f"is {COMPLETE!r} while its sample counts are not taken ({requested.status}, {completed.status})"
    assert requested.value is not None and completed.value is not None  # narrowed by status
    if requested.value != completed.value:
        return f"is {COMPLETE!r} while {completed.value} of {requested.value} samples were completed"
    if len(stage.samples) != completed.value:
        return f"is {COMPLETE!r} while it carries {len(stage.samples)} samples for {completed.value} completed"
    return None


def identity_contradiction(workload: JsonObject, run: RunInfo) -> str | None:
    """PR124-R02: ``identity.workload`` (the workload the artifact CLAIMS) against
    ``identity.run`` (what the capture actually executed). ``None`` when they agree,
    else a sentence naming the label or parameter, the claimed value and the executed
    one. A population label must be in both with ONE definition name; the parameter sets
    must be equal as JSON (an empty set and none are equal). ``Profile`` refuses such an
    artifact when it is built (so also when loaded) and ``compare`` refuses it by name:
    a contradictory artifact can never yield a performance comparison."""
    claimed: object = workload.get("populations")
    executed = run.populations
    if not isinstance(claimed, dict) or not claimed:
        return (
            f"identity.workload.populations names no population while identity.run.populations "
            f"evaluates {json_text(executed)}"
        )
    for label, name in sorted(executed.items()):
        names = claimed.get(label)
        # a loaded artifact holds a list; an identity built in Python may still hold a tuple
        if not isinstance(names, (list, tuple)):
            return (
                f"population {label!r}: identity.run.populations evaluates {name!r}, which "
                f"identity.workload.populations does not name ({json_text(claimed)})"
            )
        if list(names) != [name]:
            return (
                f"population {label!r}: identity.workload.populations says {json_text(names)}, "
                f"identity.run.populations evaluates {name!r}"
            )
    for label in sorted(set(claimed) - set(executed)):
        return (
            f"population {label!r}: identity.workload.populations says {json_text(claimed[label])}, "
            "which identity.run.populations does not evaluate"
        )
    if _canonical(workload.get("parameters")) != _canonical(run.parameters):
        return (
            f"parameters: identity.workload.parameters says {json_text(workload.get('parameters'))}, "
            f"identity.run.parameters is {json_text(run.parameters)}"
        )
    return None


def _canonical(value: object) -> str:
    return json.dumps(value if value else None, sort_keys=True, default=str)


def json_text(value: object) -> str:
    """A JSON value as canonical text (an identity field in an error message)."""
    return json.dumps(value, sort_keys=True, default=str)


def record_fields(cls: type) -> tuple[str, ...]:
    """Field names of a ``_Record`` class (for tests that walk the schema)."""
    assert is_dataclass(cls)
    return tuple(f.name for f in fields(cls))
