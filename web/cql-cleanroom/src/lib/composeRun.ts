/**
 * runComposerNode — the Cleanroom's transport from a composition node to the
 * engine (release 0.0.28, R21/R24). The node surface (today the Cleanroom's
 * own `SqlQueryPane`; next the shared pane of `@fhir4ds/compose-ui`) hands it
 * the document, the node to run and the session's MeasureReports, and gets
 * back ONE envelope: the shared three steps, plus every diagnostic of the run.
 * It never touches React and never builds SQL: the worker does the staging.
 *
 * What the Cleanroom adds to a composition run, in one place:
 *
 *  - **The per-View source rule** (`composeSourcePlan`). The Cleanroom has two
 *    tables, so every View of the document STATES which one it reads
 *    (`source`: `dataset` = the persistent `resources` table, `measureReports`
 *    = the table staged from the session's MeasureReports). A View without a
 *    source is refused before anything runs — never defaulted. The SAME
 *    function is applied at the worker boundary (`compose_sqlquery`), so the
 *    rule has one definition.
 *  - **Absent MeasureReports are a failure, never an empty table** (plan
 *    §5.3, INV-4): a run that reads them fails with a diagnostic naming the
 *    cause (`measure_reports_missing`).
 *  - **Stale MeasureReports are a warning**: the run succeeds and the envelope
 *    carries a `warning` diagnostic naming the evaluation's time
 *    (`measure_reports_stale`), with `reports.stale` for a banner.
 *  - **A request that throws, or answers something that is not an envelope, is
 *    a typed failure** of THIS run (`worker_error`) — never a silent empty
 *    result and never the previous run's steps (REV-103).
 */

import { composeNodeDependencies, isViewNode, type ComposeDocument, type ComposeNode } from "../../../shared/compose/composeDocument";
import { composeFailure, composeTargetOfNode } from "../../../shared/compose/composeSteps";
import { thrownRun } from "../../../shared/compose/composeReport";
import type { NodeTarget } from "../../../shared/compose/composeSteps";
import { readMeasureReportsRequest, type ComposeConceptsInput, type ComposeSqlQueryResult, type DatasetSpec, type MeasureReportsRequest, type ReportsProvenance } from "./protocol";

/** The Cleanroom's two tables, as a composition's Views name them. */
export const DATASET_TABLE = "resources";
/**
 * How many rows a View or Query shows before the run says it is showing the first N.
 *
 * Enforced IN THE ENGINE (`cleanroom.worker.ts` fetches at most this + 1 the way the viewing room's
 * `queryTable` does): the OMOP example's concept-map node answers 3.3 million rows, and building that as
 * one JSON string exceeds what V8 can hold ("Invalid string length") — the worker died before the app
 * could cap anything. The +1 is what lets the app tell "exactly the cap" from "more than the cap".
 */
export const NODE_ROW_CAP = 5000;
export const COMPOSE_REPORTS_TABLE = "__cleanroom_compose_reports";

export type ComposeSourcePlan =
  | { ok: true; /** canonical → the table that View is created over (the Views the node reaches). */ tables: Record<string, string>; /** Some View of the document reads the session's MeasureReports. */ readsReports: boolean }
  | { ok: false; message: string };

/**
 * Which table each View of a run reads, and whether the run needs the
 * session's MeasureReports — the Cleanroom's source rule, for the node
 * `node` (undefined: the document is checked alone).
 */
export function composeSourcePlan(doc: ComposeDocument, node: ComposeNode | undefined): ComposeSourcePlan {
  const tables: Record<string, string> = {};
  for (const [i, other] of doc.nodes.entries()) {
    if (isViewNode(other) && other.source === undefined) {
      return { ok: false, message: `nodes[${i}] ("${other.label}") must say which table it reads: source "dataset" (the loaded resources) or "measureReports" (the CQL output).` };
    }
  }
  const deps = node ? composeNodeDependencies(node, doc) : {};
  for (const canonical of Object.keys(deps)) {
    const owner = doc.nodes.find((n) => n.resource === canonical);
    if (owner && isViewNode(owner)) tables[canonical] = owner.source === "measureReports" ? COMPOSE_REPORTS_TABLE : DATASET_TABLE;
  }
  return { ok: true, tables, readsReports: doc.nodes.some((v) => isViewNode(v) && v.source === "measureReports") };
}

/** What a run says about the session's MeasureReports. */
export interface ComposerNodeInput {
  /** The session's MeasureReports — what `measureReports` views read; null when the measure was never evaluated. */
  measureReports: Array<Record<string, unknown>> | null;
  /** Where those reports came from; null when the measure was never evaluated. */
  reportsProvenance: ReportsProvenance | null;
  /**
   * The workspace's loaded resources — what `dataset` views read. Sent only when a View of the run reads
   * them (the worker stages `resources` from it); a run over MeasureReports sends nothing.
   */
  dataset?: DatasetSpec | null;
  /**
   * Which session this run belongs to (owner, 2026-12-04). Session tables — and the resolved concept map —
   * are read once per session; the worker drops them when the session changes.
   */
  remoteSession?: string;
  /**
   * The dataset's concept-map input (owner, 2026-12-05), sent only when the document declares a `source`:
   * a node that reads `concept_map_translations` cannot answer before it exists. The load-time resolution
   * normally did the work; sending the codes makes the run correct even if it did not.
   */
  concepts?: ComposeConceptsInput | null;
}

