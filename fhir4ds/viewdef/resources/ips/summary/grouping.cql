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

valueset "Pregnancy Status": 'http://hl7.org/fhir/uv/ips/ValueSet/pregnancy-status-uv-ips'

context Patient

/* --------------------------------------------------------------------------------------- *
 * REQUIRED sections (Composition.section 1..1)
 * --------------------------------------------------------------------------------------- */

/* Problems: "clinical problems or conditions currently being monitored for the patient". */
define "Problems":
  [Condition] C
    where C.clinicalStatus.coding.code.first() in { 'active', 'recurrence', 'relapse' }

/* Allergies: "currently active and any relevant historical allergies and adverse reactions".
   Refuted and erroneous records are not allergies. */
define "Allergies":
  [AllergyIntolerance] A
    where not exists (A.verificationStatus.coding.code V where V in { 'refuted', 'entered-in-error' })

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
    where (exists (O.category.coding.code C where C in { 'laboratory' })
        or exists (O.category.coding.code C where C in { 'imaging' }))

/* One query, because the composer cites a resource once per section: an Observation with a
   laboratory or imaging category, or one that a report groups (which may carry no category
   of its own). (Written as one query rather than a union of two defines: the translator
   lowers `"A" union "B"` to invalid SQL.) */
define "Result Observations":
  [Observation] O
    where O.status <> 'entered-in-error'
      and (exists (O.category.coding.code C where C in { 'laboratory', 'imaging' })
        or ('Observation/' + O.id) in flatten([DiagnosticReport] R return R.result.reference))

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
    where (exists (X.scope.coding.code S where S = 'adr')
        or exists (X.category.coding.code C where C = 'dnr'))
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
  [Condition] C
    where exists (C.clinicalStatus.coding.code S
      where S in { 'inactive', 'resolved', 'remission' })

/* Pregnancy: the status observation and the expected delivery date (LOINC 11779-6). */
define "Pregnancy":
  [Observation] O
    where (O.code in "Pregnancy Status"
        or exists (O.code.coding.code C where C = '11779-6'))
      and O.status <> 'entered-in-error'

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
    where exists (O.category.coding.code C where C = 'social-history')
      and O.status <> 'entered-in-error'

define "Vital Signs":
  [Observation] O
    where exists (O.category.coding.code C where C = 'vital-signs')
      and O.status <> 'entered-in-error'
