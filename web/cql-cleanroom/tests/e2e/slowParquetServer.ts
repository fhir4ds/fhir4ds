/**
 * A THROTTLED copy of the pinned concept map, for the one journey that has to SEE a transfer while it
 * runs (owner, 2026-12-05: the pending state reads `Downloading omop_concept_map · 12.3 of 27.0 MB`).
 *
 * Why a server and not a `route.fulfill`: a fulfilled route answers in one shot, so a 27 MB body arrives
 * in milliseconds and the progress line is invisible whatever the UI does. This serves the same bytes,
 * chunk by chunk, with a pause between chunks, so the download lasts long enough to be observed.
 *
 * It must be HTTPS — the pinned file's URL is HTTPS and `route.continue` refuses a protocol change — so a
 * THROWAWAY self-signed certificate is generated at run time into `test-results/` (never committed, never
 * reused). No `openssl` on the machine ⇒ the journey skips with that reason instead of failing.
 */

import { execFileSync } from "node:child_process";
import { createServer, type Server } from "node:https";
import { mkdirSync, readFileSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CERT_DIR = path.resolve(HERE, "..", "..", "test-results", "slow-parquet");

export interface SlowParquet {
  /** The HTTPS URL to point the pinned file's request at. */
  url: string;
  /** Requests this server answered (the transfer really went through it). */
  requests: number;
  close: () => Promise<void>;
}

/** A throwaway localhost certificate, or a reason the machine cannot make one. */
function certificate(): { key: Buffer; cert: Buffer } | string {
  try {
    mkdirSync(CERT_DIR, { recursive: true });
    const key = path.join(CERT_DIR, "key.pem");
    const cert = path.join(CERT_DIR, "cert.pem");
    execFileSync(
      "openssl",
      ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=localhost"],
      { stdio: "ignore" },
    );
    return { key: readFileSync(key), cert: readFileSync(cert) };
  } catch (err) {
    return `a throwaway certificate could not be generated (${err instanceof Error ? err.message : String(err)})`;
  }
}

/**
 * Serve `bytes` slowly: `chunk` bytes every `pauseMs`. Resolves with the URL, or a reason it cannot run.
 */
export async function serveSlowParquet(
  bytes: Uint8Array,
  options: { chunk?: number; pauseMs?: number } = {},
): Promise<SlowParquet | string> {
  const made = certificate();
  if (typeof made === "string") return made;
  const chunk = options.chunk ?? 1_500_000;
  const pauseMs = options.pauseMs ?? 220;
  const state = { requests: 0 };
  const server: Server = createServer({ key: made.key, cert: made.cert }, (_req, res) => {
    state.requests += 1;
    res.writeHead(200, {
      "content-type": "application/vnd.apache.parquet",
      "content-length": String(bytes.length),
      "access-control-allow-origin": "*",
      "access-control-expose-headers": "*",
      "cache-control": "no-store",
    });
    const body = Buffer.from(bytes);
    const pump = (at: number): void => {
      if (at >= body.length) {
        res.end();
        return;
      }
      res.write(body.subarray(at, at + chunk));
      setTimeout(() => pump(at + chunk), pauseMs);
    };
    pump(0);
  });
  await new Promise<void>((resolve) => server.listen(0, resolve));
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  return {
    url: `https://localhost:${port}/2026.11.16.1.parquet`,
    get requests() {
      return state.requests;
    },
    close: async () => {
      await new Promise<void>((resolve) => server.close(() => resolve()));
      rmSync(CERT_DIR, { recursive: true, force: true });
    },
  };
}
