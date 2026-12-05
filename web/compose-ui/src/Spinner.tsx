/**
 * The loading indicator of a composition run — the SAME element the rest of the app loads with
 * (owner batch 4, 2026-12-04: "the composer's loading state has some text and a box with the dashed
 * border … the other sections just have the spinner with no text or a box").
 *
 * `label` is the accessible name and is NEVER rendered as visible text (the app-wide spinner's own
 * contract, `web/cql-cleanroom/src/components/Spinner.tsx`): the spinner IS the state, and the name
 * carries "which run is this" for assistive tech and for the journeys. The element carries both class
 * names — `spinner` is the app's standard loading element, `compose-spinner` is this package's
 * (identical) geometry so an app that does not style `.spinner` still gets a spinner.
 */
export function Spinner({ label = "running" }: { label?: string }) {
  return <span className="compose-spinner spinner" role="status" aria-label={label} title={label} data-testid="compose-spinner" />;
}
