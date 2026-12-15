/**
 * Node.js worker wrapper for @duckdb/duckdb-wasm async API.
 *
 * DuckDB's node worker uses globalThis.onmessage / globalThis.postMessage,
 * which do not exist in worker_threads. This shim bridges the worker_threads
 * message channel to the globalThis interface that the DuckDB worker expects.
 */
"use strict";
const { parentPort } = require("worker_threads");

// Bridge parentPort → globalThis.postMessage (DuckDB worker sends responses)
globalThis.postMessage = (data, transfer) => {
  if (transfer && transfer.length) {
    parentPort.postMessage(data, transfer);
  } else {
    parentPort.postMessage(data);
  }
};

// Bridge parentPort → globalThis.onmessage (DuckDB worker receives requests)
parentPort.on("message", (data) => {
  if (typeof globalThis.onmessage === "function") {
    globalThis.onmessage({ data });
  }
});

// Load the actual DuckDB node worker. The file is `duckdb-node-base.worker.cjs`
// since the 2.0.1 build (it was `duckdb-node-eh.worker.cjs`); the package's
// `exports` map lists it, so the old name fails with "not defined by exports".
// `fhir4ds/operations/tests/test_wasm_snapshots.py` checks this name against
// the package, so a future rename cannot pass silently again.
require("@duckdb/duckdb-wasm/dist/duckdb-node-base.worker.cjs");
