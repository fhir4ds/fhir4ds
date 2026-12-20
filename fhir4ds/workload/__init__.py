"""Workload-aware data quality: what FHIR data a CQL workload requires.

``fhir4ds.workload`` derives a versioned, machine-readable *workload
contract* from authored CQL and its included libraries
(:func:`extract_workload`). The contract is pure data: no SQL, no patients.
``assess_workload`` answers a contract on a snapshot table (one grouped
DuckDB query per resource type); ``compare_requirements`` compares a contract
with reviewed expected requirements. ``python -m fhir4ds.workload`` is the
``fhir4ds workload`` command.
"""

from .assess import (
    ASSESSMENT_SCHEMA_VERSION,
    AssessmentStatus,
    InputReason,
    RequirementAssessment,
    UnavailableInput,
    WorkloadAssessment,
    assess_workload,
)
from .compare import Comparison, Disagreement, Match, compare_requirements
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
    contract_from_dict,
)
from .extract import ConservationError, LibraryLoader, extract_workload

__all__ = [
    "ASSESSMENT_SCHEMA_VERSION",
    "AssessmentStatus",
    "InputReason",
    "RequirementAssessment",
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
    "UnavailableInput",
    "WorkloadAssessment",
    "assess_workload",
    "compare_requirements",
    "TerminologyInfo",
    "TerminologyKind",
    "WorkloadContract",
    "WorkloadInfo",
    "contract_from_dict",
    "extract_workload",
]
