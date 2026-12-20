"""Workload-aware data quality: what FHIR data a CQL workload requires.

``fhir4ds.workload`` derives a versioned, machine-readable *workload
contract* from authored CQL and its included libraries
(:func:`extract_workload`). The contract is pure data: no SQL, no patients.
Assessment against a snapshot and the report projections are later milestones.
"""

from .contract import (
    SCHEMA_VERSION,
    CoverageGap,
    CoverageSummary,
    Dependency,
    GapReason,
    LibraryInfo,
    PredicateInfo,
    PredicateValue,
    ProfileInfo,
    Requirement,
    RequirementKind,
    RequirementStatus,
    SourceRef,
    TerminologyInfo,
    TerminologyKind,
    WorkloadContract,
    WorkloadInfo,
)
from .compare import Comparison, Disagreement, Match, compare_requirements
from .extract import ConservationError, LibraryLoader, extract_workload

__all__ = [
    "SCHEMA_VERSION",
    "Comparison",
    "ConservationError",
    "CoverageGap",
    "CoverageSummary",
    "Dependency",
    "Disagreement",
    "GapReason",
    "LibraryInfo",
    "LibraryLoader",
    "Match",
    "PredicateInfo",
    "PredicateValue",
    "ProfileInfo",
    "Requirement",
    "RequirementKind",
    "RequirementStatus",
    "SourceRef",
    "compare_requirements",
    "TerminologyInfo",
    "TerminologyKind",
    "WorkloadContract",
    "WorkloadInfo",
    "extract_workload",
]
