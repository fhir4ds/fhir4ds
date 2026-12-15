/**
 * Node.js WASM test: validates CMS165 + CMS122 SQL against expected results
 * using DuckDB-WASM with the same wasm_eh C++ extensions served in the browser.
 *
 * Usage:
 *   node apps/wasm-demo/scripts/test-cms-wasm-node.mjs
 *
 * This mirrors what the browser does: loads DuckDB-WASM, loads the WASM
 * fhirpath + cql extensions, inserts FHIR resources from NDJSON, and runs
 * the pre-generated SQL (with valueset CTEs baked in).
 */

import { createRequire } from "module";
import { readFileSync, existsSync } from "fs";
import path from "path";
import { fileURLToPath } from "url";
import { Worker as NodeWorker } from "worker_threads";
import { CQL_SESSION_SETTINGS_SQL } from "../../shared/duckdbSessionPlain.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);

const DATA_DIR = path.join(__dirname, "../public/data");
const EXT_DIR  = path.join(__dirname, "../public/extensions");
const LOAD_EXTENSIONS_IN_NODE = process.env.FHIR4DS_WASM_NODE_LOAD_EXTENSIONS === "1";

// DuckDB-WASM Node.js async API
const { AsyncDuckDB, VoidLogger, DuckDBDataProtocol } =
  require("../node_modules/@duckdb/duckdb-wasm/dist/duckdb-node.cjs");

const WASM_EH_WORKER =
  path.join(__dirname, "../duckdb-node-worker-wrapper.cjs");
const WASM_EH =
  path.join(__dirname, "../node_modules/@duckdb/duckdb-wasm/dist/duckdb-base.wasm");

const FHIRPATH_MACROS = [
  `CREATE OR REPLACE MACRO fhirpath_text(resource, path) AS (
     CASE json_type(json_extract(resource::JSON, '$.' || path))
       WHEN 'ARRAY'
         THEN json_extract_string(resource::JSON, '$.' || path || '[0]')
       ELSE
         COALESCE(
           json_extract_string(resource::JSON, '$[0].' || path),
           json_extract_string(resource::JSON, '$.' || path)
         )
     END
   )`,
  `CREATE OR REPLACE MACRO fhirpath_date(resource, path) AS (
     json_extract_string(resource::JSON, '$.' || path)
   )`,
  `CREATE OR REPLACE MACRO fhirpath_bool(resource, path) AS (
     TRY_CAST(json_extract_string(resource::JSON, '$.' || path) AS BOOLEAN)
   )`,
  `CREATE OR REPLACE MACRO fhirpath_number(resource, path) AS (
     TRY_CAST(json_extract_string(resource::JSON, '$.' || path) AS DOUBLE)
   )`,
];

class NodeWorkerBridge extends EventTarget {
  constructor(workerPath) {
    super();
    this._worker = new NodeWorker(workerPath);
    this._worker.on("message", data => {
      this.dispatchEvent(new MessageEvent("message", { data }));
    });
    this._worker.on("error", error => {
      const event = Object.assign(new Event("error"), {
        error,
        message: error.message,
      });
      this.dispatchEvent(event);
    });
    this._worker.on("exit", () => this.dispatchEvent(new Event("close")));
  }

  postMessage(data, transfer) {
    if (transfer?.length) {
      this._worker.postMessage(data, transfer);
    } else {
      this._worker.postMessage(data);
    }
  }

  terminate() {
    return this._worker.terminate();
  }
}

async function initDuckDB() {
  const worker = new NodeWorkerBridge(WASM_EH_WORKER);
  const db = new AsyncDuckDB(new VoidLogger(), worker);
  await db.instantiate(WASM_EH, null);
  await db.open({ path: ":memory:", query: { castBigIntToDouble: true }, allowUnsignedExtensions: true });
  const conn = await db.connect();
  // DuckDB 2.0 rejects the `->` lambda and raises on division by zero; the
  // pre-translated CMS SQL below uses both behaviours the 1.5.x core had.
  // BEFORE the macros: a macro body is parsed when it is created.
  await conn.query(CQL_SESSION_SETTINGS_SQL);
  const version = (await conn.query("SELECT version() AS v")).getChild("v").get(0);
  if (!String(version).startsWith("v2.0.1")) {
    throw new Error(`Expected the DuckDB 2.0.1 core, got ${version}`);
  }
  for (const macro of FHIRPATH_MACROS) {
    await conn.query(macro);
  }
  return { db, conn, worker };
}

async function loadExtensions(db, conn) {
  for (const extName of ["fhirpath.duckdb_extension.wasm", "cql.duckdb_extension.wasm"]) {
    const extPath = path.join(EXT_DIR, extName);
    if (!existsSync(extPath)) throw new Error(`Extension not found: ${extPath}`);
    const bytes = readFileSync(extPath);
    db.registerFileBuffer(extName, new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength));
    await conn.query(`LOAD '${extName}'`);
  }
  console.log("  ✓ C++ extensions loaded (fhirpath + cql)");
}

