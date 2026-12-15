library IPSGrouping version '0.1.0'

using FHIR

/*
  Which of a patient's resources belong in which IPS section.

  THE CONTRACT is the IPS 2.0.1 section code: every define below is named for one of the
  sixteen Composition.section slices, and the composer (a SQLQuery) only knows codes.

  WHAT THIS LIBRARY DOES NOT DECIDE. The IG gives no rules for what is relevant in a summary
  ("Generation and Data Inclusion": a server or practitioner may apply logical rules; the IG
  defines none). Every rule here is therefore THIS PROJECT'S DEFAULT, chosen to be simple,
  structural and overridable:

  * classification is by resource type and by the FHIR `category` the resource already carries,
    which the IPS profiles require anyway;
  * nothing is filtered by a large terminology binding, because the IPS value sets for problems,
    procedures and medications are INTENSIONAL (every descendant of a SNOMED concept) and a
    resource of the right type is, in practice, already inside them;
  * `entered-in-error` is never summarised.

  A clinical team replaces a rule by editing one define. Nothing else changes.
*/

// "Pregnancy Status" (the four SNOMED status *value* codes) is intentionally NOT declared
// here: it belongs to Observation.value, and testing Observation.code against it was the
// original defect. The composer does not classify by value.
valueset "EDD Method": 'http://hl7.org/fhir/uv/ips/ValueSet/edd-method-uv-ips'
valueset "Pregnancy Outcome": 'http://hl7.org/fhir/uv/ips/ValueSet/pregnancies-summary-uv-ips'

context Patient

/* --------------------------------------------------------------------------------------- *
 * REQUIRED sections (Composition.section 1..1)
 * --------------------------------------------------------------------------------------- */

/* Problems / Past Problems: both sections target the SAME profile, Condition-uv-ips, whose
   verificationStatus is a modifier because "refuted" and "entered-in-error" mark the
   condition as not valid. General Principles names ignoring it a patient-safety case, so a
   refuted condition is neither a current problem nor a past one. One define, used by both
   sections' rules, so the two can never drift apart again. */
define "Valid Conditions":
  [Condition] C
    where not exists (C.verificationStatus.coding.code intersect { 'refuted', 'entered-in-error' })

/* Problems: "clinical problems or conditions currently being monitored for the patient". */
define "Problems":
  "Valid Conditions" C
    where exists (C.clinicalStatus.coding.code intersect { 'active', 'recurrence', 'relapse' })

/* Allergies: "currently active and any relevant historical allergies and adverse reactions".
   Refuted and erroneous records are not allergies. */
define "Allergies":
  [AllergyIntolerance] A
    where not exists (A.verificationStatus.coding.code intersect { 'refuted', 'entered-in-error' })

/* Medication Summary: "documented ... as MedicationStatement or MedicationRequest". A default
   for "relevant": anything not inactive or erroneous. A STOPPED statement is kept, because the
   official IPS examples list stopped statements as medication history. */
define "Medication Statements":
  [MedicationStatement] M
    where not exists (M.status S where S in { 'inactive', 'entered-in-error' })

define "Medication Requests":
  [MedicationRequest] M
    where not exists (M.status S
      where S in { 'stopped', 'cancelled', 'draft', 'entered-in-error' })
      // MedicationRequest-uv-ips: doNotPerform carries patternBoolean false (0..1) - a
      // negated order says "medication the patient should NOT take", which is not a
      // medication summary entry.
      and Coalesce(M.doNotPerform, false) = false

/* --------------------------------------------------------------------------------------- *
 * RECOMMENDED sections
 * --------------------------------------------------------------------------------------- */

define "Immunizations":
  [Immunization] I where I.status <> 'entered-in-error'

/* Results: laboratory, pathology and radiology, plus any report that groups them. */
define "Diagnostic Reports":
  [DiagnosticReport] R where R.status <> 'entered-in-error'

define "Laboratory Results":
  [Observation] O
    where O.status <> 'entered-in-error'
      and ('laboratory' in O.category.coding.code or 'imaging' in O.category.coding.code)

/* Uncategorized observations cited by a valid DiagnosticReport (supports relative Type/id
   and case-insensitive urn:uuid: references). Kept separate from Laboratory Results so
   categorized lab/imaging observations never incur a DiagnosticReport scan. */
define "Diagnostic Report Observations":
  [Observation] O
    where O.status <> 'entered-in-error'
      and not ('laboratory' in O.category.coding.code or 'imaging' in O.category.coding.code)
      and exists (
        [DiagnosticReport] R
          where R.status <> 'entered-in-error'
            and (('Observation/' + O.id) in R.result.reference
              or ('urn:uuid:' + O.id) in R.result.reference
              or ('urn:uuid:' + Lower(O.id)) in R.result.reference
              or ('urn:uuid:' + Upper(O.id)) in R.result.reference
              or ('URN:UUID:' + Lower(O.id)) in R.result.reference
              or ('URN:UUID:' + Upper(O.id)) in R.result.reference))

