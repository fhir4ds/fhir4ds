/**
 * The element that has the focus WHERE `el` lives.
 *
 * `document.activeElement` cannot answer that inside a shadow root (an
 * embedded web component): there it is always the HOST, so a menu that asks
 * it which of its items is focused sees none — ArrowDown sticks on the first
 * item and ArrowUp does nothing (RV-A4-02 in the viewing room, RV-A4-04 in the
 * Cleanroom). The menu asks its own root instead. One function for every app,
 * so the two copies of the hook cannot diverge again. Pure: no React.
 */
export function focusedElementOf(el: Node | null | undefined): Element | null {
  const root = el?.getRootNode() as Document | ShadowRoot | undefined;
  return root?.activeElement ?? null;
}
