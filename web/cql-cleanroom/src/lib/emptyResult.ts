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
import { nodeName, NODE_KIND_LABEL, type NodeRef } from "../../../shared/compose/composeStatus";
import { readsDeclaredRemoteSource } from "../../../shared/compose/composeSteps";

/** A resource type and how many resources of it the loaded dataset holds. */
export interface TypeCount {
  type: string;
  count: number;
}

/**
 * The resource types a node NEEDS to answer: a View's own `resource`, and for a Query the types of every
 * View it reaches through its dependencies (a Query reads no resource type of its own).
 *
 * A Query that reads a DECLARED remote file (`doc.sources`) is answered BY that file, and the dataset
 * Views it unions in are supplements — so the walk stops there. The "Analytics on FHIR Demo" is why
 * (owner batch 5, 2026-12-05): its concept map is `omop_conceptmap`, a server-backed Query over
 * `dataset_conceptmap`, and the CMS125 package carries no ConceptMap. Walking through it made every
 * map-joined node with 0 rows say "This dataset has no ConceptMap resource (0 loaded), so Query
 * measurement answers no rows." — blaming a supplement for an answer the server map gives, and reading
 * as if the empty `dataset_conceptmap` had disabled the concept ids.
 */
export function nodeResourceTypes(doc: ComposeDocument, label: string): string[] {
  const out = new Set<string>();
  const seen = new Set<string>();
  const remoteUrls = (doc.sources ?? []).map((source) => source.url);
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
    if (readsDeclaredRemoteSource(node.sql, remoteUrls)) return;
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

/** "Condition" / "Condition and Procedure" / "Condition, Procedure and Device". */
function listTypes(types: readonly string[]): string {
  if (types.length <= 1) return types[0] ?? "";
  return `${types.slice(0, -1).join(", ")} and ${types[types.length - 1]}`;
}

/** "Patient 25, Encounter 1,284". */
function listCounts(counts: readonly TypeCount[]): string {
  return counts.map((c) => `${c.type} ${c.count.toLocaleString("en-US")}`).join(", ");
}

/**
 * The sentence for a zero-row answer, or null when there is nothing to explain. Shown under the status
 * line in the results area — never folded into the diagnostics, because nothing failed.
 */
export function emptyResultReason(input: EmptyResultInput): string | null {
  if (input.failed || input.rowCount > 0) return null;
  const node = input.node;
  if (!node) return null;
  const name = nodeName(node);
  if (!input.datasetLoaded) {
    return `This workspace has no data loaded, so ${name} has nothing to read.`;
  }
  const byType = new Map(input.counts.map((c) => [c.type, c.count]));
  const reads = input.doc ? nodeResourceTypes(input.doc, node.label) : [];
  const missing = reads.filter((type) => (byType.get(type) ?? 0) === 0);
  if (missing.length > 0) {
    const kinds = listTypes(missing);
    const noun = missing.length === 1 ? "resource" : "resources";
    return `This dataset has no ${kinds} ${noun} (0 loaded), so ${name} answers no rows.`;
  }
  if (reads.length === 0) return null;
  const present = reads.map((type) => ({ type, count: byType.get(type) ?? 0 }));
  return `${name} read ${listCounts(present)} and no row matched.`;
}

export { NODE_KIND_LABEL };
export type { ComposeNode };
