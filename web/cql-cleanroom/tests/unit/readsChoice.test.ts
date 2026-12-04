/**
 * The View's `Reads` dropdown (2026-12-04, R31 re-cut): a View reads the CQL's
 * MeasureReports or ONE resource type of the loaded data, and the dropdown is a
 * single control over the two fields that say so — `source` (which table) and the
 * ViewDefinition's `resource` (which type). Resource types are not dependencies:
 * nothing here touches a Query's `dependsOn`.
 */
import { describe, expect, it } from "vitest";
import { DATASET_READ_PREFIX, MEASURE_REPORTS_READ, readTargetOf, readValueOf, readsChoices } from "../../src/lib/readsChoice";

describe("readValueOf — the dropdown shows what the View actually reads", () => {
  it("a dataset View is `dataset:<its own resource>`", () => {
    expect(readValueOf({ source: "dataset", viewDefinition: { resource: "Patient" } })).toBe("dataset:Patient");
  });

  it("a View over the CQL output is `measureReports`", () => {
    expect(readValueOf({ source: "measureReports", viewDefinition: { resource: "MeasureReport" } })).toBe(MEASURE_REPORTS_READ);
  });

  it("a View that has not said reads nothing (the control asks)", () => {
    expect(readValueOf({ viewDefinition: { resource: "Patient" } })).toBe("");
  });
});

describe("readTargetOf — choosing an option writes the table AND the type", () => {
  it("a resource type is the dataset, of that type", () => {
    expect(readTargetOf("dataset:Encounter")).toEqual({ source: "dataset", resource: "Encounter" });
  });

  it("MeasureReports is the CQL's table, of MeasureReports", () => {
    expect(readTargetOf("measureReports")).toEqual({ source: "measureReports", resource: "MeasureReport" });
  });

  it("anything else writes nothing (no silent guess)", () => {
    expect(readTargetOf("")).toBeNull();
    expect(readTargetOf("dataset:")).toBeNull();
    expect(readTargetOf("Patient")).toBeNull();
  });
});

describe("readsChoices — every type the data holds, with its count, then the reports", () => {
  it("one row per type, counts in the label, reports last", () => {
    const rows = readsChoices(
      [
        { type: "Condition", count: 24 },
        { type: "Patient", count: 66 },
      ],
      "Patient",
      66,
    );
    expect(rows.map((r) => r.value)).toEqual(["dataset:Condition", "dataset:Patient", MEASURE_REPORTS_READ]);
    expect(rows[0].label).toBe("Condition · 24 resources");
    expect(rows[2].label).toBe("MeasureReports (CQL output) · 66 reports");
  });

  it("singular grammar, and a session with no reports yet says so", () => {
    expect(readsChoices([{ type: "Patient", count: 1 }], "Patient", null)[0].label).toBe("Patient · 1 resource");
    expect(readsChoices([], null, null)[0].label).toBe("MeasureReports (CQL output) · none yet");
    expect(readsChoices([], null, 1)[0].label).toBe("MeasureReports (CQL output) · 1 report");
  });

  it("the View's own type is offered even when the loaded data has none of it (count 0)", () => {
    const rows = readsChoices([{ type: "Patient", count: 3 }], "Encounter", 0);
    expect(rows.map((r) => r.value)).toEqual([`${DATASET_READ_PREFIX}Patient`, "dataset:Encounter", MEASURE_REPORTS_READ]);
    expect(rows[1].label).toBe("Encounter · 0 resources");
  });
});
