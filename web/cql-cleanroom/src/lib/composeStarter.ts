/**
 * buildStarterComposition — a first SQLQuery composition for THIS workspace.
 *
 * A model-v3 document (Amendment 4): two Views and one Query that depends on both.
 *
 * Rather than shipping a fixed example, "New SQLQuery composition" starts
 * from what is loaded: a view over the dataset's patients, a view over the
 * MeasureReports the measure produces (the same derived ViewDefinition the
 * Views drawer uses), and a query that joins them. That is the point of
 * composing in a CQL Cleanroom — the CQL says who; SQL on FHIR says who they
 * are — and it works for any measure with a dataset.
 */

import type { ComposeDocument } from "../../../shared/compose/composeDocument";

export const STARTER_REPORTS_LABEL = "reports";
export const STARTER_PATIENTS_LABEL = "patients";
/** The starter's Query: the composition's entry (its last node). */
export const STARTER_QUERY_LABEL = "reports_with_demographics";

export function buildStarterComposition(
  reportsView: Record<string, unknown>,
  measureName: string | null,
): ComposeDocument {
  return {
    compose: 3,
    name: "CQL results with patient demographics",
    description: `The MeasureReports produced by ${measureName ?? "the measure"} joined to each patient's demographics. Each name in FROM is a View: 'reports' reads the CQL output, 'patients' reads the loaded dataset.`,
    nodes: [
      {
        kind: "view",
        label: STARTER_REPORTS_LABEL,
        resource: "https://example.org/ViewDefinition/reports",
        source: "measureReports",
        viewDefinition: reportsView,
      },
      {
        kind: "view",
        label: STARTER_PATIENTS_LABEL,
        resource: "https://example.org/ViewDefinition/patients",
        source: "dataset",
        viewDefinition: {
          name: "patients",
          resource: "Patient",
          select: [
            {
              column: [
                { name: "patient_id", path: "id", type: "string" },
                // MeasureReport.subject.reference is "Patient/<id>"; match its form.
                { name: "patient_ref", path: "'Patient/' + id", type: "string" },
                { name: "family", path: "name.first().family", type: "string" },
                { name: "birth_date", path: "birthDate", type: "date" },
                { name: "gender", path: "gender", type: "string" },
              ],
            },
          ],
        },
      },
      {
        kind: "query",
        label: STARTER_QUERY_LABEL,
        resource: `https://example.org/SQLQuery/${STARTER_QUERY_LABEL}`,
        sql: [
          "-- One row per patient in the report: what the measure counted, and who they are.",
          "-- `reports` reads the MeasureReports the CQL produced; `patients` reads the",
          "-- loaded dataset. Both are Views (see their tabs).",
          "SELECT",
          "    r.*,",
          "    p.birth_date,",
          "    p.gender",
          "FROM reports r",
          "LEFT JOIN patients p ON p.patient_ref = r.patient_id",
          "ORDER BY r.patient_id",
          "",
        ].join("\n"),
        dependsOn: [STARTER_REPORTS_LABEL, STARTER_PATIENTS_LABEL],
      },
    ],
  };
}
