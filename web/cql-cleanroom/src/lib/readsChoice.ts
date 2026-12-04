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
 * pair: `measureReports` for the CQL's output, `dataset:<Type>` for one resource
 * type of the loaded data. Choosing an option writes exactly those two fields
 * and nothing else — a View's columns are its own, and rewriting them here would
 * throw authored work away without saying so.
 *
 * A resource type is NOT a dependency: a Query's `dependsOn` lists the Views and
 * Queries it is built on, and this module has no part in that list.
 */

import type { ComposeSource } from "../../../shared/compose/composeDocument";

/** The "reads" value of the CQL's MeasureReports table. */
export const MEASURE_REPORTS_READ = "measureReports";
/** The prefix of a dataset resource type's "reads" value. */
export const DATASET_READ_PREFIX = "dataset:";

/** A View's read, as the dropdown's value (`""` when the View has not said). */
export function readValueOf(node: { source?: ComposeSource; viewDefinition: Record<string, unknown> }): string {
  if (node.source === "measureReports") return MEASURE_REPORTS_READ;
  if (node.source === undefined) return "";
  const type = typeof node.viewDefinition.resource === "string" ? node.viewDefinition.resource : "";
  return type ? `${DATASET_READ_PREFIX}${type}` : "";
}

/** What choosing one option writes: the table, and (for the dataset) the type. */
export function readTargetOf(value: string): { source: ComposeSource; resource: string } | null {
  if (value === MEASURE_REPORTS_READ) return { source: "measureReports", resource: "MeasureReport" };
  if (!value.startsWith(DATASET_READ_PREFIX)) return null;
  const resource = value.slice(DATASET_READ_PREFIX.length);
  return resource ? { source: "dataset", resource } : null;
}

/** One row of the dropdown: the value it writes, and how it reads to a person. */
export interface ReadsChoice {
  value: string;
  label: string;
  /** The resource type, for a dataset row (absent for the MeasureReports row). */
  type?: string;
  /** How many of them the loaded data holds (or how many reports the session has). */
  count: number;
}

/**
 * The dropdown's rows: the CQL's MeasureReports (always offered — a View over it
 * is how the measure's output is read, and before an evaluation it says it has
 * none yet), then every resource type the loaded data holds with its count.
 *
 * `ownType` is the type the View already reads: it is offered even when the
 * loaded data has none of it (count 0), so the control always shows what the
 * View actually reads instead of a neighbour's answer.
 */
export function readsChoices(
  types: ReadonlyArray<{ type: string; count: number }>,
  ownType: string | null,
  reportsCount: number | null,
): ReadsChoice[] {
  const rows: ReadsChoice[] = types.map((t) => ({
    value: `${DATASET_READ_PREFIX}${t.type}`,
    label: `${t.type} · ${t.count} ${t.count === 1 ? "resource" : "resources"}`,
    type: t.type,
    count: t.count,
  }));
  if (ownType && !rows.some((r) => r.type === ownType)) {
    rows.push({ value: `${DATASET_READ_PREFIX}${ownType}`, label: `${ownType} · 0 resources`, type: ownType, count: 0 });
  }
  rows.push({
    value: MEASURE_REPORTS_READ,
    label:
      reportsCount === null
        ? "MeasureReports (CQL output) · none yet"
        : `MeasureReports (CQL output) · ${reportsCount} ${reportsCount === 1 ? "report" : "reports"}`,
    count: reportsCount ?? 0,
  });
  return rows;
}
