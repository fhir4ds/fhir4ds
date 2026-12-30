"""Compare two profiles: equivalence first, cost differences second (plan 5.6).

Pure analysis (INV-7): this module imports neither DuckDB nor the translator.
Two things it needs live in packages that do, so they are passed in (one
comparator, no copy; nothing here re-implements them):

* ``classify``: ``fhir4ds.dqm.tests.conformance.content_digest.classify``,
  the plan's comparator. That FILE imports the standard library only, but
  ``fhir4ds.dqm``'s package ``__init__`` imports the engine and the
  translator, so importing the module here would break INV-7.
* ``verify_field``: ``WorkloadIdentity.verify_identity`` restricted to one
  field (``fhir4ds.workload``'s ``__init__`` imports DuckDB the same way).

:fhir4ds.profile.bindings: hands both to the command line and the tests.

Rules, each held by a test:

1. **Refuse** (exit 2, no cost computed) when the identity check fails on
   ``snapshot``, ``contract_hash``, ``terminology``, ``populations`` or
   ``parameters`` (INV-5). A profile of another schema MAJOR version never
   reaches this module: ``Profile.from_dict`` refuses it, naming the version,
   and the command line exits 2 on that.
2. **Warn** (listed in ``warnings``; the comparison continues) on any identity
   difference that is not a refusal (``workload_id``, ``workload_version``:
   ``WARNED_IDENTITY_FIELDS``) and on any engine or setting difference: DuckDB
   version, native flags, bundles, fhir4ds version, threads, memory limit,
   temp directory. A threads or memory-limit
   difference also labels the timing table "settings differ".
2b. **Refuse on the inputs that ran** (PR124-R01 part 2): a difference in any
    ``identity.input_identity`` field (:data:`INPUT_IDENTITY_FIELDS`: the source relation's
    content digest, the terminology digest, the patient scope, each library text by alias, the
    fixture digest) is exit 2 with one refusal per field naming both sides, whatever the
    results are - the check is independent of result coincidence. A field nobody took on
    either side (or a whole block absent from an older artifact) does not refuse: it is an
    ``input_warnings`` entry and the comparison is "inputs unverified"
    (``Comparison.inputs_unverified``). Two ``unavailable`` for a reason that says the input
    does not exist for the capture (a snapshot has no suite fixture) are not unverified.
    What is compared is the CONTENT: the relation's name (table or view) is shown but not
    compared, rows and ValueSets may come in any order.
3. **Equivalence first** (INV-6): ``classify(before.results.content,
   after.results.content)``. ``same`` / ``order`` = results equivalent (order
   named); ``content`` = results differ, the moved columns and cells are
   listed, ``costs`` is ``None`` ("not comparable") and the exit code is 1;
   ``missing`` = exit 1 and no costs either.
   Before any of that (PR124-R03) each profile must be a COMPLETE, successful,
   executed capture: a capture ``error``, an execute stage that is not
   ``complete``, a result that changed across the executions, or a ``plan-only`` /
   ``translate-only`` profile is "not comparable" - the statement names the profile,
   the failed stage or the mode - exit 1, no equivalence, no cost table.
4. **Cost differences** only when the results are equivalent: stage medians
   with deltas (``within noise`` when the absolute delta is not above
   ``noise_band_ms``; ``no noise band`` when neither profile has one, so no
   delta is ever called within noise without a band to compare it with),
   family shares, top operators by change, CTE bytes and
   cpu share per definition with its attribution status on each side, CTEs
   added or removed, function occurrence counts. No function name is special
   to the logic (INV-9).

Every number of the result is a ``Metric`` with its status and source; the
exit code, the names and the equivalence class are structure.
"""

from __future__ import annotations

import dataclasses
import json
import typing as _t
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from .report import Table, figure, md_cell
from .schema import (
    COMPLETE,
    INPUT_IDENTITY_NOT_APPLICABLE,
    MEASURED,
    MODE_EXECUTE,
    PROFILE_SCHEMA_VERSION,
    UNAVAILABLE,
    FamilyRow,
    Metric,
    Profile,
    identity_contradiction,
    unavailable,
)

__all__ = [
    "COMPARE_SCHEMA_VERSION",
    "COMPARE_JSON_NAME",
    "COMPARE_MARKDOWN_NAME",
    "EXIT_OK",
    "EXIT_NOT_EQUIVALENT",
    "EXIT_REFUSED",
    "REFUSED_FIELDS",
    "WARNED_IDENTITY_FIELDS",
    "INPUT_IDENTITY_FIELDS",
    "INPUTS_UNVERIFIED",
    "Classifier",
    "FieldVerifier",
    "Difference",
    "Refusal",
    "MovedColumn",
    "MovedCell",
    "Equivalence",
    "not_comparable_reason",
    "StageDelta",
    "ShareDelta",
    "OperatorDelta",
    "FunctionDelta",
    "DefinitionDelta",
    "Costs",
    "Comparison",
    "compare_profiles",
    "result_to_dict",
    "render_markdown",
]

#: 2 (PR124-R03): ``not_comparable``; no schema-1 comparison document was released.
COMPARE_SCHEMA_VERSION = "2"
COMPARE_JSON_NAME = "compare.json"
COMPARE_MARKDOWN_NAME = "compare.md"

EXIT_OK = 0
EXIT_NOT_EQUIVALENT = 1
EXIT_REFUSED = 2

#: The identity fields two profiles must share (plan 5.6 step 1).
REFUSED_FIELDS = ("snapshot", "contract_hash", "terminology", "populations", "parameters")

