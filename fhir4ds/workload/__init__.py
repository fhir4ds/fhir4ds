"""Workload-aware data quality: what FHIR data a CQL workload requires.

``fhir4ds.workload`` derives a versioned, machine-readable *workload
contract* from authored CQL and its included libraries
(:func:`extract_workload`). The contract is pure data: no SQL, no patients.
``assess_workload`` answers a contract on a snapshot table (one grouped
DuckDB query per resource type); ``compare_requirements`` compares a contract
with reviewed expected requirements; ``render_listing`` renders it for a
measure author. ``run_baseline`` / ``run_replay`` (``fhir4ds.workload.replay``)
evaluate a workload's populations on a snapshot and replay proposed edits on a
scratch copy. ``build_candidates`` (``fhir4ds.workload.candidates``) keeps
OBSERVED (a field a requirement names is absent on a record) apart from
CANDIDATE (a value derived only from the requirement's expected value, labelled
proposed); only a replay writes CONFIRMED (ADR 0017). ``python -m fhir4ds.workload`` is the ``fhir4ds workload`` command.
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
from .candidates import (
    CANDIDATES_SCHEMA_VERSION,
    CandidateSet,
    build_candidates,
    candidates_from_dict,
    candidates_to_dict,
    observe_absent_fields,
    propose_missing_fields,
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
from .evidence import (
    AbsentField,
    CandidateBasis,
    CandidateRefusal,
    CandidateStatus,
    EvidenceCategory,
    MissingFieldCandidate,
    SiblingSet,
    Sufficiency,
    ValueProvenance,
)
from .extract import ConservationError, extract_workload
from .field_values import FIELD_VALUE_SHAPES, validate_field_value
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
    IMPACTS_SCHEMA_VERSION,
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
    "AbsentField",
    "CANDIDATES_SCHEMA_VERSION",
    "CandidateBasis",
    "CandidateRefusal",
    "CandidateSet",
    "CandidateStatus",
    "Comparison",
    "ConservationError",
    "CoverageGap",
    "CoverageSummary",
    "Dependency",
    "Disagreement",
    "EDIT_OPS",
    "EditError",
    "EvidenceCategory",
    "FIELD_VALUE_SHAPES",
    "GapReason",
    "IMPACTS_SCHEMA_VERSION",
    "IdentityError",
    "InputReason",
    "LISTING_FORMATS",
    "LibraryInfo",
    "LibraryLoader",
    "Match",
    "MissingFieldCandidate",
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
    "SiblingSet",
    "SourceRef",
    "Sufficiency",
    "TerminologyInfo",
    "TerminologyKind",
    "UnavailableInput",
    "ValueProvenance",
    "WorkloadAssessment",
    "WorkloadContract",
    "WorkloadInfo",
    "assess_workload",
    "build_candidates",
    "candidates_from_dict",
    "candidates_to_dict",
    "compare_requirements",
    "contract_from_dict",
    "extract_workload",
    "named_snapshot_identity",
    "normalize_snapshot_identity",
    "observe_absent_fields",
    "propose_missing_fields",
    "render_listing",
    "run_baseline",
    "run_replay",
    "validate_field_value",
    "verify_identity",
    "WorkloadIdentity",
    "file_snapshot_identity",
]
