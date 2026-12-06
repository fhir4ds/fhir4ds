/**
 * The Python the composition path runs in Pyodide, as string constants —
 * ONE copy for every app (the `valuesetBridge.ts` pattern; ARCHITECT_REVIEW
 * A-12). Both workers import these; neither writes its own planner call.
 *
 * Everything that is planner semantics lives in `fhir4ds.sqlquery` on the
 * Python side: `plan_sqlquery` (the whole Library), `plan_sqlquery_parts`
 * (only the stale blocks), the typed materialization error for a CREATE
 * that failed on the browser engine, and the boot capability probe.
 * TypeScript only marshals JSON in and diagnostics out.
 */

import type { LintItem, PlannedViewJson } from "./composeCache";

export interface PlannerDiagnostic {
  code: string;
  severity?: string;
  message: string;
  detail?: string | null;
  location?: unknown;
  data?: unknown;
}

/** The artifacts Python plans from — the same bytes on every call of a run. */
export interface PlannerArtifacts {
  library: Record<string, unknown>;
  deps: Record<string, unknown>;
  /** canonical → physical table. */
  tables: Record<string, string>;
}

/** What the step runner needs from the planner: the three calls, nothing else. */
export interface ComposePlanner {
  /** Plan only the requested top-level relatedArtifact indexes and/or "query"; rejects with PlannerFailure. */
  parts(parts: Array<number | "query">, artifacts: PlannerArtifacts): Promise<PartsPlan>;
  /** Plan the whole Library (a first run, or any run the cache declined). */
  full(artifacts: PlannerArtifacts): Promise<FullPlan>;
  /** Wrap a CREATE failure in the desktop's typed error (label + canonical named). */
  wrapCreateFailure(label: string, resource: string, engineMessage: string): Promise<PlannerFailure>;
}

/** A planner failure: the Python class name plus its diagnostic. */
export interface PlannerFailure {
  error_type: string;
  diagnostic: PlannerDiagnostic;
}

export interface PartsPlan {
  views: Array<PlannedViewJson & { root_index: number }>;
  sql?: string;
  lint?: LintItem[];
  /** How many rows a JOIN-BEARING view may produce before the run stops (QA-06-003). */
  max_view_rows?: number | null;
}

export interface FullPlan {
  views: PlannedViewJson[];
  sql: string;
  lint: LintItem[];
  max_view_rows?: number | null;
}

export interface CapabilityProbe {
  ok: boolean;
  reason: string | null;
  version: string | null;
}

/**
 * Plan ONLY the requested parts. Globals: __lib_json, __deps_json,
 * __tables_json (canonical → table), __parts_json. Result:
 * `{"ok": true, "plan": {...}}` or `{"ok": false, "error_type", "diagnostic"}`.
 */
export const PY_PLAN_PARTS = `
import json

try:
    from fhir4ds.sqlquery import plan_sqlquery_parts

    _tables = json.loads(__tables_json)
    plan = plan_sqlquery_parts(
        json.loads(__lib_json),
        json.loads(__deps_json),
        parts=json.loads(__parts_json),
        source_table=lambda canonical: _tables[canonical],
    )
    result = {"ok": True, "plan": plan}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception

    result = {
        "ok": False,
        "error_type": type(exc).__name__,
        "diagnostic": diagnostic_from_exception(exc, context="sqlquery_compose").to_dict(),
    }
json.dumps(result)
`;

/** Plan the WHOLE Library (a first run, or any run the cache declined). Globals: __lib_json, __deps_json, __tables_json. */
export const PY_PLAN_FULL = `
import json

try:
    from fhir4ds.sqlquery import plan_sqlquery

    _tables = json.loads(__tables_json)
    plan = plan_sqlquery(
        json.loads(__lib_json),
        json.loads(__deps_json),
        source_table=lambda canonical: _tables[canonical],
    )
    result = {"ok": True, "plan": plan}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception

    result = {
        "ok": False,
        "error_type": type(exc).__name__,
        "diagnostic": diagnostic_from_exception(exc, context="sqlquery_compose").to_dict(),
    }
json.dumps(result)
`;

