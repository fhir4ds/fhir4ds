/**
 * MADiE measure-package import (M2).
 *
 * Reads the export layout produced by MADiE's packaging-utility:
 *   <name>.zip
 *   ├── cql/<LibraryName>-<version>.cql        (plain CQL)
 *   ├── resources/measure-<name>-<version>.json (FHIR Measure)
 *   └── resources/library-<name>-<version>.json (FHIR Library w/ content)
 *
 * Rules:
 * - CQL files become library tabs, ordered main-first per
 *   Measure.library[0] when resolvable (falls back to cql/ order).
 * - The Measure resource (JSON preferred; XML accepted for Measure
 *   reading is out of scope v1) becomes the workspace Measure.
 * - Library resources' content[text/cql] is ignored when a matching
 *   cql/ file exists (cql/ is the authored source of truth).
 * - ValueSets referenced by the Measure's libraries but not packaged
 *   are surfaced as unsourced (the Terminology pane already handles
 *   that state).
 */

import { unzipSync } from "fflate";
import { readRemoteData } from "./remoteDataset";

/**
 * A whole canvas shipped as an example extra (`resources/extras/compose.json`).
 *
 * The MADiE layout carries ViewDefinitions one file at a time, which cannot
 * express a workspace whose Views and Queries are one document (R29) — the
 * OMOP example is 14 Views and 10 Queries answered together. So an example
 * package may ship the canvas itself:
 *
 *   { "document": <compose: 3 document>, "activeNode": "drug_exposure" }
 *
 * `document` is the model the app already runs (`web/shared/compose/
 * composeDocument.ts`); `activeNode` is the View or Query the example OPENS on
 * — part of the example, not a special case in the app. A malformed extra is a
 * refusal with the reason, never a silently empty canvas.
 */
export interface ExampleComposition {
  document: Record<string, unknown>;
  activeNode: string | null;
  /**
   * The NDJSON files the example's data lives in — absolute URLs, fetched at LOAD time
   * (`lib/remoteDataset.ts`). The OMOP example reads them from the public `fhir4ds/omop-demo`
   * Hugging Face dataset, the same files the viewing room's OMOP samples read, because the data
   * cannot ship in the app bundle. `null` when the example carries its data in the package.
   */
  remoteData: string[] | null;
}

export interface MadiePackage {
  libraries: Array<{ name: string; text: string }>;
  measure: Record<string, unknown> | null;
  /** Primary library name (Measure.library[0] resolution). */
  primary: string | null;
  warnings: string[];  /** S18 Muse: cleanroom extras (resources/extras/) — full-workspace
   *  round-trip: views, expected MeasureReports, Parameters. */
  extras: {
    views: Array<Record<string, unknown>>;
    expectedReports: Array<Record<string, unknown>>;
    parameters: Record<string, unknown> | null;
    /** A whole canvas, for an example that ships Views AND Queries together
     *  (the OMOP example): the composition document plus the node to open on.
     *  `null` for every package that carries ViewDefinitions instead. */
    compose: ExampleComposition | null;
  };
  /** S26 (item 11): packaged VALUESETS (resources/valueset-*.json) and
   *  test-case resources (tests/<case>/*.json, grouped per case) — the
   *  example-workspace autozips carry the full workspace payload. */
  valuesets: Array<Record<string, unknown>>;
  tests: Array<{ caseId: string; resources: Array<Record<string, unknown>> }>;
}

function libNameFromCql(text: string): string | null {
  const m = text.match(/^\s*library\s+([A-Za-z][A-Za-z0-9_]*)/m);
  return m ? m[1] : null;
}

/**
 * `resources/extras/compose.json` → the example's canvas and the node it opens
 * on. Every problem is named: an envelope without a document, or an `activeNode`
 * that is not one of the document's nodes, would silently open the wrong thing.
 */