#: The ``identity.input_identity`` fields two profiles must agree on (PR124-R01 part 2): what
#: ACTUALLY ran, beyond the caller-attested envelope. A DIFFERENCE refuses; a field nobody
#: could take is a warning and the comparison is "inputs unverified".
INPUT_IDENTITY_FIELDS = ("source_relation", "terminology", "patient_scope", "libraries", "fixture")

WITHIN_NOISE = "within noise"
ABOVE_NOISE = "above noise"
#: No band on either profile: the delta is shown, but nothing is judged about noise.
NO_NOISE_BAND = "no noise band"
NOT_COMPARED = "not compared"
NOT_COMPARABLE = "not comparable"
ABSENT = "not in this profile"
SETTINGS_DIFFER = "settings differ"
#: What a warning bears on (PR124-R07, ``Difference.kind``): ``COST`` differences change the
#: conditions the timings were taken under and label the timing table ``settings differ``;
#: ``INFORMATIONAL`` ones do not; ``""``: a workload-name or input-identity warning.
COST = "cost_comparability"
INFORMATIONAL = "informational"
#: Setting fields whose change makes the timings not comparable under the same conditions
#: (every other recorded setting is informational).
COST_SETTINGS: frozenset[str] = frozenset({"threads", "memory_limit", "temp_directory", "scalar_subquery_error_on_multiple_rows", "TimeZone"})
#: Run fields compared as written in the artifact (``repeats`` / ``warmup`` are structural ints).
COST_RUN_FIELDS: tuple[str, ...] = ("repeats", "warmup")
INFORMATIONAL_RUN_FIELDS: tuple[str, ...] = ("patient_count",)
INPUTS_UNVERIFIED = "inputs unverified"
EQUIVALENT = "results equivalent"
DIFFER = "results differ"
MISSING = "results missing"

_PATIENT_KEY = "patient_id"
#: The stage metrics compared by their median (wall time; ``execute`` is the stage median).
_STAGES: tuple[tuple[str, str], ...] = (
    ("parse_ms", "parse"),
    ("prepare_metadata_ms", "prepare_metadata"),
    ("generate_sql_ms", "generate_sql"),
    ("translate_ms", "translate"),
    ("plan_ms", "plan (PREPARE)"),
    ("execute_median", "execute (median)"),
    ("execute_prepared_median", "execute_prepared (median; EXECUTE of the prepared statement)"),
    ("profile_run_ms", "profile_run (EXPLAIN ANALYZE)"),
)

#: How many moved cells and changed operators the result lists at most.
CELL_LIMIT = 200
OPERATOR_LIMIT = 15
_TRUNCATED = "the list is cut at this many; total counted"

Delta = Metric | None

#: ``first`` / ``second`` are the two ``results.content`` documents (``None``: no result).
Classifier = Callable[[_t.Mapping[str, object] | None, _t.Mapping[str, object] | None], str]
#: Raises (any exception) when the second profile's identity ``field`` differs
#: from the first's; returns otherwise.
FieldVerifier = Callable[[Profile, Profile, str], None]


def _source(*parts: str) -> str:
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# Parts of the result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Difference:
    """One engine, setting or run field that differs. ``before`` / ``after`` are the
    values as text (``None``: unavailable on that side). ``effect`` is empty
    unless the difference changes what a table may be read to say. ``kind``
    (PR124-R07) is ``cost_comparability`` (the timing table is labelled
    ``settings differ``), ``informational``, or ``""`` for a workload or input warning."""

    area: str  # "engine", "settings" or "run"
    field: str
    before: str | None
    after: str | None
    effect: str = ""
    kind: str = ""


@dataclass(frozen=True)
class Refusal:
    """Why the two profiles are not compared at all (exit 2)."""

    field: str
    before: str
    after: str
    reason: str


@dataclass(frozen=True)
class MovedColumn:
    name: str
    cls: str  # the comparator's class for this column: "order" or "content"


@dataclass(frozen=True)
class MovedCell:
    patient: str
    column: str
    before: str
    after: str


@dataclass(frozen=True)
class Equivalence:
    cls: str  # same | order | content | missing
    statement: str
    comparable: bool
    moved_columns: list[MovedColumn] = field(default_factory=list)
    moved_cells: list[MovedCell] = field(default_factory=list)
    moved_cells_total: Metric | None = None


@dataclass(frozen=True)
class StageDelta:
    name: str
    label: str
    before: Metric
    after: Metric
    delta: Delta
    verdict: str  # within noise | above noise | no noise band | not compared


@dataclass(frozen=True)
class ShareDelta:
    name: str
    before: Metric
    after: Metric
    delta: Delta


@dataclass(frozen=True)
class OperatorDelta:
    type: str
    before: Metric
    after: Metric
    delta: Delta


@dataclass(frozen=True)
class FunctionDelta:
    name: str
    before_backend: str
    after_backend: str
    before: Metric
    after: Metric
    delta: Delta


@dataclass(frozen=True)
class DefinitionDelta:
    name: str
    before_status: str
    after_status: str
    before_bytes: Metric
    after_bytes: Metric
    before_share: Metric
    after_share: Metric


@dataclass(frozen=True)
class Costs:
    noise_band_ms: Metric
    stages: list[StageDelta]
    families: list[ShareDelta]
    operators: list[OperatorDelta]
    functions: list[FunctionDelta]
    definitions: list[DefinitionDelta]
    ctes_added: list[str]
    ctes_removed: list[str]
    sql_bytes: ShareDelta
    statement_identical: bool | None
    #: ``stages.overlap_note`` of the two profiles when they carry the same one (PR124-R08).
    overlap_note: str = ""


