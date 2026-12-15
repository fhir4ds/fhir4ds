"""Shared metadata validators for SQL-on-FHIR ViewDefinition root fields."""

import json
from pathlib import Path

VIEWDEFINITION_RESOURCE_TYPE = "https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition"
SHAREABLE_VIEWDEFINITION_PROFILE = (
    "https://sql-on-fhir.org/ig/StructureDefinition/ShareableViewDefinition"
)
TABULAR_VIEWDEFINITION_PROFILE = (
    "https://sql-on-fhir.org/ig/StructureDefinition/TabularViewDefinition"
)

# Every published form of the Shareable/Tabular profile StructureDefinitions
# (upstream sql-on-fhir repo since the profiles were introduced 2026-08-06,
# and the published IG at build.fhir.org/ig/HL7/sql-on-fhir) uses the
# http://hl7.org/fhir/uv/sql-on-fhir/... canonical base. The
# sql-on-fhir.org/ig spellings above are retained for backwards
# compatibility with views authored against this engine's earlier
# recognition table. Profile recognition must accept BOTH canonical forms;
# the official IG examples (e.g. ViewDefinition-ShareablePatientDemographics)
# declare the hl7.org/fhir/uv form.
SHAREABLE_VIEWDEFINITION_PROFILE_CANONICALS = frozenset({
    SHAREABLE_VIEWDEFINITION_PROFILE,
    "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/ShareableViewDefinition",
})
TABULAR_VIEWDEFINITION_PROFILE_CANONICALS = frozenset({
    TABULAR_VIEWDEFINITION_PROFILE,
    "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/TabularViewDefinition",
})

PUBLICATION_STATUS_CODES = frozenset({
    "draft",
    "active",
    "retired",
    "unknown",
})

KNOWN_FHIR_RESOURCE_TYPES = frozenset({
    "Account", "ActivityDefinition", "ActorDefinition", "AdministrableProductDefinition",
    "AdverseEvent", "AllergyIntolerance", "Appointment", "AppointmentResponse",
    "ArtifactAssessment", "AuditEvent", "Basic", "Binary", "BiologicallyDerivedProduct",
    "BiologicallyDerivedProductDispense", "BodyStructure", "Bundle",
    "CapabilityStatement", "CarePlan", "CareTeam", "ChargeItem",
    "ChargeItemDefinition", "Citation", "Claim", "ClaimResponse",
    "ClinicalImpression", "ClinicalUseDefinition", "CodeSystem", "Communication",
    "CommunicationRequest", "CompartmentDefinition", "Composition", "ConceptMap",
    "Condition", "ConditionDefinition", "Consent", "Contract", "Coverage",
    "CoverageEligibilityRequest", "CoverageEligibilityResponse", "DetectedIssue",
    "Device", "DeviceAlert", "DeviceAssociation", "DeviceDefinition", "DeviceDispense",
    "DeviceMetric", "DeviceRequest", "DeviceUsage",
    # Not in the current spec value set (deprecated in later FHIR versions) but a valid R4
    # resource and the required type of the IPS Medical Devices section.
    "DeviceUseStatement", "DiagnosticReport",
    "DocumentReference", "Encounter", "EncounterHistory", "Endpoint",
    "EnrollmentRequest", "EnrollmentResponse", "EpisodeOfCare",
    "EventDefinition", "Evidence", "EvidenceReport", "EvidenceVariable",
    "ExampleScenario", "ExplanationOfBenefit", "FamilyMemberHistory", "Flag",
    "FormularyItem", "GenomicStudy", "Goal", "GraphDefinition", "Group",
    "GuidanceResponse", "HealthcareService", "ImagingSelection", "ImagingStudy",
    "Immunization", "ImmunizationEvaluation", "ImmunizationRecommendation",
    "ImplementationGuide", "Ingredient", "InsurancePlan", "InventoryItem",
    "InventoryReport", "Invoice", "Library", "Linkage", "List", "Location",
    "ManufacturedItemDefinition", "Measure", "MeasureReport", "Medication",
    "MedicationAdministration", "MedicationDispense", "MedicationKnowledge",
    "MedicationRequest", "MedicationStatement", "MedicinalProductDefinition",
    "MessageDefinition", "MessageHeader", "MolecularSequence", "NamingSystem",
    "NutritionIntake", "NutritionOrder", "NutritionProduct", "Observation",
    "ObservationDefinition", "OperationDefinition", "OperationOutcome",
    "Organization", "OrganizationAffiliation", "PackagedProductDefinition",
    "Parameters", "Patient", "PaymentNotice", "PaymentReconciliation",
    "Permission", "Person", "PlanDefinition", "Practitioner",
    "PractitionerRole", "Procedure", "Provenance", "Questionnaire",
    "QuestionnaireResponse", "RegulatedAuthorization", "RelatedPerson",
    "RequestOrchestration", "Requirements", "ResearchStudy", "ResearchSubject",
    "RiskAssessment", "Schedule", "SearchParameter", "ServiceRequest", "Slot",
    "Specimen", "SpecimenDefinition", "StructureDefinition", "StructureMap",
    "Subscription", "SubscriptionStatus", "SubscriptionTopic", "Substance",
    "SubstanceDefinition", "SubstanceNucleicAcid", "SubstancePolymer",
    "SubstanceProtein", "SubstanceReferenceInformation", "SubstanceSourceMaterial",
    "SupplyDelivery", "SupplyRequest", "Task", "TerminologyCapabilities",
    "TestPlan", "TestReport", "TestScript", "Transport", "ValueSet",
    "VerificationResult", "VisionPrescription",
})


