"""fhir4ds.dbt — render a composition manifest as a dbt project (AMUX-313 pilot).

``fhir4ds.dbt.project`` is pure and never imports dbt; ``fhir4ds.dbt.plugin`` is the
dbt-duckdb connection plugin that registers the engine when the project is run.
Names are resolved lazily so ``fhir4ds --help`` does not import the viewdef generator.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .project import DbtModel, DbtProject, DbtProjectError, build_dbt_project, write_dbt_project

__all__ = [
    "DbtModel",
    "DbtProject",
    "DbtProjectError",
    "build_dbt_project",
    "write_dbt_project",
]


def __getattr__(name: str):
    if name in __all__:
        from . import project

        return getattr(project, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
