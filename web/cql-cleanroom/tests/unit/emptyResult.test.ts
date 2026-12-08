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
    ).toBe("No Condition records in this dataset.");
  });

  it("says it for a View too, by the resource its ViewDefinition names", () => {
    expect(
      emptyResultReason({ ...base, node: { kind: "view", label: "condition_occurrence_source" }, rowCount: 0 }),
    ).toBe("No Condition records in this dataset.");
  });

  it("names EVERY absent type the node reads, and only those", () => {
    // Condition and ConceptMap are both absent; Patient is absent too but this Query does not read it.
    const none = [{ type: "Patient", count: 0 }, { type: "ConceptMap", count: 0 }];
    const reason = emptyResultReason({ ...base, counts: none, node: { kind: "query", label: "condition_occurrence" }, rowCount: 0 });
    expect(reason).toBe("No Condition or ConceptMap records in this dataset.");
    expect(reason).not.toContain("Patient");
  });

  it("says only No matching rows. when every type the node reads is loaded", () => {
    expect(emptyResultReason({ ...base, node: { kind: "query", label: "person" }, rowCount: 0 })).toBe("No matching rows.");
  });

  it("says nothing when rows came back", () => {
    expect(emptyResultReason({ ...base, node: { kind: "query", label: "person" }, rowCount: 25 })).toBeNull();
  });

  it("says nothing for a FAILED run — the notice block carries that reason", () => {
    expect(
      emptyResultReason({ ...base, failed: true, node: { kind: "query", label: "condition_occurrence" }, rowCount: 0 }),
    ).toBeNull();
  });

  it("names the types it needs when no data is loaded at all", () => {
    expect(
      emptyResultReason({ ...base, datasetLoaded: false, node: { kind: "view", label: "person_source" }, rowCount: 0 }),
    ).toBe("No Patient records in this dataset.");
  });

  it("says nothing when there is no node to explain", () => {
    expect(emptyResultReason({ ...base, node: null, rowCount: 0 })).toBeNull();
  });
});

/**
 * The "Analytics on FHIR Demo" shape. Its concept map is the `ConceptMap` RESOURCE the app stages beside the
 * data (id `athena-crosswalk`, owner 2026-12-07), read through the `concept_map` View; the CMS125 package
 * carries no ConceptMap of its own. The map is derived from the data's own codes, so the walk names the
 * `ConceptMap` type the node READS — which the dataset now has — instead of a supplement it never needed.
 */
const serverDoc: ComposeDocument = {
  compose: 3,
  name: "Analytics on FHIR Demo",
  nodes: [
    { kind: "view", label: "measurement_source", resource: "https://example.org/ViewDefinition/m", viewDefinition: { name: "m", resource: "Observation", select: [] } },
    { kind: "view", label: "condition_occurrence_source", resource: "https://example.org/ViewDefinition/c", viewDefinition: { name: "c", resource: "Condition", select: [] } },
    { kind: "view", label: "concept_map", resource: "https://example.org/ViewDefinition/cm", viewDefinition: { name: "cm", resource: "ConceptMap", select: [] } },
    { kind: "query", label: "athena_concept_map", resource: "https://example.org/SQLQuery/am", sql: 'SELECT 1 FROM "concept_map"', dependsOn: ["concept_map"] },
    { kind: "query", label: "condition_occurrence", resource: "https://example.org/SQLQuery/co", sql: "SELECT 1", dependsOn: ["condition_occurrence_source", "athena_concept_map"] },
    { kind: "query", label: "measurement", resource: "https://example.org/SQLQuery/me", sql: "SELECT 1", dependsOn: ["measurement_source", "athena_concept_map"] },
  ],
  source: {
    endpoint: "https://fhir4ds-terminology-demo-server.hf.space",
    release: "2026.11.16.1",
    operation: "ConceptMap/$translate",
    concept_map: "urn:medterm4ds:athena-conceptmap",
    target_system: "urn:athena:concept-id",
    vocabularies: { SNOMED: "http://snomed.info/sct" },
    used_by: ["athena_concept_map"],
  },
};
/** CMS125 plus the ONE ConceptMap resource the app stages. */
const cms125 = [
  { type: "Patient", count: 66 },
  { type: "Condition", count: 24 },
  { type: "Observation", count: 15 },
  { type: "ConceptMap", count: 1 },
];

