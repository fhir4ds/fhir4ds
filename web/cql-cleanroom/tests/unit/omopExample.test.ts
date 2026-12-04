/**
 * The OMOP example bundle — what the Cleanroom loads, and what it contains.
 *
 * The example is generated (`scripts/build_omop_example.py`) into
 * `public/examples/omop-workspace.zip`; this test reads the COMMITTED zip and
 * asserts the parts the app depends on, plus the loader's contract for the
 * canvas extra (`resources/extras/compose.json`) — an example that ships Views
 * AND Queries in one document, and the node it opens on.
 *
 * The generator's own mapping rules live in Python
 * (`fhir4ds/sqlquery/tests/test_omop_cleanroom_example.py`, which also plans and
 * runs the SQL on desktop DuckDB). This is the pair to it on the browser side:
 * the SAME artifact, checked as the app reads it.
 */

import { readFileSync } from "node:fs";
import path from "node:path";
import { zipSync } from "fflate";
import { describe, expect, it } from "vitest";
import { importMadiePackage, readExampleComposition } from "../../src/lib/madiePackage";
import { migrateComposeDocument, validateComposeDocument } from "../../../shared/compose/composeDocument";

const REPO_ROOT = path.resolve(__dirname, "../../../..");
const EXAMPLE = path.resolve(__dirname, "../../public/examples/omop-workspace.zip");
const PIN = path.join(REPO_ROOT, "web/viewing-room/scripts/omop_concept_map_pin.json");

const DEFAULT_NODE = "drug_exposure";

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
    const views = document.nodes.filter((n) => n.kind === "view");
    const queries = document.nodes.filter((n) => n.kind === "query");
    expect(views).toHaveLength(14);
    expect(queries).toHaveLength(10);
    const labels = document.nodes.map((n) => n.label);
    expect(new Set(labels).size).toBe(labels.length);
    // Every label is a sql-name: a label IS the table name a Query reads.
    for (const label of labels) expect(label).toMatch(/^[A-Za-z][A-Za-z0-9_]*$/);
    // The concept map is the server's Query; the dataset's own ConceptMap is a View beside it (R23).
    expect(queries.map((n) => n.label)).toContain("omop_conceptmap");
    expect(views.map((n) => n.label)).toContain("dataset_conceptmap");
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

  it("carries the pinned server file as provenance, and reads it", () => {
    const pin = JSON.parse(readFileSync(PIN, "utf8")) as { file_url: string; release: string; md5: string; row_count: number; size_bytes: number };
    const document = pkg.extras.compose?.document as {
      sources: Array<{ url: string; release: string; md5: string; row_count: number; size_bytes: number; used_by: string[] }>;
      nodes: Array<{ label: string; sql?: string }>;
    };
    expect(document.sources).toHaveLength(1);
    const [source] = document.sources;
    expect(source.url).toBe(pin.file_url);
    expect(source.release).toBe(pin.release);
    expect(source.md5).toBe(pin.md5);
    expect(source.row_count).toBe(pin.row_count);
    expect(source.size_bytes).toBe(pin.size_bytes);
    expect(source.used_by).toEqual(["omop_conceptmap"]);
    const node = document.nodes.find((n) => n.label === "omop_conceptmap")!;
    expect(node.sql).toContain(`read_parquet('${pin.file_url}')`);
    expect(node.sql).toContain('FROM "dataset_conceptmap" AS d');
    expect(node.sql?.split("https://").length).toBe(2); // one URL, and it is the pinned file
  });

  it("leaves no omop.<name> reference behind", () => {
    const nodes = (pkg.extras.compose?.document as { nodes: Array<{ label: string; sql?: string }> }).nodes;
    for (const node of nodes) {
      expect(node.sql ?? "").not.toMatch(/\bomop\s*\./i);
    }
  });

  it("carries FHIR resources only — no concept-map snapshot, no libraries, no measure", () => {
    expect(pkg.libraries).toHaveLength(0);
    expect(pkg.measure).toBeNull();
    const resources = pkg.tests.flatMap((t) => t.resources);
    expect(resources.length).toBeGreaterThan(900);
    for (const resource of resources) {
      expect(resource.resourceType).toBeTruthy();
      expect(resource.resourceType).not.toBe("ConceptMap");
    }
  });
});

describe("the canvas extra's contract", () => {
  it("reads a document plus the node to open on", () => {
    const pkg = importMadiePackage(
      zipOf({
        "resources/extras/compose.json": JSON.stringify({
          document: { compose: 3, name: "Example", nodes: [{ kind: "query", label: "a", resource: "u:a", sql: "SELECT 1", dependsOn: [] }] },
          activeNode: "a",
        }),
      }),
    );
    expect(pkg.extras.compose?.activeNode).toBe("a");
    expect(pkg.libraries).toHaveLength(0);
  });

  it("refuses an envelope whose activeNode names no node", () => {
    const value = { document: { compose: 3, name: "Example", nodes: [{ kind: "view", label: "a" }] }, activeNode: "b" };
    expect(() => readExampleComposition(value, "compose.json")).toThrow(/activeNode/);
  });

  it("refuses an envelope with no document", () => {
    expect(() => readExampleComposition({ activeNode: "a" }, "compose.json")).toThrow(/document/);
  });

  it("refuses a canvas extra that is not JSON", () => {
    expect(() => importMadiePackage(zipOf({ "resources/extras/compose.json": "{not json" }))).toThrow(/invalid JSON/);
  });
});