@dataclass(frozen=True)
class Comparison:
    schema_version: str
    before: str
    after: str
    refusal: Refusal | None
    warnings: list[Difference]
    settings_differ: bool
    #: Why nothing is claimed (PR124-R03): ``None``, else a sentence naming the profile
    #: (``before_name`` / ``after_name``), its capture error and failed stage, its incomplete
    #: stage, its unstable result or its mode. Then ``equivalence`` and ``costs`` are ``None``.
    not_comparable: str | None
    equivalence: Equivalence | None
    costs: Costs | None
    exit_code: int
    #: PR124-R01 part 2. ``input_refusals``: one per differing ``identity.input_identity`` field
    #: (then ``refusal`` is the first); ``input_warnings``: one per field nobody could take, in
    #: ``warnings`` NOT (those are the engine, setting and workload-name differences);
    #: ``inputs_unverified``: ``input_warnings`` is not empty.
    input_refusals: list[Refusal] = field(default_factory=list)
    input_warnings: list[Difference] = field(default_factory=list)
    inputs_unverified: bool = False


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _text(value: Metric | str | bool | int | float | None) -> str | None:
    """A value as text for a difference; ``None`` when it is not known."""
    if isinstance(value, Metric):
        if value.status == UNAVAILABLE or value.value is None:
            return None
        narrowed: str | bool | int | float | None = value.value
    else:
        narrowed = value
    return None if narrowed is None else str(narrowed)


def _metric_value(metric: Metric) -> float | None:
    if metric.status == UNAVAILABLE or not isinstance(metric.value, (int, float)) or isinstance(metric.value, bool):
        return None
    return float(metric.value)


def _delta(before: Metric, after: Metric, *, unit: str, source: str) -> Delta:
    """``after - before`` when both sides are measured numbers, else ``None``."""
    first, second = _metric_value(before), _metric_value(after)
    if first is None or second is None:
        return None
    return Metric(round(second - first, 6), MEASURED, source, unit=unit)


def _absent(unit: str, source: str) -> Metric:
    return unavailable(ABSENT, source, unit=unit)


#: Identity fields that are reported but not refused (plan 5.6 step 1 against step 2).
WARNED_IDENTITY_FIELDS = ("workload_id", "workload_version")


# ---------------------------------------------------------------------------
# the inputs that ran (PR124-R01 part 2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Input:
    """One ``input_identity`` field of one profile: ``key`` is what two profiles must share
    (``None``: nobody took it, ``reason`` says why); ``text`` reads it in a refusal."""

    field: str
    key: str | None
    text: str
    reason: str | None


def _short(value: str) -> str:
    """A digest as its first four characters."""
    return value[:4] + "…"


def _taken(metric: Metric) -> str | None:
    """A metric's value as text when it was taken, else ``None``."""
    text = _text(metric)
    return None if metric.status == UNAVAILABLE else text


def _unavailable(field: str, metric: Metric) -> _Input:
    return _Input(field, None, f"not taken ({metric.reason or 'unavailable'})", metric.reason)


def _relation(profile: Profile) -> _Input:
    identity = profile.identity.input_identity.source_relation
    rows, digest = _taken(identity.row_count), _taken(identity.content_sha256)
    if digest is None:
        return _unavailable("source_relation", identity.content_sha256)
    name = str(_text(identity.relation) or "relation not named").split(" (asked for")[0].replace('"', "")
    return _Input("source_relation", digest, f"{name} ({rows} row{'s' if rows != '1' else ''}, {_short(digest)})",
                  None)


def _terminology(profile: Profile) -> _Input:
    identity = profile.identity.input_identity.terminology
    digest = _taken(identity.content_sha256)
    if digest is None:
        return _unavailable("terminology", identity.content_sha256)
    sets, members = _text(identity.value_set_count), _text(identity.member_count)
    return _Input("terminology", digest, f"{sets} value set{'s' if sets != '1' else ''}, {members} member"
                  f"{'s' if members != '1' else ''}, digest {_short(digest)}", None)


def _scope(profile: Profile) -> _Input:
    metric = profile.identity.input_identity.patient_scope
    digest = _taken(metric)
    if digest is None:
        return _unavailable("patient_scope", metric)
    return _Input("patient_scope", digest, f"digest {_short(digest)}", None)


def _libraries(profile: Profile) -> tuple[_Input, dict[str, str]]:
    """``(the field, alias -> digest of its text)``. The key is the digest of every library
    text by alias; a text nobody hashed makes the whole field unverified."""
    libraries = profile.identity.input_identity.libraries
    if not libraries:
        block = profile.identity.input_identity.source_relation.content_sha256
        return _unavailable("libraries", block), {}
    digests: dict[str, str] = {}
    for library in libraries:
        digest = _taken(library.sha256)
        if digest is None:  # one text not hashed: nothing is claimed about the others either
            return _Input("libraries", None, f"not taken (alias {library.alias}: {library.sha256.reason})",
                          library.sha256.reason), {}
        digests[library.alias] = digest
    return _Input("libraries", json_text(digests), f"{len(digests)} librar{'ies' if len(digests) != 1 else 'y'}", None), digests


def _fixture(profile: Profile) -> _Input:
    metric = profile.identity.input_identity.fixture
    digest = _taken(metric)
    if digest is None:
        return _unavailable("fixture", metric)
    return _Input("fixture", digest, f"digest {_short(digest)}", None)


def _inputs(profile: Profile) -> dict[str, _Input]:
    block = _relation(profile), _terminology(profile), _scope(profile), _libraries(profile)[0], _fixture(profile)
    return {one.field: one for one in block}