export function readExampleComposition(value: unknown, at: string): ExampleComposition {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error(`${at}: must be an object with a "document" and an "activeNode"`);
  }
  const envelope = value as { document?: unknown; activeNode?: unknown; remoteData?: unknown };
  const document = envelope.document;
  if (!document || typeof document !== "object" || Array.isArray(document)) {
    throw new Error(`${at}: "document" must be the Views and Queries document`);
  }
  const nodes = (document as { nodes?: unknown }).nodes;
  if (!Array.isArray(nodes)) {
    throw new Error(`${at}: the document has no list of Views and Queries`);
  }
  const activeNode = envelope.activeNode;
  if (activeNode !== undefined && activeNode !== null) {
    if (typeof activeNode !== "string" || activeNode === "") {
      throw new Error(`${at}: "activeNode" must be the name of a View or Query`);
    }
    const labels = nodes.map((n) => (n && typeof n === "object" ? (n as { label?: unknown }).label : undefined));
    if (!labels.includes(activeNode)) {
      throw new Error(`${at}: "activeNode" is "${activeNode}", which is not one of the document's Views or Queries`);
    }
  }
  return {
    document: document as Record<string, unknown>,
    activeNode: typeof activeNode === "string" ? activeNode : null,
    remoteData: readRemoteData(envelope.remoteData, at),
  };
}

/** `urn:cleanroom:lib:X` | `X` | `http://.../Library/X` → X (best effort). */
function canonicalTail(url: string): string | null {
  if (url.startsWith("urn:cleanroom:lib:")) {
    return url.slice("urn:cleanroom:lib:".length) || null;
  }
  const seg = url.split("/").filter(Boolean);
  if (seg.length >= 2 && seg[seg.length - 2] === "Library") {
    return seg[seg.length - 1].split("|")[0] || null;
  }
  // S26: MADiE canonicals (https://madie.cms.gov/Library/<Name>) match
  // the /Library/ shape above; other http URLs fall back to the plain
  // last segment (name-only references from example packages).
  if (/^https?:/.test(url)) {
    return seg[seg.length - 1]?.split("|")[0] || null;
  }
  return seg.length === 1 ? seg[0] : null;
}

