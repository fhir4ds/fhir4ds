# IPS demo corpus

`resources.ndjson` holds the **official** example documents from
`hl7.fhir.uv.ips#2.0.1` (IG 2.0.1 STU 2, FHIR R4 4.0.1), one Bundle per line:

| Bundle | why it is here |
|---|---|
| `bundle-minimal` | the smallest thing that is a valid IPS document; `urn:uuid` references |
| `bundle-no-info-required-sections` | the three required sections carry `emptyReason: unavailable` and no entries |
| `bundle-ips-all-sections` | all sixteen sections, relative `Type/id` references against absolute fullUrls |
| `IPS-examples-Bundle-01` | a realistic document; `urn:uuid` references; an empty Plan of Care |
| `IPS-examples-Bundle-with-immunization` | the same document plus an immunizations section |

The IG is published CC0, so redistribution is unencumbered. Do not edit these
files: they are the externally-authored referee, and the point is that we did not
write them.

`resources-synthetic.ndjson` holds **one synthesised** document, and is not an IG
artifact. It exists because the official corpus does not exercise the resource
kinds or shapes that a real document may carry: `MedicationRequest`,
`MedicationAdministration`, `MedicationDispense`, `DiagnosticReport`,
`ImmunizationRecommendation`, `ClinicalImpression`, `DeviceUseStatement`, `Flag`, and an
IPS "No known allergy" entry (`716186003`), which is a statement that the patient has no
allergies and must never be counted as one.

It is structurally conformant: `ips.ips_conformance` reports no findings for it, or for any
of the official examples. (An earlier version carried a nested Results → Laboratory
subsection. IPS does not permit nested sections, so it was flattened.)

## Loading

Load with the same identity rule production uses — `(resourceType, id)`, last
write wins — because a `urn:uuid` fullUrl is only unique **within** a document.
The two `IPS-examples-*` bundles are variants of one summary and share
`urn:uuid` values for their entries, which is exactly the case that makes an
unscoped join double-count.
