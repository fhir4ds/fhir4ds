/**
 * The OMOP example bundle — what the Cleanroom loads, and what it contains.
 *
 * The example is generated (`scripts/build_omop_example.py`) into
 * `public/examples/omop-workspace.zip`; this test reads the COMMITTED zip and
 * asserts the parts the app depends on, plus the loader's contract for the
 * canvas extra (`resources/extras/compose.json`) — an example that ships Views
 * AND Queries in one document, the node it opens on, and the NDJSON files it
 * declares instead of carrying (owner, 2026-12-04: the data lives in the public
 * `fhir4ds/omop-demo` Hugging Face dataset, because the app bundle is served by
 * fhir4ds.com and cannot carry ~10 MB of FHIR resources).
 *
 * The fetch/parse path itself is `tests/unit/remoteDataset.test.ts` (mocked
 * bodies); the generator's mapping rules and the SQL are pinned in Python
 * (`fhir4ds/sqlquery/tests/test_omop_cleanroom_example.py`), which also plans
 * and runs the SQL on desktop DuckDB.
 */

import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { zipSync } from "fflate";
import { describe, expect, it } from "vitest";
import { importMadiePackage, readExampleComposition } from "../../src/lib/madiePackage";
import { migrateComposeDocument, validateComposeDocument } from "../../../shared/compose/composeDocument";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, "../../../..");
const EXAMPLE = path.resolve(HERE, "../../public/examples/omop-workspace.zip");
const PIN = path.join(REPO_ROOT, "web/viewing-room/scripts/omop_concept_map_pin.json");
const VIEWING_ROOM_SAMPLES = path.join(REPO_ROOT, "web/viewing-room/src/lib/samples.ts");

const DEFAULT_NODE = "drug_exposure";
/** The three NDJSON files the example declares — the viewing room's own `remoteResources` names. */
const DATA_FILES = ["patient-resources.ndjson", "encounter-resources.ndjson", "medication-resources.ndjson"];

function loadExample() {
  return importMadiePackage(new Uint8Array(readFileSync(EXAMPLE)));
}

function zipOf(files: Record<string, string>): Uint8Array {
  const encoded: Record<string, Uint8Array> = {};
  for (const [name, text] of Object.entries(files)) encoded[name] = new TextEncoder().encode(text);
  return zipSync(encoded);
}

