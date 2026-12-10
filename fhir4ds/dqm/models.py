"""Result models for dqm-py."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd

    from .types import PopulationMap


@dataclass
class MeasureResult:
    """Result of a measure evaluation."""

    dataframe: pd.DataFrame
    populations: dict[str, Any]
    parameters: dict[str, Any]
    # The MEASURE canonical (`Measure.url`) — what a MeasureReport publishes in
    # `measure` (FHIR R4 14.15). QA-D09-003 (v0.0.29): this used to carry the CQL
    # Library canonical, a different resource type; the library survives in
    # `cql_library_url`.
    measure_url: str | None = None
    cql_library_url: str | None = None
    # Internal: full population map for export methods
    pop_map: PopulationMap | None = field(default=None, repr=False)

    def per_patient(self, dataframe: "pd.DataFrame") -> "MeasureResult":
        """A copy of this result restricted to one patient's rows.

        REV-010 (v0.0.29): the three writers that emit a per-patient report
        (``batch``, ``hapi_materialization``, ``mongo_materialization``) rebuilt the
        copy by hand and copied only the fields they happened to enumerate, so the
        measure-level IDENTITY fields drifted — ``cql_library_url`` was populated at
        the top level and ``None`` one level down. Every per-patient copy goes
        through here so a new identity field cannot be missed.
        """
        return type(self)(
            dataframe=dataframe,
            populations=self.populations,
            parameters=self.parameters,
            measure_url=self.measure_url,
            cql_library_url=self.cql_library_url,
            pop_map=self.pop_map,
        )
