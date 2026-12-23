"""The dependency listing (RT-E): the DAG the generator declares, cross-checked against dbt's own.

Source of truth here is the public ``fhir4ds.dbt.DbtProject.dependencies``. dbt writes its own
view of the same graph to ``target/manifest.json`` after a run; the two must agree, which is
itself a parity check of one graph reached two ways.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import common
from .routes import dbt_manifest


def render_listing(dependencies: dict[str, tuple[str, ...] | list[str]], schema: str) -> dict:
    """Pure: a Markdown table and a Mermaid graph of ``model -> models it depends on``."""
    deps = {name: list(parents) for name, parents in dependencies.items()}
    lines = ["| model | depends on |", "|---|---|"]
    for name in sorted(deps):
        lines.append(f"| `{schema}.{name}` | {', '.join(f'`{p}`' for p in deps[name]) or '(source table)'} |")
    mermaid = ["graph LR"] + [f"  {p} --> {name}" for name in sorted(deps) for p in deps[name]]
    return {"markdown": "\n".join(lines) + "\n", "mermaid": "\n".join(mermaid) + "\n",
            "models": len(deps), "edges": sum(len(p) for p in deps.values()),
            "roots": sorted(n for n, p in deps.items() if not p)}


def cross_check(dependencies: dict, dbt_parents: dict) -> dict:
    """Pure: the declared DAG and dbt's manifest must name the same parents for every model."""
    declared = {name: sorted(parents) for name, parents in dependencies.items()}
    seen = {name: sorted(parents) for name, parents in dbt_parents.items()}
    differences = {name: {"declared": declared.get(name), "dbt": seen.get(name)}
                   for name in sorted(set(declared) | set(seen)) if declared.get(name) != seen.get(name)}
    return {"equal": not differences, "differences": differences, "models": len(declared)}