FHIR_VERSION_CODES = frozenset({
    # Required binding http://hl7.org/fhir/ValueSet/FHIR-version as published
    # in the FHIR code system the SQL-on-FHIR IG (3.0.0-ballot) builds on
    # (fhirVersion 6.0.0-ballot5). The value set includes the code system
    # with no filter, so BOTH hierarchy levels are in-scope: the
    # "[publication].[major]" parents (e.g. "4.0", "6.0") and every child
    # concept carrying the full version string (e.g. "4.0.1", "5.0.0",
    # "6.0.0", milestone suffixes like "4.3.0-cibuild",
    # "5.0.0-draft-final", "6.0.0-ballot4", and the pre-1.0 "0.0.8x"
    # codes). Source: http://hl7.org/fhir/ValueSet/FHIR-version and
    # CodeSystem/FHIR-version (6.0.0-ballot4), verified 2026-08-23.
    "0.01", "0.05", "0.06", "0.11",
    "0.0", "0.0.80", "0.0.81", "0.0.82",
    "0.4", "0.4.0",
    "0.5", "0.5.0",
    "1.0", "1.0.0", "1.0.1", "1.0.2",
    "1.1", "1.1.0",
    "1.4", "1.4.0",
    "1.6", "1.6.0",
    "1.8", "1.8.0",
    "3.0", "3.0.0", "3.0.1", "3.0.2",
    "3.3", "3.3.0",
    "3.5", "3.5.0",
    "4.0", "4.0.0", "4.0.1",
    "4.1", "4.1.0",
    "4.2", "4.2.0",
    "4.3", "4.3.0", "4.3.0-cibuild", "4.3.0-snapshot1",
    "4.4", "4.4.0",
    "4.5", "4.5.0",
    "4.6", "4.6.0",
    "5.0", "5.0.0", "5.0.0-cibuild", "5.0.0-snapshot1",
    "5.0.0-snapshot2", "5.0.0-ballot", "5.0.0-snapshot3",
    "5.0.0-draft-final",
    "6.0", "6.0.0", "6.0.0-ballot1", "6.0.0-ballot2",
    "6.0.0-ballot3", "6.0.0-ballot4",
})

# Every FHIR type name the engine's R4 model knows: primitives, data types and
# resources. `Library.parameter.type` is required-bound to the FHIRTypes value
# set ("a FHIR type, including resources and data types"), so the PARSER must
# accept any of them — while only the primitive registry
# (`types.fhir_type_to_duckdb`) can be BOUND, which is where a type this runtime
# cannot cast is refused, by name (v0.0.28 QA-11-002).
#
# Read from the generated model metadata (`fhirpath/models/r4/type2Parent.json`,
# 209 types, the same file `fhirpath` and the CQL translator load) rather than
# retyped here, so a model refresh moves every consumer together.
_R4_MODEL_DIR = Path(__file__).resolve().parent.parent / "fhirpath" / "models" / "r4"


def _load_r4_model(name: str) -> dict:
    path = _R4_MODEL_DIR / name
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:  # pragma: no cover - packaging guard
        raise RuntimeError(
            f"fhir4ds: the FHIR R4 model metadata {path} could not be read ({exc}); "
            "the installed package is incomplete"
        ) from exc


KNOWN_FHIR_TYPE_NAMES = frozenset(_load_r4_model("type2Parent.json"))


def is_known_fhir_type(name: object) -> bool:
    """True when ``name`` is a FHIR type of the R4 model (FHIR type names are case-sensitive)."""
    return isinstance(name, str) and name in KNOWN_FHIR_TYPE_NAMES
