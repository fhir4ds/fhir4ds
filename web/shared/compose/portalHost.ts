/**
 * Where the composer's floating menus render.
 *
 * The standalone app portals them to `document.body` (nothing above it in
 * the DOM clips them — plan §6.9 d). The web component mounts the app inside
 * a SHADOW root: a portal to the body would leave the shadow tree and lose
 * the app's CSS, so its entry sets the host to the component's own root.
 */

let host: HTMLElement | null = null;

export function setPortalHost(element: HTMLElement | null): void {
  host = element;
}

export function getPortalHost(): HTMLElement {
  if (host) return host;
  if (typeof document === "undefined") throw new Error("no portal host: the composer's menus need a document to render into");
  return document.body;
}
