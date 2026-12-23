"""The Markdown and HTML report of one profile (plan 5.7).

The report is rendered from the artifact alone (a :class:`Profile`, read from
``profile.json`` with ``Profile.from_dict``): every number it shows is a
``Metric`` of the artifact, printed with its status label beside it (AC3), so
the report can never carry a figure the artifact does not.

Sections, in the plan's order: the identity and backend banner (the FIRST
line; a fallback engine is stated there), stages (the only place wall time
appears, INV-4), input sizes, memory, operator families with the thread-sum
note, top operators, repeated predicates, function backends (a ``python_only``
macro is not fallback execution and is labelled as a macro), definitions with
their attribution status, every CTE's SQL in a collapsed block (HTML), and
the limitations.

The HTML is ONE self-contained file: no script, no stylesheet, every text
through :func:`html.escape`. This module imports no DuckDB and no translator
(INV-7).
"""

from __future__ import annotations

import html
import typing as _t
from dataclasses import dataclass, field

from .backends import (
    EXEC_FALLBACK,
    NATIVE_OR_BUILTIN,
    PYTHON_ONLY,
    PYTHON_PREFERRED,
)
from .operators import SHAPE_15
from .schema import (
    INCOMPLETE,
    UNAVAILABLE,
    FunctionBackend,
    Metric,
    MetricValue,
    Profile,
)

__all__ = [
    "REPORT_PROFILE_NAME",
    "MARKDOWN_NAME",
    "HTML_NAME",
    "PYTHON_UDF",
    "PYTHON_MACRO",
    "CTE_SIZE_LIMIT",
    "FALLBACK_NOTE",
    "FALLBACK_ROW",
    "backend_label",
    "what_runs",
    "banner",
    "figure",
    "sections",
    "render_markdown",
    "render_html",
    "render_reports",
    "md_cell",
]

#: The file names ``fhir4ds profile run`` / ``report`` write.
REPORT_PROFILE_NAME = "profile.json"
MARKDOWN_NAME = "profile.md"
HTML_NAME = "index.html"

#: How many CTEs the by-size table lists.
CTE_SIZE_LIMIT = 10

PYTHON_UDF = "Python UDF"
PYTHON_MACRO = "macro defined at registration (expanded by the engine; no Python at run time)"

_STAGE_WALL_LABEL = "wall time"


@dataclass(frozen=True)
class Table:
    title: str
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    note: str | None = None


@dataclass
class Section:
    title: str
    paragraphs: list[str] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    blocks: list[tuple[str, str]] = field(default_factory=list)  # (label, verbatim text)


# ---------------------------------------------------------------------------
# figures
# ---------------------------------------------------------------------------


def _fmt(value: MetricValue, unit: str | None) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if value == int(value) and abs(value) < 1e15:
            return f"{int(value):,}"
        return f"{value:,.3f}"
    return str(value)