def _input_differences(before: Profile, after: Profile) -> tuple[list[Refusal], list[Difference]]:
    """``(refusals, warnings)`` over :data:`INPUT_IDENTITY_FIELDS`, in that order. A difference
    refuses whatever the results are; a field not taken on either side warns, unless the reason
    on both sides says the input does not exist for the capture (:data:`INPUT_IDENTITY_NOT_APPLICABLE`)."""
    one, two = _inputs(before), _inputs(after)
    refusals: list[Refusal] = []
    warnings: list[Difference] = []
    for name in INPUT_IDENTITY_FIELDS:
        first, second = one[name], two[name]
        if first.key is not None and second.key is not None:
            if first.key == second.key:
                continue
            if name == "libraries":
                left, right = _libraries(before)[1], _libraries(after)[1]
                changed = sorted(alias for alias in set(left) | set(right) if left.get(alias) != right.get(alias))
                for alias in changed:
                    refusals.append(Refusal(
                        f"input_identity.libraries {alias}",
                        f"text sha256 {_short(left[alias])}" if alias in left else "not in this profile",
                        f"text sha256 {_short(right[alias])}" if alias in right else "not in this profile",
                        "the two profiles ran on a different library text",
                    ))
                continue
            refusals.append(Refusal(f"input_identity.{name}", first.text, second.text, "the inputs that ran differ"))
        elif first.key is None or second.key is None:
            if (first.key is None and second.key is None and first.reason == second.reason
                    and first.reason in INPUT_IDENTITY_NOT_APPLICABLE):
                continue
            warnings.append(Difference(
                "inputs", f"input_identity.{name}", first.text, second.text,
                "this input could not be verified on both sides: the comparison is 'inputs unverified'",
            ))
    return refusals, warnings


def _workload_differences(before: Profile, after: Profile) -> list[Difference]:
    """Another workload id or version is not a refusal (``REFUSED_FIELDS`` are), but the
    reader must see that the two profiles were not made for the same named workload."""
    out: list[Difference] = []
    one, two = before.identity.workload, after.identity.workload
    for name in WARNED_IDENTITY_FIELDS:
        if one.get(name) != two.get(name):
            out.append(Difference(
                "workload", name, _text(one.get(name)), _text(two.get(name)),
                "the two profiles name different workloads: check that this is the comparison you meant",
            ))
    return out


_COST_TEXT = f"affects cost comparability: the timing table is labelled '{SETTINGS_DIFFER}'"
_INFORMATIONAL_TEXT = "informational: the timing conditions are the same"


def _engine_differences(before: Profile, after: Profile) -> list[Difference]:
    out: list[Difference] = []
    first, second = before.identity.engine, after.identity.engine
    for name in ("duckdb_version", "platform"):
        if getattr(first, name) != getattr(second, name):
            out.append(Difference("engine", name, getattr(first, name), getattr(second, name), _INFORMATIONAL_TEXT, INFORMATIONAL))
    for name in ("fhirpath_cpp", "cql_cpp"):
        if getattr(first.native, name) != getattr(second.native, name):
            out.append(Difference("engine", f"native.{name}", str(getattr(first.native, name)), str(getattr(second.native, name)),
                                  "the two profiles were not run on the same engine: what runs each function differs", COST))
    for name in sorted(set(first.bundles) | set(second.bundles)):
        one, two = first.bundles.get(name), second.bundles.get(name)
        for part in ("slot", "sha256"):
            a = _text(getattr(one, part)) if one else None
            b = _text(getattr(two, part)) if two else None
            if a != b:
                out.append(Difference("engine", f"bundle {name} {part}", a, b, _INFORMATIONAL_TEXT, INFORMATIONAL))
    if before.tool.fhir4ds_version != after.tool.fhir4ds_version:
        out.append(Difference("engine", "fhir4ds_version", before.tool.fhir4ds_version, after.tool.fhir4ds_version,
                              _INFORMATIONAL_TEXT, INFORMATIONAL))
    # PR124-R07: the loaded extensions and the shadow-preference list, as SETS (the order of a
    # list is informational; a name present on one side only is named)
    one, two = sorted(first.extensions_loaded), sorted(second.extensions_loaded)
    if one != two:
        for name in sorted((set(one) | set(two)) - (set(one) & set(two))):
            out.append(Difference("engine", "extensions_loaded", ", ".join(one) or None, ", ".join(two) or None,
                                  f"extension {name!r} is loaded on one side only; " + _COST_TEXT, COST))
    elif first.extensions_loaded != second.extensions_loaded:
        out.append(Difference("engine", "extensions_loaded", ", ".join(first.extensions_loaded), ", ".join(second.extensions_loaded),
                              "the same extensions in another order; " + _INFORMATIONAL_TEXT, INFORMATIONAL))
    one, two = sorted(first.python_preferred_functions), sorted(second.python_preferred_functions)
    if one != two:
        for name in sorted((set(one) | set(two)) - (set(one) & set(two))):
            out.append(Difference("engine", "python_preferred_functions", ", ".join(one) or None, ", ".join(two) or None,
                                  f"{name!r} is Python-preferred on one side only, so what runs it differs; " + _COST_TEXT, COST))
    if first.mode != second.mode:
        out.append(Difference("engine", "mode", first.mode, second.mode,
                              "one profile ran the fallback engine: its costs are another engine's; " + _COST_TEXT, COST))
    return out


def _setting_differences(before: Profile, after: Profile) -> list[Difference]:
    """Every recorded setting (each ``Metric`` field of ``Settings``; a test pins that these are
    ``capture.RECORDED_SETTINGS``). Cost comparability: ``COST_SETTINGS``; the rest informational."""
    out: list[Difference] = []
    first, second = before.identity.settings, after.identity.settings
    for spec in dataclasses.fields(type(first)):
        metric = getattr(first, spec.name)
        if not isinstance(metric, Metric):
            continue
        name = spec.name
        a, b = _text(metric), _text(getattr(second, name))
        if a != b:
            cost = name in COST_SETTINGS
            out.append(Difference("settings", name, a, b, _COST_TEXT if cost else _INFORMATIONAL_TEXT, COST if cost else INFORMATIONAL))
    return out


