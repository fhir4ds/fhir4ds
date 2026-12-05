/**
 * "A zero-row answer says why" (owner, 2026-12-04: "im getting 0 rows from any of the omop views/queries").
 *
 * The OMOP example's canvas lists every table; the dataset it declares holds no Condition, Procedure,
 * Device, Measurement or Observation resources, so those nodes answer 0 rows. The app used to say nothing.
 * The reason is DERIVED from the dataset's resource-type counts (the ones the Reads control shows) and the
 * resource types the node reads — never guessed, and never shown for a row-bearing or failed run.
 */

import { describe, expect, it } from "vitest";
import { emptyResultReason, nodeResourceTypes } from "../../src/lib/emptyResult";
import type { ComposeDocument } from "../../../shared/compose/composeDocument";

/** The OMOP shape: a View per resource type, and a Query per table that reads its View. */
const doc: ComposeDocument = {
  compose: 3,
  name: "OMOP",
  nodes: [
    { kind: "view", label: "condition_occurrence_source", resource: "https://example.org/ViewDefinition/c", viewDefinition: { name: "c", resource: "Condition", select: [] } },
    { kind: "view", label: "person_source", resource: "https://example.org/ViewDefinition/p", viewDefinition: { name: "p", resource: "Patient", select: [] } },
    { kind: "view", label: "dataset_conceptmap", resource: "https://example.org/ViewDefinition/cm", viewDefinition: { name: "cm", resource: "ConceptMap", select: [] } },
    { kind: "query", label: "condition_occurrence", resource: "https://example.org/SQLQuery/co", sql: "SELECT 1", dependsOn: ["condition_occurrence_source", "omop_conceptmap"] },
    { kind: "query", label: "omop_conceptmap", resource: "https://example.org/SQLQuery/cm", sql: "SELECT 1", dependsOn: ["dataset_conceptmap"] },
    { kind: "query", label: "person", resource: "https://example.org/SQLQuery/p", sql: "SELECT 1", dependsOn: ["person_source", "omop_conceptmap"] },
  ],
};

/** The dataset the HF files actually carry: Patients, Encounters, medications — and the ConceptMaps. */
const counts = [
  { type: "Patient", count: 25 },
  { type: "Encounter", count: 1284 },
  { type: "MedicationRequest", count: 1143 },
  { type: "ConceptMap", count: 3 },
];

const base = { doc, counts, datasetLoaded: true, failed: false };

describe("nodeResourceTypes", () => {
  it("is a View's own resource", () => {
    expect(nodeResourceTypes(doc, "condition_occurrence_source")).toEqual(["Condition"]);
  });

  it("is every resource type a Query reaches through its dependencies, however deep", () => {
    // condition_occurrence → condition_occurrence_source (Condition) → omop_conceptmap → dataset_conceptmap
    expect(nodeResourceTypes(doc, "condition_occurrence").sort()).toEqual(["ConceptMap", "Condition"]);
  });

  it("is empty for a label the document does not hold", () => {
    expect(nodeResourceTypes(doc, "nope")).toEqual([]);
  });
});

describe("emptyResultReason", () => {
  it("names the resource type the dataset has none of — the sentence the owner asked for", () => {
    expect(
      emptyResultReason({ ...base, node: { kind: "query", label: "condition_occurrence" }, rowCount: 0 }),
    ).toBe("This dataset has no Condition resource (0 loaded), so Query condition_occurrence answers no rows.");
  });

  it("says it for a View too, by the resource its ViewDefinition names", () => {
    expect(
      emptyResultReason({ ...base, node: { kind: "view", label: "condition_occurrence_source" }, rowCount: 0 }),
    ).toBe("This dataset has no Condition resource (0 loaded), so View condition_occurrence_source answers no rows.");
  });

  it("names EVERY absent type the node reads, and only those", () => {
    // Condition and ConceptMap are both absent; Patient is absent too but this Query does not read it.
    const none = [{ type: "Patient", count: 0 }, { type: "ConceptMap", count: 0 }];
    const reason = emptyResultReason({ ...base, counts: none, node: { kind: "query", label: "condition_occurrence" }, rowCount: 0 });
    expect(reason).toBe(
      "This dataset has no Condition and ConceptMap resources (0 loaded), so Query condition_occurrence answers no rows.",
    );
    expect(reason).not.toContain("Patient");
  });

  it("says what it DID read when every type the node reads is loaded", () => {
    expect(emptyResultReason({ ...base, node: { kind: "query", label: "person" }, rowCount: 0 })).toBe(
      "Query person read Patient 25, ConceptMap 3 and no row matched.",
    );
  });

  it("says nothing when rows came back", () => {
    expect(emptyResultReason({ ...base, node: { kind: "query", label: "person" }, rowCount: 25 })).toBeNull();
  });

  it("says nothing for a FAILED run — the notice block carries that reason", () => {
    expect(
      emptyResultReason({ ...base, failed: true, node: { kind: "query", label: "condition_occurrence" }, rowCount: 0 }),
    ).toBeNull();
  });

  it("says the workspace is empty when no data is loaded at all", () => {
    expect(
      emptyResultReason({ ...base, datasetLoaded: false, node: { kind: "view", label: "person_source" }, rowCount: 0 }),
    ).toBe("This workspace has no data loaded, so View person_source has nothing to read.");
  });

  it("says nothing when there is no node to explain", () => {
    expect(emptyResultReason({ ...base, node: null, rowCount: 0 })).toBeNull();
  });
});