def _scaled(value: MetricValue, unit: str | None) -> tuple[MetricValue, str]:
    """A number with its display unit (bytes -> KiB/MiB/GiB, share -> %); a text
    value (a setting) is shown as it is."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value, unit or ""
    if unit == "bytes":
        size = float(value)
        for factor, name in ((1 << 30, "GiB"), (1 << 20, "MiB"), (1 << 10, "KiB")):
            if size >= factor:
                return size / factor, name
        return size, "B"
    if unit == "share":
        return float(value) * 100.0, "%"
    return value, unit or ""


def figure(metric: Metric) -> str:
    """``12.3 ms (measured)`` or ``unavailable (<reason>)``: a figure never
    appears without its status (AC3)."""
    if metric.status == UNAVAILABLE or metric.value is None:
        return f"unavailable ({metric.reason})"
    value, unit = _scaled(metric.value, metric.unit)
    if isinstance(value, float) and unit == "%" and 0 < abs(value) < 0.0005:
        text = "<0.001" if value > 0 else ">-0.001"  # a measured share is never shown as 0 %
    elif isinstance(value, float):
        text = _number(value, digits=2 if unit in ("%", "KiB", "MiB", "GiB") else 3)
    else:
        text = _fmt(value, unit)
    if metric.reason:  # a measured figure with a qualification (an incomplete sample set, PR124-R03)
        return f"{text} {unit}".strip() + f" ({metric.status}; {metric.reason})"
    return f"{text} {unit}".strip() + f" ({metric.status})"


def _number(value: float, digits: int) -> str:
    """``206.118``, ``1,255``, ``0.016 %`` (a share keeps three decimals; one below
    the print resolution is printed by :func:`figure` as ``<0.001``, never ``0``)."""
    if value == int(value):
        return f"{int(value):,}"
    if 0 < abs(value) < 1:
        digits = max(digits, 3)
    return f"{value:,.{digits}f}".rstrip("0").rstrip(".")


def backend_label(row: FunctionBackend) -> str:
    """What runs the function, in words. A ``python_only`` MACRO is registered
    from Python but expanded by the engine: it is not fallback execution."""
    if row.backend == PYTHON_ONLY:
        if row.function_type and "macro" in row.function_type.lower():
            return PYTHON_MACRO
        return PYTHON_UDF
    if row.backend == PYTHON_PREFERRED:
        return "Python on desktop (a C++ version exists for the browser); native_or_builtin on the browser"
    if row.backend == NATIVE_OR_BUILTIN:
        return "native C++ or DuckDB builtin"
    return "unknown"


#: What "what runs" says for a function only a bundled extension provides, in a profile that ran
#: on the FALLBACK engine (PR124-R06: ``backends.EXEC_FALLBACK``).
FALLBACK_ROW = EXEC_FALLBACK
#: PR124-R06: DuckDB built-ins stay DuckDB whatever engine fhir4ds registered; the blanket
#: "every function runs in Python" of the first version was false for ``count`` & co.
FALLBACK_NOTE = ("In a fallback profile DuckDB built-ins still run in DuckDB; the functions fhir4ds "
                 "provides run their Python implementation. The backend column names what the bundles "
                 "provide, not what ran; 'what runs' is each function's 'execution' in the artifact.")


def what_runs(row: FunctionBackend) -> str:
    """The "what runs" column of the backend table: ``row.execution`` (PR124-R06), the labelled
    statement of what runs on the engine the profile ran on, with its status - the same in
    Markdown and HTML."""
    return figure(row.execution)


def _last_cte_note(profile: Profile) -> list[str]:
    """REV-004, disclosed next to the definitions table: on a DuckDB 1.5 plan the final
    projection sits under the last CTE node, so the last CTE's figures include it."""
    if profile.operators.shape != SHAPE_15 or not profile.ctes:
        return []
    return [
        f"On DuckDB 1.5 the plan puts the final projection (the main query) under the last CTE node, "
        f"'{profile.ctes[-1].name}': its cpu share and thread ms include the final projection; read them "
        "as an upper bound. Other CTEs are not affected."
    ]


def _flags(profile: Profile) -> str:
    native = profile.identity.engine.native
    return f"fhirpath_cpp={native.fhirpath_cpp}, cql_cpp={native.cql_cpp}"


def banner(profile: Profile) -> str:
    """The first line: what was profiled, on which engine."""
    engine = profile.identity.engine
    identity = profile.identity.workload
    mode = (
        "NATIVE engine (C++ extensions loaded)"
        if engine.mode == "native"
        else f"FALLBACK engine (Python UDFs; native flags fhirpath_cpp={engine.native.fhirpath_cpp}, "
        f"cql_cpp={engine.native.cql_cpp})"
    )
    requested = profile.identity.run.requested_engine
    asked = "" if requested == "as-is" else f"; --engine {requested} requested"
    return (
        f"Profile of {identity.get('workload_id')!r} version {identity.get('workload_version')!r} on "
        f"DuckDB {engine.duckdb_version}: {mode}{asked}; captured {profile.captured_at}"
    )


def _table(title: str, header: tuple[str, ...], rows: _t.Iterable[_t.Sequence[str]], note: str | None = None) -> Table:
    return Table(title, header, tuple(tuple(str(c) for c in r) for r in rows), note)


