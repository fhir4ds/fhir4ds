/**
 * What the notice block needs to know about a diagnostic. Structural on
 * purpose: each app's own `Diagnostic` (the viewing room's worker protocol,
 * the Cleanroom's run report) is passed straight in when it has these fields.
 * The package never imports an app's types.
 */
export interface NoticeDiagnostic {
  code: string;
  severity?: string;
  message: string;
}
