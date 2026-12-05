/**
 * The shared pane's loading indicator (owner, 2026-12-04: "a pending run must show a spinner, not
 * prose"). Small, CSS-only (`.compose-spinner`), and decorative to a reader: the LINE beside it is the
 * state, and it is the pane's own status text, so this carries no label of its own.
 */
export function Spinner() {
  return <span className="compose-spinner" aria-hidden="true" data-testid="compose-spinner" />;
}