def _stage_rows(profile: Profile) -> list[tuple[str, ...]]:
    s = profile.stages
    rows = [
        ("parse_ms", figure(s.parse_ms)),
        ("prepare_metadata_ms", figure(s.prepare_metadata_ms)),
        ("generate_sql_ms", figure(s.generate_sql_ms)),
        ("translate_ms", figure(s.translate_ms)),
        ("plan_ms (PREPARE)", figure(s.plan_ms)),
        ("execute_ms first run (warm-up)", figure(s.execute_ms.first_run_ms)),
        ("execute_ms median", figure(s.execute_ms.median)),
        ("execute_ms min", figure(s.execute_ms.min)),
        ("execute_ms max", figure(s.execute_ms.max)),
        ("execute_prepared_ms first run (warm-up EXECUTE)", figure(s.execute_prepared_ms.first_run_ms)),
        ("execute_prepared_ms median", figure(s.execute_prepared_ms.median)),
        ("execute_prepared_ms min", figure(s.execute_prepared_ms.min)),
        ("execute_prepared_ms max", figure(s.execute_prepared_ms.max)),
        ("profile_run_ms (EXPLAIN ANALYZE)", figure(s.profile_run_ms)),
        ("latency_ms (the engine's own figure)", figure(s.latency_ms)),
        ("noise_band_ms", figure(s.noise_band_ms)),
        ("capture_duration_ms (the whole capture)", figure(profile.capture_duration_ms)),
        ("catalogs.bare_read_ms (one fresh in-memory connection opened, read and closed for the "
         "function backends; not a stage of the statement)", figure(profile.catalogs.bare_read_ms)),
    ]
    return rows