/** Does this run read the DATASET table (as opposed to the MeasureReports one)? */
export function readsDataset(plan: ComposeSourcePlan): boolean {
  return plan.ok && Object.values(plan.tables).includes(DATASET_TABLE);
}

/** The worker request function (`workerRequest`): resolves with the worker's answer for one message. */
export type ComposerRequest = (msg: Record<string, unknown>) => Promise<unknown>;

export const STALE_REPORTS_CODE = "measure_reports_stale";
export const MISSING_REPORTS_CODE = "measure_reports_missing";
/**
 * R28: what an absent-MeasureReports run says. It replaces the retired View
 * pane's "waiting for the measure evaluation" line, so it carries the same three
 * facts: what the View reads, that there is nothing to read yet, and that
 * evaluating the measure is what makes it run (by itself — the pane re-runs when
 * the reports arrive).
 */
export const MISSING_REPORTS_SENTENCE =
  "This View reads the CQL's MeasureReports, and this session has none yet — evaluate the measure (Run All in the CQL editor) and it runs by itself.";
export const WORKER_ERROR_CODE = "worker_error";

/** The sentence of the stale-reports warning: the run it came from, by its evaluation time. */
export function staleReportsMessage(evaluatedAt: string | undefined): string {
  const at = evaluatedAt ? new Date(evaluatedAt).toLocaleTimeString() : "an earlier evaluation";
  return `MeasureReports are from the evaluation at ${at} — the CQL or the dataset changed since. Re-evaluate the measure to refresh them.`;
}

/**
 * Run ONE node of a composition through the worker's `compose_sqlquery` and
 * normalize the answer into the envelope the node surface shows.
 */
export async function runComposerNode(
  document: ComposeDocument,
  target: NodeTarget,
  input: ComposerNodeInput,
  request: ComposerRequest,
  compositionId: string,
): Promise<ComposeSqlQueryResult> {
  const node = document.nodes[target.index];
  const nodeLabel = node ? node.label : `nodes[${target.index}]`;
  const composeTarget = composeTargetOfNode(node ?? { kind: "view" });
  const failure = (code: string, message: string, reports?: { missing: boolean; stale: boolean; evaluated_at?: string }) =>
    composeFailure({ stop_after: "execute", wheel: "", engine_generation: 0, error_type: "ComposeRequestInvalid", code, message, reports, target: composeTarget, target_label: nodeLabel });

  const measureReports: MeasureReportsRequest = { reports: input.measureReports, provenance: input.reportsProvenance };
  const checked = readMeasureReportsRequest(measureReports);
  if (typeof checked === "string") return failure("compose_request_invalid", checked);

  // The dataset rides the request only when this run reads it: the worker stages `resources` from it, the
  // same table an evaluation stages. A workspace with no CQL library is never evaluated, so nothing else
  // would ever create that table for its Views.
  const needsDataset = readsDataset(composeSourcePlan(document, node));
  const dataset = needsDataset ? (input.dataset ?? { resources: [] }) : null;

  let answer: unknown;
  try {
    answer = await request({
      type: "compose_sqlquery",
      compose: document,
      stop_after: "execute",
      target,
      composition_id: compositionId,
      measure_reports: measureReports,
      dataset,
      remote_session: input.remoteSession ?? null,
      concepts: document.source ? input.concepts ?? null : null,
    });
  } catch (e) {
    return thrownRun(null, composeTarget, nodeLabel, e instanceof Error ? e.message : String(e)) as ComposeSqlQueryResult;
  }
  // A handler that threw answers { ok: false, error } with no envelope: say that, not "undefined is not valid JSON".
  if (typeof answer !== "object" || answer === null || (answer as { ok?: unknown }).ok !== true || typeof (answer as { envelope?: unknown }).envelope !== "string") {
    const detail = typeof answer === "object" && answer !== null && typeof (answer as { error?: unknown }).error === "string" ? (answer as { error: string }).error : "the engine worker did not answer this run";
    return thrownRun(null, composeTarget, nodeLabel, detail) as ComposeSqlQueryResult;
  }
  let env: ComposeSqlQueryResult;
  try {
    env = JSON.parse((answer as { envelope: string }).envelope) as ComposeSqlQueryResult;
  } catch (e) {
    return thrownRun(null, composeTarget, nodeLabel, `the engine worker's answer is not JSON: ${e instanceof Error ? e.message : String(e)}`) as ComposeSqlQueryResult;
  }
  if (typeof env !== "object" || env === null || !env.steps || !Array.isArray(env.diagnostics)) {
    return thrownRun(null, composeTarget, nodeLabel, "the engine worker's answer is not a run envelope") as ComposeSqlQueryResult;
  }
  // Stale reports are a warning OF THE RUN: the node surface shows diagnostics, so the banner's sentence is one.
  if (env.reports?.stale && !env.reports.missing && !env.diagnostics.some((d) => d.code === STALE_REPORTS_CODE)) {
    env = { ...env, diagnostics: [...env.diagnostics, { code: STALE_REPORTS_CODE, severity: "warning", message: staleReportsMessage(env.reports?.evaluated_at) }] };
  }
  // Absent reports are a failure WITH a diagnostic naming the cause — whatever the worker said.
  if (env.reports?.missing && !env.diagnostics.some((d) => d.code === MISSING_REPORTS_CODE)) {
    env = { ...env, ok: false, diagnostics: [...env.diagnostics, { code: MISSING_REPORTS_CODE, severity: "error", message: MISSING_REPORTS_SENTENCE }] };
  }
  return env;
}
