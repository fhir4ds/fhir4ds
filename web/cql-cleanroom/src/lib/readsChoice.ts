/**
 * What a View READS — the one rule behind the pane's `Reads` dropdown (2026-12-04
 * review, R31 re-cut: "why would we add resources via the + button? we just need
 * them listed under the reads/depends on dropdowns, right?").
 *
 * A View has two fields and one answer:
 *
 *   - `source` (`"dataset"` | `"measureReports"`) says WHICH TABLE it reads;
 *   - its ViewDefinition's `resource` says WHICH TYPE.
 *
 * The dropdown is a single control over those two facts, so its value is their
 * pair: one value for the CQL evaluation's MeasureReports, `dataset:<Type>` for
 * one resource type of the loaded data. Choosing an option writes exactly those
 * two fields and nothing else — a View's columns are its own, and rewriting them
 * here would throw authored work away without saying so.
 *
 * A resource type is NOT a dependency: a Query's `dependsOn` lists the Views and
 * Queries it is built on, and this module has no part in that list.
 *
 * 2026-12-04 (owner batch 2): a MeasureReport is ONE concept to a reader, not two.
 * The dropdown used to offer `MeasureReport` (a resource type of the dataset) AND
 * `MeasureReports (CQL output)`; it now offers ONE `MeasureReport` choice that
 * reads the CQL evaluation's MeasureReports when they exist and the dataset's own
 * MeasureReport resources when the CQL output is absent. The precedence lives
 * here (one place, `readTargetOf`), and the option says which source it will use.
 */

import type { ComposeSource } from "../../../shared/compose/composeDocument";

/** The FHIR resource type the merged choice reads — in either table. */
export const MEASURE_REPORT_TYPE = "MeasureReport";
/** The merged "reads MeasureReport" value of the dropdown (one concept, one row). */
export const MEASURE_REPORT_READ = "measureReport";
/** The prefix of a dataset resource type's "reads" value. */
export const DATASET_READ_PREFIX = "dataset:";

/**
 * What the dropdown can read from: how many MeasureReports the session's CQL
 * evaluation holds (`null` = it has not evaluated yet), and how many
 * MeasureReport resources the loaded dataset itself holds.
 */
export interface ReadsAvailability {
  reportsCount: number | null;
  datasetCount: number;
}

/** A View's read, as the dropdown's value (`""` when the View has not said). */
export function readValueOf(node: { source?: ComposeSource; viewDefinition: Record<string, unknown> }): string {
  // `source: measureReports` IS the CQL output table — whatever its `resource`
  // field says — so both spellings of "reads MeasureReports" are one value.
  if (node.source === "measureReports") return MEASURE_REPORT_READ;
  if (node.source === undefined) return "";
  const type = typeof node.viewDefinition.resource === "string" ? node.viewDefinition.resource : "";
  if (type === MEASURE_REPORT_TYPE) return MEASURE_REPORT_READ;
  return type ? `${DATASET_READ_PREFIX}${type}` : "";
}

/**
 * The PRECEDENCE, in one place: the CQL evaluation's MeasureReports when the
 * session has any; the dataset's own MeasureReport resources only when the CQL
 * output is absent AND the dataset holds some; otherwise the CQL output (the
 * View stays pointed at the thing that will produce them — `measure_reports_missing`
 * then says so honestly and the View runs by itself once they exist).
 */
export function measureReportReadTarget(availability: ReadsAvailability): { source: ComposeSource; resource: string } {
  const reports = availability.reportsCount ?? 0;
  const fromCql = reports > 0 || availability.datasetCount === 0;
  return { source: fromCql ? "measureReports" : "dataset", resource: MEASURE_REPORT_TYPE };
}

/** What choosing one option writes: the table, and (for the dataset) the type. */
export function readTargetOf(
  value: string,
  availability: ReadsAvailability,
): { source: ComposeSource; resource: string } | null {
  if (value === MEASURE_REPORT_READ) return measureReportReadTarget(availability);
  if (!value.startsWith(DATASET_READ_PREFIX)) return null;
  const resource = value.slice(DATASET_READ_PREFIX.length);
  return resource ? { source: "dataset", resource } : null;
}

/** One row of the dropdown: the value it writes, how it reads to a person, and why. */
export interface ReadsChoice {
  value: string;
  label: string;
  /** The source and the tooltip explaining it (the option's title in the select). */
  title: string;
  /** The resource type, for a dataset row (absent for the merged MeasureReport row). */
  type?: string;
  /** How many of them the loaded data holds (or how many reports the session has). */
  count: number;
}

/**
 * The dropdown's rows: every resource type the loaded data holds with its count —
 * except MeasureReport, which is the one merged row — plus the merged
 * MeasureReport choice (always offered: a View over it is how a measure's output
 * is read, and before an evaluation it says it has none yet).
 *
 * `ownType` is the type the View already reads: it is offered even when the
 * loaded data has none of it (count 0), so the control always shows what the
 * View actually reads instead of a neighbour's answer.
 */
export function readsChoices(
  types: ReadonlyArray<{ type: string; count: number }>,
  ownType: string | null,
  availability: ReadsAvailability,
): ReadsChoice[] {
  const rows: ReadsChoice[] = types
    .filter((t) => t.type !== MEASURE_REPORT_TYPE)
    .map((t) => ({
      value: `${DATASET_READ_PREFIX}${t.type}`,
      label: `${t.type} · ${t.count} ${t.count === 1 ? "resource" : "resources"}`,
      title: `${t.count} ${t.type} ${t.count === 1 ? "resource" : "resources"} in the loaded dataset.`,
      type: t.type,
      count: t.count,
    }));
  if (ownType && ownType !== MEASURE_REPORT_TYPE && !rows.some((r) => r.type === ownType)) {
    rows.push({
      value: `${DATASET_READ_PREFIX}${ownType}`,
      label: `${ownType} · 0 resources`,
      title: `0 ${ownType} resources in the loaded dataset.`,
      type: ownType,
      count: 0,
    });
  }
  rows.push(measureReportChoice(availability));
  return rows;
}

/**
 * The ONE MeasureReport row. Its label says which source it will use — the
 * precedence above — so the answer is never a guess, and its title explains the
 * other source when both exist.
 */
function measureReportChoice(availability: ReadsAvailability): ReadsChoice {
  const reports = availability.reportsCount;
  const dataset = availability.datasetCount;
  const both = (reports ?? 0) > 0 && dataset > 0;
  const source = measureReportReadTarget(availability).source;
  const from = source === "measureReports" ? "the CQL evaluation" : "the dataset";
  const count = source === "measureReports" ? (reports ?? 0) : dataset;
  const unit = source === "measureReports" ? (count === 1 ? "report" : "reports") : count === 1 ? "resource" : "resources";
  const title =
    source === "measureReports"
      ? both
        ? `The CQL evaluation's ${reports} MeasureReports. The dataset also holds ${dataset} MeasureReport resources; they are read only when the CQL output is absent.`
        : `The CQL evaluation's MeasureReports${reports ? ` (${reports})` : ""}.${reports === null ? " Evaluate the measure to produce them; this View then runs by itself." : ""}`
      : `The dataset's own ${dataset} MeasureReport resources — the CQL evaluation has produced none, and it takes precedence when it does.`;
  return {
    value: MEASURE_REPORT_READ,
    label: reports === null && dataset === 0 ? "MeasureReport · none yet" : `MeasureReport · ${count} ${unit} (from ${from})`,
    title,
    count,
  };
}
