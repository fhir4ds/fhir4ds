/**
 * Worker protocol messages (schema:1 envelopes as JSON strings).
 */

import type { ComposeDocument, ComposeNode, ComposeSource } from "../../../shared/compose/composeDocument";
import type { ComposeStepsEnvelope } from "../../../shared/compose/composeSteps";
import type { ComposeTarget } from "../../../shared/compose/composeSteps";

/**
 * The node a compose request runs: the tab the user is on, by its index in
 * `doc.nodes` (Amendment 4: any node is a target — there is no primary).
 * Checked at the worker boundary, before anything runs.
 */
export interface NodeTarget {
  kind: "node";
  index: number;
}

/** `target` of a compose request, checked against the document it runs (the `readMeasureReportsRequest` pattern): a sentence names the problem. */
export function readNodeTarget(value: unknown, nodeCount: number): NodeTarget | string {
  const problem = (detail: string) =>
    `target must be {kind: "node", index} with index an integer in 0..${nodeCount - 1} (the document has ${nodeCount} node(s)) — ${detail}.`;
  const shown = JSON.stringify(value) ?? String(value);
  if (typeof value !== "object" || value === null || Array.isArray(value)) return problem(`got ${shown}`);
  const { kind, index } = value as { kind?: unknown; index?: unknown };
  if (kind !== "node") return problem(`kind must be "node"; got ${JSON.stringify(kind) ?? String(kind)}`);
  if (typeof index !== "number" || !Number.isInteger(index)) return problem(`index must be an integer; got ${JSON.stringify(index) ?? String(index)}`);
  if (index < 0 || index >= nodeCount) return problem(`index ${index} is outside 0..${nodeCount - 1}`);
  return { kind: "node", index };
}

/**
 * The step runner's target for ONE node's own Library (plan §6.9 f): a Query
 * is the Library's SQLQuery; a View is the single `relatedArtifact` (index
 * 0) of its run-only Library.
 */
export function composeTargetOfNode(node: ComposeNode): ComposeTarget {
  return node.kind === "view" ? { kind: "view", index: 0 } : { kind: "sqlquery" };
}

export interface Diagnostic {
  code: string;
  severity?: string;
  message: string;
  location?: { start_line?: number | null; end_line?: number | null } | null;
}

export interface FlattenEnvelope {
  schema: 1;
  ok: boolean;
  sql?: string;
  columns?: string[];
  rows?: Array<Record<string, unknown>>;
  diagnostics?: Diagnostic[];
}

export type StopAfter = "generate" | "create" | "execute";

export type WorkerRequest =
  | { id: number; type: "boot" }
  | {
      id: number;
      type: "flatten_view";
      view_definition: Record<string, unknown>;
      resources: Array<Record<string, unknown>>;
      setup_sql?: string[];
    }
  | {
      /** Run a composition (feature plan §6.2, §6.7): `target` is the node
       * that runs — the tab the user is on, by index in `compose.nodes`.
       * Checked at the worker boundary. */
      id: number;
      type: "compose_sqlquery";
      compose: ComposeDocument;
      stop_after: StopAfter;
      target: NodeTarget;
      composition_id: string;
      resources: Array<Record<string, unknown>>;
    };

export interface ComposeCapability {
  ok: boolean;
  /** Why composition is unavailable, when it is (names the missing capability). */
  reason: string | null;
}

export interface BootOkResponse {
  id: number;
  type: "boot";
  ok: true;
  wheelVersion?: string;
  bootMs?: number;
  capabilities?: { compose: ComposeCapability };
}

/** The viewing room stages ONE table, so every view's source maps to it. */
export const VIEWING_ROOM_SOURCE_TABLE = "__vd_src";
export type { ComposeSource, ComposeStepsEnvelope, ComposeTarget };

export interface BootErrResponse {
  id: number;
  type: "boot";
  ok: false;
  error: string;
}

export interface CapabilityResponse {
  id: number;
  type: string;
  ok: boolean;
  envelope?: string;
  error?: string;
}

export type WorkerResponse = BootOkResponse | BootErrResponse | CapabilityResponse;