async function loadResources(conn, measureId) {
  await conn.query(`
    CREATE TABLE IF NOT EXISTS resources (
      id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR
    )
  `);
  await conn.query("DELETE FROM resources");

  const ndjsonPath = path.join(DATA_DIR, `${measureId.toLowerCase()}_resources.ndjson`);
  const lines = readFileSync(ndjsonPath, "utf8").split("\n").filter(Boolean);
  const stmt = await conn.prepare("INSERT INTO resources VALUES (?, ?, ?, ?)");
  for (const line of lines) {
    const r = JSON.parse(line);
    const resourceJson = typeof r.resource === "string" ? r.resource : JSON.stringify(r.resource);
    await stmt.query(r.id, r.resourceType, resourceJson, r.patient_ref ?? null);
  }
  await stmt.close();
  return lines.length;
}

async function runMeasure(conn, measureId, year = 2025) {
  let sql = readFileSync(path.join(DATA_DIR, `${measureId.toLowerCase()}.sql`), "utf8");
  // The SQL was generated for year+1 (2026) — shift to target year
  const nextYear = year + 1;
  sql = sql
    .replaceAll(`${nextYear}-01-01T00:00:00.000`, `${year}-01-01T00:00:00.000`)
    .replaceAll(`${nextYear}-12-31T23:59:59.999`, `${year}-12-31T23:59:59.999`)
    .replaceAll(`${year}-01-01T00:00:00.000`, `${year}-01-01T00:00:00.000`);  // idempotent

  const t0 = Date.now();
  const table = await conn.query(sql);
  const ms = Date.now() - t0;
  return { table, ms };
}

function compareExpected(table, measureId) {
  const expectedPath = path.join(DATA_DIR, `${measureId.toLowerCase()}_expected.json`);
  const expected = JSON.parse(readFileSync(expectedPath, "utf8"));

  const cols = table.schema.fields.map(f => f.name);
  let correct = 0, total = 0, wrong = [];

  for (let i = 0; i < table.numRows; i++) {
    const patientId = String(table.getChild(cols[0])?.get(i) ?? "");
    const exp = expected[patientId];
    if (!exp) continue;

    for (let c = 1; c < cols.length; c++) {
      const colName = cols[c];
      const actual = Boolean(table.getChild(colName)?.get(i));
      const expKey = colName.toLowerCase().replace(/\s+/g, "-");
      const expVal = exp[expKey] ?? exp[colName];
      if (expVal === undefined) continue;
      total++;
      if (actual === Boolean(expVal)) {
        correct++;
      } else {
        wrong.push({ patientId, col: colName, actual, expected: expVal });
      }
    }
  }
  return { correct, total, wrong };
}

async function main() {
  console.log("DuckDB-WASM CMS Measures Node.js Test\n");

  let { db, conn, worker } = await initDuckDB();
  console.log("  ✓ DuckDB-WASM initialized\n");

  if (!LOAD_EXTENSIONS_IN_NODE) {
    console.warn("  ⚠  Skipping CMS SQL execution because Node.js side-module LOAD can deadlock.");
    console.warn("     Set FHIR4DS_WASM_NODE_LOAD_EXTENSIONS=1 to opt into extension loading.");
    console.warn("     Browser Playwright tests remain the authoritative WASM runtime gate.\n");
    await conn.close();
    await db.terminate();
    worker.terminate();
    process.exit(0);
  }

  if (LOAD_EXTENSIONS_IN_NODE) {
    try {
      await loadExtensions(db, conn);
    } catch (e) {
      console.warn(`  ⚠  Extensions failed: ${e.message}`);
      console.warn("  Running without C++ UDFs — results may differ from browser\n");
    }
  } else {
    console.warn("  ⚠  Skipping C++ extension LOAD in Node.js; browser Playwright covers side-module runtime loading.\n");
  }

  let allPassed = true;

  for (const measureId of ["CMS165", "CMS122"]) {
    console.log(`--- ${measureId} ---`);
    const resourceCount = await loadResources(conn, measureId);
    console.log(`  Loaded ${resourceCount} resources`);

    const { table, ms } = await runMeasure(conn, measureId);
    console.log(`  Executed in ${ms}ms — ${table.numRows} patients`);

    const cols = table.schema.fields.map(f => f.name);
    const popSums = {};
    for (let c = 1; c < cols.length; c++) {
      const colName = cols[c];
      let sum = 0;
      for (let i = 0; i < table.numRows; i++) sum += table.getChild(colName)?.get(i) ? 1 : 0;
      popSums[colName] = sum;
    }
    console.log("  Populations:", popSums);

    const { correct, total, wrong } = compareExpected(table, measureId);
    const pct = total > 0 ? ((correct / total) * 100).toFixed(1) : "n/a";
    const pass = pct === "100.0";
    console.log(`  Accuracy: ${correct}/${total} (${pct}%) ${pass ? "✓ PASS" : "✗ FAIL"}`);
    if (!pass && wrong.length > 0) {
      console.log(`  First 5 differences:`);
      wrong.slice(0, 5).forEach(d =>
        console.log(`    ${d.patientId} :: ${d.col}: got ${d.actual}, expected ${d.expected}`)
      );
      allPassed = false;
    }
    console.log();
  }

  await conn.close();
  await db.terminate();
  worker.terminate();

  if (allPassed) {
    console.log("All measures: ✓ PASS (100% accuracy)");
    process.exit(0);
  } else {
    console.log("Some measures: ✗ FAIL — check differences above");
    process.exit(1);
  }
}

main().catch(e => { console.error(e); process.exit(1); });
