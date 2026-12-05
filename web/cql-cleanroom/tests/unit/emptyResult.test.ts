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
