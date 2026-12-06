/**
 * Loading a workspace's declared remote files WHEN IT OPENS (owner batch 9, 2026-12-05).
 *
 * The transport's contract only: what the app sends, and what it does with each kind of answer. The worker
 * side (download, verify, cache, table, session) is `cleanroom.worker.ts::prefetchRemoteSources`; what this
 * pins is the one thing a wrong answer could hide — a report that is not a report must be a typed failure
 * naming the file, never an empty list that reads as "nothing was declared".
 */

import { describe, expect, it, vi } from "vitest";
import { prefetchComposerSources } from "../../src/lib/prefetchSources";
import type { ComposeRemoteSource } from "../../../shared/compose/composeDocument";

const SOURCE: ComposeRemoteSource = {
  url: "https://example.org/map.parquet",
  release: "2026.11.16.1",
  md5: "be0e4f71defd4840575c0a7f58c3e516",
  size_bytes: 26997271,
  row_count: 3345294,
  used_by: ["omop_conceptmap"],
};

const REPORT = [
  {
    url: SOURCE.url,
    table: "__cr_remote_map",
    status: "materialised" as const,
    origin: "network" as const,
    release: SOURCE.release,
    size_bytes: SOURCE.size_bytes,
    rows: 3,
    labels: ["omop_conceptmap"],
    ms: 2900,
  },
];

describe("prefetchComposerSources", () => {
  it("sends the declared files with the session the runs will use, and answers the report", async () => {
    const request = vi.fn(async () => ({ ok: true, sources: JSON.stringify(REPORT) }));
    const report = await prefetchComposerSources({ sources: [SOURCE], remoteSession: "7", request });
    expect(request).toHaveBeenCalledWith({ type: "compose_prefetch_sources", sources: [SOURCE], remote_session: "7" });
    expect(report).toEqual(REPORT);
  });

  it("declares nothing → no request at all (an example without sources changes nothing)", async () => {
    const request = vi.fn();
    expect(await prefetchComposerSources({ sources: [], remoteSession: "7", request })).toEqual([]);
    expect(request).not.toHaveBeenCalled();
  });

  it("a worker that threw its own error answers that error, not an empty list", async () => {
    const request = vi.fn(async () => ({ ok: false, error: "omop_conceptmap could not be loaded: md5 mismatch" }));
    await expect(prefetchComposerSources({ sources: [SOURCE], remoteSession: "7", request })).rejects.toThrow(/md5 mismatch/);
  });

  it("an answer that is not a report is a typed failure", async () => {
    for (const answer of [
      { ok: true, sources: "not json" },
      { ok: true, sources: JSON.stringify({ url: SOURCE.url }) },
      { ok: true },
      { ok: false },
      null,
    ]) {
      const request = vi.fn(async () => answer);
      await expect(prefetchComposerSources({ sources: [SOURCE], remoteSession: "7", request })).rejects.toThrow(
        /remote-source load|not a report|not JSON|not a list/,
      );
    }
  });
});