def _run_differences(before: Profile, after: Profile) -> list[Difference]:
    """``run.repeats`` and ``run.warmup`` (the medians then rest on different sample counts) and
    ``run.patient_count`` (informational: the size of the result)."""
    out: list[Difference] = []
    first, second = before.identity.run, after.identity.run
    for name in COST_RUN_FIELDS + INFORMATIONAL_RUN_FIELDS:
        a, b = _text(getattr(first, name)), _text(getattr(second, name))
        if a != b:
            if name in COST_RUN_FIELDS:
                effect = (f"the medians rest on different sample counts ({name} {a} before, {b} after); " + _COST_TEXT)
                out.append(Difference("run", name, a, b, effect, COST))
            else:
                out.append(Difference("run", name, a, b, _INFORMATIONAL_TEXT, INFORMATIONAL))
    return out


def _plain(cell: str) -> str:
    """A cell's JSON text as it reads (a string without its quotes)."""
    value = json.loads(cell)
    return value if isinstance(value, str) else cell


def _moved_cells(before: Profile, after: Profile) -> tuple[list[MovedCell], int]:
    """Cells whose values differ for a patient, in any order (the digest's
    normalisation): ``(listed, total)``."""

    def cells(profile: Profile) -> dict[tuple[str, str], list[str]]:
        columns = profile.results.columns
        out: dict[tuple[str, str], list[str]] = defaultdict(list)
        if _PATIENT_KEY not in columns:
            patient_at = -1
        else:
            patient_at = columns.index(_PATIENT_KEY)
        for row in profile.results.rows:
            patient = _plain(row[patient_at]) if patient_at >= 0 else ""
            for index, name in enumerate(columns):
                out[(patient, name)].append(row[index])
        return out

    first, second = cells(before), cells(after)
    moved: list[MovedCell] = []
    total = 0
    for key in sorted(set(first) | set(second)):
        one, two = sorted(first.get(key, [])), sorted(second.get(key, []))
        if one == two:
            continue
        total += 1
        if len(moved) < CELL_LIMIT:
            moved.append(MovedCell(key[0], key[1], " | ".join(one), " | ".join(two)))
    return moved, total


def not_comparable_reason(profile: Profile, label: str) -> str | None:
    """PR124-R03: why ``compare`` claims nothing about ``profile`` (``label`` is its file or
    the word before/after); ``None`` when it is a complete, stable, executed capture. The
    first reason found is returned: an error, then the mode, then an incomplete execute
    stage, then an incomplete ``execute_prepared_ms`` stage, then a result that changed across the executions."""
    error = profile.error
    if error is not None:
        return (
            f"the profile {label!r} records a failed capture: the statement failed at "
            f"{error.stage} ({error.exception_type}: {error.message[:300]}); its first result "
            "and completed samples are kept for diagnosis only, so no equivalence and no cost "
            "is claimed"
        )
    mode = profile.identity.run.mode
    if mode != MODE_EXECUTE:
        return (
            f"the profile {label!r} is a {mode} capture (identity.run.mode), not an executed "
            "one: no equivalence and no cost is claimed against it; its report keeps its "
            "structural diagnostics"
        )
    execute = profile.stages.execute_ms
    if execute.completion != COMPLETE:
        return (
            f"the profile {label!r} has an execute stage that is {execute.completion} "
            f"({figure(execute.samples_completed)} of {figure(execute.samples_requested)}): "
            "its timings are not a complete measurement, so no cost is claimed"
        )
    prepared = profile.stages.execute_prepared_ms  # PR124-R2-003: the prepared stage is gated too
    if prepared.completion != COMPLETE:
        return (
            f"the profile {label!r} has an execute_prepared_ms stage that is {prepared.completion} "
            f"({figure(prepared.samples_completed)} of {figure(prepared.samples_requested)}; "
            f"{figure(prepared.median)}): the non-overlapping plan_ms + execute_prepared_ms split is "
            "not a complete measurement, so no cost is claimed"
        )
    stability = profile.results.stable_across_samples
    if stability.status == MEASURED and stability.value is False:
        return (
            f"the profile {label!r} gave an unstable result: {stability.reason} "
            "(results.stable_across_samples is false), so no equivalence and no cost is claimed"
        )
    return None


def _not_comparable(before: Profile, after: Profile, before_name: str, after_name: str, reason: str) -> Comparison:
    return Comparison(
        COMPARE_SCHEMA_VERSION, before_name, after_name, None, [], False, reason, None, None, EXIT_NOT_EQUIVALENT
    )


def _equivalence(before: Profile, after: Profile, classify: Classifier) -> Equivalence:
    cls = classify(before.results.content, after.results.content)
    src = "content_digest.classify over results.content of the two profiles"
    if cls == "same":
        return Equivalence(cls, f"{EQUIVALENT}: the exact digests are equal", True)
    if cls == "order":
        return Equivalence(cls, f"{EQUIVALENT}: only the order of rows, columns or list elements differs", True)
    if cls == "content":
        moved: list[MovedColumn] = []
        one = before.results.content or {}
        two = after.results.content or {}
        for name in sorted(set(one.get("by_column", {})) | set(two.get("by_column", {}))):
            column_cls = classify(one.get("by_column", {}).get(name), two.get("by_column", {}).get(name))
            if column_cls != "same":
                moved.append(MovedColumn(name, column_cls))
        cells, total = _moved_cells(before, after)
        return Equivalence(
            cls, f"{DIFFER}: at least one value, count or membership is not the same", False, moved, cells,
            Metric(total, MEASURED, _source(src, "cells counted by patient and column"), unit="cells"),
        )
    if cls == "missing":
        which = [label for label, profile in (("before", before), ("after", after)) if profile.results.content is None]
        return Equivalence(cls, f"{MISSING} ({', '.join(which)}): no result to compare, so no equivalence", False)
    raise ValueError(f"the comparator returned {cls!r}; expected same, order, content or missing")


