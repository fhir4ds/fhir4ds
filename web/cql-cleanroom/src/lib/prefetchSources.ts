/**
 * Loading a workspace's DECLARED remote files when it OPENS (owner batch 9, 2026-12-05: "load declared
 * remote sources when an example/workspace opens, not on the first node that reads them").
 *
 * The work is the worker's own (`compose_prefetch_sources` → `prefetchRemoteSources`): the same download,
 * verification against the document's pin, browser cache and session table a run performs when it reaches a
 * declared file. Doing it at open time moves the transfer off the first node's run, which then reports the
 * table as `reused` instead of paying 27 MB and a few seconds of it.
 *
 * This module is only the transport's happy/sad paths: an answer that is not a report list is a typed failure
 * naming the file, never an empty list that would read as "nothing was declared".
 */

import type { ComposeRemoteSource } from "../../../shared/compose/composeDocument";
import type { RemoteSourceReport } from "../../../shared/compose/composeSteps";
import type { ComposerRequest } from "./composeRun";

export interface PrefetchInput {
  sources: readonly ComposeRemoteSource[];
  /** The session the tables belong to — the SAME token the runs send, so they find them. */
  remoteSession: string | null;
  /**
   * The worker transport. The App binds the transfer's own progress into it (`workerRequest(msg, onProgress)`)
   * so the download's line reaches the screen while it happens — this module never invents one.
   */
  request: ComposerRequest;
}

export async function prefetchComposerSources({ sources, remoteSession, request }: PrefetchInput): Promise<RemoteSourceReport[]> {
  if (sources.length === 0) return [];
  const answer = await request({ type: "compose_prefetch_sources", sources, remote_session: remoteSession });
  if (typeof answer !== "object" || answer === null) {
    throw new Error("the engine worker did not answer the remote-source load");
  }
  const failure = (answer as { error?: unknown }).error;
  if (typeof failure === "string") throw new Error(failure);
  if ((answer as { ok?: unknown }).ok !== true || typeof (answer as { sources?: unknown }).sources !== "string") {
    throw new Error("the engine worker's answer to the remote-source load is not a report");
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse((answer as { sources: string }).sources);
  } catch (err) {
    throw new Error(`the remote-source load's report is not JSON: ${err instanceof Error ? err.message : String(err)}`);
  }
  if (!Array.isArray(parsed)) throw new Error("the remote-source load's report is not a list");
  return parsed as RemoteSourceReport[];
}
