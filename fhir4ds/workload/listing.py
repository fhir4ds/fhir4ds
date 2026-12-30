"""Render a workload contract for a measure author (plan §5.5 "The listing").

The listing is generated from the contract and never hand-edited, so it
cannot drift from what the assessment uses. One section per population (per
definition for a plain library); every requirement on one line, followed by
its dependency paths and, where one exists, the gap that replaced what the
author wrote there.
"""

from __future__ import annotations

import html as _html
import typing as _t

from .contract import CoverageGap, Requirement, WorkloadContract

__all__ = ["LISTING_FORMATS", "render_listing"]

LISTING_FORMATS = ("markdown", "html")

_KIND_ORDER = (
    "resource", "profile", "terminology", "element", "predicate", "reference", "context",
)
_NO_POPULATION = "Not reached from any population"
_ID = tuple[str, str]  # (library, definition)


def _sections(contract: WorkloadContract) -> list[tuple[str, _t.Callable[[_ID, str | None], bool]]]:
    """The sections of the listing, in order, each with its membership test.

    A measure lists one section per population label (sorted); a plain library
    one per definition that something depends on (sorted). Requirements no
    population reaches (measure) close the listing in their own section."""
    labels = sorted({
        dep.population for r in contract.requirements for dep in r.dependency if dep.population
    } | {dep.population for g in contract.gaps for dep in g.dependency if dep.population})
    if labels:
        sections: list[tuple[str, _t.Callable[[_ID, str | None], bool]]] = [
            (label, lambda _definition, population, label=label: population == label)
            for label in labels
        ]
        sections.append((_NO_POPULATION, lambda _definition, population: population is None))
        return sections
    definitions = sorted({
        (dep.library, dep.definition)
        for r in contract.requirements for dep in r.dependency
    } | {(dep.library, dep.definition) for g in contract.gaps for dep in g.dependency})
    return [
        (f'{library}."{definition}"',
         lambda definition, _population, key=(library, definition): definition == key)
        for library, definition in definitions
    ]


def _members(
    items: _t.Sequence[tuple[tuple[_ID, str | None], ...], _t.Any],
    belongs: _t.Callable[[_ID, str | None], bool],
) -> list[_t.Any]:
    return sorted(
        (item for deps, item in items if any(belongs(*dep) for dep in deps)),
        key=lambda item: item.id,
    )


def _sort_key(requirement: Requirement) -> tuple:
    return (
        _KIND_ORDER.index(requirement.kind.value), requirement.resource_type or "",
        requirement.element_path or "", requirement.id,
    )


def _text(value: _t.Any) -> str:
    return "" if value is None else str(value)


def _parts(requirement: Requirement) -> list[tuple[str, str]]:
    """``(label, text)`` parts of the one-line description; empty parts are dropped."""
    parts: list[tuple[str, str]] = [(requirement.kind.value, _text(requirement.resource_type))]
    profile = requirement.profile
    if profile is not None:
        parts.append(("profile", _text(profile.name) + (
            f" ({profile.url})" if profile.url else ""
        )))
    terminology = requirement.terminology
    if terminology is not None:
        version = f" version {terminology.version}" if terminology.version else ""
        if terminology.code is not None:
            label = f"{terminology.kind.value} '{terminology.code}'"
            name = f'"{terminology.id}"' if terminology.kind.value != "code" else _text(terminology.id)
        else:
            label = terminology.kind.value
            name = f'"{terminology.id}"'
        parts.append((
            f"{label}{version}",
            name + (f" ({terminology.url})" if terminology.url else " (no URL declared)"),
        ))
    if requirement.element_path is not None:
        parts.append(("element", requirement.element_path))
    predicate = requirement.predicate
    if predicate is not None:
        parts.append(("predicate", (
            f"{predicate.kind}: {predicate.operator} {_text(predicate.value.text)} "
            f"({predicate.value.type})"
        )))
    if requirement.status.value != "supported":
        parts.append(("status", requirement.status.value))
    return [(label, text) for label, text in parts if text]


def _dependency(dep: _t.Any) -> str:
    via = f" via {' -> '.join(dep.via)}" if dep.via else ""
    return f'{dep.library}."{dep.definition}"{via}'


