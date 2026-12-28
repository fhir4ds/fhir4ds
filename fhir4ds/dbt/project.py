"""Render a fhir4ds composition manifest as a dbt project (AMUX-313 feasibility pilot).

The composition plan (``fhir4ds.viewdef.runner.build_composition_plan``) is the
authority. This module turns each of its steps into one dbt model whose SQL body is
the artifact **verbatim** — no rewriting, no ``ref()`` inside SQL — and declares the
inter-model dependencies dbt needs in ``-- depends_on`` headers taken from the
composition's own dependency graph.

dbt itself is not imported here: the generator is pure, and running the result needs
``dbt-duckdb`` plus the connection plugin in :mod:`fhir4ds.dbt.plugin`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from fhir4ds.viewdef.errors import ParseError
from fhir4ds.viewdef.runner import (
    build_composition_plan,
    infer_view_dependencies,
    load_manifest,
    reads_relation,
    referenced_tables,
    render_view_sqls,
)

from . import templates

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SOURCE_NAME = "fhir4ds"


class DbtProjectError(ValueError):
    """The manifest cannot be rendered as a dbt project (typed, user-facing)."""


@dataclass(frozen=True)
class DbtModel:
    """One dbt model: a composition step kept verbatim plus its declared dependencies."""

    name: str
    kind: str  # "view" | "sqlquery"
    stem: str
    depends_on: tuple[str, ...]
    sql: str
    reads_source: bool  # the model reads the FHIR source table itself


@dataclass(frozen=True)
class DbtProject:
    schema: str
    project_name: str
    source_schema: str
    source_table: str
    models: tuple[DbtModel, ...]
    files: Mapping[str, str] = field(default_factory=dict)

    @property
    def dependencies(self) -> dict[str, tuple[str, ...]]:
        """Model name -> the models it depends on (the dbt DAG this project declares)."""
        return {model.name: model.depends_on for model in self.models}


def default_project_name(manifest_path: Path | str) -> str:
    """``fhir4ds_<manifest directory name>`` with non-identifier characters as ``_``."""
    stem = re.sub(r"[^A-Za-z0-9_]", "_", Path(manifest_path).parent.name)
    return f"fhir4ds_{stem}"


def build_dbt_project(
    manifest_path: Path | str,
    source_table: str = "resources",
    project_name: str | None = None,
) -> DbtProject:
    """Build every file of the dbt project for ``manifest_path`` without writing it."""
    manifest_path = Path(manifest_path)
    name = project_name or default_project_name(manifest_path)
    if not _is_identifier(name):
        raise DbtProjectError(
            f"project name {name!r} is not a dbt project identifier "
            "(letters, digits and underscores, not starting with a digit)"
        )
    source_parts = str(source_table).split(".") if isinstance(source_table, str) else []
    if len(source_parts) > 2 or not all(_is_identifier(p) for p in source_parts):
        raise DbtProjectError(
            f"source table {source_table!r} must be `[schema.]table` with identifier parts"
        )
    source_schema = source_parts[0] if len(source_parts) == 2 else "main"
    source_name = source_parts[-1]

    try:
        manifest = load_manifest(manifest_path)
    except ParseError as exc:
        # The dbt package exports ONE error type for its callers.
        raise DbtProjectError(f"composition manifest: {exc}") from exc
    schema = manifest.get("view_schema", "omop")
    if not _is_identifier(schema):
        # The schema becomes a directory name, a YAML value and a Jinja string
        # argument: only a plain identifier is safe in all three (PR121-R01).
        raise DbtProjectError(
            f"the manifest's view_schema {schema!r} is not a plain identifier "
            "(letters, digits and underscores, not starting with a digit); "
            "the dbt template cannot render it"
        )
    plan = build_composition_plan(manifest_path)
    vd_dir = manifest_path.parent

    _reject_unsupported(plan["steps"])
    supported = [step for step in plan["steps"] if _unsupported_reason(step) is None]
    if not supported:
        raise DbtProjectError(f"composition manifest {str(manifest_path)!r} has no steps")
    try:
        bodies = {
            row["name"]: row["sql"]
            for row in render_view_sqls(
                {"schema": schema, "steps": supported}, vd_dir, source_table
            )
        }
        all_stems = list(manifest.get("views", {}).keys())
        join_targets = infer_view_dependencies(vd_dir, all_stems)
    except ParseError as exc:
        raise DbtProjectError(f"composition manifest {str(manifest_path)!r}: {exc}") from exc
    output_set = {_output_name(step) for step in supported}

    models: list[DbtModel] = []
    for step in supported:
        output = _output_name(step)
        if not _is_identifier(output):
            raise DbtProjectError(
                f"composition step {step.get('stem') or output!r} writes table {output!r}, "
                "which is not a dbt model identifier"
            )
        if step["type"] == "view":
            deps = tuple(d for d in join_targets.get(step["stem"], []) if d in output_set)
            kind, reads_source = "view", True
        else:
            deps = tuple(sorted(referenced_tables(step["sql"], schema, output_set)))
            kind = "sqlquery"
            # A SQLQuery may read the FHIR source directly (PR121-R05): that is a
            # dependency on the dbt source, declared like a view's.
            reads_source = reads_relation(step["sql"], source_schema, source_name)
        models.append(
            DbtModel(
                name=output,
                kind=kind,
                stem=step["stem"],
                depends_on=deps,
                sql=bodies[output] if kind == "view" else step["sql"],
                reads_source=reads_source,
            )
        )
    if source_schema == schema and source_name in {model.name for model in models}:
        raise DbtProjectError(
            f"source table {source_schema}.{source_name} would collide with the model "
            f"of the same name in the same schema; stage the source elsewhere "
            "(--source-table <schema>.<table>)"
        )

    project = DbtProject(
        schema=schema,
        project_name=name,
        source_schema=source_schema,
        source_table=source_name,
        models=tuple(models),
    )
    files: dict[str, str] = {
        "dbt_project.yml": templates.dbt_project_yml(project),
        "profiles.yml": templates.profiles_yml(project),
        ".gitignore": templates.gitignore(),
        "macros/fhir4ds_guard.sql": templates.guard_macro(),
        "models/sources.yml": templates.sources_yml(project),
        "README.md": templates.readme(project),
    }
    for model in models:
        files[f"models/{schema}/{model.name}.sql"] = templates.model_sql(project, model)
    return replace(project, files=files)


def write_dbt_project(project: DbtProject, out: Path | str) -> list[Path]:
    """Write every file of ``project`` under ``out`` and return the paths written.

    Every destination is validated before anything is created, so an unsafe
    ``files`` mapping writes nothing (PR121-R01).
    """
    root = Path(out)
    targets = [(relative, _contained(root, relative)) for relative in sorted(project.files)]
    root.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for relative, target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(project.files[relative], encoding="utf-8")
        written.append(target)
    return written


def _is_identifier(value: object) -> bool:
    """Whole-string identifier check (``re.match`` alone accepts a trailing newline)."""
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _contained(root: Path, relative: str) -> Path:
    """Resolve ``relative`` under ``root``, refusing anything that leaves it."""
    reason = None
    if not isinstance(relative, str) or not relative:
        reason = "empty or not a string"
    elif PurePosixPath(relative).is_absolute() or PureWindowsPath(relative).is_absolute():
        reason = "absolute"
    elif "\\" in relative or re.match(r"^[A-Za-z]:", relative):
        reason = "absolute"
    elif ".." in PurePosixPath(relative).parts:
        reason = "a parent-directory reference"
    if reason is None:
        resolved_root = os.path.realpath(root)
        target = Path(os.path.realpath(os.path.join(resolved_root, relative)))
        if target == Path(resolved_root) or resolved_root != os.path.commonpath(
            [resolved_root, str(target)]
        ):
            reason = "a symlink or path that leaves the project directory"
    if reason is not None:
        raise DbtProjectError(
            f"refusing to write {relative!r}: it is {reason}, so the file would land "
            "outside the project directory"
        )
    return target


def _output_name(step: Mapping[str, Any]) -> str:
    return str(step["name"] if step["type"] == "view" else step["table"])


def _unsupported_reason(step: Mapping[str, Any]) -> str | None:
    if step["type"] == "union":
        return "a union step needs column introspection on a live connection"
    if step.get("projection"):
        return "a projected step needs column introspection on a live connection"
    return None


def _reject_unsupported(steps: list[Mapping[str, Any]]) -> None:
    rejected = [
        f"  - {_output_name(s)}: {_unsupported_reason(s)}" for s in steps if _unsupported_reason(s)
    ]
    if rejected:
        raise DbtProjectError(
            "this manifest uses composition features the dbt template does not render:\n"
            + "\n".join(rejected)
            + "\nRun it with fhir4ds.viewdef.runner.run_composition instead."
        )
