import { describe, expect, it } from "vitest";
import { PICKER_CAP, moreLabel, windowPicker } from "../../../shared/compose/pickerWindow";

describe("pickerWindow (Amendment 6, R15): the dependency picker lists a few nodes and one '+N more' row", () => {
  const labels = (n: number) => Array.from({ length: n }, (_, i) => `node${i}`);

  it("a short list is whole, with no row", () => {
    expect(windowPicker(labels(PICKER_CAP), false)).toEqual({ shown: labels(PICKER_CAP), hiddenCount: 0 });
    expect(windowPicker([], false).hiddenCount).toBe(0);
  });

  it("the cap is the owner's 5 (R18 superseded), and a long list is cut to it and the row counts the rest — in order, names untouched", () => {
    const w = windowPicker(labels(9), false);
    expect(w.shown).toEqual(labels(5));
    expect(w.hiddenCount).toBe(4);
    expect(moreLabel(w.hiddenCount)).toBe("+4 more");
  });

  it("expanded, the same list is whole and the row is gone", () => {
    expect(windowPicker(labels(9), true)).toEqual({ shown: labels(9), hiddenCount: 0 });
  });
});
