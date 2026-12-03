/**
 * Worker protocol messages (schema:1 envelopes as JSON strings).
 */

import type { ComposeDocument, ComposeSource } from "../../../shared/compose/composeDocument";
import type { ComposeStepsEnvelope } from "../../../shared/compose/composeSteps";
import { composeTargetOfNode, readNodeTarget, type ComposeTarget, type NodeTarget } from "../../../shared/compose/composeSteps";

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
export type { ComposeSource, ComposeStepsEnvelope, ComposeTarget, NodeTarget };
export { composeTargetOfNode, readNodeTarget };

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
