/**
 * Why an empty table is empty (owner, 2026-12-04: "im getting 0 rows from any of the omop views/queries").
 *
 * The OMOP example's canvas holds every table, but the dataset it declares carries no Condition, Procedure,
 * Device, Measurement or Observation resources — so those Views and Queries answer 0 rows, correctly, and
 * said NOTHING about why. A zero-row answer is a real answer; an unexplained one is a bug report.
 *
 * The reason is DERIVED from data the app already has (the loaded dataset's resource-type counts, and the
 * resource types the node reads), never guessed from SQL text, and never shown for a row-bearing or a
 * FAILED run (a failure has its own notice).
 */

import { isViewNode, type ComposeDocument, type ComposeNode } from "../../../shared/compose/composeDocument";
import { NODE_KIND_LABEL, type NodeRef } from "../../../shared/compose/composeStatus";

/** A resource type and how many resources of it the loaded dataset holds. */
export interface TypeCount {
  type: string;
  count: number;
}

/**
 * The resource types a node NEEDS to answer: a View's own `resource`, and for a Query the types of every
 * View it reaches through its dependencies (a Query reads no resource type of its own).
 *
 * A Query that reads the RESOLVED concept map (the `ConceptMap` resource this app stages beside the loaded
 * data) is answered BY the data itself, so the walk continues into whatever it depends on: the map is a
 * resource like any other, and its presence or absence is exactly what an empty answer should name. Before
 * the map became a resource (owner, 2026-12-07) it was a session table the terminology server answered for,
 * so the walk stopped at it; there is nothing left to stop at.
 */
export function nodeResourceTypes(doc: ComposeDocument, label: string): string[] {
  const out = new Set<string>();
  const seen = new Set<string>();
  const walk = (at: string) => {
    if (seen.has(at)) return;
    seen.add(at);
    const node = doc.nodes.find((n) => n.label === at);
    if (!node) return;
    if (isViewNode(node)) {
      const resource = String(node.viewDefinition.resource ?? "");
      if (resource) out.add(resource);
      return;
    }
    for (const dep of node.dependsOn ?? []) walk(dep);
  };
  walk(label);
  return [...out];
}

export interface EmptyResultInput {
  /** The workspace's canvas (what the node belongs to). */
  doc: ComposeDocument | null;
  /** The node that ran, as the status line names it. */
  node: NodeRef | null;
  /** Rows the run produced (0 is what this explains). */
  rowCount: number;
  /** The run failed: the notice block already says why, and nothing here is added. */
  failed: boolean;
  /** True when the workspace has data at all (a dataset object with resources). */
  datasetLoaded: boolean;
  /** `SELECT resourceType, count(*) FROM resources GROUP BY 1`, as the Reads control shows it. */
  counts: readonly TypeCount[];
}

/** "Condition" / "Condition or Procedure" / "Condition, Procedure or Device" (one line, no parentheses). */
function listTypes(types: readonly string[]): string {
  if (types.length <= 1) return types[0] ?? "";
  return `${types.slice(0, -1).join(", ")} or ${types[types.length - 1]}`;
}

/**
 * The line for a zero-row answer, or null when there is nothing to explain.
 *
 * OWNER BATCH 8 (2026-12-05): "for the results, across all sections, what should happen when there are
 * 0 rows? i think it should be simple. we don't need any boxes with a dashed border. and the text should
 * be simple." So the reason is now ONE short line in the SAME vocabulary everywhere — never a sentence
 * that explains the plumbing:
 *
 *   ran, 0 rows, the dataset lacks the data → `No Procedure records in this dataset.`
 *   ran, 0 rows, the inputs are there       → `No matching rows.`
 *
 * The LOGIC that chooses between them is unchanged (the loaded dataset's per-type counts against the
 * resource types the node reads, derived, never guessed from SQL); only the wording and the styling
 * changed. Null means "say the generic line", which is `No matching rows.` too.
 */
export function emptyResultReason(input: EmptyResultInput): string | null {
  if (input.failed || input.rowCount > 0) return null;
  const node = input.node;
  if (!node) return null;
  const byType = new Map(input.counts.map((c) => [c.type, c.count]));
  const reads = input.doc ? nodeResourceTypes(input.doc, node.label) : [];
  // A workspace with no data at all reads as the missing types it needs (`No Patient records in this
  // dataset.`), which is the same fact stated by the dataset that has the type and no matching row.
  const missing = input.datasetLoaded ? reads.filter((type) => (byType.get(type) ?? 0) === 0) : reads;
  if (missing.length > 0) return `No ${listTypes(missing)} records in this dataset.`;
  return "No matching rows.";
}

export { NODE_KIND_LABEL };
export type { ComposeNode };