def sections(profile: Profile) -> list[Section]:
    """The report as data; the two renderers only format it."""
    out: list[Section] = []
    run = profile.identity.run
    stages = profile.stages

    execute = profile.stages.execute_ms
    stability = profile.results.stable_across_samples
    extra: list[str] = []
    if execute.completion == INCOMPLETE:
        extra.append(f"The execution stage is INCOMPLETE: {execute.samples_completed.value} of "
                     f"{execute.samples_requested.value} samples; its median, min and max are kept for "
                     "diagnosis and are not a complete measurement.")
    if stability.status != UNAVAILABLE and stability.value is False:
        extra.append(f"Results across the executions that returned rows: UNSTABLE ({stability.reason}). "
                     "The stored result is the first timed sample's; this profile measured more than one answer.")
    out.append(Section("Stages", paragraphs=[
        f"{len(run.populations)} population column(s); {figure(run.patient_count)}; "
        f"repeats {run.repeats} (warm-up {run.warmup}). Every stage is wall time, measured "
        "around exactly one call; a difference within noise_band_ms is within noise.",
        stages.overlap_note,
        *extra,
    ], tables=[
        _table("Completion of the execution stage and stability of the result (PR124-R03)", ("figure", "value"), [
            ("execute stage completion (complete, incomplete, not run)", execute.completion),
            ("execute samples requested", figure(execute.samples_requested)),
            ("execute samples completed", figure(execute.samples_completed)),
            ("results stable across the executions that returned rows", figure(stability)),
        ]),_table(
        "Stage timings (wall time)",
        ("stage", "wall time (ms)"),
        _stage_rows(profile),
        note="Stage timings are wall time of the whole statement; the operator figures below are "
        "thread sums and are not comparable to them.",
    )]))

    # PR124-R01: what actually ran, each figure with its status; compare binds to these (PART 2).
    ident = profile.identity.input_identity
    relation, terminology = ident.source_relation, ident.terminology
    out.append(Section("Input identity (what actually ran, PR124-R01)", paragraphs=[
        "Beyond the caller-attested workload envelope: the physical relation the statement read, the "
        "terminology content loaded, the patient scope, the library texts and the fixture files. "
        f"Block version {ident.version}; {ident.method}",
        "An 'unavailable' figure here means that input is UNVERIFIED for this profile.",
    ], tables=[_table(
        "Input identity (every figure with its status)",
        ("input", "figure"),
        [*(("source relation: " + label, figure(metric)) for label, metric in (
            ("relation", relation.relation), ("rows", relation.row_count),
            ("content sha256", relation.content_sha256))),
         *(("terminology: " + label, figure(metric)) for label, metric in (
            ("table", terminology.table), ("value sets", terminology.value_set_count),
            ("members", terminology.member_count), ("content sha256", terminology.content_sha256))),
         ("patient scope: sha256 of the sorted patient ids", figure(ident.patient_scope)),
         *(("library: " + lib.alias + (f" {lib.version}" if lib.version else ""), figure(lib.sha256))
           for lib in ident.libraries),
         ("fixture: " + ("sha256 of the fixture files" if ident.fixture.status != UNAVAILABLE else "digest"),
          figure(ident.fixture))],
        note="identity.input_identity; the digest recipe is in its 'method' and the reasons of "
             "unavailable figures are in the artifact.",
    )]))

    inputs = profile.inputs
    inp = Section("Input sizes", paragraphs=[
        "Three numbers, never merged: the base tables the statement reads, the rows of the "
        "statement's patients, and the rows the engine scanned.",
    ])
    inp.tables.append(_table("Base tables read by the statement", ("table", "rows"),
                             [(t.name, figure(t.rows)) for t in inputs.tables]))
    inp.tables.append(_table("Rows of the profiled patients", ("table", "resource type", "rows", "patients"),
                             [(s.table, s.resource_type, figure(s.rows), figure(s.patients))
                              for s in inputs.patient_scoped]))
    inp.tables.append(_table("Engine figure", ("figure", "value"),
                             [("rows scanned by the engine (cumulative_rows_scanned)", figure(inputs.rows_scanned_engine)),
                              ("rows that pass a retrieve's filters (eligible input)", figure(inputs.eligible_rows))]))
    out.append(inp)

    mem = profile.memory
    out.append(Section("Memory", tables=[_table(
        "Query memory (engine figures) and process high-water mark",
        ("figure", "value"),
        [("peak buffer memory", figure(mem.query.peak_buffer_bytes)),
         ("peak temp directory", figure(mem.query.peak_temp_dir_bytes)),
         ("total allocated", figure(mem.query.total_allocated_bytes)),
         (f"process high-water mark ({mem.process_hwm_scope})", figure(mem.process_hwm_bytes))],
        note=f"Source: {mem.query.source}.",
    ), _table("duckdb_memory() after the run (a snapshot, not a peak)", ("tag", "memory", "temporary storage"),
              [(t.tag, figure(t.bytes), figure(t.temporary_storage_bytes)) for t in mem.duckdb_memory_after.tags],
        note=f"Tags read: {figure(mem.duckdb_memory_after.status)}.")]))

    ops = profile.operators
    fam = Section("Operator families", paragraphs=[f"Plan shape: {ops.shape or 'no plan'}; nodes: {figure(ops.node_count)}.",
                                                   ops.timing_note])
    fam.tables.append(_table("Families by share of thread-summed cpu_time", ("family", "cpu share", "thread ms", "nodes"),
                             [(f.family, figure(f.cpu_share), figure(f.thread_ms), figure(f.nodes)) for f in ops.families],
                             note=ops.timing_note))
    out.append(fam)
    out.append(Section("Top operators", paragraphs=[ops.timing_note], tables=[_table(
        f"Top {len(ops.top)} nodes by own thread time", ("operator", "type", "family", "depth", "own thread ms", "cpu ms (incl. children)", "rows", "rows scanned", "extra"),
        [(r.name, r.type, r.family, str(r.depth), figure(r.exclusive_ms), figure(r.cpu_ms), figure(r.cardinality),
          figure(r.rows_scanned), r.extra_info)
         for r in ops.top], note=ops.timing_note)]))
    out.append(Section("Repeated predicates", paragraphs=[
        "Identical filter expressions on scan and FILTER nodes, whitespace-normalised."],
        tables=[_table("Repeated filters", ("expression", "nodes"),
                       [(f.expression, figure(f.count)) for f in ops.repeated_filters] or [("none", "")])]))
    fallback = profile.identity.engine.mode == "fallback"
    out.append(Section("Function backends", paragraphs=[FALLBACK_NOTE] if fallback else [], tables=[_table(
        "Which engine runs each function the statement names",
        ("function", "backend", "what runs", "function_type",
         "textual occurrences in the statement (an estimate, not a call count)"),
        [(b.name, b.backend, what_runs(b), b.function_type or "", figure(b.occurrences_in_plan))
         for b in profile.function_backends],
    ), _table(
        "The catalogs compared by name for 'what runs'",
        ("catalog", "names"),
        [("bare DuckDB (no fhir4ds registration)", figure(profile.catalogs.bare_names)),
         ("bundles only", figure(profile.catalogs.bundle_names)),
         ("the profiled connection", figure(profile.catalogs.profiled_names))],
    )]))

    defs = Section("Definitions and attribution", paragraphs=[
        f"Mapping: {figure(profile.mapping_status)}; "
        f"not attributed to any definition: {figure(profile.unattributed_cpu_share)} of the thread-summed cpu_time.",
        "Figures are a plan subtree's thread-summed cpu_time and its share of the statement's; "
        "never wall time. 'estimated' sums the source retrieve CTEs (an upper bound of the "
        "definition's input cost).",
        *_last_cte_note(profile),
    ])
    defs.tables.append(_table(
        "Definitions", ("definition", "attribution", "cpu share", "thread ms", "rows", "CTE bytes", "consumers", "how it was decided"),
        [(d.name, d.attribution_status, figure(d.cpu_share), figure(d.cpu_ms), figure(d.rows), figure(d.bytes),
          ", ".join(d.consumers) or "none", d.reason) for d in profile.definitions],
    ))
    by_bytes = sorted((c for c in profile.ctes if c.bytes.value is not None), key=lambda c: (-int(c.bytes.value), c.name))
    defs.tables.append(_table(
        f"CTEs by size (the {min(CTE_SIZE_LIMIT, len(by_bytes))} largest of {len(profile.ctes)}; text bytes, largest first)",
        ("rank", "CTE", "kind", "bytes", "cpu share", "consumers"),
        [(str(rank), c.name, c.kind, figure(c.bytes), figure(c.cpu_share), ", ".join(c.consumers) or "none")
         for rank, c in enumerate(by_bytes[:CTE_SIZE_LIMIT], start=1)],
        note="Bytes are the length of the CTE's text in the statement, not what the engine stored.",
    ))
    defs.tables.append(_table(
        "CTEs", ("CTE", "kind", "plan node", "consumers", "cpu share", "thread ms", "rows", "bytes"),
        [(c.name, c.kind, "yes" if c.plan_node else ("no" if c.plan_node is False else "unavailable"),
          ", ".join(c.consumers) or "none", figure(c.cpu_share), figure(c.cpu_ms), figure(c.rows), figure(c.bytes))
         for c in profile.ctes],
    ))
    out.append(defs)

    sql = Section("CTE SQL", paragraphs=["Every CTE of the statement, in order."])
    sql.blocks.extend((c.name, (profile.sql or "")[c.start : c.end]) for c in profile.ctes)
    out.append(sql)

    out.append(Section("Limitations", paragraphs=list(profile.limitations)))
    if profile.error is not None:
        out.append(Section("Error", paragraphs=[f"The statement failed at {profile.error.stage}: "
                                                 f"{profile.error.exception_type}: {profile.error.message}"]))
    return out


