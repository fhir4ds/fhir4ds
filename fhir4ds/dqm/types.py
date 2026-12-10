"""Data types for dqm-py."""

from dataclasses import dataclass, field
from enum import Enum


class AuditPersona(str, Enum):
    """Determines how evidence is pruned and narrated per population."""

    INCLUSION = "inclusion"
    EXCLUSION = "exclusion"
    NUMERATOR = "numerator"


class AuditMode(str, Enum):
    """Controls audit granularity."""

    NONE = "none"  # No audit (default)
    POPULATION = "population"  # Population-only: evidence from retrieve CTEs, no expression wrapping
    FULL = "full"  # Full expression wrapping: audit_and/or/leaf macros


class AuditOrStrategy(str, Enum):
    """Controls evidence collection for OR expressions."""

    TRUE_BRANCH = "true_branch"  # Only show evidence from the branch that fired
    ALL = "all"  # Show evidence from both branches regardless


@dataclass
class SupportingEvidenceDef:
    """A cqf-supportingEvidenceDefinition reference from a Measure population."""

    name: str
    cql_expression: str
    description: str | None = None
    code: dict | None = None


@dataclass
class StratifierComponent:
    """One component of a composite Measure stratifier."""

    component_id: str
    code_text: str | None
    cql_expression: str


@dataclass
class StratifierEntry:
    """A Measure group stratifier expression."""

    stratifier_id: str
    code_text: str | None
    cql_expression: str | None = None
    components: list[StratifierComponent] = field(default_factory=list)


@dataclass
class PopulationEntry:
    """A single population within a Measure group."""

    population_code: str
    group_id: str
    cql_expression: str
    audit_persona: AuditPersona
    source_population_id: str | None = None
    supporting_evidence: list[SupportingEvidenceDef] = field(default_factory=list)


@dataclass
class GroupMap:
    """One group from a FHIR Measure, containing populations."""

    group_id: str
    population_basis: str  # "boolean" or resource type like "Encounter"
    source_group_id: str | None = None
    populations: list[PopulationEntry] = field(default_factory=list)
    stratifiers: list[StratifierEntry] = field(default_factory=list)


@dataclass
class PopulationMap:
    """The complete mapping from a FHIR Measure to CQL definitions."""

    measure_id: str
    cql_library_ref: str | None
    groups: list[GroupMap] = field(default_factory=list)
    # QA-D09-003 (v0.0.29): the MEASURE's own canonical (`Measure.url`), which is
    # what `MeasureReport.measure` must carry — `cql_library_ref` is a Library
    # canonical, a different resource type, and every shipped measure has
    # `url != library[0]`. Both are kept: the library ref still identifies the CQL
    # those reports were computed from.
    measure_canonical: str | None = None