def _prefix_related(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def _attached_gaps(requirement: Requirement, gaps: _t.Sequence[CoverageGap]) -> list[CoverageGap]:
    """The gaps written where this requirement comes from: same library and
    statement, and the gap's structural path is the requirement's or its prefix
    (or the other way round)."""
    return sorted(
        (
            gap for gap in gaps
            if gap.library == requirement.source.library
            and gap.definition == requirement.source.statement
            and _prefix_related(gap.path, requirement.source.path)
        ),
        key=lambda gap: gap.id,
    )


def _blocks(contract: WorkloadContract) -> list[tuple[str, list[dict[str, _t.Any]]]]:
    """The listing as data: one block per section, each a list of row dicts."""
    requirements = [
        (tuple(((d.library, d.definition), d.population) for d in r.dependency), r)
        for r in contract.requirements
    ]
    gaps = [
        (tuple(((d.library, d.definition), d.population) for d in g.dependency), g)
        for g in contract.gaps
    ]
    blocks: list[tuple[str, list[dict[str, _t.Any]]]] = []
    for title, belongs in _sections(contract):
        rows: list[dict[str, _t.Any]] = []
        section_gaps = _members(gaps, belongs)
        for requirement in sorted(_members(requirements, belongs), key=_sort_key):
            attached = _attached_gaps(requirement, section_gaps)
            rows.append({
                "type": "requirement", "requirement": requirement,
                "parts": _parts(requirement),
                "dependencies": sorted(_dependency(d) for d in requirement.dependency if belongs(
                    (d.library, d.definition), d.population)),
                "gaps": attached,
            })
        attached_ids = {gap.id for row in rows for gap in row["gaps"]}
        for gap in section_gaps:
            if gap.id not in attached_ids:
                rows.append({
                    "type": "gap", "gap": gap,
                    "dependencies": sorted(_dependency(d) for d in gap.dependency if belongs(
                        (d.library, d.definition), d.population)),
                })
        if rows:
            blocks.append((title, rows))
    return blocks


def _gap_text(gap: CoverageGap) -> str:
    return f"{gap.expression_kind} at {gap.path}: {gap.reason.value}"


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
_MD_SPECIALS = set("\\`*_[]<>|")


def _md(text: str) -> str:
    return "".join(f"\\{ch}" if ch in _MD_SPECIALS else ch for ch in text)


def _library_note(lib: _t.Any) -> str:
    """``(called X)`` and, when the include asked for another version, that too."""
    note = f" (called {_md(lib.alias)})" if lib.alias and lib.alias != lib.name else ""
    if lib.declared_version:
        note += f" — include declared version {_md(lib.declared_version)}"
    return note


def _markdown(contract: WorkloadContract) -> str:
    lines = [
        f"# Workload requirements: {_md(contract.workload.id)}",
        "",
        f"Version {_md(contract.workload.version)}"
        + (f" · {_md(contract.workload.canonical)}" if contract.workload.canonical else "")
        + f" · {_md(contract.workload.kind)} · library {_md(contract.workload.library_name)}",
        "",
        "Generated from the workload contract; do not edit. Each requirement names one thing the "
        "workload reads: kind, resource type, profile, terminology, element path and predicate. "
        "A requirement reached through two populations is listed under both.",
        "",
        "Libraries: " + ", ".join(
            f"{_md(lib.name)} {_md(lib.version or '')}".rstrip() + _library_note(lib)
            for lib in contract.libraries
        ) + ".",
        "",
    ]
    for title, rows in _blocks(contract):
        lines += [f"## {_md(title)}", ""]
        for row in rows:
            if row["type"] == "requirement":
                requirement = row["requirement"]
                description = " · ".join(f"{_md(label)} {_md(text)}" for label, text in row["parts"])
                lines.append(f"- {description}  ")
                lines.append(f"  requirement `{requirement.id}`")
                for dependency in row["dependencies"]:
                    lines.append(f"  - reached from {_md(dependency)}")
                for gap in row["gaps"]:
                    lines.append(f"  - **not carried** — {_md(_gap_text(gap))} (gap `{gap.id}`)")
            else:
                gap = row["gap"]
                lines.append(f"- **not carried** — {_md(_gap_text(gap))} (gap `{gap.id}`)")
                for dependency in row["dependencies"]:
                    lines.append(f"  - reached from {_md(dependency)}")
        lines.append("")
    lines += [
        f"{len(contract.requirements)} requirements · {len(contract.gaps)} gaps not carried · "
        f"{contract.coverage.definitions_total} definitions "
        f"({contract.coverage.fully_supported} fully supported, "
        f"{contract.coverage.unsupported} unsupported).",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------
def _h(text: _t.Any) -> str:
    return _html.escape(_text(text))


def _html_listing(contract: WorkloadContract) -> str:
    out = [
        "<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">",
        f"<title>Workload requirements: {_h(contract.workload.id)}</title>",
        f"<h1>Workload requirements: {_h(contract.workload.id)}</h1>",
        f"<p>Version {_h(contract.workload.version)}"
        + (f" · {_h(contract.workload.canonical)}" if contract.workload.canonical else "")
        + f" · {_h(contract.workload.kind)} · library {_h(contract.workload.library_name)}</p>",
        "<p>Generated from the workload contract; do not edit. A requirement reached through two "
        "populations is listed under both.</p>",
        "<ul>" + "".join(
            f"<li>{_h(lib.name)} {_h(lib.version)}{_h(_library_note(lib))}</li>"
            for lib in contract.libraries
        ) + "</ul>",
    ]
    for title, rows in _blocks(contract):
        out.append(f"<h2>{_h(title)}</h2><ul>")
        for row in rows:
            if row["type"] == "requirement":
                parts = " · ".join(f"{_h(label)} {_h(text)}" for label, text in row["parts"])
                out.append(
                    f"<li>{parts} <code>requirement {_h(row['requirement'].id)}</code><ul>"
                    + "".join(f"<li>reached from {_h(d)}</li>" for d in row["dependencies"])
                    + "".join(
                        f"<li><strong>not carried</strong> — {_h(_gap_text(gap))} "
                        f"<code>gap {_h(gap.id)}</code></li>" for gap in row["gaps"]
                    )
                    + "</ul></li>"
                )
            else:
                gap = row["gap"]
                out.append(
                    f"<li><strong>not carried</strong> — {_h(_gap_text(gap))} "
                    f"<code>gap {_h(gap.id)}</code><ul>"
                    + "".join(f"<li>reached from {_h(d)}</li>" for d in row["dependencies"])
                    + "</ul></li>"
                )
        out.append("</ul>")
    out.append(
        f"<p>{len(contract.requirements)} requirements · {len(contract.gaps)} gaps not carried · "
        f"{contract.coverage.definitions_total} definitions.</p></html>"
    )
    return "\n".join(out) + "\n"


def render_listing(contract: WorkloadContract, *, format: str = "markdown") -> str:
    """The listing of a contract as text.

    ``format`` is ``markdown`` (default) or ``html``; every value that comes
    from the CQL is escaped for the format, so hostile text cannot inject
    markup. The output is deterministic for a contract.
    """
    if format == "markdown":
        return _markdown(contract)
    if format == "html":
        return _html_listing(contract)
    raise ValueError(f"unknown listing format {format!r}; expected one of {LISTING_FORMATS}")