def _stage_value(profile: Profile, name: str) -> Metric:
    if name == "execute_median":
        return profile.stages.execute_ms.median
    if name == "execute_prepared_median":
        return profile.stages.execute_prepared_ms.median
    value = getattr(profile.stages, name)
    if not isinstance(value, Metric):  # a stage name that is not a metric is a programming error
        raise TypeError(f"{name} of the stages is a {type(value).__name__}, not a Metric")
    return value


def _stages(before: Profile, after: Profile, band: float | None) -> list[StageDelta]:
    out: list[StageDelta] = []
    for name, label in _STAGES:
        one, two = _stage_value(before, name), _stage_value(after, name)
        delta = _delta(one, two, unit="ms", source="after - before of the stage medians (wall time)")
        if delta is None:
            verdict = NOT_COMPARED
        elif band is None:
            verdict = NO_NOISE_BAND
        elif abs(float(delta.value)) > band:
            verdict = ABOVE_NOISE
        else:
            verdict = WITHIN_NOISE
        out.append(StageDelta(name, label, one, two, delta, verdict))
    return out


def _shares(first: _t.Sequence[FamilyRow], second: _t.Sequence[FamilyRow], *, source: str) -> list[ShareDelta]:
    by_name = {row.family: row for row in second}
    out: list[ShareDelta] = []
    for row in first:
        other = by_name.get(row.family)
        out.append(ShareDelta(
            row.family, row.cpu_share, other.cpu_share if other else _absent("share", source),
            _delta(row.cpu_share, other.cpu_share, unit="share", source="after - before") if other else None,
        ))
    return out


def _operators(before: Profile, after: Profile) -> list[OperatorDelta]:
    """Own thread time per operator TYPE, summed over each profile's top nodes
    (only those are recorded), by absolute change."""

    def summed(profile: Profile) -> dict[str, Metric]:
        totals: dict[str, float] = defaultdict(float)
        counts: dict[str, int] = defaultdict(int)
        for row in profile.operators.top:
            value = _metric_value(row.exclusive_ms)
            if value is not None:
                totals[row.type] += value
                counts[row.type] += 1
        return {
            kind: Metric(round(value, 6), MEASURED,
                         f"own thread time summed over the {count} node(s) of this type among the profile's top nodes",
                         unit="ms")
            for kind, value, count in ((k, v, counts[k]) for k, v in totals.items())
        }

    one, two = summed(before), summed(after)
    src = "profile top nodes by own thread time, summed per operator type"
    out: list[OperatorDelta] = []
    for kind in sorted(set(one) | set(two)):
        first, second = one.get(kind, _absent("ms", src)), two.get(kind, _absent("ms", src))
        out.append(OperatorDelta(kind, first, second, _delta(first, second, unit="ms", source="after - before")))
    out.sort(key=lambda d: -(abs(float(d.delta.value)) if d.delta is not None else 0.0))
    return out[:OPERATOR_LIMIT]


def _functions(before: Profile, after: Profile) -> list[FunctionDelta]:
    one = {row.name: row for row in before.function_backends}
    two = {row.name: row for row in after.function_backends}
    src = "textual occurrences of ``name(`` in each profile's statement"
    out: list[FunctionDelta] = []
    for name in sorted(set(one) | set(two)):
        first, second = one.get(name), two.get(name)
        a: Metric = first.occurrences_in_plan if first else _absent("occurrences", src)
        b: Metric = second.occurrences_in_plan if second else _absent("occurrences", src)
        out.append(FunctionDelta(
            name,
            first.backend if first else ABSENT,
            second.backend if second else ABSENT,
            a, b,
            _delta(a, b, unit="occurrences", source="after - before") if first and second else None,
        ))
    return out


def _definitions(before: Profile, after: Profile) -> list[DefinitionDelta]:
    one = {row.name: row for row in before.definitions}
    two = {row.name: row for row in after.definitions}
    src = "the profile's definition rows"
    out: list[DefinitionDelta] = []
    for name in sorted(set(one) | set(two)):
        first, second = one.get(name), two.get(name)
        out.append(DefinitionDelta(
            name,
            first.attribution_status if first else ABSENT,
            second.attribution_status if second else ABSENT,
            first.bytes if first else _absent("bytes", src),
            second.bytes if second else _absent("bytes", src),
            first.cpu_share if first else _absent("share", src),
            second.cpu_share if second else _absent("share", src),
        ))
    return out