describe("the committed OMOP example", () => {
  const pkg = loadExample();

  it("ships ONE canvas holding every View and every Query of the OMOP mapping", () => {
    expect(pkg.extras.compose).not.toBeNull();
    const document = pkg.extras.compose?.document as { compose: number; nodes: Array<{ kind: string; label: string; source?: string }> };
    expect(document.compose).toBe(3);
    // 15 Views: the mapping's 13 (with no vocabulary in them) plus `medication` and `concept_map` — the map
    // is the resolved ConceptMap RESOURCE, read through a View. 10 Queries: the 9 manifest tables plus
    // `athena_concept_map`.
    const views = document.nodes.filter((n) => n.kind === "view");
    const queries = document.nodes.filter((n) => n.kind === "query");
    expect(views).toHaveLength(15);
    expect(queries).toHaveLength(10);
    const labels = document.nodes.map((n) => n.label);
    expect(new Set(labels).size).toBe(labels.length);
    for (const label of labels) expect(label).toMatch(/^[A-Za-z][A-Za-z0-9_]*$/);
    expect(queries.map((n) => n.label)).toContain("athena_concept_map");
    expect(views.map((n) => n.label)).toEqual(expect.arrayContaining(["medication", "concept_map"]));
    expect(views.map((n) => n.label)).not.toContain("dataset_conceptmap");
    expect(queries.map((n) => n.label)).not.toContain("omop_conceptmap");
    // This example has no CQL library, so every View reads the loaded DATASET — never a reports table.
    for (const view of views) expect(view.source).toBe("dataset");
  });

  it("opens on drug_exposure, and that node is one of its Queries", () => {
    expect(pkg.extras.compose?.activeNode).toBe(DEFAULT_NODE);
    const nodes = (pkg.extras.compose?.document as { nodes: Array<{ kind: string; label: string }> }).nodes;
    expect(nodes.find((n) => n.label === DEFAULT_NODE)?.kind).toBe("query");
  });

  it("is a document the app accepts as it is", () => {
    const document = migrateComposeDocument(pkg.extras.compose?.document);
    expect(document).not.toBeNull();
    expect(validateComposeDocument(document!)).toBeNull();
  });

  it("DECLARES its data — the viewing room's own Hugging Face files, nothing bundled", () => {
    const urls = pkg.extras.compose?.remoteData;
    expect(urls).toHaveLength(3);
    // The same base and the same file names the viewing room's samples use: one dataset, two apps.
    const samples = readFileSync(VIEWING_ROOM_SAMPLES, "utf8");
    const base = /OMOP_DATA_BASE\s*=\s*"([^"]+)"/.exec(samples)?.[1];
    expect(base).toBe("https://huggingface.co/datasets/fhir4ds/omop-demo/resolve/main");
    expect(urls).toEqual(DATA_FILES.map((name) => `${base}/${name}`));
    for (const name of DATA_FILES) expect(samples).toContain(`"${name}"`);
    // And NO resource rides along: the package carries the document and its note only.
    expect(pkg.tests.flatMap((t) => t.resources)).toHaveLength(0);
    expect(pkg.libraries).toHaveLength(0);
    expect(pkg.measure).toBeNull();
  });

  it("declares WHERE the concept map comes from, and its node reads the resolved VIEW", () => {
    const pin = JSON.parse(readFileSync(PIN, "utf8")) as { release: string; vocabularies: Record<string, string> };
    const document = pkg.extras.compose?.document as {
      source: {
        endpoint: string;
        release: string;
        operation: string;
        concept_map: string;
        target_system: string;
        vocabularies: Record<string, string>;
        code_paths: Array<{ resource: string; field: string; system: string }>;
        used_by: string[];
      };
      nodes: Array<{ kind: string; label: string; sql?: string }>;
    };
    // Machine provenance, not a file: the server, its release, the operation and the vocabulary map.
    expect(document.source.endpoint).toBe("https://fhir4ds-terminology-demo-server.hf.space");
    expect(document.source.operation).toBe("ConceptMap/$translate");
    expect(document.source.concept_map).toBe("urn:medterm4ds:athena-conceptmap");
    expect(document.source.target_system).toBe("urn:athena:concept-id");
    // No `table`: the answer is a ConceptMap RESOURCE the app inserts, and a View reads it.
    expect(document.source).not.toHaveProperty("table");
    expect(document.source.release).toBe(pin.release);
    expect(document.source.vocabularies.SNOMED).toBe("http://snomed.info/sct");
    // The declaration's map is the View's own rule PLUS the server's: a superset of the descriptor's.
    expect(Object.keys(document.source.vocabularies)).toEqual(
      expect.arrayContaining(Object.keys(pin.vocabularies)),
    );
    // The one code field that carries no system of its own (the OMOP mapping reads it as a vocabulary).
    expect(document.source.code_paths).toEqual([
      { resource: "Patient", field: "gender", system: "http://hl7.org/fhir/administrative-gender" },
    ]);
    expect(document.source.used_by).toEqual(["athena_concept_map"]);

    // The node reads the concept_map VIEW and NOTHING else: no file, no URL, no read_parquet, no supplement.
    const node = document.nodes.find((n) => n.label === "athena_concept_map")!;
    expect(node.sql).toContain('FROM "concept_map"');
    // …and that View is the flattening of the ONE resource the app inserts, and only that one.
    const view = document.nodes.find((n) => n.label === "concept_map")!;
    expect(JSON.stringify(view)).toContain("athena-crosswalk");
    // The Views carry no vocabulary: no constant anywhere, and the type concepts are the Queries'.
    for (const v of document.nodes.filter((n) => n.kind === "view")) {
      const definition = JSON.stringify(v);
      expect(definition).not.toContain('"constant"');
      expect(definition).not.toContain("http://www.nlm.nih.gov/research/umls/rxnorm");
    }
    expect(node.sql).not.toContain("read_parquet");
    expect(node.sql).not.toContain("https://");
    expect(node.sql).not.toContain("dataset_conceptmap");
    // The map names NO vocabulary: the priority lives in the library's `vocabulary.json` and the
    // shipped Query's `vocabulary` CTE, not in anything this app builds at runtime.
    expect(node.sql).not.toContain("THEN 'SNOMED'");
    expect(node.sql).not.toContain("THEN 'RxNorm'");
    expect(node.sql).not.toContain("vocabulary_id");
    // …and the FHIR-vocabulary anchors still ride it, because no Athena source-code map can express them.
    for (const code of ["8507", "8532", "9202", "38000245", "43542353"]) expect(node.sql).toContain(code);
  });

  it("leaves no omop.<name> reference behind", () => {
    const nodes = (pkg.extras.compose?.document as { nodes: Array<{ label: string; sql?: string }> }).nodes;
    for (const node of nodes) {
      expect(node.sql ?? "").not.toMatch(/\bomop\s*\./i);
    }
  });
});

describe("the canvas extra's contract", () => {
  const query = { kind: "query", label: "a", resource: "u:a", sql: "SELECT 1", dependsOn: [] };

  it("reads a document, the node to open on, and the data files it declares", () => {
    const pkg = importMadiePackage(
      zipOf({
        "resources/extras/compose.json": JSON.stringify({
          document: { compose: 3, name: "Example", nodes: [query] },
          activeNode: "a",
          remoteData: ["https://example.test/a-resources.ndjson"],
        }),
      }),
    );
    expect(pkg.extras.compose?.activeNode).toBe("a");
    expect(pkg.extras.compose?.remoteData).toEqual(["https://example.test/a-resources.ndjson"]);
    expect(pkg.libraries).toHaveLength(0);
  });

  it("reads a package that carries its own data as before (no remoteData)", () => {
    const pkg = importMadiePackage(
      zipOf({
        "resources/extras/compose.json": JSON.stringify({ document: { compose: 3, name: "Example", nodes: [query] } }),
        "tests/case/Patient-p1.json": JSON.stringify({ resourceType: "Patient", id: "p1" }),
      }),
    );
    expect(pkg.extras.compose?.remoteData).toBeNull();
    expect(pkg.tests.flatMap((t) => t.resources)).toHaveLength(1);
  });

  it("refuses an envelope whose activeNode names no node", () => {
    const value = { document: { compose: 3, name: "Example", nodes: [{ kind: "view", label: "a" }] }, activeNode: "b" };
    expect(() => readExampleComposition(value, "compose.json")).toThrow(/activeNode/);
  });

  it("refuses an envelope with no document, and a relative data URL", () => {
    expect(() => readExampleComposition({ activeNode: "a" }, "compose.json")).toThrow(/document/);
    expect(() =>
      readExampleComposition({ document: { compose: 3, name: "E", nodes: [query] }, remoteData: ["resources.ndjson"] }, "compose.json"),
    ).toThrow(/absolute http\(s\) URL/);
  });

  it("refuses a canvas extra that is not JSON", () => {
    expect(() => importMadiePackage(zipOf({ "resources/extras/compose.json": "{not json" }))).toThrow(/invalid JSON/);
  });
});