/**
 * The "Analytics on FHIR Demo" shape (owner batch 5, 2026-12-05). Its concept map is `omop_conceptmap`,
 * a Query that reads a DECLARED remote file (`doc.sources`) and, on this dataset, has no supplement at
 * all: the CMS125 package carries no ConceptMap. Walking through it made every map-joined node with 0
 * rows claim "no ConceptMap resource (0 loaded)" — blaming a supplement for an answer the SERVER gives,
 * and reading (correctly, from the owner's seat) as if the empty dataset ConceptMap had disabled the
 * concept ids. A remote-backed Query is answered by its file; the dataset Views it unions in are
 * supplements, never requirements.
 */
const serverMapUrl = "https://example.org/athena/concept-map/2026.11.16.1.parquet";
const serverDoc: ComposeDocument = {
  compose: 3,
  name: "Analytics on FHIR Demo",
  nodes: [
    { kind: "view", label: "measurement_source", resource: "https://example.org/ViewDefinition/m", viewDefinition: { name: "m", resource: "Observation", select: [] } },
    { kind: "view", label: "condition_occurrence_source", resource: "https://example.org/ViewDefinition/c", viewDefinition: { name: "c", resource: "Condition", select: [] } },
    { kind: "query", label: "omop_conceptmap", resource: "https://example.org/SQLQuery/cm", sql: `SELECT 1 FROM read_parquet('${serverMapUrl}')`, dependsOn: [] },
    { kind: "query", label: "condition_occurrence", resource: "https://example.org/SQLQuery/co", sql: "SELECT 1", dependsOn: ["condition_occurrence_source", "omop_conceptmap"] },
    { kind: "query", label: "measurement", resource: "https://example.org/SQLQuery/me", sql: "SELECT 1", dependsOn: ["measurement_source", "omop_conceptmap"] },
  ],
  sources: [{ url: serverMapUrl, release: "2026.11.16.1", md5: "be0e4f71defd4840575c0a7f58c3e516", row_count: 3345294, size_bytes: 26997271, used_by: ["omop_conceptmap"] }],
};
/** CMS125: no ConceptMap at all, 15 Observations, 24 Conditions. */
const cms125 = [
  { type: "Patient", count: 66 },
  { type: "Condition", count: 24 },
  { type: "Observation", count: 15 },
];

describe("a remote-backed concept map is not a dataset requirement", () => {
  it("does not report the ConceptMap a server-backed map reads", () => {
    expect(nodeResourceTypes(serverDoc, "condition_occurrence")).toEqual(["Condition"]);
    expect(nodeResourceTypes(serverDoc, "omop_conceptmap")).toEqual([]);
  });

  it("explains a 0-row map-joined Query by what it read, never by the absent ConceptMap", () => {
    const reason = emptyResultReason({
      doc: serverDoc,
      counts: cms125,
      datasetLoaded: true,
      failed: false,
      node: { kind: "query", label: "measurement" },
      rowCount: 0,
    });
    expect(reason).toBe("Query measurement read Observation 15 and no row matched.");
    expect(reason).not.toContain("ConceptMap");
  });

  it("still names a type the node really requires and the dataset lacks", () => {
    expect(
      emptyResultReason({
        doc: serverDoc,
        counts: [{ type: "Observation", count: 15 }, { type: "ConceptMap", count: 0 }],
        datasetLoaded: true,
        failed: false,
        node: { kind: "query", label: "condition_occurrence" },
        rowCount: 0,
      }),
    ).toBe("This dataset has no Condition resource (0 loaded), so Query condition_occurrence answers no rows.");
  });

  it("keeps walking into a Query with no declared remote file (the OMOP example's own map)", () => {
    expect(nodeResourceTypes(doc, "person").sort()).toEqual(["ConceptMap", "Patient"]);
  });
});