/**
 * Wrap a CREATE failure from the browser engine in the SAME typed error the
 * desktop raises for it (`SQLQueryMaterializationError.for_view`), so the
 * class, the label and the canonical survive the seam (INV-3). Globals:
 * __label, __resource, __message.
 */
export const PY_WRAP_CREATE_FAILURE = `
import json

from fhir4ds.sqlquery import SQLQueryMaterializationError
from fhir4ds.operations.errors import diagnostic_from_exception

result = None
try:
    raise SQLQueryMaterializationError.for_view(__label, __resource, __message)
except Exception as exc:
    result = {
        "error_type": type(exc).__name__,
        "diagnostic": diagnostic_from_exception(exc, context="sqlquery_compose_create").to_dict(),
    }
json.dumps(result)
`;

/** One boot-time check that the installed wheel can compose. */
export const PY_CAPABILITY_PROBE = `
import json

try:
    import fhir4ds
    from fhir4ds.sqlquery import plan_sqlquery, plan_sqlquery_parts

    if not (callable(plan_sqlquery) and callable(plan_sqlquery_parts)):
        raise ImportError("plan_sqlquery_parts is not callable")
    result = {"ok": True, "reason": None, "version": fhir4ds.__version__}
except Exception as exc:
    result = {"ok": False, "reason": type(exc).__name__ + ": " + str(exc), "version": None}
json.dumps(result)
`;

/** How a worker hands Python a snippet plus its globals; returns the snippet's last expression. */
export type RunPython = (code: string, globals: Record<string, unknown>) => string;

function artifactsGlobals(artifacts: PlannerArtifacts): Record<string, unknown> {
  return {
    __lib_json: JSON.stringify(artifacts.library),
    __deps_json: JSON.stringify(artifacts.deps),
    __tables_json: JSON.stringify(artifacts.tables),
  };
}

/**
 * Build the step runner's `planner` over a worker's Pyodide handle. A
 * planner failure rejects with the Python class name and diagnostic; the
 * snippet failing to produce any result at all is reported loudly as
 * `PlannerUnavailable` rather than swallowed.
 */
export function createPlanner(run: RunPython): ComposePlanner {
  const plan = (code: string, globals: Record<string, unknown>): Promise<PartsPlan | FullPlan> => {
    let out: unknown;
    try {
      out = JSON.parse(run(code, globals));
    } catch (err) {
      return Promise.reject({
        error_type: "PlannerUnavailable",
        diagnostic: { code: "evaluation_error", message: String(err instanceof Error ? err.message : err) },
      } satisfies PlannerFailure);
    }
    const result = out as { ok: boolean } & Record<string, unknown>;
    if (!result.ok) {
      return Promise.reject({
        error_type: String(result.error_type),
        diagnostic: result.diagnostic as PlannerDiagnostic,
      } satisfies PlannerFailure);
    }
    return Promise.resolve(result.plan as PartsPlan | FullPlan);
  };
  return {
    parts: (parts, artifacts) =>
      plan(PY_PLAN_PARTS, { ...artifactsGlobals(artifacts), __parts_json: JSON.stringify(parts) }) as Promise<PartsPlan>,
    full: (artifacts) => plan(PY_PLAN_FULL, artifactsGlobals(artifacts)) as Promise<FullPlan>,
    wrapCreateFailure: async (label, resource, engineMessage) =>
      JSON.parse(
        run(PY_WRAP_CREATE_FAILURE, { __label: label, __resource: resource, __message: engineMessage }),
      ) as PlannerFailure,
  };
}

/** Run the capability probe once at boot. */
export function probeComposeCapability(run: RunPython): CapabilityProbe {
  try {
    return JSON.parse(run(PY_CAPABILITY_PROBE, {})) as CapabilityProbe;
  } catch (err) {
    return { ok: false, reason: String(err instanceof Error ? err.message : err), version: null };
  }
}