def _costs(before: Profile, after: Profile) -> Costs:
    first_band, second_band = before.stages.noise_band_ms, after.stages.noise_band_ms
    a, b = _metric_value(first_band), _metric_value(second_band)
    if a is None and b is None:
        band: Metric = unavailable("neither profile carries a noise band", first_band.source, unit="ms")
    else:
        width = max(a or 0.0, b or 0.0)
        note = "the larger of the two profiles' noise_band_ms" if a != b else "the noise_band_ms both profiles carry"
        band = Metric(width, MEASURED, note, unit="ms")
    width = _metric_value(band)
    names_one = {row.name for row in before.ctes}
    names_two = {row.name for row in after.ctes}
    sql_one, sql_two = before.identity.sql.bytes, after.identity.sql.bytes
    hash_one, hash_two = _text(before.identity.sql.raw_sha256), _text(after.identity.sql.raw_sha256)
    return Costs(
        noise_band_ms=band,
        stages=_stages(before, after, width),
        families=_shares(before.operators.families, after.operators.families, source="the family tables of the profiles"),
        operators=_operators(before, after),
        functions=_functions(before, after),
        definitions=_definitions(before, after),
        ctes_added=sorted(names_two - names_one),
        ctes_removed=sorted(names_one - names_two),
        sql_bytes=ShareDelta("statement bytes", sql_one, sql_two, _delta(sql_one, sql_two, unit="bytes", source="after - before")),
        statement_identical=(hash_one == hash_two) if hash_one is not None and hash_two is not None else None,
        overlap_note=(
            before.stages.overlap_note if before.stages.overlap_note == after.stages.overlap_note
            else f"before: {before.stages.overlap_note} after: {after.stages.overlap_note}"
        ),
    )


# ---------------------------------------------------------------------------
# the comparison
# ---------------------------------------------------------------------------


def compare_profiles(
    before: Profile,
    after: Profile,
    *,
    classify: Classifier,
    verify_field: FieldVerifier,
    before_name: str = "before",
    after_name: str = "after",
) -> Comparison:
    """Compare two profiles (plan 5.6). The refusal is decided before anything
    else is read into a cost; equivalence is decided before any cost. Both
    profiles are of the schema major version this package reads (its loader
    refuses any other, naming the version)."""
    for profile, label in ((before, before_name), (after, after_name)):
        contradiction = identity_contradiction(profile.identity.workload, profile.identity.run)
        if contradiction is not None:  # the loader refuses this shape; compare never trusts it either
            return Comparison(
                COMPARE_SCHEMA_VERSION, before_name, after_name,
                Refusal("identity", "", "", f"the profile {label!r} contradicts itself: {contradiction}"),
                [], False, None, None, None, EXIT_REFUSED,
            )
    for name in REFUSED_FIELDS:
        try:
            verify_field(before, after, name)
        except Exception as exc:  # noqa: BLE001 - any failure of the check refuses, the type is the caller's
            one, two = before.identity.workload, after.identity.workload
            refusal = Refusal(
                name, json_text(one.get(name)), json_text(two.get(name)),
                f"the two profiles were not computed for the same {name}: {exc}",
            )
            return Comparison(COMPARE_SCHEMA_VERSION, before_name, after_name, refusal, [], False, None, None, None, EXIT_REFUSED)
    refusals, input_warnings = _input_differences(before, after)
    if refusals:  # PR124-R01: the inputs, not the results, decide - before anything else is read
        return Comparison(COMPARE_SCHEMA_VERSION, before_name, after_name, refusals[0], [], False, None, None, None,
                          EXIT_REFUSED, input_refusals=refusals)
    for profile, label in ((before, before_name), (after, after_name)):
        reason = not_comparable_reason(profile, label)
        if reason is not None:
            return _not_comparable(before, after, before_name, after_name, reason)
    warnings = (_workload_differences(before, after) + _engine_differences(before, after)
                + _setting_differences(before, after) + _run_differences(before, after))
    settings_differ = any(d.kind == COST for d in warnings)  # PR124-R07: every cost-comparability warning
    equivalence = _equivalence(before, after, classify)
    costs = _costs(before, after) if equivalence.comparable else None
    code = EXIT_OK if equivalence.comparable else EXIT_NOT_EQUIVALENT
    return Comparison(COMPARE_SCHEMA_VERSION, before_name, after_name, None, warnings, settings_differ, None, equivalence,
                      costs, code, input_warnings=input_warnings, inputs_unverified=bool(input_warnings))


def json_text(value: object) -> str:
    """An identity field's value as canonical text (the refusal shows both)."""
    return json.dumps(value, sort_keys=True, default=str)


def result_to_dict(comparison: Comparison) -> dict[str, object]:
    """The ``compare.json`` document (``sort_keys`` is the writer's)."""
    return dataclasses.asdict(comparison)


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


def _signed(metric: Delta) -> str:
    """``+12.3 ms`` without the status (the two figures it comes from carry theirs)."""
    if metric is None:
        return NOT_COMPARED
    return _format(float(metric.value), metric.unit)


def _format(delta: float, unit: str | None) -> str:
    """A delta in display units: shares as percentage points, bytes as KiB/MiB."""
    if unit == "share":
        pp = delta * 100.0
        if 0 < abs(pp) < 0.0005:  # a measured difference is never printed as nothing
            return ("<0.001 pp" if pp > 0 else ">-0.001 pp")
        return f"{pp:+,.3f}".rstrip("0").rstrip(".") + " pp"
    if unit == "bytes":
        size = float(abs(delta))
        for factor, name in ((1 << 30, "GiB"), (1 << 20, "MiB"), (1 << 10, "KiB")):
            if size >= factor:
                return f"{delta / factor:+,.2f} {name}"
        return f"{delta:+,.0f} B"
    return f"{delta:+,.3f}".rstrip("0").rstrip(".") + (f" {unit}" if unit else "")


def _table(title: str, header: tuple[str, ...], rows: list[tuple[str, ...]], note: str | None = None) -> Table:
    return Table(title, header, tuple(rows), note)


