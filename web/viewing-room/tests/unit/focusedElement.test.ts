import { describe, expect, it } from "vitest";
import { focusedElementOf } from "../../../shared/compose/focusedElement";

/** A shadow tree and a document, as the engines see them: `document.activeElement` is the HOST. */
function fakeRoot(activeElement: Element | null) {
  return { activeElement };
}
const nodeIn = (root: unknown, name: string) => ({ getRootNode: () => root, name }) as unknown as Node;

describe("focusedElementOf (the composer menus' one answer to \"who is focused\", RV-A4-02/RV-A4-04)", () => {
  it("asks the element's OWN root — inside a shadow root the document only knows the host", () => {
    const item = { name: "item" } as unknown as Element;
    const host = { name: "host" } as unknown as Element;
    const shadow = fakeRoot(item);
    const document_ = fakeRoot(host);
    // What the menu item sees, and what a `document.activeElement` read would have answered.
    expect(focusedElementOf(nodeIn(shadow, "item"))).toBe(item);
    expect(focusedElementOf(nodeIn(document_, "host"))).toBe(host);
    expect(document_.activeElement).not.toBe(item);
  });

  it("no element, or no root: null — never a guess", () => {
    expect(focusedElementOf(null)).toBeNull();
    expect(focusedElementOf(undefined)).toBeNull();
    expect(focusedElementOf(nodeIn(undefined, "x"))).toBeNull();
    expect(focusedElementOf(nodeIn({}, "x"))).toBeNull();
    expect(focusedElementOf(nodeIn({ activeElement: null }, "x"))).toBeNull();
  });

  it("the same item seen through the same root is the same element (so `items.findIndex` and `contains` work)", () => {
    const items = [{ name: "a" }, { name: "b" }] as unknown as Element[];
    const root = fakeRoot(items[1]);
    const at = items.findIndex((el) => el === focusedElementOf(nodeIn(root, "menu")));
    expect(at).toBe(1);
  });
});