describe("the concept map is a resource, so it is walked like one", () => {
  it("names the ConceptMap a map-joined node reads (and nothing else)", () => {
    expect(nodeResourceTypes(serverDoc, "condition_occurrence").sort()).toEqual(["ConceptMap", "Condition"]);
    expect(nodeResourceTypes(serverDoc, "athena_concept_map")).toEqual(["ConceptMap"]);
  });

  it("a map-joined Query that matched nothing says so, and does not blame a type it has", () => {
    const reason = emptyResultReason({
      doc: serverDoc,
      counts: cms125,
      datasetLoaded: true,
      failed: false,
      node: { kind: "query", label: "measurement" },
      rowCount: 0,
    });
    expect(reason).toBe("No matching rows.");
  });

  it("names the ConceptMap when the data really has none (no map was derived)", () => {
    expect(
      emptyResultReason({
        doc: serverDoc,
        counts: cms125.filter((c) => c.type !== "ConceptMap"),
        datasetLoaded: true,
        failed: false,
        node: { kind: "query", label: "condition_occurrence" },
        rowCount: 0,
      }),
    ).toBe("No ConceptMap records in this dataset.");
  });

  it("still names a type the node really requires and the dataset lacks", () => {
    expect(
      emptyResultReason({
        doc: serverDoc,
        counts: [{ type: "Observation", count: 15 }, { type: "ConceptMap", count: 1 }],
        datasetLoaded: true,
        failed: false,
        node: { kind: "query", label: "condition_occurrence" },
        rowCount: 0,
      }),
    ).toBe("No Condition records in this dataset.");
  });

  it("keeps walking into a Query with no declared remote file (the OMOP example's own map)", () => {
    expect(nodeResourceTypes(doc, "person").sort()).toEqual(["ConceptMap", "Patient"]);
  });
});

/**
 * The map is staged BESIDE the dataset, so the dataset's own counts hold no `ConceptMap` — and the sentence
 * used to blame the map the node had just read ("No Condition or ConceptMap records", and for `measurement`
 * "No ConceptMap records" while the map node answered). `derived` is that one fact: the workspace staged the
 * `ConceptMap` resource the run built, so the type the node reads is present.
 */
const cms125WithoutMap = cms125.filter((c) => c.type !== "ConceptMap");

describe("a type the workspace DERIVES is present even though the dataset holds none of it", () => {
  it("does not name the ConceptMap a map-joined node just read", () => {
    expect(
      emptyResultReason({
        doc: serverDoc,
        counts: cms125WithoutMap,
        datasetLoaded: true,
        failed: false,
        derived: ["ConceptMap"],
        node: { kind: "query", label: "measurement" },
        rowCount: 0,
      }),
    ).toBe("No matching rows.");
  });

  it("still names the OTHER type the node requires and the dataset lacks", () => {
    expect(
      emptyResultReason({
        doc: serverDoc,
        counts: [{ type: "Observation", count: 15 }],
        datasetLoaded: true,
        failed: false,
        derived: ["ConceptMap"],
        node: { kind: "query", label: "condition_occurrence" },
        rowCount: 0,
      }),
    ).toBe("No Condition records in this dataset.");
  });

  it("names the ConceptMap when the workspace derives no map (no source, no codes, or a failed resolution)", () => {
    expect(
      emptyResultReason({
        doc: serverDoc,
        counts: cms125WithoutMap,
        datasetLoaded: true,
        failed: false,
        derived: [],
        node: { kind: "query", label: "measurement" },
        rowCount: 0,
      }),
    ).toBe("No ConceptMap records in this dataset.");
    // ...and an OMITTED `derived` is the same thing, never a silent exemption.
    expect(
      emptyResultReason({
        doc: serverDoc,
        counts: cms125WithoutMap,
        datasetLoaded: true,
        failed: false,
        node: { kind: "query", label: "measurement" },
        rowCount: 0,
      }),
    ).toBe("No ConceptMap records in this dataset.");
  });

  it("does not claim a derived type in a workspace with no data loaded at all", () => {
    // The map is derived FROM the dataset: with no dataset there is no map to have staged.
    expect(
      emptyResultReason({
        doc: serverDoc,
        counts: [],
        datasetLoaded: false,
        failed: false,
        derived: ["ConceptMap"],
        node: { kind: "query", label: "athena_concept_map" },
        rowCount: 0,
      }),
    ).toBe("No ConceptMap records in this dataset.");
  });
});