# ---------------------------------------------------------------------------
# renderers
# ---------------------------------------------------------------------------


def md_cell(text: str) -> str:
    """A text as a Markdown table cell: a pipe is escaped as ``\\|`` (a
    ``function_type`` such as ``macro|scalar`` stays one cell) and a newline
    becomes a space."""
    return text.replace("|", "\\|").replace("\n", " ")


def _bundles(profile: Profile) -> str:
    engine = profile.identity.engine
    parts = []
    for name in sorted(engine.bundles):
        parts.append(f"{name}: slot {figure(engine.bundles[name].slot)}, sha256 {figure(engine.bundles[name].sha256)}")
    return "bundled extensions: " + ("; ".join(parts) if parts else "none")


def render_markdown(profile: Profile) -> str:
    lines = [banner(profile), ""]
    lines += [
        f"- fhir4ds {profile.tool.fhir4ds_version}; profiler {profile.tool.profile_version}; schema {profile.schema_version}",
        f"- engine mode: {profile.identity.engine.mode}; native flags: {_flags(profile)}",
        f"- statement: {figure(profile.identity.sql.bytes)}; {figure(profile.identity.sql.cte_count)}; "
        f"sha256 {figure(profile.identity.sql.raw_sha256)}; "
        f"whitespace-normalised sha256 {figure(profile.identity.sql.normalized_sha256)}",
        f"- extensions loaded: {', '.join(profile.identity.engine.extensions_loaded) or 'none'}; "
        f"platform {profile.identity.engine.platform}",
        f"- {_bundles(profile)}",
        f"- settings: threads {figure(profile.identity.settings.threads)}, memory limit {figure(profile.identity.settings.memory_limit)}, temp directory {figure(profile.identity.settings.temp_directory)}, "
        f"scalar_subquery_error_on_multiple_rows {figure(profile.identity.settings.scalar_subquery_error_on_multiple_rows)}, "
        f"TimeZone {figure(profile.identity.settings.TimeZone)}",
    ]
    lines.append("")
    for sec in sections(profile):
        lines.append(f"## {sec.title}")
        for p in sec.paragraphs:
            lines += [p, ""]
        for t in sec.tables:
            if t.title:
                lines += [f"**{t.title}**", ""]
            lines.append("| " + " | ".join(t.header) + " |")
            lines.append("|" + "---|" * len(t.header))
            for row in t.rows:
                lines.append("| " + " | ".join(md_cell(c) for c in row) + " |")
            if t.note:
                lines += ["", f"_{t.note}_"]
            lines.append("")
        for label, text in sec.blocks:
            lines += [f"**{label}**", "", "```sql", text, "```", ""]
    return "\n".join(lines).rstrip() + "\n"


