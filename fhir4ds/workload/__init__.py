"""Workload-aware data quality: what FHIR data a CQL workload requires.

``fhir4ds.workload`` derives a versioned, machine-readable *workload
contract* from authored CQL and its included libraries
(:func:`extract_workload`). The contract is pure data: no SQL, no patients.
``assess_workload`` answers a contract on a snapshot table (one grouped
DuckDB query per resource type); ``compare_requirements`` compares a contract
with reviewed expected requirements; ``render_listing`` renders it for a
measure author. ``run_baseline`` / ``run_replay`` (``fhir4ds.workload.replay``)
evaluate a workload's populations on a snapshot and replay proposed edits on a
scratch copy. ``python -m fhir4ds.workload`` is the ``fhir4ds workload`` command.
"""

from .assess import (
    ASSESSMENT_SCHEMA_VERSION,
    AssessmentStatus,
    InputReason,
    RequirementAssessment,
    SnapshotIdentity,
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
    Scalar,
    SourceRef,
    TerminologyInfo,
    TerminologyKind,
    WorkloadContract,
    WorkloadInfo,
    contract_from_dict,
)
from .extract import ConservationError, extract_workload
from .identity import (
    IdentityError,
    LibraryLoader,
    WorkloadIdentity,
    file_snapshot_identity,
    named_snapshot_identity,
    normalize_snapshot_identity,
    verify_identity,
)
from .listing import LISTING_FORMATS, render_listing
from .replay import (
    EDIT_OPS,
    REPLAY_STATES,
    EditError,
    PopulationRun,
    ReplayError,
    ReplayFinding,
    ReplayResult,
    run_baseline,
    run_replay,
)

__all__ = [
    "ASSESSMENT_SCHEMA_VERSION",
    "AssessmentStatus",
    "Comparison",
    "ConservationError",
    "CoverageGap",
    "CoverageSummary",
    "Dependency",
    "Disagreement",
    "EDIT_OPS",
    "EditError",
    "GapReason",
    "IdentityError",
    "InputReason",
    "LISTING_FORMATS",
    "LibraryInfo",
    "LibraryLoader",
    "Match",
    "PopulationRun",
    "PredicateInfo",
    "PredicateValue",
    "ProfileInfo",
    "REPLAY_STATES",
    "ReplayError",
    "ReplayFinding",
    "ReplayResult",
    "Requirement",
    "RequirementAssessment",
    "RequirementKind",
    "RequirementStatus",
    "Scalar",
    "SnapshotIdentity",
    "SCHEMA_VERSION",
    "SourceRef",
    "TerminologyInfo",
    "TerminologyKind",
    "UnavailableInput",
    "WorkloadAssessment",
    "WorkloadContract",
    "WorkloadInfo",
    "assess_workload",
    "compare_requirements",
    "contract_from_dict",
    "extract_workload",
    "named_snapshot_identity",
    "normalize_snapshot_identity",
    "render_listing",
    "run_baseline",
    "run_replay",
    "verify_identity",
    "WorkloadIdentity",
    "file_snapshot_identity",
]