export function importMadiePackage(bytes: Uint8Array): MadiePackage {
  const warnings: string[] = [];
  const files = unzipSync(bytes);
  const decode = (b: Uint8Array) => new TextDecoder().decode(b);

  // 1. cql/ files → libraries
  const libraries: Array<{ name: string; text: string }> = [];
  const cqlKeys = Object.keys(files)
    .filter((k) => k.startsWith("cql/") && k.endsWith(".cql"))
    .sort();
  for (const key of cqlKeys) {
    const text = decode(files[key]);
    const name = libNameFromCql(text);
    if (!name) {
      warnings.push(`${key}: no library declaration — skipped`);
      continue;
    }
    if (libraries.some((l) => l.name === name)) {
      warnings.push(`${key}: duplicate library name ${name} — first wins`);
      continue;
    }
    libraries.push({ name, text });
  }

  // 2. resources/measure-*.json → the Measure
  let measure: Record<string, unknown> | null = null;
  const measureKeys = Object.keys(files)
    .filter((k) => k.startsWith("resources/") && k.includes("measure-") && k.endsWith(".json"))
    .sort();
  for (const key of measureKeys) {
    try {
      const parsed = JSON.parse(decode(files[key]));
      if (parsed?.resourceType === "Measure") {
        measure = parsed;
        break;
      }
    } catch (e) {
      warnings.push(`${key}: invalid JSON — skipped`);
    }
  }
  if (!measure && measureKeys.length === 0) {
    warnings.push("no resources/measure-*.json found in package");
  }

  // 3. Library resources: backfill any library lacking a cql/ twin.
  const libResKeys = Object.keys(files)
    .filter((k) => k.startsWith("resources/") && k.includes("library-") && k.endsWith(".json"))
    .sort();
  for (const key of libResKeys) {
    try {
      const parsed = JSON.parse(decode(files[key]));
      if (parsed?.resourceType !== "Library") continue;
      const cqlContent = (parsed.content ?? []).find(
        (c: Record<string, unknown>) => c?.contentType === "text/cql" && typeof c.data === "string",
      );
      if (!cqlContent) continue;
      const text = cqlContent.data;
      const name = libNameFromCql(text) ?? String(parsed.name ?? "");
      if (!name) continue;
      if (libraries.some((l) => l.name === name)) continue; // cql/ wins
      libraries.push({ name, text });
    } catch {
      warnings.push(`${key}: invalid JSON — skipped`);
    }
  }

  // 4. Primary: Measure.library[0] tail → matching tab; else first cql/.
  let primary: string | null = libraries[0]?.name ?? null;
  const libRefs = (measure?.library as string[] | undefined) ?? [];
  if (libRefs.length) {
    const tail = canonicalTail(libRefs[0]);
    if (tail && libraries.some((l) => l.name === tail)) {
      primary = tail;
    } else if (tail) {
      warnings.push(
        `Measure.library[0] (${libRefs[0]}) has no matching tab — using ${primary}`,
      );
    }
  }

  // 5. Main-first ordering (MADiE convention).
  if (primary) {
    const idx = libraries.findIndex((l) => l.name === primary);
    if (idx > 0) {
      const [mainLib] = libraries.splice(idx, 1);
      libraries.unshift(mainLib);
    }
  }

  // 6. S18 Muse: unpack cleanroom extras (resources/extras/) so a saved
  // full-workspace package round-trips views, expected reports, params.
  const extras = { views: [] as Array<Record<string, unknown>>, expectedReports: [] as Array<Record<string, unknown>>, parameters: null as Record<string, unknown> | null, compose: null as ExampleComposition | null };
  for (const key of Object.keys(files)) {
    if (!key.startsWith("resources/extras/")) continue;
    // The canvas extra is REFUSED loudly when it is malformed: a package that
    // meant to ship Views and Queries must not open an empty canvas instead.
    if (key === "resources/extras/compose.json") {
      let parsed: unknown;
      try {
        parsed = JSON.parse(decode(files[key]));
      } catch {
        throw new Error(`${key}: invalid JSON — the example's Views and Queries cannot be read`);
      }
      extras.compose = readExampleComposition(parsed, key);
      continue;
    }
    try {
      const parsed = JSON.parse(decode(files[key])) as Record<string, unknown>;
      if (key.includes("view-")) extras.views.push(parsed);
      else if (key.includes("expected-measurereport-")) extras.expectedReports.push(parsed);
      else if (key.endsWith("parameters.json")) {
        const param = (parsed.parameter as Array<{ name?: string; value?: unknown }> | undefined) ?? [];
        const out: Record<string, unknown> = {};
        for (const entry of param) {
          if (entry && typeof entry.name === "string") out[entry.name] = entry.value;
        }
        extras.parameters = out;
      }
    } catch {
      warnings.push(`${key}: invalid JSON — skipped`);
    }
  }

  // 7. S26 (item 11): packaged valuesets (resources/valueset-*.json) —
  //    additive; MADiE's own packages don't carry them and stay valid.
  const valuesets: Array<Record<string, unknown>> = [];
  for (const key of Object.keys(files)) {
    if (!key.startsWith("resources/valueset-") || !key.endsWith(".json")) continue;
    try {
      const parsed = JSON.parse(decode(files[key])) as Record<string, unknown>;
      if (parsed?.resourceType === "ValueSet") valuesets.push(parsed);
    } catch {
      warnings.push(`${key}: invalid JSON — skipped`);
    }
  }

  // 8. S26 (item 11): test-case resources (tests/<case>/*.json), grouped
  //    per case folder. MeasureReports inside a case are ignored here —
  //    expected results travel via extras when exported from the app.
  const tests: Array<{ caseId: string; resources: Array<Record<string, unknown>> }> = [];
  const caseIds = new Set<string>();
  for (const key of Object.keys(files)) {
    if (!key.startsWith("tests/") || !key.endsWith(".json")) continue;
    const parts = key.split("/");
    if (parts.length < 3) continue;
    caseIds.add(parts[1]);
  }
  for (const caseId of [...caseIds].sort()) {
    const resources: Array<Record<string, unknown>> = [];
    for (const key of Object.keys(files)) {
      if (!key.startsWith(`tests/${caseId}/`) || !key.endsWith(".json")) continue;
      try {
        const parsed = JSON.parse(decode(files[key])) as Record<string, unknown>;
        if (parsed?.resourceType === "MeasureReport") continue;
        if (parsed?.resourceType) resources.push(parsed);
      } catch {
        warnings.push(`${key}: invalid JSON — skipped`);
      }
    }
    if (resources.length) tests.push({ caseId, resources });
  }

  return { libraries, measure, primary, warnings, extras, valuesets, tests };
}
