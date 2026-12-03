/**
 * Serve async requests ONE AT A TIME, in arrival order (pure; no DOM, no
 * worker types — both apps' workers use it).
 *
 * A compose run awaits its engine between statements (staging, CREATE, the
 * query), so two overlapping runs would interleave their staging — a
 * `CREATE OR REPLACE` landing between another run's INSERTs doubles its
 * rows. Nothing is cancelled: a request waits its turn. A request that
 * throws (or rejects) still releases the queue: its rejection reaches ITS
 * caller and never the next request's, and the chain itself never rejects,
 * so one failure cannot deadlock the worker.
 */
export interface SerialQueue {
  /** Run `task` once every earlier task has settled; resolves/rejects with its own result. */
  <T>(task: () => Promise<T>): Promise<T>;
  /** Requests started but not settled yet (the one running included). */
  readonly pending: number;
}

export function serialQueue(): SerialQueue {
  let tail: Promise<unknown> = Promise.resolve();
  let pending = 0;
  const run = <T>(task: () => Promise<T>): Promise<T> => {
    pending += 1;
    const result = tail.then(() => task());
    // The chain settles when `result` settles, whatever way; the rejection is the caller's alone.
    const settled = () => {
      pending -= 1;
    };
    tail = result.then(settled, settled);
    return result;
  };
  return Object.defineProperty(run, "pending", { get: () => pending }) as SerialQueue;
}
