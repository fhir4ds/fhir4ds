"""Coverage-guided clinical test case generation (AMUX-309).

Deterministic, seeded mutations over authored FHIR fixtures to exercise the
decisions a CQL measure contains, with honest reporting of what the engine's
evidence can and cannot show. Nothing here labels an expected outcome: the
engine's result is recorded as *observed* for human review.
"""

from .coverage import CoverageObservation, CoverageReport, compute, observe_patient
from .decisionpoints import (
    DecisionPoint,
    DecisionPointSet,
    extract_decision_points,
    extract_from_measure_workspace,
)
from .generate import GenerateOptions, GenerateResult, generate_candidates
from .mutations import (
    MUTATION_NAMES,
    Edit,
    MutationContext,
    MutationResult,
    apply_edits,
    apply_mutation,
)
from .records import Candidate, GenerateStats

__all__ = [
    "Candidate",
    "CoverageReport",
    "DecisionPoint",
    "DecisionPointSet",
    "Edit",
    "GenerateOptions",
    "GenerateResult",
    "GenerateStats",
    "MUTATION_NAMES",
    "MutationContext",
    "MutationResult",
    "CoverageObservation",
    "apply_edits",
    "apply_mutation",
    "compute",
    "extract_decision_points",
    "extract_from_measure_workspace",
    "generate_candidates",
    "observe_patient",
]
