/**
 * A menu that renders through a portal and floats `position: fixed` beside
 * its anchor button (below, right-aligned; flipped above when there is no
 * room below). Nothing in the DOM clips it. It closes on Escape, on Tab, on
 * a pointer press outside, and when a scroll takes its anchor out of view;
 * any other scroll or resize re-places it. The
 * arrow keys move between its items; Enter/Space activate the focused one.
 */

import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from "react";
import { focusedElementOf } from "../../shared/compose/focusedElement";

export function useAnchoredMenu(
  open: boolean,
  anchor: RefObject<HTMLElement | null>,
  testId: string,
  close: () => void,
): { ref: RefObject<HTMLDivElement | null>; style: CSSProperties; firstItem: RefObject<HTMLButtonElement | null>; onKeyDown: (e: ReactKeyboardEvent<HTMLDivElement>) => void } {
  const ref = useRef<HTMLDivElement | null>(null);
  const firstItem = useRef<HTMLButtonElement | null>(null);
  // The focused element WHERE the menu lives (a shadow root's `document.activeElement` is the HOST).
  const focusedIn = focusedElementOf;
  // Off-stage and hidden until placed (a layout effect, before first paint), so nothing ever flashes.
  const [style, setStyle] = useState<CSSProperties>({ position: "fixed", left: -10_000, top: -10_000, visibility: "hidden" });

  const place = () => {
    const button = anchor.current;
    const menu = ref.current;
    if (!button || !menu) return;
    const r = button.getBoundingClientRect();
    // The anchor scrolled out of view: there is nothing left to hang the menu from.
    if (r.bottom < 0 || r.top > window.innerHeight || r.right < 0 || r.left > window.innerWidth) {
      close();
      return;
    }
    const firstTime = menu.style.visibility !== "visible";
    const w = menu.offsetWidth;
    const h = menu.offsetHeight;
    const left = Math.max(4, Math.min(r.right - w, window.innerWidth - 4 - w));
    const below = r.bottom + 4;
    const top = below + h <= window.innerHeight - 4 ? below : Math.max(4, r.top - 4 - h);
    // Shown by the DOM write (immediate), and by React's (the source of truth for the next render).
    menu.style.visibility = "visible";
    setStyle({ position: "fixed", left, top, visibility: "visible" });
    // Focus lands on the first item the moment the menu is on stage.
    if (firstTime) firstItem.current?.focus({ preventScroll: true });
  };

  useLayoutEffect(() => {
    if (!open) return;
    place();
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  // Every opening starts off-stage and hidden, so the first item is focused exactly once per opening.
  useEffect(() => {
    if (!open) setStyle({ position: "fixed", left: -10_000, top: -10_000, visibility: "hidden" });
  }, [open]);

  // The menu's keys, as a plain function: React's onKeyDown and the document listener below both call it.
  const onKey = (e: { key: string; preventDefault(): void }) => {
    const items = Array.from(ref.current?.querySelectorAll<HTMLElement>('[role="menuitem"], [role="option"]') ?? []);
    const at = items.findIndex((el) => el === focusedIn(ref.current));
    if (e.key === "Escape") {
      e.preventDefault();
      close();
      anchor.current?.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Home" || e.key === "End") {
      e.preventDefault();
      const step = e.key === "ArrowDown" || e.key === "End" ? 1 : -1;
      const next = e.key === "Home" ? items[0] : e.key === "End" ? items.at(-1) : items[(at + step + items.length) % items.length];
      next?.focus();
    } else if (e.key === "Tab") {
      close();
    }
  };

  useEffect(() => {
    if (!open) return;
    const onPointer = (e: PointerEvent) => {
      // A pointer event can target a TEXT node (never an Element): `closest()` only exists on Element.
      // A SHADOW ROOT retargets the event on its way to `window`, so the element seen here is the HOST
      // and `closest()` cannot see a menu portalled inside it (the Cleanroom's web component renders
      // the menu in its shadow root): the press read as "outside", the menu closed on pointerdown and
      // the click that would have chosen an item never landed. The composed path is the original chain.
      const path = typeof e.composedPath === "function" ? e.composedPath() : [];
      if (path.length > 0) {
        if (ref.current && path.includes(ref.current)) return;
        if (anchor.current && path.includes(anchor.current)) return;
      } else {
        const target = e.target instanceof Element ? e.target : null;
        if (target?.closest(`[data-testid="${testId}"]`) || (target && anchor.current?.contains(target))) return;
      }
      close();
    };
    // Any scroll (the page, a pane, an editor) can move the anchor: follow it; close only when it left the viewport.
    const onScroll = () => place();
    // On the document, capturing: an app's own Escape/arrow handlers cannot swallow the menu's keys.
    const onDocKey = (e: KeyboardEvent) => {
      // Only while focus is in the menu (or on its anchor, for Escape); any other key target is left alone.
      const inMenu = ref.current !== null && ref.current.contains(focusedIn(ref.current));
      const onAnchor = anchor.current !== null && focusedIn(anchor.current) === anchor.current;
      if (!inMenu && !(onAnchor && e.key === "Escape")) return;
      onKey(e);
      // Handled here once: React's onKeyDown must not handle it a second time.
      e.stopPropagation();
    };
    document.addEventListener("keydown", onDocKey, true);
    window.addEventListener("pointerdown", onPointer);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", place);
    return () => {
      document.removeEventListener("keydown", onDocKey, true);
      window.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", place);
    };
  }, [open, testId]); // eslint-disable-line react-hooks/exhaustive-deps

  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => onKey(e);
  return { ref, style, firstItem, onKeyDown };
}
