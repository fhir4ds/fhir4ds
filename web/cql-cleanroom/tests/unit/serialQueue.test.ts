import { describe, expect, it } from "vitest";
import { serialQueue } from "../../../shared/compose/serialQueue";

const tick = () => new Promise<void>((r) => setTimeout(r, 5));

describe("serialQueue — one request at a time, in arrival order", () => {
  it("the second task starts only after the first has settled; results reach their own callers", async () => {
    const q = serialQueue();
    const log: string[] = [];
    const a = q(async () => {
      log.push("a:start");
      await tick();
      log.push("a:end");
      return "A";
    });
    const b = q(async () => {
      log.push("b:start");
      return "B";
    });
    expect(q.pending).toBe(2);
    expect(await Promise.all([a, b])).toEqual(["A", "B"]);
    expect(log).toEqual(["a:start", "a:end", "b:start"]);
    expect(q.pending).toBe(0);
  });

  it("a request that throws releases the queue: the next one runs, the rejection is the first caller's alone", async () => {
    const q = serialQueue();
    const a = q(async () => {
      throw new Error("boom");
    });
    const b = q(async () => "B");
    await expect(a).rejects.toThrow("boom");
    expect(await b).toBe("B");
    expect(q.pending).toBe(0);
  });

  it("a rejection never deadlocks: many failing requests in a row are all followed by a good one", async () => {
    const q = serialQueue();
    const failures = Array.from({ length: 25 }, (_, i) =>
      q(async () => {
        throw new Error(`fail ${i}`);
      }),
    );
    const results = await Promise.allSettled([...failures, q(async () => "ok")]);
    expect(results.filter((r) => r.status === "rejected")).toHaveLength(25);
    expect(results.at(-1)).toEqual({ status: "fulfilled", value: "ok" });
    expect(q.pending).toBe(0);
  });
});