def render_markdown(comparison: Comparison) -> str:
    """``compare.md``: the header with every warning, the equivalence statement
    (with the moved columns and cells when the results differ), then the cost
    tables (none when the results are not equivalent)."""
    lines = [
        f"# Comparison of {comparison.before} (before) and {comparison.after} (after)",
        "",
        f"- profiles of schema major version {PROFILE_SCHEMA_VERSION}; exit code {comparison.exit_code}",
    ]
    if comparison.refusal is not None:
        for r in comparison.input_refusals or [comparison.refusal]:
            lines += ["", f"**REFUSED ({r.field})**: {r.reason}", "", f"- before: `{r.before}`", f"- after: `{r.after}`"]
        lines.append("")
        return "\n".join(lines)
    if comparison.not_comparable is not None:  # PR124-R03: no equivalence, no cost table
        lines += ["", f"**{NOT_COMPARABLE.title()}**: {comparison.not_comparable}", "",
                  f"Cost tables are {NOT_COMPARABLE}: no equivalence and no cost is claimed.", ""]
        return "\n".join(lines)
    for d in comparison.input_warnings:
        lines.append(f"- WARNING, inputs: {md_cell(d.field)} is not verified on both sides: {d.before} before, "
                     f"{d.after} after ({d.effect})")
    if comparison.inputs_unverified:
        lines.append(f"- **{INPUTS_UNVERIFIED}**: the comparison could not be tied to the inputs that ran "
                     "(identity.input_identity); read it as a comparison of two unverified captures")
    else:
        lines.append("- inputs: identical on both sides (identity.input_identity)")
    for d in comparison.warnings:
        effect = f" ({d.effect})" if d.effect else ""
        kind = f" [{d.kind}]" if d.kind else ""
        lines.append(f"- WARNING, {d.area}{kind}: {md_cell(d.field)} differs: {d.before!r} before, {d.after!r} after{effect}")
    if not comparison.warnings:
        lines.append("- engine and settings: identical on both sides")
    eq = comparison.equivalence
    lines += ["", f"**{eq.statement}** (class `{eq.cls}`).", ""]
    if eq.moved_columns or eq.moved_cells:
        lines += ["**Moved columns**", ""]
        lines += [f"- {md_cell(c.name)}: {c.cls}" for c in eq.moved_columns]
        lines += ["", "**Moved cells** (per patient and column; the values of both sides)", "",
                  "| patient | column | before | after |", "|---|---|---|---|"]
        lines += ["| " + " | ".join(md_cell(c) for c in (c.patient, c.column, c.before, c.after)) + " |" for c in eq.moved_cells]
        total = figure(eq.moved_cells_total) if eq.moved_cells_total is not None else "not counted"
        lines += ["", f"_Cells moved in total: {total}._", ""]
    if not eq.comparable or comparison.costs is None:
        lines += [f"Cost tables are {NOT_COMPARABLE}: the results are not equivalent.", ""]
        return "\n".join(lines)
    costs = comparison.costs
    label = f" ({SETTINGS_DIFFER})" if comparison.settings_differ else ""
    lines += [f"## Stages{label}", "", f"Noise band: {figure(costs.noise_band_ms)}; a stage whose delta is not above it is '{WITHIN_NOISE}'; without a band every stage is '{NO_NOISE_BAND}' (nothing is judged).",
              "", f"_{costs.overlap_note}_", "",
              "| stage | before | after | delta | verdict |", "|---|---|---|---|---|"]
    lines += [f"| {s.label} | {figure(s.before)} | {figure(s.after)} | {_signed(s.delta)} | {s.verdict} |" for s in costs.stages]
    note = "Wall time of the whole statement. Shares below are of thread-summed own time, not comparable to them."
    lines += ["", f"_{note}_", "", "## Operator families", "", "| family | cpu share before | cpu share after | delta |", "|---|---|---|---|"]
    lines += [f"| {f.name} | {figure(f.before)} | {figure(f.after)} | {_signed(f.delta)} |" for f in costs.families]
    lines += ["", f"## Top operators by change (own thread time per operator type among each profile's top nodes, at most {OPERATOR_LIMIT})",
              "", "| operator type | before | after | delta |", "|---|---|---|---|"]
    lines += [f"| {md_cell(o.type)} | {figure(o.before)} | {figure(o.after)} | {_signed(o.delta)} |" for o in costs.operators]
    lines += ["", "## Functions", "",
              "| function | backend before | backend after | occurrences before | occurrences after | delta |", "|---|---|---|---|---|---|"]
    lines += [f"| {md_cell(f.name)} | {f.before_backend} | {f.after_backend} | {figure(f.before)} | {figure(f.after)} | {_signed(f.delta)} |"
              for f in costs.functions]
    lines += ["", "## Definitions", "",
              "cpu share is the thread-summed own time of the definition's CTE subtree and its share of the statement's; "
              "never wall time. The attribution status is each profile's own.", "",
              "| definition | attribution before | attribution after | CTE bytes before | CTE bytes after | cpu share before | cpu share after |",
              "|---|---|---|---|---|---|---|"]
    lines += [f"| {md_cell(d.name)} | {d.before_status} | {d.after_status} | {figure(d.before_bytes)} | {figure(d.after_bytes)} | "
              f"{figure(d.before_share)} | {figure(d.after_share)} |" for d in costs.definitions]
    same = costs.statement_identical
    statement = ("the same statement text on both sides" if same is True
                 else "different statement text" if same is False else "statement text not known on both sides")
    lines += ["", "## CTEs", "",
              f"- added: {', '.join(md_cell(n) for n in costs.ctes_added) or 'none'}",
              f"- removed: {', '.join(md_cell(n) for n in costs.ctes_removed) or 'none'}",
              f"- statement: {figure(costs.sql_bytes.before)} before, {figure(costs.sql_bytes.after)} after ({_signed(costs.sql_bytes.delta)}); {statement}"]
    return "\n".join(lines).rstrip() + "\n"