/* Combined result observations for the Results section. */
define "Result Observations":
  "Laboratory Results" union "Diagnostic Report Observations"

define "Procedures":
  [Procedure] P where P.status <> 'entered-in-error'

define "Medical Devices":
  [DeviceUseStatement] D where D.status <> 'entered-in-error'

/* --------------------------------------------------------------------------------------- *
 * OPTIONAL sections
 * --------------------------------------------------------------------------------------- */

/* Advance Directives: a Consent scoped as an advance directive, or categorised as a
   do-not-resuscitate order. (The official examples file a DNR consent with scope
   "treatment" under this section, so scope alone would miss it.) */
define "Advance Directives":
  [Consent] X
    where ('adr' in X.scope.coding.code or 'dnr' in X.category.coding.code)
      and X.status <> 'entered-in-error'

define "Alerts":
  [Flag] F
    where F.status = 'active'
      and not exists (F.status S where S = 'entered-in-error')

define "Functional Status":
  [ClinicalImpression] C where C.status <> 'entered-in-error'

/* Past Problems: "conditions the patient suffered from in the past that are no longer tracked
   in the Problem List". The boundary with "Problems" is clinicalStatus. Remission belongs
   here: the official examples file a cancer in remission under Past Problems. */
define "Past Problems":
  "Valid Conditions" C
    where exists (C.clinicalStatus.coding.code intersect { 'inactive', 'resolved', 'remission' })

/* Pregnancy: the IG defines exactly three Observation profiles for this section, each
   with a LOINC code it constrains by pattern or required binding, so no value set is left
   to invent (Composition-uv-ips, sectionPregnancyHx.entry: pregnancyStatus | pregnancyOutcome):
     * status   Observation-pregnancy-status-uv-ips  - patternCodeableConcept: LOINC 82810-3
     * EDD      Observation-pregnancy-edd-uv-ips     - code in "EDD Method" (required)
     * outcome  Observation-pregnancy-outcome-uv-ips - code in "Pregnancy Outcome" (required)
   These Observations carry NO Observation.category, which is why a category rule never
   found them. The status code is matched with its SYSTEM because the profile constrains
   both: "82810-3" is only this concept when it is LOINC's. */
define "Pregnancy Observations":
  [Observation] O
    where (exists (O.code.coding C
            where C.system = 'http://loinc.org' and C.code = '82810-3')
        or O.code in "EDD Method"
        or O.code in "Pregnancy Outcome")
      and O.status <> 'entered-in-error'

/* The section's own entries are the status and outcome observations. An EDD observation
   reaches the section as a MEMBER of its status observation (hasMember), and the composer
   already carries a member inside the Bundle; listing it again as a section entry would
   duplicate it. A standalone EDD that no valid status observation cites is still an entry -
   otherwise it would be dropped from the summary.
   (Parentheses around `in` are required in CQL 1.5: unary `not` binds tighter than `in`.) */
define "Pregnancy":
  "Pregnancy Observations" O
    where not (O.code in "EDD Method")
      or not exists (
        [Observation] S
          where S.status <> 'entered-in-error'
            and exists (S.code.coding C where C.system = 'http://loinc.org' and C.code = '82810-3')
            and (('Observation/' + O.id) in S.hasMember.reference
              or ('urn:uuid:' + O.id) in S.hasMember.reference
              or ('urn:uuid:' + Lower(O.id)) in S.hasMember.reference
              or ('urn:uuid:' + Upper(O.id)) in S.hasMember.reference
              or ('URN:UUID:' + Lower(O.id)) in S.hasMember.reference
              or ('URN:UUID:' + Upper(O.id)) in S.hasMember.reference))

/* Patient Story: "narrative text along with optional resources ... Any resource type may be
   used". There is no structural rule that could find one, so this section is narrative-only
   by default and nothing is assigned to it. */

define "Care Plans":
  [CarePlan] P
    where not exists (P.status S where S in { 'cancelled', 'entered-in-error', 'draft' })

define "Immunization Recommendations":
  [ImmunizationRecommendation]

define "Social History":
  [Observation] O
    where 'social-history' in O.category.coding.code
      and O.status <> 'entered-in-error'

define "Vital Signs":
  [Observation] O
    where 'vital-signs' in O.category.coding.code
      and O.status <> 'entered-in-error'
