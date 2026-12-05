/**
 * The View's `Reads` dropdown (2026-12-04, R31 re-cut): a View reads the CQL's
 * MeasureReports or ONE resource type of the loaded data, and the dropdown is a
 * single control over the two fields that say so — `source` (which table) and the
 * ViewDefinition's `resource` (which type). Resource types are not dependencies:
 * nothing here touches a Query's `dependsOn`.
 *
 * Owner batch 2 (2026-12-04): MeasureReport is ONE choice. It reads the CQL
 * evaluation's MeasureReports when they exist, and the dataset's own MeasureReport
 * resources when the CQL output is absent — the precedence is `measureReportReadTarget`
 * and the option's label says which source it will use.
 */
import { describe, expect, it } from "vitest";
import {
  DATASET_READ_PREFIX,
  MEASURE_REPORT_READ,
  MEASURE_REPORT_TYPE,
  measureReportReadTarget,
  readTargetOf,
  readValueOf,
  readsChoices,
  type ReadsAvailability,
} from "../../src/lib/readsChoice";

const avail = (reportsCount: number | null, datasetCount = 0): ReadsAvailability => ({ reportsCount, datasetCount });

describe("readValueOf — the dropdown shows what the View actually reads", () => {
  it("a dataset View is `dataset:<its own resource>`", () => {
    expect(readValueOf({ source: "dataset", viewDefinition: { resource: "Patient" } })).toBe("dataset:Patient");
  });

  it("a View over the CQL output is the one MeasureReport value", () => {
    expect(readValueOf({ source: "measureReports", viewDefinition: { resource: "MeasureReport" } })).toBe(MEASURE_REPORT_READ);
  });

  it("a View reading the dataset's MeasureReports is the SAME value — one concept, one option", () => {
    expect(readValueOf({ source: "dataset", viewDefinition: { resource: "MeasureReport" } })).toBe(MEASURE_REPORT_READ);
  });

  it("a View that has not said reads nothing (the control asks)", () => {
    expect(readValueOf({ viewDefinition: { resource: "Patient" } })).toBe("");
  });
});

describe("readTargetOf — choosing an option writes the table AND the type", () => {
  it("a resource type is the dataset, of that type", () => {
    expect(readTargetOf("dataset:Encounter", avail(66))).toEqual({ source: "dataset", resource: "Encounter" });
  });

  it("MeasureReport reads the CQL evaluation when it has reports", () => {
    expect(readTargetOf(MEASURE_REPORT_READ, avail(66, 3))).toEqual({ source: "measureReports", resource: MEASURE_REPORT_TYPE });
  });

  it("MeasureReport falls back to the dataset's own rows when the CQL output is absent", () => {
    expect(readTargetOf(MEASURE_REPORT_READ, avail(null, 3))).toEqual({ source: "dataset", resource: MEASURE_REPORT_TYPE });
    expect(readTargetOf(MEASURE_REPORT_READ, avail(0, 3))).toEqual({ source: "dataset", resource: MEASURE_REPORT_TYPE });
  });

  it("with neither source it stays on the CQL output (the View then says the measure must be evaluated)", () => {
    expect(readTargetOf(MEASURE_REPORT_READ, avail(null, 0))).toEqual({ source: "measureReports", resource: MEASURE_REPORT_TYPE });
  });

  it("anything else writes nothing (no silent guess)", () => {
    expect(readTargetOf("", avail(66))).toBeNull();
    expect(readTargetOf("dataset:", avail(66))).toBeNull();
    expect(readTargetOf("Patient", avail(66))).toBeNull();
  });
});

describe("measureReportReadTarget — the precedence, in one place", () => {
  it("CQL reports first, then the dataset's own MeasureReports, then the (empty) CQL table", () => {
    expect(measureReportReadTarget(avail(66, 3)).source).toBe("measureReports");
    expect(measureReportReadTarget(avail(1, 3)).source).toBe("measureReports");
    expect(measureReportReadTarget(avail(null, 1)).source).toBe("dataset");
    expect(measureReportReadTarget(avail(null, 0)).source).toBe("measureReports");
  });
});

describe("readsChoices — every type the data holds, with its count, then ONE MeasureReport", () => {
  it("one row per type, counts in the label, MeasureReport last", () => {
    const rows = readsChoices(
      [
        { type: "Condition", count: 24 },
        { type: "Patient", count: 66 },
      ],
      "Patient",
      avail(66),
    );
    expect(rows.map((r) => r.value)).toEqual(["dataset:Condition", "dataset:Patient", MEASURE_REPORT_READ]);
    expect(rows[0].label).toBe("Condition · 24 resources");
    expect(rows[2].label).toBe("MeasureReport · 66 reports (from the CQL evaluation)");
  });

  it("a dataset MeasureReport type never gets a second row — it is the ONE merged choice", () => {
    const rows = readsChoices(
      [
        { type: "Patient", count: 66 },
        { type: "MeasureReport", count: 4 },
      ],
      "Patient",
      avail(null, 4),
    );
    expect(rows.map((r) => r.value)).toEqual(["dataset:Patient", MEASURE_REPORT_READ]);
    expect(rows.filter((r) => r.value === MEASURE_REPORT_READ)).toHaveLength(1);
    expect(rows[1].label).toBe("MeasureReport · 4 resources (from the dataset)");
  });

  it("both sources: the label names the one it will use, the title explains the other", () => {
    const rows = readsChoices([{ type: "MeasureReport", count: 4 }], null, avail(66, 4));
    const row = rows.find((r) => r.value === MEASURE_REPORT_READ)!;
    expect(row.label).toBe("MeasureReport · 66 reports (from the CQL evaluation)");
    expect(row.title).toContain("4 MeasureReport resources");
    expect(row.title).toContain("only when the CQL output is absent");
  });

  it("singular grammar, and a session with no reports yet says so", () => {
    expect(readsChoices([{ type: "Patient", count: 1 }], "Patient", avail(null))[0].label).toBe("Patient · 1 resource");
    expect(readsChoices([], null, avail(null))[0].label).toBe("MeasureReport · none yet");
    expect(readsChoices([], null, avail(1))[0].label).toBe("MeasureReport · 1 report (from the CQL evaluation)");
  });

  it("the View's own type is offered even when the loaded data has none of it (count 0)", () => {
    const rows = readsChoices([{ type: "Patient", count: 3 }], "Encounter", avail(0));
    expect(rows.map((r) => r.value)).toEqual([`${DATASET_READ_PREFIX}Patient`, "dataset:Encounter", MEASURE_REPORT_READ]);
    expect(rows[1].label).toBe("Encounter · 0 resources");
  });

  it("a View already reading MeasureReport's own type does not add a dataset row for it", () => {
    const rows = readsChoices([{ type: "Patient", count: 3 }], "MeasureReport", avail(0));
    expect(rows.map((r) => r.value)).toEqual(["dataset:Patient", MEASURE_REPORT_READ]);
  });
});
