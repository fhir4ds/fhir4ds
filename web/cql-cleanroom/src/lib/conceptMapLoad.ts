/**
 * Resolving a workspace's concept map when it OPENS (owner, 2026-12-05).
 *
 * The map is no longer a file the browser downloads and every OMOP Query joins: it is the terminology
 * server's translation of the codes THIS dataset carries, staged as ONE `ConceptMap` resource
 * (`athena-crosswalk`) in the loaded data (web/shared/compose/conceptMap.ts). Resolving it at open keeps the
 * first node that reads it off the network — it then finds the resource and reports nothing, and the count
 * (`Translated N of M codes; K could not be mapped`) is stated ONCE, by the resolution that did the work.
 *
 * This module is the transport only: it hands the worker the declaration, the loaded dataset's codes and
 * the identity the resolution is cached under, and turns the answer into a state the app can show. An
 * answer that is not a report is a typed failure naming the operation — never an empty result that would
 * read as "there was nothing to translate".
 */

import { translationLine, type ComposeConceptSource, type ConceptCode, type ConceptTranslationReport } from "../../../shared/compose/conceptMap";
import type { ComposerRequest } from "./composeRun";

/** What the app knows about the resolution: one line, or the failure that stopped it. */
export interface ConceptMapState {
  /** `Translated 71 of 79 codes; 8 could not be mapped` — from the worker's own report. */
  line: string | null;
  /** The resolution failed: the operation, the endpoint and what went wrong. */
  error: string | null;
}

export const EMPTY_CONCEPT_MAP: ConceptMapState = { line: null, error: null };

export interface ResolveConceptMapInput {
  source: ComposeConceptSource;
  codes: readonly ConceptCode[];
  /** The dataset's identity, so a changed dataset resolves its own codes instead of reusing these. */
  datasetKey: string;
  /** The session the table belongs to — the SAME token the runs send, so they find it. */
  remoteSession: string | null;
  /** The worker transport (the App binds the resolution's own progress into it). */
  request: ComposerRequest;
}

/** The worker's answer, as a report or a sentence saying why it is not one. */
export function conceptMapStateOf(answer: Record<string, unknown>): ConceptMapState {
  const failure = answer.error;
  if (typeof failure === "string") throw new Error(failure);
  if (answer.ok !== true || typeof answer.concepts !== "string") {
    throw new Error("the engine worker's answer to the concept-map resolution is not a report");
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(answer.concepts as string);
  } catch (err) {
    throw new Error(`the concept-map resolution's report is not JSON: ${err instanceof Error ? err.message : String(err)}`);
  }
  // A resolution that resolved the table reports it; one that JOINED an in-flight resolution (or found the
  // dataset already resolved) reports nothing, which is why `null` is a legitimate answer.
  if (parsed === null || parsed === undefined) return EMPTY_CONCEPT_MAP;
  const report = (parsed as { report?: unknown }).report;
  if (typeof report !== "object" || report === null) {
    throw new Error("the concept-map resolution's report does not carry a report");
  }
  return { line: translationLine(report as ConceptTranslationReport), error: null };
}

export async function resolveComposerConceptMap({ source, codes, datasetKey, remoteSession, request }: ResolveConceptMapInput): Promise<ConceptMapState> {
  if (codes.length === 0) return EMPTY_CONCEPT_MAP;
  const answer = await request({ type: "compose_resolve_concepts", source, codes: [...codes], dataset_key: datasetKey, remote_session: remoteSession });
  if (typeof answer !== "object" || answer === null) {
    throw new Error("the engine worker did not answer the concept-map resolution");
  }
  return conceptMapStateOf(answer as Record<string, unknown>);
}