def render_html(profile: Profile) -> str:
    e = html.escape

    def para(text: str) -> str:
        return f"<p>{e(text)}</p>"

    def table(t: Table) -> str:
        head = "".join(f"<th>{e(h)}</th>" for h in t.header)
        body = "".join("<tr>" + "".join(f"<td>{e(c)}</td>" for c in row) + "</tr>" for row in t.rows)
        note = f"<p class=note>{e(t.note)}</p>" if t.note else ""
        title = f"<h3>{e(t.title)}</h3>" if t.title else ""
        return f"{title}<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>{note}"

    parts = [
        "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">",
        f"<title>{e('fhir4ds profile ' + str(profile.identity.workload.get('workload_id')))}</title>",
        f"<h1>{e(banner(profile))}</h1>",
        para(f"fhir4ds {profile.tool.fhir4ds_version}; profiler {profile.tool.profile_version}; "
             f"schema {profile.schema_version}; engine mode {profile.identity.engine.mode}; native flags "
             f"{_flags(profile)}; statement {figure(profile.identity.sql.bytes)}, "
             f"{figure(profile.identity.sql.cte_count)}; sha256 {figure(profile.identity.sql.raw_sha256)}; "
             f"whitespace-normalised sha256 {figure(profile.identity.sql.normalized_sha256)}"),
        para(f"Extensions loaded: {', '.join(profile.identity.engine.extensions_loaded) or 'none'}; platform "
             f"{profile.identity.engine.platform}. {_bundles(profile)}."),
        para(f"Settings: threads {figure(profile.identity.settings.threads)}, memory limit "
             f"{figure(profile.identity.settings.memory_limit)}, temp directory {figure(profile.identity.settings.temp_directory)}, scalar_subquery_error_on_multiple_rows "
             f"{figure(profile.identity.settings.scalar_subquery_error_on_multiple_rows)}, TimeZone "
             f"{figure(profile.identity.settings.TimeZone)}."),
    ]
    for sec in sections(profile):
        parts.append(f"<h2>{e(sec.title)}</h2>")
        parts += [para(p) for p in sec.paragraphs]
        parts += [table(t) for t in sec.tables]
        for label, text in sec.blocks:
            parts.append(f"<details><summary>{e(label)}</summary><pre>{e(text)}</pre></details>")
    parts.append("</html>")
    return "\n".join(parts)


def render_reports(profile: Profile) -> tuple[str, str]:
    """``(profile.md, index.html)`` texts of one profile; the caller writes them."""
    return render_markdown(profile), render_html(profile)
